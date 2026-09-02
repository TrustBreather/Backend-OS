"""
Safe Mode Support - Enable service to run in Windows Safe Mode (Network)

NOTE: This is a thin shim for backward compatibility.
The actual implementation is in connectors/host.windows.safe_mode/safe_mode_support.py
"""
import os
import sys
import pathlib

# Import from host pack (platform-specific implementation)
_HOST_PACK_LOADED = False

try:
    # Try to import from host pack first
    # Handle case where __file__ might be None (e.g., when imported via importlib)
    # FIX: Use sys.executable.parent for frozen mode (service/exe), not cwd
    if getattr(sys, 'frozen', False):
        # Running as exe/service - use exe directory
        base_dir = pathlib.Path(sys.executable).parent
    elif __file__:
        # Running as script - use script directory
        base_dir = pathlib.Path(__file__).parent.parent
    else:
        # Fallback: try sys.path[0] (usually script directory) or current working directory
        if sys.path and sys.path[0]:
            base_dir = pathlib.Path(sys.path[0])
        else:
            base_dir = pathlib.Path.cwd()
    
    host_pack_path = base_dir / "connectors" / "host.windows.safe_mode"
    if (host_pack_path / "safe_mode_support.py").exists():
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "host_safe_mode_support",
            host_pack_path / "safe_mode_support.py"
        )
        if spec is None or spec.loader is None:
            raise ImportError("Failed to create spec for host pack")
        
        host_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(host_module)
        
        # Re-export all functions from host pack
        check_admin = host_module.check_admin
        get_boot_mode = host_module.get_boot_mode
        is_safe_mode = host_module.is_safe_mode
        register_service_safe_mode = host_module.register_service_safe_mode
        register_safe_mode_service = host_module.register_safe_mode_service
        unregister_service_safe_mode = host_module.unregister_service_safe_mode
        unregister_safe_mode_service = host_module.unregister_safe_mode_service
        is_service_whitelisted = host_module.is_service_whitelisted
        # These functions may not exist in host pack, so check before re-exporting
        if hasattr(host_module, 'register_both_modes'):
            register_both_modes = host_module.register_both_modes
        if hasattr(host_module, 'unregister_both_modes'):
            unregister_both_modes = host_module.unregister_both_modes
        
        _HOST_PACK_LOADED = True
    else:
        raise ImportError("Host pack not found")
except (ImportError, Exception) as e:
    # Fallback to local implementation (for backward compatibility during migration)
    # Only define fallback functions if host pack was not loaded
    # Only set to False if it wasn't already set to True (to avoid overwriting on re-import)
    if not _HOST_PACK_LOADED:
        _HOST_PACK_LOADED = False
        # Log error for debugging (can be disabled in production)
        import os
        if os.environ.get('DEBUG_SAFE_MODE_SHIM', '').lower() in ('1', 'true', 'yes'):
            import traceback
            print(f"[WARN] Failed to load host pack, using fallback: {type(e).__name__}: {e}")
            traceback.print_exc()

def discover(config=None):
    """
    Custom discovery entrypoint for host.windows.safemode.
    Fail-closed: on any error, return [] (no devices).
    """
    try:
        cfg = config or {}
        device_id = cfg.get("device_id") or "host.windows.safemode:local"
        connection_type = cfg.get("connection_type") or "local"

        computer_name = os.environ.get("COMPUTERNAME") or None
        name = cfg.get("name") or (f"Windows Host ({computer_name})" if computer_name else "Windows Host (Safe Mode)")

        metadata = dict(cfg.get("metadata") or {})
        metadata.setdefault("discovery_method", "custom")
        metadata.setdefault("host_pack_loaded", _HOST_PACK_LOADED)
        if computer_name:
            metadata.setdefault("computer_name", computer_name)

        return [{
            "device_id": device_id,
            "device_type": "host",
            "connection_type": connection_type,
            "name": name,
            "manufacturer": "Microsoft",
            "model": None,
            "serial": computer_name,
            "metadata": metadata,
        }]
    except Exception:
        return []

