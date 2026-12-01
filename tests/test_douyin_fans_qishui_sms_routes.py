"""Local SMS route contract; never sends real messages or dispatches tasks."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import core, routes, qishui_sms_login


class SMSRoutesTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(routes.router)
        self.client = TestClient(self.app)

    @staticmethod
    def endpoint(action):
        return "/douyin-fans/api/qishui-login/sms/" + action

    def test_three_post_routes_forward_only_json_to_sms_manager(self):
        identifier = "a" * 32
        for action, body in (("send", {"phone": "synthetic-mobile"}),
                             ("confirm", {"login_id": identifier, "code": "123456"}),
                             ("cancel", {"login_id": identifier})):
            with self.subTest(action=action), patch.object(qishui_sms_login, action,
                    return_value={"ok": True, "stage": "waiting"}) as handler, \
                    patch.object(core, "start") as run:
                response = self.client.post(self.endpoint(action), json=body)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"ok": True, "stage": "waiting"})
                handler.assert_called_once_with(body)
                run.assert_not_called()

    def test_get_never_sends_or_confirms_authentication(self):
        for action in ("send", "confirm", "cancel"):
            with self.subTest(action=action), patch.object(qishui_sms_login, action) as handler, \
                    patch.object(core, "start") as run:
                response = self.client.get(self.endpoint(action))
                self.assertEqual(response.status_code, 405)
                handler.assert_not_called()
                run.assert_not_called()

    def test_request_requires_json_object(self):
        for action in ("send", "confirm", "cancel"):
            with self.subTest(action=action), patch.object(qishui_sms_login, action) as handler:
                for body in (None, ["invalid"], "invalid", 4, True):
                    response = self.client.post(self.endpoint(action), json=body)
                    self.assertEqual(response.status_code, 422)
                handler.assert_not_called()

    def test_query_parameters_cannot_replace_or_supplement_json(self):
        for action in ("send", "confirm", "cancel"):
            with self.subTest(action=action), patch.object(qishui_sms_login, action) as handler, \
                    patch.object(core, "start") as run:
                query = {"mobile": "synthetic-private-mobile", "code": "synthetic-private-code"}
                missing = self.client.post(self.endpoint(action), params=query)
                self.assertEqual(missing.status_code, 422)
                mixed = self.client.post(self.endpoint(action), params=query, json={})
                self.assertEqual(mixed.status_code, 400)
                self.assertFalse(mixed.json()["ok"])
                for secret in query.values():
                    self.assertNotIn(secret, mixed.text)
                handler.assert_not_called()
                run.assert_not_called()

    def test_sms_openapi_has_request_body_without_query_parameters(self):
        schema = self.app.openapi()
        for action in ("send", "confirm", "cancel"):
            with self.subTest(action=action):
                operation = schema["paths"][self.endpoint(action)]["post"]
                self.assertTrue(operation["requestBody"]["required"])
                self.assertEqual(operation["requestBody"]["content"]["application/json"]["schema"]["type"],
                                 "object")
                self.assertFalse(operation.get("parameters"))

    def test_existing_qr_route_summaries_explicitly_describe_pc_login(self):
        schema = self.app.openapi()
        for action in ("start", "poll", "cancel"):
            summary = schema["paths"]["/douyin-fans/api/qishui-login/qr/" + action]["post"]["summary"]
            self.assertIn("PC", summary)
            self.assertIn("电脑扫码", summary)


if __name__ == "__main__":
    unittest.main()
