"""福利签到模块（modules/welfare）的离线测试。

覆盖：平台注册表、敏感字段掩码/留空保留、任务线程生命周期、路由契约、
适配器的账号解析与广告任务开关、桌面页表单与轮询流程。
所有网络调用均被 mock，不会发出真实请求。
"""
import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from modules.welfare import (  # noqa: E402
    bing_rewards, cmcc, core, gpt456, kkidc, kugou_elder, kugou_withdraw,
    kugou_youth, netease_yunbei, rainyun, routes,
)
from modules.welfare import login as welfare_login  # noqa: E402

VALID_FIELD_TYPES = {"text", "textarea", "secret", "bool", "int", "float"}


class _TempHome(unittest.TestCase):
    """把 core 的配置/状态目录重定向到临时目录。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="welfare_test_")
        self.home = Path(self._tmp.name)
        self._patches = [
            patch.object(core, "HOME", self.home),
            patch.object(core, "CONFIG_PATH", self.home / "config.json"),
            patch.object(core, "STATE_PATH", self.home / "state.json"),
            patch("requests.sessions.Session.request", side_effect=AssertionError("offline test attempted HTTP")),
        ]
        for p in self._patches:
            p.start()
        # 每个用例使用全新的任务对象，避免跨用例的线程/日志状态
        self._tasks_backup = dict(core.TASKS)
        core.TASKS.clear()
        core.TASKS.update({pid: core.Task() for pid in core.PLATFORM_IDS})

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        core.TASKS.clear()
        core.TASKS.update(self._tasks_backup)
        self._tmp.cleanup()


class RegistryTests(unittest.TestCase):
    def test_registered_welfare_platforms(self):
        self.assertEqual(core.PLATFORM_IDS, [
            "kkidc", "gpt456", "rainyun", "bing_rewards", "cmcc",
            "kugou_elder", "kugou_youth", "kugou_withdraw", "netease_yunbei",
            "telecom", "kuaishou",
        ])
        items = core.platforms()
        self.assertEqual([p["id"] for p in items], core.PLATFORM_IDS)

    def test_every_platform_has_metadata_fields_and_callables(self):
        for meta in core.platforms():
            pid = meta["id"]
            mod = core.adapter(pid)
            self.assertTrue(meta["name"], pid)
            self.assertTrue(meta["description"], pid)
            self.assertIsInstance(meta["ads_removed"], list, pid)
            self.assertIsInstance(meta["notes"], list, pid)
            self.assertTrue(callable(getattr(mod, "run", None)), pid)
            self.assertTrue(callable(getattr(mod, "status", None)), pid)
            keys = [f["key"] for f in meta["fields"]]
            self.assertEqual(len(keys), len(set(keys)), f"{pid} 字段 key 重复")
            for field in meta["fields"]:
                self.assertIn(field.get("type"), VALID_FIELD_TYPES, f"{pid}.{field.get('key')}")
                self.assertTrue(field.get("label"), f"{pid}.{field.get('key')} 缺少 label")

    def test_restored_ad_platforms_expose_configuration(self):
        by_id = {p["id"]: p for p in core.platforms()}
        for pid in ("kugou_elder", "kugou_youth", "netease_yunbei"):
            self.assertEqual(by_id[pid]["ads_removed"], [], pid)
            self.assertTrue(any(field["type"] == "bool" for field in by_id[pid]["fields"]), pid)
        for pid in ("kkidc", "gpt456", "rainyun", "bing_rewards", "cmcc", "kugou_withdraw"):
            self.assertEqual(by_id[pid]["ads_removed"], [], pid)


class ConfigSecurityTests(_TempHome):
    def test_secret_is_masked_and_blank_save_keeps_old_value(self):
        saved = core.save_config("kkidc", {"cookies": "备注#sid=abc; uid=1"})
        self.assertTrue(saved["has_cookies"])
        self.assertEqual(saved["cookies"], "")

        pub = core.public_config("kkidc")
        self.assertNotIn("sid=abc", json.dumps(pub, ensure_ascii=False))
        self.assertEqual(core.load_config("kkidc")["cookies"], "备注#sid=abc; uid=1")

        again = core.save_config("kkidc", {"cookies": "   "})
        self.assertTrue(again["has_cookies"])
        self.assertEqual(core.load_config("kkidc")["cookies"], "备注#sid=abc; uid=1")

        replaced = core.save_config("kkidc", {"cookies": "新备注#sid=xyz"})
        self.assertTrue(replaced["has_cookies"])
        self.assertEqual(core.load_config("kkidc")["cookies"], "新备注#sid=xyz")

    def test_int_field_falls_back_to_default_on_garbage(self):
        core.save_config("gpt456", {"gap_seconds": "abc"})
        self.assertEqual(core.load_config("gpt456")["gap_seconds"], 5)
        core.save_config("gpt456", {"gap_seconds": "12"})
        self.assertEqual(core.load_config("gpt456")["gap_seconds"], 12)

    def test_unknown_keys_are_ignored(self):
        core.save_config("kkidc", {"cookies": "a#b=1", "hacker": "x"})
        self.assertNotIn("hacker", core.load_config("kkidc"))

    def test_removed_douyin_config_is_preserved_without_entering_welfare_tasks(self):
        legacy = {"account_id": "shared-account-kept"}
        core._write_json(core.CONFIG_PATH, {"douyin": legacy})
        core.save_config("kkidc", {"cookies": "a#b=1"})
        with patch.object(core, "has_credentials", return_value=False) as credentials:
            self.assertNotIn("douyin", [item["id"] for item in core.platforms()])
            self.assertEqual(core.start_all(), {
                "started": [], "skipped": core.PLATFORM_IDS, "running": [],
            })
            self.assertEqual(core.start_all(["douyin"]), {
                "started": [], "skipped": [], "running": [],
            })
        self.assertNotIn("douyin", [call.args[0] for call in credentials.call_args_list])
        self.assertNotIn("douyin", core.TASKS)
        self.assertEqual(core._read_json(core.CONFIG_PATH)["douyin"], legacy)
        with self.assertRaises(core.WelfareError):
            core.adapter("douyin")
        self.assertEqual(welfare_login.info("douyin"), welfare_login.info("nope"))


class FakeAdapter:
    # 字段与 kkidc 对齐，这样走 routes 时 load_config 能取到刚保存的 cookies
    FIELDS = [{"key": "cookies", "label": "Cookie 列表", "type": "textarea", "secret": True, "default": ""}]

    def __init__(self):
        self.received = None
        self.gate = threading.Event()
        self.gate.set()

    def run(self, config, log):
        self.received = config
        log("开始执行")
        self.gate.wait(3)
        log("执行完毕")
        return {"ok": True, "summary": "1/1 个账号完成", "accounts": [{"name": "测试号", "ok": True}]}

    def status(self, config, log):
        log("查询余额")
        return {"kind": "status", "summary": "余额 100", "accounts": [{"name": "测试号", "ok": True, "balance": 100}]}


class TaskThreadTests(_TempHome):
    def test_task_runs_in_thread_streams_logs_and_persists_state(self):
        fake = FakeAdapter()
        fake.gate.clear()
        t = core.task("kkidc")
        with patch.object(core, "adapter", return_value=fake):
            self.assertTrue(t.start("kkidc", {"token": "secret-token"}))
            self.assertFalse(t.start("kkidc", {"token": "secret-token"}))  # 运行中拒绝重复启动
            fake.gate.set()
            deadline = time.time() + 5
            while time.time() < deadline and not t.snapshot()["done"]:
                time.sleep(0.02)
        snap = t.snapshot()
        self.assertTrue(snap["done"])
        self.assertFalse(snap["running"])
        messages = [x["message"] for x in snap["logs"]]
        self.assertEqual(messages, ["开始执行", "执行完毕"])
        self.assertEqual(t.snapshot(since=1)["logs"][0]["id"], 2)
        self.assertEqual(snap["summary"]["summary"], "1/1 个账号完成")
        self.assertIn("finished_at", snap["summary"])
        cached = core.load_state("kkidc")
        self.assertEqual(cached["kind"], "run")
        self.assertEqual(cached["summary"], "1/1 个账号完成")
        # 线程拿到的是配置副本，不共享引用
        self.assertIsNot(fake.received, t.summary)
        self.assertEqual(fake.received, {"token": "secret-token"})

    def test_task_exception_is_captured_as_failed_summary(self):
        class Boom:
            FIELDS = []
            def run(self, config, log):
                log("要炸了")
                raise RuntimeError("boom")
            def status(self, config, log):
                return {}

        t = core.task("kkidc")
        with patch.object(core, "adapter", return_value=Boom()):
            self.assertTrue(t.start("kkidc", {}))
            deadline = time.time() + 5
            while time.time() < deadline and not t.snapshot()["done"]:
                time.sleep(0.02)
        snap = t.snapshot()
        self.assertFalse(snap["summary"]["ok"])
        self.assertIn("boom", snap["summary"]["error"])
        self.assertTrue(any("执行异常" in x["message"] for x in snap["logs"]))

    def test_task_without_any_log_still_writes_reason_into_log_panel(self):
        class SilentRefuse:
            FIELDS = []
            def run(self, config, log):
                return {"ok": False, "summary": "未配置 Cookie", "error": "请先在配置中填写 Cookie"}
            def status(self, config, log):
                return {}

        t = core.task("kkidc")
        with patch.object(core, "adapter", return_value=SilentRefuse()):
            self.assertTrue(t.start("kkidc", {}))
            deadline = time.time() + 5
            while time.time() < deadline and not t.snapshot()["done"]:
                time.sleep(0.02)
        snap = t.snapshot()
        self.assertTrue(snap["done"])
        self.assertEqual([x["message"] for x in snap["logs"]], ["未配置 Cookie：请先在配置中填写 Cookie"])
        self.assertEqual(snap["summary"]["summary"], "未配置 Cookie")

    def test_start_all_starts_configured_platforms_and_skips_unconfigured_or_running(self):
        core.save_config("kkidc", {"cookies": "备注#sid=1"})
        core.save_config("gpt456", {"accounts": "账号#user#pass"})
        core.TASKS["gpt456"].running = True
        with patch.object(core.TASKS["kkidc"], "start", return_value=True) as start:
            result = core.start_all()
        start.assert_called_once_with("kkidc", core.load_config("kkidc"))
        self.assertEqual(result["started"], ["kkidc"])
        self.assertEqual(result["running"], ["gpt456"])
        self.assertEqual(result["skipped"], [
            "rainyun", "bing_rewards", "cmcc", "kugou_elder", "kugou_youth",
            "kugou_withdraw", "netease_yunbei",
            "telecom", "kuaishou",
        ])

    def test_refresh_runs_status_and_saves_state(self):
        fake = FakeAdapter()
        with patch.object(core, "adapter", return_value=fake):
            result = core.refresh("kkidc")
        self.assertTrue(result["ok"])
        self.assertEqual(core.load_state("kkidc")["kind"], "status")
        self.assertEqual(core.load_state("kkidc")["summary"], "余额 100")
        self.assertEqual(result["logs"], ["查询余额"])


class RouteTests(_TempHome):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def test_state_returns_platform_list_and_masks_config(self):
        core.save_config("kkidc", {"cookies": "备注#sid=abc"})
        resp = self.client.get("/welfare/api/state", params={"platform": "kkidc"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["platform"], "kkidc")
        self.assertEqual([p["id"] for p in data["platforms"]], core.PLATFORM_IDS)
        self.assertTrue(data["config"]["has_cookies"])
        self.assertNotIn("sid=abc", json.dumps(data, ensure_ascii=False))

    def test_invalid_platform_is_rejected_everywhere(self):
        for method, path, body in [
            ("get", "/welfare/api/state?platform=nope", None),
            ("post", "/welfare/api/save", {"platform": "nope", "config": {}}),
            ("post", "/welfare/api/run", {"platform": "nope"}),
            ("post", "/welfare/api/refresh", {"platform": "nope"}),
            ("get", "/welfare/api/logs?platform=nope", None),
        ]:
            resp = getattr(self.client, method)(path, json=body) if body is not None else getattr(self.client, method)(path)
            self.assertEqual(resp.status_code, 400, path)
            self.assertFalse(resp.json()["ok"])
            self.assertTrue(resp.json()["error"])

    def test_save_run_poll_flow_with_fake_adapter(self):
        fake = FakeAdapter()
        fake.gate.clear()
        resp = self.client.post("/welfare/api/save", json={"platform": "kkidc", "config": {"cookies": "备注#sid=1"}})
        self.assertTrue(resp.json()["ok"])
        self.assertTrue(resp.json()["config"]["has_cookies"])
        self.assertEqual(resp.json()["config"]["cookies"], "")  # 不回传明文

        with patch.object(core, "adapter", return_value=fake):
            resp = self.client.post("/welfare/api/run", json={"platform": "kkidc"})
            self.assertEqual(resp.json(), {"ok": True, "error": ""})
            conflict = self.client.post("/welfare/api/run", json={"platform": "kkidc"})
            self.assertFalse(conflict.json()["ok"])
            fake.gate.set()
            deadline = time.time() + 5
            snap = {}
            while time.time() < deadline:
                snap = self.client.get("/welfare/api/logs", params={"platform": "kkidc", "since": 0}).json()
                if snap["done"]:
                    break
                time.sleep(0.02)
        self.assertTrue(snap["done"])
        self.assertEqual([x["message"] for x in snap["logs"]], ["开始执行", "执行完毕"])
        self.assertEqual(fake.received, {"cookies": "备注#sid=1"})
        again = self.client.get("/welfare/api/logs", params={"platform": "kkidc", "since": snap["seq"]}).json()
        self.assertEqual(again["logs"], [])

    def test_run_all_route_returns_started_skipped_and_running(self):
        with patch.object(core, "start_all", return_value={
                "started": ["kkidc"], "skipped": ["gpt456"], "running": []}) as start_all:
            resp = self.client.post("/welfare/api/run-all")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "started": ["kkidc"],
                                       "skipped": ["gpt456"], "running": []})
        start_all.assert_called_once_with()

    def test_run_all_route_accepts_platform_filter_and_rejects_bad_filter(self):
        with patch.object(core, "start_all", return_value={
                "started": ["gpt456"], "skipped": [], "running": []}) as start_all:
            resp = self.client.post("/welfare/api/run-all", json={"platforms": ["gpt456"]})
            self.assertEqual(resp.status_code, 200)
            start_all.assert_called_once_with(["gpt456"])
        with patch.object(core, "start_all", return_value={
                "started": [], "skipped": [], "running": []}) as start_all:
            resp = self.client.post("/welfare/api/run-all", json={"platforms": []})
            self.assertEqual(resp.status_code, 200)
            start_all.assert_called_once_with([])
        for body in ({"platforms": "kkidc"}, {"platforms": ["nope"]}):
            resp = self.client.post("/welfare/api/run-all", json=body)
            self.assertEqual(resp.status_code, 400, body)
            self.assertFalse(resp.json()["ok"])

    def test_start_all_only_starts_requested_platforms(self):
        class FakeTask:
            def __init__(self, running=False, accepted=True):
                self.running = running
                self.accepted = accepted
                self.started = []

            def start(self, pid, config):
                self.started.append(pid)
                return self.accepted

        tasks = {"kkidc": FakeTask(), "gpt456": FakeTask(), "cmcc": FakeTask(running=True)}
        with patch.object(core, "TASKS", tasks), \
                patch.object(core, "has_credentials", side_effect=lambda pid: pid != "kkidc"):
            result = core.start_all(["gpt456", "kkidc", "cmcc", "gpt456"])
        self.assertEqual(result, {"started": ["gpt456"], "skipped": ["kkidc"], "running": ["cmcc"]})
        self.assertEqual(tasks["gpt456"].started, ["gpt456"])
        self.assertEqual(tasks["kkidc"].started, [])


class AdapterParserTests(unittest.TestCase):
    def test_kkidc_parse_accounts(self):
        raw = "主号#sid=1; uid=2\n\n无名 cookie\n空备注#\n"
        self.assertEqual(kkidc.parse_accounts(raw), [
            ("主号", "sid=1; uid=2"),
            ("账号3", "无名 cookie"),
        ])

    def test_gpt456_parse_accounts(self):
        accs = gpt456.parse_accounts("alice----pw1\n\nbob::pw2\ncarol&pw3\n无分隔符")
        self.assertEqual([(a["username"], a["password"]) for a in accs],
                         [("alice", "pw1"), ("bob", "pw2"), ("carol", "pw3")])
        self.assertTrue(all(a["base_url"] == "https://gpt.api456.me" for a in accs))
        js = gpt456.parse_accounts('[{"username":"u1","password":"p1","base_url":"https://x.example/","name":"N1"}]')
        self.assertEqual(js[0]["base_url"], "https://x.example")
        self.assertEqual(js[0]["name"], "N1")

    def test_rainyun_parse_accounts(self):
        raw = "备注#user#pass\n只有两段#pass2\n全角｜user3｜pass3\n缺段#只有一段\n"
        self.assertEqual(rainyun.parse_accounts(raw), [
            ("备注", "user", "pass"),
            ("只有两段", "只有两段", "pass2"),
            ("全角", "user3", "pass3"),
            ("缺段", "缺段", "只有一段"),
        ])

    def test_cmcc_validate(self):
        self.assertTrue(cmcc.validate({"app_token": "", "phone": "13800000000"}))
        self.assertTrue(cmcc.validate({"app_token": "x", "phone": "123"}))
        self.assertTrue(cmcc.validate({"app_token": "x", "phone": "23800000000"}))
        self.assertIsNone(cmcc.validate({"app_token": "x", "phone": "13800000000"}))

    def test_bing_split_cookies(self):
        self.assertEqual(bing_rewards._split_cookies("A#c=1\n\nc=2\n"), [("A", "c=1"), ("账号3", "c=2")])

    def test_netease_parse_accounts_requires_music_u(self):
        raw = "主号#MUSIC_U=abc; deviceId=d1\n无效#foo=bar\n\nMUSIC_U=solo"
        self.assertEqual(netease_yunbei.parse_accounts(raw), [
            ("主号", "MUSIC_U=abc; deviceId=d1"),
            ("账号4", "MUSIC_U=solo"),
        ])

    def test_netease_parse_cookie_and_eapi_roundtrip(self):
        ck = netease_yunbei.parse_cookie("MUSIC_U=abc; __csrf=csrf1;deviceId = d1")
        self.assertEqual(ck["MUSIC_U"], "abc")
        self.assertEqual(ck["__csrf"], "csrf1")
        self.assertEqual(ck["deviceId"], "d1")
        params = netease_yunbei.eapi_params("/api/test", {"a": 1, "b": "中文"})
        self.assertEqual(len(params) % 32, 0)  # 16 字节分组的十六进制长度
        plain = netease_yunbei._aes_ecb_decrypt(netease_yunbei.EAPI_KEY, bytes.fromhex(params)).decode("utf-8")
        uri, data_text, digest = plain.split("-36cd479b6b5-")
        self.assertEqual(uri, "/api/test")
        self.assertEqual(data_text, '{"a":1,"b":"中文"}')
        self.assertEqual(digest, netease_yunbei._md5(f"nobody/api/testuse{data_text}md5forencrypt"))

    def test_kugou_sign_self_tests(self):
        self.assertTrue(kugou_elder.self_test())
        self.assertTrue(kugou_youth.self_test())

    def test_kugou_withdraw_parse_levels(self):
        self.assertEqual(kugou_withdraw._parse_levels("10000, 5000，20000"), [10000, 5000, 20000])
        self.assertEqual(kugou_withdraw._parse_levels(""), [])


class _FakeResp:
    def __init__(self, status_code, payload=None, text="", reason=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text if payload is None else json.dumps(payload, ensure_ascii=False)
        self.reason = reason

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeTransport:
    """代替 requests.Session，只记录请求并按路由返回预置响应。"""

    def __init__(self, routes):
        self.headers = {}
        self.calls = []
        self._routes = routes

    def _send(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "headers": dict(kwargs.get("headers") or {}),
                           "json": kwargs.get("json")})
        path = url[len(rainyun.API_BASE):]
        item = self._routes.get((method, path))
        if isinstance(item, list):
            return item.pop(0)
        return item

    def get(self, url, **kwargs):
        return self._send("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._send("POST", url, **kwargs)

    def request(self, method, url, **kwargs):
        return self._send(method, url, **kwargs)


class RainyunCheckinTests(unittest.TestCase):
    """雨云签到：POST 必须带 X-CSRF-Token，且按 JSON 业务码（而非 HTTP 状态码）判定结果。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patched_home = patch.object(core, "HOME", Path(temporary.name))
        patched_home.start()
        self.addCleanup(patched_home.stop)

    def _signer(self, routes):
        signer = rainyun.Signer("u", "p", lambda _msg: None)
        transport = _FakeTransport(routes)
        signer.sess.s = transport
        return signer, transport

    def test_post_attaches_csrf_header(self):
        sess = rainyun.Session()
        transport = _FakeTransport({("POST", "/user/reward/tasks"): _FakeResp(200, {"code": 200})})
        sess.s = transport
        sess.csrf_token = "tk_abc"
        self.assertEqual(sess.post("/user/reward/tasks", data={"task_name": "每日签到"}), {"code": 200})
        self.assertEqual(transport.calls[0]["headers"].get("X-CSRF-Token"), "tk_abc")

    def test_do_checkin_sends_csrf_header_and_succeeds(self):
        signer, transport = self._signer({
            ("GET", "/user/csrf"): _FakeResp(200, {"code": 200, "data": "tk_abc"}),
            ("POST", "/user/reward/tasks"): _FakeResp(200, {"code": 200, "data": "ok"}),
        })
        ok, msg = signer.do_checkin()
        self.assertTrue(ok)
        self.assertEqual(msg, "签到成功")
        post_call = [c for c in transport.calls if c["method"] == "POST"][0]
        self.assertEqual(post_call["headers"].get("X-CSRF-Token"), "tk_abc")

    def test_http_400_with_code_10004_is_captcha_required_not_exception(self):
        signer, _ = self._signer({
            ("GET", "/user/csrf"): _FakeResp(200, {"code": 200, "data": "tk_abc"}),
            ("POST", "/user/reward/tasks"): _FakeResp(400, {"code": 10004, "message": "验证码校验失败"}),
        })
        ok, msg = signer.do_checkin()
        self.assertFalse(ok)
        self.assertEqual(msg, "需要验证码")

    def test_http_403_with_code_10012_reports_csrf_failure_message(self):
        signer, _ = self._signer({
            ("GET", "/user/csrf"): _FakeResp(200, {"code": 200, "data": "tk_abc"}),
            ("POST", "/user/reward/tasks"): _FakeResp(403, {"code": 10012, "message": "CSRFToken 验证失败"}),
        })
        ok, msg = signer.do_checkin()
        self.assertFalse(ok)
        self.assertIn("CSRF Token 校验失败", msg)
        self.assertIn("CSRFToken 验证失败", msg)
        self.assertNotIn("Client Error", msg)

    def test_csrf_fetch_failure_blocks_post(self):
        signer, transport = self._signer({
            ("GET", "/user/csrf"): _FakeResp(500, text="<html>bad gateway</html>", reason="Internal Server Error"),
        })
        ok, msg = signer.do_checkin()
        self.assertFalse(ok)
        self.assertIn("CSRF Token 获取失败", msg)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0]["method"], "GET")

    def test_sign_with_captcha_sends_csrf_header_and_reports_rejected_ticket(self):
        signer, transport = self._signer({
            ("GET", "/user/csrf"): _FakeResp(200, {"code": 200, "data": "tk_abc"}),
            ("POST", "/user/reward/tasks"): _FakeResp(400, {"code": 10004, "message": "验证码校验失败"}),
        })
        with patch.object(signer, "solve_captcha", return_value=("ticket-1", "rand-1")), \
                patch.object(rainyun.time, "sleep"):
            ok, msg = signer.sign_with_captcha({})
        self.assertFalse(ok)
        self.assertIn("验证码校验未通过", msg)
        post_call = [c for c in transport.calls if c["method"] == "POST"][0]
        self.assertEqual(post_call["headers"].get("X-CSRF-Token"), "tk_abc")

    def test_login_code_10004_is_reported_as_captcha_required(self):
        signer, _ = self._signer({
            ("POST", "/user/login"): _FakeResp(400, {"code": 10004, "message": "验证码校验失败"}),
        })
        self.assertFalse(signer.login())

    def test_api_key_signer_sets_header_and_reads_points(self):
        signer = rainyun.ApiKeySigner("rk_test_key", lambda _msg: None)
        self.assertEqual(signer.s.headers.get("x-api-key"), "rk_test_key")
        signer.s = _FakeTransport({("GET", "/user/"): _FakeResp(200, {"code": 200, "data": {"Points": 321}})})
        self.assertEqual(signer.get_points(), 321)

    def test_run_prefers_api_key_mode_without_login_or_csrf(self):
        signer = rainyun.ApiKeySigner("rk_test_key", lambda _msg: None)
        transport = _FakeTransport({
            ("GET", "/user/"): [_FakeResp(200, {"code": 200, "data": {"Points": 200}}),
                                _FakeResp(200, {"code": 200, "data": {"Points": 700}})],
            ("GET", "/user/reward/tasks"): [
                _FakeResp(200, {"code": 200, "data": [{"Name": "每日签到", "Status": 0}]}),
                _FakeResp(200, {"code": 200, "data": [{"Name": "每日签到", "Status": 2}]}),
            ],
            ("POST", "/user/reward/tasks"): _FakeResp(200, {"code": 200, "data": "ok"}),
        })
        signer.s = transport
        logs = []
        with patch.object(rainyun, "ApiKeySigner", lambda _key, _log: signer):
            result = rainyun.run({"api_key": "rk_test_key", "accounts": ""}, logs.append)
        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"], "1/1 个账号签到成功")
        self.assertEqual(result["accounts"][0]["sign_message"], "签到成功")
        self.assertEqual(result["accounts"][0]["points"], 700)
        post_call = [c for c in transport.calls if c["method"] == "POST"][0]
        self.assertEqual(post_call["json"], {"task_name": "每日签到", "reward": "point"})
        self.assertNotIn("X-CSRF-Token", post_call["headers"])
        self.assertFalse(any(c["url"].endswith("/user/login") for c in transport.calls))
        self.assertTrue(any("API 密钥模式不执行自动提现" in line for line in logs))

    def test_api_key_mode_reports_server_captcha_message_honestly(self):
        signer = rainyun.ApiKeySigner("rk_test_key", lambda _msg: None)
        transport = _FakeTransport({
            ("GET", "/user/"): _FakeResp(200, {"code": 200, "data": {"Points": 200}}),
            ("GET", "/user/reward/tasks"): _FakeResp(200, {"code": 200, "data": [{"Name": "每日签到", "Status": 0}]}),
            ("POST", "/user/reward/tasks"): _FakeResp(400, {"code": 10004, "message": "验证码校验失败"}),
        })
        signer.s = transport
        with patch.object(rainyun, "ApiKeySigner", lambda _key, _log: signer):
            result = rainyun.run({"api_key": "rk_test_key"}, lambda _msg: None)
        self.assertFalse(result["ok"])
        self.assertIn("人机验证", result["accounts"][0]["sign_message"])
        self.assertIn("验证码校验失败", result["accounts"][0]["sign_message"])


