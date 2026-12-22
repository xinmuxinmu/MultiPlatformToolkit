import os
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1]
ROOT = SRC_ROOT.parent
WEB_DIR = SRC_ROOT / "web_ui"
SHELL_DIR = WEB_DIR / "shell"

DATA_ROOT = Path(os.environ.get("APP_DATA_DIR") or (ROOT / "data")).resolve()
SIGNIN_HOME = DATA_ROOT / "signin"
SIGNIN_HOME.mkdir(parents=True, exist_ok=True)

DOUYIN_CHAT_HOME = DATA_ROOT / "douyin_chat"
DOUYIN_CHAT_HOME.mkdir(parents=True, exist_ok=True)
# 原抖音聊天记录数据目录：聊天记录导出模块已移除，但数据文件保留。
# douyin_accounts.paths 在导入时读取此变量（火花续期、抖音粉丝团共用的抖音账号库）。
os.environ.setdefault("DOUYIN_CHAT_DATA_DIR", str(DOUYIN_CHAT_HOME))

SPARK_HOME = DATA_ROOT / "spark"
SPARK_HOME.mkdir(parents=True, exist_ok=True)
# spark_backend.config 在导入时读取此变量（数据、日志、浏览器 profile 均落在其下）。
os.environ.setdefault("SPARK_HOME", str(SPARK_HOME))

BILI_CHAT_HOME = DATA_ROOT / "bilibili_chat"
BILI_CHAT_HOME.mkdir(parents=True, exist_ok=True)
# B站聊天记录模块已移除，数据文件保留；B站大会员仍从这里复用已登录的账号。
os.environ.setdefault("BILI_CHAT_HOME", str(BILI_CHAT_HOME))

STARSKY_HOME = DATA_ROOT / "starsky"
STARSKY_HOME.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("STARSKY_HOME", str(STARSKY_HOME))

# AI 办公平台签到（Trae / Qoder / WorkBuddy / 豆包 …）：配置、auths 凭据、豆包数据都在这里
AI_CHECKIN_HOME = DATA_ROOT / "ai_checkin"
AI_CHECKIN_HOME.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("AI_CHECKIN_HOME", str(AI_CHECKIN_HOME))
os.environ.setdefault("WB_AUTHS_DIR", str(AI_CHECKIN_HOME / "auths"))
os.environ.setdefault("DOUBAO_CHECKIN_HOME", str(AI_CHECKIN_HOME / "doubao"))
os.environ.setdefault("QODER_SESSION_FILE", str(AI_CHECKIN_HOME / "qoder_session.json"))

HOST = os.environ.get("APP_HOST") or "127.0.0.1"
PORT = int(os.environ.get("APP_PORT") or 18000)
os.environ.setdefault("APP_PORT", str(PORT))
