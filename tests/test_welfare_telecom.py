"""电信 AI奇遇导入、只读边界和写入核验的离线回归。"""
import json
import copy
from concurrent.futures import ThreadPoolExecutor
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.welfare import telecom as tc

PHONE = "13800138000"
ISSUE = {"startTime": "2020-01-01T00:00:00+08:00", "endTime": "2099-01-01T00:00:00+08:00", "issueName": "本期"}


@pytest.fixture(autouse=True)
def offline():
    with patch.object(requests.Session, "post", side_effect=AssertionError("network forbidden")), patch.object(tc, "_save_store"):
        yield


def activity(config=None, store=None):
    client = MagicMock()
    client.phone = PHONE
    client.score.return_value = {"total": 100, "remaining": 100}
    client.activity.return_value = ISSUE
    client.records.return_value = []
    client.quota.return_value = 2
    return tc.Activity(client, {**tc.DEFAULTS, **(config or {})}, {} if store is None else store, MagicMock())


def test_defaults_never_generate_or_spend_points():
    assert tc.DEFAULTS["make_enable"] is False
    assert tc.DEFAULTS["redeem_enable"] is False
    assert tc.DEFAULTS["draw_enable"] is False
    assert tc.DEFAULTS["session_renew_enable"] is True
    assert all(f.get("secret") for f in tc.FIELDS if f["key"] in {"accounts", "sessions"})


def test_account_merge_and_session_import_keep_one_identity():
    cfg = {"accounts": PHONE + "#password#0123456789abcdef&13900139000#other",
           "sessions": json.dumps([{"phone": PHONE, "token": "saved-token", "cookie": "imusic=x"}])}
    rows = tc.parse_accounts(cfg)
    assert len(rows) == 2
    assert rows[0] == {"phone": PHONE, "password": "password", "android_id": "0123456789abcdef",
                       "token": "saved-token", "cookie": "imusic=x"}


@pytest.mark.parametrize("cfg", [{"accounts": "bad#password"}, {"accounts": PHONE + "#password#madeup"},
                                    {"sessions": "{bad"}, {"sessions": "{}"}, {"sessions": '[{"token":"x"}]'}])
def test_invalid_import_is_rejected_without_network(cfg):
    with pytest.raises(tc.TelecomError):
        tc.parse_accounts(cfg)


def test_login_mismatched_account_clears_session_and_never_retries_password():
    client = tc.Client({"phone": PHONE, "token": "private-token"}, tc.DEFAULTS, {})
    try:
        with patch.object(client, "post", return_value={"returnCode": "0000", "token": "new-token", "mobile": "13900139000"}), patch.object(tc, "telecom_login") as login:
            with pytest.raises(tc.TelecomError, match="不一致"):
                client.login()
        assert client.token == ""
        login.assert_not_called()
    finally:
        client.close()


def test_disabled_renewal_does_not_use_password():
    client = tc.Client({"phone": PHONE, "password": "private"}, {"session_renew_enable": False}, {})
    try:
        with patch.object(client, "post", return_value={"returnCode": "0007"}), patch.object(tc, "telecom_login") as login:
            with pytest.raises(tc.TelecomError, match="已关闭"):
                client.login()
        login.assert_not_called()
    finally:
        client.close()


def test_ticket_renewal_verifies_identity_and_persists_session():
    store = {}
    client = tc.Client({"phone": PHONE, "password": "private"}, tc.DEFAULTS, store)
    try:
        replies = [{"returnCode": "0007"}, {"returnCode": "0000", "mobile": PHONE, "token": "valid-token"}]
        with patch.object(client, "post", side_effect=replies) as post, patch.object(tc, "telecom_login", return_value="valid-ticket"):
            client.login()
        assert client.verified
        assert post.call_args_list[1].args[1]["ticket"] == "valid-ticket"
        assert store["session"]["token"] == "valid-token"
    finally:
        client.close()