class AdTaskConfigurationTests(unittest.TestCase):
    AD_TASK_IDS_ELDER = {9, 45, 1107, 1129, 1164}
    AD_TASK_IDS_YOUTH = {9, 45, 2022, 2124}

    def test_kugou_elder_task_list_restores_ad_tasks(self):
        ids = {row[0] for row in kugou_elder.TASK_LIST}
        self.assertTrue({9, 45, 3001, 1105, 1108, 23, 1101, 3003} <= ids)

    def test_kugou_elder_submit_never_calls_double_chain(self):
        calls = []

        def fake_api(path, params=None, data=None, method="GET", _retry=None):
            calls.append((path, params, copy.deepcopy(data)))
            return {"status": 1, "data": {"awards": {"coins": 100}, "double_code": "dc-123"}}

        with patch.object(kugou_elder, "api", fake_api), \
                patch.dict(kugou_elder.CFG, {"double_always": False}):
            coins, resp, err = kugou_elder.submit_task(3003, 100)
        self.assertEqual(coins, 100)
        self.assertEqual(err, "")
        self.assertEqual(len(calls), 1)
        path, params, body = calls[0]
        self.assertEqual(path, "/task/submit")
        self.assertNotIn("double_code", body)
        self.assertNotIn("use_uni_award", body)
        self.assertEqual(body["taskid"], 3003)
        self.assertEqual(resp["data"]["double_code"], "dc-123")  # 响应里的翻倍码被忽略

    def test_kugou_elder_collect_only_touches_kept_tasks(self):
        submitted = []

        def fake_info(tid, source=None):
            if tid == 1108:
                return {}, {"done_count": 0, "max_done_count": 4,
                            "meals": [{"id": 1, "state": 0}, {"id": 2, "state": 1}]}
            return {}, {"done_count": 0, "max_done_count": 2}

        with patch.object(kugou_elder, "do_signon", return_value=(True, "签到成功")), \
                patch.object(kugou_elder, "get_task_info", side_effect=fake_info), \
                patch.object(kugou_elder, "submit_task", side_effect=lambda tid, *a, **k: (submitted.append(tid) or (10, {"status": 1}, ""))), \
                patch.object(kugou_elder, "sleep_rand", lambda: None), \
                patch.object(kugou_elder, "run_listen", return_value=0), \
                patch.dict(kugou_elder.CFG, {"shuffle_tasks": False, "ad_enable": False, "tryplay_enable": False}):
            total = kugou_elder.collect_tasks()
        self.assertEqual(set(submitted), {3001, 1105, 1108, 23, 1101, 3003})
        self.assertEqual(submitted.count(1108), 1)  # 只提交开放的餐次
        self.assertEqual(set(submitted) & self.AD_TASK_IDS_ELDER, set())
        self.assertEqual(total, 10 * len(submitted))
        self.assertLessEqual(set(submitted), set(kugou_elder.EXPECTED_CAP))

    def test_kugou_youth_restores_ads_and_keeps_original_sdk_limit(self):
        self.assertTrue(kugou_youth.DEFAULTS["ad_enable"])
        self.assertTrue(kugou_youth.DEFAULTS["double_enable"])
        self.assertIn(2124, kugou_youth.CFG["skip_taskids"])

    def test_kugou_youth_submit_never_calls_double_chain(self):
        calls = []

        def fake_api(path, params=None, data=None, method="GET", _retry=None, prefix="/yutc"):
            calls.append((path, copy.deepcopy(data), method))
            return {"status": 1, "data": {"awards": {"coins": 200}, "double_code": "dc-456"}}

        with patch.object(kugou_youth, "api", fake_api), \
                patch.dict(kugou_youth.CFG, {"double_always": False}):
            coins, resp, err = kugou_youth.submit_task_full(2002, 100)
        self.assertEqual(coins, 200)
        self.assertEqual(err, "")
        self.assertEqual(len(calls), 1)
        path, body, method = calls[0]
        self.assertEqual(path, "/youth/v1/task/submit")
        self.assertEqual(method, "POST")
        self.assertNotIn("double_code", body)
        self.assertNotIn("use_uni_award", body)

    def test_kugou_youth_collect_skips_ad_tasks(self):
        tasks = [
            {"profile": {"taskid": 9, "name": "刷创意视频", "open": 1, "show_coins": 100}, "state": {"done_count": 0}},
            {"profile": {"taskid": 45, "name": "直达广告", "open": 1, "show_coins": 200}, "state": {"done_count": 0}},
            {"profile": {"taskid": 2022, "name": "我页广告", "open": 1, "show_coins": 100}, "state": {"done_count": 0}},
            {"profile": {"taskid": 2124, "name": "下载试玩", "open": 0}, "state": {"done_count": 0}},
            {"profile": {"taskid": 2002, "name": "每日小任务", "open": 1, "show_coins": 50, "max_done_count": 1},
             "state": {"done_count": 0}},
        ]
        submitted = []
        with patch.object(kugou_youth, "get_infos", return_value={"status": 1, "data": {"tasks": tasks}}), \
                patch.object(kugou_youth, "do_signon", return_value=(True, "签到成功")), \
                patch.object(kugou_youth, "submit_task_full",
                             side_effect=lambda tid, *a, **k: (submitted.append(tid) or (50, {"status": 1}, ""))), \
                patch.object(kugou_youth, "sleep_rand", lambda: None), \
                patch.dict(kugou_youth.CFG, {"skip_taskids": sorted(self.AD_TASK_IDS_YOUTH)}):
            total = kugou_youth.collect_tasks()
        self.assertEqual(submitted, [2002])
        self.assertEqual(total, 50)
        self.assertEqual(set(submitted) & self.AD_TASK_IDS_YOUTH, set())

    def test_kugou_youth_welfare_read_restores_ad_endpoint(self):
        paths = [row[0] for row in getattr(kugou_youth, "WELFARE_READ", [])]
        self.assertIn("/v1/ad/get_ad_vip_time", paths)

    def test_netease_ad_task_switches_are_available(self):
        self.assertEqual(netease_yunbei.ADS_REMOVED, [])
        self.assertTrue(netease_yunbei.DEFAULTS["video_enable"])
        self.assertTrue(netease_yunbei.DEFAULTS["chest_enable"])


