import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import ptpbox_web_watchdog as watchdog


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.routes = {
            "/healthz": (200, b'{"ok":true}'),
            "/": (200, b"<"),
            "/api/status": (200, b'{"hostname":"PTPBox"}'),
        }

    def check(self):
        return watchdog.check_web(self.routes.__getitem__)

    def test_checks_end_to_end_status_even_when_liveness_passes(self):
        self.assertFalse(self.check().failed)
        self.routes["/api/status"] = (500, b'{"error":"ethtool I/O error"}')
        self.assertTrue(self.check().failed)
        self.assertIn("/api/status", self.check().detail)

    def test_dashboard_gaps_and_unexpected_failure(self):
        self.routes["/"] = (404, b'{"error":"web application is not installed"}')
        self.assertFalse(self.check().failed)
        self.assertIn("not installed", self.check().detail)
        self.routes["/"] = (503, b'{"error":"unavailable"}')
        self.assertTrue(self.check().failed)

    def test_authentication_is_not_an_outage(self):
        for code in (401, 403):
            self.routes["/api/status"] = (code, b"")
            self.assertFalse(self.check().failed)
            self.assertIn("requires authentication", self.check().detail)

    def test_bad_or_unreachable_health_response(self):
        self.routes["/healthz"] = (200, b"not JSON")
        self.assertTrue(self.check().failed)

        def disconnected(route):
            raise ConnectionRefusedError()

        self.assertTrue(watchdog.check_web(disconnected).failed)

    def test_restart_budget_persists_and_healthy_probe_rearms(self):
        bad = watchdog.Health(True, "test outage")
        good = watchdog.Health(False, "test recovery")
        state = watchdog.State()
        for when in (0, 30):
            state, restart = watchdog.step(state, bad, when)
            self.assertFalse(restart)
        state, restart = watchdog.step(state, bad, 60)
        self.assertTrue(restart)
        for when in (90, 120, 1200):
            state, restart = watchdog.step(state, bad, when)
            self.assertFalse(restart)

        state, restart = watchdog.step(state, good, 1210)
        self.assertEqual(state.failures, 0)
        self.assertFalse(restart)
        for when in (1220, 1250, 1280):
            state, restart = watchdog.step(state, bad, when)
        self.assertTrue(restart)

    def test_cooldown_survives_flapping(self):
        state = watchdog.State(3, True, 900)
        state, _ = watchdog.step(state, watchdog.Health(False, "healthy"), 10)
        for when in (30, 60, 90, 899):
            state, restart = watchdog.step(state, watchdog.Health(True, "failing"), when)
            self.assertFalse(restart)
        state, restart = watchdog.step(state, watchdog.Health(True, "failing"), 900)
        self.assertTrue(restart)

    def test_runtime_state_roundtrip_and_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            self.assertEqual(watchdog.read_state(state_file), watchdog.State())
            saved = watchdog.State(2, False, 73)
            watchdog.save_state(state_file, saved)
            self.assertEqual(watchdog.read_state(state_file), saved)
            state_file.write_text(json.dumps({"failures": 99}), encoding="utf-8")
            with self.assertRaises(ValueError):
                watchdog.read_state(state_file)
