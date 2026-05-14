"""
Uninstall GPT Agent Windows Service
"""
import os
import sys
import subprocess

def check_admin():
    """Check if running as administrator"""
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except:
        return False

def main():
    """Uninstall service"""
    print("=" * 60)
    print("GPT Agent - Uninstall Windows Service")
    print("=" * 60)
    print()
    
    # Check admin
    if not check_admin():
        print("❌ ERROR: Administrator privileges required")
        print("   Please run this script as Administrator")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    # Check if service is running
    try:
        result = subprocess.run(
            ['sc', 'query', 'GPTAgentService'],
            capture_output=True,
            text=True
        )
        if 'RUNNING' in result.stdout:
            print("Service is running. Stopping...")
            subprocess.run(['net', 'stop', 'GPTAgentService'], check=False)
            import time
            time.sleep(2)
    except:
        pass
    
    # Uninstall service
    try:
        import win32serviceutil
        
        print("Uninstalling service...")
        win32serviceutil.RemoveService("GPTAgentService")
        
        print()
        print("✅ Service uninstalled successfully!")
        print()
        
    except Exception as e:
        print(f"❌ ERROR: Failed to uninstall service: {e}")
        import traceback
        traceback.print_exc()
        input("\nPress Enter to exit...")
        sys.exit(1)

if __name__ == '__main__':
    main()

