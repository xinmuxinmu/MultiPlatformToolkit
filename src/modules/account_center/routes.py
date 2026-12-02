from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from modules.account_center import cookies

router = APIRouter(prefix="/api/cookie-accounts")


def _error(exc: cookies.CookieAccountError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@router.get("")
def platforms():
    return {"platforms": cookies.list_platforms()}


@router.get("/{platform}")
def accounts(platform: str):
    try:
        return cookies.list_accounts(platform)
    except cookies.CookieAccountError as exc:
        return _error(exc)


@router.post("/{platform}")
def create(platform: str, body: dict = Body(...)):
    try:
        account = cookies.create_account(platform, body.get("name", ""),
                                         body.get("credentials") or {},
                                         source=body.get("source") or "manual")
        return {"ok": True, "account": account}
    except cookies.CookieAccountError as exc:
        return _error(exc)


@router.post("/{platform}/{account_id}")
def update(platform: str, account_id: str, body: dict = Body(...)):
    try:
        account = cookies.update_account(
            platform, account_id, name=body.get("name"),
            credentials=body.get("credentials"), source=body.get("source"))
        return {"ok": True, "account": account}
    except cookies.CookieAccountError as exc:
        return _error(exc)


@router.post("/{platform}/{account_id}/active")
def activate(platform: str, account_id: str):
    try:
        account = cookies.activate_account(platform, account_id)
        return {"ok": True, "account": account}
    except cookies.CookieAccountError as exc:
        return _error(exc)


@router.delete("/{platform}/{account_id}")
def delete(platform: str, account_id: str):
    try:
        return cookies.delete_account(platform, account_id)
    except cookies.CookieAccountError as exc:
        return _error(exc)
