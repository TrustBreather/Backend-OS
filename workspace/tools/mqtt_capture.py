#!/usr/bin/env python3
"""
MQTT Capture - Subscribe to MQTT topic and capture messages for N seconds
Used by MQTT connector for message capture
"""
import sys
import argparse
import time
import json
from pathlib import Path

try:
    import paho.mqtt.client as mqtt
except ImportError:
    print("[ERROR] paho-mqtt not installed. Install with: pip install paho-mqtt", file=sys.stderr)
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="Capture MQTT messages from topic")
    parser.add_argument("--host", required=True, help="MQTT broker host")
    parser.add_argument("--port", type=int, default=1883, help="MQTT broker port (default: 1883)")
    parser.add_argument("--topic", required=True, help="Topic to subscribe to")
    parser.add_argument("--qos", type=int, choices=[0, 1, 2], default=0, help="QoS level (default: 0)")
    parser.add_argument("--seconds", type=int, default=10, help="Capture duration in seconds (default: 10)")
    parser.add_argument("--out", required=True, help="Output file path")
    
    args = parser.parse_args()
    
    captured_messages = []
    capture_start = None
    
    def on_connect(client, userdata, flags, rc):
        if rc == 0:
            print(f"[mqtt_capture] Connected to {args.host}:{args.port}", file=sys.stderr)
            client.subscribe(args.topic, qos=args.qos)
            print(f"[mqtt_capture] Subscribed to topic: {args.topic}", file=sys.stderr)
        else:
            print(f"[ERROR] Connection failed with code {rc}", file=sys.stderr)
            sys.exit(1)
    
    def on_message(client, userdata, msg):
        nonlocal capture_start
        if capture_start is None:
            capture_start = time.time()
        
        try:
            # Try to parse as JSON
            payload = msg.payload.decode('utf-8')
            try:
                payload_obj = json.loads(payload)
            except json.JSONDecodeError:
                payload_obj = payload
            
            message = {
                "timestamp": time.time(),
                "topic": msg.topic,
                "qos": msg.qos,
                "payload": payload_obj,
                "retain": msg.retain
            }
            captured_messages.append(message)
            print(f"[mqtt_capture] Received message on {msg.topic}", file=sys.stderr)
        except Exception as e:
            print(f"[WARN] Failed to process message: {e}", file=sys.stderr)
    
    try:
        client = mqtt.Client()
        client.on_connect = on_connect
        client.on_message = on_message
        
        print(f"[mqtt_capture] Connecting to {args.host}:{args.port}...", file=sys.stderr)
        client.connect(args.host, args.port, 60)
        
        # Start network loop
        client.loop_start()
        
        # Wait for capture duration
        print(f"[mqtt_capture] Capturing messages for {args.seconds} seconds...", file=sys.stderr)
        time.sleep(args.seconds)
        
        # Stop and disconnect
        client.loop_stop()
        client.disconnect()
        
        # Write captured messages to file
        output_file = Path(args.out)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        
        with output_file.open('w', encoding='utf-8') as f:
            json.dump({
                "capture_duration_seconds": args.seconds,
                "topic": args.topic,
                "message_count": len(captured_messages),
                "messages": captured_messages
            }, f, indent=2, ensure_ascii=False)
        
        print(f"[mqtt_capture] Saved {len(captured_messages)} messages to {args.out}", file=sys.stderr)
        sys.exit(0)
        
    except Exception as e:
        print(f"[ERROR] MQTT capture error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
