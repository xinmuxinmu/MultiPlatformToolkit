"""Offline protocol checks for the first-party China Mobile QR login."""
import base64
import copy
import hashlib
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

import requests
from cryptography.hazmat.primitives import padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modules.ai_gateway.base import GatewayError
from modules.ai_gateway.providers import mcloud
from modules.ai_gateway.providers import mcloud_login as login


TRANSPORT_KEY = b"UqEZkrjCKfa02pP6jntzFmkzOz86zHUC"
DATA_KEY = b"qPqDw263XgFgL3u8"
NOW = 1_800_000_000


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _aes_encrypt(value, key, mode):
    padder = padding.PKCS7(128).padder()
    padded = padder.update(_json(value).encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), mode).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _transport(value, iv=b"0123456789abcdef"):
    return base64.b64encode(iv + _aes_encrypt(value, TRANSPORT_KEY, modes.CBC(iv))).decode()


def _read_transport(value):
    raw = base64.b64decode(value, validate=True)
    decryptor = Cipher(algorithms.AES(TRANSPORT_KEY), modes.CBC(raw[:16])).decryptor()
    padded = decryptor.update(raw[16:]) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return json.loads((unpadder.update(padded) + unpadder.finalize()).decode("utf-8"))


def _data(value):
    return _aes_encrypt(value, DATA_KEY, modes.ECB()).hex()


def _expected_sign(payload, timestamp, nonce):
    encoded = quote(_json(payload), safe="~()*!.'-")
    sorted_payload = "".join(sorted(encoded))
    encoded_payload = base64.b64encode(sorted_payload.encode()).decode()
    first = hashlib.md5(encoded_payload.encode()).hexdigest()
    second = hashlib.md5((timestamp + ":" + nonce).encode()).hexdigest()
    return hashlib.md5((first + second).encode()).hexdigest().upper()


class Response:
    def __init__(self, value, *, status=200, raw=False):
        self.value = value
        self.status_code = status
        self.headers = {"Content-Type": "application/json;charset=UTF-8"}
        self.text = value if isinstance(value, str) else _json(value)
        self.raw = raw
        self.closed = False

    def json(self):
        if self.raw:
            raise ValueError("not JSON")
        return copy.deepcopy(self.value)

    def close(self):
        self.closed = True


