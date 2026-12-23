"""酷狗概念版（KugouYouth）金币任务 —— 福利签到适配版。

移植自《酷狗概念版跑25W金币多账号.py》：每日签到、每日小任务、盲盒/新人 VIP/翻牌、
听歌上报、1105 定时领取循环（可选）、福利中心领取。
恢复原脚本的直达广告、我页广告、创意视频、奖励翻倍与广告 VIP 查询。
2124 下载试玩需要广告 SDK 回传，原脚本未实现；继续跳过并在页面说明。
"""
import gzip
import hashlib
import json
import os
import random
import re
import string
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


CFG = {
    "skip_taskids": [2124],  # 原脚本未实现广告 SDK 试玩回传
    "task_loop_caps": {9: 60, 45: 15, 2022: 4, 1105: 35, 1107: 10},
    "double_always": True,
    "double_max": 12,
    "double_delay": 1.5,
    "delay_min": 1.2, "delay_max": 2.5,
    "wait_1105_max": 300,
    "retry": 1,
    "send_ticket": True,
    "send_clienttime_ms": True,
    "send_user_label": True,
    "loop1105_rounds": 40,
    "loop1105_max_wait": 1200,
    "loop1105_enable": True,
}

_RAW_ACCOUNTS = ""

TICKET_SALT = "t6us8yan^mEtWj7P"
YOUTH_APPID = "3116"
YOUTH_CLIENTVER = "11571"
YOUTH_ACT_ID = 352
CONCEPTS_ACT_SIGN = "holiday_lucky_card"

SALT = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
BASE = "https://gateway.kugou.com"
UA = ("Mozilla/5.0 (Linux; Android 14; 2203121C Build/UKQ1.231003.002; wv) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/118.0.0.0 "
      "Mobile Safari/537.36 KugouYouth")
TIMEOUT = 25
LOCK_FILE = os.path.join(tempfile.gettempdir(), "kugou_task_v3.lock")
LOCK_TTL = 3600

REQ_COUNT = 0
REQ_COUNT_LOCK = threading.Lock()

def inc_req():
    global REQ_COUNT
    with REQ_COUNT_LOCK:
        REQ_COUNT += 1

# 线程上下文账号代理（实现多账号并发执行互不串号）
_tls = threading.local()
_GLOBAL_ACC = {}

class _AccountProxy:
    def _current(self):
        acc = getattr(_tls, "acc", None)
        return acc if acc is not None else _GLOBAL_ACC

    def get(self, key, default=None):
        return self._current().get(key, default)

    def __getitem__(self, key):
        return self._current()[key]

    def __setitem__(self, key, value):
        self._current()[key] = value

    def __contains__(self, key):
        return key in self._current()

    def __repr__(self):
        return repr(self._current())

    def update(self, *args, **kwargs):
        return self._current().update(*args, **kwargs)

ACC = _AccountProxy()

def set_current_account(acc):
    _tls.acc = acc
    _GLOBAL_ACC.clear()
    _GLOBAL_ACC.update(acc)

def get_current_account():
    acc = getattr(_tls, "acc", None)
    return acc if acc is not None else _GLOBAL_ACC

_LOG = None


# ============================================================================
#  基础设施（沿用 v2 已验证的实现）
# ============================================================================
def log(msg, tag=None):
    """日志统一写到适配层注入的 _LOG（见文件末尾 log 的重复定义已删除）。"""
    if _LOG is None:
        return
    if tag is None:
        cur = get_current_account()
        tag = cur.get("remark") if cur else ""
    prefix = f" [{tag}]" if tag else ""
    _LOG(prefix + " " + str(msg))


def derive_mid(token):
    n = int(hashlib.md5(("kg-mid:" + str(token)).encode()).hexdigest(), 16)
    return str(n % (10 ** 39)).zfill(39)


def derive_dfid(token):
    h = hashlib.sha256(("kg-dfid:" + str(token)).encode()).hexdigest()
    pool = string.ascii_letters + string.digits
    return "".join(pool[int(h[i * 2:i * 2 + 2], 16) % len(pool)] for i in range(23))


RE_MID = re.compile(r"^\d{25,45}$")


