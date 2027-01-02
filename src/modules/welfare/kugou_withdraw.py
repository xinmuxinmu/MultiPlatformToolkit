"""酷狗概念版 iOS 提现（金币 → 微信零钱）—— 福利签到适配版。

移植自《酷狗概念版提现iOS.py》：服务器时间对齐、定点守候开窗、多通道齐射抢提现档位
（默认只抢 1 元档）、限流退避。原脚本没有广告相关逻辑。
适配层在文件末尾（run / status）：输出沿用原脚本日志，配置项通过界面字段下发。
"""
import gzip
import hashlib
import http.client
import json
import os
import random
import re
import string
import sys
import tempfile
import time
import threading
import urllib.error
import urllib.parse
import urllib.request

__version__ = "1.0.0"

_RAW_ACCOUNTS = ""
_LOG = None
_STOP_EVENT = None
_PROGRESS = None
_RUN_DEADLINE = None


class WithdrawCancelled(Exception):
    pass


class WithdrawExpired(Exception):
    pass


def _expired():
    return _RUN_DEADLINE is not None and time.monotonic() >= _RUN_DEADLINE


def _cancelled():
    return _STOP_EVENT is not None and _STOP_EVENT.is_set()


def _check_cancelled():
    if _cancelled():
        raise WithdrawCancelled("已停止后台守候")
    if _expired():
        raise WithdrawExpired("已达到守候时限")


def _sleep_interruptible(seconds):
    if _STOP_EVENT is None:
        time.sleep(max(0.0, seconds))
        return False
    return _STOP_EVENT.wait(max(0.0, seconds))


def _report(phase, message, next_open=None):
    if _PROGRESS is not None:
        stamp = (time.strftime("%Y-%m-%dT%H:%M:%S+08:00",
                               time.gmtime(float(next_open) + 8 * 3600))
                 if next_open else "")
        _PROGRESS({"phase": phase, "message": message,
                   "waiting": phase == "waiting", "next_open": stamp})

CFG = {
    # ---- 提现时段 ----
    "withdraw_hours": [0, 8, 12, 16, 20],   # 开放提现的整点(北京时间)
    "withdraw_window_min": 25,              # 整点后多少分钟内允许发起提现
    "pre_open_seconds": 300,                # ★ 距开窗 ≤ 该秒数就就地定点守候（期间不发请求）

    # ---- ① 服务器时间对齐 ----
    "sync_time": True,                      # 是否用 server_time 校准本地时钟
    "sync_samples": 3,                      # 最少采样次数
    "sync_samples_max": 14,                 # 最多采样次数（区间收够窄就提前收工）
    "sync_target_unc": 0.15,                # ★ 不确定度收到 ±该值(秒)就停止采样。
                                            #   注意下限 ≈ ±(RTT + 间隔/2)：RTT 90ms 时就是
                                            #   ±100ms 左右，设得比它还小只会白采样、不会更准。
    "sync_samples_fast": 2,                 # 开抢前复校采样次数（要快，别耽误定点）
    "sync_budget_seconds": 1.5,             # ★★ 开抢前复校的硬时间上限(秒)。真机 19:56 那场
                                            #   没设上限，14 次采样撞上网关饱和，跑了 27.8 秒，
                                            #   把 20:00:00 的开窗整个拖过去（晚 23 秒才开枪）。
                                            #   现在超预算立刻截断，绝不越过开窗。
    "prep_reserve_seconds": 1.2,            # ★ 复校之后还要留多少秒给「建档位表 + 预热长连接」
    "warm_budget_seconds": 2.0,             # ★ 长连接预热的时间上限(秒)。conn_timeout=10s，
                                            #   4 条通道顺序预热最坏能拖 40 秒，必须截断。
    "sync_sample_gap": 0.06,                # ★ 采样间隔(秒)。区间交集的宽度 ≈ 2×RTT + 本间隔，
                                            #   所以间隔越小越准：0.45s→±176ms，0.06s→约±100ms。
                                            #   仍会跨越整秒边界（采样点间距 = 本间隔 + RTT）。
    "resync_before_fire": True,             # 开抢前(prep 阶段)再校准一次，消掉时钟漂移
    "time_offset_manual": 0.0,              # 手工微调(秒)：正值=认为服务器比本地更快

    # ---- ② 定点开抢 ----
    "fire_lead_ms": 0,                      # ★ 第一枪相对开窗的提前量。0 = 正好打在 T+000ms
                                            #   （旧值 50 会让栅格变成 T-50/T+100/T+250…，永远错过 T+0）
    "request_interval": 0.15,               # ★ 全局发枪间隔(秒)：所有并发通道共用这一条栅格
    "lanes": 3,                             # ★ 并发通道数：每通道一条独立长连接，慢响应不再拖住栅格
    "prep_before_fire": 5.0,                # 开窗前多少秒做最后准备(复校时间/查档位/预热连接)
    "pre_open_slack_ms": 30,                # ★ 判定"这枪打在开窗前"的容差(毫秒)。
                                            #   请求要经过约 RTT/2 才到服务器：T-20ms 发出的枪
                                            #   其实 T+25ms 才被处理。留容差是为了避免 T+0 齐射
                                            #   被 wait_precise 的亚毫秒抖动误判成"开窗前"，
                                            #   从而白白吸收掉整场最值钱的那一发。
    "ios_apply_style": "native",            # ★ apply 请求头风格（2026-11-02 23:33 真机抓包）:
                                            #   native = 复刻真机原生桥: UA=IPhone-12510-WebACKGetData
                                            #     + KG-RF/KG-THash/KG-FAKE/KG-Rec/KG-RC/KG-RFB，
                                            #     Content-Type=urlencoded（body 仍是 JSON），无 Origin/Referer。
                                            #     真机上 apply 失败与成功两发都是这套头；GET 才是 WebView 头。
                                            #   webview = 与 GET 一致（旧行为，已验证可达业务层）
    "burst_seconds": 30,                    # 单账号单场最长开抢时间(秒)
    "max_requests": 200,                    # 单账号单场最多发多少枪(保险丝)
    "keepalive": True,                      # ★ 复用 HTTPS 长连接，第一枪省掉握手
    "conn_timeout": 10,                     # 长连接超时(秒)

    # ---- ③ 档位策略：默认 10元 → 5元 → 1元 → 0.5元 ----
    "level_order": "desc",                  # ★ desc=从大到小(10→5→1→0.5) / asc=从小到大
    "level_priority": [],                   # ★ 手工指定优先级(金币数)，非空时覆盖 level_order
                                            #   优先抢5元再回落：[50000, 100000, 10000, 5000]
                                            #   只要5元和1元：    [50000, 10000]
    "only_levels": [10000],                 # ★★ 固定只提 1 元档（10000 金币）。
                                            #   留空 = 全部档位都抢。想换档就改这里，例如
                                            #   [5000] 只抢 0.5 元，[10000, 5000] 抢 1 元和 0.5 元。
                                            #   命令行等价写法：--only=10000
    "min_coins": 0,                         # 低于该金币数的档位不提(0=不限)
    "check_balance": True,                  # 先查余额，只提"余额够"的档位
    "prefer_tags": [],                      # 需要"首次提现专享"插队就填 ["首次提现专享"]
    "stop_after_success": True,             # ★ 提到一笔就收工（ False = 继续往低档提）

    # ---- ★ 错误码语义：照搬官方 H5 withdraw.*.chunk.js 的分支 ----
    #   retry   =「活动火爆/请稍后重试」→ 原地重打同一档，绝不降档（这是限流，不是没货！）
    #   nostock =「该档位本时段已提完」→ 这一档真没了，降到下一档
    #   quota   =「今天的提现额度已经用完啦」→ 全局额度没了，本账号收工
    #   daily   =「您今天已提现，请明天再来吧」→ 今日次数用完，收工（等于已达成）
    #   fatal   = 账号异常/停服/需要校验 → 立刻停手并告警，别再打
    "errcode_map": {
        31218: ("retry",   "活动火爆，请稍后重试"),
        31209: ("retry",   "请稍后重试"),
        31215: ("nostock", "该档位本时段已提完，请下一个时段再来"),
        31203: ("quota",   "今天的提现额度已经用完啦，明天再来哦"),
        31201: ("daily",   "您今天已提现，请明天再来吧"),
        31205: ("daily",   "您今天已提现，请明天再来吧"),
        # ★ 2/10002：官方 H5 显示「您的账号异常」，但真机在高峰期实际回的是
        #   「系统繁忙，请稍后重试」，且与 31218 混着出现 —— 说明它同时也是网关限流码。
        #   按"可疑"处理：先当 retry 继续打，只有【每一枪都是它】且累计到 fatal_confirm 次
        #   才认定为真风控并停手；文案里明确写「账号异常/无法提现/封」则立即停手。
        2:     ("suspect", "您的账号异常，当前无法提现"),
        10002: ("suspect", "您的账号异常，当前无法提现"),
        8:     ("fatal",   "应用暂停服务"),
        10008: ("fatal",   "应用暂停服务"),
        50019: ("fatal",   "需要实名/校验（客户端会弹框）"),
        20010: ("fatal",   "参数错误（多为 openid 未配置）"),
        401:   ("fatal",   "登录态失效"),
        11001: ("fatal",   "登录态失效"),
    },
    "fatal_confirm": 8,                     # ★ 可疑码(2/10002)要连续命中这么多次、且期间没有别的失败码，才判真风控
    "hard_fatal_keywords": ["账号异常", "无法提现", "封禁", "封号", "实名", "违规", "风险"],
    "unknown_as_retry": True,               # ★ 官方对未知码也是「提现失败，请稍后重试」→ 按 retry 处理

    # ---- ★★ 限流退避（2026-11-02 真机手动提现成功复盘）----
    #   真机 HAR：App 第一发 apply 同样吃 10002「系统繁忙」，10 秒后把一模一样的
    #   请求（clienttime/签名/body 逐字节相同）原样重发 → 「提现成功」。
    #   而脚本用 150ms 栅格打了 200 枪，按用户限流被全程踩死，一发没穿；
    #   安卓两场实战（57 枪/90 枪全 31218、零成功）同因。
    #   结论：限流码越打越死。连续触发后自动降速到人类节奏，继续压但别把
    #   限流状态一直保持住。真机成功节奏 ≈ 10 秒一发。
    "throttle_backoff": True,
    "backoff_ladder": [(6, 1.0), (12, 3.0), (20, 6.0), (30, 10.0)],
    #   (连续限流码数阈值, 栅格间隔秒)。出现任何非限流响应（成功/31215没货/
    #   今日已提/额度用完）立即清零计数、回到 request_interval 原速。
    "tier_stick_seconds": 1.2,              # ★ 同一档只收到 retry 类响应时，死磕多久才让位(0=永不让位)
    "target_mode": "spread",                # ★ spread=每枪轮换所有活档(默认) / stick=死磕当前最优档
    "probe_interval": 1.5,                  # ★ 开抢途中每隔几秒重读一次档位快照，把"可申请"的档提到最前
                                            #   0=关掉探针。用独立连接，不占用发枪通道。

    # ---- ★ 齐射计划：把"哪一档在开窗后第几毫秒发出"排成绝对时刻表 ----
    #   同一波里的多个档位由不同通道【同时】发出（各占一条长连接），不再排队等栅格。
    #   波次打完后自动接回常规栅格（按 target_mode 轮换/死磕）继续压。
    #   格式：[(相对开窗的毫秒偏移, [金币数, ...]), ...]
    #   ★ 单波档位数 < 通道数时，会自动用该波最高优先档补满空闲通道
    #     （见 volley_fill_lanes）—— 所以固定只抢 1 元时，3 条通道会在 T+0
    #     同时打 3 发 1 元，而不是只有 1 发。
    "volley": [
        (0, [10000]),                        # ★ T+000ms：所有通道同时打 1 元档
    ],
    "volley_fill_lanes": True,              # ★ 用该波最高优先档补满空闲通道（让并发通道都在打同一档）
    "volley_repeat_ms": 0,                  # >0 时把整个齐射计划每 N 毫秒重排一遍，直到本场限时结束
                                            #   （0 = 只齐射一次，之后交给常规栅格）
    "no_stock_errcodes": [31215],           # 兼容旧配置：额外的"该档没货"码
    "no_stock_keywords": ["抢光", "抢完", "已提完", "提完", "兑完", "兑换完", "领完",
                          "库存", "售罄", "无货", "已抢空", "没有了"],
    "limit_keywords": ["上限", "今日已", "已提现", "次数已", "已达"],   # 次数/额度用完 → 停止
    "busy_retry": 2,                        # 网络层异常(完全无响应)时，同档重试几次后才降档
    "sweep_rounds": 8,                      # 全部档位判死后，刷新库存重抢的轮数
    "stock_retry_gap": 0.2,                 # ★ 轮间隔(秒)：原5s；整点后几秒就定生死，睡不起

    # ---- 致命错误：openid / 实名 / 账号问题，遇到就终止本账号（保留兼容，判定以 errcode_map 为准）----
    "fatal_errcodes": [2, 10002, 8, 10008, 50019, 20010, 401, 11001],

    "delay_min": 1.2, "delay_max": 2.6,     # 多账号之间的间隔（非开抢期）
    "lock": True,
    "retry": 2,                             # 普通请求的网络层重试次数
    "retry_gap": 1.5,                       # 普通请求重试间隔(秒)
    "burst_retry": 1,                       # ★ 开抢期请求的网络层重试次数（要快）
    "burst_retry_gap": 0.05,                # ★ 开抢期重试间隔(秒)

    # ---- 常驻循环模式(--loop) ----
    "loop_hours": 0,                        # 跑多少小时后自动退出(0=一直跑)
    "loop_grace": 20,                       # 提现完成后再多等几秒才开始算下一次
}

