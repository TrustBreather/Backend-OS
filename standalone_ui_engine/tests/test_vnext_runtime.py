import time
import unittest
from unittest.mock import patch

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui_computer_use.action_chain import run_action_chain
from ui_computer_use.attention_engine import apply_foveated_view
from ui_computer_use_contract.ui_models import (
    ActiveWindowCU,
    Rect,
    UIActionChainRequest,
    UIActionChainStep,
    UIClickElementRequest,
    UIDragWithinRequest,
    UIScrollRequest,
    UIElementCU,
    UISnapshotState,
)
from ui_computer_use.snapshot_store import SNAPSHOT_STORE
from ui_computer_use.surface_engine import element_relative_point


def make_snapshot(snapshot_id="snap_vnext", elements=None):
    return UISnapshotState(
        snapshot_id=snapshot_id,
        job_id="vnext_test_job",
        created_at=time.time(),
        active_window=ActiveWindowCU(title="Canvas Test", process_name="test.exe"),
        elements=elements or [],
        screen_summary="Canvas Test",
    )


class TestFoveatedUDOM(unittest.TestCase):
    def test_overview_reduces_large_element_payload(self):
        elements = [
            UIElementCU(
                ref_id=f"e{i}",
                role="button",
                name=f"Button {i}",
                rect=Rect(x=i * 2, y=i * 3, width=80, height=30),
                confidence=0.8,
                actions=["click"],
            )
            for i in range(240)
        ]
        selected, focus_ref_id, tree, metrics, warnings = apply_foveated_view(
            elements,
            focus_ref_id=None,
            detail_level="overview",
            max_elements=240,
            token_budget=None,
            previous_snapshot=None,
            active_window=ActiveWindowCU(title="Large App"),
        )
        self.assertLessEqual(len(selected), 60)
        self.assertIsNone(focus_ref_id)
        self.assertGreaterEqual(metrics["foveated_reduction_ratio"], 0.50)
        self.assertEqual(tree["version"], "foveated_udom_v1")
        self.assertEqual(warnings, [])

    def test_focus_ref_id_keeps_children_inside_region(self):
        panel = UIElementCU(
            ref_id="p1",
            role="panel",
            name="Editor",
            rect=Rect(x=100, y=100, width=400, height=300),
            confidence=0.9,
            actions=["scroll"],
        )
        child = UIElementCU(
            ref_id="b1",
            role="button",
            name="Run",
            rect=Rect(x=150, y=150, width=80, height=30),
            confidence=0.9,
            actions=["click"],
        )
        outside = UIElementCU(
            ref_id="b2",
            role="button",
            name="Outside",
            rect=Rect(x=700, y=150, width=80, height=30),
            confidence=0.9,
            actions=["click"],
        )
        selected, focus_ref_id, _, _, _ = apply_foveated_view(
            [outside, panel, child],
            focus_ref_id="p1",
            detail_level="detailed",
            max_elements=20,
            previous_snapshot=None,
            active_window=None,
        )
        self.assertEqual(focus_ref_id, "p1")
        self.assertIn("p1", {e.ref_id for e in selected})
        self.assertIn("b1", {e.ref_id for e in selected})


class TestContinuousSurface(unittest.TestCase):
    def test_relative_point_resolves_inside_rect(self):
        elem = UIElementCU(
            ref_id="canvas_1",
            role="canvas_region",
            rect=Rect(x=100, y=200, width=300, height=100),
            confidence=0.9,
        )
        self.assertEqual(element_relative_point(elem, 0.25, 0.50), (175, 250))
        self.assertEqual(element_relative_point(elem, 1.0, 1.0), (400, 300))


