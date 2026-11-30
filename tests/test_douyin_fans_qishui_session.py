"""Independent Qishui sessions and content reads; no network or real account."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui


ARTIST = "789012345"
ANCHOR = "123456"
API_SECRET = "offline-api-session-secret"
TASK_SECRET = "offline-task-session-secret"
API_TOKEN = "offline-api-token-secret"


def session_document():
    return {
        "format": qishui.SESSION_FORMAT, "expires_at": "2099-01-01T00:00:00Z",
        "session_label": "untrusted-listener-name", "identity_verified": True,
        "services": {
            qishui.API_HOST: {
                "headers": {"User-Agent": "Offline Luna client", "x-tt-token": API_TOKEN},
                "cookies": [{"name": "sessionid", "value": API_SECRET,
                             "domain": "." + qishui.API_HOST}],
                "common_params": {"channel": "appstore", "version_name": "21.8.0"},
            },
            qishui.TASK_HOST: {
                "headers": {"Cookie": "sessionid=" + TASK_SECRET},
                "cookies": [], "common_params": {},
            },
        },
    }


def artist_payload(name="测试歌手", artist_id=ARTIST):
    return {"status_code": 0, "status_info": {"now": 1795878435},
            "artist_info": {"id": artist_id, "name": name, "user": {"id": ANCHOR}},
            "my_artist_stats": {"private": "not-returned"}}


def track_wrapper(track_id="101", *, artist_ids=None, duration=180000, name="测试曲目"):
    return {"track": {"id": track_id, "name": name, "duration": duration,
                      "artists": [{"id": item} for item in (artist_ids or [ARTIST])]}}


def tracks_payload(wrappers=None):
    # Capture #270 has status_info, but no explicit status_code or pagination.
    return {"status_info": {"now": 1795878435},
            "track_wrappers": [track_wrapper()] if wrappers is None else wrappers}


class SessionFileTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "qishui-session.json"

    def write(self, document=None, *, raw=None):
        if raw is None:
            raw = json.dumps(session_document() if document is None else document).encode("utf-8")
        self.path.write_bytes(raw)
        return str(self.path)

    def service(self, document=None):
        return qishui.load_session(self.write(document))["services"][qishui.API_HOST]


class QishuiSessionTests(SessionFileTestCase):
    def test_format_host_binding_and_unverified_listener_identity(self):
        path = self.write()
        out = qishui.load_session(path, expected_scope=qishui.session_scope(path))
        self.assertEqual(set(out["services"]), {qishui.API_HOST, qishui.TASK_HOST})
        self.assertEqual(out["services"][qishui.API_HOST]["host"], qishui.API_HOST)
        self.assertEqual(out["services"][qishui.TASK_HOST]["host"], qishui.TASK_HOST)
        self.assertFalse(out["identity_verified"])
        self.assertEqual(out["session_label"], "汽水独立本机会话")
        self.assertNotIn("untrusted-listener-name", str(out))
        self.assertEqual(out["scope"], hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_fingerprint_changes_with_file_bytes_and_refuses_old_account_scope(self):
        path = self.write()
        old = qishui.session_scope(path)
        document = session_document()
        document["services"][qishui.API_HOST]["headers"]["x-tt-token"] = "another-account-secret"
        self.write(document)
        self.assertNotEqual(qishui.session_scope(path), old)
        with self.assertRaisesRegex(ValueError, "文件已变化") as error:
            qishui.load_session(path, expected_scope=old)
        self.assertNotIn("another-account-secret", str(error.exception))
        self.assertTrue(qishui.load_session(path)["scope"])

    def test_invalid_formats_zip_bytes_and_deep_json_are_not_sessions(self):
        samples = [b"PK\x03\x04offline-capture-secret", b"{invalid offline-json-secret",
                   b"\xff", b"[]", b"null", b"1", b"{}",
                   b'"offline-scalar-secret"', b"[" * 3000 + b"0" + b"]" * 3000]
        wrong = session_document()
        wrong["format"] = "capture_zip_v1"
        samples.append(json.dumps(wrong).encode())
        for raw in samples:
            with self.subTest(prefix=raw[:15]):
                with self.assertRaises(ValueError) as error:
                    qishui.load_session(self.write(raw=raw))
                self.assertNotIn("offline-", str(error.exception))

    def test_session_size_limit_and_unreadable_paths_have_safe_errors(self):
        with self.assertRaisesRegex(ValueError, "大小限制"):
            qishui.load_session(self.write(raw=b" " * (qishui.MAX_SESSION_BYTES + 1)))
        for path in ("", None, str(self.path.parent / "offline-path-secret-missing.json"),
                     "offline-path-secret\x00invalid"):
            with self.subTest(path=repr(path)):
                with self.assertRaises(ValueError) as error:
                    qishui.load_session(path)
                self.assertNotIn("offline-path-secret", str(error.exception))
                self.assertEqual(len(qishui.session_scope(path)), 64)

    def test_expired_naive_malformed_and_boolean_expiry_are_rejected(self):
        for expires in ("2000-01-01T00:00:00Z", "2099-01-01", "invalid-private-expiry",
                        True, False, 1, [], {}):
            document = session_document()
            document["expires_at"] = expires
            with self.subTest(expires=expires):
                with self.assertRaisesRegex(ValueError, "有效期") as error:
                    qishui.load_session(self.write(document))
                self.assertNotIn("private-expiry", str(error.exception))
        document.pop("expires_at")
        self.assertTrue(qishui.load_session(self.write(document))["services"])

    def test_cookie_domains_are_preserved_and_isolated_to_their_service(self):
        document = session_document()
        expected = {}
        for host, parent, other_parent, secret in (
                (qishui.API_HOST, "qishui.com", "amemv.com", API_SECRET),
                (qishui.TASK_HOST, "amemv.com", "qishui.com", TASK_SECRET)):
            allowed = (host, "." + host, parent, "." + parent)
            rows = [{"name": "session_" + str(index), "value": secret, "domain": domain}
                    for index, domain in enumerate(allowed)]
            expected[host] = [{**row, "path": "/"} for row in rows]
            for domain in (other_parent, "." + other_parent, "douyin.com",
                           "evil." + host, host + ".evil", "evil." + parent,
                           parent + ".evil", ".." + parent, "https://" + host, "", None):
                rows.append({"name": "foreign", "domain": domain,
                             "value": "foreign-cookie-secret"})
            document["services"][host]["cookies"] = rows
            document["services"][host]["headers"] = {}
        document["services"]["https://" + qishui.API_HOST] = copy.deepcopy(document["services"][qishui.API_HOST])
        document["services"]["api3-hl.qishui.com"] = copy.deepcopy(document["services"][qishui.API_HOST])
        out = qishui.load_session(self.write(document))
        for host, cookies in expected.items():
            self.assertEqual(out["services"][host]["cookies"], cookies)
        self.assertNotIn("foreign-cookie-secret", str(out))
        self.assertEqual(len(out["services"]), 2)

    def test_headers_signatures_and_common_params_are_strictly_filtered(self):
        document = session_document()
        api = document["services"][qishui.API_HOST]
        api["headers"].update({"Host": "evil.example", "Authorization": "forbidden-secret",
            "X-Argus": "signature-secret", "X-Gorgon": "signature-secret",
            "X-Khronos": "signature-secret", "X-Ladon": "signature-secret",
            "bd-ticket-guard-client-data": "signature-secret",
            "Content-Length": "100", "Referer": "https://evil.example",
            "Accept": "application/json\r\nInjected: secret", "sdk-version": "用户代理",
            "passport-sdk-version": "offline-sdk", "x-luna-api-version": "2"})
        api["common_params"].update({"aid": 1, "app_name": "aweme", "device_platform": "android",
            "device_id": "forbidden-secret", "sessionid": "forbidden-secret",
            "source": 15, "url": "https://evil.example", "os_version": "bad\x7fvalue",
            "version_code": True, "language": {}, "ac": "bad\nvalue"})
        cleaned = self.service(document)
        self.assertEqual(set(cleaned["headers"]), {"user-agent", "x-tt-token",
                                                     "passport-sdk-version", "x-luna-api-version"})
        self.assertEqual(cleaned["common_params"], {"channel": "appstore", "version_name": "21.8.0"})
        self.assertNotIn("signature-secret", str(cleaned))
        self.assertNotIn("forbidden-secret", str(cleaned))

    def test_native_common_header_is_preserved_and_uses_existing_header_bounds(self):
        context = "device_id=offline-device-identifier&token=offline%2Dcontext%2Btoken&channel=appstore"
        document = session_document()
        document["services"][qishui.API_HOST]["headers"]["X-Common-Params-V2"] = context
        self.assertEqual(self.service(document)["headers"]["x-common-params-v2"], context)
        for value in ("a" * 32768,):
            document["services"][qishui.API_HOST]["headers"]["X-Common-Params-V2"] = value
            self.assertEqual(self.service(document)["headers"]["x-common-params-v2"], value)
        for value in ("a" * 32769, "非ASCII", "context\r\nInjected: value", "context\x00value",
                      "context\x7fvalue", True, None, {}):
            with self.subTest(value_type=type(value).__name__, length=len(value) if isinstance(value, str) else None):
                document["services"][qishui.API_HOST]["headers"]["X-Common-Params-V2"] = value
                self.assertNotIn("x-common-params-v2", self.service(document)["headers"])
        document["services"] = {qishui.API_HOST: {"headers": {"x-common-params-v2": context}}}
        with self.assertRaisesRegex(ValueError, "可用凭据"):
            qishui.load_session(self.write(document))

    def test_native_context_values_are_secrets_in_raw_and_url_decoded_forms(self):
        context = ("device_id=9876543210123456789&iid=9876543210987654321&"
                   "token=offline%2Dcontext%2Btoken%3Dsecret&repeated=offline-first-value&"
                   "repeated=offline-second-value&label=offline+listener+label&empty=")
        document = session_document()
        document["services"][qishui.API_HOST]["headers"]["x-common-params-v2"] = context
        secrets = qishui._service_secrets(self.service(document))
        expected = ["9876543210123456789", "9876543210987654321",
                    "offline%2Dcontext%2Btoken%3Dsecret", "offline-context+token=secret",
                    "offline-first-value", "offline-second-value",
                    "offline+listener+label", "offline listener label"]
        for value in expected:
            with self.subTest(value=value):
                self.assertIn(value, secrets)
                self.assertNotIn(value, qishui._safe_text("echo:" + value, secrets))

    def test_invalid_cookie_values_and_expiry_do_not_become_authentication(self):
        invalid = [("value", "bad;cookie"), ("value", "bad\nvalue"), ("value", "私密"),
                   ("name", "bad=name"), ("expires", True), ("expires", False),
                   ("expires", None), ("expires", "2000"), ("expires", float("nan")),
                   ("expires", float("inf")), ("expires", 999), ("expires", 1000)]
        for key, value in invalid:
            document = session_document()
            document["services"].pop(qishui.TASK_HOST)
            api = document["services"][qishui.API_HOST]
            api["headers"] = {}
            api["cookies"][0][key] = value
            with self.subTest(key=key, value=value), patch.object(qishui.time, "time", return_value=1000):
                with self.assertRaisesRegex(ValueError, "可用凭据"):
                    qishui.load_session(self.write(document))
        document["services"][qishui.API_HOST]["cookies"][0]["expires"] = 1001
        with patch.object(qishui.time, "time", return_value=1000):
            self.assertTrue(qishui.load_session(self.write(document))["services"])


class QishuiContentTests(SessionFileTestCase):
    def test_common_header_is_forwarded_verbatim_and_its_values_are_not_exposed(self):
        device, installation = "9876543210123456789", "9876543210987654321"
        encoded, decoded = "offline%2Dcontext%2Btoken%3Dsecret", "offline-context+token=secret"
        context = f"device_id={device}&iid={installation}&token={encoded}"
        document = session_document()
        document["services"][qishui.API_HOST]["headers"]["x-common-params-v2"] = context
        seen = []
        def handler(request):
            seen.append(request)
            if request.method == "GET":
                body = artist_payload("echo " + device + " " + decoded)
                body["artist_info"]["user"]["id"] = installation
            else:
                body = tracks_payload([track_wrapper(device),
                    track_wrapper(name="echo " + encoded + " " + installation)])
            return httpx.Response(200, json=body)
        out = qishui.fetch_content(ARTIST, self.service(document), transport=httpx.MockTransport(handler))
        self.assertEqual(out["artist"]["anchor_uid"], "")
        self.assertEqual(len(out["tracks"]), 1)
        self.assertIn("已隐藏", out["tracks"][0]["name"])
        self.assertEqual(len(seen), 2)
        for request in seen:
            self.assertEqual(request.headers["x-common-params-v2"], context)
            self.assertNotIn("device_id", request.url.params)
            self.assertNotIn("iid", request.url.params)
        for value in (device, installation, encoded, decoded, context):
            self.assertNotIn(value, str(out))

    def test_content_cookie_jar_keeps_exact_and_parent_domains(self):
        client = httpx.Client
        for domain in (qishui.API_HOST, "." + qishui.API_HOST, "qishui.com", ".qishui.com"):
            document = session_document()
            document["services"][qishui.API_HOST]["cookies"][0]["domain"] = domain
            service = self.service(document)
            jars, seen = [], []
            def handler(request):
                seen.append(request)
                return httpx.Response(200, json=artist_payload() if request.method == "GET" else tracks_payload())
            def offline_client(*args, **kwargs):
                jars.append([(cookie.name, cookie.domain) for cookie in kwargs["cookies"].jar])
                return client(*args, **kwargs)
            with self.subTest(domain=domain), patch("httpx.Client", side_effect=offline_client):
                out = qishui.fetch_content(ARTIST, service, transport=httpx.MockTransport(handler))
                self.assertEqual(out["artist"]["id"], ARTIST)
                self.assertEqual(jars, [[("sessionid", domain)]])
                self.assertEqual(len(seen), 2)
                for request in seen:
                    self.assertEqual(request.headers["cookie"], "sessionid=" + API_SECRET)
                    self.assertEqual(request.url.host, qishui.API_HOST)

    def test_empty_catalogue_page_is_available_but_missing_or_invalid_list_is_not(self):
        for body, available in (({"track_wrappers": []}, True), ({"status_info": {}}, False),
                                 ({"track_wrappers": ["wrong-type"]}, False)):
            with self.subTest(body=body):
                out = qishui.fetch_content(ARTIST, self.service(), transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=artist_payload() if request.method == "GET" else body)))
                self.assertEqual(out["tracks_available"], available)
                self.assertEqual(out["tracks"], [])

    def test_fixed_read_endpoints_headers_and_capture_270_tracks_body(self):
        service = self.service()
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=artist_payload() if request.method == "GET" else tracks_payload())
        out = qishui.fetch_content(ARTIST, service, transport=httpx.MockTransport(handler))
        self.assertEqual([(r.method, str(r.url.copy_with(query=None))) for r in seen], [
            ("GET", f"https://{qishui.API_HOST}/luna/artists/{ARTIST}/info"),
            ("POST", f"https://{qishui.API_HOST}/luna/artists/{ARTIST}/tracks"),
        ])
        self.assertEqual(json.loads(seen[1].content), {"count": 50, "cursor": "", "sort_type": 0, "passthrough": {}})
        for request in seen:
            self.assertEqual(dict(request.url.params), {"channel": "appstore", "version_name": "21.8.0",
                                                       "aid": "8478", "app_name": "luna", "device_platform": "iphone"})
            self.assertEqual(request.headers["x-tt-token"], API_TOKEN)
            self.assertIn(API_SECRET, request.headers["cookie"])
            self.assertNotIn(TASK_SECRET, str(request.headers))
        self.assertEqual(out["artist"], {"id": ARTIST, "name": "测试歌手", "anchor_uid": ANCHOR})
        self.assertEqual(out["tracks"][0]["duration_ms"], 180000)
        self.assertIsNone(out["attempts"][1]["business_code"])
        self.assertFalse(out["catalogue_complete"])
        self.assertNotIn("my_artist_stats", out)
        self.assertNotIn("listener", str(out))
        self.assertIn("整曲时长不是已收听时长", out["attempts"][1]["message"])

    def test_task_host_or_unbound_service_and_invalid_artist_never_request(self):
        session = qishui.load_session(self.write())
        api = session["services"][qishui.API_HOST]
        seen = []
        transport = httpx.MockTransport(lambda request: seen.append(request))
        for service in (None, {}, session["services"][qishui.TASK_HOST],
                        {key: value for key, value in api.items() if key != "host"}):
            self.assertEqual(qishui.fetch_content(ARTIST, service, transport=transport)["attempts"], [])
        for artist in ("../private", "1?token=secret", "https://evil.example", "１２３", True, None):
            self.assertEqual(qishui.fetch_content(artist, api, transport=transport)["attempts"], [])
        self.assertEqual(seen, [])

    def test_direct_adapter_arguments_are_revalidated_without_cookie_rescoping(self):
        service = self.service()
        service["headers"].update({"Host": "evil.example", "X-Gorgon": "old-signature",
                                    "Cookie": "bad\r\nInjected: private", "user-agent": "非ASCII"})
        service["cookies"].append({"name": "sid_tt", "value": TASK_SECRET, "domain": qishui.TASK_HOST})
        service["common_params"].update({"aid": 1, "app_name": "aweme", "device_platform": "android"})
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=artist_payload() if request.method == "GET" else tracks_payload())
        out = qishui.fetch_content(int(ARTIST), service, transport=httpx.MockTransport(handler))
        self.assertEqual(out["artist"]["id"], ARTIST)
        for request in seen:
            self.assertEqual(request.headers["host"], qishui.API_HOST)
            self.assertEqual(request.headers["user-agent"], "Mozilla/5.0")
            self.assertNotIn("x-gorgon", request.headers)
            self.assertIn(API_SECRET, request.headers["cookie"])
            self.assertNotIn(TASK_SECRET, request.headers["cookie"])
            self.assertEqual(request.url.params["aid"], "8478")

    def test_redirects_and_http_errors_never_follow_or_adopt_payloads(self):
        for status in (302, 307, 401, 500):
            seen = []
            def handler(request):
                seen.append(request)
                return httpx.Response(status, json=artist_payload(API_SECRET),
                                      headers={"Location": "https://evil.example/?token=" + API_SECRET})
            out = qishui.fetch_content(ARTIST, self.service(), transport=httpx.MockTransport(handler))
            self.assertEqual(len(seen), 2)
            self.assertTrue(all(r.url.host == qishui.API_HOST for r in seen))
            self.assertEqual(out["artist"], {})
            self.assertEqual(out["tracks"], [])
            self.assertNotIn("evil.example", str(out))
            self.assertNotIn(API_SECRET, str(out))
            self.assertTrue(all("?" not in item["endpoint"] for item in out["attempts"]))

    def test_explicit_business_errors_boolean_and_null_codes_are_not_success(self):
        for code in (8, 1, -1, False, True, "0", None):
            def handler(request):
                body = artist_payload(API_SECRET) if request.method == "GET" else tracks_payload()
                body.update(status_code=code, status_msg=API_SECRET)
                return httpx.Response(200, json=body)
            out = qishui.fetch_content(ARTIST, self.service(), transport=httpx.MockTransport(handler))
            self.assertEqual(out["artist"], {})
            self.assertEqual(out["tracks"], [])
            self.assertNotIn(API_SECRET, str(out))

    def test_wrong_artist_foreign_tracks_duplicates_and_durations_are_filtered(self):
        wrappers = [track_wrapper("101"), track_wrapper("101"),
                    track_wrapper("102", artist_ids=["999"]),
                    track_wrapper("103", artist_ids=[ARTIST, "999"], duration=True),
                    track_wrapper("104", duration="180000"), track_wrapper("105", duration=86400000),
                    track_wrapper("../evil"), None, {"track": "bad"}]
        seen = []
        def handler(request):
            seen.append(request)
            body = artist_payload(artist_id="999") if request.method == "GET" else {
                **tracks_payload(wrappers), "has_more": True, "next_cursor": "private-cursor"}
            return httpx.Response(200, json=body)
        out = qishui.fetch_content(ARTIST, self.service(), transport=httpx.MockTransport(handler))
        self.assertEqual(out["artist"], {})
        self.assertEqual([row["id"] for row in out["tracks"]], ["101", "103", "104", "105"])
        self.assertEqual([row["duration_ms"] for row in out["tracks"]], [180000, None, None, None])
        self.assertEqual(len(seen), 2)
        self.assertFalse(out["catalogue_complete"])
        self.assertNotIn("private-cursor", str(out))

    def test_response_names_numeric_identifiers_and_exception_messages_redact_secrets(self):
        numeric_secret = "9876543210123456789"
        service = self.service()
        service["headers"]["x-tt-token-supplement"] = numeric_secret
        def handler(request):
            if request.method == "GET":
                body = artist_payload(API_SECRET + " " + API_TOKEN)
                body["artist_info"]["user"]["id"] = numeric_secret
            else:
                body = tracks_payload([track_wrapper(numeric_secret),
                    track_wrapper(name=API_SECRET + " " + numeric_secret, artist_ids=[ARTIST, numeric_secret])])
            return httpx.Response(200, json=body)
        out = qishui.fetch_content(ARTIST, service, transport=httpx.MockTransport(handler))
        self.assertEqual(out["artist"]["anchor_uid"], "")
        self.assertEqual(len(out["tracks"]), 1)
        self.assertIn("已隐藏", out["tracks"][0]["name"])
        for secret in (API_SECRET, API_TOKEN, numeric_secret):
            self.assertNotIn(secret, str(out))
        def timeout(request):
            raise httpx.ReadTimeout(API_SECRET + str(request.url), request=request)
        out = qishui.fetch_content(ARTIST, service, transport=httpx.MockTransport(timeout))
        self.assertNotIn(API_SECRET, str(out))
        self.assertEqual(len(out["attempts"]), 2)
        self.assertTrue(all("ReadTimeout" in item["message"] for item in out["attempts"]))

    def test_malformed_oversized_and_deep_responses_are_bounded_and_safe(self):
        bodies = [b"[]", b"null", b"<html>" + API_SECRET.encode(),
                  b"x" * (4 * 1024 * 1024 + 1),
                  b"[" * 3000 + b"0" + b"]" * 3000]
        for body in bodies:
            with self.subTest(prefix=body[:15]):
                out = qishui.fetch_content(ARTIST, self.service(), transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, content=body)))
                self.assertEqual(out["artist"], {})
                self.assertEqual(out["tracks"], [])
                self.assertEqual(len(out["attempts"]), 2)
                self.assertNotIn(API_SECRET, str(out))
        self.assertEqual(qishui.parse_tracks(tracks_payload([track_wrapper()] * 201), ARTIST), [])


if __name__ == "__main__":
    unittest.main()
