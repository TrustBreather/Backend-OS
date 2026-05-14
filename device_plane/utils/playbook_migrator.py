"""
Playbook Migrator - Convert v0.0 → v0.1 (canonical format)
"""
from typing import Dict, Any, List, Optional

class PlaybookMigrator:
    """Migrate playbooks from v0.0 to v0.1"""
    
    @staticmethod
    def detect_version(playbook_data: Dict[str, Any]) -> str:
        """Detect playbook version"""
        if "playbook_id" in playbook_data and "steps" in playbook_data:
            # Check if steps have canonical format
            if playbook_data.get("steps") and len(playbook_data["steps"]) > 0:
                first_step = playbook_data["steps"][0]
                if "kind" in first_step and "spec" in first_step:
                    return "v0.1"  # Canonical
        # v0.0 format: has "id", "steps" with "verb"/"id"/"parameters"
        if "id" in playbook_data and "steps" in playbook_data:
            return "v0.0"
        return "unknown"
    
    @staticmethod
    def migrate_v0_to_v1(playbook_data: Dict[str, Any]) -> Dict[str, Any]:
        """Migrate v0.0 playbook to v0.1 canonical format"""
        result = {
            "playbook_id": playbook_data.get("id", ""),
            "title": playbook_data.get("title", playbook_data.get("id", "")),
            "description": playbook_data.get("description", ""),
            "risk": playbook_data.get("risk", "medium"),
            "approval_required": playbook_data.get("approval_required", False),
            "steps": []
        }
        
        # Migrate steps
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
            
            # Preserve optional fields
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