RE_MID = re.compile(r"^[0-9A-Fa-f]{25,45}$")  # iOS mid=40位hex；安卓39位纯数字也在hex字符集内

# 账号配置由界面字段 accounts 下发（兼容原脚本备注#token#userid#openid#nickname 的写法）

SALT = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
HOST = "gateway.kugou.com"
BASE = "https://" + HOST
PREFIX = "/yutc"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_1_1 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E14")
# ★ 真机抓包(2026-11-02 23:33)：iOS 上 levels 等 GET 走 WebView 头，
#   但 withdraw/apply（失败与成功两发都一样）走【原生桥】：
#   UA=IPhone-12510-WebACKGetData + KG-RF/KG-THash/KG-FAKE/KG-Rec/KG-RC/KG-RFB，
#   Content-Type=x-www-form-urlencoded（body 仍是 JSON 串），无 Origin/Referer。
#   KG-RF 结构（两场抓包一致）："EE"+14位会话随机hex + mid前16位大写
#   KG-THash 结构："00000001" + 8位hex（每会话不同，按同结构生成）
#   KG-FAKE = userid 明文
NATIVE_APPLY_UA = "IPhone-12510-WebACKGetData"
NATIVE_UNI_UA = "iOS16.1.1-Phone12510-1009-0-WiFi"


def ios_native_apply_headers():
    """按真机结构生成 apply 专用的原生桥请求头（每次调用换一个会话随机数）"""
    mid = (ACC.get("mid") or "").upper()
    hexu = "0123456789ABCDEF"
    rf = "EE" + "".join(random.choice(hexu) for _ in range(14)) + mid[:16]
    thash = "00000001" + "".join(random.choice("0123456789abcdef") for _ in range(8))
    return [
        ("KG-RF", rf),
        ("KG-RFB", "0"),
        ("Accept", "*/*"),
        ("KG-THash", thash),
        ("Accept-Language", "zh-Hans-CN;q=1"),
        ("Accept-Encoding", "gzip"),
        ("Content-Type", "application/x-www-form-urlencoded"),
        ("KG-Rec", "1"),
        ("User-Agent", NATIVE_APPLY_UA),
        ("KG-RC", "1"),
        ("KG-FAKE", str(ACC.get("userid", ""))),
        ("Connection", "keep-alive"),
        ("UNI-UserAgent", NATIVE_UNI_UA),
    ]
TIMEOUT = 25
LOCK_FILE = os.path.join(tempfile.gettempdir(), "kugou_withdraw_ios.lock")
LOCK_TTL = 1800

REQ_COUNT = 0
ACC = {}

# ---- 服务器时间对齐状态 ----
TIME_OFFSET = 0.0        # 服务器时间 - 本地时间 (秒，可为小数/负数)
TIME_LO = None           # 偏移的可行区间下界（多次采样取交集）
TIME_HI = None           # 偏移的可行区间上界
TIME_BEST_RTT = None     # 采样中最小的一次往返耗时
TIME_SAMPLES = 0         # 已收敛的采样次数
TIME_SRC = "本地时钟(未校准)"
LAST_TIMES = []          # 服务端下发的提现时段表(times)

# ---- HTTPS 长连接：★ 每条并发通道各持一条，互不阻塞 ----
_CONNS = {}                          # slot(int) -> HTTPSConnection
_CONN_LOCK = threading.Lock()        # 连接池读写
_LOG_LOCK = threading.Lock()         # 多线程日志按整行原子输出
_STATE_LOCK = threading.Lock()       # 档位状态 / 发枪栅格 / 计数器


# ============================================================================
#  工具
# ============================================================================
def srv_now():
    """★ 服务器时间（UNIX 秒，浮点）。所有定时/时段判断都用它，不用 time.time()"""
    return time.time() + TIME_OFFSET


def fmt_bj(ts, ms=True):
    """UNIX 时间戳 -> 北京时间字符串 HH:MM:SS(.mmm)"""
    ts = float(ts)
    t = time.gmtime(int(ts) + 8 * 3600)
    s = f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}"
    if ms:
        m = int((ts - int(ts)) * 1000)
        m = 0 if m < 0 else (999 if m > 999 else m)
        s += f".{m:03d}"
    return s


def log(msg, tag=None):
    """日志时间戳 = 服务器时间(北京)，带毫秒，方便核对定点精度。
    tag: 并发通道号（多通道开抢时标出是哪条通道打的枪），线程安全整行输出。
    """
    ts = fmt_bj(srv_now())
    prefix = f"[{ts}]" + (f"[L{tag}]" if tag is not None else "")
    with _LOG_LOCK:                       # 多线程开抢时保证一行不被拆开
        if _LOG is not None:
            _LOG(f"{prefix} {msg}")


def sleep_rand():
    time.sleep(random.uniform(CFG["delay_min"], CFG["delay_max"]))


def bj_hms(ts):
    """UNIX 时间戳 -> 北京时间 (时, 分, 秒)"""
    t = time.gmtime(int(ts) + 8 * 3600)
    return t.tm_hour, t.tm_min, t.tm_sec


def eff_hours():
    """生效的开窗整点：本地配置 ∪ 服务端 times 下发的小时"""
    hs = set()
    for h in CFG["withdraw_hours"]:
        try:
            hs.add(int(h))
        except (TypeError, ValueError):
            pass
    for it in LAST_TIMES:
        try:
            hs.add(int(it.get("hour")))
        except (TypeError, ValueError, AttributeError):
            pass
    return sorted(hs) or sorted(int(h) for h in CFG["withdraw_hours"])


def next_open_ts(now=None):
    """下一个开窗时刻的【服务器时间戳】(浮点)。刚过 0.5 秒内仍算当前这场。"""
    now = srv_now() if now is None else float(now)
    base = int(now)
    t = time.gmtime(base + 8 * 3600)
    day0 = base - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec)   # 今日 00:00(北京)
    best = None
    for h in eff_hours():
        ts = day0 + int(h) * 3600
        if ts < now - 0.5:
            ts += 86400                       # 今天这场已过 → 明天
        if best is None or ts < best:
            best = ts
    return float(best)


_WIN_HIRES = False


def _win_hi_res():
    """Windows 下把系统定时器精度提到 ~0.5ms，让 time.sleep(0.001) 真的是 1ms
    （默认 15.6ms 会让定点守候误差变大）。Linux 上是空操作。"""
    global _WIN_HIRES
    if _WIN_HIRES or sys.platform != "win32":
        return
    _WIN_HIRES = True
    try:
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception:                       # noqa: BLE001
        pass


_win_hi_res()   # 导入即抬升定时器精度（仅 Windows 生效，Linux 上空操作）


def wait_precise(fire_ts):
    """★ 高精度守候到 fire_ts（服务器时间戳，可含小数）
    远端：分段粗睡（每段 ≤20s，期间跟随系统时钟纠偏）
    近端：切 monotonic 冲刺，1ms 短睡 + 最后 4ms 自旋
    返回：实际触发比目标晚了多少秒（正=晚了，负=目标本来就已过去）
    """
    _win_hi_res()
    while True:
        if _cancelled() or _expired():
            return 0.0
        remain = fire_ts - srv_now()
        if remain <= 0.25:                 # 留足 250ms 给精修段：即使粗睡超调 15ms 也来得及
            break
        if _sleep_interruptible(min(remain - 0.20, 20.0)):
            return 0.0
    delta = fire_ts - srv_now()
    if delta <= 0:
        return -delta
    target = time.monotonic() + delta
    while True:
        if _cancelled() or _expired():
            return 0.0
        left = target - time.monotonic()
        if left <= 0:
            break
        if left > 0.004:
            time.sleep(0.001)
        elif left > 0.0004:
            time.sleep(0)                    # 让出 CPU 的极短睡
        # 最后 0.4ms 纯自旋，换毫秒级精度
    return time.monotonic() - target


def derive_mid(token):
    """用 token 推导稳定的伪设备 mid（40 位 hex，形状与 iOS 真实抓包一致；uuid=mid）"""
    return hashlib.sha256(("kg-mid-ios:" + token).encode()).hexdigest()[:40]


def derive_dfid(token):
    """用 token 推导稳定的伪设备 dfid（24 位字母数字，形状与 iOS 真实抓包一致）"""
    h = hashlib.sha256(("kg-dfid-ios:" + token).encode()).hexdigest()
    pool = string.ascii_letters + string.digits
    return "".join(pool[int(h[i * 2:i * 2 + 2], 16) % len(pool)] for i in range(24))


def parse_wechat_auth(raw):
    """单独补填微信授权，避免重新输入已保存的 token。"""
    result = {}
    for line in str(raw or "").splitlines():
        parts = [part.strip() for part in line.split("#")]
        if len(parts) in (2, 3) and parts[0] and parts[1]:
            result[parts[0]] = {"openid": parts[1], "nickname": parts[2] if len(parts) == 3 else ""}
    return result


def parse_accounts(wechat_auth=""):
    """解析账号配置（每行一个：备注#token#userid#openid#nickname，
    也兼容带 mid/dfid/devid 的老格式，自动识别）。"""
    raw = (_RAW_ACCOUNTS or "").strip()
    accounts = []
    for line in raw.split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("#")]
        if len(parts) < 2:
            log(f"! 跳过格式错误的行: {line[:40]}...")
            continue
        acc = {"remark": parts[0], "token": parts[1], "userid": "",
               "mid": "", "dfid": "", "devid": "", "openid": "", "nickname": ""}
        rest = parts[2:]
        # 老格式判定：第 4 段是长数字(mid)
        if len(rest) >= 2 and RE_MID.match(rest[1]):
            acc["userid"] = rest[0]
            acc["mid"] = rest[1]
            acc["dfid"] = rest[2] if len(rest) > 2 else ""
            acc["devid"] = rest[3] if len(rest) > 3 else ""
            acc["openid"] = rest[4] if len(rest) > 4 else ""
            acc["nickname"] = rest[5] if len(rest) > 5 else ""
        else:
            acc["userid"] = rest[0] if rest else ""
            acc["openid"] = rest[1] if len(rest) > 1 else ""
            acc["nickname"] = rest[2] if len(rest) > 2 else ""
        if not acc["token"] or not acc["userid"]:
            log(f"! 跳过缺少 token/userid 的行（格式：备注#token#userid#openid#nickname）: "
                f"{line[:40]}...")
            continue
        acc["mid"] = acc["mid"] or derive_mid(acc["token"])
        acc["dfid"] = acc["dfid"] or derive_dfid(acc["token"])
        acc["remark"] = acc["remark"] or acc["userid"]
        accounts.append(acc)
    auth = parse_wechat_auth(wechat_auth)
    for acc in accounts:
        saved = auth.get(acc["userid"])
        if saved:
            acc["openid"] = saved["openid"]
            acc["nickname"] = saved["nickname"] or acc["nickname"]
    return accounts


