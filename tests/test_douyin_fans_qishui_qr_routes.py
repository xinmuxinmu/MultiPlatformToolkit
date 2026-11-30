"""Local QR route contract; no client launch or task dispatch."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, routes, qishui_qr_login


class QRRoutesTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def test_three_post_routes_forward_only_to_qr_manager(self):
        identifier = "a" * 32
        for name, body in (("start", {}), ("poll", {"login_id": identifier}),
                           ("cancel", {"login_id": identifier})):
            with self.subTest(action=name), patch.object(qishui_qr_login, name,
                    return_value={"ok": True, "stage": "waiting"}) as handler, \
                    patch.object(core, "start") as run:
                reply = self.client.post("/douyin-fans/api/qishui-login/qr/" + name, json=body)
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(reply.json(), {"ok": True, "stage": "waiting"})
                handler.assert_called_once_with(body)
                run.assert_not_called()

    def test_get_never_creates_or_polls_authentication(self):
        for name in ("start", "poll", "cancel"):
            with self.subTest(action=name), patch.object(qishui_qr_login, name) as handler:
                reply = self.client.get("/douyin-fans/api/qishui-login/qr/" + name)
                self.assertEqual(reply.status_code, 405)
                handler.assert_not_called()

    def test_request_requires_json_object(self):
        for name in ("start", "poll", "cancel"):
            with self.subTest(action=name), patch.object(qishui_qr_login, name) as handler:
                for body in (None, ["invalid"], "invalid", 4):
                    response = self.client.post("/douyin-fans/api/qishui-login/qr/" + name, json=body)
                    self.assertEqual(response.status_code, 422)
                handler.assert_not_called()


if __name__ == "__main__":
    unittest.main()

