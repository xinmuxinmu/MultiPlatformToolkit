import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.paths import DATA_ROOT, SRC_ROOT, SHELL_DIR, SIGNIN_HOME, WEB_DIR
from app.ui_settings import load_settings, save_settings

sys.path.insert(0, str(SRC_ROOT / "modules" / "spark"))

from spark_main import app as spark_app  # noqa: E402
from modules.douyin_accounts import accounts as douyin_accounts  # noqa: E402
from modules.douyin_accounts.routes import router as douyin_accounts_router  # noqa: E402
from modules.douyin_accounts.routes import shutdown_background_tasks as shutdown_douyin_accounts  # noqa: E402
from modules.signin.routes import router as signin_router  # noqa: E402
from modules.starsky.routes import router as starsky_router  # noqa: E402
from modules.netease_fans.routes import router as netease_fans_router  # noqa: E402
from modules.kugou.routes import router as kugou_router  # noqa: E402
from modules.qq_tasks.routes import router as qq_tasks_router  # noqa: E402
from modules.bilibili_vip.routes import router as bili_vip_router  # noqa: E402
from modules.ai_checkin.routes import router as ai_checkin_router  # noqa: E402
from modules.ai_gateway.routes import router as ai_gateway_router, proxy_router, error_response  # noqa: E402
from modules.ai_gateway.base import GatewayError  # noqa: E402
from modules.heybox.routes import router as heybox_router  # noqa: E402
from modules.douyin_fans.routes import router as douyin_fans_router  # noqa: E402
from modules.amap.routes import router as amap_router  # noqa: E402
from modules.welfare.routes import router as welfare_router  # noqa: E402
from modules.account_center.routes import router as cookie_accounts_router  # noqa: E402


@asynccontextmanager
async def lifespan(_app: FastAPI):
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    SIGNIN_HOME.mkdir(parents=True, exist_ok=True)

    # 抖音账号库由火花续期与抖音粉丝团共用：先完成旧数据迁移与 uid 归一化，再恢复火花数据。
    douyin_accounts.ensure_migrated()
    douyin_accounts.normalize_account_ids()

    from spark_backend import accounts as spark_accounts
    spark_accounts.migrate_legacy_data()
    spark_accounts.apply_active_account()

    import os
    from modules.ai_checkin import core as ai_core
    from modules.ai_checkin.xingchi_login import LOGIN as xingchi_login
    from modules.qq_tasks import scheduler as qq_scheduler
    from modules.amap import scheduler as amap_scheduler
    from spark_backend import scheduler as spark_scheduler
    schedules_enabled = os.environ.get("APP_DISABLE_SCHEDULES") != "1"
    if schedules_enabled:
        # 火花定时任务：文字消息走纯 HTTP，无需先打开浏览器；这里恢复任务并启动调度线程
        spark_scheduler.restore_tasks()
        spark_scheduler.start_scheduler()
        ai_core.start_scheduler()
        qq_scheduler.start_scheduler()
        amap_scheduler.start_scheduler()
    try:
        yield
    finally:
        ai_core.stop_scheduler()
        await asyncio.to_thread(xingchi_login.shutdown)
        qq_scheduler.stop_scheduler()
        amap_scheduler.stop_scheduler()
        await shutdown_douyin_accounts()


app = FastAPI(title="MultiPlatformToolkit · Python Service", lifespan=lifespan)
app.add_exception_handler(GatewayError, error_response)
app.include_router(signin_router)
app.include_router(netease_fans_router)
app.include_router(kugou_router)
app.include_router(qq_tasks_router)
app.include_router(bili_vip_router)
app.include_router(ai_checkin_router)
app.include_router(ai_gateway_router)
app.include_router(proxy_router)
app.include_router(heybox_router)
app.include_router(douyin_fans_router)
app.include_router(amap_router)
app.include_router(welfare_router)
app.include_router(cookie_accounts_router)
app.include_router(douyin_accounts_router)
app.include_router(starsky_router)
app.mount("/spark", spark_app)
app.mount("/shared", StaticFiles(directory=str(WEB_DIR / "shared")), name="shared")


@app.get("/api/desktop/health")
def desktop_health():
    return {"app": "MultiPlatformToolkit", "architecture": "python-native", "version": "2.0.0"}




@app.get("/api/ui/settings")
def ui_settings_get():
    return load_settings()


@app.post("/api/ui/settings")
async def ui_settings_set(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    return save_settings(body or {})


@app.get("/back.js", include_in_schema=False)
def back_button_script():
    return FileResponse(SHELL_DIR / "back.js", media_type="application/javascript")


_NO_STORE = {"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache", "Expires": "0"}


@app.middleware("http")
async def shared_no_store(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/shared/"):
        response.headers.update(_NO_STORE)
    return response


@app.get("/", include_in_schema=False)
def shell():
    return {**desktop_health(), "message": "请运行 python src/main.py 打开原生桌面界面", "api_docs": "/docs"}
