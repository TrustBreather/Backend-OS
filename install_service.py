"""
Install GPT Agent as Windows Service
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
    except:
        return False

def check_pywin32():
    """Check if pywin32 is installed"""
    try:
        import win32serviceutil
        return True
    except ImportError:
        return False

def get_service_script_path():
    """Get path to service_wrapper.py"""
    if getattr(sys, 'frozen', False):
        return sys.executable
    else:
        return pathlib.Path(__file__).parent / "service_wrapper.py"

def main():
    """Install service"""
    print("=" * 60)
    print("GPT Agent - Install Windows Service")
    print("=" * 60)
    print()
    
    # Check admin
    if not check_admin():
        print("❌ ERROR: Administrator privileges required")
        print("   Please run this script as Administrator")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    # Check pywin32
    if not check_pywin32():
        print("❌ ERROR: pywin32 is not installed")
        print("   Install with: pip install pywin32")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    # Get service script path
    service_script = get_service_script_path()
    if not service_script.exists() and not getattr(sys, 'frozen', False):
        print(f"❌ ERROR: service_wrapper.py not found at {service_script}")
        input("Press Enter to exit...")
        sys.exit(1)
    
    print(f"Service script: {service_script}")
    print()
    
    # Install service using HandleCommandLine (correct method)
    try:
        import win32serviceutil
        from service_wrapper import GPTAgentService
        
        print("Installing service...")
        # Use HandleCommandLine which properly registers the service class
        win32serviceutil.HandleCommandLine(GPTAgentService)
        
        print()
        print("✅ Service installed successfully!")
        print()
        print("Service commands:")
        print("  Start:   net start GPTAgentService")
        print("  Stop:    net stop GPTAgentService")
        print("  Remove:  python service_wrapper.py remove")
        print("  Or use:  python uninstall_service.py")
        print()
        
        # Ask if user wants to start service now
        response = input("Start service now? (y/n): ").strip().lower()
        if response == 'y':
            print("Starting service...")
            subprocess.run(['net', 'start', 'GPTAgentService'], check=True)
            print("✅ Service started!")
        
    except SystemExit:
        # HandleCommandLine calls sys.exit() after install - this is normal
        pass
    except Exception as e:
        print(f"❌ ERROR: Failed to install service: {e}")
        import traceback
        traceback.print_exc()
        input("\nPress Enter to exit...")
        sys.exit(1)

if __name__ == '__main__':
    main()

