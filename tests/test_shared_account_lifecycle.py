"""Deleting or selecting an empty task account must not reuse a legacy login."""
import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.account_center import cookies
from modules.bilibili_vip import core as bili
from modules.heybox import core as heybox
from modules.kugou import core as kugou
from modules.netease_fans import core as netease
from modules.qq_tasks import core as qq
from modules.signin import core as signin


CASES = [
    ("qq_music", qq, "MUSIC_CONFIG", "DEFAULT_MUSIC", None,
     {"cookie": "uin=offline; skey=legacy"}),
    ("netease_fans", netease, "CONFIG_PATH", "DEFAULT_CONFIG", None,
     {"cookie": "MUSIC_U=legacy", "device_id": "legacy-device"}),
    ("kugou", kugou, "CONFIG_PATH", "DEFAULT_CONFIG", None,
     {"cookie": "kugou=legacy", "web_cookie": "web=legacy",
      "token": "legacy-app-token", "userid": "100", "mid": "legacy-device",
      "concept_sign_token": "legacy-concept-token",
      "concept_sign_userid": "100", "concept_sign_thash": "1234567890ABCDEF"}),
    ("bili_vip", bili, "CONFIG_PATH", "DEFAULT_CONFIG", None,
     {"cookie_source": "manual", "cookie": "SESSDATA=legacy; bili_jct=csrf"}),
    ("heybox", heybox, "CONFIG_PATH", "DEFAULT_CONFIG", None,
     {"cookie": "pkey=legacy", "heybox_id": "100", "device_id": "legacy-device",
      "app_session": {"pkey": "legacy-app", "x_xhh_tokenid": "legacy-token",
                      "heybox_id": "100", "device_id": "legacy-app-device"}}),
    ("signin_weibo", signin, "CONFIG_PATH", "DEFAULT_CONFIG", "weibo",
     {"cookie": "SUB=legacy", "mtask_cookie": "SUB=daily-legacy"}),
    ("signin_pojie", signin, "CONFIG_PATH", "DEFAULT_CONFIG", "pojie",
     {"cookie": "auth=legacy"}),
    ("signin_tieba", signin, "CONFIG_PATH", "DEFAULT_CONFIG", "tieba",
     {"cookie": "BDUSS=legacy"}),
]


def setup_platform(case, tmp_path, monkeypatch):
    platform, module, path_name, default_name, section, values = case
    monkeypatch.setattr(cookies, "STORE_PATH", tmp_path / "accounts.json")
    monkeypatch.setattr(module, path_name, tmp_path / "config.json")
    if hasattr(module, "HOME"):
        monkeypatch.setattr(module, "HOME", tmp_path)
    config = copy.deepcopy(getattr(module, default_name))
    (config[section] if section else config).update(copy.deepcopy(values))
    getattr(module, path_name).write_text(json.dumps(config), encoding="utf-8")
    load = module.load_music if module is qq else module.load_config
    load()
    return platform, load, section


def assert_no_login_credentials(platform, config, section):
    value = config[section] if section else config
    for key in ("cookie", "web_cookie", "token", "mtask_cookie",
                "concept_sign_token", "concept_sign_userid", "concept_sign_thash"):
        assert not value.get(key), (platform, key)
    if platform == "heybox":
        assert not value["app_session"].get("pkey")
        assert not value["app_session"].get("x_xhh_tokenid")


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_delete_last_account_removes_its_runtime_credentials_after_reload(case, tmp_path, monkeypatch):
    platform, load, section = setup_platform(case, tmp_path, monkeypatch)
    account_id = cookies.active_account_id(platform)
    assert account_id
    assert cookies.get_credentials(platform)
    cookies.delete_account(platform, account_id)

    # Repeated page loads and device initialization must not resurrect either
    # the legacy credential or a blank replacement account.
    for _ in range(2):
        assert_no_login_credentials(platform, load(), section)
        assert cookies.list_accounts(platform)["accounts"] == []
        assert cookies.was_managed(platform) is True


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_selecting_unconfigured_account_does_not_inherit_previous_login(case, tmp_path, monkeypatch):
    platform, load, section = setup_platform(case, tmp_path, monkeypatch)
    previous_id = cookies.active_account_id(platform)
    previous_credentials = cookies.get_credentials(platform, previous_id)
    empty = cookies.create_account(platform, "未登录账号")
    cookies.activate_account(platform, empty["id"])

    assert_no_login_credentials(platform, load(), section)
    assert cookies.get_credentials(platform, previous_id) == previous_credentials
    assert cookies.active_account_id(platform) == empty["id"]
