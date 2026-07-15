"""
Canonicalization Pipeline - Convert all inputs (v0.0/v0.1/verbs) → CanonicalGraph v1
"""
import os
import sys
import json
import yaml
import pathlib
import hashlib
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime
from pydantic import BaseModel, Field

class LoadError(BaseModel):
    """Load error for fail-fast"""
    severity: str  # "error" or "warning"
    code: str
    unit: Dict[str, Any]  # {kind, id, path}
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)

class LoadWarning(BaseModel):
    """Load warning"""
    code: str
    unit: Dict[str, Any]
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)

class CanonicalConnector(BaseModel):
    """Canonical connector structure"""
    connector_id: str
    version: str
    name: str
    targets: List[Dict[str, Any]]
    discovery: List[Dict[str, Any]]
    requirements: Dict[str, Any] = Field(default_factory=dict)
    capabilities: List[Dict[str, Any]]
    playbooks: List[Dict[str, Any]] = Field(default_factory=list)
    tests: Dict[str, Any] = Field(default_factory=dict)
    digest: str
    source: Dict[str, Any]

class CanonicalVerb(BaseModel):
    """Canonical verb structure"""
    verb_id: str
    title: str
    risk: str
    approval_required: bool
    params_schema: Dict[str, Any]
    result_schema: Dict[str, Any]
    evidence_contract: List[Dict[str, Any]] = Field(default_factory=list)
    implementation_hint: Dict[str, Any] = Field(default_factory=dict)
    source: Dict[str, Any]

class CanonicalPlaybook(BaseModel):
    """Canonical playbook structure"""
    playbook_id: str
    device_class: str
    risk: str
    approval_required: bool
    steps: List[Dict[str, Any]]
    verify: Optional[Dict[str, Any]] = None
    rollback: List[Dict[str, Any]] = Field(default_factory=list)
    source: Dict[str, Any]

class CanonicalPack(BaseModel):
    """Canonical pack structure"""
    pack_id: str
    connectors: List[CanonicalConnector] = Field(default_factory=list)
    verbs: List[CanonicalVerb] = Field(default_factory=list)
    playbooks: List[CanonicalPlaybook] = Field(default_factory=list)
    errors: List[LoadError] = Field(default_factory=list)
    warnings: List[LoadWarning] = Field(default_factory=list)

class CanonicalGraph(BaseModel):
    """Canonical graph - single source of truth"""
    schema: str = "bop.canonical_graph.v1"
    generated_at: str
    packs: List[CanonicalPack]

