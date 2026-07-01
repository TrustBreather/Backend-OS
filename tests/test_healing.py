import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui_computer_use.healing import detect_anomaly
from ui_computer_use_contract.ui_models import UISnapshotState, UIElementCU, Rect, ActiveWindowCU

class TestHealing(unittest.TestCase):
    def test_detect_anomaly(self):
        # Current state has an error dialog
        current = UISnapshotState(
            job_id="test_job",
            created_at=123456.0,
            snapshot_id="snap_err",
            timestamp=123.0,
            summary="Error Dialog",
            origin=[0, 0],
            active_window=ActiveWindowCU(title="Error - Something went wrong", is_active=True),
            elements=[
                UIElementCU(ref_id="e1", role="window", name="Error", confidence=0.9, rect=Rect(x=0, y=0, width=100, height=100)),
                UIElementCU(ref_id="e2", role="button", name="Close", confidence=0.9, rect=Rect(x=10, y=10, width=10, height=10))
            ]
        )

        # Previous state
        previous = UISnapshotState(
            job_id="test_job",
            created_at=123450.0,
            snapshot_id="snap_prev",
            timestamp=120.0,
            summary="Normal",
            origin=[0, 0],
            active_window=ActiveWindowCU(title="My Document - Editor", is_active=True),
            elements=[]
        )

        anomaly_type, action = detect_anomaly(previous, current)
        self.assertIsNotNone(anomaly_type)
        self.assertEqual(anomaly_type, "error_dialog")

if __name__ == '__main__':
    unittest.main()
