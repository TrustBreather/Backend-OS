# Conformance Test Suite (BOP-CS v1.0)

## Overview

Conformance tests ensure kernel + connectors comply with Backend OS Protocol (BOP) specification.

## Test Categories

### Kernel Conformance (K-*)
- **K-001**: CreateJob - Job creation and retrieval
- **K-010**: EventsTail - NDJSON event streaming
- **K-020**: FSReadWritePatch - File operations
- **K-030**: CommandRun - Command execution
- **K-040**: CommandApprovalGate - Approval gating

### Connector Conformance (C-*)
- **C-001**: ManifestValidation - Schema validation
- **C-010**: Discover - Device discovery
- **C-020**: Capabilities - Capability listing
- **C-030**: ExecLowRisk - Low-risk verb execution
- **C-040**: ExecHighRiskGate - High-risk approval gating
- **C-050**: FixPlaybook - Playbook execution
- **C-060**: EvidenceContract - Evidence validation

## Running Tests

```bash
# Run all tests
python -m conformance.runner

# Run specific suite
python -m conformance.runner --suite kernel
python -m conformance.runner --suite connector
```

## Test Format

Tests are defined in JSON format:

```json
{
  "id": "C-040",
  "title": "High-risk exec requires approval",
  "setup": {
    "create_job": { "policy": { "require_approval_patterns": ["factory_reset"] } },
    "scan_devices": { "filters": { "connector_id": ["dev.mock"] } }
  },
  "steps": [
    {
      "call": "devices_exec",
      "args": { "verb_id": "mock.factory_reset", "params": {} },
      "expect": { "status": "NEED_APPROVAL", "suggested_next": "approve_required" }
    }
  ]
}
```

## Mock Connector

The `dev.mock` connector is required for hardware-less testing. It provides:
- `mock.get_status` (low risk)
- `mock.set_config` (medium risk)
- `mock.factory_reset` (high risk, approval required)
- `mock.auto_fix` playbook

See `connectors/dev.mock.yaml` for full definition.