class AuthorPromoRemovalTests(unittest.TestCase):
    """原脚本里由撰写者 / 脚本库塞进去的广告（页头页脚广告块、QQ 群、作者署名、推荐链接、发码引流、面板推送等）
    不得出现在移植后的模块代码里。"""

    PROMO_MARKERS = (
        "345yun", "xmox", "429274456", "1077801222", "433030897", "619866778",
        "脚本库", "免责声明", "满天星", "By-cyt", "走走", "rafsrchae", "9EBB0665",
        "发码", "公众号", "QQ群", "青龙", "Dumb-Panel", "SendNotify", "Server酱", "Bark",
        "sctapi", "ftqq",
    )

    def test_adapter_sources_have_no_author_promo(self):
        welfare_dir = SRC / "modules" / "welfare"
        files = sorted(welfare_dir.glob("*.py")) + [
            SRC / "app" / "desktop" / "welfare_page.py",
            SRC / "app" / "desktop" / "welfare_login.py",
        ]
        self.assertGreaterEqual(len(files), 11)
        for path in files:
            text = path.read_text("utf-8")
            for marker in self.PROMO_MARKERS:
                self.assertNotIn(marker, text, f"{path.name} 残留撰写者广告标记：{marker}")

    def test_platform_metadata_shown_in_ui_has_no_author_promo(self):
        dumped = json.dumps(core.platforms(), ensure_ascii=False)
        for marker in self.PROMO_MARKERS:
            self.assertNotIn(marker, dumped, marker)

    def test_no_ad_referral_or_promo_urls_in_sources(self):
        """模块源码里的外部域名只允许平台官方接口与雨云默认验证码求解服务。"""
        import re
        allowed_hosts = {
            "cn.bing.com", "rewards.bing.com", "www.bing.com", "wx.10086.cn",
            "gpt.api456.me", "my.kkidc.com", "gateway.kugou.com", "h5.kugou.com",
            "login-user.kugou.com", "music.163.com",
            "api.v2.rainyun.com", "app.rainyun.com", "mf.yinxiaoxing.dpdns.org",
            "api.kaixinyf.cn", "h5.kaixinyf.cn", "ai.imusic.cn", "m.imusic.cn",
            "appgologin.189.cn", "open.e.189.cn", "appfuwu.189.cn",
            "open.weixin.qq.com", "api.weixin.qq.com", "long.open.weixin.qq.com",
            "www.kuaishou.com", "id.kuaishou.com", "passport.kuaishou.com",
            "encourage.kuaishou.com", "nebula.kuaishou.com",
            "login.189.cn",
        }
        pattern = re.compile(r"https?://([A-Za-z0-9.\-_]+)")
        for path in sorted((SRC / "modules" / "welfare").glob("*.py")):
            hosts = set(pattern.findall(path.read_text("utf-8")))
            self.assertEqual(hosts - allowed_hosts, set(), path.name)


