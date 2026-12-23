"""Official CLI probe boundaries; all network, account writes and CLI calls are fake."""
from collections import deque
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from modules.signin import core, official_probe as probe


SELF_UID = "2000000002"
OTHER_UID = "2000000003"
BLOGGER_UID = "1000000001"
MID = "5378911664866958"
COOKIE = "SUB=offline-probe-cookie"
CONFIG = {
    "cookie": COOKIE, "fans_enable": True, "like_enable": True,
    "fans_blogger_uid": BLOGGER_UID, "fans_fans_uid": SELF_UID,
}


@pytest.fixture(autouse=True)
def no_external_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("official probe tests must not use real external IO or save task state")

    monkeypatch.setattr(core, "request", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(probe.shutil, "which", lambda executable: str(executable))
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: (SELF_UID, "离线账号"))
    monkeypatch.setattr(core, "load_config", lambda: {"weibo": deepcopy(CONFIG)})
    monkeypatch.setattr(core, "save_config", forbidden)
    monkeypatch.setattr(core, "save_liked", forbidden)
    monkeypatch.setattr(core, "mark_daily", forbidden)
    monkeypatch.setattr(core.time, "sleep", lambda seconds: None)


def _doctor(*, uid=SELF_UID, kind="trial_active", end="2999-01-01T00:00:00Z", ready=True):
    return {
        "ready": ready,
        "user": {"id": uid},
        "service_status": {"kind": kind, "trial_end_at": end},
    }


class FakeCli:
    def __init__(self, uid=SELF_UID):
        self.uid = uid
        self.status_calls = []
        self.likes = []
        self.on_like = None
        self.error = None

    def status(self, expected_uid, *, require_trial=False):
        self.status_calls.append((str(expected_uid), require_trial))
        if str(expected_uid) != self.uid:
            raise probe.OfficialProbeError("CLI 账号不一致")
        return _doctor(uid=self.uid)

    def like(self, mid, expected_uid):
        self.likes.append((str(mid), str(expected_uid)))
        if self.on_like:
            self.on_like()
        if self.error:
            raise self.error
        return {"id": str(mid)}


class FakeActions:
    def __init__(self):
        self.posts = [{
            "mid": MID, "mblogid": "OfflinePost1", "author_id": BLOGGER_UID,
            "author": "目标博主", "text": "离线原创帖", "liked": False,
        }]
        self.liked = False
        self.detail_states = deque()
        self.readbacks = []
        self.fetched_uids = []

    def fetch_user_posts(self, uid, **kwargs):
        self.fetched_uids.append(str(uid))
        return deepcopy(self.posts)

    def is_liked(self, mid):
        self.readbacks.append(str(mid))
        return self.detail_states.popleft() if self.detail_states else self.liked

    def like(self, *args, **kwargs):
        raise AssertionError("probe must never submit through the legacy App route")

    refresh_app_like = like
    refresh_web_like = like


@pytest.fixture
def flow(monkeypatch):
    cli = FakeCli()
    actions = FakeActions()
    checks = Mock(return_value=False)
    monkeypatch.setattr(core, "WeiboActions", lambda *args, **kwargs: actions)
    monkeypatch.setattr(core.WeiboSenior, "_fans_blog_complete", checks)
    return cli, actions, checks


def _safe_block(call):
    try:
        result = call()
    except (probe.OfficialProbeError, core.SignError):
        return
    assert result.get("submitted_actions", 0) == 0
    assert result.get("state") != "counted"


def test_completed_today_never_consumes_an_invoke(flow):
    cli, actions, checks = flow
    checks.return_value = True
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert result["state"] == "already_complete"
    assert result["submitted_actions"] == 0
    assert cli.likes == []
    assert actions.fetched_uids == []


def test_default_probe_checks_readiness_without_submitting(flow):
    cli, actions, checks = flow
    result = probe.probe_current_account(cli)
    assert result["state"] == "ready_to_test"
    assert result["submitted_actions"] == 0
    assert cli.likes == []


@pytest.mark.parametrize("identity", [None, "", OTHER_UID])
def test_web_identity_must_match_config_before_writing(flow, monkeypatch, identity):
    cli, actions, checks = flow
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: (identity, "离线账号"))
    _safe_block(lambda: probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG)))
    assert cli.likes == []
    assert actions.fetched_uids == []


def test_cli_identity_mismatch_never_writes(flow):
    cli, actions, checks = flow
    cli.uid = OTHER_UID
    _safe_block(lambda: probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG)))
    assert cli.likes == []


@pytest.mark.parametrize("author", ["", OTHER_UID, None])
def test_unknown_or_other_author_is_not_a_candidate(flow, author):
    cli, actions, checks = flow
    actions.posts[0]["author_id"] = author
    _safe_block(lambda: probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG)))
    assert cli.likes == []
    assert actions.readbacks == []


