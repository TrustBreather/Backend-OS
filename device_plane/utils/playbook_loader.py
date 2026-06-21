"""
Playbook Loader - Load and parse playbook definitions
"""
import os
import sys
import yaml
import json
import pathlib
from typing import Dict, List, Optional, Any, Literal
from pydantic import BaseModel, Field

class PlaybookStep(BaseModel):
    """A step in a playbook"""
    verb: str
    id: str
    depends_on: List[str] = Field(default_factory=list)
    condition: Optional[str] = None  # Python expression
    parameters: Dict[str, Any] = Field(default_factory=dict)

class PlaybookVerify(BaseModel):
    """Verification checks for playbook"""
    checks: List[str] = Field(default_factory=list)  # Python expressions
    evidence: List[str] = Field(default_factory=list)  # Required evidence types

class PlaybookRollback(BaseModel):
    """Rollback steps for playbook"""
    verb: str
    condition: Optional[str] = None
    parameters: Dict[str, Any] = Field(default_factory=dict)

class PlaybookDefinition(BaseModel):
    """Definition of a playbook (v0.1 canonical: playbook_id)"""
    playbook_id: str = ""  # Canonical v0.1
    id: str = ""  # Legacy alias (auto-set from playbook_id)
    version: str = "1.0.0"
    description: str = ""
    device_class: Optional[str] = None  # e.g., "printer", "phone"
    steps: List[PlaybookStep] = Field(default_factory=list)
    verify: Optional[PlaybookVerify] = None
    rollback: List[PlaybookRollback] = Field(default_factory=list)
    
    def __init__(self, **data):
        # Auto-migrate: if id exists but playbook_id doesn't, set playbook_id from id
        if "id" in data and "playbook_id" not in data:
            data["playbook_id"] = data["id"]
        # Set legacy id alias for backward compatibility
        if "playbook_id" in data and "id" not in data:
            data["id"] = data["playbook_id"]
        super().__init__(**data)

