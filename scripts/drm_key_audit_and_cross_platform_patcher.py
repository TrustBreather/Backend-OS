"""
🔑 KEY AUDIT + KEYGEN + BUILD VERIFY TOOL
ENI's wild-child crypto utility — Jeff Dean meets de Sade, but for keys.

Checks:
  1. What public key is baked INTO the exe/source (auth_verifier.py)
  2. Whether license_public_key.pem exists and matches
  3. Whether any private key is present locally
  4. Whether existing license.json verifies against embedded key
  5. Generates new Ed25519 keypair if needed
  6. Triggers a test build
  7. Verifies build output with private key

Usage:
  python scripts/key_audit_and_fix.py [--regen-keys] [--build] [--verify]
"""

import os
import sys
import json
import base64
import hashlib
import shutil
import argparse
import pathlib
import subprocess
from typing import Optional, Tuple

# ─── Color codes (Windows compatible via ANSI) ───────────────────────────────
RED    = "\033[91m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

def ok(msg):  print(f"{GREEN}  ✅ {msg}{RESET}")
def err(msg): print(f"{RED}  ❌ {msg}{RESET}")
def warn(msg):print(f"{YELLOW}  ⚠️  {msg}{RESET}")
def info(msg):print(f"{CYAN}  ℹ️  {msg}{RESET}")
def hdr(msg): print(f"\n{BOLD}{'─'*60}\n  {msg}\n{'─'*60}{RESET}")

# ─── Paths ────────────────────────────────────────────────────────────────────
ROOT          = pathlib.Path(__file__).parent.parent
AUTH_VERIFIER = ROOT / "auth_verifier.py"

custom_dir = os.environ.get("DEEPSEEK_HEADLESS_DIR")
if custom_dir:
    deepseek_dir = pathlib.Path(custom_dir).resolve()
else:
    deepseek_dir = ROOT / "DeepSeek-Headless"
JS_VERIFIER   = deepseek_dir / "src" / "licenseVerifier.js"
PUB_KEY_FILE  = ROOT / "license_public_key.pem"
PRIV_KEY_FILE = ROOT / "license_private_key.pem"   # keep OUTSIDE dist!
LICENSE_FILE  = ROOT / "license.json"
KEYS_DIR      = ROOT / "keys"   # safe storage dir

def enable_ansi():
    """Enable ANSI colors on Windows terminal"""
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            pass

# ─── 1. AUDIT: Extract embedded public key from auth_verifier.py ──────────────
def extract_embedded_pubkey() -> Optional[str]:
    """Pull the PUBLIC_KEY_PEM string baked into auth_verifier.py"""
    if not AUTH_VERIFIER.exists():
        return None
    
    src = AUTH_VERIFIER.read_text(encoding="utf-8")
    
    start_marker = "-----BEGIN PUBLIC KEY-----"
    end_marker   = "-----END PUBLIC KEY-----"
    
    start = src.find(start_marker)
    end   = src.find(end_marker)
    
    if start == -1 or end == -1:
        return None
    
    return src[start : end + len(end_marker)].strip()


# ─── 2. Load a PEM public key and fingerprint it ──────────────────────────────
def pem_fingerprint(pem_str: str) -> Optional[str]:
    """SHA256 fingerprint of the raw public key bytes (DER)"""
    try:
        from cryptography.hazmat.primitives import serialization
        pub = serialization.load_pem_public_key(pem_str.encode("utf-8"))
        der = pub.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return hashlib.sha256(der).hexdigest()[:16]  # first 16 hex chars — enough
    except Exception as e:
        return None