# ============================================================================
#  ① 服务器时间对齐
# ============================================================================
def _narrow_offset(server_time, t0, t1):
    """★ 一次采样 → 把「服务器-本地」偏移的可行区间收窄（区间交集法）

    服务端 server_time 是【整秒截断】值：真正读时钟那一刻 τ 满足
        floor(τ_服务器) = server_time        即  τ_服务器 ∈ [st, st+1)
    而这一刻对应的本地时间只知道落在 [t0, t1]（发出~收到）之间，于是
        offset = τ_服务器 - τ_本地 ∈ [st - t1, st + 1 - t0]
    每次采样给出一个这样的区间，多次采样取【交集】，就能把不确定度从 ±500ms
    压到约 ±RTT/2 —— 前提是采样要跨越整秒边界（见 CFG["sync_sample_gap"]）。
    返回当前区间宽度(秒)；采样无效/无交集返回 None。
    """
    global TIME_OFFSET, TIME_LO, TIME_HI, TIME_BEST_RTT, TIME_SAMPLES
    if not server_time or not CFG.get("sync_time", True):
        return None
    try:
        st = int(server_time)
    except (TypeError, ValueError):
        return None
    rtt = t1 - t0
    if rtt <= 0:
        return None
    manual = float(CFG.get("time_offset_manual") or 0.0)
    lo, hi = st - t1 + manual, st + 1 - t0 + manual
    if TIME_LO is None or TIME_HI is None:
        TIME_LO, TIME_HI = lo, hi
    else:
        nlo, nhi = max(TIME_LO, lo), min(TIME_HI, hi)
        if nlo > nhi:                    # 无交集 = 这次采样异常(丢包/系统时钟被跳)，丢弃
            return None
        TIME_LO, TIME_HI = nlo, nhi
    TIME_OFFSET = (TIME_LO + TIME_HI) / 2.0
    TIME_SAMPLES += 1
    if TIME_BEST_RTT is None or rtt < TIME_BEST_RTT:
        TIME_BEST_RTT = rtt
    return TIME_HI - TIME_LO


def time_uncertainty():
    """当前校时的残余不确定度(±秒)；未校准返回 None"""
    if TIME_LO is None or TIME_HI is None:
        return None
    return (TIME_HI - TIME_LO) / 2.0


def reset_time_window():
    """清空收敛区间，开新一轮校准（旧区间可能已随本地时钟漂移失真）"""
    global TIME_LO, TIME_HI, TIME_BEST_RTT, TIME_SAMPLES
    TIME_LO = TIME_HI = TIME_BEST_RTT = None
    TIME_SAMPLES = 0


def sync_server_time(samples=None, quiet=False, fresh=True, budget=None):
    """★ 校准服务器时间（区间交集法）。采样请求就是 withdraw/levels，
    顺带把档位数据带回来，不额外浪费请求。
    返回 (offset, uncertainty, levels_data)

    budget: 本次校准最多能花多少秒（★ 硬上限）。开抢前的复校必须传它 ——
            真机 19:56 那场就是没设上限，14 次采样撞上网关变慢，一口气跑了 27.8 秒，
            把 20:00:00 的开窗整个拖过去，最后晚了 23 秒才发第一枪。
            不确定度的实际下限 ≈ ±(RTT + gap/2)，RTT 90ms 时约 ±100ms，
            所以把 target 设得比它更小只会白采样，不会更准。
    """
    global TIME_OFFSET, TIME_SRC, LAST_TIMES
    if not CFG.get("sync_time", True):
        TIME_OFFSET = float(CFG.get("time_offset_manual") or 0.0)
        TIME_SRC = "本地时钟(已关闭校准)"
        return TIME_OFFSET, None, None

    if fresh:
        reset_time_window()
    n_min = max(1, int(samples or CFG.get("sync_samples") or 3))
    n_max = max(n_min, int(CFG.get("sync_samples_max") or 8))
    gap = max(0.0, float(CFG.get("sync_sample_gap", 0.05)))
    target = float(CFG.get("sync_target_unc", 0.20))
    t_end = (time.time() + budget) if budget else None
    if t_end is not None:
        # 按预算反推最多采几次（每次 ≈ gap + RTT），别开一个注定超时的采样
        per = max(0.05, gap) + 0.25
        n_max = max(n_min, min(n_max, int(budget / per) + 1))
    data, got = None, 0
    for i in range(n_max):
        _check_cancelled()
        if t_end is not None and i >= n_min and time.time() >= t_end:
            break                              # 预算用完 → 立刻收手（不再开新采样）
        t0 = time.time()
        try:
            r = api("/youth/v1/withdraw/levels", _retry=0, _gap=0)
        except Exception as e:                # noqa: BLE001
            if not quiet:
                log(f"    ! 校时采样 {i + 1}/{n_max} 失败: {e}")
            r = None
        t1 = time.time()
        d = (r or {}).get("data") if isinstance(r, dict) else None
        if d:
            data = d
            if _narrow_offset(d.get("server_time"), t0, t1) is not None:
                got += 1
        # 收工条件：采样数够了，且区间已收窄到目标精度
        # （必须真的观测到"整秒跳变"才收得窄，单次采样天然是 ±(1+RTT)/2）
        unc = time_uncertainty()
        if i + 1 >= n_min and unc is not None and unc <= target:
            break
        if i < n_max - 1 and gap:
            if t_end is not None and time.time() + gap >= t_end:
                break                          # 下一枪发出去就超预算了 → 不发了
            time.sleep(gap)

    if not got:
        TIME_SRC = "本地时钟(校准失败，退回未校准)"
        if not quiet:
            log("  ! 服务器时间校准失败（levels 不可用），本次沿用本地时钟")
        return TIME_OFFSET, None, data

    TIME_SRC = f"withdraw/levels.server_time（{TIME_SAMPLES} 次采样区间交集）"
    if data and data.get("times"):
        LAST_TIMES = data["times"]
    return TIME_OFFSET, time_uncertainty(), data


def log_time_sync(off=None, unc=None):
    """打印校时结果：偏移 + 不确定度（不确定度直接决定"提前200ms"能提前多少）"""
    off = TIME_OFFSET if off is None else off
    unc = time_uncertainty() if unc is None else unc
    now = time.time()
    u = f"±{unc * 1000:.0f}ms" if unc is not None else "±500ms(未收敛)"
    rtt = f"，最快 RTT {TIME_BEST_RTT * 1000:.0f}ms" if TIME_BEST_RTT else ""
    log(f"  · 服务器时间对齐：偏移 {off * 1000:+.0f}ms，不确定度 {u}{rtt}")
    log(f"    本地 {fmt_bj(now)}  ↔  服务器 {fmt_bj(now + off)}   来源：{TIME_SRC}")
    log(f"    → 第一枪 = 开窗 - {float(CFG['fire_lead_ms']):.0f}ms，落点误差 ≤ {u}"
        f"（想更保险就加大 fire_lead_ms，或用 time_offset_manual 微调）")


# ============================================================================
#  请求核心（④ HTTPS 长连接 + 自动退回短连接）
# ============================================================================
class HttpError(Exception):
    """HTTP 4xx/5xx，但带着响应体（很多网关会把业务错误放在 4xx body 里）"""

    def __init__(self, code, body):
        super().__init__(f"HTTP {code}")
        self.code = code
        self.body = body or b""


def _drop_conn(slot=None):
    """关掉某条长连接；slot=None = 全部关掉（换账号 / 收工时用）"""
    with _CONN_LOCK:
        targets = list(_CONNS.keys()) if slot is None else [slot]
        for s in targets:
            c = _CONNS.pop(s, None)
            if c is not None:
                try:
                    c.close()
                except Exception:               # noqa: BLE001
                    pass


def lane_count():
    """并发通道数（至少 1 条）"""
    try:
        return max(1, int(CFG.get("lanes", 1)))
    except (TypeError, ValueError):
        return 1


def conn_slots():
    """需要预热的长连接条数 = 发枪通道 + 探针通道
    探针必须独占一条：http.client 的连接对象不是线程安全的，共用会串包"""
    n = lane_count()
    try:
        if float(CFG.get("probe_interval", 0) or 0) > 0:
            n += 1
    except (TypeError, ValueError):
        pass
    return n


def _get_conn(slot=0):
    """拿到（必要时新建）该通道的持久 HTTPS 连接；失败返回 None 让调用方退回短连接"""
    if not CFG.get("keepalive", True):
        return None
    with _CONN_LOCK:
        c = _CONNS.get(slot)
    if c is not None:
        return c
    try:
        c = http.client.HTTPSConnection(HOST, 443,
                                        timeout=float(CFG.get("conn_timeout") or TIMEOUT))
        c.connect()
    except Exception:                           # noqa: BLE001
        return None
    with _CONN_LOCK:
        old = _CONNS.get(slot)
        _CONNS[slot] = c
    if old is not None and old is not c:
        try:
            old.close()
        except Exception:                       # noqa: BLE001
            pass
    return c


def warm_connection(lanes=None, max_seconds=None):
    """★ 开抢前把所有通道的长连接预热好：DNS + TCP + TLS 提前做完，第一枪不浪费 200~400ms

    max_seconds: 预热最多允许花多少秒。★ 必须有上限 —— conn_timeout 默认 10s，
                 4 条通道顺序预热最坏能拖 40 秒，足以把整场开窗拖过去
                 （和"复校跑 27.8 秒"是同一类事故）。到点就停，用已就绪的通道，
                 没热好的通道开抢时按需懒连接即可。
    """
    if not CFG.get("keepalive", True):
        return False
    n = conn_slots() if lanes is None else max(1, int(lanes))
    t0 = time.time()
    with _CONN_LOCK:
        before = sum(1 for i in range(n) if _CONNS.get(i) is not None)
    ok = 0
    for i in range(n):
        _check_cancelled()
        if max_seconds is not None and (time.time() - t0) >= max_seconds:
            break
        if _get_conn(i) is not None:
            ok += 1
    if not ok:
        log("    · 长连接预热失败 → 开抢时走短连接（第一枪会慢一个握手）")
        return False
    cost = time.time() - t0
    reused = "全部复用" if before >= n else f"新建 {max(0, ok - before)} 条"
    extra = f"，{n - ok} 条未热好（开抢时按需连接）" if ok < n else ""
    log(f"    · HTTPS 长连接 {ok}/{n} 条就绪（{reused}），{cost * 1000:.0f}ms"
        + (f" / 预算 {max_seconds * 1000:.0f}ms" if max_seconds is not None else "")
        + f"，第一枪省掉握手{extra}")
    return True


def _send_conn(conn, pq, method, headers, body, slot=0):
    conn.putrequest(method, pq, skip_accept_encoding=True)
    for k, v in headers:
        conn.putheader(k, v)
    conn.putheader("Connection", "keep-alive")
    if body:
        conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    r = conn.getresponse()
    payload = r.read()
    if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
        payload = gzip.decompress(payload)
    if r.will_close or (r.headers.get("Connection") or "").lower() == "close":
        _drop_conn(slot)
    if r.status >= 400:
        raise HttpError(r.status, payload)
    return payload


def _send_urllib(url, method, headers, body):
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in headers:
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            payload = r.read()
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                payload = gzip.decompress(payload)
            return payload
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            if (e.headers.get("Content-Encoding") or "").lower() == "gzip":
                b = gzip.decompress(b)
        except Exception:                   # noqa: BLE001
            pass
        raise HttpError(e.code, b)


def _send(pq, url, method, headers, body, slot=0):
    """优先走该通道预热好的长连接；任何传输异常都自动退回 urllib 短连接"""
    if CFG.get("keepalive", True):
        conn = _get_conn(slot)
        if conn is not None:
            try:
                return _send_conn(conn, pq, method, headers, body, slot)
            except HttpError:
                raise
            except Exception:               # noqa: BLE001  连接被服务端掐了/半开
                _drop_conn(slot)
    _check_cancelled()
    return _send_urllib(url, method, headers, body)


def make_sign(params, raw_body=None):
    keys = sorted(params.keys())
    joined = "".join(f"{k}={params[k]}" for k in keys)
    if raw_body:
        joined += raw_body
    return hashlib.md5((SALT + joined + SALT).encode("utf-8")).hexdigest()