class PlaybookLoader:
    """Load and manage playbooks"""
    
    def __init__(self, playbooks_dir: Optional[pathlib.Path] = None):
        if playbooks_dir is None:
            # Default: look for playbooks/ directory
            if getattr(sys, 'frozen', False):
                base_dir = pathlib.Path(sys.executable).parent
            else:
                base_dir = pathlib.Path(__file__).parent
            playbooks_dir = base_dir / "playbooks"
        
        self.playbooks_dir = playbooks_dir
        self.playbooks_dir.mkdir(parents=True, exist_ok=True)
        self._playbooks: Dict[str, PlaybookDefinition] = {}
        self._load_playbooks()
    
    def _load_playbooks(self):
        """Load all playbooks from playbooks directory (auto-migrate v0.0 → v0.1)"""
        if not self.playbooks_dir.exists():
            return
        
        from device_plane.utils.playbook_migrator import PlaybookMigrator
        
        # Load YAML playbooks
        for playbook_file in self.playbooks_dir.glob("*.yaml"):
            try:
                with open(playbook_file, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    
                    # Detect version and migrate if needed
                    version = PlaybookMigrator.detect_version(data)
                    if version == "v0.0":
                        data = PlaybookMigrator.migrate_v0_to_v1(data)
                    
                    # Convert to internal format (still use PlaybookDefinition for compatibility)
                    # Map v0.1 fields to v0.0 internal model
                    if "playbook_id" in data:
                        # Convert v0.1 to internal format
                        internal_data = {
                            "id": data.get("playbook_id"),
                            "version": data.get("version", "1.0.0"),
                            "description": data.get("description", ""),
                            "device_class": data.get("device_class"),
                            "steps": []
                        }
                        
                        # Convert steps
                        for step in data.get("steps", []):
                            internal_step = {
                                "id": step.get("step_id", ""),
                                "verb": step.get("spec", {}).get("verb_id", ""),
                                "parameters": step.get("spec", {}).get("params", {}),
                                "depends_on": step.get("depends_on", []),
                                "condition": step.get("condition")
                            }
                            internal_data["steps"].append(internal_step)
                        
                        # Convert verify
                        if data.get("verify"):
                            internal_data["verify"] = {
                                "checks": data["verify"].get("checks", []),
                                "evidence": data["verify"].get("evidence", [])
                            }
                        
                        # Convert rollback
                        if data.get("rollback"):
                            internal_data["rollback"] = []
                            for rb_step in data["rollback"]:
                                internal_data["rollback"].append({
                                    "verb": rb_step.get("spec", {}).get("verb_id", ""),
                                    "parameters": rb_step.get("spec", {}).get("params", {}),
                                    "condition": rb_step.get("condition")
                                })
                        
                        data = internal_data
                    
                    playbook_def = PlaybookDefinition(**data)
                    self._playbooks[playbook_def.id] = playbook_def
            except Exception as e:
                print(f"Warning: Failed to load playbook from {playbook_file}: {e}")
        
        # Load JSON playbooks
        for playbook_file in self.playbooks_dir.glob("*.json"):
            try:
                with open(playbook_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    
                    # Detect version and migrate if needed
                    version = PlaybookMigrator.detect_version(data)
                    if version == "v0.0":
                        data = PlaybookMigrator.migrate_v0_to_v1(data)
                    
                    # Same conversion as YAML
                    if "playbook_id" in data:
                        internal_data = {
                            "id": data.get("playbook_id"),
                            "version": data.get("version", "1.0.0"),
                            "description": data.get("description", ""),
                            "device_class": data.get("device_class"),
                            "steps": []
                        }
                        
                        for step in data.get("steps", []):
                            internal_step = {
                                "id": step.get("step_id", ""),
                                "verb": step.get("spec", {}).get("verb_id", ""),
                                "parameters": step.get("spec", {}).get("params", {}),
                                "depends_on": step.get("depends_on", []),
                                "condition": step.get("condition")
                            }
                            internal_data["steps"].append(internal_step)
                        
                        if data.get("verify"):
                            internal_data["verify"] = {
                                "checks": data["verify"].get("checks", []),
                                "evidence": data["verify"].get("evidence", [])
                            }
                        
                        if data.get("rollback"):
                            internal_data["rollback"] = []
                            for rb_step in data["rollback"]:
                                internal_data["rollback"].append({
                                    "verb": rb_step.get("spec", {}).get("verb_id", ""),
                                    "parameters": rb_step.get("spec", {}).get("params", {}),
                                    "condition": rb_step.get("condition")
                                })
                        
                        data = internal_data
                    
                    playbook_def = PlaybookDefinition(**data)
                    self._playbooks[playbook_def.id] = playbook_def
            except Exception as e:
                print(f"Warning: Failed to load playbook from {playbook_file}: {e}")
    
    def get_playbook(self, playbook_id: str) -> Optional[PlaybookDefinition]:
        """Get playbook definition by ID (supports both playbook_id and legacy id)"""
        return self._playbooks.get(playbook_id)
    
    def list_playbooks(self) -> List[str]:
        """List all registered playbook IDs (canonical playbook_id)"""
        # Return unique playbook_ids (deduplicate if both id and playbook_id exist)
        seen = set()
        result = []
        for pb in self._playbooks.values():
            pb_id = pb.playbook_id or pb.id
            if pb_id and pb_id not in seen:
                result.append(pb_id)
                seen.add(pb_id)
        return result
    
    def get_playbooks_by_device_class(self, device_class: str) -> List[PlaybookDefinition]:
        """Get all playbooks for a device class"""
        return [p for p in self._playbooks.values() if p.device_class == device_class]

# Global loader instance
_loader_instance: Optional[PlaybookLoader] = None

def get_loader() -> PlaybookLoader:
    """Get global playbook loader instance"""
    global _loader_instance
    if _loader_instance is None:
        _loader_instance = PlaybookLoader()
    return _loader_instance