# Define fallback implementations ONLY if host pack was not loaded
if not _HOST_PACK_LOADED:
    def check_admin():
        """Check if running as administrator"""
        try:
            import ctypes
            return ctypes.windll.shell32.IsUserAnAdmin() != 0
        except:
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
        except:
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
            except:
                return "normal"

    def is_safe_mode() -> bool:
        """Detect if running in Safe Mode (including Safe Mode with Networking)"""
        mode = get_boot_mode()
        return mode != "normal"

    def register_service_safe_mode(service_name: str = "GPTAgentService", mode: str = "Network"):
        r"""
        Register service to run in Safe Mode using subkey (correct format)
        
        Creates: HKLM\SYSTEM\CurrentControlSet\Control\SafeBoot\{mode}\{service_name}
        Sets default value = "Service"
        
        Args:
            service_name: Service name (default: GPTAgentService)
            mode: "Network" or "Minimal" (default: Network)
        
        Returns:
            True if successful, False otherwise
        """
        if not check_admin():
            print("ERROR: Administrator privileges required")
            return False
        
        try:
            import winreg
            
            # Create subkey path: SafeBoot\{mode}\{service_name}
            parent_path = r"SYSTEM\CurrentControlSet\Control\SafeBoot" + "\\" + mode
            parent_key = winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, parent_path)
            
            # Create subkey for service
            service_key = winreg.CreateKey(parent_key, service_name)
            
            # Set default value = "Service" (REG_SZ)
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
        """
        Remove service from Safe Mode whitelist by deleting subkey
        
        Args:
            service_name: Service name (default: GPTAgentService)
            mode: "Network" or "Minimal" (default: Network)
        
        Returns:
            True if successful, False otherwise
        """
        if not check_admin():
            print("ERROR: Administrator privileges required")
            return False
        
        try:
            import winreg
            
            parent_path = r"SYSTEM\CurrentControlSet\Control\SafeBoot" + "\\" + mode
            parent_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, parent_path, 0, winreg.KEY_WRITE)
            
            try:
                # Delete subkey (not value)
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
        
        Args:
            service_name: Service name (default: GPTAgentService)
            mode: "Network" or "Minimal" (default: Network)
        
        Returns:
            True if whitelisted, False otherwise
        """
        try:
            import winreg
            
            parent_path = r"SYSTEM\CurrentControlSet\Control\SafeBoot" + "\\" + mode
            parent_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, parent_path, 0, winreg.KEY_READ)
            
            try:
                service_key = winreg.OpenKey(parent_key, service_name, 0, winreg.KEY_READ)
                try:
                    # Check default value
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
        except:
            return False

    def register_both_modes(service_name: str = "GPTAgentService"):
        """
        Register service for both Safe Mode Network and Minimal
        
        Args:
            service_name: Service name (default: GPTAgentService)
        
        Returns:
            True if both registered successfully, False otherwise
        """
        network_ok = register_service_safe_mode(service_name, "Network")
        minimal_ok = register_service_safe_mode(service_name, "Minimal")
        return network_ok and minimal_ok


    def unregister_both_modes(service_name: str = "GPTAgentService"):
        """
        Unregister service from both Safe Mode Network and Minimal
        
        Args:
            service_name: Service name (default: GPTAgentService)
        
        Returns:
            True if both unregistered successfully, False otherwise
        """
        network_ok = unregister_service_safe_mode(service_name, "Network")
        minimal_ok = unregister_service_safe_mode(service_name, "Minimal")
        return network_ok and minimal_ok

# Ensure register_both_modes and unregister_both_modes are defined even if not in host pack
# (These are convenience functions that may not exist in host pack)
if not _HOST_PACK_LOADED or not hasattr(sys.modules.get(__name__, None), 'register_both_modes'):
    def register_both_modes(service_name: str = "GPTAgentService"):
        """Register service for both Safe Mode Network and Minimal"""
        network_ok = register_service_safe_mode(service_name, "Network")
        minimal_ok = register_service_safe_mode(service_name, "Minimal")
        return network_ok and minimal_ok

if not _HOST_PACK_LOADED or not hasattr(sys.modules.get(__name__, None), 'unregister_both_modes'):
    def unregister_both_modes(service_name: str = "GPTAgentService"):
        """Unregister service from both Safe Mode Network and Minimal"""
        network_ok = unregister_service_safe_mode(service_name, "Network")
        minimal_ok = unregister_service_safe_mode(service_name, "Minimal")
        return network_ok and minimal_ok


def main():
    """Main entry point"""
    import sys
    import argparse
    
    parser = argparse.ArgumentParser(
        description="Safe Mode Support - Register/unregister service for Windows Safe Mode"
    )
    parser.add_argument(
        "command",
        choices=["register", "unregister", "check", "verify"],
        help="Command to execute"
    )
    parser.add_argument(
        "--mode",
        choices=["Network", "Minimal", "both"],
        default="Network",
        help="Safe Mode type to register (default: Network, 'both' for Network+Minimal)"
    )
    parser.add_argument(
        "--service",
        default="GPTAgentService",
        help="Service name (default: GPTAgentService)"
    )
    
    args = parser.parse_args()
    
    if args.command == "register":
        if args.mode == "both":
            register_both_modes(args.service)
        else:
            register_service_safe_mode(args.service, args.mode)
    elif args.command == "unregister":
        if args.mode == "both":
            unregister_both_modes(args.service)
        else:
            unregister_service_safe_mode(args.service, args.mode)
    elif args.command == "check":
        boot_mode = get_boot_mode()
        print(f"Boot Mode: {boot_mode}")
        safe_mode = is_safe_mode()
        print(f"Safe Mode: {safe_mode}")
        admin = check_admin()
        print(f"Admin: {admin}")
        
        # Check whitelist status for both modes
        network_whitelisted = is_service_whitelisted(args.service, "Network")
        minimal_whitelisted = is_service_whitelisted(args.service, "Minimal")
        print(f"Whitelisted (Network): {network_whitelisted}")
        print(f"Whitelisted (Minimal): {minimal_whitelisted}")
    elif args.command == "verify":
        network_whitelisted = is_service_whitelisted(args.service, "Network")
        minimal_whitelisted = is_service_whitelisted(args.service, "Minimal")
        print(f"Service '{args.service}' whitelisted (Network): {network_whitelisted}")
        print(f"Service '{args.service}' whitelisted (Minimal): {minimal_whitelisted}")
        
        if network_whitelisted and minimal_whitelisted:
            print("✅ Service registered for both Safe Mode Network and Minimal")
        elif network_whitelisted:
            print("⚠️  Service registered for Safe Mode Network only")
        elif minimal_whitelisted:
            print("⚠️  Service registered for Safe Mode Minimal only")
        else:
            print("❌ Service not registered for any Safe Mode")

if __name__ == '__main__':
    main()