def api(path, params=None, data=None, method="GET", _retry=None, _gap=None, _slot=0,
        hdr=None):
    """统一请求入口。★ clienttime(毫秒) 使用【服务器时间】
    _slot: 并发通道号（决定用哪条长连接），多线程开抢时各通道互不干扰
    hdr:   显式请求头列表（apply 用原生桥头）；None = 默认 WebView 头
    """
    global REQ_COUNT
    if _retry is None:
        _retry = CFG["retry"]
    if _gap is None:
        _gap = CFG.get("retry_gap", 1.5)

    now = srv_now()
    # ★ iOS 指纹与参数差异（2026-11-02 iPhone 抓包实测）：
    #   appid=3114/clientver=12510；clienttime 毫秒(安卓为秒)；uuid=mid(安卓为'-')
    p = {
        "appid": "3114",
        "clientver": "12510",
        "clienttime": str(int(now * 1000)),
        "mid": ACC.get("mid", ""),
        "uuid": ACC.get("mid", ""),
        "dfid": ACC.get("dfid", ""),
        "srcappid": "2919",
        "userid": ACC.get("userid", ""),
        "token": ACC.get("token", ""),
        "from": "client",
    }
    if params:
        p.update({k: str(v) for k, v in params.items()})

    raw = None
    if data is not None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    p["signature"] = make_sign(p, raw)

    query = urllib.parse.urlencode(p)
    pq = PREFIX + path + "?" + query            # 长连接用（相对路径）
    url = BASE + pq                             # 短连接用（绝对地址）
    body = raw.encode("utf-8") if raw else None

    # ★ GET 走纯 WebView 头（实测能过签）；apply 由 hdr 传入原生桥头（复刻真机）
    if hdr is not None:
        headers = list(hdr)
    else:
        headers = [
            ("User-Agent", UA),
            ("Content-Type", "application/json; charset=utf-8"),
            ("Origin", "https://h5.kugou.com"),
            ("Referer", "https://h5.kugou.com/"),
            ("Accept", "*/*"),
            ("Accept-Encoding", "gzip"),
        ]

    last_err = None
    for attempt in range(_retry + 1):
        _check_cancelled()
        try:
            with _STATE_LOCK:                 # 多线程开抢时计数不丢
                REQ_COUNT += 1
            payload = _send(pq, url, method, headers, body, _slot)
            return json.loads(payload.decode("utf-8", "replace"))
        except HttpError as e:
            # 4xx/5xx 若带 JSON 业务体，直接交给上层判定（比如限流返回的 errcode）
            try:
                return json.loads(e.body.decode("utf-8", "replace"))
            except Exception:               # noqa: BLE001
                last_err = f"HTTP {e.code}: {e.body[:200].decode('utf-8', 'replace')}"
        except Exception as e:              # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
        if attempt < _retry:
            if _sleep_interruptible(_gap * (attempt + 1)):
                _check_cancelled()
    raise RuntimeError(f"{method} {path} 失败 -> {last_err}")


def api_burst(path, params=None, data=None, method="POST", slot=0, hdr=None):
    """开抢期专用：网络层只重试 1 次、间隔 50ms，绝不拖垮发枪栅格"""
    return api(path, params=params, data=data, method=method, _slot=slot, hdr=hdr,
               _retry=int(CFG.get("burst_retry", 1)),
               _gap=float(CFG.get("burst_retry_gap", 0.05)))


# ============================================================================
#  业务
# ============================================================================
def get_levels(slot=0):
    """档位表；★ 顺带用 server_time 继续收敛时钟偏移（不额外花请求）
    slot: 用哪条长连接（多线程时必须各用各的，http.client 连接不是线程安全的）"""
    global LAST_TIMES
    t0 = time.time()
    r = api("/youth/v1/withdraw/levels", _slot=slot)
    t1 = time.time()
    if r.get("status") != 1:
        raise RuntimeError(f"withdraw/levels 异常: {r.get('error') or r.get('errcode')}")
    d = r["data"]
    with _STATE_LOCK:                          # 探针线程与主线程可能同时收敛时钟
        _narrow_offset(d.get("server_time"), t0, t1)
        if d.get("times"):
            LAST_TIMES = d["times"]
    return d


def get_account():
    return api("/youth/v1/user/info")["data"]


def get_balance():
    """当前账号金币余额"""
    acc = get_account()
    return int((acc.get("account") or {}).get("balance_coins") or 0)


def check_window(d=None):
    """是否处于开放提现时段（★ 全部用服务器时间判断）
    返回 (within, msg, open_ts)
      within  : 是否正处窗口
      open_ts : within=True 时为本场开窗时刻(已过)；False 时为下一场开窗时刻
    """
    now = srv_now()
    h, m, s = bj_hms(now)
    times = (d or {}).get("times") or []
    hit = next((it for it in times if int(it.get("hour", -1)) == h), None)
    if not hit:
        nxt = next_open_ts(now)
        left = int(max(0, nxt - now))
        return (False,
                f"当前 {h:02d}:{m:02d}:{s:02d}(服务器) 不在提现时段 {eff_hours()}"
                f"，距 {fmt_bj(nxt, ms=False)} 开窗还有 {left // 60} 分 {left % 60} 秒",
                nxt)
    try:
        open_ts = float(hit.get("timestamp") or now)
    except (TypeError, ValueError):
        open_ts = now
    elapsed = (now - open_ts) / 60.0
    if elapsed > CFG["withdraw_window_min"]:
        nxt = next_open_ts(now)
        return (False,
                f"当前 {h:02d}:{m:02d} 已超出发放窗口({CFG['withdraw_window_min']}分钟)，"
                f"下场 {fmt_bj(nxt, ms=False)}",
                nxt)
    return True, f"{fmt_bj(now)}(服务器) 处于提现窗口（本场 {fmt_bj(open_ts, ms=False)} 开）", open_ts


def level_queue(d, balance=None):
    """返回本次要尝试提现的档位列表。
    ★ 排序优先级：
      1. level_priority 非空 → 完全按它给的金币数顺序排（未列出的档位排最后）。
         例：[50000, 100000, 10000, 5000] = 优先抢 5 元，抢不到再回落 10 元 → 1 元 → 0.5 元。
         注意：显式优先级【不受 can_apply/no_stock 影响】—— levels 快照里的 no_stock
         是几秒前的旧值，真机实测它常年为 true，不能拿它来决定顺序。
      2. 否则按 level_order：金额从大到小(desc) / 从小到大(asc)；同金额内 可申请 > 无库存。
    """
    lst = [x for x in (d.get("list") or [])
           if int(x.get("coins") or 0) >= CFG["min_coins"]]
    only = CFG.get("only_levels") or []
    if only:
        lst = [x for x in lst if int(x.get("coins") or 0) in only]
    if balance is not None and CFG.get("check_balance", True):
        lst = [x for x in lst if int(x.get("coins") or 0) <= balance]

    reverse = str(CFG.get("level_order", "desc")).lower() == "desc"
    tags = CFG.get("prefer_tags") or []
    prio = [int(c) for c in (CFG.get("level_priority") or [])]

    def rank(x):
        tag_pref = (tags.index(x.get("tag")) if x.get("tag") in tags else len(tags))
        coins = int(x.get("coins") or 0)
        if prio:
            p = prio.index(coins) if coins in prio else len(prio)
            return (p, tag_pref, -coins if reverse else coins)
        return (0 if x.get("can_apply") else 1, tag_pref, -coins if reverse else coins)

    lst.sort(key=rank)
    return lst


def level_mark(x):
    if x.get("can_apply"):
        return "可申请"
    if x.get("no_stock"):
        return "无库存"
    return "不可申请"


def build_body(lvl):
    coins = int(lvl.get("coins") or 0)
    money = coins / 10000.0                  # coin_rmb_rate = 10000
    body = {
        "openid": ACC.get("openid", ""),
        "nickname": ACC.get("nickname", ""),
        "total_fee": int(round(100 * money)),   # 单位：分
        "coins": coins,
        "channel": 3,
    }
    if lvl.get("level_id") is not None:
        body["level_id"] = lvl["level_id"]
    if int(lvl.get("type") or 0) == 1:
        body["coin_level"] = -1
    return body, coins, money


def build_tiers(d, balance=None):
    """★ 把档位做成"抢占队列"：10元 → 5元 → 1元 → 0.5元
    body 提前签好，开抢时只算 clienttime/signature（微秒级），不浪费时间。
    retries/stick_from: 该档收到 retry 类响应的次数与起始时刻（死磕 tier_stick_seconds 后才让位）
    """
    tiers = []
    for x in level_queue(d, balance):
        body, coins, money = build_body(x)
        tiers.append({
            "lvl": x, "body": body, "coins": coins, "money": money,
            "dead": False, "dead_why": "", "busy": 0, "done": False, "shots": 0,
            "retries": 0, "stick_from": None,
        })
    return tiers


def tier_plan(tiers):
    return " → ".join(f"{t['coins']}(≈{t['money']:.2f}元)" for t in tiers) or "(无)"


def classify(res):
    """★ 把响应分类（语义照搬官方 H5 的 errcode 分支 + 真机文案校正）：
      ok      提现成功
      retry   「活动火爆/请稍后重试」→ 限流，原地重打（31218 属于这一类！）
      suspect 2/10002 → 官方文案是「账号异常」，但真机高峰期实际回「系统繁忙，请稍后重试」
              且与 31218 混着出现，说明它也是网关限流码 → 先按 retry 打，
              由 run_burst 统计：只有【每一枪都是它】且累计到 fatal_confirm 次才判真风控。
              但若服务端文案里明确写了「账号异常/无法提现/封禁/实名」→ 立即升级 fatal。
      nostock 「该档位本时段已提完」→ 这一档真没了，降到下一档（31215）
      quota   「今天的提现额度已经用完啦」→ 全局额度没了，本账号收工（31203）
      daily   「您今天已提现，请明天再来吧」→ 今日次数用完，收工（31201/31205）
      fatal   停服/需要校验/参数错/登录态失效 → 立刻停手（8、10008、50019、20010、401…）
      neterr  完全没有响应（网络异常）→ 同档重试，超过 busy_retry 次才降档
    """
    if not res:
        return "neterr", "无响应(网络异常)", None
    if res.get("status") == 1:
        return "ok", "", res.get("errcode")

    raw = res.get("errcode")
    msg = str(res.get("error") or res.get("errmsg") or res.get("msg") or "")
    try:
        code = int(raw)
    except (TypeError, ValueError):
        code = raw

    hard_fatal = any(w and w in msg for w in (CFG.get("hard_fatal_keywords") or []))

    # 1) 官方 errcode 表优先（字符串/整数都认）
    emap = CFG.get("errcode_map") or {}
    hit = emap.get(code)
    if hit is None and isinstance(code, int):
        hit = emap.get(str(code))
    if hit:
        kind, why = hit
        text = msg or why
        if kind == "suspect" and hard_fatal:
            return "fatal", text, code      # 文案自己承认账号异常 → 别再浪费枪
        return kind, text, code

    # 2) 兼容旧配置：额外的"没货"码
    if code in (CFG.get("no_stock_errcodes") or []):
        return "nostock", msg or f"errcode={code}", code
    if code in (CFG.get("fatal_errcodes") or []):
        return ("fatal" if hard_fatal else "suspect"), msg or f"errcode={code}", code

    # 3) 文案兜底（未知码但文案很明确）
    if hard_fatal:
        return "fatal", msg, code
    for w in CFG.get("limit_keywords") or []:
        if w and w in msg:
            return "daily", msg, code
    for w in CFG.get("no_stock_keywords") or []:
        if w and w in msg:
            return "nostock", msg, code

    # 4) 未知码：官方 default 分支也是「提现失败，请稍后重试」→ 当限流重试
    return ("retry" if CFG.get("unknown_as_retry", True) else "neterr"), \
        (msg or f"errcode={code}"), code


def apply_withdraw(body, slot=0):
    _check_cancelled()
    # ★ 真机的 apply 走原生桥（WebACKGetData 通道），不是 WebView 头。
    #   ios_apply_style: native=复刻真机(默认) / webview=与GET一致(旧行为，已验证可达业务层)
    hdr = (ios_native_apply_headers()
           if str(CFG.get("ios_apply_style", "native")).lower() == "native" else None)
    return api_burst("/youth/v1/withdraw/apply", data=body, method="POST",
                     slot=slot, hdr=hdr)


