"""
Migrate all verb definitions from legacy format to canonical PCP v1 format
"""
import json
import pathlib
import sys
import io

# Fix Windows console encoding
if sys.platform == 'win32':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

from device_plane.evidence.contract_migrator import migrate_verb_contract

def migrate_all_verbs(verbs_dir: pathlib.Path = None):
    """Migrate all verb definitions in verbs/ directory"""
    if verbs_dir is None:
        verbs_dir = pathlib.Path(__file__).parent / "verbs"
    
    if not verbs_dir.exists():
        print(f"Error: Verbs directory not found: {verbs_dir}")
        return
    
    migrated_count = 0
    skipped_count = 0
    error_count = 0
    
    print(f"Migrating verbs in: {verbs_dir}")
    print("-" * 60)
    
    for verb_file in sorted(verbs_dir.glob("*.json")):
        try:
            print(f"\nProcessing: {verb_file.name}")
            
            # Load verb definition
            with open(verb_file, 'r', encoding='utf-8') as f:
                verb_def = json.load(f)
            
            # Check if already canonical
            contract = verb_def.get("evidence_contract", {})
            if isinstance(contract, dict) and contract.get("schema") == "pcp.evidence_contract.v1":
                print(f"  [SKIP] Already canonical - skipping")
                skipped_count += 1
                continue
            
            # Check if has legacy fields
            has_legacy = any(key in contract for key in ["required_artifacts", "verify_checks", "expected_outputs"])
            if not has_legacy:
                print(f"  [SKIP] No evidence contract - skipping")
                skipped_count += 1
                continue
            
            # Migrate
            print(f"  -> Migrating legacy contract...")
            verb_def_migrated = migrate_verb_contract(verb_def)
            
            # Ensure verb_id is set
            if "verb_id" not in verb_def_migrated and "verb" in verb_def_migrated:
                verb_def_migrated["verb_id"] = verb_def_migrated["verb"]
            
            # Save migrated version
            with open(verb_file, 'w', encoding='utf-8') as f:
                json.dump(verb_def_migrated, f, indent=2, ensure_ascii=False)
            
            # Show migration summary
            new_contract = verb_def_migrated.get("evidence_contract", {})
            if isinstance(new_contract, dict) and new_contract.get("schema") == "pcp.evidence_contract.v1":
                req_count = len(new_contract.get("requirements", []))
                check_count = len(new_contract.get("checks", []))
                print(f"  [OK] Migrated: {req_count} requirements, {check_count} checks")
                migrated_count += 1
            else:
                print(f"  [WARN] Migration incomplete")
                error_count += 1
                
        except Exception as e:
            print(f"  [ERROR] {e}")
            error_count += 1
    
    print("\n" + "=" * 60)
    print(f"Migration complete:")
    print(f"  [OK] Migrated: {migrated_count}")
    print(f"  [SKIP] Skipped: {skipped_count}")
    print(f"  [ERROR] Errors: {error_count}")
    print("=" * 60)

if __name__ == "__main__":
    migrate_all_verbs()