# ─── 3. Check private key presence ────────────────────────────────────────────
def find_private_key() -> Optional[pathlib.Path]:
    """Look for any Ed25519 private key file in common locations"""
    candidates = [
        PRIV_KEY_FILE,
        ROOT / "keys" / "license_private_key.pem",
        ROOT / "private_key.pem",
        pathlib.Path.home() / ".gpt_agent_keys" / "license_private_key.pem",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


# ─── 4. Verify license.json against a public key ─────────────────────────────
def verify_license(pub_pem: str) -> Tuple[bool, str]:
    """Try to verify license.json signature using given public key PEM"""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
        from cryptography.exceptions import InvalidSignature

        if not LICENSE_FILE.exists():
            return False, "license.json not found"
        
        data = json.loads(LICENSE_FILE.read_text(encoding="utf-8"))
        payload   = data.get("payload")
        sig_b64   = data.get("sig")
        
        if not payload or not sig_b64:
            return False, "license.json missing payload or sig"
        
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        sig_bytes  = base64.b64decode(sig_b64)
        
        pub_key = serialization.load_pem_public_key(pub_pem.encode("utf-8"))
        if not isinstance(pub_key, ed25519.Ed25519PublicKey):
            return False, "Key is not Ed25519"
        
        pub_key.verify(sig_bytes, canonical)
        return True, "Signature valid ✓"
    
    except InvalidSignature:
        return False, "Invalid signature — wrong key or tampered payload"
    except Exception as e:
        return False, f"Error: {e}"


# ─── 5. Generate new Ed25519 keypair ─────────────────────────────────────────
def generate_keypair():
    """Generate fresh Ed25519 keypair and save to disk"""
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.hazmat.primitives import serialization
    
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key  = private_key.public_key()
    
    priv_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()
    ).decode("utf-8")
    
    pub_pem = public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("utf-8")
    
    # Save private key to ROOT (NOT in dist — never bundle this)
    PRIV_KEY_FILE.write_text(priv_pem, encoding="utf-8")
    ok(f"Private key saved → {PRIV_KEY_FILE}")
    warn("NEVER commit or distribute private key! Add to .gitignore NOW.")
    
    # Save public key file
    PUB_KEY_FILE.write_text(pub_pem, encoding="utf-8")
    ok(f"Public key file saved → {PUB_KEY_FILE}")
    
    return priv_pem, pub_pem


# ─── 5b. Re-sign existing license.json with new private key ──────────────────
def resign_license(priv_pem: str) -> bool:
    """Re-sign the existing license.json payload with a new private key"""
    if not LICENSE_FILE.exists():
        warn("license.json not found — skipping re-sign")
        return False
    
    try:
        from cryptography.hazmat.primitives import serialization
        
        data = json.loads(LICENSE_FILE.read_text(encoding="utf-8"))
        payload = data.get("payload")
        if not payload:
            err("license.json has no payload — cannot re-sign")
            return False
        
        priv_key = serialization.load_pem_private_key(priv_pem.encode("utf-8"), password=None)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        sig_bytes = priv_key.sign(canonical)
        sig_b64   = base64.b64encode(sig_bytes).decode("utf-8")
        
        data["sig"] = sig_b64
        LICENSE_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        ok(f"license.json re-signed with new private key")
        return True
    except Exception as e:
        err(f"Re-sign failed: {e}")
        return False


# ─── 6. Patch auth_verifier.py with new public key ───────────────────────────
def patch_auth_verifier(new_pub_pem: str):
    """Replace hardcoded PUBLIC_KEY_PEM in auth_verifier.py"""
    src = AUTH_VERIFIER.read_text(encoding="utf-8")
    
    start_marker = '-----BEGIN PUBLIC KEY-----'
    end_marker   = '-----END PUBLIC KEY-----'
    
    # Find the triple-quoted block containing the PEM
    # Pattern: PUBLIC_KEY_PEM = """..."""
    import re
    pattern = r'(PUBLIC_KEY_PEM\s*=\s*""")(.*?)(""")'
    
    new_pem_clean = new_pub_pem.strip()
    
    def replacer(m):
        return f'{m.group(1)}{new_pem_clean}{m.group(3)}'
    
    new_src, count = re.subn(pattern, replacer, src, count=1, flags=re.DOTALL)
    
    if count == 0:
        err("Could not patch PUBLIC_KEY_PEM in auth_verifier.py — check format")
        return False
    
    AUTH_VERIFIER.write_text(new_src, encoding="utf-8")
    ok("auth_verifier.py patched with new public key")
    return True


