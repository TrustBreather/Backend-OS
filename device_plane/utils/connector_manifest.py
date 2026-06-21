"""
Connector Manifest - Load and parse connector manifests
"""
import os
import sys
import yaml
import json
import pathlib
import logging
from typing import Dict, List, Optional, Any, Literal
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

class ConnectorDiscover(BaseModel):
    """
    DEPRECATED (legacy v0.0)
    Old dialect used: discover.method/service/filters.
    Canonical v0.1 uses: discovery.methods: [{type, config}]
    """
    method: str
    service: Optional[str] = None
    filters: Dict[str, Any] = Field(default_factory=dict)

class DiscoveryMethod(BaseModel):
    """Canonical v0.1 discovery method"""
    type: str
    config: Dict[str, Any] = Field(default_factory=dict)

class ConnectorDiscovery(BaseModel):
    """Canonical v0.1 discovery block"""
    methods: List[DiscoveryMethod] = Field(default_factory=list)

class ConnectorTarget(BaseModel):
    """Canonical v0.1 target block"""
    device_class: str
    transports: List[str] = Field(default_factory=list)
    match: Optional[Dict[str, Any]] = None

class ConnectorCapability(BaseModel):
    """Capability definition in connector (canonical v0.1 format)"""
    verb_id: str  # Canonical: verb_id (not verb)
    title: str
    description: Optional[str] = None
    risk: Literal["low", "medium", "high"] = "medium"
    approval_required: bool = False
    params_schema: Dict[str, Any] = Field(default_factory=dict)
    result_schema: Dict[str, Any] = Field(default_factory=dict)
    evidence_contract: Optional[Dict[str, Any]] = None
    implementation: Dict[str, Any] = Field(default_factory=dict)  # {steps: [], ...}
    
    # Legacy fields for backward compatibility
    verb: Optional[str] = None  # DEPRECATED: use verb_id
    steps: Optional[List[Dict[str, Any]]] = None  # DEPRECATED: use implementation.steps
    parameters: Optional[Dict[str, Any]] = None  # DEPRECATED: use params_schema
    
    class Config:
        extra = "allow"  # Allow additional fields for flexibility

class ConnectorManifest(BaseModel):
    """Connector manifest definition (canonical v0.1)"""
    id: str
    version: str = "1.0.0"
    name: Optional[str] = None
    description: str = ""
    author: Optional[str] = None
    license: Optional[str] = None

    # Canonical v0.1 fields
    targets: List[ConnectorTarget] = Field(default_factory=list)
    requirements: Dict[str, Any] = Field(default_factory=dict)
    discovery: Optional[ConnectorDiscovery] = None
    runtime: Optional[Dict[str, Any]] = None
    capabilities: List[ConnectorCapability] = Field(default_factory=list)

    # Legacy v0.0 fields (accepted for backward compatibility / migration)
    device_class: Optional[str] = None
    transports: Optional[List[str]] = None
    discover: Optional[ConnectorDiscover] = None
    security: Dict[str, Any] = Field(default_factory=dict)

    class Config:
        extra = "allow"