class QuickLoginTests(_TempHome):
    """扫码登录 / 浏览器快捷登录（全部离线 mock）。"""

    def test_login_info_reports_supported_platforms(self):
        modes = {"kugou_youth": "qr", "kugou_elder": "qr", "kugou_withdraw": "wechat",
                 "netease_yunbei": "browser", "bing_rewards": "browser", "kkidc": "browser",
                 "gpt456": "form", "rainyun": "form", "cmcc": "form"}
        for pid, mode in modes.items():
            info = welfare_login.info(pid)
            self.assertTrue(info["supported"], pid)
            self.assertEqual(info["mode"], mode, pid)
            self.assertTrue(info["button"] and info["title"] and info["hint"] and info["tip"], pid)
            if mode == "form":
                self.assertTrue(info["fields"], pid)
                self.assertTrue(info["submit_label"], pid)
                for field in info["fields"]:
                    self.assertTrue(field.get("key") and field.get("label") and field.get("placeholder"), pid)
        info = welfare_login.info("nope")
        self.assertFalse(info["supported"])
        self.assertEqual(info["button"], "")
        self.assertTrue(info["hint"])

    def test_sign_web_matches_md5_contract(self):
        import hashlib
        expected = hashlib.md5((welfare_login.SALT + "a=1b=2" + welfare_login.SALT).encode()).hexdigest()
        self.assertEqual(welfare_login._sign_web({"b": "2", "a": "1"}), expected)

    def test_qr_start_requests_kugou_qrcode_with_platform_appid(self):
        calls = []

        def fake_login_get(path, extra, appid, clientver):
            calls.append((path, dict(extra), appid, clientver))
            return {"error_code": 0, "data": {"qrcode": "KEY123", "qrcode_img": "data:image/png;base64,AAAA"}}

        with patch.object(welfare_login, "_login_get", fake_login_get):
            result = welfare_login.qr_start("kugou_youth")
            welfare_login.qr_start("kugou_elder")
        self.assertEqual(result["key"], "KEY123")
        self.assertTrue(result["img"].endswith("AAAA"))
        self.assertIn("酷狗概念版", result["msg"])
        path, extra, appid, clientver = calls[0]
        self.assertEqual(path, "/v2/qrcode")
        self.assertEqual((appid, clientver), (3116, 11440))
        self.assertEqual(extra["appid"], 1001)
        self.assertEqual(extra["type"], 1)
        self.assertEqual(extra["plat"], 4)
        self.assertEqual(extra["srcappid"], 2919)
        self.assertIn("appid=3116&", extra["qrcode_txt"])
        self.assertEqual(calls[1][2:], (3166, 24360))
        self.assertIn("appid=3166&", calls[1][1]["qrcode_txt"])

    def test_qr_start_rejects_unsupported_platform_and_missing_image(self):
        with self.assertRaises(core.WelfareError):
            welfare_login.qr_start("kkidc")
        with patch.object(welfare_login, "_login_get", lambda *a: {"error_code": 12345, "data": {}}):
            with self.assertRaises(core.WelfareError) as ctx:
                welfare_login.qr_start("kugou_youth")
        self.assertIn("12345", str(ctx.exception))

    def test_qr_poll_state_machine(self):
        replies = [{"status": 1}, {"status": 2}, {"status": 0}, {}, {"status": 4}]

        def fake_login_get(path, extra, appid, clientver):
            self.assertEqual(path, "/v2/get_userinfo_qrcode")
            self.assertEqual(extra["qrcode"], "KEY123")
            self.assertEqual((appid, clientver), (3116, 11440))
            return {"data": replies.pop(0)}

        with patch.object(welfare_login, "_login_get", fake_login_get):
            self.assertEqual(welfare_login.qr_poll("kugou_youth", "KEY123")["stage"], "waiting")
            self.assertEqual(welfare_login.qr_poll("kugou_youth", "KEY123")["stage"], "confirm")
            self.assertEqual(welfare_login.qr_poll("kugou_youth", "KEY123")["stage"], "expired")
            self.assertEqual(welfare_login.qr_poll("kugou_youth", "KEY123")["stage"], "error")
            missing_token = welfare_login.qr_poll("kugou_youth", "KEY123")
        self.assertEqual(missing_token["stage"], "error")
        self.assertIn("token", missing_token["msg"])
        self.assertEqual(core.load_config("kugou_youth")["accounts"], "")
        with self.assertRaises(core.WelfareError):
            welfare_login.qr_poll("kugou_youth", "   ")

    def test_qr_poll_success_appends_account_line(self):
        token = "T" * 64
        with patch.object(welfare_login, "_login_get",
                          lambda *a: {"data": {"status": 4, "token": token, "userid": "10086"}}):
            result = welfare_login.qr_poll("kugou_youth", "K")
        self.assertEqual(result["stage"], "success")
        self.assertEqual(result["name"], "酷狗账号10086")
        expected = (f"酷狗账号10086#{token}#10086#"
                    f"{kugou_youth.derive_mid(token)}#{kugou_youth.derive_dfid(token)}#")
        self.assertEqual(core.load_config("kugou_youth")["accounts"], expected)
        parsed = kugou_elder.parse_accounts(core.load_config("kugou_youth")["accounts"])
        self.assertEqual(len(parsed), 1)
        self.assertEqual((parsed[0]["token"], parsed[0]["userid"]), (token, "10086"))
        self.assertTrue(parsed[0]["mid"] and parsed[0]["dfid"])

    def test_qr_poll_updates_existing_user_and_keeps_others(self):
        core.save_config("kugou_elder", {"accounts": "主号#oldtok#10086#111#222#\n小号#keep#20000#333#444#"})
        new_token = "N" * 64
        with patch.object(welfare_login, "_login_get",
                          lambda *a: {"data": {"status": 4, "token": new_token, "userid": "10086"}}):
            result = welfare_login.qr_poll("kugou_elder", "K")
        self.assertEqual(result["stage"], "success")
        self.assertEqual(result["name"], "主号")
        lines = core.load_config("kugou_elder")["accounts"].splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], f"主号#{new_token}#10086#"
                                   f"{welfare_login.derive_mid(new_token)}#{welfare_login.derive_dfid(new_token)}#")
        self.assertEqual(lines[1], "小号#keep#20000#333#444#")

    def test_qr_device_mid_is_persisted_in_welfare_home(self):
        mid = welfare_login._mid()
        self.assertRegex(mid, r"^\d{20,}$")
        self.assertEqual(welfare_login._mid(), mid)
        self.assertTrue((self.home / "login.json").exists())

    def test_save_netease_cookie_writes_remark_line_and_dedupes(self):
        core.save_config("netease_yunbei", {"cookies": "旧号#MUSIC_U=old; __csrf=o\n其他#MUSIC_U=other; x=1"})
        self.assertTrue(welfare_login._save_netease_cookie("MUSIC_U=u1; __csrf=c1", "小云"))
        self.assertEqual(core.load_config("netease_yunbei")["cookies"],
                         "旧号#MUSIC_U=old; __csrf=o\n其他#MUSIC_U=other; x=1\n小云#MUSIC_U=u1; __csrf=c1")
        self.assertTrue(welfare_login._save_netease_cookie("MUSIC_U=u1; __csrf=c2", "小云2"))
        self.assertEqual(core.load_config("netease_yunbei")["cookies"],
                         "旧号#MUSIC_U=old; __csrf=o\n其他#MUSIC_U=other; x=1\n小云2#MUSIC_U=u1; __csrf=c2")
        parsed = netease_yunbei.parse_accounts(core.load_config("netease_yunbei")["cookies"])
        self.assertEqual(parsed, [("旧号", "MUSIC_U=old; __csrf=o"), ("其他", "MUSIC_U=other; x=1"),
                                  ("小云2", "MUSIC_U=u1; __csrf=c2")])
        with self.assertRaises(core.WelfareError):
            welfare_login._save_netease_cookie("__csrf=only", "无 M")
        self.assertIn("小云2#MUSIC_U=u1; __csrf=c2", core.load_config("netease_yunbei")["cookies"])

    def test_netease_login_registers_dedicated_profile_and_port(self):
        import app as app_pkg

        class FakeQuickLogin:
            def __init__(self):
                self.PLATFORMS = {}
                self.sessions = {}

            def register(self, key, spec):
                self.PLATFORMS[key] = spec

            def get(self, key):
                if key not in self.sessions:
                    self.sessions[key] = object()
                return self.sessions[key]

        fake = FakeQuickLogin()
        with patch.dict(sys.modules, {"app.quick_login": fake}), \
                patch.object(app_pkg, "quick_login", fake, create=True):
            first = welfare_login._netease_login("netease_yunbei")
            second = welfare_login._netease_login("netease_yunbei")
            with self.assertRaises(core.WelfareError):
                welfare_login._netease_login("kkidc")
        self.assertIs(first, second)
        spec = fake.PLATFORMS[welfare_login.NETEASE_LOGIN_KEY]
        self.assertEqual(spec["port"], welfare_login.NETEASE_PORT)
        self.assertNotEqual(spec["port"], 9350)          # 与通用 netease 会话的调试端口分开
        self.assertNotEqual(welfare_login.NETEASE_LOGIN_KEY, "netease")
        self.assertEqual(spec["need"], ("MUSIC_U",))
        self.assertEqual(spec["cookie_domains"], ("music.163.com", ".music.163.com"))
        self.assertIs(spec["verify"], welfare_login._verify_netease)
        self.assertIs(spec["save"], welfare_login._save_netease_cookie)

    def test_verify_netease_parses_account_response(self):
        class FakeResponse:
            def __init__(self, payload):
                self.payload = json.dumps(payload).encode("utf-8")

            def read(self):
                return self.payload

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch.object(welfare_login.urllib.request, "urlopen",
                          return_value=FakeResponse({"account": {"id": 7, "userName": "a"},
                                                     "profile": {"nickname": "小云"}})):
            self.assertEqual(welfare_login._verify_netease("MUSIC_U=u1"), (True, "小云"))
        with patch.object(welfare_login.urllib.request, "urlopen",
                          return_value=FakeResponse({"account": None, "profile": None})):
            self.assertEqual(welfare_login._verify_netease("MUSIC_U=guest"), (False, ""))
        with patch.object(welfare_login.urllib.request, "urlopen", side_effect=OSError("offline")):
            self.assertEqual(welfare_login._verify_netease("MUSIC_U=u1"), (False, ""))

    def test_bing_login_registers_dedicated_profile_and_port(self):
        import app as app_pkg

        class FakeQuickLogin:
            def __init__(self):
                self.PLATFORMS = {}
                self.sessions = {}

            def register(self, key, spec):
                self.PLATFORMS[key] = spec

            def get(self, key):
                if key not in self.sessions:
                    self.sessions[key] = object()
                return self.sessions[key]

        fake = FakeQuickLogin()
        with patch.dict(sys.modules, {"app.quick_login": fake}), \
                patch.object(app_pkg, "quick_login", fake, create=True):
            first = welfare_login._bing_login("bing_rewards")
            second = welfare_login._bing_login("bing_rewards")
            with self.assertRaises(core.WelfareError):
                welfare_login._bing_login("kkidc")
        self.assertIs(first, second)
        spec = fake.PLATFORMS[welfare_login.BING_LOGIN_KEY]
        self.assertEqual(spec["port"], welfare_login.BING_PORT)
        self.assertEqual(spec["login_url"], "https://rewards.bing.com/earn")
        self.assertEqual(spec["warmup_url"], "https://cn.bing.com/")
        self.assertIn(".bing.com", spec["cookie_domains"])
        self.assertIn("rewards.bing.com", spec["cookie_domains"])
        self.assertIs(spec["verify"], welfare_login._verify_bing)
        self.assertIs(spec["save"], welfare_login._save_bing_cookie)

    def test_save_bing_cookie_replaces_stale_and_same_account(self):
        core.save_config("bing_rewards", {"cookies": "账号1#MUID=old; AMCSecAuthJWT=stale"})
        self.assertTrue(welfare_login._save_bing_cookie("_U=u1; MUID=m1", "小必"))
        self.assertEqual(core.load_config("bing_rewards")["cookies"], "小必#_U=u1; MUID=m1")
        self.assertTrue(welfare_login._save_bing_cookie("_U=u1; MUID=m2", "小必"))
        self.assertEqual(core.load_config("bing_rewards")["cookies"], "小必#_U=u1; MUID=m2")
        self.assertTrue(welfare_login._save_bing_cookie("_U=u2; MUID=m3", "另一个号"))
        lines = core.load_config("bing_rewards")["cookies"].splitlines()
        self.assertEqual(lines, ["小必#_U=u1; MUID=m2", "另一个号#_U=u2; MUID=m3"])
        with self.assertRaises(core.WelfareError):
            welfare_login._save_bing_cookie("   ", "空")