# ============================================================================
#  ③ 开抢引擎：300ms 栅格 + 10→5→1→0.5 降级链
# ============================================================================
def run_burst(tiers, open_ts, balance=None, fire_at=None):
    """★ 开抢引擎 v1.0.0：齐射时刻表 + 多通道并发 + 全局发枪栅格。

    官方 H5 对 31218 的处理是弹「活动火爆，请稍后重试」—— 它是限流不是没货，
    所以这里对所有 retry 类响应一律原地重打，只有 31215(该档已提完) 才降级。
    lanes 条独立长连接并发跑，共用一条 request_interval 栅格：慢响应不再拖住节奏。

    ★ 为什么应该【在开窗之前】就调用本函数：齐射波次和栅格槽位全是绝对时刻，
      每条通道各自用 wait_precise 睡到自己的发枪点。这样"建时刻表 + 打印日志 +
      启动线程"的开销都发生在等待之前，不会把 T+000ms 的齐射挤到 T+3ms。
    open_ts : 本场开窗的服务器时间戳（还没到点就发出的枪，回"没货"不算数）
    fire_at : 第一枪的目标时刻（默认 open_ts - fire_lead_ms）
    """
    if not tiers:
        log("  · 没有可尝试的档位（余额不足 / 档位为空），先去刷金币")
        return 0, 0, "没有可提档位"

    interval = max(0.02, float(CFG.get("request_interval", 0.15)))
    lanes = lane_count()
    rounds = max(1, int(CFG.get("sweep_rounds", 8)))
    gap = max(0.05, float(CFG.get("stock_retry_gap", 0.2)))
    burst_seconds = float(CFG.get("burst_seconds", 30))
    lead = max(0.0, float(CFG.get("fire_lead_ms", 0)) / 1000.0)
    t_first = open_ts - lead if fire_at is None else float(fire_at)
    deadline = max(open_ts, srv_now()) + burst_seconds
    max_req = int(CFG.get("max_requests", 200))
    busy_retry = max(1, int(CFG.get("busy_retry", 2)))
    stick = max(0.0, float(CFG.get("tier_stick_seconds", 1.2)))
    spread = str(CFG.get("target_mode", "spread")).lower() == "spread"
    fatal_confirm = max(2, int(CFG.get("fatal_confirm", 8)))
    pre_open_slack = max(0.0, float(CFG.get("pre_open_slack_ms", 30)) / 1000.0)
    backoff_on = bool(CFG.get("throttle_backoff", True))
    ladder = sorted((int(n), float(s)) for n, s in (CFG.get("backoff_ladder") or []))

    st = {                                     # 跨线程共享状态
        "tiers": tiers, "reqs": 0, "applied": 0, "coins": 0, "balance": balance,
        "stop": False, "reason": "档位都被抢空（无库存）",
        "next_slot": t_first, "rnd": 1, "refreshing": False,
        "rr": 0,                               # spread 模式的轮换游标
        "suspect": 0, "failed": 0, "suspect_code": None,
        "opened": False,                       # 第一枪是否已打出（用来打印"▶ 开抢"）
        "makeup": [],                          # [(补发时刻, coins)]：打在开窗前的枪要到点补一发
        "t_streak": 0, "t_step": 0,            # 限流退避：连续限流码计数 / 已播报的档位
    }
    lock = threading.Lock()

    # ---- 齐射时刻表：把"哪一档在开窗后第几毫秒发出"排成绝对时间 ----
    def build_waves():
        plan = CFG.get("volley") or []
        rep = float(CFG.get("volley_repeat_ms", 0) or 0) / 1000.0
        fill = bool(CFG.get("volley_fill_lanes", True))
        horizon = open_ts + burst_seconds
        alive = {t["coins"] for t in tiers if not t["dead"] and not t["done"]}

        def norm(cl):
            """规整一波：剔除不存在的档位，再按需用最高优先档补满空闲通道。
            固定只抢 1 元时，这一波才会变成 [10000]*lanes → 所有通道同时打同一档。"""
            q = [int(c) for c in (cl or []) if int(c) in alive]
            if not q:
                # 计划里的档位全被 only_levels 过滤掉了 → 退回当前最高优先档，
                # 免得手改了 only_levels 却忘了改 volley 时整场没有齐射。
                top = next((t["coins"] for t in tiers
                            if not t["dead"] and not t["done"]), None)
                if top is None:
                    return []
                q = [top]
            if fill and q and len(q) < lanes:
                q = q + [q[0]] * (lanes - len(q))
            return q

        out = []
        if rep > 0:
            k = 0
            while open_ts + k * rep <= horizon and k < 2000:
                for off_ms, cl in plan:
                    ts = open_ts + k * rep + float(off_ms) / 1000.0
                    q = norm(cl)
                    if q and ts <= horizon:
                        out.append([ts, q])
                k += 1
        else:
            for off_ms, cl in plan:
                q = norm(cl)
                if q:
                    out.append([open_ts + float(off_ms) / 1000.0, q])
        out.sort(key=lambda w: w[0])
        return out

    waves = build_waves()
    st["wave_i"] = 0

    def wave_txt(cl):
        """一波的可读描述：同一档打多枪就写成 '1元×3 枪'"""
        if len(set(cl)) == 1:
            return f"{cl[0] / 10000:g}元 × {len(cl)} 枪"
        return "/".join(f"{c / 10000:g}元" for c in cl)

    if waves:
        # 常规栅格从最后一波之后接着排，别和齐射抢时间片
        st["next_slot"] = max(st["next_slot"], waves[-1][0] + interval)
        desc = "；".join(f"T+{(ts - open_ts) * 1000:.0f}ms 同时打 " + wave_txt(cl)
                         for ts, cl in waves[:6])
        need = max(len(cl) for _, cl in waves)
        log(f"  · 齐射计划：{desc}" + ("…" if len(waves) > 6 else "")
            + f"（共 {len(waves)} 波 / 单波最多 {need} 发）")
        if lanes < need:
            log(f"    ! 通道数 {lanes} < 单波发数 {need} → 这一波只能依次发出，"
                f"要真正同时开火请加 --lanes={need}")
    if CFG.get("only_levels"):
        log(f"  · 只提档位：{'/'.join(f'{int(c) / 10000:g}元' for c in CFG['only_levels'])}"
            f" —— 其余档位一律不碰")
    log(f"  · 开抢参数：{lanes} 通道并发 / 全局间隔 {interval * 1000:.0f}ms"
        f"（≈{1.0 / interval:.1f} 枪/秒）/ "
        f"{'全档轮换(spread)' if spread else f'同档死磕 {stick:g}s'} / 最多 {rounds} 轮 / "
        f"限时 {burst_seconds:g}s / 上限 {max_req} 枪")

    # ------------------------------------------------------------------ 调度
    def _pick_tier():
        """选下一档（★ 调用方必须已持有 lock）：跳过已判死/已成功/已死磕够久的；
        全都磕满一轮就重置回最高优先档。spread 模式下在活档之间轮换。"""
        live = [t for t in st["tiers"] if not t["dead"] and not t["done"]]
        if not live:
            return None
        now = srv_now()
        avail = [t for t in live
                 if not (stick and t["stick_from"] and now - t["stick_from"] > stick)]
        if not avail:                      # 每档都磕满 stick 秒了 → 重新从最高优先档开始
            for t in live:
                t["stick_from"] = None
                t["retries"] = 0
            log("  · 各档均已死磕满一轮（全是限流），回到最高优先档重新开始")
            avail = live
        if spread:
            i = st["rr"] % len(avail)
            st["rr"] += 1
            return avail[i]
        return avail[0]

    def target_tier():
        with lock:
            return _pick_tier()

    def _eff_interval():
        """随连续限流数放大的栅格间隔（★ 调用方必须已持有 lock）。
        真机实证：150ms 机枪节奏会让按用户限流全程踩死；10 秒一发的
        人类节奏反而能穿（App 吃 10002 后 10 秒原样重发即提现成功）。"""
        gap_eff = interval
        if backoff_on:
            step = 0
            for i, (th, secs) in enumerate(ladder):
                if st["t_streak"] >= th:
                    step = i + 1
                    gap_eff = max(gap_eff, secs)
            if step > st["t_step"]:
                st["t_step"] = step
                log(f"  · 连续 {st['t_streak']} 个限流码 → 栅格降速到 {gap_eff:g}s/枪"
                    f"（真机实证：等一等再打成功率更高，机枪节奏必被限流）")
            elif step < st["t_step"]:
                st["t_step"] = step
        return gap_eff

    def take_shot():
        """领一次发枪任务，返回 (fire_at, tier)。优先级：
        ① 补发队列（打在开窗前、被"不算数"保护吸收掉的枪 → 到点必须补回来，
           否则校时偏早时整场最值钱的 T+0 齐射就白扔了）
        ② 齐射波次：同一波里的多个档位被不同通道分别领走，各自 wait 到
           【同一个绝对时刻】再一起开火 —— 这才是真正的"同时发送"
        ③ 常规栅格：波次排完后接着按 request_interval 压"""
        with lock:
            if st["stop"] or st["reqs"] >= max_req or srv_now() >= deadline:
                return None, None
            while st["makeup"]:
                ts, coins = st["makeup"].pop(0)
                t = next((x for x in st["tiers"] if x["coins"] == coins
                          and not x["dead"] and not x["done"]), None)
                if t is not None:
                    ts = max(ts, srv_now())
                    # 补发是插队的，把栅格起点推后，别让下一枪贴着它发（守住投递速率）
                    st["next_slot"] = max(st["next_slot"], ts + interval)
                    return ts, t
            while st["wave_i"] < len(waves):
                ts, q = waves[st["wave_i"]]
                while q:
                    coins = q.pop(0)
                    t = next((x for x in st["tiers"] if x["coins"] == coins
                              and not x["dead"] and not x["done"]), None)
                    if t is not None:
                        return ts, t
                st["wave_i"] += 1
            now = srv_now()
            slot = st["next_slot"]
            if slot < now:                     # 栅格落后了 → 立刻发，并重新对齐
                slot = now
            st["next_slot"] = slot + _eff_interval()
            return slot, _pick_tier()

    def lower_tier(coins):
        with lock:
            return next((x for x in st["tiers"]
                         if not x["dead"] and not x["done"] and x["coins"] < coins), None)

    def all_dead():
        with lock:
            return all(t["dead"] or t["done"] for t in st["tiers"])

    def stopping():
        with lock:
            return (_cancelled() or _expired() or st["stop"]
                    or srv_now() >= deadline or st["reqs"] >= max_req)

    # ------------------------------------------------------------ 刷新库存重抢
    def refresh_round():
        """全部档位判死 → 刷新库存重抢。gap 只有 0.2s：整点后几秒就定生死，睡不起。
        返回 True 表示可以继续抢，False 表示本账号该收工。"""
        with lock:
            if st["stop"]:
                return False
            if st["refreshing"]:               # 别的通道正在刷新，等它
                return True
            st["refreshing"] = True
            if st["rnd"] >= rounds:
                st["stop"] = True
                st["reason"] = f"已刷新 {st['rnd']} 轮仍全无货"
                st["refreshing"] = False
                return False
            rnd = st["rnd"]

        wait_precise(srv_now() + gap)
        if _cancelled() or _expired():
            return False
        if srv_now() >= deadline:
            with lock:
                st["stop"] = True
                st["reason"] = f"开抢限时 {burst_seconds:g}s 已到"
                st["refreshing"] = False
            return False
        try:
            d = get_levels()
        except Exception as e:                 # noqa: BLE001
            log(f"  ! 档位刷新失败: {e}")
            with lock:
                st["refreshing"] = False
            return True
        done_cnt = int(d.get("day_apply_count") or 0)
        max_cnt = int(d.get("max_apply_count") or 1)
        if done_cnt >= max_cnt:
            with lock:
                st["stop"] = True
                st["reason"] = f"今日提现次数已用满 {done_cnt}/{max_cnt}"
                st["refreshing"] = False
            log(f"  · {st['reason']}，停止")
            return False
        if CFG.get("check_balance", True):
            try:
                nb = get_balance()
                if nb is not None:
                    with lock:
                        st["balance"] = nb
            except Exception:                  # noqa: BLE001
                pass
        with lock:
            bal_now = st["balance"]
        done_coins = {t["coins"] for t in st["tiers"] if t["done"]}
        fresh = build_tiers(d, bal_now)
        for t in fresh:
            if t["coins"] in done_coins:
                t["done"] = True
        with lock:
            st["rnd"] = rnd + 1
            if not fresh or all(t["dead"] or t["done"] for t in fresh):
                st["stop"] = True
                st["reason"] = "刷新后已无可提档位（余额不足或全部判死）"
                st["refreshing"] = False
                return False
            st["tiers"] = fresh
            st["next_slot"] = srv_now()
            st["refreshing"] = False
            plan = "、".join(str(t["coins"]) for t in fresh if not t["dead"] and not t["done"])
            new_rnd = st["rnd"]
        warm_connection()                      # 含探针通道
        log(f"  ── 第 {new_rnd}/{rounds} 轮 · 刷新后抢占序列 {plan or '(无)'} ──")
        return True

    # -------------------------------------------------------------- 结果处理
    def handle(t, kind, msg, code, res, shot_at):
        """处理一枪的结果。返回 True = 本账号收工"""
        coins, money = t["coins"], t["money"]
        rd = (res or {}).get("data") if isinstance(res, dict) else None
        rd = rd if isinstance(rd, dict) else {}

        if kind == "ok":
            tip = str(rd.get("tip") or (res or {}).get("tip") or "提现申请已提交")
            with lock:
                st["applied"] += 1
                st["t_streak"] = 0
                st["t_step"] = 0
                st["coins"] += coins
                t["done"] = True
                if rd.get("balance_coins") is not None:
                    try:
                        st["balance"] = int(rd["balance_coins"])
                    except (TypeError, ValueError):
                        pass
                if CFG.get("stop_after_success", True):
                    st["stop"] = True
                    st["reason"] = "已成功提现"
            log(f"    ✓ 提现申请已受理（到账未核验）! {tip}  (剩余 {rd.get('balance_coins', '?')} 金币 "
                f"/ 耗时 {(srv_now() - shot_at) * 1000:.0f}ms)")
            return bool(CFG.get("stop_after_success", True))

        if kind == "daily":
            with lock:
                st["stop"] = True
                st["reason"] = f"今日已提现（{msg}）"
            log(f"    · {msg} (errcode={code}) → 今日次数已用完，收工")
            return True

        if kind == "quota":
            with lock:
                st["stop"] = True
                st["reason"] = f"今日提现额度已用完（{msg}）"
                for x in st["tiers"]:
                    x["dead"] = True
            log(f"    ✗ {msg} (errcode={code}) → 全局额度用完，收工")
            return True

        if kind == "fatal":
            with lock:
                st["stop"] = True
                st["reason"] = f"致命错误 {code}：{msg}"
            log(f"    ✗ 致命错误 {msg} (errcode={code}) → 停止本账号，别再打了")
            return True

        # ---- retry / suspect / nostock / neterr：先看这枪是不是打在开窗前 ----
        #   留 pre_open_slack 容差：请求要飞行约 RTT/2 才到服务器，T-20ms 发出的枪
        #   实际是 T+25ms 被处理的。不留容差，T+0 齐射会被亚毫秒抖动误判成"开窗前"。
        if shot_at < open_ts - pre_open_slack:
            with lock:
                t["busy"] = 0
                t["stick_from"] = None
                st["makeup"].append((open_ts, coins))   # ★ 到点补一发，别白扔这一档
            log(f"    · {msg} (errcode={code}) —— 这枪在开窗前 "
                f"{(open_ts - shot_at) * 1000:.0f}ms 发出，额度未放，"
                f"已排入补发队列（开窗时刻补打 {coins}）")
            return False

        # ---- 可疑码(2/10002)：官方文案是"账号异常"，真机高峰期却回"系统繁忙，请稍后重试"
        #      且与 31218 混着出现 → 只有【连续 fatal_confirm 枪都是它】才判真风控
        if kind == "suspect":
            with lock:
                st["suspect"] += 1
                streak = st["suspect"]
            if streak >= fatal_confirm:
                with lock:
                    st["stop"] = True
                    st["reason"] = f"账号疑似被风控（连续 {streak} 枪都是 errcode={code}）：{msg}"
                log(f"    ✗ 连续 {streak} 枪全是 errcode={code}（{msg}），"
                    f"不是限流是风控 → 停止本账号")
                return True
            log(f"    ↻ {msg} (errcode={code}) → 按限流处理，继续打 {coins}"
                f"（可疑码连续 {streak}/{fatal_confirm} 次）")
            kind = "retry"
        else:
            with lock:
                st["suspect"] = 0            # 混进了别的失败码 → 说明不是纯风控，重新数

        if kind == "retry":
            with lock:
                t["retries"] += 1
                if t["stick_from"] is None:
                    t["stick_from"] = shot_at
                n = t["retries"]
                st["t_streak"] += 1            # ★ 限流退避计数（suspect 已并入 retry）
                streak = st["t_streak"]
            gap_next = interval
            if backoff_on:
                for th, secs in ladder:
                    if streak >= th:
                        gap_next = max(gap_next, secs)
            log(f"    ↻ {msg} (errcode={code}) → 限流不是没货，{gap_next * 1000:.0f}ms 后"
                f"继续打 {coins}（该档已磕 {n} 次 / 限流连 {streak}）")
            return False

        if kind == "nostock":
            with lock:
                t["dead"] = True
                t["dead_why"] = msg or f"errcode={code}"
                st["t_streak"] = 0             # 没货≠限流 → 退避计数清零
                st["t_step"] = 0
            nxt = lower_tier(coins)
            log(f"    ✗ {msg} (errcode={code}) → {coins}(≈{money:.2f}元) 本时段已提完，"
                + (f"降级到 {nxt['coins']}(≈{nxt['money']:.2f}元)" if nxt else "已无更低档位"))
            return False

        # neterr：完全没响应（网络异常），磕满 busy_retry 次才让位
        with lock:
            t["busy"] += 1
            over = t["busy"] >= busy_retry
            if over:
                t["dead"] = True
                t["dead_why"] = f"连续 {t['busy']} 次网络异常"
            n = t["busy"]
        nxt = lower_tier(coins)
        if over:
            log(f"    ✗ 连续 {n} 次网络异常 → 暂时放弃 {coins}"
                + (f"，转 {nxt['coins']}" if nxt else "，已无更低档位"))
        else:
            log(f"    ! 网络异常({msg}) → 继续打 {coins}（{n}/{busy_retry}）")
        return False

    # ------------------------------------------------------------ 通道工作线程
    # ------------------------------------------------------------ 档位探针
    probe_gap = float(CFG.get("probe_interval", 0) or 0)
    probe_slot = lanes                       # 独占第 lanes 号连接，不与发枪通道共用

    def prober():
        """开抢途中定期重读 levels 快照，把 can_apply=true 的档提到最前面。
        为什么需要：开抢前 4 秒读到的快照里四档常常全是"无库存"，而整点后几秒
        低档位就会变成"可申请"（12:00 那场的日志就是这样）—— 不重读就只能盲打。
        只做"提权"，绝不因为快照说无库存就把档位判死（快照本身是滞后的）。"""
        nxt = max(open_ts, srv_now()) + probe_gap   # 开窗前保持静默，不白发请求
        while not stopping():
            now = srv_now()
            if now >= deadline:
                return
            if now < nxt:
                time.sleep(min(0.05, max(0.0, nxt - now)))
                continue
            nxt = now + probe_gap
            try:
                d = get_levels(slot=probe_slot)
            except Exception as e:             # noqa: BLE001
                log(f"    · [探针] 档位快照读取失败: {e}")
                continue
            fresh = {}
            for x in (d.get("list") or []):
                try:
                    fresh[int(x.get("coins") or 0)] = x
                except (TypeError, ValueError):
                    pass
            with lock:
                if st["stop"]:
                    return
                for t in st["tiers"]:
                    x = fresh.get(t["coins"])
                    if x is not None:
                        t["lvl"] = x          # body 只依赖 coins，无需重建
                before = [t["coins"] for t in st["tiers"]]
                st["tiers"].sort(key=lambda t: 0 if t["lvl"].get("can_apply") else 1)
                after = [t["coins"] for t in st["tiers"]]
                avail = [t["coins"] for t in st["tiers"] if t["lvl"].get("can_apply")]
                st["rr"] = 0                  # spread 轮换从头开始，先打刚提权的档
            if before != after:
                log(f"    · [探针] 可申请档位 {avail or '(无)'} → 优先序调整为 "
                    + "、".join(str(c) for c in after))
            else:
                log(f"    · [探针] 快照无变化（可申请 {avail or '(无)'}）")

    def worker(slot_id):
        tag = f"通道{slot_id + 1}"
        while not stopping():
            fire_at, t = take_shot()
            if fire_at is None:              # 收工 / 到上限 / 超时
                return
            if t is None:                    # 档位全判死 → 刷新库存重抢
                if not refresh_round():
                    return
                continue
            if fire_at - srv_now() > 0.0015:
                wait_precise(fire_at)        # ★ 齐射：各通道都等到同一个绝对时刻才开火
            if stopping():                   # 等待期间已成功/已收工 → 这一枪不必再发
                return
            shot_at = srv_now()
            with lock:
                st["reqs"] += 1              # 真发出去了才计数（领到槽位又放弃的不算）
                req_no = st["reqs"]
                t["shots"] += 1              # busy 只由 handle() 维护，这里不能清零
                first = not st["opened"]
                st["opened"] = True
            if first:
                log(f"  ▶ {fmt_bj(shot_at)} 开抢！（目标 {fmt_bj(fire_at)}，"
                    f"触发偏差 {(shot_at - fire_at) * 1000:+.1f}ms）")
            log(f"  → [{fmt_bj(shot_at)}] 第{req_no}枪 [{tag}] 提现 {t['coins']} 金币 "
                f"≈ {t['money']:.2f} 元 ({level_mark(t['lvl'])})")
            try:
                if stopping():
                    return
                res = apply_withdraw(t["body"], slot=slot_id)
            except (WithdrawCancelled, WithdrawExpired):
                return
            except Exception as e:             # noqa: BLE001
                res = None
                log(f"    ! [{tag}] 请求异常: {e}")
            kind, msg, code = classify(res)
            if handle(t, kind, msg, code, res, shot_at):
                return

    log(f"  ── 第 1/{rounds} 轮 · 抢占序列 "
        + "、".join(str(t["coins"]) for t in tiers) + " ──")
    threads = [threading.Thread(target=worker, args=(i,), daemon=True,
                                name=f"wd-lane{i}") for i in range(lanes)]
    probe_th = None
    if probe_gap > 0:
        probe_th = threading.Thread(target=prober, daemon=True, name="wd-probe")
        probe_th.start()
    for th in threads:
        th.start()
    for th in threads:
        # 等已发请求返回后才允许切换账号，避免后台线程读到下一账号的全局凭据。
        th.join()
    if probe_th is not None:
        probe_th.join()

    with lock:
        if not st["stop"]:
            if _cancelled():
                st["reason"] = "已停止后台守候"
            elif _expired():
                st["reason"] = "已达到守候时限"
            elif srv_now() >= deadline:
                st["reason"] = f"开抢限时 {burst_seconds:g}s 已到"
            elif st["reqs"] >= max_req:
                st["reason"] = f"已达单场上限 {max_req} 枪"
        applied, coins_won, reason, reqs = st["applied"], st["coins"], st["reason"], st["reqs"]

    if applied:
        log(f"  ── 本次共发 {reqs} 枪（{lanes} 通道），成功提现 {applied} 笔，"
            f"合计 {coins_won} 金币（{coins_won / 10000.0:.2f} 元）──")
    else:
        log(f"  ── 本次共发 {reqs} 枪（{lanes} 通道），没有成功提现：{reason} ──")
    return applied, coins_won, reason