def test_status_only_queries_activity_score_and_quota():
    client = MagicMock()
    client.score.return_value = {"remaining": 20, "total": 20}
    client.activity.return_value = ISSUE
    client.quota.return_value = 1
    with patch.object(tc, "_read_store", return_value={}), patch.object(tc, "Client", return_value=client), patch.object(tc.Activity, "run", side_effect=AssertionError("write path forbidden")):
        result = tc.status({"accounts": PHONE + "#private", "make_enable": True, "redeem_enable": True, "draw_enable": True}, lambda _: None)
    assert result["accounts"][0]["phone"] == "138****8000"
    client.activity.assert_called_once_with("getOperationCurrentIssueInfo")
    client.post.assert_not_called()
    client.close.assert_called_once()


def test_claim_requires_same_award_status_in_independent_read():
    a = activity()
    pending = {"awardIndex": "16320105", "awardId": "award-1", "status": "0"}
    claimed = {**pending, "status": "1"}
    a.client.records.side_effect = [[pending], [claimed]]
    a.claim()
    assert a.completed["bill_claimed"] == 1
    assert "pending" not in a.store
    a.client.activity.assert_called_once_with("extractPhoneBill", awardId="award-1")


def test_claim_success_response_without_readback_is_unconfirmed():
    a = activity()
    row = {"awardIndex": "16320105", "awardId": "award-1", "status": "0"}
    a.client.records.return_value = [row]
    a.claim()
    assert a.completed["bill_claimed"] == 0
    assert a.store["pending"]["award_id"] == "award-1"
    assert a.pending
    assert a.client.activity.call_count == 1


def test_timeout_with_changed_award_is_confirmed_without_replay():
    a = activity()
    row = {"awardIndex": "16320105", "awardId": "award-1", "status": "0"}
    a.client.records.side_effect = [[row], [{**row, "status": "1"}]]
    a.client.activity.side_effect = tc.TelecomError("超时")
    a.claim()
    assert a.completed["bill_claimed"] == 1
    assert a.client.activity.call_count == 1
    assert "pending" not in a.store


def test_pending_write_survives_next_run_and_prevents_replay():
    store = {"pending": {"kind": "claim", "award_id": "award-1"}}
    a = activity(store=store)
    a.client.records.return_value = [{"awardId": "award-1", "status": "0"}]
    result = a.run()
    assert result["ok"] is False
    assert result["bill_claimed"] == 0
    a.client.activity.assert_called_once_with("getOperationCurrentIssueInfo")
    assert store["pending"]["award_id"] == "award-1"


def test_reconcile_does_not_accept_another_award_or_cancelled_status():
    a = activity(store={"pending": {"kind": "claim", "award_id": "one"}})
    a.client.records.return_value = [{"awardId": "two", "status": "1"}, {"awardId": "one", "status": "2"}]
    assert a.reconcile() is False
    assert a.store["pending"]


def test_reconcile_read_failure_keeps_guard_and_returns_pending():
    a = activity(store={"pending": {"kind": "claim", "award_id": "one"}})
    a.client.records.side_effect = tc.TelecomError("查询失败")
    assert a.reconcile() is False
    assert a.store["pending"]["award_id"] == "one"
    assert "回读失败" in a.pending[0]


def test_no_quota_or_unverified_silent_output_never_generates():
    a = activity({"make_enable": True})
    a.make(ISSUE)
    a.client.post.assert_not_called()
    a.client.api.assert_not_called()
    assert "静音" in a.pending[0]


def test_points_switches_do_not_spend_without_live_cost_and_free_source():
    a = activity({"redeem_enable": True, "draw_enable": True})
    a.client.score.return_value = {"remaining": 10000, "total": 10000}
    a.spend()
    a.client.activity.assert_not_called()
    assert len(a.pending) == 2
    assert all("免费来源" in p for p in a.pending)


