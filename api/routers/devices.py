from fastapi import APIRouter, HTTPException, Depends, Header, Request, Body, BackgroundTasks
from typing import Optional, List, Dict, Any
import asyncio
from urllib.parse import unquote

from api.models import (
    Status, SuggestedNext, ErrorCode, ArtifactRef, ChangedInfo,
    DeviceScanRequest, DeviceScanResponse, DeviceInfoResponse,
    DeviceConnectRequest, DeviceConnectResponse,
    DeviceDisconnectRequest, DeviceDisconnectResponse,
    DeviceDiagnoseRequest, DeviceDiagnoseResponse,
    DeviceFixRequest, DeviceFixResponse,
    DeviceLockRequest, DeviceLockResponse,
    DeviceUnlockRequest, DeviceUnlockResponse,
    DeviceExecRequest, DeviceExecResponse,
    DeviceCapabilitiesResponse
)
from api.deps import auth_dep
from jobs.manager import append_event, load_job_meta
from device_plane.lease_manager import lease_manager
import logging

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Devices"])

@router.post("/v1/devices/scan", response_model=DeviceScanResponse, dependencies=[Depends(auth_dep)])
async def scan_devices(req: DeviceScanRequest):
    """Scan for available devices"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_plane.device_manager import DeviceManager
        # Assuming there's a singleton or we create one
        # In app.py it was using get_device_manager()
        try:
            from device_plane.device_manager import get_device_manager
            manager = get_device_manager()
        except ImportError:
            manager = DeviceManager()
        
        def _scan_and_filter_sync():
            """Synchronous scan + filter operation (runs in thread pool)"""
            devices = manager.scan_devices()
            
            # Filter by device_class if specified
            if req.filters.get("device_class"):
                device_classes = req.filters["device_class"]
                devices = [d for d in devices if d.to_api_format()["device_class"] in device_classes]
            
            # Filter by transport if specified
            if req.filters.get("transport"):
                transports = req.filters["transport"]
                devices = [d for d in devices if d.to_api_format()["transport"] in transports]
            
            # Filter by connector_id if specified
            if req.filters.get("connector_id"):
                connector_ids = req.filters["connector_id"]
                devices = [d for d in devices if d.connector_manifest in connector_ids]
            
            # Limit results
            devices = devices[:req.max_devices]
            
            # Register discovered devices
            for device in devices:
                manager.register_device(device)
            
            # Convert to API format
            api_devices = [d.to_api_format() for d in devices]
            
            return devices, api_devices
        
        loop = asyncio.get_running_loop()
        
        append_event(req.job_id, {
            "level": "info",
            "type": "device_scan_started",
            "filters": req.filters,
            "timeout_sec": req.timeout_sec
        })
        
        try:
            devices, api_devices = await asyncio.wait_for(
                loop.run_in_executor(None, _scan_and_filter_sync),
                timeout=req.timeout_sec
            )
        except asyncio.TimeoutError:
            append_event(req.job_id, {"level": "warn", "type": "device_scan_timeout"})
            return DeviceScanResponse(status="FAILED", devices=[], summary="Scan timed out")
        
        for device in devices:
            api_device = device.to_api_format()
            append_event(req.job_id, {
                "level": "info",
                "type": "device_found",
                "device_id": device.device_id,
                "device_class": api_device["device_class"],
                "transport": api_device["transport"],
                "connector_id": device.connector_manifest or "unknown"
            })
        
        append_event(req.job_id, {
            "level": "info",
            "type": "device_scan_completed",
            "count": len(devices)
        })
        
        return DeviceScanResponse(
            status="OK",
            devices=api_devices,
            summary=f"Found {len(devices)} devices",
            count=len(devices),
            suggested_next="call_capabilities" if len(devices) > 0 else "ask_user"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceScanResponse(
            status="FAILED",
            devices=[],
            summary=f"Device scan failed: {e}",
            count=0,
            suggested_next="retry",
            error_code="UNKNOWN"
        )

@router.get("/v1/devices/list", response_model=DeviceScanResponse, dependencies=[Depends(auth_dep)])
def list_devices(job_id: Optional[str] = None):
    """List all registered devices"""
    try:
        if job_id:
            from utils.validation_utils import validate_job_id
            is_valid, error_msg = validate_job_id(job_id)
            if not is_valid:
                raise HTTPException(status_code=400, detail=f"Invalid job ID: {error_msg}")
        
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        devices = manager.list_devices()
        
        api_devices = []
        for d in devices:
            if hasattr(d, 'to_api_format'):
                api_devices.append(d.to_api_format())
            else:
                api_devices.append(d)
                
        return DeviceScanResponse(
            status="OK",
            devices=api_devices,
            summary=f"Found {len(devices)} registered devices",
            count=len(devices),
            suggested_next="call_capabilities" if len(devices) > 0 else "ask_user"
        )
    except Exception as e:
        return DeviceScanResponse(
            status="FAILED",
            devices=[],
            summary=f"Failed to list devices: {e}",
            error_code="UNKNOWN"
        )

@router.get("/v1/devices/{device_id}", response_model=DeviceInfoResponse, dependencies=[Depends(auth_dep)])
def get_device_info(device_id: str, job_id: Optional[str] = None):
    """Get detailed info for a specific device"""
    try:
        decoded_device_id = unquote(device_id)
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {decoded_device_id}")
            
        return DeviceInfoResponse(
            status="OK",
            device=device.to_api_format() if hasattr(device, 'to_api_format') else device,
            summary=f"Device info for {decoded_device_id}"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceInfoResponse(
            status="FAILED",
            summary=f"Failed to get device info: {e}",
            error_code="UNKNOWN"
        )

@router.post("/v1/devices/{device_id}/connect", response_model=DeviceConnectResponse, dependencies=[Depends(auth_dep)])
def connect_device(device_id: str, req: DeviceConnectRequest):
    """Connect to a device"""
    try:
        decoded_device_id = unquote(device_id)
        load_job_meta(req.job_id)
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        connected = manager.connect_device(decoded_device_id)
        
        return DeviceConnectResponse(
            status="OK" if connected else "FAILED",
            connected=connected,
            summary=f"Device {device_id} {'connected' if connected else 'connection failed'}",
            suggested_next="continue" if connected else "retry"
        )
    except Exception as e:
        return DeviceConnectResponse(
            status="FAILED",
            summary=f"Connection failed: {e}",
            error_code="UNKNOWN",
            suggested_next="retry"
        )

@router.post("/v1/devices/{device_id}/disconnect", response_model=DeviceDisconnectResponse, dependencies=[Depends(auth_dep)])
def disconnect_device(device_id: str, req: DeviceDisconnectRequest):
    """Disconnect from a device"""
    try:
        decoded_device_id = unquote(device_id)
        load_job_meta(req.job_id)
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        manager.disconnect_device(decoded_device_id)
        
        return DeviceDisconnectResponse(
            status="OK",
            summary=f"Device {device_id} disconnected"
        )
    except Exception as e:
        return DeviceDisconnectResponse(
            status="FAILED",
            summary=f"Disconnect failed: {e}",
            error_code="UNKNOWN"
        )

@router.post("/v1/devices/{device_id}/diagnose", response_model=DeviceDiagnoseResponse, dependencies=[Depends(auth_dep)])
def diagnose_device(device_id: str, req: DeviceDiagnoseRequest):
    """Run connector-specific diagnosis"""
    try:
        decoded_device_id = unquote(device_id)
        load_job_meta(req.job_id)
        
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {decoded_device_id}")
        
        from device_plane.utils.verb_executor import VerbExecutor
        api_device = device.to_api_format()
        device_class = api_device.get("device_class", "generic")
        
        diagnose_verb_map = {
            "printer": "printer.diagnose",
            "phone": "phone.diagnose",
            "tv": "tv.diagnose",
            "automotive": "automotive.diagnose",
            "mcu": "mcu.diagnose"
        }
        
        verb_id = diagnose_verb_map.get(device_class)
        if not verb_id:
            return DeviceDiagnoseResponse(
                status="FAILED",
                summary=f"Diagnostics not available for device class: {device_class}"
            )
        
        executor = VerbExecutor()
        result = executor.execute_verb(verb_id, req.job_id, {"device_id": decoded_device_id})
        
        return DeviceDiagnoseResponse(
            status="OK" if result.status == "OK" else "FAILED",
            report=result.output if result.output else {},
            issues=[], # Parsing logic can be refined
            summary=result.summary or f"Diagnostics completed for {decoded_device_id}"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceDiagnoseResponse(
            status="FAILED",
            summary=f"Diagnostics failed: {e}",
            error_code="UNKNOWN"
        )

@router.post("/v1/devices/{device_id}/lock", response_model=DeviceLockResponse, dependencies=[Depends(auth_dep)])
def lock_device(device_id: str, req: DeviceLockRequest):
    """Acquire exclusive lease for device"""
    try:
        from utils.validation_utils import validate_device_id
        decoded_device_id = unquote(device_id)
        
        # Restore original validation logic
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
            
        load_job_meta(req.job_id)
        
        # Restore original device existence check
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            return DeviceLockResponse(
                status="FAILED",
                summary=f"Device not found: {decoded_device_id}",
                error_code="DEVICE_NOT_FOUND"
            )
        
        lease = lease_manager.acquire_lease(decoded_device_id, req.job_id, req.lease_duration_sec)
        if not lease:
            return DeviceLockResponse(
                status="FAILED",
                summary=f"Device {decoded_device_id} is already locked",
                error_code="LEASE_REQUIRED"
            )
            
        return DeviceLockResponse(
            status="OK",
            lease_id=lease["lease_id"],
            expires_at=lease["expires_at"],
            summary=f"Device {decoded_device_id} locked for job {req.job_id}"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceLockResponse(
            status="FAILED",
            summary=f"Lock failed: {e}",
            error_code="UNKNOWN"
        )

@router.post("/v1/devices/{device_id}/unlock", response_model=DeviceUnlockResponse, dependencies=[Depends(auth_dep)])
def unlock_device(device_id: str, req: DeviceUnlockRequest):
    """Release exclusive lease for device"""
    try:
        decoded_device_id = unquote(device_id)
        load_job_meta(req.job_id)
        
        released = lease_manager.release_lease(decoded_device_id, req.lease_id)
        return DeviceUnlockResponse(
            status="OK" if released else "FAILED",
            released=released,
            summary=f"Device {decoded_device_id} unlocked" if released else "Invalid or expired lease"
        )
    except Exception as e:
        return DeviceUnlockResponse(
            status="FAILED",
            summary=f"Unlock failed: {e}",
            error_code="UNKNOWN"
        )

@router.post("/v1/devices/{device_id}/exec", response_model=DeviceExecResponse, dependencies=[Depends(auth_dep)])
def exec_device_verb(device_id: str, req: DeviceExecRequest):
    """Execute a capability verb on device"""
    try:
        decoded_device_id = unquote(device_id)
        load_job_meta(req.job_id)
        
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {decoded_device_id}")
            
        # Check lease
        if req.lease_id:
            lease = lease_manager.leases.get(decoded_device_id)
            if not lease or lease.get("lease_id") != req.lease_id:
                return DeviceExecResponse(
                    status="FAILED",
                    device_id=decoded_device_id,
                    verb_id=req.verb_id,
                    summary="Invalid or expired lease",
                    error_code="LEASE_REQUIRED"
                )
        
        append_event(req.job_id, {
            "level": "info",
            "type": "device_exec_started",
            "device_id": decoded_device_id,
            "verb_id": req.verb_id
        })
        
        # In a real modularized app, we'd use a dedicated execution service
        # For now, we'll follow the app.py pattern of using VerbExecutor or ConnectorRuntime
        connector_id = getattr(device, 'connector_manifest', None)
        if connector_id:
            try:
                from device_plane.connector_runtime import execute_capability
                device_ctx = device.to_api_format() if hasattr(device, "to_api_format") else {"device_id": decoded_device_id}
                output, evidence = execute_capability(
                    connector_id=connector_id,
                    verb_id=req.verb_id,
                    job_id=req.job_id,
                    params={**(req.params or {}), "device_id": decoded_device_id},
                    device_ctx=device_ctx
                )
                return DeviceExecResponse(
                    status="OK" if output.get("status", "OK") in ("OK", "DONE") else "FAILED",
                    device_id=decoded_device_id,
                    verb_id=req.verb_id,
                    result=output.get("output", output),
                    summary=output.get("summary", "Execution completed")
                )
            except ImportError:
                pass
                
        # Fallback to VerbExecutor
        from device_plane.utils.verb_executor import VerbExecutor
        executor = VerbExecutor()
        exec_result = executor.execute_verb(req.verb_id, req.job_id, {**req.params, "device_id": decoded_device_id})
        
        return DeviceExecResponse(
            status="OK" if exec_result.status == "OK" else "FAILED",
            device_id=decoded_device_id,
            verb_id=req.verb_id,
            result=exec_result.output if exec_result.output else {},
            summary=exec_result.summary or "Execution completed"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceExecResponse(
            status="FAILED",
            device_id=device_id,
            verb_id=req.verb_id,
            summary=f"Execution failed: {e}",
            error_code="UNKNOWN"
        )

@router.post("/v1/devices/{device_id}/fix", response_model=DeviceFixResponse, dependencies=[Depends(auth_dep)])
def fix_device(device_id: str, req: DeviceFixRequest):
    """Run a fix playbook on device"""
    try:
        from urllib.parse import unquote
        decoded_device_id = unquote(device_id)
        load_job_meta(req.job_id)
        
        from device_plane.device_manager import get_device_manager
        from device_plane.utils.playbook_loader import get_loader
        from device_plane.utils.playbook_executor import PlaybookExecutor
        
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            return DeviceFixResponse(
                status="FAILED",
                playbook_id="",
                summary=f"Device not found: {decoded_device_id}"
            )
        
        # Use device_class from API format (canonical)
        if hasattr(device, 'to_api_format'):
            api_device = device.to_api_format()
            device_class = api_device.get("device_class")
        else:
            # Fallback if device object is simpler
            device_class = getattr(device, 'device_class', None) or (device.get('device_class') if isinstance(device, dict) else None)
        
        # Auto-select playbook if not specified
        playbook_id = req.playbook_id
        if not playbook_id:
            if not device_class:
                return DeviceFixResponse(
                    status="FAILED",
                    playbook_id="",
                    summary="Could not determine device class for auto-selection"
                )
            loader = get_loader()
            playbooks = loader.get_playbooks_by_device_class(device_class)
            if playbooks:
                playbook_id = playbooks[0].id
            else:
                return DeviceFixResponse(
                    status="FAILED",
                    playbook_id="",
                    summary=f"No playbook found for device class: {device_class}"
                )
        
        # Emit events
        append_event(req.job_id, {
            "level": "info",
            "type": "device_fix_started",
            "device_id": decoded_device_id,
            "playbook_id": playbook_id
        })
        
        # Merge args into parameters if provided
        params = dict(req.parameters or {})
        if hasattr(req, 'args') and req.args:
            params.update(req.args)
        
        # Execute playbook
        executor = PlaybookExecutor()
        result = executor.execute_playbook(playbook_id, req.job_id, params)
        
        # Emit step events
        if hasattr(result, 'step_results'):
            for step_id, step_result in result.step_results.items():
                append_event(req.job_id, {
                    "level": "info",
                    "type": "device_fix_step",
                    "device_id": decoded_device_id,
                    "playbook_id": playbook_id,
                    "step_id": step_id,
                    "success": step_result.get("success", False)
                })
        
        status = "OK" if getattr(result, 'success', True) else "FAILED"
        summary = getattr(result, 'summary', "Fix completed")
        
        return DeviceFixResponse(
            status=status,
            playbook_id=playbook_id,
            summary=summary
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to fix device {device_id}")
        return DeviceFixResponse(
            status="FAILED",
            playbook_id=req.playbook_id or "",
            summary=f"Fix failed: {str(e)}"
        )

@router.get("/v1/devices/{device_id}/capabilities", response_model=DeviceCapabilitiesResponse, dependencies=[Depends(auth_dep)])
def get_device_capabilities(device_id: str, job_id: str):
    """Get device capabilities (verbs)"""
    try:
        decoded_device_id = unquote(device_id)
        load_job_meta(job_id)
        
        from device_plane.device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {decoded_device_id}")
            
        capabilities = []
        if hasattr(device, 'capabilities'):
            capabilities = device.capabilities
        elif isinstance(device, dict):
            capabilities = device.get('capabilities', [])
            
        return DeviceCapabilitiesResponse(
            status="OK",
            device_id=decoded_device_id,
            capabilities=[{"verb_id": c} if isinstance(c, str) else c for c in capabilities],
            summary=f"Found {len(capabilities)} capabilities",
            count=len(capabilities)
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceCapabilitiesResponse(
            status="FAILED",
            device_id=device_id,
            summary=f"Failed to get capabilities: {e}",
            error_code="UNKNOWN"
        )
