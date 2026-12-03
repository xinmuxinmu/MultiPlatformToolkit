"""Local-client check-in adapters backed by the encrypted AI account vault.

These providers expose only import and check-in. Their credentials are read from
the official clients on explicit import, then the check-in adapters receive the
selected account directly instead of rereading whichever account is active.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

# The check-in adapters keep their upstream-compatible `platforms` imports.
# Importing the module registers the bundled vendor directory on sys.path.
from modules.ai_checkin import core as _ai_checkin_core  # noqa: F401
from modules.ai_checkin.vendor.platforms.dumate import DuMateCheckin
from modules.ai_checkin.vendor.platforms.lobster import LobsterCheckin
from modules.ai_checkin.vendor.platforms.minimax import MiniMaxCheckin


def _hashed_identity(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def _jwt_claims(token: str) -> dict:
    try:
        import base64
        segment = token.split(".")[1]
        value = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
        return value if isinstance(value, dict) else {}
    except (IndexError, ValueError, TypeError, json.JSONDecodeError):
        return {}


class _LocalCheckinProvider:
    capabilities = {"login": False, "local_import": True, "chat": False, "checkin": True}
    checkin_class = None

    def checkin(self, credential: dict, dry: bool = False) -> dict:
        if not isinstance(credential, dict):
            return {"status": "failed", "message": "账号登录资料格式无效，请重新导入"}
        result = self.checkin_class(dry=dry, account=credential).run()
        status = str(result.get("status") or "failed")
        message = str(result.get("message") or "签到没有返回结果")
        return {"status": status, "message": message}


class MiniMaxCheckinProvider(_LocalCheckinProvider):
    id = "minimax"
    name = "MiniMax Code"
    checkin_class = MiniMaxCheckin

    def import_local(self) -> list[dict]:
        path = MiniMaxCheckin.OAUTH_CRED_FILE
        rows = []
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        records = payload.get("records") if isinstance(payload, dict) else None
        if isinstance(records, dict):
            for record_key, record in records.items():
                if not isinstance(record, dict) or not record.get("accessToken"):
                    continue
                identity = next((str(record.get(key)).strip() for key in
                                 ("userId", "user_id", "uid", "accountId", "account_id")
                                 if record.get(key) is not None and str(record.get(key)).strip()),
                                str(record_key))
                external_id = _hashed_identity(identity)
                credential = {"kind": "oauth"}
                for key in ("accessToken", "refreshToken", "expiresAtMs", "generation"):
                    if record.get(key) is not None:
                        credential[key] = record[key]
                user_id = next((str(record.get(key)).strip() for key in
                                ("userId", "user_id", "uid")
                                if record.get(key) is not None and str(record.get(key)).strip()), "")
                if user_id:
                    credential["user_id"] = user_id
                rows.append({"credential": credential, "external_id": external_id,
                             "label": f"MiniMax Code 账号·{external_id[-6:]}"})
        if rows:
            # The same user may be represented by more than one client record.
            # AccountStore upserts by external ID, so collapse those safely here.
            unique = {row["external_id"]: row for row in rows}
            return list(unique.values())

        adapter = MiniMaxCheckin(dry=True)
        token = adapter._load_jwt()
        if not token:
            raise RuntimeError("未找到 MiniMax Code 登录态，请先在客户端登录")
        claims = _jwt_claims(token)
        identity = next((str(claims.get(key)).strip() for key in
                         ("sub", "user_id", "uid", "userId")
                         if claims.get(key) is not None and str(claims.get(key)).strip()),
                        token)
        external_id = _hashed_identity(identity)
        return [{"credential": {"kind": "jwt", "accessToken": token},
                 "external_id": external_id,
                 "label": f"MiniMax Code 账号·{external_id[-6:]}"}]


class DuMateCheckinProvider(_LocalCheckinProvider):
    id = "dumate"
    name = "百度搭子 DuMate"
    checkin_class = DuMateCheckin

    def import_local(self) -> list[dict]:
        return DuMateCheckin.local_accounts()


class LobsterCheckinProvider(_LocalCheckinProvider):
    id = "lobster"
    name = "LobsterAI"
    checkin_class = LobsterCheckin

    def import_local(self) -> list[dict]:
        return LobsterCheckin.local_accounts()