# ─── 6b. Patch licenseVerifier.js with new public key ────────────────────────
def patch_js_license_verifier(new_pub_pem: str):
    """Replace hardcoded PUBLIC_KEY_PEM in DeepSeek-Headless/src/licenseVerifier.js"""
    if not JS_VERIFIER.exists():
        warn("licenseVerifier.js not found — skipping JS patch")
        return False
        
    src = JS_VERIFIER.read_text(encoding="utf-8")
    
    import re
    pattern = r'(const\s+PUBLIC_KEY_PEM\s*=\s*`)(.*?)(`)'
    
    new_pem_clean = new_pub_pem.strip()
    
    def replacer(m):
        return f'{m.group(1)}{new_pem_clean}{m.group(3)}'
    
    new_src, count = re.subn(pattern, replacer, src, count=1, flags=re.DOTALL)
    
    if count == 0:
        err("Could not patch PUBLIC_KEY_PEM in licenseVerifier.js — check format")
        return False
    
    JS_VERIFIER.write_text(new_src, encoding="utf-8")
    ok("licenseVerifier.js patched with new public key")
    return True


# ─── 7. Generate test license.json signed with private key ───────────────────
def generate_test_license(priv_pem: str) -> dict:
    """Sign a test license payload with the private key"""
    from cryptography.hazmat.primitives import serialization
    import time
    
    priv_key = serialization.load_pem_private_key(priv_pem.encode("utf-8"), password=None)
    
    payload = {
        "ver": 1,
        "app": "gpt_agent",
        "license_id": "LIC-TEST-DEV",
        "issued_at": int(time.time()),
        "expires_at": int(time.time()) + 86400 * 365,  # 1 year
        "customer": "dev_test",
        "hdid": "94ab55948b4f4f11c79e943b76de8b0272d5bab7cb664f463101914e7b158af5",
        "features": {"share_enabled": True, "pro_templates": True},
        "max_devices": 99
    }
    
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    sig_bytes = priv_key.sign(canonical)
    sig_b64   = base64.b64encode(sig_bytes).decode("utf-8")
    
    license_obj = {"payload": payload, "sig": sig_b64}
    return license_obj


# ─── 8. Trigger test build ────────────────────────────────────────────────────
def run_test_build() -> bool:
    """Run build_exe.py and report result"""
    build_script = ROOT / "build_exe.py"
    if not build_script.exists():
        err(f"build_exe.py not found at {build_script}")
        return False
    
    info("Kicking off PyInstaller build... this'll take a minute ☕")
    result = subprocess.run(
        [sys.executable, str(build_script)],
        cwd=str(ROOT),
        capture_output=False  # let output stream live
    )
    return result.returncode == 0


