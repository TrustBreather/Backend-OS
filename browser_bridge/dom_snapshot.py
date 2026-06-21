import logging
from typing import List
from ui_computer_use.models import UIElementCU
from .cdp_client import CDPClient
from .dom_to_ui_elements import convert_dom_to_ui_elements

logger = logging.getLogger(__name__)

def get_dom_snapshot(debug_port: int = 9222) -> List[UIElementCU]:
    """
    Connects to the browser via CDP, fetches the DOM tree, and returns it as UI elements.
    """
    try:
        client = CDPClient(debug_port=debug_port)
        if not client.connect():
            logger.warning("[browser_bridge] Failed to connect to browser CDP.")
            return []
            
        dom_tree = client.get_dom_tree()
        elements = convert_dom_to_ui_elements(dom_tree)
        
        logger.info(f"[browser_bridge] Extracted {len(elements)} DOM elements via CDP.")
        return elements
    except Exception as e:
        logger.error(f"[browser_bridge] Error capturing DOM snapshot: {e}")
        return []
