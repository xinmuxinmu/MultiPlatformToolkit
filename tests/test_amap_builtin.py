"""Built-in Amap access works without captures or preconfigured state."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from modules.amap import activity, core, routes

BUILTIN_ID = "act_5d63084c"
EXPECTED_CONTEXT = {"act_id": BUILTIN_ID, "scene": ""}
SECRET = "synthetic-legacy-user-cookie-token"


class AmapBuiltinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "empty-data"
        self.client = Mock()
        self.snapshot = activity.normalize_activity({"actName": "内置测试活动", "isLogin": False})
        self.client.read.return_value = deepcopy(self.snapshot)
        self.service = core.AmapService(self.home, client=self.client)

    def write_state(self, state):
        self.home.mkdir(parents=True, exist_ok=True)
        self.service.path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def api(self):
        app = FastAPI()
        app.include_router(routes.router)
        patcher = patch.object(core, "SERVICE", self.service)
        patcher.start()
        self.addCleanup(patcher.stop)
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def assert_no_legacy_identity(self, value):
        encoded = json.dumps(value, ensure_ascii=False)
        self.assertNotIn(SECRET, encoded)
        for key in ("context", "capture", "capture_file", "imported_at", "uid", "cookie"):
            self.assertNotIn(key, value)

    def test_fresh_empty_directory_is_immediately_usable_and_get_is_local(self):
        self.assertFalse(self.home.exists())
        value = self.api().get("/amap/api/state")
        self.assertEqual(value.status_code, 200)
        body = value.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["capabilities"]["activity_read"])
        self.assertEqual(body["integration"]["mode"], "builtin")
        self.assertFalse(body["integration"]["capture_required"])
        self.assertFalse(body["capabilities"]["automatic_task_execution"])
        self.assertFalse(body["connection"]["is_login"])
        self.assert_no_legacy_identity(body)
        self.client.read.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_fresh_refresh_needs_no_archive_or_preexisting_configuration(self):
        self.assertFalse(self.service.path.exists())
        response = self.api().post("/amap/api/refresh", json={})
        self.assertEqual(response.status_code, 200)
        self.client.read.assert_called_once_with(EXPECTED_CONTEXT)
        value = response.json()
        self.assertEqual(value["activity"]["name"], "内置测试活动")
        self.assertTrue(all(task["progress"] is None for task in value["tasks"]))
        self.assert_no_legacy_identity(value)
        saved = json.loads(self.service.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], 3)
        self.assertEqual(saved["activity_id"], BUILTIN_ID)
        self.assert_no_legacy_identity(saved)

    def test_builtin_context_is_a_fresh_fixed_public_selection(self):
        value = activity.builtin_context()
        self.assertEqual(value, EXPECTED_CONTEXT)
        value["act_id"] = "modified"
        value["scene"] = "modified"
        self.assertEqual(activity.builtin_context(), EXPECTED_CONTEXT)

    def test_matching_v1_cache_survives_without_legacy_input_or_credentials(self):
        self.write_state({"version": 1,
            "context": {"act_id": BUILTIN_ID, "scene": "old-native-scene", "uid": SECRET},
            "activity": self.snapshot, "capture": {"cookie": SECRET},
            "imported_at": "2026-12-02T10:00:00+08:00", "uid": SECRET, "cookie": SECRET})
        value = self.service.state()
        self.assertEqual(value["activity"]["name"], self.snapshot["name"])
        self.assertEqual(value["activity"]["observed_at"], self.snapshot["observed_at"])
        self.assert_no_legacy_identity(value)
        self.client.read.assert_not_called()
        self.service.refresh()
        self.client.read.assert_called_once_with(EXPECTED_CONTEXT)
        saved = json.loads(self.service.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], 3)
        self.assert_no_legacy_identity(saved)

    def test_different_or_absent_v1_target_does_not_relabel_cached_activity(self):
        for context in ({"act_id": "other-activity", "scene": "old"}, {},
                        {"uid": SECRET}, {"act_id": None}):
            with self.subTest(context=context):
                self.write_state({"version": 1, "context": context,
                    "activity": self.snapshot, "capture": {"cookie": SECRET}})
                value = self.service.state()
                self.assertEqual(value["activity"], {})
                self.assertTrue(value["capabilities"]["activity_read"])
                self.assert_no_legacy_identity(value)
        self.service.refresh()
        self.client.read.assert_called_once_with(EXPECTED_CONTEXT)

    def test_altered_v2_target_clears_cache_and_cannot_change_refresh_destination(self):
        self.write_state({"version": 2, "activity_id": "other-activity",
            "activity": self.snapshot, "target": {"act_id": "attacker", "uid": SECRET},
            "context": {"act_id": "attacker", "scene": SECRET}})
        self.assertEqual(self.service.state()["activity"], {})
        value = self.service.refresh()
        self.client.read.assert_called_once_with(EXPECTED_CONTEXT)
        self.assert_no_legacy_identity(value)
        saved = json.loads(self.service.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["activity_id"], BUILTIN_ID)
        self.assertNotIn("target", saved)
        self.assert_no_legacy_identity(saved)

    def test_import_api_and_service_operation_are_removed(self):
        self.assertFalse(hasattr(self.service, "import_capture"))
        response = self.api().post("/amap/api/import-capture", json={"capture_file": SECRET})
        self.assertEqual(response.status_code, 404)
        self.client.read.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_refresh_rejects_client_supplied_target_credentials_or_capture(self):
        client = self.api()
        for value in ({"act_id": "other"}, {"scene": "other"}, {"uid": SECRET},
                      {"cookie": SECRET}, {"capture_file": SECRET},
                      {"target": {"act_id": "other"}}, {"url": "https://example.invalid"}):
            with self.subTest(value=value):
                response = client.post("/amap/api/refresh", json=value)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(SECRET, response.text)
        self.client.read.assert_not_called()

    def test_runtime_core_and_routes_do_not_import_capture_or_zipfile(self):
        program = r'''
import builtins
import os
import sys
os.environ['APP_DATA_DIR'] = sys.argv[1]
sys.path.insert(0, str(__import__('pathlib').Path.cwd() / 'src'))
import fastapi
real_import = builtins.__import__
def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    package = (globals or {}).get('__package__', '')
    if name in ('zipfile', 'modules.amap.capture') or (package == 'modules.amap' and 'capture' in (fromlist or ())):
        raise AssertionError('normal runtime must not load capture support')
    return real_import(name, globals, locals, fromlist, level)
builtins.__import__ = guarded_import
from modules.amap import core, routes
assert 'modules.amap.capture' not in sys.modules
assert core.SERVICE.state()['capabilities']['activity_read'] is True
'''
        result = subprocess.run([sys.executable, "-c", program, str(Path(self.tmp.name) / "runtime-data")], cwd=ROOT,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