def prepare_tiers(d=None, balance=None, tag="准备"):
    """开抢前的最后准备：最新档位 + 最新余额 + 抢占序列"""
    if d is None:
        d = get_levels()
    if balance is None and CFG.get("check_balance", True):
        try:
            balance = get_balance()
        except Exception as e:             # noqa: BLE001
            log(f"    ! 余额查询失败（将不按余额过滤）: {e}")
    tiers = build_tiers(d, balance)
    done_cnt = int(d.get("day_apply_count") or 0)
    max_cnt = int(d.get("max_apply_count") or 1)
    log(f"    · [{tag}] 今日已提 {done_cnt}/{max_cnt} 次，余额 {balance} 金币"
        if balance is not None else f"    · [{tag}] 今日已提 {done_cnt}/{max_cnt} 次")
    log(f"    · [{tag}] 抢占序列：{tier_plan(tiers)}")
    if not tiers:
        log("    ! 没有「余额够」的档位，先去刷金币")
    return tiers, balance, d


# ============================================================================
#  ② 定点守候：等到「开窗 - 200ms」再开抢
# ============================================================================
def timed_fire(open_ts, balance=None):
    """定点守候流程：粗等 → T-prep 做最后准备 → 精确守候 → T-lead 开抢"""
    _check_cancelled()
    lead = max(0.0, float(CFG.get("fire_lead_ms", 50)) / 1000.0)
    prep = max(0.5, float(CFG.get("prep_before_fire", 3.0)))

    left = open_ts - srv_now()
    log(f"  · 定点守候：目标 {fmt_bj(open_ts, ms=False)}（服务器时间），"
        f"距现在 {left:.1f}s → 将在 {fmt_bj(open_ts - lead)} 发出第一枪（提前 {lead * 1000:.0f}ms）")

    # ---- 1. 粗等到 T-prep（期间不发请求）----
    prep_at = open_ts - prep
    if srv_now() < prep_at:
        log(f"  · 守候中…（{fmt_bj(prep_at)} 起做最后准备，期间静默不发请求）")
        late = wait_precise(prep_at)
        _check_cancelled()
        log(f"  · 进入准备阶段（守候偏差 {late * 1000:+.1f}ms）")

    # ---- 2. 最后准备：复校时间 + 拉最新档位/余额 + 预热长连接 ----
    #   ★ 复校必须有硬时间预算：真机 19:56 那场没设上限，14 次采样撞上网关变慢，
    #     一口气跑了 27.8 秒，把 20:00:00 的开窗整个拖过去（晚了 23 秒才开第一枪）。
    #     这里按"离 开窗-lead 还剩多少时间"反推，并预留 prep_reserve_seconds 给
    #     后面的 prepare_tiers + warm_connection。
    budget = open_ts - srv_now()
    reserve = max(0.2, float(CFG.get("prep_reserve_seconds", 1.2)))
    resync_budget = min(float(CFG.get("sync_budget_seconds", 1.5)), budget - reserve)
    if CFG.get("resync_before_fire", True) and resync_budget < 0.6:
        log(f"    · 离开窗只剩 {budget * 1000:.0f}ms，跳过复校（沿用已校准的偏移）")
        resync_budget = 0.0
    if resync_budget >= 0.6:
        _t0 = time.time()
        off, unc, d = sync_server_time(samples=CFG.get("sync_samples_fast", 2),
                                      quiet=True, fresh=False, budget=resync_budget)
        _cost = time.time() - _t0
        if d is None:
            log(f"    ! 开抢前复校失败（耗时 {_cost * 1000:.0f}ms），沿用已有偏移")
            try:
                d = get_levels()
            except Exception as e:         # noqa: BLE001
                log(f"  ! 档位查询失败: {e}")
                return _withdraw_result(reason=f"档位查询失败：{e}", status="failed")
        else:
            log(f"    · 开抢前复校：偏移 {off * 1000:+.0f}ms"
                + (f"，不确定度 ±{unc * 1000:.0f}ms" if unc else "")
                + f"（耗时 {_cost * 1000:.0f}ms / 预算 {resync_budget * 1000:.0f}ms）")
            if _cost > resync_budget + 0.5:
                log(f"    ! 复校超预算 {(_cost - resync_budget) * 1000:.0f}ms（单次请求卡住所致）"
                    f" —— 已强制截断，不耽误开窗")
        # 偏移更新后重算开窗时刻（同一场，只是更准）
        new_ts = next_open_ts()
        if abs(new_ts - open_ts) < 120:
            open_ts = new_ts
    else:
        try:
            d = get_levels()
        except Exception as e:             # noqa: BLE001
            log(f"  ! 档位查询失败: {e}")
            return _withdraw_result(reason=f"档位查询失败：{e}", status="failed")

    tiers, balance, d = prepare_tiers(d, balance, tag="T-准备")
    if not tiers:
        return _withdraw_result(reason="没有可提档位（余额不足或不在所选档位中）", status="pending")
    quota = _daily_limit(d)
    if quota:
        return quota
    _check_cancelled()
    # ★ 预热同样要有硬上限：conn_timeout=10s，4 条通道最坏能拖 40 秒。
    #   必须在 T-lead 之前 150ms 收手，剩下的交给开抢时按需懒连接。
    _warm_left = (open_ts - lead - srv_now()) - 0.15
    warm_connection(max_seconds=max(0.3, min(
        float(CFG.get("warm_budget_seconds", 2.0)), _warm_left)))

    # ---- 3. 交给 run_burst：由每条通道各自精确睡到自己的发枪时刻 ----
    #   ★ 刻意不在这里 wait_precise 完再调 run_burst：那样"建齐射时刻表 + 打日志 +
    #     起线程"的几毫秒开销会把 T+000ms 的齐射挤到 T+3ms 之后。
    #   提前量默认 0（正好打在开窗那一刻）；额度是开窗后才放的，早发必然空放。
    unc = time_uncertainty()
    if unc is not None and unc > 0.5:
        log(f"    ! 提醒：校时不确定度 ±{unc * 1000:.0f}ms 偏大，齐射落点可能偏差较多"
            f" → 可在配置里用「提前开抢毫秒数」微调")
    elif unc is not None and unc > 0.02:
        log(f"    · 校时不确定度 ±{unc * 1000:.0f}ms → 齐射实际落点在 "
            f"T{-unc * 1000:+.0f}~T{unc * 1000:+.0f}ms 之间"
            f"（偏早的那几枪由『开窗前不算数』保护吸收，不会浪费档位）")
    fire_at = open_ts - lead
    if srv_now() > fire_at:
        log(f"    ! 准备阶段耗时过长，已错过最佳开枪点 {(srv_now() - fire_at) * 1000:.0f}ms"
            f" → 建议把定时任务提前 1~2 分钟启动（脚本会静默守候到点，不会白发请求）")
    else:
        log(f"  · 通道已就位，将在 {fmt_bj(fire_at)} 开抢"
            f"（距现在 {(fire_at - srv_now()) * 1000:.0f}ms，各通道自行精确守候）")
    _check_cancelled()
    _report("running", "开窗准备完成，正在尝试提现申请", open_ts)
    return _withdraw_result(*run_burst(tiers, open_ts, balance, fire_at=fire_at))


