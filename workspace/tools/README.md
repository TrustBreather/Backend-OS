# Connector Helper Tools

These scripts are used by thin connectors to perform device communication operations.

## Scripts

### `pyserial_monitor.py`
Monitor serial port and capture output for N seconds.

**Usage:**
```bash
python workspace/tools/pyserial_monitor.py --port COM3 --baud 115200 --seconds 10 --out workspace/artifacts/serial_log.txt
```

**Dependencies:** `pyserial` (install with `pip install pyserial`)

---

### `pyserial_cmd.py`
Send command over serial and capture response.

**Usage:**
```bash
python workspace/tools/pyserial_cmd.py --port COM3 --baud 115200 --cmd "AT\r\n" --timeout 5 --out workspace/artifacts/serial_output.txt
```

**Options:**
- `--expect REGEX` - Wait for expected response pattern (optional)

**Dependencies:** `pyserial` (install with `pip install pyserial`)

---

### `mqtt_capture.py`
Subscribe to MQTT topic and capture messages for N seconds.

**Usage:**
```bash
python workspace/tools/mqtt_capture.py --host broker.example.com --port 1883 --topic "devices/+/data" --seconds 10 --out workspace/artifacts/mqtt_capture.json
```

**Dependencies:** `paho-mqtt` (install with `pip install paho-mqtt`)

---

### `adb_logcat_capture.py`
Capture Android logcat for N seconds.

**Usage:**
```bash
python workspace/tools/adb_logcat_capture.py --serial DEVICE_SERIAL --seconds 10 --out workspace/artifacts/logcat.txt
```

**Dependencies:** Android SDK platform-tools (`adb` command in PATH)

---

## Installation

Add dependencies to `requirements.txt`:

```txt
pyserial>=3.5
paho-mqtt>=1.6.0
```

For ADB, ensure Android SDK platform-tools is installed and `adb` is in system PATH.

---

## Integration with Connectors

These scripts are called by connector entrypoints via `run_command` plan steps:

```python
# In connector entrypoint
plan = [{
    "type": "run_command",
    "command": f"python workspace/tools/pyserial_monitor.py --port {port} --baud {baud} --seconds {seconds} --out {output_path}",
    "timeout_seconds": seconds + 10
}]
```

The runtime mapping layer will automatically extract output/artifacts from these commands.