def test_default_run_reports_only_confirmed_counts_and_preserves_last_balance():
    a = activity()
    a.client.score.side_effect = [{"total": 200, "remaining": 80}, tc.TelecomError("网络中断")]
    result = a.run()
    assert result["ok"] is False
    assert result["points"] == {"total": 200, "remaining": 80}
    assert result["makes"] == result["draws"] == result["redeemed"] == 0
    assert "最终积分回读失败" in result["pending"][0]


def test_logs_and_public_result_do_not_contain_phone_password_or_session():
    logs = []
    with patch.object(tc, "_run_account", side_effect=RuntimeError(PHONE + "#private-password secret-token")):
        result = tc.run({"accounts": PHONE + "#private-password"}, logs.append)
    text = json.dumps({"logs": logs, "result": result}, ensure_ascii=False)
    assert PHONE not in text
    assert "private-password" not in text
    assert "secret-token" not in text


def test_outside_server_activity_period_never_writes():
    a = activity({"claim_enable": True, "make_enable": True})
    a.client.activity.return_value = {"startTime": "2001-01-01", "endTime": "2001-01-02"}
    result = a.run()
    assert result["ok"] is True
    assert "不在活动期" in result["summary"]
    a.client.records.assert_not_called()
    a.client.post.assert_not_called()


@pytest.mark.parametrize("response", [{}, {"message": "private-token"}, {"code": None},
                                    {"code": True}, {"code": "timeout"}, {"code": 0}])
def test_unknown_write_response_keeps_pending_guard(response):
    a = activity()
    guard = {"kind": "claim", "award_id": "award-1"}
    a.client.records.return_value = [{"awardId": "award-1", "status": "0"}]
    assert a.mutate(guard, lambda: tc.checked(response, "extractPhoneBill"), "bill_claimed") is False
    assert a.store["pending"] == guard
    assert a.completed["bill_claimed"] == 0
    assert a.reconcile() is False
    assert "private-token" not in json.dumps({"pending": a.pending, "errors": a.errors})


def test_explicit_business_rejection_can_release_guard_after_readback():
    a = activity()
    guard = {"kind": "claim", "award_id": "award-1"}
    a.client.records.return_value = [{"awardId": "award-1", "status": "0"}]
    assert a.mutate(guard, lambda: tc.checked({"code": "1001"}, "extractPhoneBill"), "bill_claimed") is False
    assert "pending" not in a.store
    assert a.completed["bill_claimed"] == 0
    assert "1001" in a.errors[0]


def test_unchanged_import_uses_rotated_cache_and_records_legacy_source():
    imported = {"phone": PHONE, "token": "old-token", "ticket": "old-ticket", "cookie": "imusic=old"}
    store = {"session": {"token": "new-token", "ticket": "new-ticket", "cookie": {"imusic": "new"}},
             "pending": {"kind": "claim", "award_id": "award-1"}}
    client = tc.Client(imported, tc.DEFAULTS, store)
    try:
        assert client.token == "new-token"
        assert client.ticket == "new-ticket"
        assert client.session.cookies.get("imusic") == "new"
        with patch.object(client, "post", return_value={"returnCode": "0000", "token": "rotated-token", "mobile": PHONE}):
            client.login()
        assert store["session"]["import_fingerprint"]
        assert store["pending"]["award_id"] == "award-1"
    finally:
        client.close()
    second = tc.Client(imported, tc.DEFAULTS, store)
    try:
        assert second.token == "rotated-token"
        assert second.ticket == "new-ticket"
        assert second.session.cookies.get("imusic") == "new"
    finally:
        second.close()


