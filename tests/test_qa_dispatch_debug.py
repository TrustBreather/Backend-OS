import asyncio
import os
import sys
import uuid
import httpx
import pytest
from unittest.mock import patch, MagicMock, AsyncMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bridge_core.watchdog import _dispatch_qa_task, QA_SYSTEM_PROMPT

@pytest.mark.asyncio
async def test_dispatch():
    print("🚀 Starting _dispatch_qa_task Debug Test...")
    
    target_tab_id = 999
    hub_job_id = "test_job_123"
    intent_text = "Thực hiện refactor module auth"
    
    # Exercise the stable HostDriver boundary instead of coupling this QA
    # regression to the Extension driver's private SSE transport primitive.
    mock_driver = MagicMock()
    mock_driver.provision_worker = AsyncMock(return_value=888)

    with patch("bridge_core.watchdog.get_base_url", side_effect=lambda req_port: f"http://localhost:{req_port}"), \
         patch("bridge_core.watchdog.get_app_token", return_value="dummy_token"), \
         patch("bridge_core.hosts.get_host_driver_for_tab", return_value=mock_driver) as mock_driver_for_tab, \
         patch("bridge_core.watchdog._wait_for_worker_registration", new=AsyncMock(return_value=True)), \
         patch("httpx.AsyncClient.post") as mock_post, \
         patch("bridge_core.watchdog.log_to_file") as mock_log:
             
        # Mock the async post response
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_post.return_value = mock_response

        # Call the actual dispatch function
        await _dispatch_qa_task(target_tab_id, hub_job_id, intent_text)
        
        # Verify QA inherited physical host ownership from the parent tab and
        # provisioned through that driver's public lifecycle contract.
        mock_driver_for_tab.assert_called_once()
        mock_driver.provision_worker.assert_awaited_once()
        print("✅ HostDriver provisioning function was called.")
        
        # Verify enqueue was called correctly
        mock_post.assert_called_once()
        call_args = mock_post.call_args
        url = call_args[0][0]
        kwargs = call_args[1]
        
        print(f"✅ Post URL: {url}")
        assert url == "/swarm/external/enqueue", f"Expected /swarm/external/enqueue, got {url}"
        
        payload = kwargs["json"]
        print(f"✅ Payload JSON keys: {list(payload.keys())}")
        assert payload["parent_tab_id"] == target_tab_id
        assert payload["tab_id"] == 888
        assert intent_text in payload["text"]
        
        print("🎉 Debug Test for Dispatch completed successfully!")

if __name__ == "__main__":
    asyncio.run(test_dispatch())