class TestActionChain(unittest.TestCase):
    def setUp(self):
        SNAPSHOT_STORE.clear()

    def test_action_chain_dry_run_resolves_relative_steps(self):
        snap = make_snapshot(elements=[
            UIElementCU(
                ref_id="canvas_1",
                role="canvas_region",
                rect=Rect(x=100, y=100, width=200, height=100),
                confidence=0.9,
                actions=["drag", "draw"],
            )
        ])
        SNAPSHOT_STORE.put(snap)
        resp = run_action_chain(UIActionChainRequest(
            job_id=snap.job_id,
            snapshot_id=snap.snapshot_id,
            dry_run=True,
            steps=[
                UIActionChainStep(op="move_to", ref_id="canvas_1", rx=0.0, ry=0.5),
                UIActionChainStep(op="mouse_down", ref_id="canvas_1", rx=0.0, ry=0.5),
                UIActionChainStep(op="move_to", ref_id="canvas_1", rx=1.0, ry=0.5),
                UIActionChainStep(op="mouse_up"),
            ],
        ))
        self.assertEqual(resp.status, "OK")
        self.assertFalse(resp.executed)
        self.assertEqual(resp.trace[0]["x"], 100)
        self.assertEqual(resp.trace[2]["x"], 300)

    def test_high_risk_chain_requires_confirmation(self):
        snap = make_snapshot(elements=[
            UIElementCU(
                ref_id="delete_1",
                role="button",
                name="Delete",
                rect=Rect(x=10, y=10, width=80, height=30),
                confidence=0.9,
                actions=["click"],
                risk_hint="high",
            )
        ])
        SNAPSHOT_STORE.put(snap)
        resp = run_action_chain(UIActionChainRequest(
            job_id=snap.job_id,
            snapshot_id=snap.snapshot_id,
            steps=[UIActionChainStep(op="click", ref_id="delete_1")],
        ))
        self.assertEqual(resp.status, "NEEDS_CONFIRMATION")
        self.assertEqual(resp.error_code, "CONFIRMATION_REQUIRED")

    def test_action_chain_forwards_smooth_motion_profile(self):
        snap = make_snapshot(elements=[
            UIElementCU(
                ref_id="canvas_1",
                role="canvas_region",
                rect=Rect(x=100, y=100, width=200, height=100),
                confidence=0.9,
                actions=["drag", "draw"],
            )
        ])
        SNAPSHOT_STORE.put(snap)

        with patch("ui_computer_use.action_chain.move_mouse") as move_mouse:
            resp = run_action_chain(UIActionChainRequest(
                job_id=snap.job_id,
                snapshot_id=snap.snapshot_id,
                motion_profile="careful",
                default_move_duration_ms=321,
                settle_ms=0,
                verify=False,
                steps=[
                    UIActionChainStep(op="move_to", ref_id="canvas_1", rx=0.25, ry=0.50),
                ],
            ))

        self.assertEqual(resp.status, "OK")
        self.assertTrue(resp.executed)
        move_mouse.assert_called_once_with(
            150,
            150,
            duration_ms=321,
            motion_profile="careful",
        )


class TestSmoothControlModels(unittest.TestCase):
    def test_control_requests_default_to_smooth_motion(self):
        click = UIClickElementRequest(job_id="j", snapshot_id="s", ref_id="e")
        drag = UIDragWithinRequest(
            job_id="j",
            snapshot_id="s",
            ref_id="e",
            from_rx=0.0,
            from_ry=0.0,
            to_rx=1.0,
            to_ry=1.0,
        )
        scroll = UIScrollRequest(job_id="j")

        self.assertEqual(click.motion_profile, "smooth")
        self.assertGreater(click.move_duration_ms, 0)
        self.assertEqual(drag.motion_profile, "smooth")
        self.assertGreater(drag.move_duration_ms, 0)
        self.assertEqual(scroll.motion_profile, "smooth")
        self.assertGreater(scroll.move_duration_ms, 0)


class TestMCPSurfaceTools(unittest.TestCase):
    def test_mcp_discovery_includes_vnext_surface_tools(self):
        from mcp_sse_router import get_mcp_tools_list

        names = {tool["name"] for tool in get_mcp_tools_list()}
        self.assertIn("ui.drag_within", names)
        self.assertIn("ui.draw_line", names)
        self.assertIn("ui.action_chain", names)


if __name__ == "__main__":
    unittest.main()
