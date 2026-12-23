import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.account_center import cookies as cookie_accounts
from modules.signin import core


@pytest.fixture
def account_paths(tmp_path, monkeypatch):
    config_path = tmp_path / "signin.json"
    store_path = tmp_path / "accounts.json"
    monkeypatch.setattr(core, "CONFIG_PATH", config_path)
    monkeypatch.setattr(cookie_accounts, "STORE_PATH", store_path)
    return config_path, store_path


def test_legacy_cookies_migrate_and_selected_accounts_feed_task_config(account_paths):
    config_path, _ = account_paths
    legacy = copy.deepcopy(core.DEFAULT_CONFIG)
    legacy["weibo"].update(
        cookie="SUB=weibo-old", mtask_cookie="SUB=weibo-daily-old",
        like_enable=False)
    legacy["pojie"]["cookie"] = "auth=pojie-old"
    legacy["tieba"]["cookie"] = "BDUSS=tieba-old"
    config_path.write_text(json.dumps(legacy), encoding="utf-8")

    migrated = core.load_config()
    assert migrated["weibo"]["cookie"] == "SUB=weibo-old"
    assert migrated["weibo"]["mtask_cookie"] == "SUB=weibo-daily-old"
    assert migrated["weibo"]["like_enable"] is False
    assert migrated["pojie"]["cookie"] == "auth=pojie-old"
    assert migrated["tieba"]["cookie"] == "BDUSS=tieba-old"
    assert cookie_accounts.list_accounts("signin_weibo")["accounts"][0]["source"] == "legacy"

    weibo = cookie_accounts.create_account("signin_weibo", "备用微博", {
        "cookie": "SUB=weibo-new", "mtask_cookie": "SUB=weibo-daily-new"})
    pojie = cookie_accounts.create_account("signin_pojie", "备用论坛", {"cookie": "auth=pojie-new"})
    tieba = cookie_accounts.create_account("signin_tieba", "备用贴吧", {"cookie": "BDUSS=tieba-new"})
    cookie_accounts.activate_account("signin_weibo", weibo["id"])
    cookie_accounts.activate_account("signin_pojie", pojie["id"])
    cookie_accounts.activate_account("signin_tieba", tieba["id"])

    selected = core.load_config()
    assert selected["weibo"]["cookie"] == "SUB=weibo-new"
    assert selected["weibo"]["mtask_cookie"] == "SUB=weibo-daily-new"
    assert selected["pojie"]["cookie"] == "auth=pojie-new"
    assert selected["tieba"]["cookie"] == "BDUSS=tieba-new"
    assert selected["weibo"]["like_enable"] is False


def test_save_config_mirrors_credentials_to_active_account_and_legacy_file(account_paths):
    config_path, _ = account_paths
    account = cookie_accounts.create_account("signin_weibo", "本人", {"cookie": "old"})
    cfg = copy.deepcopy(core.DEFAULT_CONFIG)
    cfg["weibo"].update(cookie="SUB=edited", mtask_cookie="SUB=mtask", like_enable=False)

    core.save_config(cfg)

    assert cookie_accounts.active_account_id("signin_weibo") == account["id"]
    assert cookie_accounts.get_credentials("signin_weibo") == {
        "cookie": "SUB=edited", "mtask_cookie": "SUB=mtask"}
    saved_legacy = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved_legacy["weibo"]["cookie"] == "SUB=edited"
    assert saved_legacy["weibo"]["like_enable"] is False


def test_weibo_qr_login_upserts_by_uid_and_activates_the_logged_in_account(account_paths, monkeypatch):
    config_path, _ = account_paths
    legacy = copy.deepcopy(core.DEFAULT_CONFIG)
    legacy["weibo"].update(cookie="SUB=old-user", mtask_cookie="SUB=daily-old-user")
    config_path.write_text(json.dumps(legacy), encoding="utf-8")
    monkeypatch.setattr(core, "request", lambda *args, **kwargs: (200, {}, '{"data":{}}'))
    identity = {"uid": "101", "name": "Alice"}
    monkeypatch.setattr(core, "current_weibo_user", lambda cookie: (identity["uid"], identity["name"]))

    assert core.QR._save_cookie("SUB=alice-first") is True
    accounts = cookie_accounts.list_accounts("signin_weibo")["accounts"]
    assert len(accounts) == 2  # the legacy account remains available
    first = next(row for row in accounts if "UID 101" in row["name"])
    assert first["source"] == "login"
    cookie_accounts.set_credentials("signin_weibo", {"mtask_cookie": "SUB=alice-daily"})

    assert core.QR._save_cookie("SUB=alice-refreshed") is True
    accounts = cookie_accounts.list_accounts("signin_weibo")["accounts"]
    assert len(accounts) == 2
    active = next(row for row in accounts if row["active"])
    assert active["id"] == first["id"]
    assert active["source"] == "login"
    assert cookie_accounts.get_credentials("signin_weibo") == {
        "cookie": "SUB=alice-refreshed", "mtask_cookie": "SUB=alice-daily"}

    identity.update(uid="202", name="Bob")
    assert core.QR._save_cookie("SUB=bob") is True
    accounts = cookie_accounts.list_accounts("signin_weibo")["accounts"]
    assert len(accounts) == 3
    bob_credentials = cookie_accounts.get_credentials("signin_weibo")
    assert bob_credentials["cookie"] == "SUB=bob"
    assert bob_credentials.get("mtask_cookie", "") == ""
    assert core.load_config()["weibo"]["mtask_cookie"] == ""