class CanonicalPipeline:
    """Pipeline to canonicalize all inputs"""
    
    def __init__(self, packs_dir: Optional[pathlib.Path] = None):
        if packs_dir is None:
            # Try to find packs directory, or fallback to creating from flat structure
            base_dir = pathlib.Path(__file__).parent
            if getattr(sys, 'frozen', False):
                # PyInstaller onefile: resources in sys._MEIPASS (temp extract)
                # PyInstaller onedir: resources next to exe
                if hasattr(sys, '_MEIPASS'):
                    # Onefile mode - resources in temp directory
                    base_dir = pathlib.Path(sys._MEIPASS)
                else:
                    # Onedir mode - resources next to exe
                    base_dir = pathlib.Path(sys.executable).parent
            
            packs_dir = base_dir / "packs"
            # If packs doesn't exist, check for flat structure (connectors/schemas/playbooks)
            if not packs_dir.exists():
                connectors_dir = base_dir / "connectors"
                verbs_dir = base_dir / "verbs"
                playbooks_dir = base_dir / "playbooks"
                # If flat structure exists, create a default pack from it
                if connectors_dir.exists() or verbs_dir.exists() or playbooks_dir.exists():
                    packs_dir = base_dir / "packs" / "default"
                    packs_dir.mkdir(parents=True, exist_ok=True)
                    # Create symlinks or copy structure (for now, just use flat structure directly)
                    # We'll process flat structure in process_all()
                    self._use_flat_structure = True
                    self._base_dir = base_dir
                else:
                    self._use_flat_structure = False
            else:
                self._use_flat_structure = False
        
        self.packs_dir = packs_dir
        self.packs_dir.mkdir(parents=True, exist_ok=True)
    
    def process_all(self) -> CanonicalGraph:
        """Process all packs and return canonical graph"""
        packs = []
        
        # If using flat structure (connectors/schemas/playbooks), process it as default pack
        if hasattr(self, '_use_flat_structure') and self._use_flat_structure:
            base_dir = getattr(self, '_base_dir', self.packs_dir.parent.parent)
            default_pack_dir = base_dir / "packs" / "default"
            default_pack_dir.mkdir(parents=True, exist_ok=True)
            
            # Process flat structure as default pack
            pack = CanonicalPack(pack_id="default")
            
            # Process connectors from flat structure
            connectors_dir = base_dir / "connectors"
            if connectors_dir.exists():
                for connector_file in connectors_dir.rglob("*.yaml"):
                    try:
                        connector = self._process_connector(connector_file, "default")
                        if connector:
                            pack.connectors.append(connector)
                    except Exception as e:
                        pack.errors.append(LoadError(
                            severity="error",
                            code="CONNECTOR_LOAD_FAILED",
                            unit={"kind": "connector", "path": str(connector_file)},
                            message=str(e)
                        ))
            
            # Process verbs from flat structure
            verbs_dir = base_dir / "verbs"
            if verbs_dir.exists():
                for verb_file in verbs_dir.rglob("*.json"):
                    try:
                        verb = self._process_verb(verb_file, "default")
                        if verb:
                            pack.verbs.append(verb)
                    except Exception as e:
                        pack.errors.append(LoadError(
                            severity="error",
                            code="VERB_LOAD_FAILED",
                            unit={"kind": "verb", "path": str(verb_file)},
                            message=str(e)
                        ))
            
            # Process playbooks from flat structure
            playbooks_dir = base_dir / "playbooks"
            if playbooks_dir.exists():
                for playbook_file in playbooks_dir.rglob("*.yaml"):
                    try:
                        playbook = self._process_playbook(playbook_file, "default")
                        if playbook:
                            pack.playbooks.append(playbook)
                    except Exception as e:
                        pack.errors.append(LoadError(
                            severity="error",
                            code="PLAYBOOK_LOAD_FAILED",
                            unit={"kind": "playbook", "path": str(playbook_file)},
                            message=str(e)
                        ))
            
            packs.append(pack)
        else:
            # Discover packs from packs directory
            for pack_dir in self.packs_dir.iterdir():
                if not pack_dir.is_dir():
                    continue
                
                pack_id = pack_dir.name
                pack = self._process_pack(pack_id, pack_dir)
                packs.append(pack)
        
        return CanonicalGraph(
            generated_at=datetime.utcnow().isoformat() + "Z",
            packs=packs
        )
    
    def _process_pack(self, pack_id: str, pack_dir: pathlib.Path) -> CanonicalPack:
        """Process a single pack"""
        pack = CanonicalPack(pack_id=pack_id)
        
        # Process connectors
        connectors_dir = pack_dir / "connectors"
        if connectors_dir.exists():
            for connector_file in connectors_dir.glob("*.yaml"):
                try:
                    connector = self._process_connector(connector_file, pack_id)
                    if connector:
                        pack.connectors.append(connector)
                except Exception as e:
                    pack.errors.append(LoadError(
                        severity="error",
                        code="CONNECTOR_LOAD_FAILED",
                        unit={"kind": "connector", "path": str(connector_file)},
                        message=str(e)
                    ))
        
        # Process verbs
        verbs_dir = pack_dir / "verbs"
        if verbs_dir.exists():
            for verb_file in verbs_dir.glob("*.json"):
                try:
                    verb = self._process_verb(verb_file, pack_id)
                    if verb:
                        pack.verbs.append(verb)
                except Exception as e:
                    pack.errors.append(LoadError(
                        severity="error",
                        code="VERB_LOAD_FAILED",
                        unit={"kind": "verb", "path": str(verb_file)},
                        message=str(e)
                    ))
        
        # Process playbooks
        playbooks_dir = pack_dir / "playbooks"
        if playbooks_dir.exists():
            for playbook_file in playbooks_dir.glob("*.yaml"):
                try:
                    playbook = self._process_playbook(playbook_file, pack_id)
                    if playbook:
                        pack.playbooks.append(playbook)
                except Exception as e:
                    pack.errors.append(LoadError(
                        severity="error",
                        code="PLAYBOOK_LOAD_FAILED",
                        unit={"kind": "playbook", "path": str(playbook_file)},
                        message=str(e)
                    ))
        
        return pack
    
    def _process_connector(self, connector_file: pathlib.Path, pack_id: str) -> Optional[CanonicalConnector]:
        """Process connector file (detect → migrate → validate → normalize)"""
        # Stage 1: Parse
        with open(connector_file, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
        
        # Stage 2: Detect version
        version = self._detect_connector_version(data)
        if version == "unknown":
            raise ValueError(f"Unknown connector format: {connector_file}")
        
        # Stage 3: Migrate
        if version == "v0.0":
            # from device_plane.utils.connector_migrator import ManifestMigrator
            # data = ManifestMigrator.migrate_v0_to_v1(data)
            pass
        
        # Stage 4: Validate (basic - full validation should use JSON schema)
        if "id" not in data:
            raise ValueError("Missing required field: id")
        if "targets" not in data:
            raise ValueError("Missing required field: targets")
        if "discovery" not in data:
            raise ValueError("Missing required field: discovery")
        if "capabilities" not in data:
            raise ValueError("Missing required field: capabilities")
        
        # Stage 5: Normalize
        connector_id = data.get("id", "")
        name = data.get("name", connector_id)
        
        # Stage 6: Compute digest
        digest = self._compute_digest(data)
        
        # Stage 7: Build canonical
        return CanonicalConnector(
            connector_id=connector_id,
            version=data.get("version", "1.0.0"),
            name=name,
            targets=data.get("targets", []),
            discovery=data.get("discovery", {}).get("methods", []) if isinstance(data.get("discovery"), dict) else data.get("discovery", []),
            requirements=data.get("requirements", {}),
            capabilities=data.get("capabilities", []),
            playbooks=data.get("playbooks", []),
            tests=data.get("tests", {}),
            digest=digest,
            source={
                "pack_id": pack_id,
                "path": str(connector_file.relative_to(self.packs_dir)),
                "format": "pcp_v1" if version == "v0.1" else "connector_v0",
                "migrations": ["v0.0→v0.1"] if version == "v0.0" else []
            }
        )
    
    def _process_verb(self, verb_file: pathlib.Path, pack_id: str) -> Optional[CanonicalVerb]:
        """Process verb file"""
        with open(verb_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        # Detect version
        verb_id = data.get("verb_id") or data.get("verb", "")
        if not verb_id:
            raise ValueError("Missing verb_id or verb")
        
        # Migrate if needed
        if "verb" in data and "verb_id" not in data:
            data["verb_id"] = data["verb"]
        
        # Normalize
        risk = data.get("risk") or data.get("risk_level", "medium")
        approval_required = data.get("approval_required") or data.get("requires_approval", False)
        
        # Convert input/output schema
        params_schema = data.get("params_schema") or self._convert_verb_schema(data.get("input_schema", {}))
        result_schema = data.get("result_schema") or self._convert_verb_schema(data.get("output_schema", {}))
        
        return CanonicalVerb(
            verb_id=verb_id,
            title=data.get("title", verb_id),
            risk=risk,
            approval_required=approval_required,
            params_schema=params_schema,
            result_schema=result_schema,
            evidence_contract=data.get("evidence_contract", []),
            implementation_hint=data.get("implementation", {}),
            source={
                "pack_id": pack_id,
                "path": str(verb_file.relative_to(self.packs_dir)),
                "format": "verb_v1" if "verb_id" in data else "verb_v0"
            }
        )
    
    def _process_playbook(self, playbook_file: pathlib.Path, pack_id: str) -> Optional[CanonicalPlaybook]:
        """Process playbook file"""
        with open(playbook_file, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
        
        # Detect version
        playbook_id = data.get("playbook_id") or data.get("id", "")
        if not playbook_id:
            raise ValueError("Missing playbook_id or id")
        
        # Migrate if needed
        if "id" in data and "playbook_id" not in data:
            # from device_plane.utils.playbook_migrator import PlaybookMigrator
            # data = PlaybookMigrator.migrate_v0_to_v1(data)
            pass
        
        return CanonicalPlaybook(
            playbook_id=playbook_id,
            device_class=data.get("device_class", ""),
            risk=data.get("risk", "medium"),
            approval_required=data.get("approval_required", False),
            steps=data.get("steps", []),
            verify=data.get("verify"),
            rollback=data.get("rollback", []),
            source={
                "pack_id": pack_id,
                "path": str(playbook_file.relative_to(self.packs_dir)),
                "format": "playbook_v1" if "playbook_id" in data else "playbook_v0",
                "migrations": ["v0.0→v0.1"] if "id" in data and "playbook_id" not in data else []
            }
        )
    
    def _detect_connector_version(self, data: Dict[str, Any]) -> str:
        """Detect connector version"""
        if "targets" in data and "discovery" in data and "capabilities" in data:
            return "v0.1"  # PCP v1
        elif "device_class" in data and "transports" in data and "discover" in data:
            return "v0.0"
        return "unknown"
    
    def _convert_verb_schema(self, schema: Dict[str, Any]) -> Dict[str, Any]:
        """Convert verb input/output schema to JSON Schema"""
        if "fields" in schema:
            # Convert fields dict to JSON Schema
            properties = {}
            required = []
            for field_name, field_def in schema["fields"].items():
                properties[field_name] = {
                    "type": field_def.get("type", "string"),
                    "description": field_def.get("description", "")
                }
                if field_def.get("required", False):
                    required.append(field_name)
            return {
                "type": "object",
                "properties": properties,
                "required": required if required else None,
                "additionalProperties": True
            }
        return schema if schema else {"type": "object", "additionalProperties": True}
    
    def _compute_digest(self, data: Dict[str, Any]) -> str:
        """Compute stable digest for canonical data"""
        # Sort keys for stable serialization
        stable_json = json.dumps(data, sort_keys=True, ensure_ascii=False)
        return "sha256:" + hashlib.sha256(stable_json.encode('utf-8')).hexdigest()

