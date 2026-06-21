from typing import List, Dict, Any
from ui_computer_use.models import UIElementCU, ElementRect

def convert_dom_to_ui_elements(dom_tree: Dict[str, Any]) -> List[UIElementCU]:
    """
    Parses a DOM tree dictionary from the CDP client into a list of UIElementCU objects.
    """
    elements = []
    
    # Mocking extraction for P2.1 skeleton
    # In a real implementation, we'd recursively traverse dom_tree and extract node attributes
    
    for child in dom_tree.get("children", []):
        if child.get("nodeName") == "BUTTON":
            elements.append(
                UIElementCU(
                    role="button",
                    name=child.get("value"),
                    text=child.get("value"),
                    rect=ElementRect(left=100, top=100, width=50, height=20),
                    confidence=0.95,
                    source=["dom"],
                    is_interactive=True
                )
            )
            
    return elements
