"""
Connector Manifest Migrator - Convert v0.0 → v0.1 (PCP v1)
"""
import yaml
import json
import pathlib
from typing import Dict, Any, List, Optional

class ManifestMigrator:
    """Migrate connector manifests from v0.0 to v0.1 (PCP v1)"""
    
    @staticmethod
    def _migrate_evidence_contract_v0_to_pcp(old_contract: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Best-effort conversion of legacy evidence_contract into PCP v1 object.
        IMPORTANT: Do NOT return list; schema expects object with schema/requirements/checks.
        If there's nothing to convert, return None (caller should omit field).
        """
        if not isinstance(old_contract, dict) or not old_contract:
            return None

        evidence: Dict[str, Any] = {
            "schema": "pcp.evidence_contract.v1",
            "requirements": [],
            "checks": []
        }

        # Legacy: required_artifacts: [string] OR artifacts: [...]
        artifacts = old_contract.get("required_artifacts") or old_contract.get("artifacts") or []
        if isinstance(artifacts, list):
            for a in artifacts:
                aid = a.get("id") if isinstance(a, dict) else str(a)
                if not aid:
                    continue
                evidence["requirements"].append({
                    "id": aid,
                    "kind": "artifact",
                    "required": True,
                    "severity": "warn",
                    "match": {"id": aid}
                })

        # Legacy: required / required_fields: {field: type}
        required_fields = old_contract.get("required") or old_contract.get("required_fields") or {}
        if isinstance(required_fields, dict):
            for field_name, field_type in required_fields.items():
                if not field_name:
                    continue
                evidence["requirements"].append({
                    "id": str(field_name),
                    "kind": "output_field",
                    "required": True,
                    "severity": "warn",
                    "match": {"id": str(field_name), "type": str(field_type)}
                })

        # If still empty, omit
        if not evidence["requirements"] and not evidence["checks"]:
            return None
        return evidence
    
    @staticmethod
    def detect_version(manifest_data: Dict[str, Any]) -> str:
        """Detect manifest version"""
        if "targets" in manifest_data and "discovery" in manifest_data:
            return "v0.1"  # PCP v1
        elif "device_class" in manifest_data and "transports" in manifest_data:
            return "v0.0"  # Old dialect
        else:
            return "unknown"
    
    @staticmethod
    def migrate_v0_to_v1(manifest_data: Dict[str, Any]) -> Dict[str, Any]:
        """Migrate v0.0 manifest to v0.1 (PCP v1)"""
        result = {
            "id": manifest_data.get("id", ""),
            "version": manifest_data.get("version", "1.0.0"),
            "name": manifest_data.get("name", manifest_data.get("id", "")),
            "description": manifest_data.get("description", ""),
            "author": manifest_data.get("author", ""),
            "license": manifest_data.get("license", "MIT"),
        }
        
        # Migrate targets
        device_class = manifest_data.get("device_class", "generic")
        transports = manifest_data.get("transports", [])
        result["targets"] = [{
            "device_class": device_class,
            "transports": transports,
            "match": {}  # Empty match hints
        }]
        
        # Migrate discovery
        discover = manifest_data.get("discover")
        if discover:
            method_type = discover.get("method", "custom")
            # Map old method names to new types
            method_map = {
                "mdns": "mdns",
                "usb_scan": "usb",
                "bluetooth_scan": "bluetooth",
                "serial_scan": "serial",
                "network_scan": "network",
            }
            new_type = method_map.get(method_type, "custom")
            
            config = {}
            if discover.get("service"):
                config["service"] = discover["service"]
            if discover.get("filters"):
                config["filters"] = discover["filters"]
            
            result["discovery"] = {
                "methods": [{
                    "type": new_type,
                    "config": config
                }]
            }
        else:
            result["discovery"] = {
                "methods": [{
                    "type": "custom",
                    "config": {}
                }]
            }
        
        # Migrate requirements
        security = manifest_data.get("security", {})
        result["requirements"] = {
            "tools": manifest_data.get("requirements", {}).get("tools", []),
            "os": manifest_data.get("requirements", {}).get("os", []),
            "permissions": {
                "requires_admin": security.get("requires_admin", False),
                "requires_network": security.get("requires_network", False)
            }
        }
        
        # Migrate capabilities
        old_capabilities = manifest_data.get("capabilities", [])
        new_capabilities = []
        
        for cap in old_capabilities:
            new_cap = {
                "verb_id": cap.get("verb_id") or cap.get("verb", ""),
                "title": cap.get("title") or (cap.get("verb_id") or cap.get("verb", "")),
                "description": cap.get("description", ""),
                "risk": security.get("risk_level", "medium"),
                "approval_required": security.get("requires_approval", False),
                "params_schema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": True
                },
                "result_schema": {
                    "type": "object",
                    "additionalProperties": True
                },
                # IMPORTANT: PCP v1 expects object (schema/requirements/checks) or omit
                "evidence_contract": None,
                "implementation": {
                    "steps": []
                }
            }
            
            # Migrate parameters to params_schema
            old_params = cap.get("parameters", {})
            if old_params:
                props = {}
                for key, value in old_params.items():
                    props[key] = {"type": type(value).__name__}
                new_cap["params_schema"] = {
                    "type": "object",
                    "properties": props,
                    "additionalProperties": True
                }

            # Migrate evidence_contract (best-effort)
            legacy_contract = cap.get("evidence_contract") or {}
            migrated_contract = ManifestMigrator._migrate_evidence_contract_v0_to_pcp(legacy_contract)
            if migrated_contract:
                new_cap["evidence_contract"] = migrated_contract
            else:
                # omit field if empty to satisfy strict schema
                new_cap.pop("evidence_contract", None)
            
            # Migrate steps
            old_steps = (
                cap.get("steps")
                or cap.get("implementation", {}).get("plan_steps")
                or cap.get("implementation", {}).get("steps")
                or []
            )
            for step in old_steps:
                step_type = step.get("type") or step.get("kind") or "cmd_run"
                # Map type to kind - only map supported plan-only kinds
                # P0: Thin connector policy - only allow plan-only step kinds
                kind_map = {
                    "cmd_run": "cmd_run",
                    "fs_read": "fs_read",
                    "fs_write": "fs_write",
                    "fs_list": "fs_list",
                    "connector_action": "connector_action"
                }
                # P0: Fail-closed. Do NOT default unknown step types to cmd_run.
                # Preserve unknown kind (including term_script/ui_script/fs_patch) so ManifestValidator rejects explicitly.
                kind = kind_map.get(step_type)
                if kind is None:
                    kind = str(step_type)  # Preserve unknown kind (term_script, ui_script, fs_patch, etc.)
                    # Add warning for migration
                    if "_migration_warnings" not in result:
                        result["_migration_warnings"] = []
                    result["_migration_warnings"].append(
                        f"Unknown/unsupported step type '{step_type}' preserved; update manifest to use plan-only kinds (cmd_run, fs_read, fs_write, fs_list, connector_action)."
                    )
                
                spec = {}
                if step.get("command"):
                    spec["command"] = step["command"]
                if step.get("shell"):
                    spec["shell"] = step["shell"]
                if step.get("path"):
                    spec["path"] = step["path"]
                if step.get("content"):
                    spec["content"] = step["content"]
                
                new_step = {
                    "kind": kind,
                    "spec": spec
                }
                
                if step.get("retry"):
                    new_step["retry"] = step["retry"]
                if step.get("verify"):
                    new_step["verify"] = step["verify"]
                
                new_cap["implementation"]["steps"].append(new_step)
            
            new_capabilities.append(new_cap)
        
        result["capabilities"] = new_capabilities
        
        # Migrate playbooks (if any)
        playbooks = manifest_data.get("playbooks", [])
        if playbooks:
            result["playbooks"] = playbooks  # Assume already in v0.1 format
        
        # Add tests if missing
        if "tests" not in result:
            result["tests"] = {
                "conformance": [{
                    "id": "manifest",
                    "kind": "manifest",
                    "requires_hardware": False
                }]
            }
        
        return result
    
    @staticmethod
    def migrate_playbook_v0_to_v1(playbook_data: Dict[str, Any]) -> Dict[str, Any]:
        """Migrate standalone playbook to canonical v0.1 format"""
        result = {
            "playbook_id": playbook_data.get("id", ""),
            "title": playbook_data.get("title", playbook_data.get("id", "")),
            "description": playbook_data.get("description", ""),
            "risk": playbook_data.get("risk", "medium"),
            "approval_required": playbook_data.get("approval_required", False),
            "steps": []
        }
        
        old_steps = playbook_data.get("steps", [])
        for step in old_steps:
            new_step = {
                "step_id": step.get("id", ""),
                "kind": "exec_verb",  # Default for verb-based steps
                "spec": {
                    "verb_id": step.get("verb", ""),
                    "params": step.get("parameters", {})
                },
                "on_fail": "stop"  # Default
            }
            
            if step.get("depends_on"):
                new_step["depends_on"] = step["depends_on"]
            if step.get("condition"):
                new_step["condition"] = step["condition"]
            if step.get("on_fail"):
                new_step["on_fail"] = step["on_fail"]
            
            result["steps"].append(new_step)
        
        # Migrate verify
        if playbook_data.get("verify"):
            verify = playbook_data["verify"]
            result["verify"] = {
                "checks": verify.get("checks", []),
                "evidence": verify.get("evidence", [])
            }
        
        # Migrate rollback
        if playbook_data.get("rollback"):
            rollback_steps = []
            for rb_step in playbook_data["rollback"]:
                rollback_steps.append({
                    "step_id": f"rollback_{len(rollback_steps)}",
                    "kind": "exec_verb",
                    "spec": {
                        "verb_id": rb_step.get("verb", ""),
                        "params": rb_step.get("parameters", {})
                    },
                    "condition": rb_step.get("condition")
                })
            result["rollback"] = rollback_steps
        
        return result
    
    @staticmethod
    def migrate_verb_v0_to_v1(verb_data: Dict[str, Any]) -> Dict[str, Any]:
        """Migrate verb JSON to PCP-compatible format"""
        result = {
            "verb_id": verb_data.get("verb_id") or verb_data.get("verb", ""),
            "title": verb_data.get("title") or (verb_data.get("verb_id") or verb_data.get("verb", "")),
            "description": verb_data.get("description", ""),
            "risk": verb_data.get("risk_level", "medium"),
            "approval_required": verb_data.get("requires_approval", False),
            "params_schema": {},
            "result_schema": {},
            # IMPORTANT: PCP v1 expects object (schema/requirements/checks) or omit
            "evidence_contract": None,
            "implementation": {
                "steps": []
            }
        }
        
        # Convert input_schema.fields to JSON Schema
        input_fields = verb_data.get("input_schema", {}).get("fields", {})
        if input_fields:
            props = {}
            required = []
            for field_name, field_spec in input_fields.items():
                field_type = field_spec.get("type", "string")
                props[field_name] = {"type": field_type}
                if field_spec.get("description"):
                    props[field_name]["description"] = field_spec["description"]
                if field_spec.get("required", False):
                    required.append(field_name)
            
            result["params_schema"] = {
                "type": "object",
                "properties": props,
                "required": required if required else None
            }
        
        # Convert output_schema.fields to JSON Schema
        output_fields = verb_data.get("output_schema", {}).get("fields", {})
        if output_fields:
            props = {}
            for field_name, field_spec in output_fields.items():
                field_type = field_spec.get("type", "string")
                props[field_name] = {"type": field_type}
                if field_spec.get("description"):
                    props[field_name]["description"] = field_spec["description"]
            
            result["result_schema"] = {
                "type": "object",
                "properties": props
            }
        
        # Migrate evidence_contract
        old_contract = verb_data.get("evidence_contract", {})
        migrated_contract = ManifestMigrator._migrate_evidence_contract_v0_to_pcp(old_contract)
        if migrated_contract:
            result["evidence_contract"] = migrated_contract
        else:
            result.pop("evidence_contract", None)

        # Migrate implementation.plan_steps
        plan_steps = (
            verb_data.get("implementation", {}).get("plan_steps")
            or verb_data.get("implementation", {}).get("steps")
            or verb_data.get("steps")
            or []
        )
        for step in plan_steps:
            step_type = step.get("type") or step.get("kind") or "cmd_run"
            kind_map = {
                "cmd_run": "cmd_run",
                "term_script": "term_script",
                "fs_read": "fs_read",
                "fs_write": "fs_write",
                "fs_patch": "fs_patch"
            }
            kind = kind_map.get(step_type, "cmd_run")
            
            spec = {}
            if step.get("command"):
                spec["command"] = step["command"]
            if step.get("shell"):
                spec["shell"] = step["shell"]
            if step.get("path"):
                spec["path"] = step["path"]
            if step.get("content"):
                spec["content"] = step["content"]
            
            result["implementation"]["steps"].append({
                "kind": kind,
                "spec": spec
            })
        
        return result

