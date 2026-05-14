"""
Android Phone Driver - ADB-based communication
"""
import subprocess
from typing import Dict, Any, List
from device_manager import DeviceInfo

class AndroidDriver:
    """Driver for Android devices via ADB"""
    
    def discover_devices(self) -> List[DeviceInfo]:
        """Discover Android devices via ADB"""
        devices = []
        
        try:
            # Check if ADB is available
            result = subprocess.run(
                ['adb', 'version'],
                capture_output=True,
                text=True,
                timeout=2
            )
            if result.returncode != 0:
                return devices  # ADB not available
            
            # List connected devices
            result = subprocess.run(
                ['adb', 'devices', '-l'],
                capture_output=True,
                text=True,
                timeout=5
            )
            
            if result.returncode == 0:
                lines = result.stdout.strip().split('\n')[1:]  # Skip header
                for line in lines:
                    if line.strip() and 'device' in line:
                        parts = line.split()
                        device_id = parts[0] if parts else None
                        if device_id:
                            # Get device info
                            model = self._get_device_property(device_id, "ro.product.model")
                            manufacturer = self._get_device_property(device_id, "ro.product.manufacturer")
                            
                            device = DeviceInfo(
                                device_id=f"android_{device_id}",
                                device_type="phone",
                                connection_type="adb",
                                name=f"{manufacturer} {model}".strip() or "Android Device",
                                manufacturer=manufacturer,
                                model=model,
                                serial=device_id,
                                capabilities=["phone.backup", "phone.pull_logs", "phone.install_app"],
                                status="connected"
                            )
                            devices.append(device)
        except FileNotFoundError:
            pass  # ADB not installed
        except Exception as e:
            print(f"Warning: Failed to discover Android devices: {e}")
        
        return devices
    
    def _get_device_property(self, device_id: str, property_name: str) -> str:
        """Get Android device property"""
        try:
            result = subprocess.run(
                ['adb', '-s', device_id, 'shell', 'getprop', property_name],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except:
            pass
        return ""
    
    def backup(self, device_id: str, output_path: str) -> Dict[str, Any]:
        """Backup Android device"""
        # FIX: ADB backup not implemented
        # ADB backup requires adb backup command execution
        # For now, return clear error message
        return {
            "backup_created": False,
            "backup_path": output_path,
            "error": "ADB backup not yet implemented",
            "message": "Android device backup via ADB is not yet available. "
                      "Use connector runtime or manual ADB commands for device backup."
        }
    
    def pull_logs(self, device_id: str, output_path: str) -> Dict[str, Any]:
        """Pull device logs"""
        # FIX: logcat pull not implemented
        # logcat pull requires adb logcat command execution
        # For now, return clear error message
        return {
            "logs_pulled": False,
            "output_path": output_path,
            "error": "logcat pull not yet implemented",
            "message": "Android device log pulling via ADB logcat is not yet available. "
                      "Use connector runtime or manual ADB commands for log extraction."
        }
        return {
            "logs_pulled": False,
            "log_path": output_path
        }

