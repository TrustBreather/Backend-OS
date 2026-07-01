import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui_computer_use.physics import (
    lz_complexity,
    katz_fd,
    spectral_flatness,
    FractionalStabilityMonitor,
    levenshtein_distance,
    compute_boundary_entropy
)
from ui_computer_use_contract.ui_models import TopologyProfile

class TestPhysics(unittest.TestCase):
    def test_lz_complexity(self):
        # 1010101010 -> 1, 0, 10, 101, 01, 0 -> 6
        self.assertEqual(lz_complexity("1010101010"), 6)

    def test_levenshtein(self):
        self.assertEqual(levenshtein_distance("kitten", "sitting"), 3)
        self.assertEqual(levenshtein_distance("flitten", "flitten"), 0)

    def test_fractional_monitor(self):
        monitor = FractionalStabilityMonitor(window_size=3)
        tp = TopologyProfile(lz_complexity=0.0, katz_fractal_dimension=0.0, spectral_flatness=0.0, signature="a")
        for _ in range(10):
            monitor.push(tp)
        self.assertTrue(monitor.is_stable())

if __name__ == '__main__':
    unittest.main()
