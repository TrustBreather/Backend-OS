from fastapi import APIRouter, Depends, Request
from typing import Any, Dict
from api.deps import auth_dep
from api.models import (
    DeviceScanRequest, DeviceScanResponse, DeviceInfoResponse, DeviceConnectRequest, DeviceConnectResponse,
    DeviceDisconnectRequest, DeviceDisconnectResponse, DeviceDiagnoseRequest, DeviceDiagnoseResponse,
    DeviceLockRequest, DeviceLockResponse, DeviceUnlockRequest, DeviceUnlockResponse, DeviceExecRequest,
    DeviceExecResponse, DeviceFixRequest, DeviceFixResponse
)
from core.device_service_client import device_client

router = APIRouter(tags=["Devices"])

@router.post("/v1/devices/scan", response_model=DeviceScanResponse, dependencies=[Depends(auth_dep)])
async def scan_devices(req: DeviceScanRequest):
    res = await device_client.forward_request("POST", "/v1/devices/scan", json_data=req.model_dump())
    return DeviceScanResponse(**res)

@router.get("/v1/devices/list", response_model=DeviceScanResponse, dependencies=[Depends(auth_dep)])
async def list_devices(job_id: str):
    res = await device_client.forward_request("GET", "/v1/devices/list", params={"job_id": job_id})
    return DeviceScanResponse(**res)

@router.get("/v1/devices/{device_id}", response_model=DeviceInfoResponse, dependencies=[Depends(auth_dep)])
async def get_device_info(device_id: str):
    res = await device_client.forward_request("GET", f"/v1/devices/{device_id}")
    return DeviceInfoResponse(**res)

@router.post("/v1/devices/{device_id}/connect", response_model=DeviceConnectResponse, dependencies=[Depends(auth_dep)])
async def connect_device(device_id: str, req: DeviceConnectRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/connect", json_data=req.model_dump())
    return DeviceConnectResponse(**res)

@router.post("/v1/devices/{device_id}/disconnect", response_model=DeviceDisconnectResponse, dependencies=[Depends(auth_dep)])
async def disconnect_device(device_id: str, req: DeviceDisconnectRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/disconnect", json_data=req.model_dump())
    return DeviceDisconnectResponse(**res)

@router.post("/v1/devices/{device_id}/diagnose", response_model=DeviceDiagnoseResponse, dependencies=[Depends(auth_dep)])
async def diagnose_device(device_id: str, req: DeviceDiagnoseRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/diagnose", json_data=req.model_dump())
    return DeviceDiagnoseResponse(**res)

@router.post("/v1/devices/{device_id}/lock", response_model=DeviceLockResponse, dependencies=[Depends(auth_dep)])
async def lock_device(device_id: str, req: DeviceLockRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/lock", json_data=req.model_dump())
    return DeviceLockResponse(**res)

@router.post("/v1/devices/{device_id}/unlock", response_model=DeviceUnlockResponse, dependencies=[Depends(auth_dep)])
async def unlock_device(device_id: str, req: DeviceUnlockRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/unlock", json_data=req.model_dump())
    return DeviceUnlockResponse(**res)

@router.post("/v1/devices/{device_id}/exec", response_model=DeviceExecResponse, dependencies=[Depends(auth_dep)])
async def exec_device(device_id: str, req: DeviceExecRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/exec", json_data=req.model_dump())
    return DeviceExecResponse(**res)

@router.post("/v1/devices/{device_id}/fix", response_model=DeviceFixResponse, dependencies=[Depends(auth_dep)])
async def fix_device(device_id: str, req: DeviceFixRequest):
    res = await device_client.forward_request("POST", f"/v1/devices/{device_id}/fix", json_data=req.model_dump())
    return DeviceFixResponse(**res)
