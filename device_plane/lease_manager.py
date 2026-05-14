import time
import uuid
from typing import Dict, Any, Optional

class DeviceLeaseManager:
    """Manage temporary exclusive access to devices"""
    def __init__(self):
        self.leases: Dict[str, Dict[str, Any]] = {}  # device_id -> lease info
    
    def acquire_lease(self, device_id: str, job_id: str, ttl_sec: int = 120, wait: bool = False) -> Optional[Dict[str, Any]]:
        """Acquire lease for device"""
        # Check if device is already leased
        if device_id in self.leases:
            lease = self.leases[device_id]
            expires_at = lease.get("expires_at", 0)
            if time.time() < expires_at:
                if wait:
                    # Wait for lease to expire
                    wait_time = expires_at - time.time()
                    time.sleep(min(wait_time, 30))  # Max wait 30s
                else:
                    return None  # Device is locked
        
        # Create new lease
        lease_id = str(uuid.uuid4())
        lease = {
            "lease_id": lease_id,
            "device_id": device_id,
            "job_id": job_id,
            "expires_at": time.time() + ttl_sec,
            "holder": job_id
        }
        self.leases[device_id] = lease
        return lease
    
    def release_lease(self, device_id: str, lease_id: str) -> bool:
        """Release lease"""
        if device_id in self.leases:
            lease = self.leases[device_id]
            if lease.get("lease_id") == lease_id:
                del self.leases[device_id]
                return True
        return False

# Global instance
lease_manager = DeviceLeaseManager()
