#!/usr/bin/env python3
"""Stop server đang chạy trên port 3210"""
import subprocess
import sys
import os

def find_process_on_port(port):
    """Tìm process đang dùng port"""
    try:
        # Windows: netstat -ano | findstr :3210
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True
        )
        
        for line in result.stdout.split('\n'):
            if f':{port}' in line and 'LISTENING' in line:
                parts = line.split()
                if len(parts) >= 5:
                    pid = parts[-1]
                    return int(pid)
        return None
    except:
        return None

def kill_process(pid):
    """Kill process by PID"""
    try:
        if sys.platform == 'win32':
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=True)
            return True
        else:
            subprocess.run(["kill", "-9", str(pid)], check=True)
            return True
    except:
        return False

def main():
    port = 3210
    print(f"🔍 Đang tìm process trên port {port}...")
    
    pid = find_process_on_port(port)
    
    if pid:
        print(f"✅ Tìm thấy process PID: {pid}")
        
        # Kiểm tra process name
        try:
            import psutil
            proc = psutil.Process(pid)
            proc_name = proc.name().lower()
            print(f"   Process: {proc.name()}")
            print(f"   Command: {' '.join(proc.cmdline())}")
            
            allowed_names = ['python.exe', 'python', 'python3.exe', 'python3', 'uvicorn.exe', 'uvicorn']
            if proc_name not in allowed_names:
                print(f"❌ Cảnh báo: Process {proc_name} không nằm trong danh sách an toàn để kill.")
                return False
        except Exception as e:
            print(f"❌ Không thể kiểm tra độ an toàn của process: {e}")
            return False
        
        # Auto-stop without confirmation (for automation)
        print(f"🛑 Đang stop process {pid}...")
        if kill_process(pid):
            print(f"✅ Đã stop process {pid}")
            return True
        else:
            print(f"❌ Không thể stop process {pid}")
            return False
    else:
        print(f"ℹ️  Không tìm thấy process nào trên port {port}")

if __name__ == "__main__":
    main()
