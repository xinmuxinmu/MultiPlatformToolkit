"""酷狗免费版（com.kugou.android.elder）金币任务 —— 福利签到适配版。

移植自《酷狗免费版.py》：签到、兑换专区、定时领取、四餐补贴、听书、听歌、登录领金币。
恢复原脚本的应用推广、创意视频、抽奖、下载试玩、听歌时长与奖励翻倍流程。
任务是否开放、是否满足领取条件及实际奖励均以服务端响应为准。
"""
import gzip
import hashlib
import json
import os
import random
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


CFG = {
    "delay_min": 4.0, "delay_max": 8.0,
    "jitter_max": 2.5,
    "retry_delay_min": 4.0, "retry_delay_max": 12.0,
    "time_jitter": 3,
    "shuffle_tasks": True,
    "retry": 2,
    "ad_enable": True,
    "double_always": True,
    "double_max": 12,
    "double_delay_min": 2.5, "double_delay_max": 7.0,
    "tryplay_enable": True,
    "try_listen_task": True,
}

SALT = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
BASE = "https://gateway.kugou.com"
PREFIX = "/yutc/speeder/v1"   # 免费版(com.kugou.android.elder) 网关模块前缀
UA = ("Android14-1080-24360-46-0-mobileCallProtocol")
TIMEOUT = 25
LOCK_FILE = os.path.join(tempfile.gettempdir(), "kugou_elder.lock")
LOCK_TTL = 3600

REQ_COUNT = 0
ACC = {}          # 当前账号

# ============================================================================
# 固定参数 user_label（所有账号通用）
# ============================================================================
USER_LABEL = {
    "val1": 29904, "val2": 1, "val3": 268435456, "val4": 2147483648,
    "val5": 0, "val6": 0, "val7": 0, "val8": 0, "val9": 0, "val10": 0,
    "val11": 0, "val12": 0, "val13": 0, "val14": 0, "val15": 0,
    "val16": 516, "val17": 32, "val18": 0, "val19": 0, "val20": 8,
    "val21": 0, "val22": 0, "val23": 1024, "val24": 65536, "val25": 1085634,
    "val26": 1073741824, "val27": 0, "val28": 16, "val29": 0, "val30": 16776,
    "val31": 917504, "val32": 16512, "val33": 27279360, "val34": 19136524,
    "val35": 8192, "val36": 131072, "val37": 270536736, "val38": 1024,
    "val39": 196608, "val40": 130, "val41": 0, "val42": 0, "val43": 38010880,
    "val44": 0,
}

# 每日任务清单：(taskid, 名称, 基础奖励, 是否签到)
#   1   签到
#   9   刷创意视频  100/次 ×48
#   45  应用推广奖励 100/次 ×30
#   3001 兑换专区  50/次 ×12
#   1105 定时领取  100/次 ×50
#   1107 抽奖      100/次 ×10
#   23   听书      200 ×1
#   1101 听歌      100 ×1
#   3003 登录      100 ×1
#   1162 提现页(跳过) / 2268 惊喜好礼(未开放) / 1108 餐补(拆餐)
TASK_LIST = [
    # (taskid, name, show_coins, source)
    #   source=来源标记：9/45/3001/23/1101/3003 用1；1108 餐补用5；1107 抽奖用46
    #   1164 下载试玩次留任务走 run_tryplay() 自动识别(每个app 下载+3000/试玩+2000=5000)
    (9,    "刷创意视频",      100,  "1"),
    (45,   "惊喜任务·应用推广", 100,  "1"),
    (3001, "兑换专区任务",    50,   "1"),
    (1105, "定时领取金币",    100,  "1"),
    (1107, "抽奖活动",        100,  "46"),
    (1108, "四餐补贴",        100,  "5"),
    (23,   "听有声读物10分钟", 200,  "1"),
    (1101, "听歌10分钟",      100,  "1"),
    (3003, "登录领金币",      100,  "1"),
]