class ConnectorManifestLoader:
    """Load and manage connector manifests (supports v0.0 and v0.1)"""
    
    # Maximum manifest file size (512KB)
    MAX_MANIFEST_BYTES = 512_000
    
    def __init__(self, manifests_dir: Optional[pathlib.Path] = None):
        if manifests_dir is None:
            if getattr(sys, 'frozen', False):
                # PyInstaller onefile: resources in sys._MEIPASS (temp extract)
                # PyInstaller onedir: resources next to exe
                if hasattr(sys, '_MEIPASS'):
                    # Onefile mode - resources in temp directory
                    base_dir = pathlib.Path(sys._MEIPASS)
                else:
                    # Onedir mode - resources next to exe
                    base_dir = pathlib.Path(sys.executable).parent
            else:
                # __file__ is device_plane/utils/connector_manifest.py
                # We want device_plane/connectors
                base_dir = pathlib.Path(__file__).parent.parent
            manifests_dir = base_dir / "connectors"
        
        self.manifests_dir = manifests_dir.resolve()
        self.manifests_dir.mkdir(parents=True, exist_ok=True)
        self._manifests: Dict[str, Dict[str, Any]] = {}  # Store raw dicts, not Pydantic models
        self._load_manifests()
    
    def _safe_manifest_path(self, manifest_path: pathlib.Path) -> bool:
        """
        Check if manifest file path is safe to load (anti symlink/path escape/size limit)
        
        Returns:
            True if safe, False otherwise
        """
        try:
            # Check if path exists
            if not manifest_path.exists():
                return False
            
            # Check if it's a symlink (reject symlinks for security)
            if manifest_path.is_symlink():
                logger.warning(f"Rejecting symlink manifest: {manifest_path}")
                return False
            
            # Resolve path and check it's within manifests_dir
            resolved_path = manifest_path.resolve()
            root = self.manifests_dir.resolve()
            
            # Ensure resolved path is within root directory
            try:
                resolved_path.relative_to(root)
            except ValueError:
                # Path is outside root directory
                logger.warning(f"Rejecting manifest outside root: {manifest_path} (resolved: {resolved_path})")
                return False
            
            # Check file size
            try:
                file_size = resolved_path.stat().st_size
                if file_size > self.MAX_MANIFEST_BYTES:
                    logger.warning(f"Rejecting manifest too large ({file_size} bytes > {self.MAX_MANIFEST_BYTES}): {manifest_path}")
                    return False
            except OSError as e:
                logger.warning(f"Cannot stat manifest file {manifest_path}: {e}")
                return False
            
            return True
        except Exception as e:
            logger.warning(f"Error checking manifest path safety {manifest_path}: {e}")
            return False
    
    def _load_manifests(self):
        """Load all manifests from connectors directory (auto-migrate v0.0 → v0.1)"""
        if not self.manifests_dir.exists():
            return
        
        from device_plane.utils.connector_migrator import ManifestMigrator
        
        # Load YAML manifests (recursive) so host packs in subfolders are discovered
        yaml_files = []
        yaml_files += list(self.manifests_dir.rglob("*.yaml"))
        yaml_files += list(self.manifests_dir.rglob("*.yml"))
        for manifest_file in sorted(set(yaml_files)):
            # Check path safety before loading
            if not self._safe_manifest_path(manifest_file):
                continue
                
            try:
                with open(manifest_file, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    
                    # Detect version and migrate if needed
                    version = ManifestMigrator.detect_version(data)
                    if version == "v0.0":
                        data = ManifestMigrator.migrate_v0_to_v1(data)
                    
                    # Validate after migration
                    from device_plane.utils.manifest_validator import ManifestValidator
                    validator = ManifestValidator()
                    is_valid, errors = validator.validate(data)
                    
                    if not is_valid:
                        logger.error(f"Invalid manifest {manifest_file}: {errors}")
                        # Reject invalid manifests - do not load for execution
                        data["_validation_errors"] = errors
                        data["_rejected"] = True
                        # Still store for inspection, but mark as ineligible
                        manifest_id = data.get("id", "")
                        if manifest_id:
                            self._manifests[manifest_id] = data
                        continue  # Skip adding to eligible manifests
                    
                    # P0.1: Placeholder gate - reject mock/template connectors in production
                    # Fail-closed default: frozen builds default to production.
                    environment = os.getenv("ENVIRONMENT") or ("production" if getattr(sys, 'frozen', False) else "development")
                    if environment == "production":
                        manifest_id = data.get("id", "")
                        is_mock = manifest_id and ("mock" in manifest_id.lower() or manifest_id.startswith("dev.mock"))
                        is_template = manifest_id and "template" in manifest_id.lower()
                        has_always_return_one = False
                        
                        discovery = data.get("discovery", {})
                        if isinstance(discovery, dict):
                            methods = discovery.get("methods", [])
                            for method in methods:
                                if isinstance(method, dict):
                                    config = method.get("config", {})
                                    if config.get("always_return_one") is True:
                                        has_always_return_one = True
                                        break
                        
                        if is_mock or is_template or has_always_return_one:
                            reason = []
                            if is_mock:
                                reason.append("mock connector")
                            if is_template:
                                reason.append("template connector")
                            if has_always_return_one:
                                reason.append("always_return_one discovery")
                            
                            logger.warning(
                                f"[PRODUCTION GATE] Rejected placeholder connector: {manifest_id} "
                                f"({', '.join(reason)}) in production mode"
                            )
                            data["_rejected"] = True
                            data["_rejection_reason"] = f"Placeholder connector not allowed in production: {', '.join(reason)}"
                            # Still store for inspection, but mark as ineligible
                            if manifest_id:
                                self._manifests[manifest_id] = data
                            continue  # Skip adding to eligible manifests
                    
                    manifest_id = data.get("id", "")
                    if manifest_id:
                        self._manifests[manifest_id] = data
            except Exception as e:
                logger.error(f"Failed to load manifest from {manifest_file}: {e}")
        
        # Load JSON manifests (recursive)
        for manifest_file in sorted(set(self.manifests_dir.rglob("*.json"))):
            # Check path safety before loading
            if not self._safe_manifest_path(manifest_file):
                continue
                
            try:
                with open(manifest_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    
                    # Detect version and migrate if needed
                    version = ManifestMigrator.detect_version(data)
                    if version == "v0.0":
                        data = ManifestMigrator.migrate_v0_to_v1(data)
                    
                    # Validate after migration
                    from device_plane.utils.manifest_validator import ManifestValidator
                    validator = ManifestValidator()
                    is_valid, errors = validator.validate(data)
                    
                    if not is_valid:
                        logger.error(f"Invalid manifest {manifest_file}: {errors}")
                        # Reject invalid manifests - do not load for execution
                        data["_validation_errors"] = errors
                        data["_rejected"] = True
                        # Still store for inspection, but mark as ineligible
                        manifest_id = data.get("id", "")
                        if manifest_id:
                            self._manifests[manifest_id] = data
                        continue  # Skip adding to eligible manifests
                    
                    # P0.1: Placeholder gate - reject mock/template connectors in production
                    # Fail-closed default: frozen builds default to production.
                    environment = os.getenv("ENVIRONMENT") or ("production" if getattr(sys, 'frozen', False) else "development")
                    if environment == "production":
                        manifest_id = data.get("id", "")
                        is_mock = manifest_id and ("mock" in manifest_id.lower() or manifest_id.startswith("dev.mock"))
                        is_template = manifest_id and "template" in manifest_id.lower()
                        has_always_return_one = False
                        
                        discovery = data.get("discovery", {})
                        if isinstance(discovery, dict):
                            methods = discovery.get("methods", [])
                            for method in methods:
                                if isinstance(method, dict):
                                    config = method.get("config", {})
                                    if config.get("always_return_one") is True:
                                        has_always_return_one = True
                                        break
                        
                        if is_mock or is_template or has_always_return_one:
                            reason = []
                            if is_mock:
                                reason.append("mock connector")
                            if is_template:
                                reason.append("template connector")
                            if has_always_return_one:
                                reason.append("always_return_one discovery")
                            
                            logger.warning(
                                f"[PRODUCTION GATE] Rejected placeholder connector: {manifest_id} "
                                f"({', '.join(reason)}) in production mode"
                            )
                            data["_rejected"] = True
                            data["_rejection_reason"] = f"Placeholder connector not allowed in production: {', '.join(reason)}"
                            # Still store for inspection, but mark as ineligible
                            if manifest_id:
                                self._manifests[manifest_id] = data
                            continue  # Skip adding to eligible manifests
                    
                    manifest_id = data.get("id", "")
                    if manifest_id:
                        self._manifests[manifest_id] = data
            except Exception as e:
                logger.error(f"Failed to load manifest from {manifest_file}: {e}")
        
        # P0: In production *frozen* builds, hard-fail if placeholders are present in package.
        environment = os.getenv("ENVIRONMENT") or ("production" if getattr(sys, 'frozen', False) else "development")
        if environment == "production" and getattr(sys, 'frozen', False):
            placeholders = []
            for mid, m in self._manifests.items():
                if m.get("_rejected") and "Placeholder connector not allowed" in str(m.get("_rejection_reason", "")):
                    placeholders.append(mid)
            if placeholders:
                raise RuntimeError(
                    "Production build contains placeholder connector manifests: "
                    + ", ".join(sorted(placeholders))
                )
    
    def get_manifest(self, manifest_id: str, eligible_only: bool = True) -> Optional[Dict[str, Any]]:
        """
        Get manifest by ID (returns v0.1 format dict)
        
        Args:
            manifest_id: Manifest ID
            eligible_only: If True, return None for rejected/invalid manifests
        
        Returns:
            Manifest dict or None if not found or rejected
        """
        manifest = self._manifests.get(manifest_id)
        if manifest and eligible_only and manifest.get("_rejected"):
            return None  # Rejected manifests are not eligible for execution
        return manifest
    
    def list_manifests(self, eligible_only: bool = True) -> List[str]:
        """
        List manifest IDs
        
        Args:
            eligible_only: If True, only return eligible (non-rejected) manifests.
                          If False, return all manifests including rejected ones (for debugging).
        """
        if eligible_only:
            return [mid for mid, m in self._manifests.items() if not m.get("_rejected", False)]
        return list(self._manifests.keys())
    
    def list_all_manifests(self) -> List[str]:
        """List all manifest IDs including rejected ones (for debugging)"""
        return list(self._manifests.keys())
    
    def get_manifests_by_device_class(self, device_class: str, eligible_only: bool = True) -> List[Dict[str, Any]]:
        """
        Get manifests for a device class
        
        Args:
            device_class: Device class to filter by
            eligible_only: If True, exclude rejected/invalid manifests
        
        Returns:
            List of eligible manifests
        """
        result = []
        for manifest in self._manifests.values():
            # Skip rejected manifests if eligible_only
            if eligible_only and manifest.get("_rejected"):
                continue
            # v0.1 canonical: targets[]
            targets = manifest.get("targets", [])
            if isinstance(targets, list):
                for target in targets:
                    if target.get("device_class") == device_class:
                        result.append(manifest)
                        break
            # fallback: older manifests may have top-level device_class
            if manifest.get("device_class") == device_class:
                result.append(manifest)
        return result

# Global loader instance
_loader_instance: Optional[ConnectorManifestLoader] = None

def get_manifest_loader() -> ConnectorManifestLoader:
    """Get global manifest loader instance"""
    global _loader_instance
    if _loader_instance is None:
        _loader_instance = ConnectorManifestLoader()
    return _loader_instance

