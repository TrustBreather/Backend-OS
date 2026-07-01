"""
Safe Mode Support - Enable service to run in Windows Safe Mode (Network)
Host capability connector for Windows platform
"""
import os
import sys
import pathlib
import subprocess

def check_admin():
    """Check if running as administrator"""
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:  # noqa: BLE001 — broad catch intentional
        return False

def get_boot_mode() -> str:
    """
    Detect boot mode using GetSystemMetrics(SM_CLEANBOOT)
    
    Returns:
        "normal" | "safe_minimal" | "safe_network"
    """
    try:
        import ctypes
        SM_CLEANBOOT = 67
        clean_boot = ctypes.windll.user32.GetSystemMetrics(SM_CLEANBOOT)
        
        if clean_boot == 0:
            return "normal"
        elif clean_boot == 1:
            return "safe_minimal"
        elif clean_boot == 2:
            return "safe_network"
        else:
            return "normal"  # Unknown, assume normal
    except Exception:  # noqa: BLE001 — broad catch intentional
        # Fallback to registry check
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\SafeBoot\Option"
            )
            try:
                value, _ = winreg.QueryValueEx(key, "OptionValue")
                if value == 1:
                    return "safe_minimal"
                elif value == 2:
                    return "safe_network"
                else:
                    return "normal"
            except FileNotFoundError:
                return "normal"
            finally:
                winreg.CloseKey(key)
        except Exception:  # noqa: BLE001 — broad catch intentional
            return "normal"


def is_safe_mode() -> bool:
    """Detect if running in Safe Mode (including Safe Mode with Networking)"""
    mode = get_boot_mode()
    return mode != "normal"

def register_service_safe_mode(service_name: str = "GPTAgentService", mode: str = "Network"):
    """
    Register service to run in Safe Mode using subkey (correct format)
    
    Creates: HKLM\\SYSTEM\\CurrentControlSet\\Control\\SafeBoot\\{mode}\\{service_name}
    Sets default value = "Service"
    """
    if not check_admin():
        print("ERROR: Administrator privileges required")
        return False
    
    try:
        import winreg
        
        parent_path = r"SYSTEM\CurrentControlSet\Control\SafeBoot" + "\\" + mode
        parent_key = winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, parent_path)
        
        service_key = winreg.CreateKey(parent_key, service_name)
        winreg.SetValueEx(service_key, "", 0, winreg.REG_SZ, "Service")
        
        winreg.CloseKey(service_key)
        winreg.CloseKey(parent_key)
        
        print(f"[OK] Service '{service_name}' registered for Safe Mode ({mode})")
        return True
    except Exception as e:
        print(f"[ERROR] Failed to register Safe Mode service: {e}")
        return False

def register_safe_mode_service(service_name: str = "GPTAgentService", mode: str = "Network"):
    """Legacy wrapper - register GPTAgentService for Safe Mode (Network)"""
    return register_service_safe_mode(service_name, mode)

def unregister_service_safe_mode(service_name: str = "GPTAgentService", mode: str = "Network"):
    """Remove service from Safe Mode whitelist by deleting subkey"""
    if not check_admin():
        print("ERROR: Administrator privileges required")
        return False
    
    try:
        import winreg
        
        parent_path = r"SYSTEM\CurrentControlSet\Control\SafeBoot" + "\\" + mode
        parent_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, parent_path, 0, winreg.KEY_WRITE)
        
        try:
            winreg.DeleteKey(parent_key, service_name)
            print(f"[OK] Service '{service_name}' unregistered from Safe Mode ({mode})")
        except FileNotFoundError:
            print(f"Service '{service_name}' not registered in Safe Mode ({mode})")
        finally:
            winreg.CloseKey(parent_key)
        
        return True
    except Exception as e:
        print(f"[ERROR] Failed to unregister Safe Mode service: {e}")
        return False

def unregister_safe_mode_service(service_name: str = "GPTAgentService", mode: str = "Network"):
    """Legacy wrapper - unregister GPTAgentService from Safe Mode"""
    return unregister_service_safe_mode(service_name, mode)

def is_service_whitelisted(service_name: str = "GPTAgentService", mode: str = "Network") -> bool:
    """
    Verify that service is whitelisted in Safe Mode registry
    
    Checks if subkey exists and default value = "Service"
    """
    try:
        import winreg
        
        parent_path = r"SYSTEM\CurrentControlSet\Control\SafeBoot" + "\\" + mode
        parent_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, parent_path, 0, winreg.KEY_READ)
        
        try:
            service_key = winreg.OpenKey(parent_key, service_name, 0, winreg.KEY_READ)
            try:
                value, _ = winreg.QueryValueEx(service_key, "")
                winreg.CloseKey(service_key)
                winreg.CloseKey(parent_key)
                return value == "Service"
            except FileNotFoundError:
                winreg.CloseKey(service_key)
                winreg.CloseKey(parent_key)
                return False
        except FileNotFoundError:
            winreg.CloseKey(parent_key)
            return False
    except Exception:  # noqa: BLE001 — broad catch intentional
        return False

