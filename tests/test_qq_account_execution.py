"""A queued QQ task keeps the account selected when the user started it."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.qq_tasks import core


def test_account_switch_before_worker_runs_does_not_change_queued_credentials():
    selected = {"cookie": "uin=selected; skey=selected", "sign_enable": True,
                "medal_enable": False, "card_pool_enable": False,
                "moneytree_enable": False}
    client = Mock()
    client.sign_status.return_value = {"signed": True, "continue_days": 1}
    task = core.Task()
    with (patch.object(core, "load_music", return_value=selected) as load,
          patch.object(core.threading, "Thread") as thread,
          patch.object(core, "MusicClient", return_value=client) as music_client,
          patch.object(task, '_run_redpacket_rain', return_value={'state': 'quota_exhausted'}),
          patch.object(task, '_run_luckgod', return_value={'state': 'completed'}),
          patch.object(task, "_run_golden_egg", return_value={
              "state": "already_signed", "changed": False, "verified": True}) as golden_egg,
          patch.object(core, "load_state", return_value={}),
          patch.object(core, "save_state")):
        assert task.start() is True
        queued = thread.call_args.kwargs
        assert task.start() is False
        selected["cookie"] = "uin=new-current; skey=other"
        load.return_value = selected
        queued["target"](*queued["args"])

        music_client.assert_called_once_with("uin=selected; skey=selected")
        golden_egg.assert_called_once_with("uin=selected; skey=selected")
        load.assert_called_once_with()
        assert task.done is True
        assert task.running is False


def test_failed_account_read_does_not_leave_task_marked_running():
    task = core.Task()
    with (patch.object(core, "load_music", side_effect=ValueError("account unavailable")),
          patch.object(core.threading, "Thread") as thread):
        try:
            task.start()
        except ValueError:
            pass
        else:
            raise AssertionError("An unavailable account must prevent starting")
        assert task.running is False
        thread.assert_not_called()
