"""Offline account resolution for the independent native circle session."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modules.douyin_fans.credentials import load_circle_session, resolve_circle_binding


ACCOUNT = "native-account"
UID = "123456"
SECRET = "offline-circle-secret-never-log"


def metadata():
    return {
        "verified": True, "identity_match": True, "account_id": ACCOUNT, "uid": UID,
        "cookies": [{"name": "sessionid", "value": SECRET,
                     "domain": ".fandom.starplaylet.com", "path": "/", "expires": 2000}],
        "headers": {"User-Agent": "Offline circle client", "Cookie": "ignored"},
        "common_params": {"aid": 1128, "device_id": "ignored"},
    }


def accounts():
    return [{"id": "unrelated-active", "uid": "999999"},
            {"id": ACCOUNT, "uid": UID}]


class CircleBindingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "native.json"

    def resolve(self, data=None, *, index=None, raw=None):
        self.path.write_text(json.dumps(metadata() if data is None else data)
                             if raw is None else raw, encoding="utf-8")
        with patch("modules.douyin_fans.credentials.time.time", return_value=1000):
            return resolve_circle_binding(str(self.path), accounts() if index is None else index)

    def test_resolves_exact_bound_account_instead_of_first_account(self):
        out = self.resolve()
        self.assertEqual(out["account_id"], ACCOUNT)
        self.assertEqual(out["uid"], UID)
        self.assertRegex(out["scope"], r"^[0-9a-f]{64}$")
        with patch("modules.douyin_fans.credentials.time.time", return_value=1000):
            expected = load_circle_session(str(self.path), account_id=ACCOUNT, expected_uid=UID)
        self.assertEqual(out["session"], expected)

    def test_flags_must_be_boolean_true(self):
        for field in ("verified", "identity_match"):
            for value in (False, None, 1, "true"):
                with self.subTest(field=field, value=value):
                    data = metadata()
                    data[field] = value
                    self.assertIsNone(self.resolve(data))

    def test_account_id_and_uid_must_match_same_index_entry(self):
        for index in ([], [{"id": ACCOUNT, "uid": "999999"}],
                      [{"id": "different", "uid": UID}],
                      [{"id": ACCOUNT, "uid": "999999"}, {"id": "different", "uid": UID}],
                      [{"id": ACCOUNT}], [{"id": ACCOUNT, "uid": int(UID)}]):
            with self.subTest(index=index):
                self.assertIsNone(self.resolve(index=index))

    def test_duplicate_account_entries_fail_closed(self):
        for other_uid in (UID, "999999"):
            self.assertIsNone(self.resolve(index=[{"id": ACCOUNT, "uid": UID},
                                                  {"id": ACCOUNT, "uid": other_uid}]))

    def test_unrelated_malformed_index_entries_cannot_supply_a_binding(self):
        self.assertIsNone(self.resolve(index=[None, [], {}, "active"]))
        self.assertIsNotNone(self.resolve(index=[None, [], {}, {"id": ACCOUNT, "uid": UID}]))
        with patch("modules.douyin_fans.credentials.Path") as source:
            for index in (None, {}, "active", 1):
                self.assertIsNone(resolve_circle_binding("offline.json", index))
            source.assert_not_called()

    def test_empty_or_malformed_identity_is_rejected(self):
        for field, values in (("account_id", ("", None, True, 1, "bad/path", "a" * 65)),
                              ("uid", ("", None, False, "not-numeric", "1" * 33))):
            for value in values:
                with self.subTest(field=field, value=value):
                    data = metadata()
                    data[field] = value
                    self.assertIsNone(self.resolve(data))

    def test_numeric_metadata_uid_matches_string_index_uid(self):
        data = metadata()
        data["uid"] = int(UID)
        self.assertEqual(self.resolve(data)["uid"], UID)

    def test_expired_or_foreign_domain_cookies_cannot_create_binding(self):
        for domain in ("douyin.com", "qishui.com", "webcast.amemv.com",
                       "starplaylet.com", "evil.fandom.starplaylet.com"):
            data = metadata()
            data["cookies"][0]["domain"] = domain
            self.assertIsNone(self.resolve(data))
        for value in (999, 1000, None, "2000", False):
            data = metadata()
            data["cookies"][0]["expires"] = value
            self.assertIsNone(self.resolve(data))

    def test_scope_changes_for_bound_identity_or_filtered_session(self):
        original = self.resolve()["scope"]
        for change in ("cookie", "header", "parameter", "identity"):
            data = metadata()
            index = accounts()
            if change == "cookie":
                data["cookies"][0]["value"] = "new-offline-cookie"
            elif change == "header":
                data["headers"]["User-Agent"] = "New offline client"
            elif change == "parameter":
                data["common_params"]["aid"] = 999
            else:
                data["uid"] = "654321"
                index[1]["uid"] = "654321"
            with self.subTest(change=change):
                self.assertNotEqual(self.resolve(data, index=index)["scope"], original)

    def test_scope_ignores_unrelated_metadata_and_filtered_secrets(self):
        original = self.resolve()["scope"]
        data = metadata()
        data["unrelated"] = "irrelevant"
        data["headers"]["Cookie"] = "other-filtered-cookie"
        data["common_params"]["device_id"] = "other-filtered-device"
        self.assertEqual(self.resolve(data)["scope"], original)

    def test_single_read_cannot_mix_metadata_and_credentials_from_replaced_file(self):
        first = metadata()
        replacement = copy.deepcopy(first)
        replacement["account_id"] = "replacement-account"
        replacement["cookies"][0]["value"] = "replacement-secret"
        stream = io.BytesIO(json.dumps(first).encode())
        with (patch("modules.douyin_fans.credentials.Path") as source,
              patch("modules.douyin_fans.credentials.time.time", return_value=1000)):
            file = source.return_value
            file.stat.return_value = SimpleNamespace(st_size=100)
            file.open.return_value.__enter__.return_value = stream
            file.read_text.return_value = json.dumps(replacement)
            out = resolve_circle_binding("offline.json", accounts())
            file.open.assert_called_once_with("rb")
            file.read_text.assert_not_called()
        self.assertEqual(out["account_id"], ACCOUNT)
        self.assertEqual(out["session"]["cookies"][0]["value"], SECRET)

    def test_oversize_before_and_during_read_are_bounded(self):
        with patch("modules.douyin_fans.credentials.Path") as source:
            file = source.return_value
            file.stat.return_value = SimpleNamespace(st_size=1_048_577)
            self.assertIsNone(resolve_circle_binding("offline.json", accounts()))
            file.open.assert_not_called()
            file.stat.return_value = SimpleNamespace(st_size=100)
            stream = file.open.return_value.__enter__.return_value
            stream.read.return_value = b" " * 1_048_577
            self.assertIsNone(resolve_circle_binding("offline.json", accounts()))
            stream.read.assert_called_once_with(1_048_577)

    def test_empty_or_invalid_path_is_rejected_without_file_access(self):
        with patch("modules.douyin_fans.credentials.Path") as source:
            for path in (None, "", Path("offline.json"), "bad\x00path", "a" * 4097):
                self.assertIsNone(resolve_circle_binding(path, accounts()))
            source.assert_not_called()

    def test_bad_json_wrong_root_and_io_errors_never_print(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for raw in ("{" + SECRET, "[]", "null", "1"):
                self.assertIsNone(self.resolve(raw=raw))
            for at in ("stat", "open"):
                with patch("modules.douyin_fans.credentials.Path") as source:
                    source.return_value.stat.return_value = SimpleNamespace(st_size=100)
                    getattr(source.return_value, at).side_effect = OSError(SECRET)
                    self.assertIsNone(resolve_circle_binding("offline.json", accounts()))
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
