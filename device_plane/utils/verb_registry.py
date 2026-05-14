"""
Verb Registry - Capability/Verb Layer for Backend OS
Manages verb definitions, schemas, and evidence contracts
"""
import os
import sys
import json
import pathlib
from typing import Dict, List, Optional, Any, Literal, Union
from pydantic import BaseModel, Field

class VerbInputSchema(BaseModel):
    """Input schema for a verb"""
    fields: Dict[str, Dict[str, Any]] = Field(default_factory=dict)  # field_name -> {type, required, default, description}

class VerbOutputSchema(BaseModel):
    """Output schema for a verb"""
    fields: Dict[str, Dict[str, Any]] = Field(default_factory=dict)

class EvidenceContract(BaseModel):
    """
    Evidence contract for verb verification
    
    Supports both legacy format (required_artifacts, verify_checks, expected_outputs)
    and canonical PCP v1 format (schema, requirements, checks).
    
    Legacy format (deprecated - will be migrated):
    - required_artifacts: List[str]
    - verify_checks: List[str]  # Python expressions (DEPRECATED - use checks instead)
    - expected_outputs: Dict[str, Any]
    
    Canonical format (PCP v1):
    - schema: "pcp.evidence_contract.v1"
    - requirements: List[Requirement]
    - checks: List[CheckExpr]  # JSON-based checks (NO eval, NO Python)
    - pass_policy: "all" | "any"
    """
    # Legacy fields (deprecated but kept for backward compatibility)
    required_artifacts: List[str] = Field(default_factory=list)  # DEPRECATED: use requirements instead
    verify_checks: List[str] = Field(default_factory=list)  # DEPRECATED: Python expressions - use checks instead
    expected_outputs: Dict[str, Any] = Field(default_factory=dict)  # DEPRECATED: use checks instead
    
    # Canonical PCP v1 fields
    schema: Optional[str] = Field(default=None, description="Contract schema (should be 'pcp.evidence_contract.v1' for canonical)")
    requirements: List[Dict[str, Any]] = Field(default_factory=list, description="Required items (facts, artifacts, output fields)")
    checks: List[Dict[str, Any]] = Field(default_factory=list, description="Verification checks (JSON-based, NO Python expressions)")
    pass_policy: Literal["all", "any"] = Field(default="all", description="Policy for check evaluation")
    notes: Optional[str] = Field(default=None, description="Optional human-readable notes")
    
    class Config:
        extra = "allow"  # Allow additional fields for flexibility

class VerbDefinition(BaseModel):
    """Definition of a capability verb (v0.1 canonical: verb_id)"""
    verb_id: str  # Canonical v0.1: e.g., "printer.fix_queue"
    verb: str = ""  # Legacy alias (auto-set from verb_id)
    version: str = "1.0.0"
    description: str = ""
    input_schema: VerbInputSchema = Field(default_factory=VerbInputSchema)
    output_schema: VerbOutputSchema = Field(default_factory=VerbOutputSchema)
    evidence_contract: EvidenceContract = Field(default_factory=EvidenceContract)
    risk_level: Literal["low", "medium", "high"] = "medium"
    requires_approval: bool = False
    dependencies: List[str] = Field(default_factory=list)  # Required tools/commands
    implementation: Dict[str, Any] = Field(default_factory=dict)  # Plan steps or connector reference
    
    def __init__(self, **data):
        # Auto-migrate: if verb exists but verb_id doesn't, set verb_id from verb
        if "verb" in data and "verb_id" not in data:
            data["verb_id"] = data["verb"]
        # Set legacy verb alias for backward compatibility
        if "verb_id" in data and "verb" not in data:
            data["verb"] = data["verb_id"]
        super().__init__(**data)

class VerbRegistry:
    """Registry for capability verbs"""
    
    def __init__(self, verbs_dir: Optional[pathlib.Path] = None):
        if verbs_dir is None:
            # Default: look for verbs/ directory
            if getattr(sys, 'frozen', False):
                base_dir = pathlib.Path(sys.executable).parent
            else:
                base_dir = pathlib.Path(__file__).parent
            verbs_dir = base_dir / "verbs"
        
        self.verbs_dir = verbs_dir
        self.verbs_dir.mkdir(parents=True, exist_ok=True)
        self._verbs: Dict[str, VerbDefinition] = {}
        self._load_verbs()
    
    def _load_verbs(self):
        """Load all verb definitions from verbs directory"""
        if not self.verbs_dir.exists():
            return
        
        for verb_file in self.verbs_dir.glob("*.json"):
            try:
                with open(verb_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    # Migrate verb -> verb_id if needed
                    if "verb" in data and "verb_id" not in data:
                        data["verb_id"] = data["verb"]
                    verb_def = VerbDefinition(**data)
                    # Index by verb_id (canonical)
                    self._verbs[verb_def.verb_id] = verb_def
            except Exception as e:
                print(f"Warning: Failed to load verb from {verb_file}: {e}")
    
    def get_verb(self, verb_id: str) -> Optional[VerbDefinition]:
        """Get verb definition by ID"""
        return self._verbs.get(verb_id)
    
    def list_verbs(self) -> List[str]:
        """List all registered verb IDs"""
        return list(self._verbs.keys())
    
    def register_verb(self, verb_def: VerbDefinition):
        """Register a new verb definition (indexed by verb_id, canonical)"""
        # Index by verb_id (canonical), not verb (legacy alias)
        self._verbs[verb_def.verb_id] = verb_def
        
        # Save to file (use verb_id for filename)
        verb_file = self.verbs_dir / f"{verb_def.verb_id.replace('.', '_')}.json"
        with open(verb_file, 'w', encoding='utf-8') as f:
            json.dump(verb_def.dict(), f, indent=2, ensure_ascii=False)
    
    def get_verbs_by_device_class(self, device_class: str) -> List[VerbDefinition]:
        """Get all verbs for a device class (e.g., 'printer', 'phone')"""
        return [v for v in self._verbs.values() if v.verb_id.startswith(f"{device_class}.")]

# Global registry instance
_registry_instance: Optional[VerbRegistry] = None

def get_registry() -> VerbRegistry:
    """Get global verb registry instance"""
    global _registry_instance
    if _registry_instance is None:
        _registry_instance = VerbRegistry()
    return _registry_instance

