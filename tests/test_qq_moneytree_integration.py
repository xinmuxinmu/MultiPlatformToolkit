"""QQ task-runner wiring for the separately verified free money-tree sign-in."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import core


def run_moneytree(result, enabled=True):
    config = {**core.DEFAULT_MUSIC, "cookie": "uin=123; qqmusic_key=offline",
              "sign_enable": False, "medal_enable": False, "card_pool_enable": False,
              "moneytree_enable": enabled, "lottery_enable": False,
              "redpack_enable": False, "family_enable": False}
    task = core.Task()
    with (patch.object(core, "load_music", return_value=config),
          patch.object(core, "load_state", return_value={}),
          patch.object(core, "save_state"),
          patch.object(task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}),
          patch.object(task, '_run_luckgod', return_value={'state': 'completed'}),
          patch.object(task, '_run_golden_egg', return_value={
              'state': 'already_signed', 'changed': False, 'verified': True}),
          patch.object(task, "_run_moneytree", return_value=result) as action):
        task._run()
    return task, action


def test_verified_moneytree_claim_is_dispatched_and_counted_once():
    result = {"state": "claimed", "changed": True, "verified": True,
              "readback": {"inventory_delta": 100}}
    task, action = run_moneytree(result)
    action.assert_called_once_with("uin=123; qqmusic_key=offline")
    assert task.summary["moneytree"] == result
    assert task.summary["moneytree"]["verified"] is True
    assert "完成 1" in task.logs[-1]["m"]


def test_unconfirmed_write_is_a_failure_and_never_counted_as_done():
    task, _ = run_moneytree({"state": "unconfirmed", "changed": True,
                             "verified": False})
    assert task.summary["moneytree"]["verified"] is False
    assert "失败 1" in task.logs[-1]["m"]


def test_disabled_moneytree_is_not_dispatched():
    task, action = run_moneytree({"state": "claimed", "changed": True,
                                  "verified": True}, enabled=False)
    action.assert_not_called()
    assert "moneytree" not in task.summary


def test_default_configuration_enables_the_verified_free_signin():
    assert core.DEFAULT_MUSIC["moneytree_enable"] is True


def test_runner_calls_the_verified_protocol_entry_with_the_selected_account():
    client = object()
    expected = {"state": "not_available", "changed": False, "verified": False}
    with patch.object(core, "MusicClient", return_value=client) as make_client, \
            patch("modules.qq_tasks.moneytree_actions.perform_free_sign_in",
                  return_value=expected) as perform:
        result = core.Task()._run_moneytree("uin=123; qqmusic_key=offline")
    make_client.assert_called_once_with("uin=123; qqmusic_key=offline")
    perform.assert_called_once_with(client)
    assert result["state"] == "not_available"
    assert result["verified"] is False