@pytest.mark.parametrize("state", [True, None])
def test_already_liked_or_unknown_detail_never_submits(flow, state):
    cli, actions, checks = flow
    actions.liked = state
    _safe_block(lambda: probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG)))
    assert cli.likes == []


def test_like_that_changes_between_selection_and_submit_is_not_reacted_again(flow):
    cli, actions, checks = flow
    actions.detail_states.extend([False, True])
    _safe_block(lambda: probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG)))
    assert cli.likes == []


def test_task_completed_during_selection_prevents_submission(flow):
    cli, actions, checks = flow
    checks.side_effect = [False, True]
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert result["state"] == "already_complete"
    assert result["submitted_actions"] == 0
    assert cli.likes == []


def test_account_changed_before_submission_is_blocked(flow, monkeypatch):
    cli, actions, checks = flow
    identities = iter([(SELF_UID, "离线账号"), (OTHER_UID, "另一个账号")])
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: next(identities))
    _safe_block(lambda: probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG)))
    assert cli.likes == []


@pytest.mark.parametrize("task_completed", [False, True])
def test_task_readback_controls_counted_state_after_confirmed_like(flow, task_completed):
    cli, actions, checks = flow
    cli.on_like = lambda: setattr(actions, "liked", True)
    checks.side_effect = [False, False, task_completed]
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert cli.likes == [(MID, SELF_UID)]
    assert result["submitted_actions"] == 1
    assert result["request_acknowledged"] is True
    assert result["post_liked"] is True
    assert result["task_completed"] is task_completed
    assert result["state"] == ("counted" if task_completed else "not_counted")
    assert checks.call_args.kwargs["attempts"] == 4


def test_acknowledgement_without_confirmed_liked_state_never_counts(flow):
    cli, actions, checks = flow
    checks.side_effect = [False, False, True]
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert cli.likes == [(MID, SELF_UID)]
    assert result["request_acknowledged"] is True
    assert result["post_liked"] is False
    assert result["state"] != "counted"


def test_submit_error_is_not_retried_even_if_post_became_liked(flow):
    cli, actions, checks = flow
    cli.on_like = lambda: setattr(actions, "liked", True)
    cli.error = probe.OfficialProbeError("离线请求响应丢失")
    cli.error.submission_attempted = True
    checks.side_effect = [False, False, False]
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert cli.likes == [(MID, SELF_UID)]
    assert result["submitted_actions"] == 1
    assert result["request_acknowledged"] is False
    assert result["post_liked"] is True
    assert result["state"] == "inconclusive"


def test_like_preflight_error_does_not_claim_a_submitted_action(flow):
    cli, actions, checks = flow
    cli.error = probe.OfficialProbeError("提交前免费体验额度已耗尽")
    checks.side_effect = [False, False, False]
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert len(cli.likes) == 1
    assert result["submitted_actions"] == 0
    assert result["request_acknowledged"] is False
    assert result["state"] == "inconclusive"


def test_crossing_local_day_does_not_attribute_next_days_progress(flow, monkeypatch):
    cli, actions, checks = flow
    original_strftime = core.time.strftime
    day = {"value": "2026-12-23"}

    def controlled_strftime(fmt, *args):
        return day["value"] if fmt == "%Y-%m-%d" else original_strftime(fmt, *args)

    def submitted():
        actions.liked = True
        day["value"] = "2026-12-24"

    monkeypatch.setattr(core.time, "strftime", controlled_strftime)
    cli.on_like = submitted
    checks.side_effect = [False, False, True]
    result = probe.probe_current_account(cli, submit=True, cfg=deepcopy(CONFIG))
    assert len(cli.likes) == 1
    assert result["state"] == "inconclusive"


@pytest.fixture
def cli_entry(tmp_path):
    entry = tmp_path / "official-cli.js"
    entry.write_text("// Offline test placeholder, never executed.\n", encoding="utf-8")
    return entry


def test_cli_status_rejects_wrong_account(cli_entry, monkeypatch):
    cli = probe.OfficialCli(entry=cli_entry)
    monkeypatch.setattr(cli, "_run", lambda *args: _doctor(uid=OTHER_UID))
    with pytest.raises(probe.OfficialProbeError):
        cli.status(SELF_UID)


@pytest.mark.parametrize(("kind", "end", "ready"), [
    ("none", "2999-01-01T00:00:00Z", True),
    ("formal_active", "2999-01-01T00:00:00Z", True),
    ("trial_active", "2000-01-01T00:00:00Z", True),
    ("trial_active", "not-a-date", True),
    ("trial_active", "", True),
    ("trial_active", "2999-01-01T00:00:00Z", False),
])
def test_write_status_requires_current_active_trial(cli_entry, monkeypatch, kind, end, ready):
    cli = probe.OfficialCli(entry=cli_entry)
    calls = []

    def run(*args):
        calls.append(args)
        if args[0] == "doctor":
            return _doctor(kind=kind, end=end, ready=ready)
        return {"commands": [{"group": "attitudes", "action": "create", "access": "allowed"}]}

    monkeypatch.setattr(cli, "_run", run)
    with pytest.raises(probe.OfficialProbeError):
        cli.like(MID, SELF_UID)
    assert all(args[:2] != ("attitudes", "create") for args in calls)


