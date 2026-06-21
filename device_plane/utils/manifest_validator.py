"""
Manifest Validator - Strict validation for PCP v1 manifests (Commit 05)
"""
import json
import pathlib
import re
from typing import Dict, Any, List, Optional, Tuple

class ManifestValidationError(Exception):
    """Manifest validation error"""
    def __init__(self, errors: List[str]):
        self.errors = errors
        super().__init__(f"Manifest validation failed: {', '.join(errors)}")

class ManifestValidator:
    """Validate connector manifests against PCP v1 schema (strict validation)"""
    
    def __init__(self, schema_path: Optional[pathlib.Path] = None):
        if schema_path is None:
            schema_path = pathlib.Path(__file__).parent.parent.parent / "schemas" / "connector-manifest.v1.json"
        self.schema_path = schema_path
        self.schema = None
        self._load_schema()
    
    def _load_schema(self):
        """Load JSON schema"""
        try:
            with open(self.schema_path, 'r', encoding='utf-8') as f:
                self.schema = json.load(f)
        except Exception as e:
            print(f"Warning: Failed to load schema: {e}")
            self.schema = None
    
    def validate(self, manifest_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """
        Strict validation against PCP v1 schema
        
        Returns:
            (is_valid, errors) - errors include full path for nested fields
        """
        errors = []
        
        if not self.schema:
            return self._strict_validate_without_schema(manifest_data)
        
        # Use jsonschema if available, otherwise fallback to manual validation
        try:
            import jsonschema
            validator = jsonschema.Draft202012Validator(self.schema)
            validation_errors = list(validator.iter_errors(manifest_data))
            
            if validation_errors:
                for error in validation_errors:
                    path = '.'.join(str(p) for p in error.path)
                    errors.append(f"{path}: {error.message}")
            
            return (len(errors) == 0, errors)
        except ImportError:
            # Fallback to manual strict validation
            return self._strict_validate_manual(manifest_data)
    
    def _strict_validate_manual(self, manifest_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Manual strict validation (when jsonschema not available)"""
        errors = []
        
        # Required top-level fields
        required = self.schema.get("required", [])
        for field in required:
            if field not in manifest_data:
                errors.append(f"Missing required field: {field}")
        
        # Validate id pattern
        if "id" in manifest_data:
            id_value = manifest_data["id"]
            id_pattern = self.schema.get("properties", {}).get("id", {}).get("pattern", "")
            if id_pattern and not re.match(id_pattern, id_value):
                errors.append(f"id '{id_value}' does not match pattern {id_pattern}")
        
        # Validate targets (array of objects with device_class, transports)
        if "targets" in manifest_data:
            targets = manifest_data["targets"]
            if not isinstance(targets, list):
                errors.append("targets must be an array")
            elif len(targets) == 0:
                errors.append("targets must have at least one item")
            else:
                for i, target in enumerate(targets):
                    if not isinstance(target, dict):
                        errors.append(f"targets[{i}] must be an object")
                    else:
                        if "device_class" not in target:
                            errors.append(f"targets[{i}].device_class is required")
                        elif not isinstance(target["device_class"], str):
                            errors.append(f"targets[{i}].device_class must be a string")
                        
                        if "transports" not in target:
                            errors.append(f"targets[{i}].transports is required")
                        elif not isinstance(target["transports"], list):
                            errors.append(f"targets[{i}].transports must be an array")
                        elif len(target["transports"]) == 0:
                            errors.append(f"targets[{i}].transports must have at least one transport")
                        else:
                            valid_transports = ["usb", "serial", "bluetooth", "network", "adb", "hid", "unknown"]
                            for j, transport in enumerate(target["transports"]):
                                if transport not in valid_transports:
                                    errors.append(f"targets[{i}].transports[{j}] must be one of {valid_transports}")
        
        # Validate discovery.methods
        if "discovery" in manifest_data:
            discovery = manifest_data["discovery"]
            if not isinstance(discovery, dict):
                errors.append("discovery must be an object")
            else:
                if "methods" not in discovery:
                    errors.append("discovery.methods is required")
                elif not isinstance(discovery["methods"], list):
                    errors.append("discovery.methods must be an array")
                elif len(discovery["methods"]) == 0:
                    errors.append("discovery.methods must have at least one method")
                else:
                    valid_method_types = ["usb", "serial", "mdns", "upnp", "bluetooth", "adb", "custom"]
                    for i, method in enumerate(discovery["methods"]):
                        if not isinstance(method, dict):
                            errors.append(f"discovery.methods[{i}] must be an object")
                        else:
                            if "type" not in method:
                                errors.append(f"discovery.methods[{i}].type is required")
                            elif method["type"] not in valid_method_types:
                                errors.append(f"discovery.methods[{i}].type must be one of {valid_method_types}")
        
        # Validate capabilities
        if "capabilities" in manifest_data:
            capabilities = manifest_data["capabilities"]
            if not isinstance(capabilities, list):
                errors.append("capabilities must be an array")
            elif len(capabilities) == 0:
                errors.append("capabilities must have at least one capability")
            else:
                for i, cap in enumerate(capabilities):
                    if not isinstance(cap, dict):
                        errors.append(f"capabilities[{i}] must be an object")
                    else:
                        # Required fields
                        required_cap_fields = ["verb_id", "implementation"]
                        for field in required_cap_fields:
                            if field not in cap:
                                errors.append(f"capabilities[{i}].{field} is required")
                        
                        # Validate verb_id pattern
                        if "verb_id" in cap:
                            verb_id = cap["verb_id"]
                            if not isinstance(verb_id, str):
                                errors.append(f"capabilities[{i}].verb_id must be a string")
                            elif not verb_id or '.' not in verb_id:
                                errors.append(f"capabilities[{i}].verb_id must be a non-empty string with dot separator (e.g., 'printer.fix_queue')")
                        
                        # Validate implementation.steps
                        if "implementation" in cap:
                            impl = cap["implementation"]
                            if not isinstance(impl, dict):
                                errors.append(f"capabilities[{i}].implementation must be an object")
                            else:
                                steps = impl.get("plan_steps") or impl.get("steps", [])
                                if not isinstance(steps, list):
                                    errors.append(f"capabilities[{i}].implementation.steps must be an array")
                                else:
                                    # P0: keep validator aligned with kernel/plan runtime.
                                    # Current /v1/plan/execute supports: run_command/fs_write/fs_read/fs_list.
                                    # Connector plane uses cmd_run as the manifest-facing alias of run_command.
                                    valid_step_kinds = ["cmd_run", "fs_write", "fs_read", "fs_list", "connector_action"]
                                    for j, step in enumerate(steps):
                                        if not isinstance(step, dict):
                                            errors.append(f"capabilities[{i}].implementation.steps[{j}] must be an object")
                                        else:
                                            step_kind = step.get("kind") or step.get("type")
                                            if not step_kind:
                                                errors.append(f"capabilities[{i}].implementation.steps[{j}].kind is required")
                                            elif step_kind.startswith("term_") or step_kind.startswith("ui_"):
                                                # P1: Reject term_/ui_ steps at validator level (fail-fast)
                                                errors.append(
                                                    f"capabilities[{i}].implementation.steps[{j}].kind '{step_kind}' "
                                                    "is not supported in /v1/plan/execute. "
                                                    "Kernel plan currently supports only: cmd_run, fs_write, fs_read, fs_list. "
                                                    "Use direct kernel endpoints for term/ui (LLM-controlled) or redesign into cmd/fs steps."
                                                )
                                            elif step_kind not in valid_step_kinds:
                                                errors.append(f"capabilities[{i}].implementation.steps[{j}].kind must be one of {valid_step_kinds}")
                        
                        # Validate risk enum
                        if "risk" in cap:
                            risk = cap["risk"]
                            valid_risks = ["low", "medium", "high"]
                            if risk not in valid_risks:
                                errors.append(f"capabilities[{i}].risk must be one of {valid_risks}")
        
        return (len(errors) == 0, errors)
    
    def _strict_validate_without_schema(self, manifest_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Strict validation without schema file (minimal)"""
        errors = []
        
        required_fields = ["id", "version", "name", "targets", "discovery", "capabilities"]
        for field in required_fields:
            if field not in manifest_data:
                errors.append(f"Missing required field: {field}")
        
        # Validate id pattern
        if "id" in manifest_data:
            id_value = manifest_data["id"]
            if not re.match(r'^[a-z0-9]+(\.[a-z0-9]+)*$', id_value):
                errors.append(f"id '{id_value}' does not match pattern ^[a-z0-9]+(\\.[a-z0-9]+)*$")
        
        return (len(errors) == 0, errors)

