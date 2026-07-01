"""
Connector Runtime Executor - Execute connector capabilities from manifests
"""
from typing import Dict, Any, List, Optional
from pathlib import Path
import sys
import importlib
import importlib.util
import pathlib
import logging
import re

logger = logging.getLogger(__name__)
_TEMPLATE_RE = re.compile(r"\$\{([^}]+)\}")

class ConnectorRuntimeExecutor:
    """Execute connector capabilities based on manifest implementation.steps"""
    
    def __init__(self, manifest_loader=None):
        if manifest_loader is None:
            from device_plane.utils.connector_manifest import get_manifest_loader
            manifest_loader = get_manifest_loader()
        self.manifest_loader = manifest_loader
        # Determine connectors root directory for path validation
        from utils.path_utils import get_connectors_root
        self.connectors_root = get_connectors_root()
    
    def _substitute_templates(self, obj: Any, params: Dict[str, Any]) -> Any:
        """Recursively substitute ${var} templates in obj using params (best-effort)."""
        if isinstance(obj, str):
            def _repl(m: re.Match) -> str:
                key = m.group(1)
                if key in params:
                    return str(params[key])
                return m.group(0)  # keep placeholder if unknown
            return _TEMPLATE_RE.sub(_repl, obj)
        if isinstance(obj, dict):
            return {k: self._substitute_templates(v, params) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._substitute_templates(v, params) for v in obj]
        return obj
    
    def _find_unresolved_templates(self, obj: Any) -> List[str]:
        """Return list of unresolved template keys still present as ${key}."""
        found = set()
        if isinstance(obj, str):
            for m in _TEMPLATE_RE.finditer(obj):
                found.add(m.group(1))
        elif isinstance(obj, dict):
            for v in obj.values():
                found.update(self._find_unresolved_templates(v))
        elif isinstance(obj, list):
            for v in obj:
                found.update(self._find_unresolved_templates(v))
        return sorted(found)
    
    def _validate_entrypoint_path(self, entrypoint: str, manifest_id: str) -> pathlib.Path:
        """
        Validate and resolve connector entrypoint path.
        
        Security: Enforces path must be within connectors_root directory.
        Rejects path traversal (..), absolute paths outside connectors_root,
        and symlinks.
        
        Args:
            entrypoint: Entrypoint path from manifest (relative or absolute)
            manifest_id: Connector manifest ID for logging
            
        Returns:
            Resolved pathlib.Path if valid
            
        Raises:
            ValueError: If path is invalid or outside connectors_root
            FileNotFoundError: If path doesn't exist
        """
        from utils.path_utils import validate_connector_path
        result = validate_connector_path(
            entrypoint=entrypoint,
            connectors_root=self.connectors_root,
            manifest_id=manifest_id,
            fail_gracefully=False  # Runtime is critical, fail-fast
        )
        if result is None:
            # This should not happen when fail_gracefully=False, but handle for type safety
            raise ValueError(f"Failed to validate entrypoint: {entrypoint}")
        return result
    
    def execute_capability(
        self,
        connector_id: str,
        verb_id: str,
        job_id: str,
        params: Dict[str, Any],
        device_ctx: Optional[Dict[str, Any]] = None
    ) -> tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Execute a capability from connector manifest
        
        Args:
            connector_id: Connector ID (e.g., "printer.spooler_win")
            verb_id: Verb ID (e.g., "printer.diagnose")
            job_id: Job ID for execution context
            params: Input parameters
            device_ctx: Optional device context (device_id, etc.)
        
        Returns:
            Tuple of (result_output, evidence_bundle)
        """
        # Load connector manifest
        manifest = self.manifest_loader.get_manifest(connector_id)
        if not manifest:
            raise ValueError(f"Connector not found: {connector_id}")
        
        # Find capability
        capabilities = manifest.get("capabilities", [])
        capability = None
        for cap in capabilities:
            cap_verb_id = cap.get("verb_id") or cap.get("verb")
            if cap_verb_id == verb_id:
                capability = cap
                break
        
        if not capability:
            raise ValueError(f"Capability {verb_id} not found in connector {connector_id}")
        
        # P0: Merge default values from params_schema into params BEFORE template substitution
        # This ensures template placeholders can be resolved even if params are not provided
        params_schema = capability.get("params_schema", {})
        if isinstance(params_schema, dict):
            properties = params_schema.get("properties", {})
            if isinstance(properties, dict):
                # Merge default values into params (params override defaults)
                default_params = {}
                for param_name, param_def in properties.items():
                    if isinstance(param_def, dict) and "default" in param_def:
                        default_params[param_name] = param_def["default"]
                # Merge: defaults first, then provided params (params override defaults)
                params = {**default_params, **(params or {})}
        
        # Get implementation
        implementation = capability.get("implementation", {})
        steps = implementation.get("plan_steps") or implementation.get("steps", [])
        
        if not steps:
            raise ValueError(f"Capability {verb_id} has no implementation steps")
        
        from jobs.plan_service import (
            PlanStep, PlanExecuteRequest, CaptureSettings, execute_plan
        )
        from device_plane.evidence.normalize import (
            extract_output_from_plan_result,
            extract_artifacts_from_plan_result,
            extract_changed_from_plan_result,
            normalize_evidence
        )
        
        output: Dict[str, Any] = {}
        artifacts: List[Dict[str, Any]] = []
        changed: Dict[str, Any] = {}
        
        def merge_changed(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
            for k, v in (src or {}).items():
                if k not in dst:
                    dst[k] = v
                else:
                    if isinstance(dst[k], list) and isinstance(v, list):
                        # keep unique-ish while preserving order
                        seen = set()
                        merged = []
                        for item in dst[k] + v:
                            try:
                                if isinstance(item, dict):
                                    if "id" in item:
                                        key = f"id:{item['id']}"
                                    else:
                                        import json
                                        key = json.dumps(item, sort_keys=True)
                                else:
                                    key = item
                                    
                                if key in seen:
                                    continue
                                seen.add(key)
                                merged.append(item)
                            except TypeError:
                                # Fallback for unhashable items without an 'id'
                                merged.append(item)
                        dst[k] = merged
                    elif isinstance(dst[k], dict) and isinstance(v, dict):
                        dst[k].update(v)
                    else:
                        dst[k] = v
        
        def flush_plan(batch: List[PlanStep]) -> None:
            nonlocal output, artifacts, changed
            if not batch:
                return
            plan_request = PlanExecuteRequest(job_id=job_id, plan=batch, fail_fast=True, capture=CaptureSettings())
            plan_result = execute_plan(plan_request)
            output.update(extract_output_from_plan_result(plan_result))
            artifacts.extend(extract_artifacts_from_plan_result(plan_result))
            merge_changed(changed, extract_changed_from_plan_result(plan_result))
        
        plan_batch: List[PlanStep] = []
        connector_result_plan = None  # Store plan from connector_action result
        
        for i, step_def in enumerate(steps):
            step_kind = step_def.get("kind") or step_def.get("type")
            if step_kind == "connector_action":
                # execute any pending command/fs steps first
                flush_plan(plan_batch)
                plan_batch = []
                
                step_id = step_def.get("id") or f"step_{i}"
                
                # Build device context for connector action
                if device_ctx is None:
                    device_ctx = {}
                device_ctx["job_id"] = job_id
                # IMPORTANT: Workspace is job-scoped: workspace/<job_id>
                # This prevents connectors from reading/writing outside the job sandbox
                try:
                    device_ctx["workspace_path"] = str((pathlib.Path("workspace") / job_id).resolve())
                except Exception:
                    # Fallback to legacy path (should be rare)
                    device_ctx["workspace_path"] = str(pathlib.Path("workspace").resolve())
                device_ctx["verb_id"] = verb_id  # Pass verb_id to connector_action context
                
                action_result = self._run_connector_action(manifest, step_def, params, device_ctx)
                
                # Check if action_result contains a plan (new PCP v1 signature)
                if isinstance(action_result, dict) and "plan" in action_result:
                    # New PCP v1: connector returns plan steps
                    connector_result_plan = action_result.get("plan", [])
                    # Merge declared artifacts
                    declared_artifacts = action_result.get("artifacts", [])
                    artifacts.extend(declared_artifacts)
                    # Store partial output/evidence if provided
                    if "output" in action_result:
                        output.update(action_result["output"])
                    if "evidence" in action_result:
                        pass  # Will be merged later after plan execution
                    
                    # Convert connector plan steps to PlanStep objects
                    for plan_step_dict in connector_result_plan:
                        plan_step = self._compile_step(plan_step_dict, len(plan_batch), params, device_ctx)
                        if plan_step:
                            # P0: Check requires_network enforcement
                            if device_ctx and device_ctx.get("requires_network") is False:
                                # Check if this step contains network operations
                                if self._has_network_operation(plan_step):
                                    raise ValueError(
                                        f"Verb {verb_id} has requires_network=False, but plan step '{plan_step.id}' "
                                        f"contains network operations. Network operations are not allowed."
                                    )
                            plan_batch.append(plan_step)
                else:
                    # Legacy: action_result is direct value
                    output[f"{step_id}_result"] = action_result
                continue
            
            step = self._compile_step(step_def, i, params, device_ctx)
            if step:
                # P0: Check requires_network enforcement
                if device_ctx and device_ctx.get("requires_network") is False:
                    # Check if this step contains network operations
                    if self._has_network_operation(step):
                        raise ValueError(
                            f"Verb {verb_id} has requires_network=False, but plan step '{step.id}' "
                            f"contains network operations. Network operations are not allowed."
                        )
                plan_batch.append(step)
        
        flush_plan(plan_batch)
        
        # Apply base runtime mapping if plan was executed
        # (This will be called from app.py after execute_plan, but we prepare here)
        
        # Create canonical EvidenceBundle
        evidence_bundle = normalize_evidence(
            raw_evidence={},
            output=output,
            artifacts=artifacts,
            changed=changed
        )
        
        return output, evidence_bundle
    
    def _has_network_operation(self, plan_step) -> bool:
        """
        Check if a PlanStep contains network operations.
        
        Args:
            plan_step: PlanStep object to check
            
        Returns:
            True if step contains network operations, False otherwise
        """
        if not plan_step or plan_step.type != "run_command":
            return False
        
        import re
        # Network operation patterns using word boundaries to prevent false positives
        network_patterns = [
            r"\bcurl\b", r"\bwget\b", r"\binvoke-webrequest\b", r"\binvoke-restmethod\b",
            r"\bdownloadstring\b", r"\bdownloadfile\b", r"\bwebclient\b", r"\bhttpclient\b",
            r"\brequests\.get\b", r"\brequests\.post\b", r"\burllib\b", r"\bhttpx\b",
            r"\bping\b", r"\bnslookup\b", r"\btracert\b", r"\btraceroute\b",
            r"\btelnet\b", r"\bnc\b", r"\bnetcat\b", r"\bssh\b", r"\bscp\b", r"\bftp\b"
        ]
        
        pattern_re = re.compile("|".join(network_patterns), re.IGNORECASE)
        return bool(pattern_re.search(plan_step.command or ""))
    
    def _compile_step(
        self,
        step_def: Dict[str, Any],
        step_index: int,
        params: Dict[str, Any],
        device_ctx: Optional[Dict[str, Any]]
    ) -> Optional:
        """Compile step definition to PlanStep
        
        P0: Template substitution MUST happen BEFORE compilation to ensure
        all template variables are resolved before Pydantic validation.
        """
        from jobs.plan_service import PlanStep
        
        # P0: Substitute templates in step_def FIRST, before any processing
        step_def = self._substitute_templates(step_def, params)
        
        # Check for unresolved templates and fail-fast
        unresolved = self._find_unresolved_templates(step_def)
        if unresolved:
            step_id = step_def.get("id") or f"step_{step_index}"
            raise ValueError(
                f"Unresolved template placeholders in step definition (step_id={step_id}): {unresolved}. "
                f"Provided parameters keys: {sorted(list(params.keys()))}"
            )
        
        step_kind = step_def.get("kind") or step_def.get("type")
        step_id = step_def.get("id") or f"step_{step_index}"
        spec = step_def.get("spec") or step_def
        
        # P0: Fail-closed. Never silently ignore missing/unknown steps.
        if not step_kind:
            raise ValueError(
                f"Plan step missing 'kind'/'type' (step_id={step_id}). "
                f"Refusing to continue to prevent silent partial execution."
            )
        
        if step_kind == "cmd_run":
            command = spec.get("command") or spec.get("cmd")
            # Shell selection: prefer explicit shell, otherwise default based on platform
            # Note: OpenAPI schema supports [cmd, powershell], but playbook.v1.json also supports [bash, zsh, python]
            # For cross-platform compatibility, only set default on Windows (powershell/cmd)
            # On Linux/macOS, shell must be explicitly specified or will default to cmd/powershell
            # This ensures contract consistency with OpenAPI schema
            shell = spec.get("shell")
            if not shell:
                if sys.platform == "win32":
                    shell = "powershell"  # Windows default
                else:
                    # Linux/macOS: default to bash (available on most systems)
                    # P0 Fix: Changed from "cmd" (Windows-only) to "bash" (cross-platform)
                    shell = "bash"  # Default to bash for Linux/macOS (not cmd)
                    logger.warning(
                        f"Shell not specified for cmd_run step on {sys.platform}, defaulting to 'bash'. "
                        f"Consider explicitly specifying shell in connector manifest."
                    )
            # Support both timeout_sec (canonical) and timeout_seconds (legacy) for backward compatibility
            # Priority: timeout_sec > timeout_seconds > default (60)
            timeout = spec.get("timeout_sec") or spec.get("timeout_seconds", 60)
            
            # Substitute parameters securely (prevent command injection)
            if params:
                for key, value in params.items():
                    val_str = str(value)
                    
                    # Apply shell-specific escaping
                    if shell == "powershell":
                        # PowerShell escapes single quotes by doubling them
                        escaped_val = "'" + val_str.replace("'", "''") + "'"
                    elif shell == "cmd":
                        # Basic cmd escape (wrap in double quotes)
                        escaped_val = '"' + val_str.replace('"', '\\"') + '"'
                    else:
                        # Bash/zsh/sh escape
                        import shlex
                        escaped_val = shlex.quote(val_str)
                    
                    # Warn if placeholder is already quoted in the command to help debugging
                    import re
                    # Look for '${key}' or "${key}" or '{{key}}' or "{{key}}"
                    pattern = r'([\'"])\$\{' + re.escape(key) + r'\}(\1)|([\'"])\{\{' + re.escape(key) + r'\}\}(\3)'
                    if re.search(pattern, command):
                        logger.warning(f"Parameter '{key}' is already quoted in the command template. Auto-escaping will result in double quotes.")
                        
                    command = command.replace(f"${{{key}}}", escaped_val)
                    command = command.replace(f"{{{{{key}}}}}", escaped_val)
            
            return PlanStep(
                id=step_id,
                type="run_command",
                shell=shell,
                command=command,
                timeout_sec=timeout
            )
        
        elif step_kind == "fs_write":
            # P0: Templates already substituted above, just extract values
            path = spec.get("path")
            content = spec.get("content") or spec.get("text", "")
            encoding = spec.get("encoding", "utf-8-sig")
            
            return PlanStep(
                id=step_id,
                type="fs_write",
                path=path,
                content=content,
                encoding=encoding
            )
        
        elif step_kind == "fs_read":
            # P0: Templates already substituted above, just extract values
            path = spec.get("path")
            max_bytes = spec.get("max_bytes", 50000)
            
            return PlanStep(
                id=step_id,
                type="fs_read",
                path=path,
                max_bytes=max_bytes
            )
        
        elif step_kind == "fs_list":
            # P0: Templates already substituted above, just extract values
            path = spec.get("path", "")
            pattern = spec.get("pattern", "*")
            recursive = bool(spec.get("recursive", False))
            directories_only = bool(spec.get("directories_only", False))
            max_entries = spec.get("max_entries", spec.get("max_bytes", 2000))  # Use max_bytes as fallback for compatibility
            
            return PlanStep(
                id=step_id,
                type="fs_list",
                path=path,
                pattern=pattern,
                recursive=recursive,
                directories_only=directories_only,
                max_entries=max_entries
            )
        
        elif step_kind == "connector_action":
            # handled in-process in execute_capability()
            return None
        
        # Unknown/unsupported step kind
        raise ValueError(
            f"Unknown/unsupported plan step kind '{step_kind}' (step_id={step_id}). "
            "Supported: cmd_run, fs_write, fs_read, fs_list, connector_action."
        )
    
    def _run_connector_action(self, manifest: Dict[str, Any], step_def: Dict[str, Any],
                              params: Dict[str, Any], device_ctx: Dict[str, Any]) -> Any:
        """
        Execute an in-process connector action.
        
        Supports two signatures:
        1. Legacy: function(action, args) - called with spec.action and spec.args
        2. New PCP v1: action(ctx, req) - called with context and request dict
        
        Convention:
          - manifest.runtime.entrypoint: python module name OR a .py file path
          - If step_def.spec.action exists: legacy mode (function name in module)
          - Otherwise: new mode (module must export 'action' function with (ctx, req) signature)
        """
        runtime = manifest.get("runtime", {}) if isinstance(manifest, dict) else {}
        entrypoint = runtime.get("entrypoint") or runtime.get("module")
        if not entrypoint:
            raise ValueError(
                f"Connector {manifest.get('id', 'unknown')} requires runtime.entrypoint but none specified."
            )
        
        spec = step_def.get("spec") or step_def
        action_name = spec.get("action")
        args = spec.get("args", {})
        
        # Load module
        module = None
        ep = str(entrypoint)
        manifest_id = manifest.get('id', 'unknown')
        
        # Check if entrypoint is a file path (has .py extension or path separators)
        if ep.endswith(".py") or "/" in ep or "\\" in ep:
            # File path: validate and load from file
            try:
                path = self._validate_entrypoint_path(ep, manifest_id)
            except (ValueError, FileNotFoundError) as e:
                logger.error(
                    f"Failed to validate entrypoint path for connector {manifest_id}: {e}"
                )
                raise
        
            mod_name = f"connector_entry_{manifest_id.replace('.','_')}"
            spec_obj = importlib.util.spec_from_file_location(mod_name, str(path))
            if not spec_obj or not spec_obj.loader:
                raise ValueError(f"Failed to create module spec for entrypoint: {ep}")
            module = importlib.util.module_from_spec(spec_obj)
            spec_obj.loader.exec_module(module)  # type: ignore
        else:
            # Module name: import directly (allowed for built-in modules only)
            # For security, log when importing non-connector modules
            if not ep.startswith("connector") and not ep.startswith("connectors"):
                logger.warning(
                    f"Importing non-connector module as entrypoint: {ep} "
                    f"(connector: {manifest_id}). "
                    f"Consider using file path instead."
                )
            module = importlib.import_module(ep)
        
        # Try new PCP v1 signature first (action(ctx, req))
        # P1: Use inspect.signature to verify action(ctx, req) signature (2 positional params)
        if hasattr(module, 'action') and callable(getattr(module, 'action')):
            import inspect
            sig = None
            try:
                sig = inspect.signature(getattr(module, "action"))
            except Exception:
                sig = None
            
            # Accept only action(ctx, req) - 2 positional-or-keyword params
            is_new_signature = False
            if sig is not None:
                params_list = list(sig.parameters.values())
                if len(params_list) == 2:
                    # Check if both params are positional-or-keyword (not *args, **kwargs)
                    if all(p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.POSITIONAL_ONLY) 
                           for p in params_list):
                        is_new_signature = True
            
            if is_new_signature:
                from device_plane.connector_runtime.adapter import adapt_entrypoint_to_runtime
                import datetime
                
                # Build context and request for new signature
                ctx = {
                    "job_id": device_ctx.get("job_id", ""),
                    "workspace_path": device_ctx.get("workspace_path", "workspace"),
                    "device_id": device_ctx.get("device_id"),
                    "now_iso": datetime.datetime.utcnow().isoformat(),
                }
                
                # Get verb_id from capability context (passed from execute_capability)
                # Fallback to params or step_def if not in device_ctx
                verb_id = device_ctx.get("verb_id") or params.get("verb_id") or step_def.get("verb_id")

                # Resolve ${var} placeholders inside spec.args using runtime params (best-effort),
                # then merge so that params ALWAYS override args defaults.
                args_for_req = args
                if isinstance(args, dict) and args:
                    args_for_req = self._substitute_templates(args, params)
                    unresolved = self._find_unresolved_templates(args_for_req)
                    if unresolved:
                        raise ValueError(
                            f"Unresolved template placeholders in connector spec.args: {unresolved}. "
                            f"Provided parameters keys: {sorted(list(params.keys()))}"
                        )

                merged_parameters = params
                if isinstance(args_for_req, dict) and args_for_req:
                    merged_parameters = {**args_for_req, **params}  # params override args
                
                req = {
                    "verb_id": verb_id,
                    "parameters": merged_parameters,
                    "approval_token": device_ctx.get("approval_token")
                }
                
                # Call with new signature and adapt result
                result = adapt_entrypoint_to_runtime(module.action, ctx, req, manifest)
                return result
        
        # Fallback to legacy signature (function(action, args))
        if action_name:
            fn = getattr(module, action_name, None)
            if not callable(fn):
                raise AttributeError(f"connector_action '{action_name}' not found/callable in {ep}")
            if not isinstance(args, dict):
                raise ValueError("connector_action spec.args must be an object")
            
            # P0: Substitute templates in args and merge params override (same as PCP v1 branch)
            args_substituted = self._substitute_templates(args, params)
            unresolved = self._find_unresolved_templates(args_substituted)
            if unresolved:
                raise ValueError(
                    f"Unresolved template placeholders in connector spec.args (legacy): {unresolved}. "
                    f"Provided parameters keys: {sorted(list(params.keys()))}"
                )
            
            # Merge: args (with defaults) first, then params (params override args)
            merged_args = {**args_substituted, **params}
            
            return fn(**merged_args)
        
        # If no action specified, try default 'action' function with legacy args
        if hasattr(module, 'action'):
            fn = getattr(module, 'action')
            if callable(fn):
                if isinstance(args, dict):
                    # P0: Substitute templates in args and merge params override
                    args_substituted = self._substitute_templates(args, params)
                    unresolved = self._find_unresolved_templates(args_substituted)
                    if unresolved:
                        raise ValueError(
                            f"Unresolved template placeholders in connector spec.args (legacy default): {unresolved}. "
                            f"Provided parameters keys: {sorted(list(params.keys()))}"
                        )
                    merged_args = {**args_substituted, **params}
                    return fn(**merged_args)
                else:
                    return fn()
        
        raise ValueError(f"Connector entrypoint {ep} has no callable 'action' function and no spec.action specified")


def execute_capability(
    connector_id: str,
    verb_id: str,
    job_id: str,
    params: Dict[str, Any],
    device_ctx: Optional[Dict[str, Any]] = None
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Convenience function to execute capability"""
    executor = ConnectorRuntimeExecutor()
    return executor.execute_capability(connector_id, verb_id, job_id, params, device_ctx)