def test_changed_import_replaces_source_without_mixing_stale_credentials():
    old = {"phone": PHONE, "ticket": "old-import"}
    store = {}
    initial = tc.Client(old, tc.DEFAULTS, store)
    try:
        initial.verified = True
        initial.token = "cached-token"
        initial.session.cookies.set("imusic", "cached-cookie", domain="ai.imusic.cn", path="/")
        initial._save_session()
        previous_fingerprint = store["session"]["import_fingerprint"]
    finally:
        initial.close()
    client = tc.Client({"phone": PHONE, "token": "replacement-token"}, tc.DEFAULTS, store)
    try:
        assert client.token == "replacement-token"
        assert client.ticket == ""
        assert not list(client.session.cookies)
        with patch.object(client, "post", return_value={"returnCode": "0000", "token": "verified-replacement", "mobile": PHONE}):
            client.login()
        assert store["session"]["import_fingerprint"] != previous_fingerprint
    finally:
        client.close()


def test_invalid_legacy_cache_can_fall_back_to_new_import_without_password():
    client = tc.Client({"phone": PHONE, "ticket": "imported-ticket"}, tc.DEFAULTS,
                       {"session": {"token": "stale-token", "ticket": "stale-ticket"}})
    try:
        with patch.object(client, "post", side_effect=[{"returnCode": "0007"},
                {"returnCode": "0000", "token": "valid-token", "mobile": PHONE}]) as post, \
                patch.object(tc, "telecom_login") as login:
            client.login()
        assert post.call_args_list[0].args[1]["ticket"] == "stale-ticket"
        assert post.call_args_list[1].args[1]["ticket"] == "imported-ticket"
        login.assert_not_called()
    finally:
        client.close()


def test_same_account_status_waits_for_task_store_cycle_and_preserves_guard():
    assert tc._account_lock(PHONE) is tc._account_lock(PHONE)
    assert tc._account_lock(PHONE) is not tc._account_lock("13900139000")
    lock = threading.RLock()
    second_attempt, task_saved, continue_task = (threading.Event() for _ in range(3))
    attempts = []
    persisted = {}
    reads = []

    class ObservedLock:
        def __enter__(self):
            attempts.append(True)
            if len(attempts) == 2:
                second_attempt.set()
            lock.acquire()
        def __exit__(self, *args):
            lock.release()

    def read_store(_phone):
        reads.append(copy.deepcopy(persisted))
        return copy.deepcopy(persisted)

    def save_store(_phone, data):
        persisted.clear()
        persisted.update(copy.deepcopy(data))

    class FakeClient:
        def __init__(self, account, config, store):
            self.phone, self.store = account["phone"], store
            self.readonly = config.get("readonly", False)
        def login(self):
            if self.readonly:
                self.store["session"] = {"token": "rotated-token"}
                save_store(self.phone, self.store)
        def score(self):
            return {"remaining": 100, "total": 100}
        def activity(self, *args):
            return ISSUE
        def quota(self):
            return 1
        def close(self):
            pass

    class FakeActivity:
        def __init__(self, client, config, store, log):
            self.client, self.store = client, store
        def run(self):
            self.store["pending"] = {"kind": "claim", "award_id": "award-1"}
            save_store(self.client.phone, self.store)
            task_saved.set()
            assert continue_task.wait(5)
            return {"ok": False, "summary": "待确认"}

    with patch.object(tc, "_account_lock", return_value=ObservedLock()), \
            patch.object(tc, "_read_store", side_effect=read_store), \
            patch.object(tc, "_save_store", side_effect=save_store), \
            patch.object(tc, "Client", FakeClient), patch.object(tc, "Activity", FakeActivity), \
            ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(tc._run_account, {"phone": PHONE}, {}, lambda _: None)
        try:
            assert task_saved.wait(3)
            second = pool.submit(tc._run_account, {"phone": PHONE}, {"readonly": True}, lambda _: None, True)
            assert second_attempt.wait(3)
            assert len(reads) == 1
        finally:
            continue_task.set()
        first.result(timeout=3)
        second.result(timeout=3)
    assert reads[1]["pending"]["award_id"] == "award-1"
    assert persisted["pending"]["award_id"] == "award-1"
    assert persisted["session"]["token"] == "rotated-token"
