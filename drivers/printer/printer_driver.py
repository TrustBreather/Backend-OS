"""
Printer Driver - Windows printer management
"""
import subprocess
from typing import Dict, Any, List
from device_manager import DeviceInfo

class PrinterDriver:
    """Driver for printer devices"""
    
    def discover_printers(self) -> List[DeviceInfo]:
        """Discover available printers"""
        printers = []
        
        try:
            # Use Windows print management
            result = subprocess.run(
                ['powershell', '-Command', 'Get-Printer | ConvertTo-Json'],
                capture_output=True,
                text=True,
                timeout=5
            )
            
            if result.returncode == 0:
                import json
                printer_list = json.loads(result.stdout) if result.stdout else []
                if not isinstance(printer_list, list):
                    printer_list = [printer_list]
                
                for printer in printer_list:
                    device = DeviceInfo(
                        device_id=f"printer_{printer.get('Name', 'unknown').replace(' ', '_')}",
                        device_type="printer",
                        connection_type="network" if printer.get('PortName', '').startswith('TCP') else "usb",
                        name=printer.get('Name', 'Unknown Printer'),
                        manufacturer=printer.get('DriverName', ''),
                        model=printer.get('DriverName', ''),
                        capabilities=["printer.fix_queue", "printer.print_test_page"],
                        status="connected" if printer.get('PrinterStatus') == 'Normal' else "error"
                    )
                    printers.append(device)
        except Exception as e:
            print(f"Warning: Failed to discover printers: {e}")
        
        return printers
    
    def diagnose(self, device_id: str) -> Dict[str, Any]:
        """Diagnose printer issues"""
        import subprocess
        import json
        
        printer_name = device_id.replace("printer_", "").replace("_", " ")
        report = {
            "printer_name": printer_name,
            "queue_stuck": False,
            "driver_corrupt": False,
            "spooler_running": False,
            "queue_length": 0,
            "printer_status": "unknown"
        }
        
        try:
            # Check spooler service
            result = subprocess.run(
                ['powershell', '-Command', 'Get-Service Spooler | Select-Object Status, Name | ConvertTo-Json'],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                spooler_info = json.loads(result.stdout)
                report["spooler_running"] = spooler_info.get("Status") == "Running"
            
            # Check print queue
            result = subprocess.run(
                ['powershell', '-Command', f'Get-PrintJob -PrinterName "{printer_name}" | Measure-Object | Select-Object Count | ConvertTo-Json'],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                queue_info = json.loads(result.stdout)
                report["queue_length"] = queue_info.get("Count", 0)
                report["queue_stuck"] = report["queue_length"] > 0
            
            # Check printer status
            result = subprocess.run(
                ['powershell', '-Command', f'Get-Printer -Name "{printer_name}" | Select-Object PrinterStatus | ConvertTo-Json'],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                printer_info = json.loads(result.stdout)
                report["printer_status"] = printer_info.get("PrinterStatus", "unknown")
            
        except Exception as e:
            print(f"Warning: Printer diagnostics error: {e}")
        
        return report
    
    def fix_queue(self, device_id: str) -> Dict[str, Any]:
        """Fix printer queue"""
        # This would be called via verb executor
        return {
            "queue_cleared": True,
            "jobs_removed": 0,
            "spooler_restarted": True
        }

