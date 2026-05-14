"""
Device Models - Pydantic models for device API
"""
from typing import Dict, List, Optional, Any, Literal, TYPE_CHECKING
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from app import Status, SuggestedNext, ErrorCode, ArtifactRef, ChangedInfo
else:
    # Define types inline to avoid circular import
    Status = Literal["OK", "DONE", "FAILED", "RETRYABLE_ERROR", "NEED_APPROVAL", "NEED_INPUT"]
    SuggestedNext = Literal["continue", "retry", "change_command", "ask_user", "approve_required", "use_terminal", "call_capabilities", "call_exec"]
    ErrorCode = Literal["COMMAND_NOT_FOUND", "PERMISSION_DENIED", "FILE_NOT_FOUND", "FILE_EXISTS", "FILE_LOCKED", "INVALID_PATH", "INVALID_INPUT", "TIMEOUT", "NETWORK_DENIED", "IO_ERROR", "WRITE_ERROR", "UNKNOWN", "APPROVAL_REQUIRED", "CONNECTOR_SETUP_ERROR", "CONNECTOR_REJECTED", "CONNECTOR_NOT_FOUND", "INTERNAL_ERROR", "LEASE_REQUIRED"]
    
    # Define ArtifactRef and ChangedInfo as BaseModel to work with Pydantic
    class ArtifactRef(BaseModel):
        id: str
        kind: str
        mime: Optional[str] = None
    
    class ChangedInfo(BaseModel):
        files_created: List[str] = Field(default_factory=list)
        files_modified: List[str] = Field(default_factory=list)
        files_deleted: List[str] = Field(default_factory=list)

class DeviceScanResponse(BaseModel):
    """Response for device scan"""
    status: Status
    devices: List[Dict[str, Any]] = Field(default_factory=list)
    summary: str
    count: int = Field(default=0, description="Number of devices found")
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion: 'call_capabilities' if devices found, 'ask_user' if none")
    error_code: Optional[ErrorCode] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceInfoResponse(BaseModel):
    """Response for device info"""
    status: Status
    device: Optional[Dict[str, Any]] = None
    summary: str
    error_code: Optional[ErrorCode] = None
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceConnectRequest(BaseModel):
    """Request to connect to device"""
    job_id: str
    device_id: str

class DeviceConnectResponse(BaseModel):
    """Response for device connection"""
    status: Status
    connected: bool = False
    summary: str
    error_code: Optional[ErrorCode] = None
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceDisconnectRequest(BaseModel):
    """Request to disconnect from device"""
    job_id: str
    device_id: str

class DeviceDisconnectResponse(BaseModel):
    """Response for device disconnection"""
    status: Status
    summary: str
    error_code: Optional[ErrorCode] = None
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceDiagnoseRequest(BaseModel):
    """Request to diagnose device"""
    job_id: str
    device_id: str

class DeviceDiagnoseResponse(BaseModel):
    """Response for device diagnosis"""
    status: Status
    report: Dict[str, Any] = Field(default_factory=dict)
    issues: List[str] = Field(default_factory=list)
    artifacts: List[Dict[str, Any]] = Field(default_factory=list)
    summary: str
    error_code: Optional[ErrorCode] = None
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceFixRequest(BaseModel):
    """Request to fix device (run playbook)"""
    job_id: str
    device_id: str
    playbook_id: Optional[str] = None  # Auto-select if None
    parameters: Dict[str, Any] = Field(default_factory=dict)

class DeviceFixResponse(BaseModel):
    """Response for device fix"""
    status: Status
    playbook_id: str
    steps_executed: List[str] = Field(default_factory=list)
    verified: bool = False
    summary: str
    evidence: List[Dict[str, Any]] = Field(default_factory=list)  # Rule #6: Evidence from playbook
    artifacts: List[Dict[str, Any]] = Field(default_factory=list)  # Rule #6: Artifacts from playbook