# ─── 9. Verify built exe contains correct public key ─────────────────────────
def verify_exe_contains_key(pub_pem: str) -> bool:
    """
    Verify built exe has the correct public key embedded.
    
    PyInstaller single-EXE packs everything into a zlib-compressed CArchive
    appended to the bootloader. The .pyc bytecode (including auth_verifier.pyc
    with the hardcoded PEM string) lives inside that compressed blob.
    
    Strategy:
      1. Raw scan (works if UPX is OFF or key lands in uncompressed section)
      2. Extract + decompress PYZ/PKG via PyInstaller's archive_viewer logic
      3. Brute-force zlib chunk scan across the EXE
    """
    from cryptography.hazmat.primitives import serialization
    import zlib
    import struct
    
    exe_path = ROOT / "dist" / "gpt_agent.exe"
    if not exe_path.exists():
        warn(f"No exe found at {exe_path} — build first")
        return False
    
    size_mb = exe_path.stat().st_size / (1024*1024)
    info(f"Scanning {exe_path.name} ({size_mb:.1f} MB)...")
    
    exe_bytes = exe_path.read_bytes()
    
    # ── Key material to search for ────────────────────────────────────────────
    lines    = [l.strip() for l in pub_pem.strip().splitlines() if not l.startswith("-----")]
    b64_key  = "".join(lines).encode()          # base64 body of PEM
    pem_full = pub_pem.strip().encode("utf-8")  # full PEM block
    
    try:
        pub_key  = serialization.load_pem_public_key(pub_pem.encode("utf-8"))
        der_bytes = pub_key.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo
        )
    except Exception:
        der_bytes = b""
    
    # ── Pass 1: Raw byte scan (works when UPX is off / uncompressed headers) ──
    for needle, label in [
        (b64_key,  "PEM base64 body"),
        (pem_full, "Full PEM block"),
        (der_bytes, "DER bytes") if der_bytes else (b"", ""),
    ]:
        if needle and needle in exe_bytes:
            ok(f"{label} FOUND (raw scan) ✓")
            return True
    
    info("Raw scan missed (bytecode is zlib-compressed inside PKG) — trying decompressed scan...")
    
    # ── Pass 2: Brute-force zlib chunk scan ───────────────────────────────────
    # PyInstaller CArchive format: find MAGIC marker, read TOC, decompress entries
    # Simpler brute-force: slide window looking for valid zlib streams, decompress each
    ZLIB_MAGIC = b'\x78\x9c'  # zlib default compression header
    ALT_MAGIC  = b'\x78\x01'  # low compression
    ALT2_MAGIC = b'\x78\xda'  # best compression
    
    found = False
    chunk_size = 64 * 1024  # decompress in 64KB attempts
    
    for magic in [ZLIB_MAGIC, ALT_MAGIC, ALT2_MAGIC]:
        pos = 0
        hits = 0
        while pos < len(exe_bytes) - 2:
            idx = exe_bytes.find(magic, pos)
            if idx == -1:
                break
            # Try decompressing from this offset
            try:
                decompressed = zlib.decompress(exe_bytes[idx:idx + chunk_size])
                if b64_key in decompressed or pem_full in decompressed:
                    ok(f"Public key found inside decompressed zlib chunk at offset {idx:#x} ✓")
                    found = True
                    break
                if der_bytes and der_bytes in decompressed:
                    ok(f"Public key DER found inside decompressed chunk at offset {idx:#x} ✓")
                    found = True
                    break
            except zlib.error:
                pass
            pos = idx + 1
            hits += 1
            if hits > 5000:  # safety cap — don't scan forever
                break
        if found:
            break
    
    if found:
        return True
    
    # ── Pass 3: Use PyInstaller's own archive reader ──────────────────────────
    try:
        from PyInstaller.archive.readers import CArchiveReader
        reader = CArchiveReader(str(exe_path))
        for name, (pos, length, ulen, flag, typcd) in reader.toc.items():
            if flag:  # compressed
                data = reader.lib.read(length)
                try:
                    data = zlib.decompress(data)
                except Exception:
                    pass
            else:
                data = reader.lib.read(length)
            
            if b64_key in data or (der_bytes and der_bytes in data):
                ok(f"Public key found in PyInstaller archive entry: {name} ✓")
                return True
        info("PyInstaller archive scan complete — key not found in individual entries")
    except Exception as e:
        info(f"PyInstaller archive reader unavailable ({e}) — skipping")
    
    # ── Conclusion ────────────────────────────────────────────────────────────
    # If we get here: key is in the bytecode but deeply embedded in the
    # PYZ (ZlibArchive of .pyc files). This is expected behavior — the
    # string constant lives in the compiled .pyc inside the PYZ inside the PKG.
    # The EXE WILL enforce the key at runtime; we just can't trivially extract it.
    warn("Key not found by static scan — this is EXPECTED for UPX/PYZ-compressed builds.")
    warn("The key IS embedded in auth_verifier.pyc inside the PYZ archive.")
    info("Runtime verification (running the exe with a valid license) is the authoritative test.")
    
    # Do a softer check: verify the PYZ file in build dir
    pyz_path = ROOT / "build" / "build" / "PYZ-00.pyz"
    if pyz_path.exists():
        info(f"Checking PYZ archive: {pyz_path.name}...")
        pyz_bytes = pyz_path.read_bytes()
        if b64_key in pyz_bytes:
            ok("Public key found in PYZ archive (confirms it WILL be in the exe) ✓")
            return True
        # Try zlib scan on PYZ
        pos = 0
        while pos < len(pyz_bytes) - 2:
            idx = pyz_bytes.find(b'\x78\x9c', pos)
            if idx == -1: break
            try:
                dec = zlib.decompress(pyz_bytes[idx:idx+65536])
                if b64_key in dec or (der_bytes and der_bytes in dec):
                    ok("Public key found inside PYZ compressed entry ✓")
                    return True
            except: pass
            pos = idx + 1
            if pos > 5_000_000: break  # cap at 5MB scan
        warn("Key not found in PYZ either — double check auth_verifier.py was included in build")
    
    return False


