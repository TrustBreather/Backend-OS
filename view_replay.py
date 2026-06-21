import os
import json
import argparse
from glob import glob

def main():
    parser = argparse.ArgumentParser(description="View UI Computer Use Replay Logs")
    parser.add_argument("file", nargs="?", help="Specific replay JSON file to view. If empty, views the latest.")
    args = parser.parse_args()

    replay_dir = os.environ.get("UI_COMPUTER_USE_REPLAY_DIR", "logs/replays")
    
    if args.file:
        filepath = args.file
    else:
        if not os.path.isdir(replay_dir):
            print(f"Directory {replay_dir} does not exist.")
            return
            
        files = glob(os.path.join(replay_dir, "replay_*.json"))
        if not files:
            print(f"No replay logs found in {replay_dir}.")
            return
            
        files.sort(key=os.path.getmtime, reverse=True)
        filepath = files[0]
        
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        print("=" * 60)
        print(f" REPLAY LOG: {data.get('session_id', filepath)}")
        print("=" * 60)
        
        steps = data.get("steps", [])
        for i, step in enumerate(steps, 1):
            ts = step.get("timestamp", "")
            action = step.get("action_type", "UNKNOWN")
            req = step.get("request", {})
            resp = step.get("response", {})
            err = step.get("error")
            
            print(f"\n[{i}] {ts} | ACTION: {action}")
            if action == "ui_observe":
                print(f"  Request mode: {req.get('mode')}")
                if err:
                    print(f"  Error: {err}")
                else:
                    print(f"  Observed {resp.get('element_count')} elements.")
                    summary = resp.get("screen_summary")
                    if summary:
                        print(f"  Summary: {summary}")
            elif action == "ui_click_element":
                print(f"  Request ref_id: {req.get('ref_id')}")
                if err:
                    print(f"  Error: {err}")
                else:
                    print(f"  Clicked: {resp.get('clicked')} | Summary: {resp.get('summary')}")
            elif action == "ui_type_text":
                print(f"  Request text: {req.get('text')} | target: {req.get('ref_id')}")
                if err:
                    print(f"  Error: {err}")
                else:
                    print(f"  Typed: {resp.get('typed')} | Summary: {resp.get('summary')}")
            else:
                print(f"  Request: {json.dumps(req, ensure_ascii=False)}")
                if err:
                    print(f"  Error: {err}")
                else:
                    print(f"  Response: {json.dumps(resp, ensure_ascii=False)}")
                    
        print("\n" + "=" * 60)
        print(f" Total steps: {len(steps)}")
        
    except Exception as e:
        print(f"Error reading {filepath}: {e}")

if __name__ == "__main__":
    main()
