import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui_computer_use.seeker import find_target
from ui_computer_use_contract.ui_models import UISnapshotState, UIElementCU, Rect

class TestSeeker(unittest.TestCase):
    def test_evaluate_state_found(self):
        # Mock snapshot
        mock_snapshot = UISnapshotState(
            job_id="test_job",
            created_at=123456.0,
            snapshot_id="snap1",
            timestamp=12345.0,
            summary="Test",
            origin=[0, 0],
            elements=[
                UIElementCU(ref_id="e1", role="button", text="Settings", confidence=0.9, rect=Rect(x=0, y=0, width=10, height=10))
            ]
        )

        target = find_target(mock_snapshot, "Settings")
        self.assertIsNotNone(target)
        self.assertEqual(target.ref_id, "e1")

if __name__ == '__main__':
    unittest.main()
