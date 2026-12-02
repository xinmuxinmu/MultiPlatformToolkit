"""Built-in official activity reader; no runtime capture or identity import."""
from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from . import core
from .activity import AmapError

router = APIRouter(prefix="/amap", tags=["amap"])


def _call(operation):
    try:
        return operation()
    except core.BusyError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=409)
    except core.ActivityReadError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=502)
    except AmapError as error:
        return JSONResponse({"ok": False, "error": str(error)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "高德资料处理失败，请稍后重试。"}, status_code=500)


@router.get("/api/state")
def state():
    return _call(core.SERVICE.state)


@router.post("/api/refresh")
def refresh(body: object = Body(...)):
    if not isinstance(body, dict) or body:
        return JSONResponse({"ok": False, "error": "刷新请求不接受额外参数。"}, status_code=400)
    return _call(core.SERVICE.refresh)
