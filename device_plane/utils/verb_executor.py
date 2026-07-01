"""
Verb Executor - Execute capability verbs using kernel primitives
"""
import json
from typing import Dict, Any, Optional, List
from device_plane.utils.verb_registry import VerbRegistry, VerbDefinition, get_registry

class VerbExecutionResult:
    """Result of verb execution"""
    def __init__(self, verb_id: str, status: str, output: Dict[str, Any], evidence: Dict[str, Any], error: Optional[str] = None, artifacts: Optional[List[Dict[str, Any]]] = None):
        self.verb_id = verb_id  # Canonical v0.1
        self.verb = verb_id  # Legacy alias
        self.status = status  # "OK", "FAILED", "NEED_APPROVAL"
        self.output = output
        self.evidence = evidence
        self.artifacts = artifacts or []  # List of artifacts from execution
        self.error = error

class VerbExecutor:
    """Execute verbs by mapping to kernel primitives"""
    
    def __init__(self, registry: Optional[VerbRegistry] = None):
        self.registry = registry or get_registry()
    
    def execute_verb(self, verb_id: str, job_id: str, parameters: Dict[str, Any], api_client=None, approval_token: Optional[str] = None) -> VerbExecutionResult:
        """
        Execute a verb
        
        Args:
            verb_id: Verb identifier (e.g., "printer.fix_queue")
            job_id: Job ID for execution context
            parameters: Input parameters for the verb
            api_client: API client to call kernel endpoints (or None to use internal calls)
            approval_token: Approval token if verb requires approval (Rule #7)
        
        Returns:
            VerbExecutionResult
        """
        verb_def = self.registry.get_verb(verb_id)
        if not verb_def:
            return VerbExecutionResult(
                verb_id=verb_id,
                status="FAILED",
                output={},
                evidence={},
                error=f"Verb not found: {verb_id}"
            )
        
        # Rule #7: Approval gate - check if verb requires approval
        requires_approval = verb_def.requires_approval or verb_def.risk_level == "high"
        if requires_approval and not approval_token:
            # Generate expected approval token (similar to command approval)
            import hashlib
            verb_digest = hashlib.sha256(f"{verb_id}:{job_id}".encode()).hexdigest()[:12]
            expected_token = f"appr_{job_id[:8]}_{verb_digest}"
            
            return VerbExecutionResult(
                verb_id=verb_id,
                status="NEED_APPROVAL",
                output={},
                evidence={},
                error=f"Verb {verb_id} requires approval. Use approval_token: {expected_token}"
            )
        
        # Validate input parameters
        validation_error = self._validate_input(verb_def, parameters)
        if validation_error:
            return VerbExecutionResult(
                verb_id=verb_id,
                status="FAILED",
                output={},
                evidence={},
                error=validation_error
            )
        
        # Check dependencies
        missing_deps = self._check_dependencies(verb_def)
        if missing_deps:
            return VerbExecutionResult(
                verb_id=verb_id,
                status="FAILED",
                output={},
                evidence={},
                error=f"Missing dependencies: {', '.join(missing_deps)}"
            )
        
        # Execute implementation
        try:
            if "plan_steps" in verb_def.implementation:
                # Execute as plan
                result = self._execute_plan(verb_def, job_id, parameters, api_client)
            elif "connector_action" in verb_def.implementation:
                # Execute via connector
                result = self._execute_connector_action(verb_def, job_id, parameters, api_client)
            else:
                return VerbExecutionResult(
                    verb_id=verb_id,
                    status="FAILED",
                    output={},
                    evidence={},
                    error="Verb has no implementation"
                )
            
            # Validate evidence
            evidence_validation = self._validate_evidence(verb_def, result.evidence)
            if not evidence_validation["valid"]:
                return VerbExecutionResult(
                    verb_id=verb_id,
                    status="FAILED",
                    output=result.output,
                    evidence=result.evidence,
                    error=f"Evidence validation failed: {evidence_validation['errors']}"
                )
            
            return result
            
        except Exception as e:
            return VerbExecutionResult(
                verb_id=verb_id,
                status="FAILED",
                output={},
                evidence={},
                error=f"Execution error: {e}"
            )
    
    def _validate_input(self, verb_def: VerbDefinition, parameters: Dict[str, Any]) -> Optional[str]:
        """Validate input parameters against schema"""
        for field_name, field_spec in verb_def.input_schema.fields.items():
            required = field_spec.get("required", False)
            if required and field_name not in parameters:
                return f"Missing required parameter: {field_name}"
            
            # Type checking could be added here
        return None
    
    def _check_dependencies(self, verb_def: VerbDefinition) -> List[str]:
        """Check if required dependencies are available"""
        missing = []
        for dep in verb_def.dependencies:
            # Check if command/tool is available
            # Note: Platform-specific dependency checking should be handled by host pack
            # Core only does generic availability check
            import subprocess
            import shutil
            try:
                # Generic check: try to find command in PATH
                if shutil.which(dep) is None:
                    missing.append(dep)
                else:
                    # Try to run with --version or /? (platform-agnostic attempt)
                    # Host pack should provide platform-specific dependency checking
                    try:
                        result = subprocess.run(
                            [dep, "--version"],
                            capture_output=True,
                            timeout=2
                        )
                        if result.returncode != 0:
                            # Try alternative check
                            result = subprocess.run(
                                [dep, "/?"],
                                capture_output=True,
                                timeout=2
                            )
                            if result.returncode != 0:
                                missing.append(dep)
                    except (FileNotFoundError, subprocess.TimeoutExpired):
                        # Command exists but check failed - assume available
                        pass
            except Exception:
                missing.append(dep)
        return missing
    
    def _execute_plan(self, verb_def: VerbDefinition, job_id: str, parameters: Dict[str, Any], api_client) -> VerbExecutionResult:
        """Execute verb as plan/execute steps"""
        plan_steps = verb_def.implementation.get("plan_steps", [])
        if not plan_steps:
            return VerbExecutionResult(
                verb_id=verb_def.verb_id,
                status="FAILED",
                output={},
                evidence={},
                error="No plan_steps defined"
            )
        
        # Convert plan_steps to PlanStep format
        from api.models import PlanStep, PlanExecuteRequest, PlanExecuteResponse, CaptureSettings
        
        steps = []
        for i, step_def in enumerate(plan_steps):
            step_type = step_def.get("type", "run_command")
            step_id = step_def.get("id", f"step_{i}")
            
            if step_type == "cmd_run":
                # Don't hardcode shell - let step_def specify or kernel decide
                # Core plane should not assume platform-specific defaults
                shell = step_def.get("shell")  # None if not specified - kernel will decide
                step = PlanStep(
                    id=step_id,
                    type="run_command",
                    shell=shell,
                    command=step_def.get("command", ""),
                    timeout_sec=step_def.get("timeout_sec", 60)
                )
            elif step_type == "fs_write":
                step = PlanStep(
                    id=step_id,
                    type="fs_write",
                    path=step_def.get("path", ""),
                    content=step_def.get("content", ""),
                    encoding=step_def.get("encoding", "utf-8-sig")
                )
            elif step_type == "fs_read":
                step = PlanStep(
                    id=step_id,
                    type="fs_read",
                    path=step_def.get("path", ""),
                    max_bytes=step_def.get("max_bytes", 50000)
                )
            else:
                raise ValueError(
                    f"Unknown plan step type: '{step_type}'. "
                    "Supported: cmd_run (run_command), fs_write, fs_read, fs_list. "
                    "Refuse to continue to prevent silent partial execution."
                )
            
            steps.append(step)
        
        if not steps:
            return VerbExecutionResult(
                verb_id=verb_def.verb_id,
                status="FAILED",
                output={},
                evidence={},
                error="No valid steps in plan"
            )
        
        # Execute plan via public service boundary (jobs.plan_service) — NOT api.routers.jobs
        try:
            from jobs.plan_service import execute_plan
            plan_req = PlanExecuteRequest(
                job_id=job_id,
                plan=steps,
                fail_fast=True,
                capture=CaptureSettings()
            )
            # Pass request=None since we are calling internally
            plan_result: PlanExecuteResponse = execute_plan(plan_req, request=None)
            
            # Extract output and evidence from plan result (canonical EvidenceBundle)
            from device_plane.evidence.normalize import (
                normalize_evidence,
                extract_output_from_plan_result,
                extract_artifacts_from_plan_result,
                extract_changed_from_plan_result
            )
            
            output = extract_output_from_plan_result(plan_result)
            artifacts = extract_artifacts_from_plan_result(plan_result)
            changed = extract_changed_from_plan_result(plan_result)
            
            # Create canonical EvidenceBundle
            evidence = normalize_evidence(
                raw_evidence={},
                output=output,
                artifacts=artifacts,
                changed=changed
            )
            
            # Determine overall status
            if plan_result.status == "DONE":
                status = "OK"
            elif plan_result.status == "FAILED":
                status = "FAILED"
            else:
                status = plan_result.status
            
            # Extract artifacts from evidence bundle
            artifacts_list = []
            if isinstance(evidence, dict):
                artifacts_list = evidence.get("artifacts", [])
            
            return VerbExecutionResult(
                verb_id=verb_def.verb_id,
                status=status,
                output=output,
                evidence=evidence,
                artifacts=artifacts_list,
                error=None if status == "OK" else plan_result.summary
            )
        except Exception as e:
            return VerbExecutionResult(
                verb_id=verb_def.verb_id,
                status="FAILED",
                output={},
                evidence={},
                error=f"Plan execution failed: {e}"
            )
    
    def _execute_connector_action(
        self,
        verb_def: VerbDefinition,
        job_id: str,
        parameters: Dict[str, Any],
        api_client
    ) -> VerbExecutionResult:
        """
        Execute verb via connector runtime (dump 81 wiring)

        Resolution strategy for connector_id:
          1) parameters["connector_id"] / parameters["connector"]
          2) parameters["device_id"] -> device_manager.get_device(...).connector_manifest
          3) scan eligible manifests and find a capability with matching verb_id
        """
        try:
            from device_plane.utils.connector_manifest import get_manifest_loader
            from device_plane.connector_runtime import execute_capability

            connector_id = (
                (parameters or {}).get("connector_id")
                or (parameters or {}).get("connector")
                or (parameters or {}).get("_connector_id")
            )

            # (2) Resolve from device_id if provided
            if not connector_id:
                device_id = (parameters or {}).get("device_id")
                if device_id:
                    try:
                        from device_manager import get_device_manager
                        mgr = get_device_manager()
                        dev = mgr.get_device(device_id)
                        if dev and getattr(dev, "connector_manifest", None):
                            connector_id = dev.connector_manifest
                    except Exception:
                        # Keep going to (3)
                        pass

            # (3) Resolve by searching manifests for capability verb_id
            if not connector_id:
                loader = get_manifest_loader()
                for mid in loader.list_manifests(eligible_only=True):
                    m = loader.get_manifest(mid, eligible_only=True)
                    if not m:
                        continue
                    for cap in (m.get("capabilities") or []):
                        cap_verb_id = cap.get("verb_id") or cap.get("verb")
                        if cap_verb_id == verb_def.verb_id:
                            connector_id = mid
                            break
                    if connector_id:
                        break

            if not connector_id:
                return VerbExecutionResult(
                    verb_id=verb_def.verb_id,
                    status="FAILED",
                    output={
                        "error": "connector_not_resolved",
                        "message": (
                            f"Cannot resolve connector_id for verb {verb_def.verb_id}. "
                            "Provide parameters.connector_id, or parameters.device_id (device must have connector_manifest), "
                            "or ensure a loaded eligible manifest declares this verb in capabilities[]."
                        ),
                        "suggestion": "Call /v1/devices/scan then use device_id (or pass connector_id explicitly)."
                    },
                    evidence={}
                )

            # Execute through connector runtime
            device_ctx = {
                "job_id": job_id,
                "verb_id": verb_def.verb_id,
                "connector_id": connector_id,
            }
            if parameters and parameters.get("device_id"):
                device_ctx["device_id"] = parameters["device_id"]

            output, evidence = execute_capability(
                connector_id=connector_id,
                verb_id=verb_def.verb_id,
                job_id=job_id,
                params=parameters or {},
                device_ctx=device_ctx
            )

            artifacts = []
            if isinstance(evidence, dict):
                artifacts = evidence.get("artifacts") or []

            # Note: Evidence contract validation happens in caller (_validate_evidence)
            return VerbExecutionResult(
                verb_id=verb_def.verb_id,
                status="OK",
                output=output if isinstance(output, dict) else {"result": output},
                evidence=evidence if isinstance(evidence, dict) else {},
                artifacts=artifacts
            )

        except Exception as e:
            return VerbExecutionResult(
                verb_id=verb_def.verb_id,
                status="FAILED",
                output={
                    "error": "connector_action_execution_failed",
                    "message": str(e),
                    "suggestion": "Check connector manifests eligibility and connector_runtime wiring."
                },
                evidence={}
            )
    
    def _validate_evidence(self, verb_def: VerbDefinition, evidence: Dict[str, Any]) -> Dict[str, Any]:
        """Validate evidence against contract (using EvidenceBundle)"""
        from device_plane.evidence.validator import EvidenceValidator
        from device_plane.evidence.normalize import normalize_evidence
        
        # Normalize evidence to canonical bundle
        evidence_bundle = normalize_evidence(evidence)
        
        validator = EvidenceValidator()
        result = validator.validate(verb_def, evidence_bundle)
        
        return {
            "valid": result.valid,
            "errors": result.errors,
            "warnings": result.warnings
        }

