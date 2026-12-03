import json
import os
from pathlib import Path
import stat
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.account_center import cookies


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "accounts.json"
    monkeypatch.setattr(cookies, "STORE_PATH", path)
    return path


def test_platform_accounts_are_isolated_and_listing_never_returns_secrets(store):
    first = cookies.create_account("qq_music", "个人号", {"cookie": "uin=123; skey=secret"})
    second = cookies.create_account("qq_music", "备用号", {"cookie": "uin=456; skey=other"})
    netease = cookies.create_account("netease_fans", "网易号", {"cookie": "MUSIC_U=private"})

    assert cookies.active_account_id("qq_music") == first["id"]
    assert cookies.active_account_id("netease_fans") == netease["id"]
    assert cookies.get_credentials("qq_music") == {"cookie": "uin=123; skey=secret"}
    assert cookies.activate_account("qq_music", second["id"])["active"] is True
    assert cookies.get_credentials("qq_music") == {"cookie": "uin=456; skey=other"}

    public = cookies.list_accounts("qq_music")
    assert all("credentials" not in row for row in public["accounts"])
    assert all("skey" not in json.dumps(row) for row in public["accounts"])


def test_legacy_migration_is_one_time_and_keeps_existing_accounts(store):
    imported = cookies.migrate_legacy("qq_music", {"cookie": "uin=old; skey=legacy"})
    assert imported["source"] == "legacy"
    assert cookies.get_credentials("qq_music")["cookie"] == "uin=old; skey=legacy"

    cookies.create_account("qq_music", "新号", {"cookie": "uin=new"})
    assert cookies.migrate_legacy("qq_music", {"cookie": "uin=changed"}) is None
    assert len(cookies.list_accounts("qq_music")["accounts"]) == 2


def test_saving_login_updates_active_account_and_delete_selects_next(store):
    first = cookies.create_account("netease_fans", "第一个")
    second = cookies.create_account("netease_fans", "第二个")
    cookies.activate_account("netease_fans", second["id"])

    cookies.set_credentials("netease_fans", {"cookie": "MUSIC_U=second"}, source="login")
    assert cookies.get_credentials("netease_fans")["cookie"] == "MUSIC_U=second"
    result = cookies.delete_account("netease_fans", second["id"])
    assert result["active_id"] == first["id"]


def test_login_upsert_keeps_other_accounts_and_activates_matching_identity(store):
    first = cookies.save_login_account(
        "qq_music", {"cookie": "uin=1; skey=one"},
        name="QQ 音乐 1", identity="1")
    other = cookies.save_login_account(
        "qq_music", {"cookie": "uin=2; skey=two"},
        name="QQ 音乐 2", identity="2")

    updated = cookies.save_login_account(
        "qq_music", {"cookie": "uin=1; skey=rotated"},
        name="QQ 音乐 1", identity="1")

    assert updated["id"] == first["id"]
    assert cookies.active_account_id("qq_music") == first["id"]
    assert cookies.get_credentials("qq_music")["cookie"] == "uin=1; skey=rotated"
    assert cookies.get_credentials("qq_music", other["id"])["cookie"] == "uin=2; skey=two"
    assert len(cookies.list_accounts("qq_music")["accounts"]) == 2


def test_partial_account_update_merges_entered_fields(store):
    account = cookies.create_account("kugou", "酷狗",
                                     {"cookie": "web=secret", "token": "app-token"})

    cookies.update_account("kugou", account["id"],
                          credentials={"cookie": "web=updated", "token": ""})

    assert cookies.get_credentials("kugou", account["id"]) == {
        "cookie": "web=updated", "token": "app-token"}


def test_deleted_last_account_is_not_recreated_from_legacy_config(store):
    account = cookies.migrate_legacy("qq_music", {"cookie": "uin=old; skey=secret"})
    cookies.delete_account("qq_music", account["id"])

    assert cookies.migrate_legacy("qq_music", {"cookie": "uin=old; skey=secret"}) is None
    assert cookies.list_accounts("qq_music")["accounts"] == []


def test_rejects_unknown_platform_and_oversized_credential(store):
    with pytest.raises(cookies.CookieAccountError):
        cookies.create_account("unknown", "x", {})
    with pytest.raises(cookies.CookieAccountError, match="过长"):
        cookies.create_account("qq_music", "x", {"cookie": "x" * (cookies.MAX_CREDENTIAL_LENGTH + 1)})


def test_platform_list_contains_metadata_only(store):
    account = cookies.create_account("kugou", "酷狗号", {"token": "secret-token"})
    platforms = {row["id"]: row for row in cookies.list_platforms()}
    assert platforms["kugou"]["accounts"][0]["id"] == account["id"]
    assert "token" in platforms["kugou"]["accounts"][0]["credential_fields"]
    assert "secret-token" not in json.dumps(platforms)


def test_credentials_are_encrypted_at_rest_and_open_for_platform_use(store):
    account = cookies.create_account(
        "qq_music", "个人号", {"cookie": "uin=123; skey=private-cookie"})

    saved = json.loads(store.read_text("utf-8"))
    stored_credentials = saved["platforms"]["qq_music"]["accounts"][0]["credentials"]
    assert saved["version"] == 2
    assert stored_credentials.startswith("mpt1:")
    assert "private-cookie" not in store.read_text("utf-8")
    assert cookies.get_credentials("qq_music", account["id"]) == {
        "cookie": "uin=123; skey=private-cookie"}

    if os.name != "nt":
        key_path = cookies._key_path()
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_plaintext_version_one_store_migrates_in_place(store):
    legacy = {
        "version": 1,
        "platforms": {"qq_music": {
            "active_id": "old-account",
            "legacy_migrated": True,
            "accounts": [{
                "id": "old-account", "name": "旧账号",
                "credentials": {"cookie": "uin=old; skey=legacy-private"},
                "source": "legacy", "created_at": 1, "updated_at": 1,
            }],
        }},
    }
    store.write_text(json.dumps(legacy, ensure_ascii=False), "utf-8")

    assert cookies.get_credentials("qq_music") == {
        "cookie": "uin=old; skey=legacy-private"}
    migrated = json.loads(store.read_text("utf-8"))
    assert migrated["version"] == 2
    assert migrated["platforms"]["qq_music"]["accounts"][0]["id"] == "old-account"
    assert migrated["platforms"]["qq_music"]["accounts"][0]["credentials"].startswith("mpt1:")
    assert "legacy-private" not in store.read_text("utf-8")


def test_encrypted_credentials_are_bound_to_their_account(store):
    account = cookies.create_account("qq_music", "个人号", {"cookie": "private"})
    saved = json.loads(store.read_text("utf-8"))
    row = saved["platforms"]["qq_music"]["accounts"][0]
    row["id"] = "different-account"

    with pytest.raises(cookies.CookieAccountError, match="解密|解开"):
        cookies._open_credentials("qq_music", row, row["credentials"])