@pytest.mark.parametrize("access", ["denied", None])
def test_missing_like_permission_prevents_write(cli_entry, monkeypatch, access):
    cli = probe.OfficialCli(entry=cli_entry)
    calls = []

    def run(*args):
        calls.append(args)
        if args[0] == "doctor":
            return _doctor()
        return {"service_status": "trial_active", "commands": [{
            "group": "attitudes", "action": "create", "access": access,
            "trial_enabled": True}]}

    monkeypatch.setattr(cli, "_run", run)
    with pytest.raises(probe.OfficialProbeError):
        cli.like(MID, SELF_UID)
    assert all(args[:2] != ("attitudes", "create") for args in calls)


def test_active_trial_like_checks_permission_then_invokes_once(cli_entry, monkeypatch):
    cli = probe.OfficialCli(entry=cli_entry)
    calls = []

    def run(*args):
        calls.append(args)
        if args[0] == "doctor":
            return _doctor()
        if args[0] == "commands":
            return {"service_status": "trial_active", "commands": [{
                "group": "attitudes", "action": "create", "access": "allowed",
                "trial_enabled": True}]}
        return {"id": MID}

    monkeypatch.setattr(cli, "_run", run)
    assert cli.like(MID, SELF_UID) == {"id": MID}
    writes = [args for args in calls if args[:2] == ("attitudes", "create")]
    assert len(writes) == 1
    assert writes[0][writes[0].index("--id") + 1] == MID
    assert calls[0][0] == "doctor"
    assert calls[1][:2] == ("commands", "list")


@pytest.mark.parametrize(("catalog_service", "trial_enabled"), [
    ("formal_active", True), ("trial_active", False), ("trial_active", None),
])
def test_available_catalog_must_confirm_trial_permission(
        cli_entry, monkeypatch, catalog_service, trial_enabled):
    cli = probe.OfficialCli(entry=cli_entry)
    calls = []

    def run(*args):
        calls.append(args)
        if args[0] == "doctor":
            return _doctor()
        return {"service_status": catalog_service, "commands": [{
            "group": "attitudes", "action": "create", "access": "allowed",
            "trial_enabled": trial_enabled}]}

    monkeypatch.setattr(cli, "_run", run)
    with pytest.raises(probe.OfficialProbeError):
        cli.like(MID, SELF_UID)
    assert all(args[:2] != ("attitudes", "create") for args in calls)


def test_cli_error_does_not_echo_private_stdout_or_stderr(cli_entry, monkeypatch):
    secret = "private-cli-response-marker"
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 1, stdout=secret, stderr=secret))
    cli = probe.OfficialCli(entry=cli_entry)
    with pytest.raises(probe.OfficialProbeError) as error:
        cli._run("doctor")
    assert secret not in str(error.value)


def test_cli_timeout_does_not_echo_private_output(cli_entry, monkeypatch):
    secret = "private-timeout-response-marker"

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 45, output=secret, stderr=secret)

    monkeypatch.setattr(subprocess, "run", timeout)
    cli = probe.OfficialCli(entry=cli_entry)
    with pytest.raises(probe.OfficialProbeError) as error:
        cli._run("doctor")
    assert secret not in str(error.value)


@pytest.mark.parametrize("payload", ["not-json-private-marker", "[]", "null"])
def test_cli_invalid_output_is_rejected_without_dumping_it(cli_entry, monkeypatch, payload):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 0, stdout=payload, stderr=""))
    with pytest.raises(probe.OfficialProbeError) as error:
        probe.OfficialCli(entry=cli_entry)._run("doctor")
    if "private-marker" in payload:
        assert payload not in str(error.value)


def test_cli_uses_argv_without_a_shell(cli_entry, monkeypatch):
    invoked = []

    def run(argv, **kwargs):
        invoked.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(_doctor()), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    probe.OfficialCli(entry=cli_entry)._run("doctor")
    argv, options = invoked[0]
    assert isinstance(argv, (list, tuple))
    assert str(cli_entry) in [str(arg) for arg in argv]
    assert options.get("shell", False) is False


def test_command_line_report_hides_core_network_error_details(monkeypatch, capsys):
    private_marker = "private-core-response-marker"

    def failed_probe(*args, **kwargs):
        raise core.SignError(private_marker)

    monkeypatch.setattr(probe, "probe_current_account", failed_probe)
    assert probe.main([]) == 1
    report = capsys.readouterr().out
    assert private_marker not in report
    assert json.loads(report)["state"] == "blocked"