class FakeHttp:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected network request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class MCloudQrLoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public_key = cls.private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode()

    def start(self, *poll_responses):
        rsa_response = Response({"success": True, "code": "0",
                                 "data": {"publicKey": self.public_key}})
        http = FakeHttp(rsa_response, *poll_responses)
        helper = login.MCloudQrLogin(http)
        with patch.object(login.time, "time", return_value=NOW):
            session = helper.start()
        self.assertTrue(rsa_response.closed)
        return helper, session, http

    def test_transport_uses_fixed_aes256_cbc_key_and_prefixed_random_iv(self):
        value = {"message": "测试", "count": 1, "empty": ""}
        first = login._encrypt(value)
        second = login._encrypt(value)
        self.assertNotEqual(first, second)
        self.assertEqual(_read_transport(first), value)
        self.assertEqual(_read_transport(second), value)
        self.assertEqual(login._decrypt(_transport(value)), value)

    def test_inner_login_data_is_hex_aes128_ecb_and_recovers_raw_token(self):
        value = {"account": "13800138000", "token": "opaque:raw/token+value="}
        self.assertEqual(login._decrypt_login_data(_data(value)), value)
        self.assertNotIn(value["token"], _data(value))

    def test_start_initializes_rsa_and_binds_qr_url_to_private_session(self):
        _, session, http = self.start()
        self.assertEqual(session["expires_in"], 300)
        state = session["state"]
        self.assertRegex(state["session_id"], r"^[A-Za-z0-9]{16}$")
        self.assertRegex(state["device_id"], r"^[a-fA-F0-9]{32}$")
        self.assertEqual(state["created_at"], NOW)
        url = urlsplit(session["auth_url"])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "yun.139.com", "/w/"))
        path, query = url.fragment.split("?", 1)
        self.assertEqual(path, "/qrcLogin")
        self.assertEqual(parse_qs(query), {"sID": [state["session_id"]],
                                           "dID": [state["device_id"]], "cType": ["9"]})
        method, url, request = http.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://yun.139.com/orchestration/auth-rebuild/key/v1.0/getRsaPublicKey")
        self.assertNotIn("json", request)
        rsa_payload = json.loads(request["data"])
        self.assertEqual(rsa_payload, {"clientCode": "10701", "type": 1})
        timestamp, nonce, signature = request["headers"]["mcloud-sign"].split(",")
        self.assertEqual(signature, _expected_sign(rsa_payload, timestamp, nonce))
        aes_key = self.private_key.decrypt(base64.b64decode(state["secret_key"], validate=True),
                                           rsa_padding.PKCS1v15())
        self.assertRegex(aes_key.decode(), r"^[A-Za-z0-9]{16}$")
        self.assertNotIn(state["secret_key"], session["auth_url"])
        self.assertNotIn("Authorization", request["headers"])

    def test_poll_signs_plaintext_then_encrypts_the_exact_qr_payload(self):
        response = Response(_transport({"code": "200059541", "success": False, "data": None}))
        helper, session, http = self.start(response)
        with patch.object(login.time, "time", return_value=NOW + 2):
            self.assertEqual(helper.poll(session)["status"], "pending")
        method, url, request = http.calls[1]
        self.assertEqual((method, url), ("POST", "https://user-njs.yun.139.com/user/thirdlogin"))
        self.assertNotIn("json", request)
        payload = _read_transport(request["data"])
        sid = session["state"]["session_id"]
        self.assertEqual(payload, {"msisdn": "", "random": "", "dycpwd": sid, "cpid": 292,
                                   "clienttype": 670, "version": "mCloud_4.3.0_536",
                                   "pintype": 21,
                                   "secinfo": hashlib.sha1(("fetion.com.cn:" + sid).encode()).hexdigest().upper(),
                                   "loginMode": "0", "extInfo": {}})
        headers = request["headers"]
        timestamp, nonce, signature = headers["mcloud-sign"].split(",")
        expected_time = datetime.fromtimestamp(NOW + 2, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(timestamp, expected_time)
        self.assertRegex(nonce, r"^[A-Za-z0-9]{16}$")
        self.assertEqual(signature, _expected_sign(payload, timestamp, nonce))
        expected_headers = {"caller": "web", "hcy-cool-flag": "1", "mcloud-client": "10701",
                            "mcloud-version": "7.18.3", "x-yun-api-version": "v1",
                            "x-yun-module-type": "100", "x-yun-app-channel": "10000034",
                            "mcloud-skey": session["state"]["secret_key"]}
        for name, value in expected_headers.items():
            self.assertEqual(str(headers[name]), value, name)
        self.assertIn(session["state"]["device_id"], headers["x-yun-client-info"])
        self.assertNotIn("Authorization", headers)
        self.assertTrue(response.closed)

    def test_double_encrypted_success_restores_full_account_and_raw_token(self):
        credential = {"account": "13800138000", "token": "private:raw-token"}
        response = Response(_transport({"code": "0000", "success": True, "data": _data(credential)}), raw=True)
        helper, session, _ = self.start(response)
        with patch.object(login.time, "time", return_value=NOW + 2):
            result = helper.poll(session)
        self.assertEqual(result, {"status": "authorized", **credential})
        self.assertTrue(response.closed)

    def test_http_200_never_overrides_explicit_business_failure(self):
        credential = {"account": "13800138000", "token": "private:raw-token"}
        failures = (
            ({"statusCode": 200, "code": "49888"}, {}),
            ({"statusCode": 200, "resultCode": "49888"}, {}),
            ({"statusCode": 200, "mcsCode": "49888"}, {}),
            ({"statusCode": 200, "code": "0", "resultCode": "49888"}, {}),
            ({"statusCode": 200, "code": "0", "mcsCode": "49888"}, {}),
            ({"statusCode": 200, "code": "49888"}, {"result": {"resultCode": "0"}}),
            ({"statusCode": 200, "code": "0"}, {"result": {"resultCode": "49888"}}),
            ({"statusCode": 500, "code": "0"}, {}),
        )
        for envelope, extra_data in failures:
            for success in (None, True):
                with self.subTest(envelope=envelope, extra_data=extra_data, success=success):
                    value = {**envelope, "data": _data({**credential, **extra_data})}
                    if success is not None:
                        value["success"] = success
                    response = Response(_transport(value))
                    helper, session, _ = self.start(response)
                    with patch.object(login.time, "time", return_value=NOW + 2), self.assertRaises(GatewayError):
                        helper.poll(session)
                    self.assertTrue(response.closed)

    def test_supported_protocol_success_envelopes_restore_complete_credentials(self):
        credential = {"account": "13800138000", "token": "private:raw-token"}
        successes = (
            ({"code": "0"}, {}),
            ({"code": "0000"}, {}),
            ({"code": 0}, {}),
            ({"statusCode": 200, "mcsCode": "0"}, {}),
            ({"statusCode": 200, "mcsCode": 0}, {}),
            ({"statusCode": 200}, {}),
            ({"code": "0"}, {"result": {"resultCode": "0000"}}),
        )
        for envelope, extra_data in successes:
            for success in (None, True):
                with self.subTest(envelope=envelope, success=success):
                    value = {**envelope, "data": _data({**credential, **extra_data})}
                    if success is not None:
                        value["success"] = success
                    response = Response(_transport(value))
                    helper, session, _ = self.start(response)
                    with patch.object(login.time, "time", return_value=NOW + 2):
                        result = helper.poll(session)
                    self.assertEqual(result, {"status": "authorized", **credential})
                    self.assertTrue(response.closed)

    def test_known_unsuccessful_codes_are_states_and_never_credentials(self):
        expected = {"200059541": "pending", "200059548": "scanned",
                    "200059542": "expired", "200059549": "denied",
                    "200059543": "denied", "200059545": "denied",
                    "200059546": "denied", "200059547": "denied"}
        for code, status in expected.items():
            with self.subTest(code=code):
                response = Response(_transport({"code": code, "success": False, "data": None}))
                helper, session, _ = self.start(response)
                with patch.object(login.time, "time", return_value=NOW + 2):
                    result = helper.poll(session)
                self.assertEqual(result["status"], status)
                self.assertNotIn("account", result)
                self.assertNotIn("token", result)
                self.assertTrue(response.closed)

    def test_expired_session_makes_no_poll_request(self):
        helper, session, http = self.start()
        with patch.object(login.time, "time", return_value=NOW + 301):
            self.assertEqual(helper.poll(session)["status"], "expired")
        self.assertEqual(len(http.calls), 1)

    def test_each_qr_session_has_independent_device_and_rsa_secret(self):
        _, first, _ = self.start()
        _, second, _ = self.start()
        for field in ("session_id", "device_id", "secret_key"):
            self.assertNotEqual(first["state"][field], second["state"][field], field)

    def test_success_without_complete_identity_is_rejected_and_closed(self):
        for data in ({}, {"account": "13800138000"}, {"token": "private-token"}):
            with self.subTest(data=data):
                response = Response(_transport({"code": "0000", "success": True, "data": _data(data)}))
                helper, session, _ = self.start(response)
                with patch.object(login.time, "time", return_value=NOW + 2), self.assertRaises(GatewayError) as caught:
                    helper.poll(session)
                self.assertNotIn("private-token", str(caught.exception))
                self.assertTrue(response.closed)

    def test_unrecognized_failure_does_not_authorize_even_with_token_fields(self):
        response = Response(_transport({"code": "private-upstream-failure", "success": False,
                                         "data": {"account": "13800138000", "token": "private-token"}}))
        helper, session, _ = self.start(response)
        with patch.object(login.time, "time", return_value=NOW + 2), self.assertRaises(GatewayError) as caught:
            helper.poll(session)
        self.assertNotIn("private-upstream-failure", str(caught.exception))
        self.assertNotIn("private-token", str(caught.exception))
        self.assertTrue(response.closed)

    def test_timeout_is_sanitized(self):
        helper, session, _ = self.start(requests.Timeout("private-token-in-error"))
        with patch.object(login.time, "time", return_value=NOW + 2), self.assertRaises(GatewayError) as caught:
            helper.poll(session)
        self.assertEqual(caught.exception.code, "upstream_timeout")
        self.assertNotIn("private-token-in-error", str(caught.exception))

    def test_malformed_ciphertext_and_redirect_are_rejected_without_following(self):
        for response, code in ((Response("not-a-valid-ciphertext", raw=True), "invalid_upstream_response"),
                               (Response({}, status=302), "upstream_error")):
            with self.subTest(code=code):
                helper, session, http = self.start(response)
                with patch.object(login.time, "time", return_value=NOW + 2), self.assertRaises(GatewayError) as caught:
                    helper.poll(session)
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(http.calls[-1][2]["allow_redirects"])
                self.assertEqual(len(http.calls), 2)
                self.assertTrue(response.closed)


class MCloudQrProviderBridgeTests(unittest.TestCase):
    def test_authorized_poll_uses_pc_basic_and_validates_identity_and_models(self):
        identity = Response({"success": True, "data": {"userDomainId": "qr-user-domain"}})
        models = Response({"success": True, "data": {"modelList": [{"modelType": "deepseek-flash"}]}})
        http = FakeHttp(identity, models)
        provider = mcloud.MCloudProvider(http=http)
        credential = {"status": "authorized", "account": "13800138000", "token": "private:raw-token"}
        session = {"state": {"private-session": "unchanged"}}
        expected_auth = "Basic " + base64.b64encode(b"pc:13800138000:private:raw-token").decode()
        with patch.object(provider.login, "poll", return_value=credential) as poll, \
                patch.object(provider, "import_credential", wraps=provider.import_credential) as validate:
            result = provider.poll_login(session)
        poll.assert_called_once_with(session)
        validate.assert_called_once_with({"authorization": expected_auth})
        self.assertEqual(result["status"], "authorized")
        self.assertEqual(result["external_id"], "qr-user-domain")
        self.assertEqual(result["credential"], {"authorization": expected_auth,
                                                   "account": "13800138000", "user_id": "qr-user-domain"})
        self.assertEqual([call[1] for call in http.calls],
                         [mcloud.USER_URL, mcloud.ORIGIN + mcloud.CONFIG_PATH + "/get"])
        self.assertTrue(all(call[2]["headers"]["Authorization"] == expected_auth for call in http.calls))
        self.assertEqual(http.calls[1][2]["json"]["userId"], "qr-user-domain")
        self.assertNotIn("token", result)
        self.assertTrue(identity.closed and models.closed)

    def test_pending_skips_validation_and_failed_validation_never_authorizes(self):
        provider = mcloud.MCloudProvider(http=FakeHttp())
        session = {"state": {"private-session": "unchanged"}}
        before = copy.deepcopy(session)
        with patch.object(provider.login, "poll", return_value={"status": "pending"}), \
                patch.object(provider, "import_credential", wraps=provider.import_credential) as validate:
            self.assertEqual(provider.poll_login(session), {"status": "pending"})
            validate.assert_not_called()
        self.assertEqual(provider.http.calls, [])
        failures = ([Response({"success": False, "data": {"userDomainId": "qr-user-domain"}})],
                    [Response({"success": True, "data": {}})],
                    [Response({"success": True, "data": {"userDomainId": "qr-user-domain"}}),
                     Response({"success": False, "data": {"private-token": "private:raw-token"}})])
        for responses in failures:
            with self.subTest(response_count=len(responses)):
                http = FakeHttp(*responses)
                provider = mcloud.MCloudProvider(http=http)
                with patch.object(provider.login, "poll", return_value={
                        "status": "authorized", "account": "13800138000", "token": "private:raw-token"}), \
                        self.assertRaises(GatewayError) as caught:
                    provider.poll_login(session)
                self.assertNotIn("private:raw-token", str(caught.exception))
                self.assertEqual(session, before)
                self.assertEqual(len(http.calls), len(responses))
                self.assertTrue(all(response.closed for response in responses))


if __name__ == "__main__":
    unittest.main()