def immediate_fire(open_ts, balance=None):
    """已在窗口内（或 --force）：不再等，立刻按同一套降级链开抢"""
    _check_cancelled()
    try:
        d = get_levels()
    except Exception as e:                 # noqa: BLE001
        log(f"  ! 档位查询失败: {e}")
        return _withdraw_result(reason=f"档位查询失败：{e}", status="failed")
    tiers, balance, d = prepare_tiers(d, balance, tag="窗口内")
    quota = _daily_limit(d)
    if quota:
        return quota
    if not tiers:
        return _withdraw_result(reason="没有可提档位（余额不足或不在所选档位中）", status="pending")
    _check_cancelled()
    warm_connection()
    # 已经过点了，open_ts 取"现在"，这样"无货"立刻生效降档
    _check_cancelled()
    _report("running", "处于提现窗口，正在尝试提现申请", open_ts)
    return _withdraw_result(*run_burst(tiers, min(open_ts or srv_now(), srv_now()), balance))


def _withdraw_result(applied=0, coins=0, reason="", status=None, next_open=None):
    applied, coins = int(applied), int(coins)
    if status is None:
        status = ("submitted" if applied else "stopped" if _cancelled() else "expired" if _expired() else
                  "blocked" if "致命错误" in reason or "风控" in reason else "pending")
    return {"ok": applied > 0, "success": applied > 0, "applied": applied, "coins": coins,
            "status": status, "reason": reason, "next_open_ts": next_open,
            "payout_verified": False}


