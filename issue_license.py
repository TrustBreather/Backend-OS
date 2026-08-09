import sys
import time
import argparse
from pathlib import Path

# Thêm đường dẫn tới thư viện phát hành license
sys.path.insert(0, r"C:\Users\NCO\OneDrive\Desktop\tools\license-generator")

try:
    from backend.license.issuer import create_license, save_license, load_private_key
except ImportError:
    print("Lỗi: Không thể import 'backend.license.issuer'. Hãy kiểm tra lại đường dẫn tới license-generator.")
    sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Tạo license chuẩn có chữ ký cho khách hàng")
    parser.add_argument("--hdid", required=True, help="Hardware ID (HDID) của máy khách")
    parser.add_argument("--customer", required=True, help="Tên khách hàng hoặc email")
    parser.add_argument("--days", type=int, default=365, help="Thời hạn license (mặc định: 365 ngày)")
    parser.add_argument("--out", default="customer_license.json", help="Tên file đầu ra (mặc định: customer_license.json)")
    
    args = parser.parse_args()
    
    # Dùng đường dẫn tương đối để file luôn chạy đúng dù repo bị di chuyển
    private_key_path = Path(__file__).parent / "license_private_key.pem"
    
    if not private_key_path.exists():
        print(f"Lỗi: Không tìm thấy private key tại {private_key_path}")
        sys.exit(1)
        
    private_key = load_private_key(str(private_key_path))

    expires_at = int(time.time()) + args.days * 24 * 3600
    license_id = f"lic-{int(time.time())}"
    
    features = {
        "share_enabled": True,
        "pro_templates": True
    }

    print(f"[*] Đang tạo license cho khách hàng: {args.customer}")
    print(f"[*] HDID: {args.hdid}")
    
    license_data = create_license(
        hdid=args.hdid,
        customer=args.customer,
        expires_at=expires_at,
        private_key=private_key,
        license_id=license_id,
        features=features,
        max_devices=1,
        notes=f"Generated for {args.customer}"
    )

    save_license(license_data, args.out)
    print(f"\n[+] Thành công! File license đã được lưu tại: {args.out}")
    print(f"[-] Thời hạn: {args.days} ngày")
    print(f"[-] License ID: {license_id}")

if __name__ == "__main__":
    main()