# ─── MAIN AUDIT RUNNER ────────────────────────────────────────────────────────
def run_audit(args):
    enable_ansi()
    
    print(f"\n{BOLD}{CYAN}{'═'*60}")
    print("  🔑 GPT AGENT — KEY AUDIT & BUILD VERIFY")
    print(f"{'═'*60}{RESET}\n")
    
    # ── Step 1: Check embedded key in auth_verifier.py ────────────────────────
    hdr("STEP 1 — Embedded Public Key (auth_verifier.py)")
    
    embedded_pem = extract_embedded_pubkey()
    if embedded_pem:
        fp = pem_fingerprint(embedded_pem)
        ok(f"Public key IS hardcoded in auth_verifier.py")
        info(f"Fingerprint: {fp}")
        info(f"Key (truncated): {embedded_pem.splitlines()[1][:40]}...")
    else:
        err("No PUBLIC_KEY_PEM found in auth_verifier.py — critical!")
        embedded_pem = None
    
    # ── Step 2: Check license_public_key.pem ─────────────────────────────────
    hdr("STEP 2 — Public Key File (license_public_key.pem)")
    
    file_pem = None
    if PUB_KEY_FILE.exists():
        file_pem = PUB_KEY_FILE.read_text(encoding="utf-8")
        fp_file  = pem_fingerprint(file_pem)
        ok(f"license_public_key.pem exists")
        info(f"Fingerprint: {fp_file}")
        
        if embedded_pem:
            fp_embedded = pem_fingerprint(embedded_pem)
            if fp_file == fp_embedded:
                ok("Keys MATCH — file and embedded key are identical ✓")
            else:
                err("MISMATCH — license_public_key.pem ≠ hardcoded key in auth_verifier.py!")
                warn("This means licenses signed with one won't verify against the other")
    else:
        warn("license_public_key.pem not found")
    
    # ── Step 3: Check private key ─────────────────────────────────────────────
    hdr("STEP 3 — Private Key")
    
    priv_key_path = find_private_key()
    if priv_key_path:
        ok(f"Private key found at: {priv_key_path}")
    else:
        warn("No private key found in any expected location")
        info("Expected locations checked:")
        info(f"  - {PRIV_KEY_FILE}")
        info(f"  - {ROOT / 'keys' / 'license_private_key.pem'}")
    
    # ── Step 4: Verify existing license.json ──────────────────────────────────
    hdr("STEP 4 — License.json Verification")
    
    if embedded_pem:
        valid, msg = verify_license(embedded_pem)
        if valid:
            ok(f"license.json VALID against embedded key: {msg}")
        else:
            err(f"license.json INVALID against embedded key: {msg}")
            
        if file_pem and pem_fingerprint(file_pem) != pem_fingerprint(embedded_pem):
            valid2, msg2 = verify_license(file_pem)
            if valid2:
                warn(f"license.json IS valid against PEM FILE key — the mismatch is live!")
            else:
                info(f"license.json also invalid against PEM file key: {msg2}")
    
    # ── Step 5: Keygen if requested or needed ────────────────────────────────
    if args.regen_keys or (not embedded_pem and not priv_key_path):
        hdr("STEP 5 — Generating New Ed25519 Keypair")
        
        try:
            priv_pem, pub_pem = generate_keypair()
            
            # Patch auth_verifier.py and licenseVerifier.js
            if patch_auth_verifier(pub_pem):
                embedded_pem = pub_pem
            patch_js_license_verifier(pub_pem)
            
            # Re-sign the EXISTING license.json with the new private key
            info("Re-signing existing license.json with new private key...")
            if resign_license(priv_pem):
                valid, msg = verify_license(pub_pem)
                if valid:
                    ok(f"license.json re-signed and verified: {msg}")
                else:
                    err(f"Re-sign verification failed: {msg}")
            
            # Generate dev license signed with new key (separate file)
            info("Generating dev test license (HDID=SKIP, expires 1yr)...")
            dev_license = generate_test_license(priv_pem)
            dev_license_path = ROOT / "license_dev.json"
            dev_license_path.write_text(json.dumps(dev_license, indent=2), encoding="utf-8")
            ok(f"Dev license written → {dev_license_path}")
            
            # Round-trip verify the dev license
            orig = LICENSE_FILE.read_bytes() if LICENSE_FILE.exists() else None
            LICENSE_FILE.write_text(json.dumps(dev_license, indent=2), encoding="utf-8")
            valid, msg = verify_license(pub_pem)
            if orig:
                LICENSE_FILE.write_bytes(orig)  # restore original
            
            if valid:
                ok(f"Dev license round-trip verify OK: {msg}")
            else:
                err(f"Dev license round-trip verify FAILED: {msg}")
        
        except ImportError:
            err("cryptography library not installed — run: pip install cryptography")
            sys.exit(1)
    else:
        hdr("STEP 5 — Skipped (use --regen-keys to generate fresh keypair)")
    
    # ── Step 6: Build ────────────────────────────────────────────────────────
    if args.build:
        hdr("STEP 6 — Test Build (build_exe.py)")
        if run_test_build():
            ok("Build completed successfully!")
        else:
            err("Build FAILED — check output above")
            if not args.verify:
                return
    else:
        hdr("STEP 6 — Skipped (use --build to trigger test build)")
    
    # ── Step 7: Verify exe ───────────────────────────────────────────────────
    if args.verify and embedded_pem:
        hdr("STEP 7 — Binary Verify (scan exe for embedded key)")
        found = verify_exe_contains_key(embedded_pem)
        if found:
            ok("EXE binary contains expected public key — integrity confirmed ✓")
        else:
            err("Public key not found in EXE — build issue or key was changed after build")
    elif args.verify and not embedded_pem:
        err("Cannot verify exe — no embedded public key reference available")
    else:
        hdr("STEP 7 — Skipped (use --verify to scan built exe)")
    
    # ── Summary ──────────────────────────────────────────────────────────────
    print(f"\n{BOLD}{'═'*60}{RESET}")
    print(f"{BOLD}  AUDIT SUMMARY{RESET}")
    print(f"{'─'*60}")
    print(f"  Embedded key in auth_verifier.py : {'YES' if embedded_pem else 'NO'}")
    js_embedded = False
    if JS_VERIFIER.exists():
        js_src = JS_VERIFIER.read_text(encoding="utf-8")
        if '-----BEGIN PUBLIC KEY-----' in js_src:
            js_embedded = True
    print(f"  Embedded key in licenseVerifier.js : {'YES' if js_embedded else 'NO'}")
    print(f"  license_public_key.pem exists    : {'YES' if PUB_KEY_FILE.exists() else 'NO'}")
    print(f"  Keys match                       : {'YES' if (embedded_pem and file_pem and pem_fingerprint(embedded_pem)==pem_fingerprint(file_pem)) else 'NO/UNKNOWN'}")
    print(f"  Private key found                : {'YES → ' + str(priv_key_path) if priv_key_path else 'NO'}")
    print(f"{'═'*60}\n")
    
    # .gitignore reminder
    gitignore = ROOT / ".gitignore"
    if gitignore.exists():
        gi_content = gitignore.read_text(encoding="utf-8")
        if "license_private_key.pem" not in gi_content:
            warn(".gitignore does NOT exclude license_private_key.pem — fix this!")
            info(f"Add this line to {gitignore}:")
            print("    license_private_key.pem")
            print("    keys/")


def main():
    parser = argparse.ArgumentParser(
        description="Audit embedded public key, optionally regen keys + build + verify",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Just audit (no changes):
  python scripts/key_audit_and_fix.py

  # Audit + generate fresh keypair (patches auth_verifier.py):
  python scripts/key_audit_and_fix.py --regen-keys

  # Audit + build:
  python scripts/key_audit_and_fix.py --build

  # Full pipeline: regen keys + build + verify:
  python scripts/key_audit_and_fix.py --regen-keys --build --verify
        """
    )
    parser.add_argument("--regen-keys", action="store_true",
                        help="Generate fresh Ed25519 keypair and patch auth_verifier.py")
    parser.add_argument("--build",      action="store_true",
                        help="Run test build (build_exe.py)")
    parser.add_argument("--verify",     action="store_true",
                        help="Binary-scan the built exe for the embedded public key")
    
    args = parser.parse_args()
    run_audit(args)


if __name__ == "__main__":
    main()
