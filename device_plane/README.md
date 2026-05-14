# Device/Connector Plane

This directory contains all Device and Connector Plane functionality, separated from the Kernel Plane for cleaner architecture.

## Structure

```
device_plane/
├── __init__.py                 # Package initialization
├── device_manager.py           # Core device discovery and management (65KB)
├── device_models.py            # Device data models
│
├── connector_runtime/          # Connector execution engine
│   ├── adapter.py             # Manifest loading and compilation
│   ├── executor.py            # Plan execution
│   ├── mapping.py             # Step type mapping
│   └── __init__.py
│
├── connectors/                 # Connector implementations (56 connectors)
│   ├── dev.mock.yaml
│   ├── ssh.generic.yaml
│   ├── esp32.generic.yaml
│   ├── phone.android.yaml
│   └── ...
│
├── verbs/                      # Verb definitions
│   └── ...
│
├── playbooks/                  # Playbook definitions
│   └── ...
│
├── evidence/                   # Evidence collection
│   ├── contract_migrator.py
│   ├── contract_validator.py
│   ├── normalize.py
│   └── validator.py
│
└── utils/                      # Device-specific utilities
    ├── connector_manifest.py   # Manifest parsing
    ├── connector_migrator.py   # Migration utilities
    ├── manifest_validator.py   # Validation
    ├── verb_executor.py        # Verb execution
    ├── verb_registry.py        # Verb registry
    ├── playbook_executor.py    # Playbook execution
    ├── playbook_loader.py      # Playbook loading
    ├── playbook_condition_evaluator.py
    ├── playbook_migrator.py
    └── evidence_validator.py
```

## Usage

### From Kernel Plane (app.py)

```python
from device_plane import DeviceManager
from device_plane.connector_runtime.adapter import ConnectorAdapter
from device_plane.utils.verb_executor import VerbExecutor

# Initialize device manager
manager = DeviceManager()

# Scan for devices
devices = manager.scan()

# Execute verb
result = manager.exec_verb(device_id, verb_id, params)
```

### Standalone Usage

```python
from device_plane.device_manager import DeviceManager

manager = DeviceManager()
devices = manager.list_devices()
```

## OpenAPI Spec

See `openapi_device_plane.yaml` for Device Plane API specification (extracted from full spec).

## Components

### Core
- **device_manager.py** - Device discovery, registration, locking, execution
- **device_models.py** - Data models (DeviceInfo, DeviceState, etc.)

### Connector System
- **connector_runtime/** - Compiles connector manifests into executable plans
- **connectors/** - 56 connector implementations for various device types

### Verbs
- **verbs/** - Verb definitions (device capabilities)
- **verb_executor.py** - Executes verbs on devices
- **verb_registry.py** - Registry of available verbs

### Playbooks
- **playbooks/** - Multi-step automation workflows
- **playbook_executor.py** - Executes playbooks
- **playbook_loader.py** - Loads and validates playbooks

### Evidence
- **evidence/** - Evidence collection and validation
- **evidence_validator.py** - Validates evidence contracts

## Migration Notes

This code was refactored from the root directory to improve project organization:
- **Before:** All files in root
- **After:** Device Plane isolated in `device_plane/`
- **Kernel Plane:** Remains in root directory

All imports have been updated to use `device_plane.*` prefix.

## Development

### Adding New Connector

1. Create connector manifest in `connectors/`
2. Follow connector specification (see docs)
3. Validate with `manifest_validator.py`
4. Test with `conformance_runner.py`

### Adding New Verb

1. Define verb in `verbs/`
2. Register in verb registry
3. Implement in connector manifest
4. Test execution

### Adding New Playbook

1. Create playbook YAML in `playbooks/`
2. Define steps and conditions
3. Test with playbook executor

## Testing

```bash
# Test device discovery
python -c "from device_plane import DeviceManager; m = DeviceManager(); print(m.scan())"

# Validate all connectors
python device_plane/utils/manifest_validator.py

# Run conformance tests
python conformance_runner.py
```

## Documentation

- See root `docs/` for overall architecture
- See `CONNECTOR_PLANE_GPT_ACTION_WORKFLOW.md` for GPT Actions workflow
- See `BACKENDOS_2PLANE_CONTRACT.md` for 2-plane architecture

---

**Version:** 0.3.0  
**Last Updated:** 2026-01-31