class BingRewardsAdaptTests(unittest.TestCase):
    """必应新版页面结构（OAuth 面板 + earn 页）的解析与登录态判定（离线）。"""

    def test_verify_cookie_parses_view_model_user(self):
        html = ('<script>window.flyoutViewModel = {"isRewardsUser":true,'
                '"userInfo":{"isRewardsUser":true,"balance":1234,'
                '"profile":{"name":"歆慕"}}};</script>')

        class FakeResp:
            status_code = 200
            text = html

        class FakeSession:
            def get(self, *args, **kwargs):
                return FakeResp()

        with patch.object(bing_rewards, "make_session", return_value=FakeSession()):
            self.assertEqual(bing_rewards.verify_cookie("_U=u1"), (True, "歆慕"))

    def test_verify_cookie_rejects_anonymous_view_model(self):
        html = ('<script>window.flyoutViewModel = {"isRewardsUser":false,'
                '"userInfo":{"isRewardsUser":false,"profile":{"nonuser":"True"}}};</script>')

        class FakeResp:
            status_code = 200
            text = html

        class FakeSession:
            def get(self, *args, **kwargs):
                return FakeResp()

        with patch.object(bing_rewards, "make_session", return_value=FakeSession()):
            self.assertEqual(bing_rewards.verify_cookie("MUID=only"), (False, ""))

    def test_extract_quiz_urls_reads_view_model_title_and_fields(self):
        html = ('<script>window.flyoutViewModel = {"userInfo":{"activities":['
                '{"offerId":"Gamification_Quiz1","title":"你是否知道答案？","points":5,'
                '"isCompleted":false,"destinationUrl":"https://www.bing.com/search?q=abc&quiz=1&form=QBLH"},'
                '{"offerId":"Gamification_DailySet1","title":"每日集","points":10,'
                '"isCompleted":false,"destination":"https://www.bing.com/search?q=dailyset&rnoreward=1"}'
                ']}};</script>')
        urls = bing_rewards.extract_quiz_urls(html)
        self.assertEqual(urls, ["https://www.bing.com/search?q=abc&quiz=1&form=QBLH"])
        done, pts = bing_rewards.get_quiz_panel_status(html, urls[0])
        self.assertFalse(done)
        self.assertEqual(pts, 5)

    def test_status_reports_login_failure_for_stale_cookie(self):
        class FakeSession:
            def get(self, *args, **kwargs):
                class Resp:
                    status_code = 200
                    url = "https://login.live.com/oauth20_authorize.srf"
                    text = "登录 Microsoft Rewards"
                return Resp()

        core_home = tempfile.TemporaryDirectory(prefix="welfare_bing_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"), \
                patch.object(bing_rewards, "make_session", return_value=FakeSession()):
            with self.assertRaises(ValueError) as ctx:
                bing_rewards.status({"cookies": "账号1#MUID=only"}, lambda _m: None)
        self.assertIn("快捷登录", str(ctx.exception))

    def test_get_rewards_user_reads_header_profile_name_from_earn_html(self):
        earn = ('<script>self.__next_f.push([1,"x"])</script>'
                '\\"name\\":\\"YiChen Mao\\",\\"instrument\\":{\\"name\\":\\"HeaderProfile_Profile\\"}'
                '\\"balance\\":7046')

        class Resp:
            status_code = 200
            url = "https://rewards.bing.com/earn"
            text = earn

        class FakeSession:
            def get(self, url, *args, **kwargs):
                return Resp()

        info = bing_rewards.get_rewards_user(FakeSession())
        self.assertEqual(info["name"], "YiChen Mao")
        self.assertEqual(info["balance"], 7046)

    def test_do_search_posts_report_activity_with_search_url(self):
        from urllib.parse import urlparse, parse_qs

        calls = []

        class Resp:
            status_code = 200
            url = "https://cn.bing.com/search?q=test&form=QBRE"
            text = '<script>IG="ABCDEF0123456789ABCDEF0123456789"; IID="SERP.5057";</script>'

        class PostResp:
            status_code = 200
            text = 'ModernRewards.ReportActivity({"IsAuthenticated":true})'

        class FakeSession:
            def get(self, url, *args, **kwargs):
                calls.append(("GET", url, None))
                return Resp()

            def post(self, url, data=None, *args, **kwargs):
                calls.append(("POST", url, data))
                return PostResp()

        self.assertTrue(bing_rewards.do_search(FakeSession(), "test"))
        self.assertEqual([c[0] for c in calls], ["GET", "POST"])
        report = urlparse(calls[1][1])
        self.assertTrue(report.path.endswith("/rewardsapp/reportActivity"))
        q = parse_qs(report.query)
        self.assertEqual(q["IG"], ["ABCDEF0123456789ABCDEF0123456789"])
        self.assertEqual(q["IID"], ["SERP.5057"])
        self.assertEqual(q["form"], ["QBRE"])
        self.assertEqual(q["ajaxreq"], ["1"])
        body = parse_qs(calls[1][2])
        self.assertEqual(body["V"], ["web"])
        self.assertIn("form=QBRE", body["url"][0])

    def test_save_bing_cookie_replaces_session_with_changed_remark(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_bing_save_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"):
            core.save_config("bing_rewards", {"cookies": "旧备注#rn_S=sess1; MUID=m1"})
            self.assertTrue(welfare_login._save_bing_cookie("rn_S=sess1; MUID=m2", "新昵称"))
            self.assertEqual(core.load_config("bing_rewards")["cookies"],
                             "新昵称#rn_S=sess1; MUID=m2")

    def test_save_bing_cookie_replaces_partial_rn_s_row_with_full_cookie(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_bing_save2_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"):
            core.save_config("bing_rewards", {"cookies": "旧号#rn_S=old; MUID=m1"})
            self.assertTrue(welfare_login._save_bing_cookie("_U=u9; rn_S=new; MUID=m2", "新号"))
            self.assertEqual(core.load_config("bing_rewards")["cookies"],
                             "新号#_U=u9; rn_S=new; MUID=m2")


    def test_kugou_withdraw_qr_start_uses_ios_concept_appid(self):
        calls = []

        def fake_login_get(path, extra, appid, clientver):
            calls.append((path, dict(extra), appid, clientver))
            if path == "/v2/qrcode":
                return {"error_code": 0, "data": {"qrcode": "Q2", "qrcode_img": "data:image/png;base64,QQ=="}}
            return {"error_code": 0, "data": {"status": 1}}

        with patch.object(welfare_login, "_login_get", fake_login_get):
            result = welfare_login.qr_start("kugou_withdraw")
        self.assertEqual(result["key"], "Q2")
        path, extra, appid, clientver = calls[0]
        self.assertEqual(path, "/v2/qrcode")
        self.assertIn("appid=3114&", extra["qrcode_txt"])
        self.assertEqual((appid, clientver), (3114, 12510))

    def test_kugou_withdraw_qr_poll_verifies_and_preserves_existing_openid(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_withdraw_login_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        old_mid = "0123456789ABCDEF0123456789ABCDEF01234567"
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"):
            core.save_config("kugou_withdraw", {
                "accounts": f"旧号#oldtok#10086#{old_mid}#dfid#devid#o_old#昵称旧",
            })
            with patch.object(welfare_login, "_login_get", return_value={
                    "data": {"status": 4, "token": "newtok", "userid": "10086"}}), \
                    patch.object(kugou_withdraw, "probe_token",
                                 return_value=(True, "", {"nickname": "新昵称"})) as probe:
                result = welfare_login.qr_poll("kugou_withdraw", "K1")
            probe.assert_called_once_with("newtok", "10086")
            self.assertEqual(result["stage"], "success")
            self.assertEqual(result["name"], "旧号")
            self.assertIn("已把账号「旧号」写入配置", result["msg"])
            saved = core.load_config("kugou_withdraw")["accounts"]
            self.assertEqual(saved, "旧号#newtok#10086#o_old#新昵称")
            kugou_withdraw._RAW_ACCOUNTS = saved
            kugou_withdraw._LOG = lambda _msg: None
            accounts = kugou_withdraw.parse_accounts()
            self.assertEqual([(a["remark"], a["token"], a["userid"], a["openid"]) for a in accounts],
                             [("旧号", "newtok", "10086", "o_old")])

    def test_kugou_withdraw_qr_poll_new_account_warns_about_openid(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_withdraw_login2_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"):
            with patch.object(welfare_login, "_login_get", return_value={
                    "data": {"status": 4, "token": "newtok", "userid": "20001"}}), \
                    patch.object(kugou_withdraw, "probe_token", return_value=(True, "", {})):
                result = welfare_login.qr_poll("kugou_withdraw", "K1")
            self.assertEqual(result["stage"], "success")
            self.assertEqual(result["name"], "酷狗账号20001")
            self.assertIn("还需要 openid", result["msg"])
            self.assertEqual(core.load_config("kugou_withdraw")["accounts"],
                             "酷狗账号20001#newtok#20001##")

    def test_kugou_withdraw_qr_poll_rejects_failed_token_probe(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_withdraw_login3_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"):
            with patch.object(welfare_login, "_login_get", return_value={
                    "data": {"status": 4, "token": "badtok", "userid": "20001"}}), \
                    patch.object(kugou_withdraw, "probe_token", return_value=(False, "请先登录", "")):
                result = welfare_login.qr_poll("kugou_withdraw", "K1")
            self.assertEqual(result["stage"], "error")
            self.assertIn("校验没通过", result["msg"])
            self.assertIn("请先登录", result["msg"])
            self.assertEqual(core.load_config("kugou_withdraw").get("accounts", ""), "")

    def test_kkidc_browser_login_registers_dedicated_profile_and_port(self):
        import app as app_pkg

        class FakeQuickLogin:
            def __init__(self):
                self.PLATFORMS = {}
                self.sessions = {}

            def register(self, key, spec):
                self.PLATFORMS[key] = spec

            def get(self, key):
                if key not in self.sessions:
                    self.sessions[key] = object()
                return self.sessions[key]

        fake = FakeQuickLogin()
        with patch.dict(sys.modules, {"app.quick_login": fake}), \
                patch.object(app_pkg, "quick_login", fake, create=True):
            first = welfare_login._kkidc_login("kkidc")
            second = welfare_login._kkidc_login("kkidc")
            with self.assertRaises(core.WelfareError):
                welfare_login._kkidc_login("netease_yunbei")
        self.assertIs(first, second)
        spec = fake.PLATFORMS[welfare_login.KKIDC_LOGIN_KEY]
        self.assertEqual(spec["port"], welfare_login.KKIDC_PORT)
        self.assertNotIn(spec["port"], (9350, welfare_login.NETEASE_PORT, welfare_login.BING_PORT))
        self.assertIn("my.kkidc.com", spec["cookie_domains"])
        self.assertEqual(spec["login_url"], "https://my.kkidc.com/passport/login.html")
        self.assertIs(spec["verify"], welfare_login._verify_kkidc)
        self.assertIs(spec["save"], welfare_login._save_kkidc_cookie)

    def test_kkidc_verify_cookie_detects_login_expired_payload(self):
        with patch.object(kkidc, "_records", return_value={
                "code": 0, "msg": "对不起，登录超时，请重新登录", "url": "/passport/login.html", "data": "x"}):
            self.assertEqual(kkidc.verify_cookie("token=abc"), (False, ""))
        with patch.object(kkidc, "_records", return_value={
                "code": 0, "msg": "ok", "data": {"list": [{"new_score": 12}]}}):
            self.assertEqual(kkidc.verify_cookie("token=abc"), (True, ""))
        with patch.object(kkidc, "_records", side_effect=OSError("offline")):
            self.assertEqual(kkidc.verify_cookie("token=abc"), (False, ""))

    def test_save_kkidc_cookie_dedupes_by_token_and_rejects_missing_credentials(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_kkidc_save_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"):
            self.assertTrue(welfare_login._save_kkidc_cookie("token=abc123; PHPSESSID=s1", ""))
            self.assertEqual(core.load_config("kkidc")["cookies"],
                             "白嫖服务器账号abc123#token=abc123; PHPSESSID=s1")
            self.assertTrue(welfare_login._save_kkidc_cookie("PHPSESSID=s2; token=abc123", "我的号"))
            self.assertEqual(core.load_config("kkidc")["cookies"],
                             "我的号#PHPSESSID=s2; token=abc123")
            with self.assertRaises(core.WelfareError):
                welfare_login._save_kkidc_cookie("foo=bar", "")
            self.assertEqual(kkidc.parse_accounts(core.load_config("kkidc")["cookies"]),
                             [("我的号", "PHPSESSID=s2; token=abc123")])

    def test_form_submit_gpt456_logs_in_and_writes_account(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_gpt456_login_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        state = {"ok": True, "calls": []}

        class FakeClient:
            def __init__(self, username, password, base_url):
                state["calls"].append(("init", username, password, base_url))
                self.user_id = 7

            def login(self):
                state["calls"].append(("login",))
                return (state["ok"], "登录成功" if state["ok"] else "用户名或密码错误")

            def logout(self):
                state["calls"].append(("logout",))

        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"), \
                patch.object(gpt456, "Client", FakeClient):
            core.save_config("gpt456", {"accounts": "old----pw\nother----pw2"})
            result = welfare_login.form_submit("gpt456", {"username": "old", "password": "newpw"})
            self.assertEqual(result["stage"], "success")
            self.assertIn("uid=7", result["msg"])
            self.assertEqual(core.load_config("gpt456")["accounts"], "old----newpw\nother----pw2")
            state["ok"] = False
            bad = welfare_login.form_submit("gpt456", {"username": "old", "password": "wrong"})
            self.assertEqual(bad["stage"], "error")
            self.assertIn("用户名或密码错误", bad["msg"])
            self.assertEqual(core.load_config("gpt456")["accounts"], "old----newpw\nother----pw2")
            with self.assertRaises(core.WelfareError):
                welfare_login.form_submit("gpt456", {"username": "old", "password": ""})

    def test_form_submit_rainyun_logs_in_and_updates_account_in_place(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_rainyun_login_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        state = {"ok": True}

        class FakeSigner:
            def __init__(self, username, password, log):
                self.username, self.password, self.log = username, password, log

            def login(self):
                self.log("登录成功" if state["ok"] else "登录需要验证码")
                return state["ok"]

            def get_points(self):
                return 321

        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"), \
                patch.object(rainyun, "Signer", FakeSigner):
            core.save_config("rainyun", {"accounts": "旧号#alice#oldpw\nbob#bobpw"})
            result = welfare_login.form_submit("rainyun", {
                "remark": "云1", "username": "alice", "password": "newpw"})
            self.assertEqual(result["stage"], "success")
            self.assertIn("当前积分 321", result["msg"])
            self.assertEqual(core.load_config("rainyun")["accounts"], "云1#alice#newpw\nbob#bobpw")
            state["ok"] = False
            bad = welfare_login.form_submit("rainyun", {"username": "alice", "password": "x"})
            self.assertEqual(bad["stage"], "error")
            self.assertIn("验证码", bad["msg"])
            with self.assertRaises(core.WelfareError):
                welfare_login.form_submit("rainyun", {"username": "", "password": "x"})

    def test_form_submit_cmcc_validates_and_reuses_saved_fields(self):
        core_home = tempfile.TemporaryDirectory(prefix="welfare_cmcc_login_")
        self.addCleanup(core_home.cleanup)
        home = Path(core_home.name)
        seen = []

        def fake_validate(cfg):
            seen.append(dict(cfg))
            if not cfg.get("phone") or not cfg.get("app_token"):
                return "缺少手机号或 app_token"
            return ""

        with patch.object(core, "HOME", home), \
                patch.object(core, "CONFIG_PATH", home / "config.json"), \
                patch.object(core, "STATE_PATH", home / "state.json"), \
                patch.object(cmcc, "validate", side_effect=fake_validate), \
                patch.object(cmcc, "exchange_session",
                             return_value=(object(), "https://wx.10086.cn/act")) as exchange, \
                patch.object(cmcc, "query_markstatus", return_value={}) as query:
            result = welfare_login.form_submit("cmcc", {
                "phone": "13800138000", "app_token": "tok1",
                "province_code": "571", "city_code": "0573"})
            self.assertEqual(result["stage"], "success")
            self.assertIn("138****8000", result["msg"])
            exchange.assert_called_once()
            query.assert_called_once()
            saved = core.load_config("cmcc")
            self.assertEqual((saved["phone"], saved["app_token"], saved["province_code"], saved["city_code"]),
                             ("13800138000", "tok1", "571", "0573"))
            # 留空沿用已保存字段
            seen.clear()
            again = welfare_login.form_submit("cmcc", {})
            self.assertEqual(again["stage"], "success")
            self.assertEqual((seen[0]["phone"], seen[0]["app_token"]), ("13800138000", "tok1"))
            # 校验抛出网络错误时返回 error，不写坏配置
            exchange.side_effect = RuntimeError("appTokenLogin: invalid token")
            bad = welfare_login.form_submit("cmcc", {"app_token": "bad"})
            self.assertEqual(bad["stage"], "error")
            self.assertIn("invalid token", bad["msg"])


class LoginRouteTests(_TempHome):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(routes.router)
        self.client = TestClient(app)

    def test_state_exposes_login_info(self):
        data = self.client.get("/welfare/api/state", params={"platform": "kugou_youth"}).json()
        self.assertTrue(data["login"]["supported"])
        self.assertEqual(data["login"]["mode"], "qr")
        self.assertEqual(welfare_login.info("kugou_youth"), data["login"])
        data = self.client.get("/welfare/api/state", params={"platform": "kkidc"}).json()
        self.assertTrue(data["login"]["supported"])
        self.assertEqual(data["login"]["mode"], "browser")
        data = self.client.get("/welfare/api/state", params={"platform": "gpt456"}).json()
        self.assertTrue(data["login"]["supported"])
        self.assertEqual(data["login"]["mode"], "form")
        self.assertTrue(data["login"]["fields"])
        unsupported = self.client.get("/welfare/api/state", params={"platform": "nope"})
        self.assertEqual(unsupported.status_code, 400)

    def test_login_endpoints_reject_invalid_platform(self):
        for method, path, body in [
            ("post", "/welfare/api/login/qr-start", {"platform": "nope"}),
            ("get", "/welfare/api/login/qr-poll?platform=nope&key=k", None),
            ("post", "/welfare/api/login/start", {"platform": "nope"}),
            ("post", "/welfare/api/login/grab", {"platform": "nope"}),
            ("get", "/welfare/api/login/status?platform=nope", None),
            ("post", "/welfare/api/login/submit", {"platform": "nope", "values": {}}),
        ]:
            resp = getattr(self.client, method)(path, json=body) if body is not None else getattr(self.client, method)(path)
            self.assertEqual(resp.status_code, 400, path)
            self.assertFalse(resp.json()["ok"])
            self.assertTrue(resp.json()["error"])
        wrong_mode = self.client.post("/welfare/api/login/submit",
                                      json={"platform": "kkidc", "values": {}})
        self.assertEqual(wrong_mode.status_code, 400)

    def test_qr_start_and_poll_contract(self):
        with patch.object(welfare_login, "qr_start",
                          return_value={"key": "K1", "img": "data:image/png;base64,AA", "msg": "请扫码"}):
            resp = self.client.post("/welfare/api/login/qr-start", json={"platform": "kugou_youth"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "key": "K1", "img": "data:image/png;base64,AA", "msg": "请扫码"})
        with patch.object(welfare_login, "_login_get", lambda *a: {"data": {"status": 2}}):
            resp = self.client.get("/welfare/api/login/qr-poll", params={"platform": "kugou_youth", "key": "K1"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["stage"], "confirm")
        self.assertTrue(resp.json()["ok"])
        missing = self.client.get("/welfare/api/login/qr-poll", params={"platform": "kugou_youth", "key": ""})
        self.assertEqual(missing.status_code, 400)
        self.assertFalse(missing.json()["ok"])

    def test_browser_login_routes_contract(self):
        class FakeSession:
            def start(self):
                return True

            def snapshot(self):
                return {"stage": "waiting", "msg": "在弹出的窗口里登录网易云音乐", "qr": "",
                        "cookie": "MUSIC_U=secret", "who": ""}

            def grab(self):
                return {"stage": "success", "msg": "登录成功（小云），已经自动填好",
                        "cookie": "MUSIC_U=secret", "who": "小云"}

        with patch.object(welfare_login, "_netease_login", return_value=FakeSession()):
            started = self.client.post("/welfare/api/login/start", json={"platform": "netease_yunbei"}).json()
            status = self.client.get("/welfare/api/login/status", params={"platform": "netease_yunbei"}).json()
            grabbed = self.client.post("/welfare/api/login/grab", json={"platform": "netease_yunbei"}).json()
        self.assertTrue(started["ok"])
        self.assertEqual(started["stage"], "waiting")
        self.assertTrue(status["ok"])
        self.assertEqual(status["stage"], "waiting")
        self.assertNotIn("cookie", status)
        self.assertTrue(grabbed["ok"])
        self.assertEqual(grabbed["stage"], "success")
        self.assertEqual(grabbed["who"], "小云")
        self.assertNotIn("cookie", grabbed)   # Cookie 只写后端配置，不回传页面
        resp = self.client.post("/welfare/api/login/start", json={"platform": "gpt456"})
        self.assertEqual(resp.status_code, 400)

    def test_form_login_submit_route_contract(self):
        with patch.object(welfare_login, "form_submit",
                          return_value={"stage": "success", "msg": "登录成功，已写入配置"}) as submit:
            resp = self.client.post("/welfare/api/login/submit",
                                    json={"platform": "gpt456",
                                          "values": {"username": "u", "password": "p"}})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True, "stage": "success", "msg": "登录成功，已写入配置"})
        submit.assert_called_once_with("gpt456", {"username": "u", "password": "p"})

    def test_browser_grab_falls_back_to_profile_when_window_session_lost(self):
        class LostSession:
            def grab(self):
                return {"stage": "error", "msg": "登录窗口没开着，先点一次「快捷登录」把窗口打开",
                        "cookie": "", "who": ""}

        with patch.object(welfare_login, "_netease_login", return_value=LostSession()), \
                patch.object(welfare_login, "_grab_from_profile",
                             return_value={"stage": "success", "who": "小云",
                                           "msg": "登录成功（小云），已经写入网易云云贝的 Cookie 配置"}) as fb:
            resp = self.client.post("/welfare/api/login/grab", json={"platform": "netease_yunbei"}).json()
        fb.assert_called_once_with("netease_yunbei")
        self.assertEqual(resp["stage"], "success")
        self.assertEqual(resp["who"], "小云")

    def test_browser_grab_does_not_touch_profile_when_not_logged_in_yet(self):
        class WaitingSession:
            def grab(self):
                return {"stage": "waiting", "msg": "还没登录：没找到 MUSIC_U，登完再点一次",
                        "cookie": "", "who": ""}

        with patch.object(welfare_login, "_netease_login", return_value=WaitingSession()), \
                patch.object(welfare_login, "_grab_from_profile") as fb:
            resp = self.client.post("/welfare/api/login/grab", json={"platform": "netease_yunbei"}).json()
        fb.assert_not_called()
        self.assertEqual(resp["stage"], "waiting")
        self.assertIn("还没登录", resp["msg"])


class DesktopPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _make_api(self):
        class FakeApi:
            def __init__(self):
                self.calls = []
                self.on_call = None

            def call(self, method, path, callback=None, *, body=None, params=None, quiet=False, done=None, error=None):
                self.calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
                if self.on_call:
                    result = self.on_call(method, path, body, params)
                    if result is not None and callback:
                        callback(copy.deepcopy(result))

            def get(self, path, callback=None, **kwargs):
                self.call("GET", path, callback, **kwargs)

            def post(self, path, callback=None, **kwargs):
                self.call("POST", path, callback, **kwargs)

        return FakeApi()

    def _state(self, platform="kkidc"):
        if platform == "kkidc":
            return {
                "platform": "kkidc", "version": "1.0.0",
                "platforms": [
                    {"id": "kkidc", "name": "白嫖服务器", "group": "签到", "description": "kkidc 每日签到",
                     "ads_removed": [], "notes": ["Cookie 每行一个"]},
                    {"id": "gpt456", "name": "GPT 中转站", "group": "签到", "description": "GPT 中转站每日额度",
                     "ads_removed": [], "notes": []},
                ],
                "fields": [{"key": "cookies", "label": "Cookie 列表", "type": "textarea", "secret": True, "default": ""}],
                "config": {"cookies": "", "has_cookies": False},
                "cached": {}, "supports_status": True, "running": False, "done": False, "summary": {}, "seq": 0,
                "config_path": "x",
            }
        return {
            "platform": "gpt456", "version": "1.0.0",
            "platforms": [
                {"id": "kkidc", "name": "白嫖服务器", "group": "签到", "description": "kkidc 每日签到",
                 "ads_removed": [], "notes": []},
                {"id": "gpt456", "name": "GPT 中转站", "group": "签到", "description": "GPT 中转站每日额度",
                 "ads_removed": [], "notes": []},
            ],
            "fields": [
                {"key": "base_url", "label": "站点地址", "type": "text", "default": "https://gpt.api456.me"},
                {"key": "accounts", "label": "账号列表", "type": "textarea", "secret": True, "default": ""},
                {"key": "gap_seconds", "label": "间隔秒数", "type": "int", "default": 5},
            ],
            "config": {"base_url": "https://gpt.api456.me", "accounts": "", "has_accounts": True, "gap_seconds": 5},
            "cached": {"kind": "run", "ok": True, "summary": "1/1 个账号完成",
                       "accounts": [{"name": "测试号", "ok": True, "points": 50}]},
            "supports_status": True, "running": False, "done": True, "summary": {}, "seq": 3,
            "config_path": "x",
        }

    def test_page_loads_platforms_switches_and_saves_config(self):
        from app.desktop.welfare_page import WelfarePage

        api = self._make_api()

        def on_call(method, path, body, params):
            if path == "/welfare/api/state":
                return self._state((params or {}).get("platform", "kkidc"))
            if path == "/welfare/api/save":
                return {"ok": True, "config": {"cookies": "", "has_cookies": True}}
            return None

        api.on_call = on_call
        page = WelfarePage(api)
        # 构造页面不发请求（服务就绪切到本页时主窗口才调用 on_activate）
        self.assertEqual(api.calls, [])
        page.on_activate()
        page.on_activate()  # 重复激活不重复加载
        state_calls = [c for c in api.calls if c[1] == "/welfare/api/state"]
        self.assertEqual(len(state_calls), 1)
        labels = [page.platform_list.item(i).text() for i in range(page.platform_list.count())]
        self.assertEqual(labels, ["白嫖服务器", "GPT 中转站", "微博超话", "吾爱破解", "百度贴吧"])
        self.assertEqual(page.current, "kkidc")
        self.assertEqual(page.desc_label.text(), "kkidc 每日签到")
        self.assertIn("cookies", page._inputs)

        page._inputs["cookies"].setPlainText("备注#sid=1")
        page.save_config()
        save_calls = [c for c in api.calls if c[1] == "/welfare/api/save"]
        self.assertEqual(len(save_calls), 1)
        self.assertEqual(save_calls[0][2], {"platform": "kkidc", "config": {"cookies": "备注#sid=1"}})
        self.assertEqual(page.save_hint.text(), "配置已保存")

        page.platform_list.setCurrentRow(1)
        self.assertEqual(page.current, "gpt456")
        self.assertEqual(set(page._inputs), {"base_url", "accounts", "gap_seconds"})
        self.assertIn("1/1 个账号完成", page.state_title.text())
        self.assertEqual(page.state_tree.topLevelItemCount(), 1)
        self.assertEqual(page.state_tree.topLevelItem(0).text(0), "测试号")
        self.assertEqual(page.state_tree.topLevelItem(0).childCount(), 1)
        self.assertEqual(page.state_tree.topLevelItem(0).child(0).text(0), "积分")
        self.assertEqual(page.state_tree.topLevelItem(0).child(0).text(1), "50")
        page.deleteLater()

    def test_stale_state_response_does_not_hijack_current_platform(self):
        from app.desktop.welfare_page import WelfarePage

        api = self._make_api()
        api.on_call = lambda method, path, body, params: (
            self._state((params or {}).get("platform", "kkidc")) if path == "/welfare/api/state" else None)
        page = WelfarePage(api)
        page.on_activate()
        self.assertEqual(page.current, "kkidc")
        page.platform_list.setCurrentRow(1)
        self.assertEqual(page.current, "gpt456")
        # 切到 gpt456 后，kkidc 的旧状态响应才迟到返回：应被丢弃
        page._apply_state(self._state("kkidc"))
        self.assertEqual(page.current, "gpt456")
        self.assertEqual(set(page._inputs), {"base_url", "accounts", "gap_seconds"})
        page.deleteLater()

    def test_run_flow_polls_logs_until_done(self):
        from app.desktop.welfare_page import WelfarePage

        api = self._make_api()
        state_calls = {"n": 0}

        def on_call(method, path, body, params):
            if path == "/welfare/api/state":
                state_calls["n"] += 1
                base = self._state("kkidc")
                if state_calls["n"] > 1:  # 完成后后端返回的 state：summary 为任务线程最后一次结果
                    base["summary"] = {"ok": True, "summary": "1/1 个账号完成"}
                    base["cached"] = {"kind": "run", "ok": True, "summary": "1/1 个账号完成"}
                return base
            if path == "/welfare/api/run":
                return {"ok": True, "error": ""}
            if path == "/welfare/api/logs":
                return {"logs": [{"id": 1, "time": "12:00:00", "message": "日志一号"}],
                        "running": False, "done": True, "seq": 1,
                        "summary": {"ok": True, "summary": "1/1 个账号完成"}}
            return None

        api.on_call = on_call
        page = WelfarePage(api)
        page.on_activate()
        page.run_task()
        self.assertTrue(page._running)
        page.poll()
        self.assertFalse(page._running)
        self.assertTrue(page.run_button.isEnabled())
        self.assertIn("日志一号", page.log.toPlainText())
        self.assertEqual(page.run_state.text(), "1/1 个账号完成")
        self.assertEqual(state_calls["n"], 2)  # 初始加载 + 完成后刷新状态
        page.poll()  # 结束后 poll 不再发请求
        self.assertEqual(state_calls["n"], 2)
        page.deleteLater()

    def test_top_run_all_starts_configured_welfare_platforms_and_one_click_signin(self):
        from app import task_switches
        from app.desktop.welfare_page import WelfarePage

        # 使用独立的开关文件，避免本机真实 data/task_switches.json 影响断言
        tmp = tempfile.TemporaryDirectory(prefix="task_switches_")
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(task_switches, "SWITCHES_PATH", Path(tmp.name) / "task_switches.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        api = self._make_api()
        calls = []

        def on_call(method, path, body, params):
            calls.append((method, path, copy.deepcopy(body), copy.deepcopy(params)))
            if path == "/welfare/api/state":
                return self._state((params or {}).get("platform", "kkidc"))
            if path == "/welfare/api/run-all":
                return {"ok": True, "started": ["kkidc"], "skipped": ["gpt456"], "running": []}
            if path == "/welfare/api/logs":
                return {"logs": [{"id": 1, "time": "12:00:00", "message": "签到日志"}],
                        "running": False, "done": True, "seq": 1,
                        "summary": {"ok": True, "summary": "1/1 个账号完成"}}
            if path == "/signin/api/run":
                return {"ok": True}
            if path == "/signin/api/state":
                return {"config": {}, "running": False}
            if path == "/signin/api/logs":
                return {"logs": [], "summary": {}, "running": False}
            return None

        api.on_call = on_call
        page = WelfarePage(api)
        self.assertEqual(page.run_all_button.text(), "一键执行任务")
        self.assertEqual(page.run_all_button.property("variant"), "primary")
        # 平台列表尚未加载时不启动
        self.assertFalse(page.run_all())
        self.assertIn("尚未读取完成", page.status_label.text())
        self.assertEqual([c for c in calls if c[1] in ("/welfare/api/run-all", "/signin/api/run")], [])

        page.on_activate()
        page.run_all_button.click()
        run_all = [c for c in calls if c[1] == "/welfare/api/run-all"]
        self.assertEqual(len(run_all), 1)
        self.assertEqual(run_all[0][2], {"platforms": ["kkidc", "gpt456"]})
        signin_run = [c for c in calls if c[1] == "/signin/api/run"]
        self.assertEqual([c[2] for c in signin_run],
                         [{"targets": ["weibo", "pojie", "tieba"]}])
        text = page.status_label.text()
        self.assertIn("已启动：白嫖服务器", text)
        self.assertIn("未配置凭据，已跳过：GPT 中转站", text)
        self.assertIn("已启动签到任务：微博超话、吾爱破解、百度贴吧", text)
        # 当前平台被纳入本轮：日志区跟着刷新
        self.assertIn("签到日志", page.log.toPlainText())
        self.assertTrue(page.run_all_button.isEnabled())
        page.deleteLater()

    def test_platform_switches_gate_one_click_run_and_persist(self):
        from app import task_switches
        from app.desktop.welfare_page import WelfarePage

        tmp = tempfile.TemporaryDirectory(prefix="task_switches_")
        self.addCleanup(tmp.cleanup)
        switch_path = Path(tmp.name) / "task_switches.json"
        api = self._make_api()
        calls = []

        def on_call(method, path, body, params):
            calls.append((method, path, copy.deepcopy(body)))
            if path == "/welfare/api/state":
                return self._state((params or {}).get("platform", "kkidc"))
            if path == "/welfare/api/run-all":
                return {"ok": True, "started": ["kkidc"], "skipped": [], "running": []}
            if path == "/signin/api/run":
                return {"ok": True}
            if path == "/signin/api/state":
                return {"config": {}, "running": False}
            if path == "/signin/api/logs":
                return {"logs": [], "summary": {}, "running": False}
            return {"logs": [], "running": False, "done": True, "seq": 1, "summary": {}, "ok": True}

        api.on_call = on_call
        with patch.object(task_switches, "SWITCHES_PATH", switch_path):
            page = WelfarePage(api)
            # 签到平台不再占用顶部页签，而是排在左侧平台列表末尾
            self.assertFalse(hasattr(page, "tabs"))
            self.assertEqual(list(page.signin_pages), ["weibo", "pojie", "tieba"])
            page.on_activate()
            labels = [page.platform_list.item(i).text() for i in range(page.platform_list.count())]
            self.assertEqual(labels, ["白嫖服务器", "GPT 中转站", "微博超话", "吾爱破解", "百度贴吧"])
            # 福利平台详情页左上角有该平台的开关
            self.assertEqual(page.platform_switch.key, "kkidc")
            self.assertTrue(page.platform_switch.isChecked())
            self.assertIs(page.cards.itemAt(0).widget(), page.platform_switch)  # 任务详情最左上角
            bar_layout = page.platform_switch.layout()
            self.assertIs(bar_layout.itemAt(0).widget(), page.platform_switch.switch)
            self.assertIs(bar_layout.itemAt(1).widget(), page.platform_switch.label)
            page.platform_switch.switch.setChecked(False)   # 关掉白嫖服务器
            self.assertEqual(page.platform_switch.label.text(), "一键执行：关闭")
            self.assertFalse(page.platform_switch.isChecked())

            page.platform_list.setCurrentRow(1)             # 切到 GPT 中转站：回填它自己的开关
            self.assertEqual(page.platform_switch.key, "gpt456")
            self.assertTrue(page.platform_switch.isChecked())

            # 关掉百度贴吧（左侧列表末尾条目）的开关
            tieba = page.signin_pages["tieba"]
            self.assertIsNotNone(tieba.task_switch)
            tieba.task_switch.switch.setChecked(False)
            self.assertFalse(tieba.batch_enabled())
            saved = json.loads(switch_path.read_text("utf-8"))
            self.assertEqual(saved["welfare"]["kkidc"], False)
            self.assertEqual(saved["signin"]["tieba"], False)

            calls.clear()
            page.run_all_button.click()
            run_all = [c for c in calls if c[1] == "/welfare/api/run-all"]
            self.assertEqual(len(run_all), 1)
            self.assertEqual(run_all[0][2], {"platforms": ["gpt456"]})
            signin_targets = [c[2]["targets"] for c in calls if c[1] == "/signin/api/run"]
            self.assertEqual(signin_targets, [["weibo", "pojie"]])
            text = page.status_label.text()
            self.assertIn("已关闭开关，跳过：白嫖服务器", text)
            self.assertIn("签到任务已关闭开关，已跳过：百度贴吧", text)
            page.deleteLater()

    def test_signin_platforms_switch_right_panel_from_bottom_of_platform_list(self):
        from PySide6.QtWidgets import QTabWidget
        from app.desktop.welfare_page import WelfarePage

        api = self._make_api()

        def on_call(method, path, body, params):
            if path == "/welfare/api/state":
                return self._state((params or {}).get("platform", "kkidc"))
            if path == "/signin/api/state":
                return {"config": {}, "running": False}
            if path == "/signin/api/logs":
                return {"logs": [], "summary": {}, "running": False}
            return None

        api.on_call = on_call
        page = WelfarePage(api)
        self.assertEqual(page.findChildren(QTabWidget), [])
        # 构造时不发请求：签到页也还没有加载
        self.assertEqual(api.calls, [])
        page.on_activate()
        labels = [page.platform_list.item(i).text() for i in range(page.platform_list.count())]
        self.assertEqual(labels, ["白嫖服务器", "GPT 中转站", "微博超话", "吾爱破解", "百度贴吧"])
        self.assertIs(page.content_stack.currentWidget(), page.right_splitter)
        self.assertEqual([c[1] for c in api.calls if c[1].startswith("/signin")], [])

        # 选中列表末尾的微博超话：右侧切换到对应签到页，并按需首次加载
        page.platform_list.setCurrentRow(2)
        self.assertIs(page.content_stack.currentWidget(), page.signin_pages["weibo"])
        self.assertEqual([c[1] for c in api.calls if c[1].startswith("/signin")],
                         ["/signin/api/state", "/signin/api/logs"])

        # 选中吾爱破解：切换到它自己的签到页，也只加载它自己的状态
        page.platform_list.setCurrentRow(3)
        self.assertIs(page.content_stack.currentWidget(), page.signin_pages["pojie"])
        self.assertEqual(len([c for c in api.calls if c[1] == "/signin/api/state"]), 2)

        # 切回福利平台：右侧恢复福利平台详情，状态按新平台回填
        page.platform_list.setCurrentRow(1)
        self.assertIs(page.content_stack.currentWidget(), page.right_splitter)
        self.assertEqual(page.current, "gpt456")
        self.assertEqual(page.desc_label.text(), "GPT 中转站每日额度")

        # 再点已加载过的微博超话：不重复请求，直接显示它自己的页面
        api.calls.clear()
        page.platform_list.setCurrentRow(2)
        self.assertIs(page.content_stack.currentWidget(), page.signin_pages["weibo"])
        self.assertEqual(api.calls, [])

        # 从其他侧栏页面切回福利签到、且仍停在签到项上：刷新当前签到页
        page.on_activate()
        self.assertEqual([c[1] for c in api.calls if c[1].startswith("/signin")],
                         ["/signin/api/state", "/signin/api/logs"])
        page.deleteLater()

    def _login_state(self, platform="kugou_youth", has_accounts=False):
        return {
            "platform": platform, "version": "1.0.0",
            "platforms": [
                {"id": "kugou_youth", "name": "酷狗概念版", "group": "酷狗", "description": "酷狗概念版金币任务",
                 "ads_removed": ["45 直达广告"], "notes": ["账号格式：备注#token#userid#mid#dfid#devid"]},
                {"id": "netease_yunbei", "name": "网易云云贝", "group": "音乐", "description": "网易云云贝任务",
                 "ads_removed": [], "notes": []},
            ],
            "fields": [{"key": "accounts", "label": "账号", "type": "textarea", "secret": True, "default": ""},
                       {"key": "delay_min", "label": "最小间隔", "type": "int", "default": 4}],
            "config": {"accounts": "", "has_accounts": has_accounts, "delay_min": 4},
            "cached": {}, "supports_status": True, "running": False, "done": False, "summary": {}, "seq": 0,
            "login": welfare_login.info(platform),
            "config_path": "x",
        }

    def test_qr_login_button_opens_dialog_and_writes_config(self):
        import base64 as b64
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QDialog
        from app.desktop.welfare_login import WelfareQrDialog
        from app.desktop.welfare_page import WelfarePage

        image = QImage(8, 8, QImage.Format.Format_ARGB32)
        image.fill(0xFF000000)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        buffer.close()
        png = b64.b64encode(bytes(data)).decode("ascii")

        api = self._make_api()
        state_calls = {"n": 0}
        success_msg = "登录成功，已把账号「酷狗账号10086」写入配置"

        def on_call(method, path, body, params):
            if path == "/welfare/api/state":
                state_calls["n"] += 1
                return self._login_state("kugou_youth", has_accounts=state_calls["n"] > 1)
            if path == "/welfare/api/login/qr-start":
                self.assertEqual(body, {"platform": "kugou_youth"})
                return {"ok": True, "key": "QRKEY", "img": "data:image/png;base64," + png,
                        "msg": "用酷狗概念版 App 扫码，并在手机上确认登录。"}
            if path == "/welfare/api/login/qr-poll":
                self.assertEqual(params, {"platform": "kugou_youth", "key": "QRKEY"})
                return {"ok": True, "stage": "success", "userid": "10086", "msg": success_msg}
            return None

        api.on_call = on_call
        page = WelfarePage(api)
        self.assertTrue(page.login_button.isHidden())   # 加载前不显示登录按钮
        page.on_activate()
        self.assertEqual(page.current, "kugou_youth")
        self.assertFalse(page.login_button.isHidden())
        self.assertEqual(page.login_button.text(), "扫码登录（酷狗概念版）")
        self.assertIn("酷狗概念版", page.login_hint.text())
        self.assertEqual(page.login_button.text(), welfare_login.info("kugou_youth")["button"])

        page.open_login()
        self.assertIsInstance(page._dialog, WelfareQrDialog)
        dialog = page._dialog
        self.assertEqual(dialog.key, "QRKEY")
        self.assertIn("酷狗概念版", dialog.message.text())
        self.assertFalse(dialog.picture.pixmap().isNull())
        dialog.timer.stop()

        dialog.poll()
        self.assertEqual(dialog.message.text(), success_msg)
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        self.assertEqual(page.save_hint.text(), "已通过快捷登录写入配置")
        self.assertEqual(page.status_label.text(), success_msg)
        self.assertEqual(state_calls["n"], 2)            # 登录成功后重新拉一次状态
        self.assertIn("已保存凭据", page._inputs["accounts"].placeholderText())
        dialog.close()
        page.deleteLater()

    def test_unsupported_platform_hides_login_button(self):
        from app.desktop.welfare_page import WelfarePage
        api = self._make_api()
        api.on_call = lambda method, path, body, params: ({
            "platform": "demo", "version": "1.0.0",
            "platforms": [{"id": "demo", "name": "演示平台", "description": "d", "ads_removed": [], "notes": []}],
            "fields": [{"key": "cookies", "label": "Cookie", "type": "textarea", "secret": True, "default": ""}],
            "config": {"cookies": "", "has_cookies": False}, "cached": {}, "supports_status": True,
            "running": False, "done": False, "summary": {}, "seq": 0,
            "login": welfare_login.info("demo"), "config_path": "x",
        } if path == "/welfare/api/state" else None)
        page = WelfarePage(api)
        page.on_activate()
        self.assertTrue(page.login_button.isHidden())
        self.assertIn("暂不支持快捷登录", page.login_hint.text())
        page.deleteLater()

    def test_browser_login_dialog_flow(self):
        from PySide6.QtWidgets import QDialog
        from app.desktop.welfare_login import WelfareBrowserLoginDialog

        api = self._make_api()
        waiting_msg = "在弹出的窗口里登录网易云音乐，登完回到这里点一下按钮"
        success_msg = "登录成功（小云），已经自动填好"

        def on_call(method, path, body, params):
            if path == "/welfare/api/login/start":
                self.assertEqual(body, {"platform": "netease_yunbei"})
                return {"ok": True, "stage": "waiting", "msg": waiting_msg}
            if path == "/welfare/api/login/status":
                return {"ok": True, "stage": "waiting", "msg": waiting_msg}
            if path == "/welfare/api/login/grab":
                self.assertEqual(body, {"platform": "netease_yunbei"})
                return {"ok": True, "stage": "success", "msg": success_msg, "who": "小云"}
            return None

        api.on_call = on_call
        info = welfare_login.info("netease_yunbei")
        dialog = WelfareBrowserLoginDialog(api, "netease_yunbei", info["title"], info["tip"])
        saved = []
        dialog.saved.connect(saved.append)
        dialog.open_window()
        self.assertEqual(dialog.message.text(), waiting_msg)
        self.assertTrue(dialog.open_button.isEnabled())
        dialog.timer.stop()
        dialog.read_login()
        self.assertEqual(dialog.message.text(), success_msg)
        self.assertEqual(saved, [success_msg])
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        paths = [c[1] for c in api.calls]
        self.assertEqual(paths, ["/welfare/api/login/start", "/welfare/api/login/grab"])
        dialog.close()

    def test_browser_login_dialog_auto_saves_once_logged_in(self):
        from PySide6.QtWidgets import QDialog
        from app.desktop.welfare_login import WelfareBrowserLoginDialog

        api = self._make_api()
        success_msg = "登录成功（小云），已经写入网易云云贝的 Cookie 配置"
        state = {"logged_in": False}

        def on_call(method, path, body, params):
            if path == "/welfare/api/login/start":
                return {"ok": True, "stage": "launching", "msg": "正在打开网易云音乐登录页…"}
            if path == "/welfare/api/login/status":
                return {"ok": True, "stage": "waiting", "msg": "在弹出的窗口里登录网易云音乐"}
            if path == "/welfare/api/login/grab":
                if state["logged_in"]:
                    return {"ok": True, "stage": "success", "msg": success_msg, "who": "小云"}
                return {"ok": True, "stage": "waiting", "msg": "还没登录：没找到 MUSIC_U，登完再点一次"}
            return None

        api.on_call = on_call
        info = welfare_login.info("netease_yunbei")
        dialog = WelfareBrowserLoginDialog(api, "netease_yunbei", info["title"], info["tip"])
        saved = []
        dialog.saved.connect(saved.append)
        dialog.open_window()
        dialog.timer.stop()
        # 没登录时探测静默返回，不改弹窗文案
        dialog.refresh_status()
        self.assertEqual(dialog.message.text(), "在弹出的窗口里登录网易云音乐")
        self.assertEqual(saved, [])
        # 用户在浏览器里登录完成后，下一次刷新状态自动读取并保存
        state["logged_in"] = True
        dialog.refresh_status()
        self.assertEqual(saved, [success_msg])
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        dialog.close()

    def test_browser_login_dialog_rescues_when_window_closed_after_login(self):
        from PySide6.QtWidgets import QDialog
        from app.desktop.welfare_login import WelfareBrowserLoginDialog

        api = self._make_api()
        success_msg = "登录成功（小云），已经写入网易云云贝的 Cookie 配置"

        def on_call(method, path, body, params):
            if path == "/welfare/api/login/start":
                return {"ok": True, "stage": "launching", "msg": "正在打开网易云音乐登录页…"}
            if path == "/welfare/api/login/status":
                return {"ok": True, "stage": "error", "msg": "登录窗口已经关闭了，重新点一次「快捷登录」"}
            if path == "/welfare/api/login/grab":
                return {"ok": True, "stage": "success", "msg": success_msg, "who": "小云"}
            return None

        api.on_call = on_call
        info = welfare_login.info("netease_yunbei")
        dialog = WelfareBrowserLoginDialog(api, "netease_yunbei", info["title"], info["tip"])
        saved = []
        dialog.saved.connect(saved.append)
        dialog.open_window()
        dialog.timer.stop()
        dialog.refresh_status()
        self.assertEqual(saved, [success_msg])
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        dialog.close()

    def test_form_login_dialog_validates_submits_and_emits_saved(self):
        from PySide6.QtWidgets import QDialog
        from app.desktop.welfare_login import WelfareFormLoginDialog

        api = self._make_api()
        success_msg = "登录成功（uid=7），已把账号「alice」写入 GPT 中转站配置"

        def on_call(method, path, body, params):
            if path == "/welfare/api/login/submit":
                self.assertEqual(body, {"platform": "gpt456",
                                        "values": {"username": "alice", "password": "pw"}})
                return {"ok": True, "stage": "success", "msg": success_msg}
            return None

        api.on_call = on_call
        info = welfare_login.info("gpt456")
        dialog = WelfareFormLoginDialog(api, "gpt456", info["title"], info["tip"],
                                        info["fields"], info["submit_label"])
        saved = []
        dialog.saved.connect(saved.append)
        self.assertEqual(set(dialog.inputs), {"username", "password"})
        self.assertEqual(dialog.inputs["password"].echoMode(), dialog.inputs["password"].EchoMode.Password)
        # 必填项为空时不发请求，只提示
        dialog.inputs["username"].setText("alice")
        dialog.submit()
        self.assertIn("请填写", dialog.message.text())
        self.assertEqual(api.calls, [])
        dialog.inputs["password"].setText("pw")
        dialog.submit()
        self.assertEqual(dialog.message.text(), success_msg)
        self.assertEqual(saved, [success_msg])
        self.assertEqual(dialog.result(), int(QDialog.DialogCode.Accepted))
        self.assertEqual([c[1] for c in api.calls], ["/welfare/api/login/submit"])
        dialog.close()

    def test_form_login_dialog_shows_backend_error_and_allows_retry(self):
        from app.desktop.welfare_login import WelfareFormLoginDialog

        api = self._make_api()
        api.on_call = lambda method, path, body, params: {
            "ok": True, "stage": "error", "msg": "用户名或密码错误"}
        info = welfare_login.info("rainyun")
        dialog = WelfareFormLoginDialog(api, "rainyun", info["title"], info["tip"],
                                        info["fields"], info["submit_label"])
        dialog.inputs["username"].setText("alice")
        dialog.inputs["password"].setText("wrong")
        dialog.submit()
        self.assertEqual(dialog.message.text(), "用户名或密码错误")
        self.assertTrue(dialog.submit_button.isEnabled())
        self.assertEqual(dialog.result(), 0)
        dialog.close()

    def test_welfare_page_opens_form_login_dialog_for_gpt456(self):
        from app.desktop.welfare_login import WelfareFormLoginDialog
        from app.desktop.welfare_page import WelfarePage

        api = self._make_api()

        def on_call(method, path, body, params):
            if path == "/welfare/api/state":
                state = self._state("gpt456")
                state["login"] = welfare_login.info("gpt456")
                return state
            return None

        api.on_call = on_call
        page = WelfarePage(api)
        page.on_activate()
        self.assertFalse(page.login_button.isHidden())
        self.assertEqual(page.login_button.text(), "快捷登录（GPT 中转站）")
        page.open_login()
        self.assertIsInstance(page._dialog, WelfareFormLoginDialog)
        self.assertIn("password", page._dialog.inputs)
        page._dialog.close()
        page.deleteLater()


if __name__ == "__main__":
    unittest.main()