def _next_day_open():
    now = srv_now()
    day0 = int((now + 8 * 3600) // 86400) * 86400 - 8 * 3600
    return day0 + 86400 + min(eff_hours()) * 3600


def _daily_limit(d):
    done = int(d.get("day_apply_count") or 0)
    maximum = int(d.get("max_apply_count") or 1)
    if done >= maximum:
        reason = f"今日提现次数已用满 {done}/{maximum}，本轮未新增提现"
        log("  · " + reason)
        return _withdraw_result(reason=reason, status="daily_limit", next_open=_next_day_open())
    return None


def do_withdraw_all(force=False, wait_for_window=True):
    """主流程：校时 → 判时段 → (定点守候 | 立刻开抢)"""
    # ---- 0. 服务器时间对齐（采样请求顺带把档位带回来）----
    _check_cancelled()
    off, rtt, d = sync_server_time()
    log_time_sync(off, rtt)
    if d is None:
        try:
            d = get_levels()
        except Exception as e:             # noqa: BLE001
            log(f"  ! 档位查询失败: {e}")
            return _withdraw_result(reason=f"档位查询失败：{e}", status="failed")
    _check_cancelled()
    quota = _daily_limit(d)
    if quota:
        return quota

    # ---- 1. 余额 ----
    balance = None
    if CFG.get("check_balance", True):
        try:
            balance = get_balance()
            log(f"  余额 : {balance} 金币（≈ {balance / 10000.0:.2f} 元）")
        except Exception as e:             # noqa: BLE001
            log(f"  ! 余额查询失败（将不按余额过滤）: {e}")

    # ---- 2. 时段判断（服务器时间）----
    within, why, open_ts = check_window(d)
    log(f"  {why}")

    if within or force:
        if force and not within:
            log("  · --force：无视时段，立刻开抢")
        return immediate_fire(open_ts, balance)

    # ---- 3. 不在窗口：把下一场交给适配层的可取消后台守候 ----
    left = (open_ts - srv_now()) if open_ts else None
    pre = max(0, int(CFG.get("pre_open_seconds", 0)))
    if left is None:
        return _withdraw_result(reason="无法确定下一场开窗时间", status="failed")
    if not wait_for_window or left > pre:
        log(f"  · 距下一场开窗 {int(left) // 60} 分 {int(left) % 60} 秒"
            "，本轮尚未发起提现申请")
        return _withdraw_result(reason=why, status="waiting", next_open=open_ts)
    return timed_fire(open_ts, balance)


# ============================================================================
#  福利签到适配层
# ============================================================================
NAME = "酷狗概念版提现"
SUPPORTS_STOP = True
RUN_LABEL = "开始后台守候"
GROUP = "音乐"
DESCRIPTION = "酷狗概念版 iOS 提现：定点守候开窗、多通道齐射抢档位（默认只抢 1 元档）。"
ADS_REMOVED: list[str] = []
NOTES = [
    "账号格式：备注#token#userid#openid#nickname（每行一个，iOS 抓包的 h5 开头 token）。",
    "优先点「微信扫码登录」，用提现所用的微信确认后自动保存登录态与 openid；已有账号也可点「微信扫码补全授权」，保留原 token。",
    "提现窗口为每天 0/8/12/16/20 点（北京时间）；开启后台持续守候后，不论距下一场多久都会静默等待，可随时停止。程序退出后守候随之停止。",
    "档位填金币数，逗号分隔：10000=1 元、5000=0.5 元、50000=5 元、100000=10 元；留空=全部档位。",
]

FIELDS = [
    {"key": "accounts", "label": "账号（每行一个：备注#token#userid#openid#nickname）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "iPhone1#h5414...token#2608203848#openid#昵称"},
    {"key": "wechat_auth", "label": "微信授权（每行：userid#openid#昵称，昵称可省略）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "678586400#微信授权返回的openid#昵称",
     "help": "可点「微信扫码补全授权」自动保存，也支持填写 userid#openid。无需重填 token，留空保存保留已存授权。"},
    {"key": "only_levels", "label": "只抢这些档位（金币数，逗号分隔）", "type": "text", "default": "10000"},
    {"key": "lanes", "label": "并发通道数", "type": "int", "default": 3},
    {"key": "fire_lead_ms", "label": "提前开抢毫秒数", "type": "int", "default": 0},
    {"key": "request_interval", "label": "发枪间隔（秒）", "type": "float", "default": 0.15},
    {"key": "pre_open_seconds", "label": "距开窗多少秒内就地守候", "type": "int", "default": 300},
    {"key": "guard_enabled", "label": "后台持续守候下一场提现", "type": "bool", "default": True},
    {"key": "guard_hours", "label": "守候最长小时数（0=持续守候）", "type": "float", "default": 0},
    {"key": "guard_poll_seconds", "label": "守候状态检查间隔（秒）", "type": "int", "default": 30},
    {"key": "stop_after_success", "label": "提到一笔就收工", "type": "bool", "default": True},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}


def _parse_levels(raw):
    out = []
    for part in str(raw or "").replace("，", ",").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def _apply_config(config):
    CFG["lanes"] = max(1, int(config.get("lanes", 3) or 3))
    CFG["fire_lead_ms"] = float(config.get("fire_lead_ms", 0) or 0)
    CFG["request_interval"] = max(0.01, float(config.get("request_interval", 0.15) or 0.15))
    pre = config.get("pre_open_seconds", 300)
    CFG["pre_open_seconds"] = max(0, int(300 if pre is None else pre))
    CFG["stop_after_success"] = bool(config.get("stop_after_success", True))
    CFG["guard_enabled"] = bool(config.get("guard_enabled", True))
    CFG["guard_hours"] = max(0.0, float(config.get("guard_hours", 0) or 0))
    CFG["guard_poll_seconds"] = min(60, max(1, int(config.get("guard_poll_seconds", 30) or 30)))
    if "only_levels" in config and config.get("only_levels") is not None:
        CFG["only_levels"] = _parse_levels(config.get("only_levels"))
        if CFG["only_levels"]:
            CFG["volley"] = [(0, list(CFG["only_levels"]))]
        else:
            CFG["volley"] = []


def missing_wechat_auth_message(userid):
    return ("未读取到提现微信 openid（不代表 App 未绑定）。"
            "请点「微信扫码登录」或「微信扫码补全授权」，用提现所用的微信扫码确认后自动保存；"
            f"也可在「微信授权」补充 {userid}#openid，已保存 token 无需重填。")


def run(config, log, stop_event=None, progress=None):
    global _LOG, _RAW_ACCOUNTS, ACC, _STOP_EVENT, _PROGRESS, _RUN_DEADLINE
    previous_event, previous_progress, previous_deadline = _STOP_EVENT, _PROGRESS, _RUN_DEADLINE
    _STOP_EVENT = stop_event if stop_event is not None else threading.Event()
    _PROGRESS = progress
    _LOG = log
    _RAW_ACCOUNTS = config.get("accounts", "")
    try:
        accounts = parse_accounts(config.get("wechat_auth", ""))
        _apply_config(config)
    except Exception:
        _STOP_EVENT, _PROGRESS = previous_event, previous_progress
        _RUN_DEADLINE = previous_deadline
        raise
    if not accounts:
        _STOP_EVENT, _PROGRESS = previous_event, previous_progress
        _RUN_DEADLINE = previous_deadline
        return {"ok": False, "summary": "未配置账号", "error": "请填写酷狗概念版 iOS 账号（备注#token#userid#openid#nickname）", "accounts": []}
    log(f"共 {len(accounts)} 个账号")
    guarding = CFG["guard_enabled"]
    hours = CFG["guard_hours"]
    deadline = time.monotonic() + hours * 3600 if guarding and hours else None
    _RUN_DEADLINE = deadline
    records = [{"acc": acc, "outcome": {}, "wake": None, "applied": 0, "coins": 0}
               for acc in accounts]
    expired = False

    def execute(record, wait_for_window):
        global ACC
        _check_cancelled()
        acc = record["acc"]
        ACC = acc
        log(f"━━━ 账号 [{acc['remark']}] userid={acc['userid']} ━━━")
        _report("preparing", f"正在查询账号 {acc['remark']} 的提现资格")
        if not acc.get("openid"):
            message = missing_wechat_auth_message(acc["userid"])
            log("  ! " + message)
            record["outcome"] = {**_withdraw_result(reason=message, status="blocked"), "error": message}
            return
        try:
            outcome = do_withdraw_all(force=False, wait_for_window=wait_for_window)
            if not isinstance(outcome, dict):
                outcome = _withdraw_result(reason="未取得可核验的提现申请结果", status="failed")
            record["outcome"] = outcome
            record["applied"] += int(outcome.get("applied") or 0)
            record["coins"] += int(outcome.get("coins") or 0)
        except WithdrawCancelled:
            record["outcome"] = _withdraw_result(reason="已停止后台守候", status="stopped")
            raise
        except WithdrawExpired:
            record["outcome"] = _withdraw_result(reason="已达到守候时限", status="expired")
            raise
        except Exception as e:  # noqa: BLE001
            log(f"! 账号[{acc['remark']}] 执行失败: {e}")
            record["outcome"] = {**_withdraw_result(reason=str(e), status="failed"), "error": str(e)}
        finally:
            _drop_conn()
        outcome = record["outcome"]
        record["wake"] = None
        if guarding and outcome.get("status") not in ("blocked", "failed", "stopped", "expired"):
            if outcome.get("applied") and CFG["stop_after_success"]:
                return
            nxt = outcome.get("next_open_ts")
            if not nxt:
                reason = outcome.get("reason", "")
                nxt = (_next_day_open() if "今日" in reason and ("次数" in reason or "额度" in reason)
                       else next_open_ts(srv_now() + 1))
            prep = min(float(CFG["pre_open_seconds"]), max(0.5, float(CFG["prep_before_fire"])))
            record["wake"] = float(nxt) - prep
            outcome["next_open_ts"] = float(nxt)

    try:
        for index, record in enumerate(records):
            execute(record, wait_for_window=not guarding)
            if index < len(records) - 1:
                if _sleep_interruptible(random.uniform(CFG["delay_min"], CFG["delay_max"])):
                    raise WithdrawCancelled()
        while guarding:
            _check_cancelled()
            pending = [record for record in records if record["wake"] is not None]
            if not pending:
                break
            record = min(pending, key=lambda row: row["wake"])
            nxt = record["outcome"]["next_open_ts"]
            message = f"后台守候中：下一场 {fmt_bj(nxt, ms=False)}（北京时间），可随时停止"
            log(message)
            _report("waiting", message, nxt)
            while srv_now() < record["wake"]:
                _check_cancelled()
                if deadline is not None and time.monotonic() >= deadline:
                    expired = True
                    break
                seconds = min(CFG["guard_poll_seconds"], record["wake"] - srv_now())
                if deadline is not None:
                    seconds = min(seconds, max(0.0, deadline - time.monotonic()))
                if _sleep_interruptible(seconds):
                    raise WithdrawCancelled()
            if expired:
                break
            _check_cancelled()
            if deadline is not None and time.monotonic() >= deadline:
                expired = True
                break
            execute(record, wait_for_window=True)
    except WithdrawCancelled:
        pass
    except WithdrawExpired:
        expired = True
    finally:
        _drop_conn()
        cancelled = _cancelled()
        _STOP_EVENT, _PROGRESS = previous_event, previous_progress
        _RUN_DEADLINE = previous_deadline

    results = []
    for record in records:
        outcome = dict(record["outcome"] or _withdraw_result(reason="守候已停止，未发起提现", status="stopped"))
        if (cancelled or expired) and not record["applied"] and outcome.get("status") in (
                "waiting", "pending", "daily_limit"):
            ended_reason = "已停止后台守候" if cancelled else "已达到守候时限"
            previous_reason = outcome.get("reason", "")
            outcome.update(status="stopped" if cancelled else "pending",
                           reason=f"{ended_reason}；本轮未发起提现申请。{previous_reason}")
        outcome.update(name=record["acc"]["remark"], userid=record["acc"]["userid"],
                       applied=record["applied"], coins=record["coins"],
                       ok=record["applied"] > 0, success=record["applied"] > 0)
        results.append(outcome)
    win = sum(row["applied"] for row in results)
    summary = (f"提现申请获服务端受理 {win} 笔（到账未核验）" if win else "本轮未新增提现申请")
    pending = any(row.get("status") in ("waiting", "pending", "daily_limit") for row in results)
    phase = ("stopped" if cancelled else "expired" if expired else
             "completed" if win else "pending" if pending else "failed")
    if cancelled:
        summary = "已停止后台守候；" + summary
    elif expired:
        summary = "已达到守候时限；" + summary
    return {"ok": win > 0, "summary": summary, "phase": phase,
            "cancelled": cancelled, "guard_expired": expired, "payout_verified": False,
            "accounts": results}


def status(config, log):
    global _LOG, _RAW_ACCOUNTS, ACC
    _LOG = log
    _RAW_ACCOUNTS = config.get("accounts", "")
    accounts = parse_accounts(config.get("wechat_auth", ""))
    if not accounts:
        raise ValueError("未配置账号")
    rows = []
    for acc in accounts:
        ACC = acc
        try:
            d = get_levels()
            info = get_account()
            a = info.get("account") or {}
            within, why, open_ts = check_window(d)
            rows.append({"name": acc["remark"], "ok": True,
                         "has_openid": bool(acc.get("openid")),
                         "wechat_auth_message": ("已保存提现微信授权" if acc.get("openid")
                                                 else missing_wechat_auth_message(acc["userid"])),
                         "balance": int(a.get("balance_coins") or 0),
                         "cash": float(a.get("cash") or 0),
                         "within_window": bool(within), "window": str(why),
                         "next_open": fmt_bj(open_ts, ms=False) if open_ts else "",
                         "day_apply_count": d.get("day_apply_count"),
                         "max_apply_count": d.get("max_apply_count"),
                         "levels": [{"coins": int(x.get("coins") or 0), "tag": x.get("tag", "")}
                                    for x in (d.get("list") or [])]})
            log(f"[{acc['remark']}] 余额 {a.get('balance_coins')} 金币；{why}")
        except Exception as e:  # noqa: BLE001
            rows.append({"name": acc["remark"], "ok": False, "error": str(e)})
            log(f"[{acc['remark']}] 查询失败: {e}")
        finally:
            _drop_conn()
    return {"accounts": rows}


def probe_token(token, userid):
    """用扫码得到的 token / userid 校验登录态（不改全局 ACC，可在快捷登录弹窗里安全调用）。

    返回 (是否通过, 错误原因, 用户资料 dict)；先查提现档位确认登录态有效，再顺手读一次用户信息。
    """
    token, userid = str(token or "").strip(), str(userid or "").strip()
    if not token or not userid:
        return False, "缺少 token 或 userid", ""
    mid, dfid = derive_mid(token), derive_dfid(token)

    def _get(path):
        params = {
            "appid": "3114", "clientver": "12510", "clienttime": str(int(time.time() * 1000)),
            "mid": mid, "uuid": mid, "dfid": dfid, "srcappid": "2919",
            "userid": userid, "token": token, "from": "client",
        }
        params["signature"] = make_sign(params)
        url = BASE + PREFIX + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Content-Type": "application/json; charset=utf-8",
            "Origin": "https://h5.kugou.com", "Referer": "https://h5.kugou.com/", "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    try:
        data = _get("/youth/v1/withdraw/levels")
    except Exception as exc:  # noqa: BLE001
        return False, f"登录态校验请求失败：{exc}", ""
    if not isinstance(data, dict):
        return False, "登录态校验返回格式异常", ""
    if data.get("status") != 1:
        return False, str(data.get("error") or f"errcode={data.get('errcode')}"), ""
    profile = ""
    try:
        info = _get("/youth/v1/user/info")
        body = info.get("data") if isinstance(info, dict) else {}
        if isinstance(body, dict):
            profile = body
    except Exception:  # noqa: BLE001
        profile = ""
    return True, "", profile