# ============================================================================
#  账号解析
# ============================================================================
def sleep_rand():
    """随机延迟：基础间隔 + 抖动 + 停顿"""
    d = random.uniform(CFG["delay_min"], CFG["delay_max"])
    d += random.uniform(0, CFG.get("jitter_max", 1.2))
    time.sleep(d)
    # 偶发长停顿
    if random.random() < CFG.get("pause_prob", 0.05):
        pause = random.uniform(CFG.get("pause_min", 15), CFG.get("pause_max", 45))
        log(f"    · 停顿 {int(pause)} 秒")
        time.sleep(pause)
    # 偶发短停顿
    elif random.random() < CFG.get("hesitate_prob", 0.15):
        h = random.uniform(CFG.get("hesitate_min", 1.5), CFG.get("hesitate_max", 5.0))
        log(f"    · 短停 {h:.1f} 秒")
        time.sleep(h)


def _t():
    """时间戳加微小随机偏移"""
    return int(time.time()) + random.randint(-CFG.get("time_jitter", 2), CFG.get("time_jitter", 2))


def make_sign(params, raw_body=None):
    """原生链签名：md5(SALT + 排序后 k=v 串 [+ 原始body] + SALT)"""
    keys = sorted(params.keys())
    joined = "".join(f"{k}={params[k]}" for k in keys)
    if raw_body:
        joined += raw_body
    return hashlib.md5((SALT + joined + SALT).encode("utf-8")).hexdigest()