def main():
    """Main entry point"""
    import sys
    
    if len(sys.argv) < 2:
        print("Usage: python safe_mode_support.py [register|unregister|check]")
        sys.exit(1)
    
    command = sys.argv[1].lower()
    
    if command == "register":
        register_safe_mode_service()
    elif command == "unregister":
        unregister_safe_mode_service()
    elif command == "check":
        safe_mode = is_safe_mode()
        print(f"Safe Mode: {safe_mode}")
        admin = check_admin()
        print(f"Admin: {admin}")
    else:
        print(f"Unknown command: {command}")

def boot_to_safe_mode_network(delay_sec: int = 10) -> bool:
    """
    Set BCD to boot into Safe Mode Network and schedule reboot
    
    WARNING: System will reboot after delay_sec seconds
    
    Returns:
        True if BCD was set successfully
    """
    if not check_admin():
        print("ERROR: Administrator privileges required")
        return False
    
    try:
        # Set BCD to safeboot network
        result = subprocess.run(
            ['bcdedit', '/set', '{current}', 'safeboot', 'network'],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode != 0:
            print(f"[ERROR] Failed to set BCD: {result.stderr}")
            return False
        
        # Schedule reboot
        subprocess.run(
            ['shutdown', '/r', '/t', str(delay_sec), '/c', 'Rebooting to Safe Mode Network...'],
            timeout=5
        )
        
        print(f"[OK] BCD set to Safe Mode Network. System will reboot in {delay_sec} seconds.")
        return True
    except Exception as e:
        print(f"[ERROR] Failed to boot to Safe Mode Network: {e}")
        return False

def verify_after_boot() -> dict:
    """
    Verify service, backend, and ngrok tunnel after booting into Safe Mode Network
    
    Returns:
        Dict with boot_mode, service_running, backend_accessible, ngrok_active
    """
    result = {
        "boot_mode": get_boot_mode(),
        "service_running": False,
        "backend_accessible": False,
        "ngrok_active": False
    }
    
    # Check service status
    try:
        service_result = subprocess.run(
            ['powershell', '-NoProfile', '-Command', 
             'Get-Service -Name GPTAgentService | Select-Object Status | ConvertTo-Json'],
            capture_output=True,
            text=True,
            timeout=5
        )
        if service_result.returncode == 0:
            import json
            service_data = json.loads(service_result.stdout)
            result["service_running"] = service_data.get("Status") == "Running"
    except Exception:  # noqa: BLE001 — broad catch intentional
        pass
    
    # Check backend health
    try:
        import urllib.request
        response = urllib.request.urlopen('http://localhost:3210/health', timeout=5)
        if response.status == 200:
            result["backend_accessible"] = True
    except Exception:  # noqa: BLE001 — broad catch intentional
        pass
    
    # Check ngrok
    try:
        import urllib.request
        response = urllib.request.urlopen('http://127.0.0.1:4040/api/tunnels', timeout=5)
        if response.status == 200:
            result["ngrok_active"] = True
    except Exception:  # noqa: BLE001 — broad catch intentional
        pass
    
    return result

def rollback_to_normal_mode(delay_sec: int = 10) -> bool:
    """
    Remove Safe Mode boot setting and schedule reboot to normal mode
    
    WARNING: System will reboot after delay_sec seconds
    
    Returns:
        True if BCD was cleared successfully
    """
    if not check_admin():
        print("ERROR: Administrator privileges required")
        return False
    
    try:
        # Clear BCD safeboot setting
        result = subprocess.run(
            ['bcdedit', '/deletevalue', '{current}', 'safeboot'],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode != 0:
            print(f"[ERROR] Failed to clear BCD: {result.stderr}")
            return False
        
        # Schedule reboot
        subprocess.run(
            ['shutdown', '/r', '/t', str(delay_sec), '/c', 'Rebooting to Normal Mode...'],
            timeout=5
        )
        
        print(f"[OK] BCD cleared. System will reboot to Normal Mode in {delay_sec} seconds.")
        return True
    except Exception as e:
        print(f"[ERROR] Failed to rollback to Normal Mode: {e}")
        return False

if __name__ == '__main__':
    main()