def parse_accounts():
    """解析多账号配置。
    支持多账号分隔符：& 或 换行
    支持单账号多种格式（标准格式、提现兼容格式、缺备注格式、键值对格式）
    自动为缺失 mid/dfid 的账号补齐基于 token 算法推导的高仿真设备标识。
    """
    raw = _RAW_ACCOUNTS or ""

    raw = raw.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\r", "\n")
    chunks = []
    for part in re.split(r"[&\n]+", raw):
        part = part.strip()
        if part and not part.startswith("#"):
            chunks.append(part)

    accounts = []
    seen = set()

    for idx, line in enumerate(chunks, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        # 兼容 Key-Value 键值对格式
        if "#" not in line and ("token=" in line or "userid=" in line):
            kv = {}
            for item in re.split(r"[;,]+", line):
                if "=" in item:
                    k, v = item.split("=", 1)
                    kv[k.strip().lower()] = v.strip()
            token = kv.get("token", "")
            userid = kv.get("userid", "")
            if token and userid:
                key = (userid, token)
                if key not in seen:
                    seen.add(key)
                    remark = kv.get("remark") or kv.get("nickname") or f"账号_{userid}"
                    acc = {
                        "remark": remark, "token": token, "userid": userid,
                        "mid": kv.get("mid", "") or derive_mid(token),
                        "dfid": kv.get("dfid", "") or derive_dfid(token),
                        "devid": kv.get("devid", ""),
                        "t2": kv.get("t2", ""),
                        "uni_verify_str": kv.get("uni_verify_str", ""),
                    }
                    accounts.append(acc)
            continue

        parts = [x.strip() for x in line.split("#")]
        parts = [x for x in parts if x]
        if len(parts) < 2:
            continue

        # 兼容缺少备注直接以 32 位 hex Token 开头的写法
        if len(parts[0]) == 32 and all(c in string.hexdigits for c in parts[0]) and len(parts) > 1 and parts[1].isdigit():
            parts = [f"账号_{parts[1]}"] + parts

        remark = parts[0]
        token = parts[1]
        acc = {"remark": remark, "token": token, "userid": "",
               "mid": "", "dfid": "", "devid": "", "t2": "", "uni_verify_str": ""}
        rest = parts[2:]
        if len(rest) >= 2 and RE_MID.match(rest[1]):
            # 标准 6~8 段格式: remark#token#userid#mid#dfid#devid[#t2][#uni_verify_str]
            acc["userid"] = rest[0]
            acc["mid"] = rest[1]
            acc["dfid"] = rest[2] if len(rest) > 2 else ""
            acc["devid"] = rest[3] if len(rest) > 3 else ""
            acc["t2"] = rest[4] if len(rest) > 4 else ""
            acc["uni_verify_str"] = rest[5] if len(rest) > 5 else ""
        else:
            # 简写或提现格式: remark#token#userid[#openid/mid][#nickname/dfid]...
            acc["userid"] = rest[0] if rest else ""
            if len(rest) > 1 and RE_MID.match(rest[1]):
                acc["mid"] = rest[1]
                acc["dfid"] = rest[2] if len(rest) > 2 else ""
                acc["devid"] = rest[3] if len(rest) > 3 else ""
            else:
                # rest[1] 可能是 openid，跳过，自动推导 mid 和 dfid
                pass

        if not acc["token"] or not acc["userid"] or acc["token"] in ("填写", "xxx") or acc["userid"] in ("填写", "xxx"):
            continue

        acc["mid"] = acc["mid"] or derive_mid(acc["token"])
        acc["dfid"] = acc["dfid"] or derive_dfid(acc["token"])
        acc["remark"] = acc["remark"] or acc["userid"]

        key = (acc["userid"], acc["token"])
        if key in seen:
            continue
        seen.add(key)
        accounts.append(acc)

    return accounts


def sleep_rand():
    time.sleep(random.uniform(CFG["delay_min"], CFG["delay_max"]))


def make_sign(params, raw_body=None):
    keys = sorted(params.keys())
    joined = "".join(f"{k}={params[k]}" for k in keys)
    if raw_body:
        joined += raw_body
    return hashlib.md5((SALT + joined + SALT).encode("utf-8")).hexdigest()


def make_ticket(taskid):
    raw = f"{ACC.get('userid', '')}{int(taskid)}{int(time.time())}{TICKET_SALT}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _request(url, raw, method, _retry):
    req = urllib.request.Request(url, data=(raw.encode("utf-8") if raw else None),
                                 method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Content-Type", "application/json; charset=utf-8")
    if ACC.get("devid"):
        req.add_header("KG-DEVID", ACC["devid"])
    req.add_header("KG-CLIENTTIMEMS", str(int(time.time() * 1000)))
    req.add_header("Accept-Encoding", "gzip")

    last_err = None
    for attempt in range(_retry + 1):
        try:
            inc_req()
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
            time.sleep(1.5 + attempt * 1.5)
    raise RuntimeError(f"{method} {url.split('?')[0]} 失败 -> {last_err}")


def api(path, params=None, data=None, method="GET", _retry=None, prefix="/yutc"):
    if _retry is None:
        _retry = CFG["retry"]
    p = {
        "appid": "3116",
        "clientver": "11571",
        "clienttime": str(int(time.time())),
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
    url = BASE + prefix + path + "?" + urllib.parse.urlencode(p)
    return _request(url, raw, method, _retry)


def youth_api(path, params=None, data=None, method="GET", _retry=None):
    if _retry is None:
        _retry = CFG["retry"]
    p = {
        "appid": YOUTH_APPID,
        "clientver": YOUTH_CLIENTVER,
        "clienttime": str(int(time.time() * 1000)),
        "mid": ACC.get("mid", "") or "-",
        "uuid": "-",
        "dfid": ACC.get("dfid", "") or "-",
        "srcappid": "2919",
        "clienttoken": ACC.get("token", ""),
        "userid": ACC.get("userid", ""),
        "token": ACC.get("token", ""),
    }
    if params:
        p.update({k: str(v) for k, v in params.items() if v is not None})
    raw = None
    if data is not None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    p["signature"] = make_sign(p, raw)
    url = BASE + "/youth" + path + "?" + urllib.parse.urlencode(p)
    return _request(url, raw, method, _retry)


def concepts_api(path, params=None, data=None, method="GET", _retry=None):
    if _retry is None:
        _retry = CFG["retry"]
    p = {
        "appid": YOUTH_APPID,
        "clientver": YOUTH_CLIENTVER,
        "clienttime": str(int(time.time() * 1000)),
        "mid": ACC.get("mid", "") or "-",
        "uuid": "-",
        "dfid": ACC.get("dfid", "") or "-",
        "srcappid": "2919",
        "userid": ACC.get("userid", ""),
        "token": ACC.get("token", ""),
    }
    if params:
        p.update({k: str(v) for k, v in params.items() if v is not None})
    raw = None
    if data is not None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    p["signature"] = make_sign(p, raw)
    url = BASE + "/concepts" + path + "?" + urllib.parse.urlencode(p)
    return _request(url, raw, method, _retry)


def resp_ok(r):
    return int((r or {}).get("status") or 0) == 1


def resp_err(r):
    r = r or {}
    return (r.get("error") or r.get("error_msg")
            or f"errcode={r.get('errcode')} error_code={r.get('error_code')}")


# ============================================================================
#  业务接口
# ============================================================================
def get_infos():
    return api("/youth/v1/system/infos")


def get_account():
    return api("/youth/v1/user/info")["data"]


def get_sign_state():
    return api("/youth/v1/task/sign_state")["data"]


def do_signon():
    st = get_sign_state()
    today = next((x for x in st.get("list", []) if x.get("today") == 1), None)
    if not today:
        return False, "未找到今日签到项"
    if today.get("state") != 0:
        return False, f"今日已签到 (state={today.get('state')})"
    code = today.get("code")
    try:
        api("/youth/v1/task/check_risk", params={"taskid": 100001})
    except Exception:                     # noqa: BLE001
        pass
    sleep_rand()
    r = api("/youth/v1/task/signon",
            params={"taskid": "100001", "from": "client"},
            data={"code": code, "source": 18},
            method="POST")
    if r.get("status") == 1:
        return True, f"签到成功 (code={code})"
    return False, f"签到失败: {r.get('error') or r.get('errcode')}"


def get_task_info(taskid):
    return api("/youth/v1/task/info",
               params={"taskid": taskid, "source": "18",
                       "pagename": "taskcenter", "appver": "1000"})


# ============================================================================
#  ★★★ v3 核心：满链提交（基础 + 全部翻倍档）
# ============================================================================
def submit_task_full(tid, show_coins):
    """
    提交任务并吃完整个翻倍链。
    返回 (总到账金币, 主响应, 错误说明)

    v3 修正的关键点：
    - 翻倍循环不比较 dc 前缀（旧版误判 dc 相同就停）
    - double_award_type=2 给 500/档；type=1/3 给 300/档（2 最优）
    """
    body = {"appver": 1000, "taskid": tid,
            "show_coins": int(show_coins or 0), "source": 18}
    if CFG.get("send_clienttime_ms", True):
        body["clienttime_ms"] = int(time.time() * 1000)
    if CFG.get("send_user_label", True):
        body["user_label"] = {}
    if ACC.get("t2"):
        body["t2"] = ACC["t2"]
    uni = ACC.get("uni_verify_str") or ""
    if uni:
        body["uni_verify_str"] = uni
    if CFG.get("send_ticket", True):
        body["ticket"] = make_ticket(tid)

    try:
        r = api("/youth/v1/task/submit", data=body, method="POST")
    except Exception as e:                # noqa: BLE001
        return 0, {}, str(e)

    if r.get("status") != 1:
        return 0, r, r.get("error") or f"errcode={r.get('errcode')}"

    d = r.get("data") or {}
    total = int((d.get("awards") or {}).get("coins") or 0)
    if total <= 0 and not d.get("double_code"):
        return 0, r, ""

    # ---- 翻倍链：打到 dc 为空 ----
    dc = d.get("double_code")
    round_no = 0
    while dc and CFG.get("double_always", True) and round_no < max(0, int(CFG.get("double_max", 12))):
        round_no += 1
        time.sleep(CFG.get("double_delay", 1.5))
        try:
            b2 = dict(body)
            b2["double_code"] = dc
            b2["double_award_type"] = 2        # ★ 每档 +500（最优档）
            b2["use_uni_award"] = 1
            b2["clienttime_ms"] = int(time.time() * 1000)
            b2["ticket"] = make_ticket(tid)
            r2 = api("/youth/v1/task/submit", data=b2, method="POST")
        except Exception as e:            # noqa: BLE001
            log(f"      ! 翻倍 #{round_no} 异常: {e}")
            break

        if r2.get("status") != 1:
            log(f"      · 翻倍 #{round_no} 未领取: {r2.get('error') or r2.get('errcode')}")
            break

        d2 = r2.get("data") or {}
        c2 = int((d2.get("awards") or {}).get("coins") or 0)
        if c2 <= 0:
            break
        total += c2
        dc = d2.get("double_code")        # ★ v3: 不比较前缀，为空即止

    return total, r, ""


def collect_tasks():
    """全量收割：签到 + 所有可领任务（含满链翻倍）"""
    infos = get_infos()
    if infos.get("status") != 1:
        raise RuntimeError(f"system/infos 异常: {infos.get('error') or infos.get('errcode')}")
    data = infos["data"]
    tasks = data.get("tasks") or []

    log("  ── 每日签到 ──")
    try:
        ok, msg = do_signon()
        log(("    ✓ " if ok else "    · ") + msg)
    except Exception as e:                # noqa: BLE001
        log(f"    ! 签到异常: {e}")

    log("  ── 扫描可领任务 ──")
    todo = []
    for t in tasks:
        pr = t.get("profile") or {}
        st = t.get("state") or {}
        tid = pr.get("taskid")
        if tid in CFG["skip_taskids"] or tid == 1:
            continue
        if not pr.get("open", 1):
            continue
        done = int(st.get("done_count") or 0)
        cap = int(st.get("max_done_count") or pr.get("max_done_count") or 0)
        if cap and done >= cap:
            continue
        if tid == 1105:
            continue  # 1105 由 loop_1105 专属处理
        if tid == 1107:
            ch = (st.get("lottery") or {}).get("chances", 0)
            if not ch or int(ch) <= 0:
                continue
        show = int(pr.get("show_coins") or pr.get("award_coins") or 0)
        if tid == 9:
            show = 200  # 9 的 award 是 0，但实际按 _award_list 给 288/108/388
        if tid == 2022:
            show = 100
        if tid == 45:
            show = 200
        rest = (cap - done) if cap else 1
        todo.append((tid, pr.get("name") or "", show, rest))

    if not todo:
        log("    · 暂无可领任务")
        return 0

    total = 0
    for tid, name, show_coins, rest in todo:
        limit = CFG["task_loop_caps"].get(tid, rest)
        rounds = min(rest, limit) if limit else rest
        got_task = 0
        for i in range(rounds):
            coins, r, err = submit_task_full(tid, show_coins)
            if coins <= 0:
                if i == 0:
                    log(f"    · [{tid}]{name}: {err or '无奖励'}")
                break
            got_task += coins
            log(f"    ✓ [{tid}]{name} #{i + 1} +{coins}")
            sleep_rand()
        total += got_task
        if got_task:
            log(f"    Σ [{tid}]{name} 共 +{got_task}")

    log(f"  ── 本轮任务累计 +{total} 金币 ──")
    return total


def loop_1105(max_rounds=None, max_wait=None):
    max_rounds = int(max_rounds or CFG.get("loop1105_rounds") or 40)
    max_wait = int(max_wait if max_wait is not None
                   else CFG.get("loop1105_max_wait") or 1200)
    try:
        start = int((get_account().get("account") or {}).get("balance_coins") or 0)
    except Exception:                     # noqa: BLE001
        start = None
    log(f"  ── 1105 循环（最多 {max_rounds} 轮）──")
    got_total = 0
    for i in range(1, max_rounds + 1):
        try:
            r = get_task_info(1105)
        except Exception as e:            # noqa: BLE001
            log(f"    ! 第{i}轮查询失败: {e}")
            break
        d = r.get("data") or {}
        st = d.get("state") or {}
        pr = d.get("profile") or {}
        done = int(st.get("done_count") or 0)
        cap = int(st.get("max_done_count") or pr.get("max_done_count") or 0)
        nat = st.get("next_award_time")
        srv = int(st.get("server_time") or time.time())
        sc = int(st.get("coins") or pr.get("award_coins") or 200)
        if cap and done >= cap:
            log(f"    · 1105 今日已满 {done}/{cap}，停止")
            break
        wait = (int(nat) - srv) if nat else 0
        if wait < 0:
            wait = 0
        if wait > max_wait:
            log(f"    · 冷却剩 {wait}s 超上限，停止（done={done}/{cap}）")
            break
        if wait > 0:
            log(f"    · 等 {wait + 3}s 到点（done={done}/{cap}）")
            time.sleep(wait + 3)
        coins, resp, err = submit_task_full(1105, sc)
        if resp.get("status") != 1:
            log(f"    · 第{i}轮失败: {err}")
            time.sleep(5)
            continue
        got_total += coins
        log(f"    ✓ 第{i}轮 +{coins}（累计 +{got_total}）")
        sleep_rand()
    if start is not None:
        try:
            end = int((get_account().get("account") or {}).get("balance_coins") or 0)
            log(f"  ── 1105 结束：{start} -> {end}（净增 {end - start}）──")
        except Exception:                 # noqa: BLE001
            pass
    return got_total


# ============================================================================
#  翻牌活动（每天重置，3 轮）
# ============================================================================
def holiday_flip():
    log("  ── 翻牌测运势（holiday_card）──")
    try:
        r = concepts_api("/v1/holiday_card/info",
                         params={"act_sign": CONCEPTS_ACT_SIGN})
    except Exception as e:                # noqa: BLE001
        log(f"    ! 查询失败: {e}")
        return 0
    if not resp_ok(r):
        log(f"    · info 异常: {r.get('errmsg') or r.get('errcode')}")
        return 0
    d = r.get("data") or {}
    state = d.get("state") or ""
    cur = int(d.get("current_round") or 0)
    top = int(d.get("max_round") or 3)
    if state.startswith("FROZEN"):
        log(f"    · 已冻结（{state}），解冻 share_code={d.get('share_code')}")
        return 0
    got = 0
    for rnd in range(cur + 1, top + 1):
        try:
            rr = concepts_api("/v1/holiday_card/draw",
                              data={"act_sign": CONCEPTS_ACT_SIGN, "round": rnd},
                              method="POST")
        except Exception as e:            # noqa: BLE001
            log(f"    ! 第{rnd}轮异常: {e}")
            break
        if not resp_ok(rr):
            break
        rd = rr.get("data") or {}
        secs = int(rd.get("reward_seconds") or 0)
        got += secs
        log(f"    ✓ 第{rnd}轮: {rd.get('prize_name')} +{secs}s")
        if rd.get("award_handler") == "no_award":
            try:
                r2 = concepts_api("/v1/holiday_card/info",
                                  params={"act_sign": CONCEPTS_ACT_SIGN})
                st2 = ((r2.get("data") or {}).get("state") or "")
                if st2.startswith("FROZEN"):
                    log(f"    · 冻结于 {st2}，share_code="
                        f"{(r2.get('data') or {}).get('share_code')}")
                    break
            except Exception:             # noqa: BLE001
                pass
        time.sleep(2)
    log(f"  ── 翻牌结束 +{got} 秒 VIP（≈{got / 86400:.2f} 天）──")
    return got


WELFARE_READ = [
    ("/v1/invite/share_act_info", None, "GET"),
    ("/v1/invite/award_tips", {"show_box": 1}, "GET"),
    ("/v2/invite/award_list", {"last_id": 0}, "GET"),
    ("/v1/invite/get_invitation_code", None, "GET"),
    ("/v1/invite/get_user_invite_list", {"last_id": 0}, "GET"),
    ("/v1/invite/rank_list", {"is_prev": 0}, "GET"),
    ("/v5/user/get_account_stat", {"supper_sign": 0}, "GET"),
    ("/v1/activity/get_listen_song_task", {"source_id": 18, "get_stats": 1}, "GET"),
    ("/v1/ad/get_ad_vip_time", None, "GET"),
    ("/v1/free_package/get_vip_task", None, "GET"),
    ("/v1/popup/check_popup", None, "GET"),
]

ID_KEYS = {"box_id", "bsid", "period_id", "record_id",
           "invitation_code", "free_state", "is_new_user", "award_id"}

def find_values(obj, names, out=None, depth=0):
    if out is None:
        out = {}
    if depth > 8:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in names and not isinstance(v, (dict, list)):
                out.setdefault(k, [])
                if v not in out[k]:
                    out[k].append(v)
            find_values(v, names, out, depth + 1)
    elif isinstance(obj, list):
        for x in obj:
            find_values(x, names, out, depth + 1)
    return out


def welfare_scan():
    log("  ── 福利中心扫描 ──")
    got = {}
    for path, params, method in WELFARE_READ:
        try:
            r = youth_api(path, params=params, method=method)
            got[path] = r
            if resp_ok(r):
                d = r.get("data")
                brief = (",".join(list(d.keys())[:8]) if isinstance(d, dict)
                         else f"list[{len(d)}]" if isinstance(d, list) else "")
                log(f"    ✓ {path}  {brief}")
            else:
                log(f"    · {path}  {resp_err(r)}")
        except Exception as e:            # noqa: BLE001
            log(f"    ! {path} 异常: {e}")
        time.sleep(1)
    return got


def welfare_claim(scan):
    """自动领取福利中心所有可拿的（盲盒/抽奖/排行榜/新人VIP/任务上报）"""
    ids = {}
    for path, r in scan.items():
        for k, vals in find_values(r, ID_KEYS).items():
            ids.setdefault(k, [])
            for v in vals:
                if v not in ids[k]:
                    ids[k].append(v)
    log(f"    发现 id: { {k: v[:3] for k, v in ids.items()} }")

    # 1) 分享任务上报（无 body，首抽给 vip3h；已抽报 161003 不影响）
    try:
        r = youth_api("/v1/invite/task_report", method="POST")
        if resp_ok(r):
            log(f"    ✓ task_report: {json.dumps(r.get('data'), ensure_ascii=False)[:120]}")
        else:
            log(f"    · task_report: {resp_err(r)}")
    except Exception as e:                # noqa: BLE001
        log(f"    ! task_report 异常: {e}")
    time.sleep(1)

    # 2) 新人免费 VIP（按期领，已领报 232005 自动跳过）
    try:
        r = youth_api("/v5/user/get_account_stat", params={"supper_sign": 0})
        if resp_ok(r):
            signin = ((r.get("data") or {}).get("signin_list") or [])
            for s in signin:
                if int(s.get("receive_status") or 0) == 0 and s.get("period_id"):
                    rr = youth_api("/v1/activity/receive_new_user_vip",
                                   data={"period_id": s["period_id"]}, method="POST")
                    ok = resp_ok(rr)
                    log(f"    {'✓' if ok else '·'} 新人VIP period={s['period_id']}"
                        f" {'' if ok else resp_err(rr)}")
                    time.sleep(1)
    except Exception as e:                # noqa: BLE001
        log(f"    ! 新人VIP 异常: {e}")

    # 3) 开盲盒（有 box_id 才有效）
    for box in ids.get("box_id", [])[:10]:
        if not box:
            continue
        try:
            r = youth_api("/v1/invite/open_blind_box",
                          params={"box_id": box}, method="POST")
            log(f"    {'✓' if resp_ok(r) else '·'} 盲盒 {box}"
                f" {'' if resp_ok(r) else resp_err(r)}")
        except Exception as e:            # noqa: BLE001
            log(f"    ! 盲盒异常: {e}")
        time.sleep(1)

    # 4) 抽奖（act_id=352，需邀请获得机会；无资格报「没有资格抽奖」自动跳过）
    for bsid in ids.get("bsid", [])[:10]:
        if not bsid:
            continue
        try:
            r = youth_api("/v1/lottery/draw",
                          params={"act_id": YOUTH_ACT_ID},
                          data={"bsid": bsid}, method="POST")
            log(f"    {'✓' if resp_ok(r) else '·'} 抽奖 {bsid}"
                f" {'' if resp_ok(r) else resp_err(r)}")
        except Exception as e:            # noqa: BLE001
            log(f"    ! 抽奖异常: {e}")
        time.sleep(1)

    # 5) 排行榜奖励（上榜才有资格）
    try:
        r = youth_api("/v1/invite/receive_rank_award", method="POST")
        if resp_ok(r):
            log(f"    ✓ 排行榜奖励: {json.dumps(r.get('data'), ensure_ascii=False)[:120]}")
        else:
            log(f"    · 排行榜奖励: {resp_err(r)}")
    except Exception as e:                # noqa: BLE001
        log(f"    ! 排行榜异常: {e}")


def welfare_flow():
    """福利中心：扫描 → 自动领取"""
    scan = welfare_scan()
    welfare_claim(scan)


def listen_song_report():
    """
    听歌上报（2006 的判定通道）：
    POST /youth/v2/report/listen_song  body {"mixsongid": N}
    实测：合法歌曲 status=1；重复报 30002；非法 id 130012。
    领 2006 前先报 1~2 首真实歌曲提高判定通过率。
    """
    # 常驻热门歌曲 mixsongid（真实存在的曲库 id）
    songs = [937093, 3146767, 116505, 6015206, 967613]
    ok = 0
    for sid in songs[:2]:
        try:
            r = youth_api("/v2/report/listen_song",
                          data={"mixsongid": sid}, method="POST")
            if resp_ok(r):
                ok += 1
        except Exception:                 # noqa: BLE001
            pass
        time.sleep(1)
    if ok:
        log(f"    ✓ 听歌上报 {ok} 次")
    return ok


def self_test():
    p = {"appid": "3116", "clientver": "11571",
         "dfid": "1J9A8J1ZDCDy4OPWYB4Yj6c2",
         "mid": "117031343721896449724314978024697721034",
         "srcappid": "2919", "token": "T", "userid": "2247744797", "uuid": "-"}
    got = make_sign(p)
    sample = ("appid=3116clientver=11571dfid=1J9A8J1ZDCDy4OPWYB4Yj6c2"
              "mid=117031343721896449724314978024697721034srcappid=2919"
              "token=Tuserid=2247744797uuid=-")
    expect = hashlib.md5((SALT + sample + SALT).encode()).hexdigest()
    if got != expect:
        log(f"  ✗ 签名实现异常")
        return False
    log(f"  ✓ 签名自检通过: {got}")
    return True


# ============================================================================
#  入口

# ============================================================================
#  福利签到适配层
# ============================================================================
NAME = "酷狗概念版"
GROUP = "音乐"
DESCRIPTION = "酷狗概念版：签到、每日任务、创意视频、直达广告、我页广告、奖励翻倍、盲盒/新人 VIP/翻牌、听歌上报与福利中心。"
ADS_REMOVED: list[str] = []
NOTES = [
    "账号格式：备注#token#userid#mid#dfid#devid（每行一个）；缺 mid/dfid 时按原脚本算法由 token 推导。",
    "「1105 定时领取循环」默认开启：按服务端冷却等待逐次领取，最长约 20 分钟；可在配置里关闭。",
    "广告任务与奖励翻倍已恢复并默认开启，可分别在配置中关闭。",
    "2124 下载试玩依赖广告 SDK 回传，原脚本未实现该流程，仍会跳过；其余任务以服务端实际开放与奖励为准。",
]

FIELDS = [
    {"key": "accounts", "label": "账号（每行一个：备注#token#userid#mid#dfid#devid）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "账号1#token#userid#mid#dfid#devid"},
    {"key": "ad_enable", "label": "广告任务（创意视频 / 直达广告 / 我页广告）", "type": "bool", "default": True},
    {"key": "double_enable", "label": "领取奖励翻倍", "type": "bool", "default": True},
    {"key": "loop_1105_enable", "label": "运行 1105 定时领取循环（等待冷却）", "type": "bool", "default": True},
    {"key": "loop_1105_rounds", "label": "1105 最多轮数", "type": "int", "default": 40},
    {"key": "loop_1105_max_wait", "label": "1105 单次最长等待（秒）", "type": "int", "default": 1200},
    {"key": "delay_min", "label": "请求最小间隔（秒）", "type": "float", "default": 1.2},
    {"key": "delay_max", "label": "请求最大间隔（秒）", "type": "float", "default": 2.5},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}


def parse_accounts_config(raw):
    global _RAW_ACCOUNTS
    _RAW_ACCOUNTS = (raw or "").strip()
    return parse_accounts()


def _run_account(acc, log, loop_enable):
    set_current_account(acc)
    log(f"━━━ 账号 [{acc['remark']}] userid={acc['userid']} ━━━")
    res = {"name": acc.get("remark", ""), "ok": False, "before": 0, "after": 0, "gain": 0,
           "task_coins": 0, "loop_coins": 0, "error": ""}
    if not self_test():
        res["error"] = "签名自检失败"
        return res
    try:
        acc0 = get_account()
        before = int((acc0.get("account") or {}).get("balance_coins") or 0)
        res["before"] = before
        log(f"  起始金币: {before}")
    except Exception as e:  # noqa: BLE001
        log(f"  ! 读取余额失败(账号可能失效): {e}")
        res["error"] = f"读取余额失败(Token失效): {e}"
        return res

    try:
        listen_song_report()
    except Exception as e:  # noqa: BLE001
        log(f"  ! 听歌上报异常(忽略): {e}")
    try:
        welfare_flow()
    except Exception as e:  # noqa: BLE001
        log(f"  ! 福利中心异常(忽略): {e}")
    try:
        res["task_coins"] = collect_tasks() or 0
    except Exception as e:  # noqa: BLE001
        log(f"  ! 任务流程异常: {e}")
    if loop_enable:
        try:
            res["loop_coins"] = loop_1105() or 0
        except Exception as e:  # noqa: BLE001
            log(f"  ! 1105 循环异常: {e}")
    try:
        holiday_flip()
    except Exception as e:  # noqa: BLE001
        log(f"  ! 翻牌异常: {e}")
    try:
        acc1 = get_account()
        after = int((acc1.get("account") or {}).get("balance_coins") or 0)
        res["after"] = after
        res["gain"] = after - before
        res["ok"] = True
        log(f"  结束金币: {after}   本次净增 +{after - before} ({(after - before) / 10000.0:.2f} 元)")
    except Exception as e:  # noqa: BLE001
        log(f"  ! 读取余额失败: {e}")
        res["after"] = before + res["task_coins"] + res["loop_coins"]
        res["gain"] = res["task_coins"] + res["loop_coins"]
        res["ok"] = True
    return res


def run(config, log):
    global _LOG
    _LOG = log
    accounts = parse_accounts_config(config.get("accounts", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置账号", "error": "请填写酷狗概念版账号（备注#token#userid#mid#dfid#devid）", "accounts": []}
    CFG["delay_min"] = max(0.0, float(config.get("delay_min", 1.2) or 1.2))
    CFG["delay_max"] = max(CFG["delay_min"], float(config.get("delay_max", 2.5) or 2.5))
    CFG["loop1105_rounds"] = max(1, int(config.get("loop_1105_rounds", 40) or 40))
    CFG["loop1105_max_wait"] = max(0, int(config.get("loop_1105_max_wait", 1200) or 1200))
    loop_enable = bool(config.get("loop_1105_enable", True))
    CFG["skip_taskids"] = [2124] if config.get("ad_enable", True) else [9, 45, 2022, 2124]
    CFG["double_always"] = bool(config.get("double_enable", True))
    log(f"共 {len(accounts)} 个账号")
    results = []
    for index, acc in enumerate(accounts, 1):
        try:
            results.append(_run_account(acc, log, loop_enable))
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
    global _LOG
    _LOG = log
    accounts = parse_accounts_config(config.get("accounts", ""))
    if not accounts:
        raise ValueError("未配置账号")
    rows = []
    for acc in accounts:
        set_current_account(acc)
        try:
            acc0 = get_account()
            a = acc0.get("account") or {}
            st = get_sign_state()
            today = next((x for x in st.get("list", []) if x.get("today") == 1), None)
            signed = bool(today and today.get("state") != 0)
            rows.append({"name": acc["remark"], "ok": True, "balance": a.get("balance_coins"),
                         "cash": float(a.get("cash") or 0), "signed_today": signed})
            log(f"[{acc['remark']}] 金币 {a.get('balance_coins')}，今日{'已签' if signed else '未签'}")
        except Exception as e:  # noqa: BLE001
            rows.append({"name": acc["remark"], "ok": False, "error": str(e)})
            log(f"[{acc['remark']}] 查询失败: {e}")
    return {"accounts": rows}