def api(path, params=None, data=None, method="GET", _retry=None):
    """调用酷狗免费版网关接口，返回解析后的 JSON(dict)；失败抛异常"""
    global REQ_COUNT
    if _retry is None:
        _retry = CFG["retry"]
    p = {
        "appid": "3166",
        "clientver": "24360",
        "clienttime": str(_t()),
        "mid": ACC.get("mid", ""),
        "uuid": "-",
        "dfid": ACC.get("dfid", ""),
        "srcappid": "2919",
        "userid": ACC.get("userid", ""),
        "token": ACC.get("token", ""),
    }
    if params:
        p.update({k: str(v) for k, v in params.items()})

    raw = None
    if data is not None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    p["signature"] = make_sign(p, raw)

    url = BASE + PREFIX + path + "?" + urllib.parse.urlencode(p)
    req = urllib.request.Request(url, data=(raw.encode("utf-8") if raw else None),
                                 method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Content-Type", "application/json; charset=utf-8")
    if ACC.get("devid"):
        req.add_header("KG-DEVID", ACC["devid"])
    req.add_header("KG-CLIENTTIMEMS", str(_t() * 1000 + random.randint(0, 999)))
    req.add_header("Accept-Encoding", "gzip")

    last_err = None
    for attempt in range(_retry + 1):
        try:
            REQ_COUNT += 1
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            return json.loads(body.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                if e.headers.get("Content-Encoding") == "gzip":
                    b = gzip.decompress(b)
            except Exception:
                pass
            last_err = f"HTTP {e.code}: {b[:200].decode('utf-8', 'replace')}"
        except Exception as e:            # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
        if attempt < _retry:
            time.sleep(random.uniform(CFG.get("retry_delay_min", 3.0), CFG.get("retry_delay_max", 8.0)))
    raise RuntimeError(f"{method} {path} 失败 -> {last_err}")


# ============================================================================
#  业务接口
# ============================================================================


def get_account():
    return api("/user/info")["data"]


# 各任务查询/提交用的 source 标记（查询必须用对各 source，否则查不到正确状态）
TASK_SOURCE = {1107: "46", 1108: "5", 1129: "5", 1164: "5"}

# 各任务每日可做次数兜底：服务端未返回 max_done_count 时，按清单已知次数跑满
EXPECTED_CAP = {9: 48, 45: 30, 3001: 12, 1105: 50, 1107: 10, 1108: 4,
                23: 1, 1101: 1, 3003: 1, 1129: 9, 1164: 9}


def task_source(tid):
    """返回任务对应的 source：默认 1；抽奖 46；餐补/听歌/试玩 5"""
    return TASK_SOURCE.get(tid, "1")


def get_task_info(tid, source=None):
    """查询单个任务状态，返回 (profile, state)。
    查询时自动使用任务正确的 source（1107=46，1108/1129/1164=5，其余=1）。"""
    r = api("/task/info", params={"taskid": str(tid), "source": source or task_source(tid), "appver": "1001"})
    d = r.get("data") or {}
    return d.get("profile") or {}, d.get("state") or {}


def do_signon():
    """每日签到：直接 signon 带今日 code；已签则返回 (False, 提示)"""
    today = time.strftime("%Y%m%d")
    r = api("/task/signon", params={"source": "1", "appver": "1001"},
            data={"code": today, "source": "1"}, method="POST")
    if r.get("status") == 1:
        d = r.get("data") or {}
        aw = d.get("awards") or {}
        return True, f"签到成功 +{aw.get('coins')} 金币 (code={today})"
    if r.get("errcode") == 30014:
        return False, "今日已签到"
    return False, f"签到失败: {r.get('error') or r.get('errcode')}"


def submit_task(tid, show_coins, source="1", meal_id=0):
    """
     提交任务，并按「只要返回 double_code 就翻倍，翻到服务端不再发新 code」的规则循环翻倍。

    返回 (主+翻倍累计到账金币, 主响应, 错误说明)
      - 主请求就 status != 1 时，coins=0，err 为错误信息
      - 主请求成功但 coins=0 时，coins=0，err=""（由调用方决定是否结束该任务）
    """
    body = {"taskid": tid, "show_coins": int(show_coins or 0),
            "user_label": USER_LABEL, "is_vip": 0, "extra": {},
            "appver": 1001,
            "ticket": hashlib.md5(os.urandom(16)).hexdigest()}
    # 按任务类型补参数
    if tid == 1107:
        body["lottery_pool"] = LOTTERY_POOL        # 抽奖：带上奖品池（source=46）
    if tid == 1108 and meal_id:
        body["meal_id"] = int(meal_id)             # 餐补：带上餐序号（source=5）
    if tid == 1129:
        # 1129 听歌需要真实会话凭证，纯脚本大概率失败，自动跳过
        body["extra"] = {"done_count": 1, "seconds": 7200,
                         "ts": int(time.time()),
                         "ticket": hashlib.md5(os.urandom(16)).hexdigest()}
    r = api("/task/submit", params={"source": source, "appver": "1001"},
            data=body, method="POST")
    if r.get("status") != 1:
        return 0, r, r.get("error") or f"errcode={r.get('errcode')}"

    d = r.get("data") or {}
    coins = int((d.get("awards") or {}).get("coins") or 0)

    # 无金币则交给调用方判断
    if coins <= 0:
        return 0, r, ""

    # ---- 循环翻倍（有 double_code 就翻，翻到无新 code 为止）----
    dc = d.get("double_code")
    round_no = 0
    while dc and round_no < max(0, int(CFG.get("double_max", 12))):
        if not CFG.get("double_always", True):
            break
        round_no += 1
        double_sleep()
        try:
            body2 = dict(body)
            body2["double_code"] = dc
            body2["double_award_type"] = 2
            body2["use_uni_award"] = 1
            r2 = api("/task/submit", params={"source": source, "appver": "1001"},
                     data=body2, method="POST")
        except Exception as e:            # noqa: BLE001
            log(f"      ! 翻倍 #{round_no} 请求异常(停止翻倍): {e}")
            break

        if r2.get("status") != 1:
            log(f"      · 翻倍 #{round_no} 失败: {r2.get('error') or r2.get('errcode')}")
            break

        d2 = r2.get("data") or {}
        c2 = int((d2.get("awards") or {}).get("coins") or 0)
        if c2 <= 0:
            log(f"      · 翻倍 #{round_no} 无金币到账，停止翻倍")
            break

        coins += c2
        log(f"       翻倍 #{round_no} +{c2}")

        # 无新 code 则停止翻倍
        new_dc = d2.get("double_code")
        if not new_dc or new_dc == dc:
            break
        dc = new_dc

    return coins, r, ""


def double_sleep():
    """翻倍请求前的延迟"""
    lo = float(CFG.get("double_delay_min", CFG["delay_min"]))
    hi = float(CFG.get("double_delay_max", CFG["delay_max"]))
    if hi < lo:
        lo, hi = hi, lo
    time.sleep(random.uniform(lo, hi))
    if random.random() < CFG.get("double_pause_prob", 0.08):
        pause = random.uniform(8, 20)
        log(f"      · 翻倍前停顿 {int(pause)} 秒")
        time.sleep(pause)

LOTTERY_POOL = [
    {"id": "1", "type": "coin", "num": 588},
    {"id": "2", "type": "coin", "num": 228},
    {"id": "3", "type": "coin", "num": 158},
    {"id": "4", "type": "coin", "num": 488},
    {"id": "5", "type": "coin", "num": 388},
    {"id": "6", "type": "coin", "num": 88},
    {"id": "7", "type": "coin", "num": 38},
    {"id": "8", "type": "coin", "num": 5888},
]

def run_lottery():
    """抽奖活动(1107)：机会用完就 exchange(看广告)加机会再抽，直到次数上限。
    实测 exchange {"way":"view"} 纯脚本可用：+1抽奖机会 +金币(约196)，且不加 done_count。"""
    log("  ── 抽奖活动(1107) ──")
    try:
        _, st = get_task_info(1107)
    except Exception as e:                # noqa: BLE001
        log(f"    ! 查询抽奖状态失败: {e}")
        return 0
    if not st:
        log("    · 抽奖任务未开放或没有返回状态，跳过")
        return 0
    done = int(st.get("done_count") or 0)
    cap = int(st.get("max_done_count") or 0)
    chances = int((st.get("lottery") or {}).get("chances") or 0)
    if cap and done >= cap:
        log(f"    · 抽奖次数已达 {done}/{cap}，今日完成")
        return 0
    total = 0
    guard = 0
    while (not cap or done < cap) and guard < 100:
        guard += 1
        if chances <= 0:
            r = api("/lottery/exchange", params={"source": "5", "appver": "1001"},
                    data={"way": "view"}, method="POST")
            if r.get("status") != 1:
                log(f"    · 看广告加机会失败: {r.get('error') or r.get('errcode')}")
                break
            d = r.get("data") or {}
            chances = int((d.get("lottery") or {}).get("chances") or 0)
            c = int(d.get("coins") or 0)
            if c > 0:
                total += c
                log(f"     看广告 +{c} 金币, 抽奖机会 +1")
            if chances <= 0:
                log("    · 看广告后仍无抽奖机会，停止")
                break
            double_sleep()
        coins, r, err = submit_task(1107, 100, "46", 0)
        if r.get("status") != 1:
            log(f"    · 抽奖结束: {err}")
            break
        total += max(coins, 0)
        log(f"     抽奖 +{coins}")
        st = (r.get("data") or {}).get("state") or {}
        done = int(st.get("done_count") or done)
        chances = int((st.get("lottery") or {}).get("chances") or 0)
        if guard < 100:
            sleep_rand()
    log(f"  ── 抽奖累计 +{total} 金币 ──")
    return total

def run_tryplay():
    """下载试玩次留任务(1164)：自动识别 state.extra_state.apps 中可做的 app，
    每个 app = 下载(award_type=1,+3000) + 打开30秒(award_type=2,+2000) = 5000 金币。
    status: 0=未下载(先领下载再领试玩) 1=已下载(直接领试玩) 2=已完成(跳过)。
    每天 app 列表刷新，脚本自动识别新 app。"""
    log("  ── 下载试玩次留(1164) ──")
    try:
        r = api("/task/info", params={"taskid": "1164", "source": "5", "appver": "1001"})
        st = (r.get("data") or {}).get("state") or {}
    except Exception as e:                # noqa: BLE001
        log(f"    ! 查询1164状态失败: {e}")
        return 0
    cap = int(st.get("max_done_count") or 0)
    if cap and int(st.get("done_count") or 0) >= cap:
        log(f"    · 下载试玩已领完 {st.get('done_count')}/{cap}，今日完成")
        return 0
    es = st.get("extra_state") or {}
    apps = es.get("apps") or {}
    if not apps:
        log("    · 暂无下发的试玩 app（每天刷新），跳过")
        return 0
    total = 0
    # 状态: 0=未下载(下载→等待→试玩) / 1=已下载(试玩) / 2=完成(跳过)
    # 下载后需等待 30-60s 再试玩（服务端校验试玩时长）
    try_min = float(CFG.get("tryplay_min_wait", 30))
    try_max = float(CFG.get("tryplay_max_wait", 60))
    for status in ("0", "1"):
        for pkg, info in apps.items():
            if int(info.get("status") or 0) != int(status):
                continue
            if cap and int(st.get("done_count") or 0) >= cap:
                break
            steps = [1, 2] if status == "0" else [2]
            for award_type in steps:
                if cap and int(st.get("done_count") or 0) >= cap:
                    break
                body = {"taskid": 1164, "show_coins": 100, "user_label": USER_LABEL,
                        "is_vip": 0,
                        "extra": {"award_type": award_type, "pkg": pkg,
                                  "app": info.get("app", ""),
                                  "logo": info.get("logo", ""),
                                  "desc": info.get("desc", "")},
                        "appver": 1001,
                        "ticket": hashlib.md5(os.urandom(16)).hexdigest()}
                got_step = False
                for _try in range(CFG.get("tryplay_retry", 3)):
                    try:
                        r = api("/task/submit", params={"source": "5", "appver": "1001"},
                                data=body, method="POST")
                    except Exception as e:    # noqa: BLE001
                        log(f"    ! [{info.get('app','')}] 步骤{award_type} 请求异常: {e}，重试")
                        sleep_rand()
                        continue
                    if r.get("status") != 1:
                        log(f"    · [{info.get('app','')}] 步骤{award_type} 未领取（{r.get('error') or r.get('errcode')}），跳过")
                        got_step = False
                        break
                    d = r.get("data") or {}
                    c = int((d.get("awards") or {}).get("coins") or 0)
                    if c <= 0 and _try < CFG.get("tryplay_retry", 3) - 1:
                        log(f"    · [{info.get('app','')}] 步骤{award_type} 无金币，重试")
                        sleep_rand()
                        continue
                    total += max(c, 0)
                    st = d.get("state") or {}
                    log(f"     [{info.get('app','')}] {'下载' if award_type==1 else '试玩'} +{c}")
                    got_step = True
                    break
                if not got_step:
                    # 接口明确失败/多次无金币：跳过当前 app 的下个步骤
                    sleep_rand()
                    break
                if award_type == 1 and status == "0":
                    # 下载成功（或已尝试）后等待再试玩
                    wait = random.uniform(try_min, try_max)
                    log(f"    · 试玩中 {int(wait)} 秒")
                    time.sleep(wait)
                else:
                    double_sleep()
    log(f"  ── 下载试玩累计 +{total} 金币 ──")
    return total

def run_listen():
    """听歌时长任务(1129)：用户真实听歌后服务端有可领档位时可领取。
    由于提交需要 app 真实听歌会话签发的一次性凭证(extra.ticket)，纯脚本构造
    通常会 50051 失败 -> 静默跳过（不报错、不影响其他任务）。"""
    if not CFG.get("try_listen_task", True):
        return 0
    log("  ── 听歌时长(1129) ──")
    try:
        _, st = get_task_info(1129)
    except Exception as e:                # noqa: BLE001
        log(f"    ! 查询1129状态失败: {e}")
        return 0
    done = int(st.get("done_count") or 0)
    cap = int(st.get("max_done_count") or 0)
    if cap and done >= cap:
        log(f"    · 听歌时长已领完 {done}/{cap}，今日完成")
        return 0
    if not st.get("is_show", 1):
        log("    · 听歌时长任务未开放，跳过")
        return 0
    try:
        coins, r, err = submit_task(1129, 100, "5", 0)
    except Exception as e:                # noqa: BLE001
        log(f"    ! 1129 请求异常: {e}")
        return 0
    if r.get("status") != 1:
        log(f"    · 1129 未能领取（{err}；需 app 真实听歌生成凭证，跳过）")
        return 0
    if coins <= 0:
        log("    · 1129 本次无金币到账（可能需真实听歌时长，不再重复尝试）")
        return 0
    log(f"     听歌时长 +{coins}（含翻倍）")
    return coins


def collect_tasks():
    """签到并领取普通任务、广告奖励、抽奖及试玩任务。"""
    total = 0
    log("  ── 每日签到 ──")
    try:
        ok, msg = do_signon()
        log(("     " if ok else "    · ") + msg)
    except Exception as e:  # noqa: BLE001
        log(f"    ! 签到异常: {e}")

    log("  ── 查询全部任务状态 ──")
    todo = []
    for tid, name, show_coins, source in TASK_LIST:
        if tid == 1107 or (tid in {9, 45} and not CFG.get("ad_enable", True)):
            continue
        try:
            prof, st = get_task_info(tid)
        except Exception as e:  # noqa: BLE001
            log(f"    ! 查询任务 [{tid}]{name} 状态失败: {e}")
            continue
        if not st:
            log(f"    · 任务 [{tid}]{name} 无返回状态（可能未开放），跳过")
            continue
        done = int(st.get("done_count") or 0)
        cap = int(st.get("max_done_count") or prof.get("max_done_count") or 0) or EXPECTED_CAP.get(tid, 1)
        if tid == 1108:
            meals = st.get("meals") or []
            open_meals = [m for m in meals if int(m.get("state") or 0) == 0 and m.get("id")]
            for m in open_meals:
                todo.append((tid, f"{name}·餐{m['id']}", show_coins, source, 1, int(m["id"])))
            log(f"    · [{tid}]{name} 完成 {done}/{cap}，未领的餐 {len(open_meals)} 个")
            continue
        if tid == 1105 and st.get("next_award_time"):
            left = int(st["next_award_time"]) - int(time.time())
            if left > 0:
                log(f"    · [1105]定时领取金币 已完成 {done}/{cap}，冷却剩 {left // 60}分{left % 60}秒，本轮跳过")
                continue
        if cap and done >= cap:
            log(f"    · [{tid}]{name} 已完成 {done}/{cap}，今日无需再做")
            continue
        rest = max(1, cap - done) if cap else 1
        log(f"    · [{tid}]{name} 完成 {done}/{cap}，剩余 {rest} 次")
        todo.append((tid, name, show_coins, source, rest, 0))

    if CFG.get("shuffle_tasks", True):
        random.shuffle(todo)

    for tid, name, show_coins, source, rest, meal_id in todo:
        for i in range(rest):
            try:
                coins, r, err = submit_task(tid, show_coins, source, meal_id)
            except Exception as e:  # noqa: BLE001
                log(f"    ! [{tid}]{name} #{i + 1} 请求异常: {e}，稍后继续")
                sleep_rand()
                continue
            if r.get("status") != 1:
                log(f"    · [{tid}]{name} 结束（{err}）")
                break
            total += max(coins, 0)
            log(f"     [{tid}]{name} #{i + 1} +{coins}")
            if i < rest - 1:
                sleep_rand()
    special_tasks = [("听歌时长", run_listen)]
    if CFG.get("ad_enable", True):
        special_tasks.append(("抽奖", run_lottery))
        if CFG.get("tryplay_enable", True):
            special_tasks.append(("下载试玩", run_tryplay))
    for name, task in special_tasks:
        try:
            total += task() or 0
        except Exception as e:  # noqa: BLE001
            log(f"    ! {name}任务异常: {e}")
    log(f"  ── 本轮任务累计 +{total} 金币 ──")
    return total


def self_test():
    """校验签名算法（脱敏样本，仅验证拼接+md5 与标准实现一致）"""
    log("── 签名自检 ──")
    p = {"appid": "3166", "clienttime": "1790233296706", "clientver": "24360",
         "dfid": "fakedfid00000000000000000", "from": "client", "h5": "1",
         "mid": "00000000000000000000000000000000", "spec": "15",
         "srcappid": "2919",
         "token": "faketoken000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000",
         "userid": "0000000000", "uuid": "-"}
    joined = "".join(f"{k}={p[k]}" for k in sorted(p))
    expect = hashlib.md5((SALT + joined + SALT).encode("utf-8")).hexdigest()
    got = make_sign(p)
    if got != expect:
        log(f"   签名实现异常: {got} != {expect}")
        return False
    log(f"   签名算法一致: {got}")
    return True


# ============================================================================
#  福利签到适配层
# ============================================================================
NAME = "酷狗免费版"
GROUP = "音乐"
DESCRIPTION = "酷狗免费版：每日签到、金币任务、创意视频、应用推广、抽奖、下载试玩与奖励翻倍。"
ADS_REMOVED: list[str] = []
NOTES = [
    "账号格式：备注#token#userid#mid#dfid#devid（每行一个）。",
    "1105 定时领取有冷却时间，脚本遇到冷却会跳过，下次再跑继续领。",
    "已恢复原脚本的广告任务与奖励翻倍；任务开关可分别关闭广告任务、翻倍和下载试玩。",
    "听歌时长等任务仍需在 App 满足实际条件；未开放或服务端拒绝时会记录原因。",
]

FIELDS = [
    {"key": "accounts", "label": "账号（每行一个：备注#token#userid#mid#dfid#devid）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "账号1#token#userid#mid#dfid#devid"},
    {"key": "delay_min", "label": "请求最小间隔（秒）", "type": "int", "default": 4},
    {"key": "delay_max", "label": "请求最大间隔（秒）", "type": "int", "default": 8},
    {"key": "ad_enable", "label": "广告任务（创意视频 / 应用推广 / 抽奖 / 试玩）", "type": "bool", "default": True},
    {"key": "double_enable", "label": "领取奖励翻倍", "type": "bool", "default": True},
    {"key": "tryplay_enable", "label": "下载试玩任务", "type": "bool", "default": True},
    {"key": "shuffle_tasks", "label": "打乱任务顺序", "type": "bool", "default": True},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}

_LOG = None


def log(msg):
    if _LOG is not None:
        _LOG(str(msg))


def parse_accounts(raw):
    raw = (raw or "").strip().replace("\\r", "").replace("\\n", "\n")
    accounts = []
    for line in raw.split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("#")]
        if len(parts) < 2:
            log(f"! 跳过格式错误的行: {line[:40]}...")
            continue
        parts += [""] * (6 - len(parts))
        acc = {"remark": parts[0], "token": parts[1], "userid": parts[2], "mid": parts[3], "dfid": parts[4],
               "devid": parts[5]}
        if not acc["token"] or not acc["userid"]:
            log(f"! 跳过缺少 token/userid 的行: {line[:40]}...")
            continue
        acc["remark"] = acc["remark"] or acc["userid"]
        accounts.append(acc)
    return accounts


def _run_account(acc, log):
    global ACC, _LOG
    _LOG = log
    ACC = acc
    remark = acc["remark"]
    log(f"━━━ 账号 [{remark}] userid={acc['userid']} ━━━")
    if not self_test():
        raise RuntimeError("签名自检失败")
    try:
        acc0 = get_account()
    except Exception as e:  # noqa: BLE001
        log(f"  ! 读取账号失败(账号可能已失效): {e}")
        return {"name": remark, "ok": False, "error": f"账号失效: {e}"}
    a = acc0.get("account") or {}
    before = int(a.get("balance_coins") or 0)
    log(f"  起始金币: {before}")
    try:
        collect_tasks()
    except Exception as e:  # noqa: BLE001
        log(f"  ! 任务流程异常: {e}")
    after = before
    try:
        acc1 = get_account()
        after = int((acc1.get("account") or {}).get("balance_coins") or 0)
        log(f"  结束金币: {after}   本次净增 +{after - before} ({(after - before) / 10000.0:.2f} 元)")
    except Exception as e:  # noqa: BLE001
        log(f"  ! 读取余额失败: {e}")
    return {"name": remark, "ok": True, "before": before, "after": after,
            "gain": after - before, "cash": float(a.get("cash") or 0)}


def run(config, log):
    accounts = parse_accounts(config.get("accounts", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置账号", "error": "请填写酷狗免费版账号（备注#token#userid#mid#dfid#devid）", "accounts": []}
    CFG["delay_min"] = max(0.0, float(config.get("delay_min", 4) or 4))
    CFG["delay_max"] = max(CFG["delay_min"], float(config.get("delay_max", 8) or 8))
    CFG["shuffle_tasks"] = bool(config.get("shuffle_tasks", True))
    CFG["ad_enable"] = bool(config.get("ad_enable", True))
    CFG["double_always"] = bool(config.get("double_enable", True))
    CFG["tryplay_enable"] = bool(config.get("tryplay_enable", True))
    log(f"共 {len(accounts)} 个账号")
    results = []
    for index, acc in enumerate(accounts, 1):
        try:
            results.append(_run_account(acc, log))
        except Exception as e:  # noqa: BLE001
            log(f"! 账号[{acc.get('remark')}] 执行失败: {e}")
            results.append({"name": acc.get("remark", ""), "ok": False, "error": str(e)})
        if index < len(accounts):
            time.sleep(random.uniform(2, 5))
    ok_count = sum(1 for r in results if r.get("ok"))
    total_gain = sum(int(r.get("gain") or 0) for r in results)
    return {"ok": ok_count > 0, "summary": f"{ok_count}/{len(results)} 个账号完成，净增 {total_gain} 金币",
            "accounts": results}


def status(config, log):
    global ACC, _LOG
    _LOG = log
    accounts = parse_accounts(config.get("accounts", ""))
    if not accounts:
        raise ValueError("未配置账号")
    rows = []
    for acc in accounts:
        ACC = acc
        remark = acc["remark"]
        try:
            acc0 = get_account()
            a = acc0.get("account") or {}
            tasks = []
            for tid, name, show_coins, source in TASK_LIST:
                try:
                    prof, st = get_task_info(tid)
                    tasks.append({"id": tid, "name": name,
                                  "done": int(st.get("done_count") or 0),
                                  "cap": int(st.get("max_done_count") or prof.get("max_done_count") or 0)})
                except Exception:
                    pass
            rows.append({"name": remark, "ok": True, "balance": a.get("balance_coins"),
                         "cash": float(a.get("cash") or 0), "tasks": tasks})
            log(f"[{remark}] 金币 {a.get('balance_coins')}，任务 {len(tasks)} 项")
        except Exception as e:  # noqa: BLE001
            rows.append({"name": remark, "ok": False, "error": str(e)})
            log(f"[{remark}] 查询失败: {e}")
    return {"accounts": rows}
