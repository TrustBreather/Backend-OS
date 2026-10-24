from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
def test_backend_provision_endpoint_is_publicly_documented_with_real_path():
    visibility = yaml.safe_load(
        (ROOT / "api" / "endpoint_visibility.yaml").read_text(encoding="utf-8")
    )
    public = set(visibility["public"])
    internal = set(visibility["internal"])

    assert "/v1/swarm/tabs/provision" in public
    assert "/v1/swarm/tabs/provision" not in internal
    assert "/v1/swarm/tabs/provision_callback" in internal
    assert "/v1/swarm/provision" not in public | internal


def test_backend_openapi_exposes_provision_request_and_bounded_errors():
    spec = yaml.safe_load((ROOT / "openapi_kernel_only.yaml").read_text(encoding="utf-8"))
    path = spec["paths"]["/v1/swarm/tabs/provision"]["post"]
    assert path["operationId"] == "swarmProvisionTab"
    assert path["requestBody"]["content"]["application/json"]["schema"]["$ref"] == (
        "#/components/schemas/ProvisionRequest"
    )
    assert set(path["responses"]) >= {"200", "401", "409", "503", "504"}
    assert spec["components"]["schemas"]["ProvisionRequest"]["required"] == ["role"]
