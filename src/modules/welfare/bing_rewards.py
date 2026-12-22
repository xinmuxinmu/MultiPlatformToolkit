"""必应积分（国内版）—— 福利签到适配版

移植自《必应积分助手_v1.4.1.py》：每日搜索、每日集、问答 Quiz、
每日精选任务、签到/连续打卡、领取待领取积分。适配层在文件末尾（run / status）。
原脚本没有广告类任务。
"""
import json
import os
import re
import time
import random
import requests
from urllib.parse import unquote_plus

# ============== 配置 ============
BASE = "https://cn.bing.com"
REWARDS_PANEL = "https://cn.bing.com/rewards/panelflyout?channel=bingflyout&partnerId=BingRewards"
REWARDS_API = "https://rewards.bing.com/api/getuserinfo?type=1"
# v1.4.0：earn 页面（含全部 offer 列表 + 积分 + 连续打卡），dashboard 用于解析连续打卡
EARN_PANEL = "https://rewards.bing.com/earn"
DASHBOARD = "https://rewards.bing.com/dashboard"

PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 Edg/128.0.0.0")
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36")

# 正常人类搜索词库（分类随机，避免一言 API 的奇怪句子）
NORMAL_SEARCH_TERMS = [
    # ========= 生活日常 =======
    "今天天气", "天气预报", "附近美食推荐", "家常菜做法", "早餐吃什么",
    "晚餐食谱", "减肥餐", "快递查询", "火车票", "机票价格",
    "附近酒店", "超市营业时间", "药店", "医院挂号", "公交路线",
    "地铁线路", "打车优惠", "外卖优惠券", "家政服务", "搬家公司",
    "水电缴费", "燃气费查询", "物业费", "停车位", "洗车",
    "汽车保养", "违章查询", "驾照换证", "身份证办理", "社保查询",
    "公积金", "个税计算", "银行利率", "理财产品", "保险推荐",
    # ========= 科技数码 =======
    "最新手机推荐", "笔记本电脑排行", "科技新闻", "AI工具", "Python教程",
    "软件下载", "电脑技巧", "WiFi设置", "路由器推荐", "固态硬盘",
    "机械键盘", "鼠标推荐", "显示器推荐", "显卡排行", "CPU对比",
    "主板推荐", "电源推荐", "机箱推荐", "散热器", "耳机推荐",
    "音箱推荐", "智能手表", "手环推荐", "平板推荐", "电子书阅读器",
    "投影仪", "扫地机器人", "空气净化器", "加湿器", "电动牙刷",
    # ========= 娱乐休闲 =======
    "电影推荐", "电视剧排行", "音乐排行榜", "游戏攻略", "小说推荐",
    "旅游攻略", "景点推荐", "拍照技巧", "综艺推荐", "演唱会门票",
    "话剧演出", "展览推荐", "博物馆", "动物园", "游乐园",
    "滑雪场", "温泉", "民宿推荐", "露营装备", "钓鱼技巧",
    "宠物饲养", "花卉养殖", "手工DIY", "绘画教程", "书法入门",
    "吉他教程", "钢琴入门", "舞蹈教学", "健身计划", "瑜伽入门",
    # ========= 学习提升 =======
    "英语学习", "考研资料", "公务员考试", "在线课程", "学习方法",
    "知识问答", "读书笔记", "考证", "雅思", "托福",
    "四六级", "教师资格证", "会计证", "心理咨询师", "健康管理师",
    "编程入门", "数据分析", "设计教程", "办公软件技巧", "PPT模板",
    "Excel技巧", "Word教程", "简历模板", "面试技巧", "职场沟通",
    # ========= 购物消费 =======
    "淘宝热销", "京东比价", "优惠券", "打折", "性价比推荐",
    "商品评价", "品牌对比", "拼多多", "双十一", "618",
    "年货节", "双十二", "会员日", "秒杀", "团购",
    "海淘", "代购", "奢侈品", "二手交易", "闲鱼",
    "转转", "得物", "小红书种草", "什么值得买", "慢慢买",
    # ========= 热点资讯 =======
    "今日新闻", "热点事件", "热搜榜", "微博热搜", "知乎热榜",
    "抖音热点", "B站热门", "头条新闻", "澎湃新闻", "36氪",
    "虎嗅", "知乎日报", "少数派", "差评", "酷安",
    "IT之家", "快科技", "太平洋电脑网", "中关村在线", "汽车之家",
]

used_terms = set()


# ============== 运行日志回调（适配层注入） ==============
_LOG = None


def log(msg):
    if _LOG is not None:
        _LOG(str(msg))
    else:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def log_title(msg):
    log(msg)


def parse_cookie(s):
    c = {}
    for part in s.split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            c[k.strip()] = v.strip()
    return c


def get_search_term():
    """生成正常人类搜索词，随机词库 + 随机修饰，去重"""
    for _ in range(30):
        base = random.choice(NORMAL_SEARCH_TERMS)
        modifier = random.choice(["", "", "", "", "2026", "最新", "推荐", "攻略",
                                   "大全", "哪个好", "怎么样", "2026年", "排行"])
        term = f"{base} {modifier}".strip() if modifier else base
        if term not in used_terms and 0 < len(term) <= 30:
            return term
    return f"{random.choice(NORMAL_SEARCH_TERMS)} {int(time.time()) % 1000}"


def make_session(cookie_str):
    session = requests.Session()
    session.cookies.update(parse_cookie(cookie_str))
    return session


def get_headers(ua, referer=None):
    h = {
        "User-Agent": ua,
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                   "image/avif,image/webp,*/*;q=0.8"),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if referer:
        h["Referer"] = referer
    return h


def get_username(session):
    """从必应首页获取账号名称"""
    try:
        r = session.get("https://cn.bing.com/", headers=get_headers(PC_UA), timeout=10)
        m = re.search(r'id="id_n"[^>]*>([^<]+)<', r.text)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return None


def _panel_view_model(html):
    """解析面板里的 window.flyoutViewModel JSON（未登录/登录态都走这个结构）。"""
    text = html or ""
    marker = "window.flyoutViewModel"
    idx = text.find(marker)
    if idx < 0:
        return None
    eq = text.find("=", idx)
    if eq < 0:
        return None
    start = text.find("{", eq)
    if start < 0:
        return None
    end = text.find("</script>", start)
    raw = text[start:end if end > 0 else len(text)].strip().rstrip(";").strip()
    try:
        data = json.loads(raw)
    except Exception:
        # 少数页面会在 JSON 后面再跟一行脚本，退回到最后一个右花括号
        last = raw.rfind("}")
        if last <= 0:
            return None
        try:
            data = json.loads(raw[:last + 1])
        except Exception:
            return None
    return data if isinstance(data, dict) else None


def _view_model_user(vm):
    if not isinstance(vm, dict):
        return None
    ui = vm.get("userInfo") or {}
    if not (vm.get("isRewardsUser") is True or ui.get("isRewardsUser") is True):
        return None
    name = ""
    for source in (ui.get("profile"), ui, vm):
        if not isinstance(source, dict):
            continue
        for key in ("name", "displayName", "userName", "fullName", "nickName", "gamertag"):
            value = source.get(key)
            if isinstance(value, str) and value.strip() and value.strip().lower() not in ("none", "null"):
                name = value.strip()
                break
        if name:
            break
    balance = ui.get("balance", vm.get("balance"))
    try:
        balance = int(balance) if balance is not None else None
    except (TypeError, ValueError):
        balance = None
    return {"name": name, "balance": balance, "vm": vm}


def get_rewards_user(session):
    """确认 Rewards 登录态；新版 rewards.bing.com 走 OAuth 时以 earn 页是否可访问为准。"""
    try:
        r = session.get(REWARDS_PANEL, headers=get_headers(PC_UA), timeout=15)
        if r.status_code == 200:
            vm = _panel_view_model(r.text)
            info = _view_model_user(vm)
            if info:
                info["html"] = r.text
                return info
    except Exception:
        pass
    try:
        r = session.get(EARN_PANEL, headers=get_headers(PC_UA, DASHBOARD), timeout=20)
        if r.status_code != 200:
            return None
        final_url = str(r.url or "")
        text = r.text or ""
        if "login.live.com" in final_url or "oauth20_authorize" in final_url:
            return None
        if "登录 Microsoft Rewards" in text or "登录到 Microsoft 帐户" in text:
            return None
        plain = _unescape_html(text)
        name = ""
        for pat in (r'"userName"\s*:\s*"([^"]+)"', r'"displayName"\s*:\s*"([^"]+)"',
                    r'"name"\s*:\s*"([^"]+)"[^{}]*?"instrument"\s*:\s*\{[^{}]*?"name"\s*:\s*"HeaderProfile_Profile"',
                    r'"profile"\s*:\s*\{[^{}]*?"name"\s*:\s*"([^"]+)"'):
            m = re.search(pat, plain, re.S)
            if m and m.group(1).strip():
                name = m.group(1).strip()
                break
        return {"name": name, "balance": get_points_from_html(text), "html": text, "source": "earn"}
    except Exception:
        return None


def verify_cookie(cookie):
    """供快捷登录校验用：返回 (是否已登录, 账号显示名)。"""
    try:
        info = get_rewards_user(make_session(cookie))
    except Exception:
        return False, ""
    if not info:
        return False, ""
    return True, info.get("name") or ""


def _require_rewards_user(session):
    info = get_rewards_user(session)
    if not info:
        raise ValueError("必应 Cookie 未登录或已失效（缺少完整登录 Cookie），请点「快捷登录」用 Microsoft 账号登录")
    return info


# ============== 核心功能 ============
def do_search(session, term, ua=PC_UA):
    """执行一次搜索并上报积分。

    2026-12 新版必应：搜索页加载后，页面 JS 会对
    /rewardsapp/reportActivity 发 POST（参数 IG/IID/q/form=QBRE/ajaxreq=1，
    表单体 url=<搜索页URL>&V=web）才会真正加搜索分（3 分/次）。
    只 GET 搜索页不会加分。
    """
    from urllib.parse import urlencode
    search_url = f"{BASE}/search?" + urlencode({"q": term, "form": "QBRE"})
    try:
        r = session.get(search_url, headers=get_headers(ua, f"{BASE}/"), timeout=15)
        if r.status_code != 200:
            return False
        ig, iid = extract_ig_iid(r.text)
        if not ig:
            return False
        report_url = f"{BASE}/rewardsapp/reportActivity?" + urlencode({
            "IG": ig, "IID": iid, "q": term, "form": "QBRE", "ajaxreq": "1",
        })
        body = urlencode({"url": r.url or search_url, "V": "web"})
        rr = session.post(report_url, data=body, headers={
            "User-Agent": ua,
            "Referer": r.url or search_url,
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "*/*",
        }, timeout=15)
        return rr.status_code == 200 and '"IsAuthenticated":true' in (rr.text or "")
    except Exception as e:
        log(f"  搜索异常: {e}")
        return False


def extract_daily_set_activities(html):
    """
    提取每日集活动（v1.4.1 重写）。
    2026-11 新页面结构：dailySetItems 数组里每个元素自带
      destination / isCompleted / offerId / points / hash
    老页面是 "destinationUrl"，两种都兼容。
    """
    activities = []
    if not html:
        return activities
    text = html.replace('\\"', '"')
    seen = set()

    # 新结构：按 offerId 定位，向前回溯取同一对象里的字段
    for m in re.finditer(r'"offerId"\s*:\s*"(Gamification_DailySet[^"]*)"', text):
        oid = m.group(1)
        if oid in seen:
            continue
        start = text.rfind('{"', max(0, m.start() - 2000), m.start())
        if start < 0:
            start = text.rfind('{"date"', max(0, m.start() - 2000), m.start())
        block = text[start if start >= 0 else max(0, m.start() - 1500):m.end() + 300]
        dest = re.search(r'"(?:destination|destinationUrl)"\s*:\s*"(https?://[^"]+)"', block)
        if not dest:
            continue
        done = re.search(r'"isCompleted"\s*:\s*(true|false)', block)
        pts = re.search(r'"points"\s*:\s*([0-9]+)', block)
        title = re.search(r'"title"\s*:\s*"([^"]*)"', block)
        hs = re.search(r'"hash"\s*:\s*"([0-9a-f]{40,64})"', block)
        seen.add(oid)
        activities.append({
            "hash": hs.group(1) if hs else "",
            "url": dest.group(1).replace("\\u0026", "&").replace("&amp;", "&").replace('\\"', '"'),
            "complete": bool(done and done.group(1) == "true"),
            "offer_id": oid,
            "points": int(pts.group(1)) if pts else 0,
            "title": title.group(1) if title else oid[-8:],
        })
    if activities:
        return activities

    # 老结构兜底：destinationUrl + rnoreward 关键字
    urls = re.findall(r'"destinationUrl"\s*:\s*"(https?://[^"]*bing\.com/search\?[^"]*)"', html)
    for url in urls:
        url = url.replace("\\u0026", "&").replace("&amp;", "&").replace("\\u0022", "%22")
        if any(k in url for k in ["rnoreward", "DailySet", "ML2X9E", "ML2X9F", "tgrew4", "ML2G76"]):
            if url not in seen:
                seen.add(url)
                activities.append({"url": url, "complete": False, "offer_id": "",
                                   "points": 0, "title": ""})
    return activities


def get_daily_set_status(html):
    """获取每日集完成状态，如 '1/3'（兼容新旧两种页面）"""
    text = (html or "").replace('\\"', '"')
    # 新页面：dailyset 卡片的 streak 模型（先定位 type=dailyset，避免抓到 edge/bingapp 的进度）
    m = re.search(r'"type"\s*:\s*"dailyset"[^}]*?"activitiesCompleted"\s*:\s*(\d+)[^}]*?"activitiesTotal"\s*:\s*(\d+)', text, re.S)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r'partner_dset_titleArg0"\s*:\s*"(\d+)"', html)
    m2 = re.search(r'partner_dset_titleArg1"\s*:\s*"(\d+)"', html)
    if m and m2:
        return int(m.group(1)), int(m2.group(1))
    # 备用：从文本匹配
    m = re.search(r'每日集\((\d+)/(\d+)\s*活动\)', html)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None, None


def get_daily_search_status(html):
    """获取每日搜索积分状态，返回 (已赚, 上限)

    v1.4.0：兼容微软调整每日上限、以及 earn/dashboard 页面的新字段写法。
    """
    if not html:
        return None, None
    # 1. 面板里用 pointProgress/pointProgressMax 表示进度，每日搜索上限是 15
    for m in re.finditer(r'"pointProgressMax"\s*:\s*15\s*,\s*"pointProgress"\s*:\s*(\d+)', html):
        return int(m.group(1)), 15
    for m in re.finditer(r'"pointProgress"\s*:\s*(\d+)\s*,\s*"pointProgressMax"\s*:\s*15', html):
        return int(m.group(1)), 15
    # 2. earn/dashboard 页面的写法（2026-11-08 抓包）：
    #    "pointsCounters":{"dailyOffer":7,"pc":{"max":15,"progress":15,"originalMax":15},...}
    text = html.replace('\\"', '"')
    m = re.search(r'"pc"\s*:\s*\{\s*"max"\s*:\s*(\d+)\s*,\s*"progress"\s*:\s*(\d+)', text)
    if m:
        return int(m.group(2)), int(m.group(1))
    # 3. 泛化兜底：任意上限顺序颠倒的写法
    for m in re.finditer(r'pointProgressMax\\?"\s*:\s*(\d+)\s*,\s*\\?"pointProgress\\?"\s*:\s*(\d+)', html):
        mx, cur = int(m.group(1)), int(m.group(2))
        if 0 < cur <= mx <= 60:
            return cur, mx
    return None, None


def extract_ig_iid(html):
    """从搜索页面 HTML 提取 IG 和 IID"""
    ig = ""
    iid = "SERP.5057"
    m = re.search(r'IG["\s:=]+([A-Fa-f0-9]{32})', html)
    if m:
        ig = m.group(1)
    m = re.search(r'IID["\s:=]+(SERP\.\d+)', html)
    if m:
        iid = m.group(1)
    return ig, iid


def extract_quiz_total(html):
    """从Quiz页面提取总题数"""
    for m in re.finditer(r'(\d+)\s*/\s*(\d+)', html):
        cur, tot = int(m.group(1)), int(m.group(2))
        if tot in (3, 5, 7, 10) and 1 <= cur <= tot:
            return tot
    return None


def get_quiz_panel_status(html, quiz_url):
    """从面板 / earn 页提取指定 Quiz 的完成状态，返回 (已完成布尔值, 总积分)"""
    q_match = re.search(r'[?&]q=([^&]+)', quiz_url)
    if not q_match:
        return None, None
    q_text = q_match.group(1)
    for act in _activities_from_html(html):
        if q_text in (act.get("url") or ""):
            return bool(act.get("completed")), act.get("points") or None
    for m in re.finditer(r'(?:destinationUrl|destination)"\s*:\s*"([^"]*)"', html or "", re.I):
        if q_text in m.group(1):
            start = max(0, m.start() - 2000)
            end = min(len(html), m.end() + 300)
            block = html[start:end]
            prog = re.search(r'"pointProgress"\s*:\s*(\d+)', block)
            pmax = re.search(r'"pointProgressMax"\s*:\s*(\d+)', block)
            if prog and pmax:
                return int(prog.group(1)) >= int(pmax.group(1)), int(pmax.group(1))
    return None, None


def report_activity(session, activity_url, page_html, ig, iid):
    """调用 reportActivity API 触发积分"""
    from urllib.parse import urlparse, parse_qs, urlencode
    parsed = urlparse(activity_url.replace("www.bing.com", "cn.bing.com"))
    params = parse_qs(parsed.query)
    report_params = {
        "IG": ig,
        "IID": iid,
        "q": params.get("q", [""])[0],
    }
    for k in ["form", "FORM", "OCID", "PUBL", "CREA", "filters"]:
        if k in params:
            report_params[k] = params[k][0]
    report_params["rnoreward"] = "1"
    report_params["ajaxreq"] = "1"

    report_url = "https://cn.bing.com/rewardsapp/reportActivity?" + urlencode(report_params)
    try:
        r = session.post(report_url, headers={
            "User-Agent": PC_UA,
            "Referer": activity_url.replace("www.bing.com", "cn.bing.com"),
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }, timeout=15)
        return r.status_code == 200
    except Exception:
        return False


# /earn 路由的 Next Router State Tree（与账号无关，路由结构固定）
EARN_ROUTER_TREE = "%5B%22%22%2C%7B%22children%22%3A%5B%22(nav)%22%2C%7B%22children%22%3A%5B%22earn%22%2C%7B%22children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C0%5D%7D%2Cnull%2Cnull%2C0%5D%7D%2Cnull%2Cnull%2C0%5D%7D%2Cnull%2Cnull%2C16%5D"


def report_offer_v2(session, page_html, offer_hash, offer_id, referer=None):
    """
    v1.4.1：走 Rewards 新版 Server Action 上报活动完成。
    真机抓包（2026-11-08）确认：
      POST https://rewards.bing.com/earn?section=streaks
      next-action: <REPORT_ACTION_ID>
      体: ["<offer 的 hash>",11,{"offerid":"<offerId>","isPromotional":"$undefined","timezoneOffset":"-480"}]
      回: 0:{...}\n1:true     ← 1:true 即成功
    比旧的 cn.bing.com/rewardsapp/reportActivity 稳定得多。
    """
    url = "https://rewards.bing.com/earn?section=streaks"
    body = json.dumps([offer_hash, 11, {
        "offerid": offer_id,
        "isPromotional": "$undefined",
        "timezoneOffset": "-480",
    }], ensure_ascii=False, separators=(",", ":"))
    h = _action_headers(page_html, referer or url, REPORT_ACTION_ID)
    h["next-router-state-tree"] = EARN_ROUTER_TREE
    try:
        r = session.post(url, headers=h, data=body, timeout=20)
        if r.status_code >= 400:
            return False
        return "1:true" in (r.text or "")
    except Exception:
        return False


def complete_daily_set(session, delay_min, delay_max):
    """完成每日集活动（v1.4.1：改走 earn 页面 + 新版 Server Action 上报）"""
    log_title("======== 每日集 ========")
    html = get_earn_page(session)
    if not html:
        try:
            r = session.get(REWARDS_PANEL, headers=get_headers(PC_UA), timeout=15)
            html = r.text if r.status_code == 200 else ""
        except Exception as e:
            log(f"  面板访问异常: {e}")
            return 0
    if not html:
        log("  面板访问失败")
        return 0

    done, total = get_daily_set_status(html)
    if done is not None:
        log(f" 当前进度: {done}/{total}")
        if done >= total:
            log(" ✅ 每日集已全部完成")
            return total

    activities = extract_daily_set_activities(html)
    log(f"  提取到 {len(activities)} 个活动")
    pending = [a for a in activities if not a["complete"]]
    log(f"  未完成: {len(pending)} 个")

    for i, act in enumerate(pending):
        url = act["url"]
        log(f"  活动[{i+1}]: {act['title'] or url[:50]} (+{act['points']}分)")
        # 1. 先访问活动页（拿到 IG/IID，也让微软记录浏览行为）
        page = ""
        try:
            r = session.get(url, headers=get_headers(PC_UA, "https://rewards.bing.com/earn"), timeout=20)
            if r.status_code == 200:
                page = r.text
            else:
                log(f"    页面 status={r.status_code}")
        except Exception as e:
            log(f"    页面异常: {e}")

        # 2. 新版上报（hash + offerId）
        ok = False
        h = act.get("hash", "")
        if h and act.get("offer_id"):
            ok = report_offer_v2(session, html, h, act["offer_id"], "https://rewards.bing.com/earn?section=streaks")
            log(f"    {'✅ 积分已触发' if ok else '❌ 新版上报失败'}")

        # 3. 旧版兜底
        if not ok and page:
            ig, iid = extract_ig_iid(page)
            if ig:
                ok = report_activity(session, url, page, ig, iid)
                log(f"    {'✅ 旧接口已触发' if ok else '❌ 旧接口失败'}")
        time.sleep(random.randint(delay_min, delay_max))

    # 复查
    html2 = get_earn_page(session)
    done2, total2 = get_daily_set_status(html2)
    if done2 is not None:
        log(f"  最终进度: {done2}/{total2}")
        return done2
    return done or 0


def extract_quiz_from_html(html):
    """从页面 HTML 提取 quiz 问题和选项，返回 (question, options, user_id)"""
    # 提取选项：支持单引号和双引号属性
    opt_pattern = (r'''class=["'][^"']*btq_opt[^"']*["'][\s\S]*?'''
                   r'''href=["']([^"']+)["'][\s\S]*?'''
                   r'''acf-button-standard__label["'][^>]*>([^<]+)</div>''')
    options = []
    for m in re.finditer(opt_pattern, html):
        href = m.group(1).replace("&amp;", "&")
        text = m.group(2).strip()
        q_match = re.search(r'[?&]q=([^&]+)', href)
        correct = unquote_plus(q_match[1]) if q_match else ""
        options.append({"text": text, "href": href, "correct": correct})

    if not options:
        return None, None, ""

    # 提取问题文本（btq_opts 之前的最后一段文本）
    question = ""
    q_match = re.search(r'([^<>]{10,200})</div>\s*</div>\s*<div class=["\']btq_opts', html)
    if q_match:
        question = q_match.group(1).strip()
    if not question:
        # 备用：找 btq_title 之后的文本
        q_match = re.search(r'btq_title["\'][^>]*>([\s\S]{0,300})', html)
        if q_match:
            t = re.sub(r'<[^>]+>', '', q_match.group(1)).strip()
            question = t[:100]

    # 提取 UserId
    uid_match = re.search(r'"UserId"\s*:\s*"([^"]+)"', html)
    user_id = uid_match.group(1) if uid_match else ""

    return question, options, user_id


def complete_quiz(session, quiz_url, delay_min, delay_max):
    """完成一个 Quiz 的所有题目（自动提取正确答案）"""
    quiz_url = quiz_url.replace("www.bing.com", "cn.bing.com")
    current_url = quiz_url
    completed = 0

    for round_num in range(10):  # 最多 10 题，防止死循环
        try:
            r = session.get(current_url, headers=get_headers(PC_UA), timeout=15)
            if r.status_code != 200:
                break

            question, options, user_id = extract_quiz_from_html(r.text)
            if not options:
                # 只有第一次访问就没题目时，才提示已完成
                if round_num == 0:
                    log_title("======= 每日问答 =======")
                    total_q = extract_quiz_total(r.text)
                    if total_q:
                        log(f" 当前进度: {total_q}/{total_q}")
                    log(" ✅ 每日问答已全部完成")
                return 0

            # 有题目，第一次输出标题
            if round_num == 0:
                log_title("======= 每日问答 =======")

            # 正确答案 = 所有选项的 q 参数（都一样）
            correct_answer = options[0]["correct"]
            # 找到显示文本匹配正确答案的选项
            correct_opt = None
            for opt in options:
                if correct_answer in opt["text"]:
                    correct_opt = opt
                    break
            if not correct_opt:
                # 兜底：选最后一个
                correct_opt = options[-1]

            log(f"  {round_num+1}. {question[:45]}")
            log(f"     正在查找正确答案→ {correct_opt['text']}")

            # 1. POST quiz/record 记录答案
            try:
                record_body = {
                    "PartnerId": "BingQAUX",
                    "QuestionText": question,
                    "OptionText": correct_opt["text"],
                    "UserId": user_id,
                }
                session.post("https://www.bing.com/funapi/api/quiz/record?ajaxreq=1",
                             json=record_body,
                             headers={
                                 "User-Agent": PC_UA,
                                 "Content-Type": "application/json",
                                 "Referer": current_url,
                                 "X-Requested-With": "XMLHttpRequest",
                             }, timeout=10)
            except Exception as e:
                log(f"    quiz/record 异常: {e}")

            # 2. 提取 IG/IID，调用 reportActivity 触发积分
            ig, iid = extract_ig_iid(r.text)
            opt_full_url = correct_opt["href"]
            if opt_full_url.startswith("/"):
                opt_full_url = "https://cn.bing.com" + opt_full_url
            report_activity(session, opt_full_url, r.text, ig, iid)

            completed += 1

            # 3. 访问正确选项链接，获取下一题
            current_url = opt_full_url
            time.sleep(random.randint(delay_min, delay_max))

        except Exception as e:
            log(f"  第{round_num+1}题异常: {e}")
            break

    if completed > 0:
        log(f"  🎉 全部答完（共 {completed} 题）")
    return completed


def _clean_url(url):
    return (str(url or "").replace("\\u0026", "&").replace("\\u0022", "%22")
            .replace("&amp;", "&").replace('\\"', '"').strip())


def _iter_dicts(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _iter_dicts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _iter_dicts(value)


def _activity_from_dict(data):
    url = ""
    for key in ("destinationUrl", "destination", "url", "offerUrl"):
        value = data.get(key)
        if isinstance(value, str) and value.startswith("http"):
            url = _clean_url(value)
            break
    if not url:
        return None
    title = ""
    for key in ("title", "displayName", "titleText", "name", "localizedTitle"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            title = value.strip()
            break
    completed = False
    for key in ("isCompleted", "completed", "isComplete", "complete"):
        if key in data:
            value = data.get(key)
            completed = value is True or str(value).lower() == "true" or value == 1
            break
    locked = False
    for key in ("isLocked", "locked"):
        if key in data:
            locked = data.get(key) is True or str(data.get(key)).lower() == "true"
            break
    points = 0
    for key in ("points", "pointValue", "rewardPoints", "value"):
        try:
            if key in data and data.get(key) is not None:
                points = int(data.get(key))
                break
        except (TypeError, ValueError):
            pass
    oid = data.get("offerId") or data.get("id") or data.get("name") or ""
    return {
        "id": str(oid) if not isinstance(oid, str) else oid,
        "url": url,
        "title": title[:60],
        "points": points,
        "completed": completed,
        "locked": locked,
        "hash": str(data.get("hash") or ""),
        "form": data.get("form"),
        "raw": json.dumps(data, ensure_ascii=False),
    }


def _view_model_activities(html):
    vm = _panel_view_model(html)
    if not vm:
        return []
    out, seen = [], set()
    for data in _iter_dicts(vm):
        if not any(k in data for k in ("offerId", "destinationUrl", "destination")):
            continue
        act = _activity_from_dict(data)
        if not act:
            continue
        key = (act["id"], act["url"])
        if key in seen:
            continue
        seen.add(key)
        out.append(act)
    return out


def _activities_from_html(html):
    """把面板 JSON 活动与 earn 页 RSC 里的 offer 统一成同一种结构。"""
    acts, seen = [], set()
    for act in _view_model_activities(html):
        key = (act["id"], act["url"])
        if key not in seen:
            seen.add(key)
            acts.append(act)
    for offer in extract_offers(html):
        act = dict(offer)
        url = _clean_url(act.get("dest") or act.get("url") or "")
        if not url:
            continue
        key = (act.get("id") or "", url)
        if key in seen:
            continue
        seen.add(key)
        act["url"] = url
        acts.append(act)
    return acts


def extract_quiz_urls(html):
    """从 Rewards 面板 / earn 页提取所有 Quiz URL（兼容新旧字段名）。"""
    urls = []

    def add(url, title=""):
        url = _clean_url(url)
        low = url.lower()
        label = str(title or "").lower()
        is_quiz = ("quiz" in low or "quote" in low or "你知道" in label
                   or "问答" in label or "测验" in label or "quiz" in label)
        if not is_quiz:
            return
        if "dailyset" in low or "rnoreward" in low:
            return
        if url and url not in urls:
            urls.append(url)

    for act in _activities_from_html(html):
        add(act.get("url") or "", act.get("title") or "")
    text = _unescape_html(html or "")
    for m in re.finditer(r'"(?:destinationUrl|destination)"\s*:\s*"(https?://[^"]*bing\.com/search\?[^"]*)"',
                         text, re.I):
        add(m.group(1))
    return urls


def check_points(session):
    """查询积分（容错，rewards.bing.com 不通时从 cn.bing.com 面板提取）"""
    # 方式1：rewards.bing.com API（国际版，国内服务器可能不通）
    try:
        r = session.get(REWARDS_API, timeout=8, headers={
            "Accept": "application/json",
            "Referer": "https://rewards.bing.com/",
            "User-Agent": PC_UA,
        })
        if r.status_code == 200:
            data = r.json()
            pts = data.get("dashboard", {}).get("userStatus", {}).get("availablePoints", 0)
            if pts:
                return pts
    except Exception:
        pass
    # 方式2：从 cn.bing.com 面板 HTML 提取（国内服务器可通）
    try:
        r = session.get(REWARDS_PANEL, headers=get_headers(PC_UA), timeout=8)
        if r.status_code == 200:
            for pat in [r'"availablePoints"\s*:\s*(\d+)',
                        r'"Balance"\s*:\s*(\d+)',
                        r'(\d{1,3}(?:,\d{3})+)\s*<']:
                m = re.search(pat, r.text)
                if m:
                    return int(m.group(1).replace(",", ""))
    except Exception:
        pass
    return None

# ============== 新增 v1.4.0：earn 页面（精选任务 / 签到 / 连续打卡） ==============
DEFAULT_POINTS_RE = re.compile(r'"availablePoints"\s*:\s*"?([0-9]{1,6})')
ESCAPED_Q = re.compile(r'\\\"')


def _unescape_html(html):
    """Rewards 页面里内嵌的 RSC 数据是双重转义的 JSON，统一还原成普通 JSON 文本

    注意：只替换「反斜杠+引号」这种转义序列，别动 \\u0022（那是 URL 里的 %22，
    一旦被还原会导致后面的正则处理出错）。
    """
    return html.replace('\\"', '"')


def _offer_points(block):
    """取 offer 积分；优先取 offerId 那一行的 points，避免被同级其它 offer 的积分串味"""
    head = block[:block.find('"offerId"') if '"offerId"' in block else len(block)]
    m = re.search(r'"points"\s*:\s*([0-9]{1,4})', head) or re.search(r'"points"\s*:\s*([0-9]{1,4})', block)
    return int(m.group(1)) if m else 0


def get_points_from_html(html):
    """从 earn/dashboard 页面取当前可用积分（真机页面字段名是 balance）"""
    if not html:
        return None
    text = _unescape_html(html)
    for pat in (r'"balance"\s*:\s*([0-9]+)', r'"availablePoints"\s*:\s*"?([0-9]+)'):
        m = re.search(pat, text)
        if m:
            return int(m.group(1))
    return None


def get_earn_page(session):
    """抓 earn 页面（提供全部 offer 列表 + 积分 + 连续打卡数据）"""
    try:
        r = session.get(EARN_PANEL, headers=get_headers(PC_UA, DASHBOARD), timeout=20)
        if r.status_code == 200:
            return r.text
    except Exception as e:
        log(f"  earn 页面访问异常: {e}")
    return ""


def get_dashboard(session):
    """抓 dashboard 页面（连续打卡卡片数据最全）"""
    try:
        r = session.get(DASHBOARD, headers=get_headers(PC_UA, EARN_PANEL), timeout=20)
        if r.status_code == 200:
            return r.text
    except Exception as e:
        log(f"  dashboard 访问异常: {e}")
    return ""


def _find_hash(block):
    """从 offer 片段里取 hash（新版 Server Action 上报要用）"""
    m = re.search(r'"hash"\s*:\s*"([0-9a-f]{40,64})"', block)
    return m.group(1) if m else ""


def extract_offers(html):
    """
    解析 earn 页 offer 列表。
    真实结构（2026-11-08 抓包）：
      {"destination":"...","imageUrl":"...","isCompleted":false,"name":"WW_..._BingOffer4",
       "points":5,"priority":1,"title":"晚餐创意","offerId":"WW_..._BingOffer4",...}
    注意字段顺序不固定，所以每个字段单独在片段里找，不依赖顺序。
    """
    offers = []
    if not html:
        return offers
    text = _unescape_html(html)
    seen = set()
    for m in re.finditer(r'"offerId"\s*:\s*"([^"]+)', text):
        oid = m.group(1)
        if oid in seen:
            continue
        seen.add(oid)
        start = text.rfind('{"', max(0, m.start() - 2500), m.start())
        if start < 0:
            start = max(0, m.start() - 2000)
        block = text[start:m.end() + 200]

        dest = re.search(r'"(?:destination|destinationUrl)"\s*:\s*"(https?://[^"]+)"', block)
        title = re.search(r'"title"\s*:\s*"([^"]*)"', block)
        desc = re.search(r'"description"\s*:\s*"([^"]*)"', block)
        oc = re.search(r'"isCompleted"\s*:\s*(true|false)', block)
        lk = re.search(r'"isLocked"\s*:\s*(true|false)', block)
        fm = re.search(r'"form"\s*:\s*"([^"]*)"', block)
        offers.append({
            "id": oid,
            "dest": _clean_url(dest.group(1)) if dest else "",
            "title": (title.group(1) if title else oid)[:24],
            "desc": desc.group(1) if desc else "",
            "points": _offer_points(block),
            "completed": (oc.group(1) == "true") if oc else False,
            "locked": (lk.group(1) == "true") if lk else False,
            "hash": _find_hash(block),
            "form": fm.group(1) if fm else "",
            "raw": block,
        })
    return offers


def extract_streaks(html):
    """解析 /dashboard 或 /earn 里的 streak 卡片（各产品连续打卡进度）"""
    streaks = []
    if not html:
        return streaks
    text = _unescape_html(html)
    for m in re.finditer(r'"type"\s*:\s*"streak"\s*,\s*"model"\s*:\s*\{"streak"\s*:\s*\{', text):
        block = text[m.end():m.end() + 1200]
        ac = re.search(r'"activitiesCompleted"\s*:\s*([0-9]+)', block)
        at = re.search(r'"activitiesTotal"\s*:\s*([0-9]+)', block)
        part = re.search(r'"partner"\s*:\s*"([^"]+)"', block)
        day = re.search(r'"currentDay"\s*:\s*([0-9]+)', block)
        td = re.search(r'"totalDays"\s*:\s*([0-9]+)', block)
        sys_ = {"partner": part.group(1) if part else "?", "done": 0, "total": 0,
                "day": 0, "total_days": 0}
        if ac:
            sys_["done"] = int(ac.group(1))
        if at:
            sys_["total"] = int(at.group(1))
        if day:
            sys_["day"] = int(day.group(1))
        if td:
            sys_["total_days"] = int(td.group(1))
        streaks.append(sys_)
    m = re.search(r'"streakCounter"\s*:\s*([0-9]+)', text)
    if m:
        streaks.append({"partner": "dailystreak", "done": int(m.group(1)), "total": 0,
                        "day": 0, "total_days": 0})
    return streaks


STREAK_LABELS = {
    "bing": "必应搜索", "dailyset": "每日集", "edge": "Edge 浏览 30 分钟",
    "bingapp": "必应App 签到", "dailystreak": "每日连续打卡总天数",
    "msn": "MSN 文章", "outlook": "Outlook", "visualsearch": "视觉搜索",
}


def show_streaks(html):
    """打印连续打卡进度"""
    log_title("======= 连续打卡 =======")
    shown = False
    for s in extract_streaks(html):
        part = s["partner"]
        if part == "dailystreak":
            log(f"  {STREAK_LABELS[part]}: {s['done']} 天")
            shown = True
            continue
        if s["total"] <= 0:
            continue
        day_info = f" 第{s['day']}/{s['total_days']}天" if s["total_days"] else ""
        flag = "✅" if s["done"] >= s["total"] else "·"
        log(f"  {flag} {STREAK_LABELS.get(part, part)}: {s['done']}/{s['total']}{day_info}")
        shown = True
    if not shown:
        log("  未获取到连续打卡数据")


def _streak_of(html, partner):
    for s in extract_streaks(html):
        if s["partner"] == partner:
            return s
    return None


def do_checkin(session):
    """
    每日签到尝试。
    真机抓包（2026-11-08）：签到靠 POST /earn?section=streaks 这个 Next.js Server Action 触发，
    签到结果体现在 streak 卡片的「签到: x/1」上。
    Server Action 需要页面里现生成的 action id（next-action 头），否则服务端直接拒绝，
    所以这里：先 GET 抓 action id → 带上它 POST → 复查 streak 卡片。
    """
    log_title("======= 每日签到 =======")
    html = get_dashboard(session) or get_earn_page(session)
    app = _streak_of(html, "bingapp")
    if app and app["total"] > 0 and app["done"] >= app["total"]:
        log(f" 当前进度: {app['done']}/{app['total']}")
        log(" ✅ 每日签到已完成")
        return True

    # 1. 抓 Server Action id
    action_id = None
    try:
        r = session.get("https://rewards.bing.com/earn?section=streaks",
                        headers=get_headers(PC_UA), timeout=20)
        m = re.search(r'"([0-9a-f]{40})"', r.text)
        if m:
            action_id = m.group(1)
    except Exception:
        pass

    # 2. 提交签到
    headers = get_headers(PC_UA, "https://rewards.bing.com/earn?section=streaks")
    headers.update({
        "Accept": "text/x-component",
        "Content-Type": "text/plain;charset=UTF-8",
        "Origin": "https://rewards.bing.com",
        "X-Requested-With": "XMLHttpRequest",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    })
    if action_id:
        headers["Next-Action"] = action_id
    try:
        r = session.post("https://rewards.bing.com/earn?section=streaks",
                         headers=headers, data="[]", timeout=15)
        log(f"  签到请求: HTTP {r.status_code}" + ("" if action_id else "（未取到 action id）"))
    except Exception as e:
        log(f"  签到请求异常: {e}")

    # 3. 复查
    time.sleep(2)
    html2 = get_dashboard(session) or get_earn_page(session)
    app2 = _streak_of(html2, "bingapp")
    if app2:
        log(f" 当前进度: {app2['done']}/{app2['total']}")
        if app2["total"] > 0 and app2["done"] >= app2["total"]:
            log(" ✅ 每日签到已完成")
            return True
    log(" ⚠️ 签到未生效（该签到需必应App端，网页接口通常无效）")
    return False


def complete_offers(session, earn_html, skip_ids, delay_min, delay_max, notes):
    """
    完成 earn 页的「每日精选任务」：
    每日箴言 / 某某的图片 / 旅行策划 这类每天固定 5 分的小任务，
    与每日集同机制（rnoreward=1 搜索页 + /rewardsapp/reportActivity）。
    """
    log_title("======= 每日精选任务 =======")
    offers = extract_offers(earn_html)
    if not offers:
        log("  未解析到任务列表（earn 页面异常）")
        notes.append("每日精选任务: 未解析到任务列表")
        return 0

    pending, done_cnt, locked_cnt = [], 0, 0
    for o in offers:
        if o["id"] in skip_ids or not re.search(r"bing\.com/search\?", o["dest"]):
            continue          # 每日集 / Quiz 已由前面处理
        if o["completed"]:
            done_cnt += 1
            continue
        if o["locked"]:
            locked_cnt += 1
            continue
        if o["points"] <= 0:
            continue
        pending.append(o)

    log(f"  共 {len(offers)} 个任务，已完成 {done_cnt} 个，待做 {len(pending)} 个，锁定 {locked_cnt} 个")

    ok_cnt = 0
    for i, o in enumerate(pending):
        url = o["dest"].replace("https://www.bing.com", "https://cn.bing.com")
        try:
            r = session.get(url, headers=get_headers(PC_UA, EARN_PANEL), timeout=15)
            page = r.text if r.status_code == 200 else ""
            ok = False
            # v1.4.1：优先走新版 Server Action（hash + offerId）
            if o.get("hash"):
                ok = report_offer_v2(session, earn_html, o["hash"], o["id"],
                                     "https://rewards.bing.com/earn?section=streaks")
            # 旧接口兜底
            if not ok and page:
                ig, iid = extract_ig_iid(page)
                if ig:
                    ok = report_activity(session, url, page, ig, iid)
            log(f"  任务[{i+1}/{len(pending)}] {o['title']} (+{o['points']}分): "
                f"{'✅ 已触发' if ok else '❌ 触发失败'}")
            if ok:
                ok_cnt += 1
                notes.append(f"精选任务「{o['title']}」已提交(+{o['points']})")
        except Exception as e:
            log(f"  任务[{i+1}/{len(pending)}] {o['title']} ❌ 异常: {e}")
        if i < len(pending) - 1:
            time.sleep(random.randint(delay_min, delay_max))
    return ok_cnt


SKIP_LABEL_KEYS = ("Edg", "Edge", "banner", "Sweeps", "RAF", "Duolingo", "Refer")


# ============== v1.4.0：领取积分（待领取 → 可用） ==============
# 领取按钮走 Next.js Server Action：POST /dashboard，头里带 Next-Action。
# 2026-11-08 从线上 JS chunk 里挖出来的稳定 action id（函数名 reportClaimAllPoints）。
CLAIM_ACTION_ID = "00491296f1d668ad46b65342c95cb9d72a62c1fa9d"
# 每日集/精选任务点击上报（reportActivity），备用
REPORT_ACTION_ID = "707e6eb15bdfdd5fba193f0a77e934f7018faf87ce"


def get_claimable(html):
    """解析「可领取」积分数（解析不到返回 None）

    真机页面结构（2026-11-08 抓包）：
      instrument.name = DashboardHeader_ClaimablePoints
      data = {"points":582,"hasPointClaimEntryExpiringSoon":true}
      没有待领取时 points 是 "$undefined"
    """
    if not html:
        return None
    text = _unescape_html(html)
    m = re.search(r'DashboardHeader_ClaimablePoints.{0,300}?"points"\s*:\s*"?(\d+|\$undefined)', text, re.S)
    if not m:
        return None
    v = m.group(1)
    return 0 if v == "$undefined" else int(v)


def _deployment_id(html):
    """从页面里取部署版本号（Server Action 要带 x-deployment-id，版本不符会被拒）"""
    m = re.search(r"dpl=(\d{8}-\d+)", html or "")
    return m.group(1) if m else None


def _action_headers(html, referer, action_id):
    h = get_headers(PC_UA, referer)
    h.update({
        "Accept": "text/x-component",
        "Content-Type": "text/plain;charset=UTF-8",
        "Origin": "https://rewards.bing.com",
        "Next-Action": action_id,
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    })
    dpl = _deployment_id(html)
    if dpl:
        h["x-deployment-id"] = dpl
    return h


def discover_action_id(session, page_html, func_name, max_chunks=40):
    """
    自动挖 Server Action id。
    action id 是构建产物的一部分，微软每次发版都会换，所以这里从线上 JS 里现挖：
      1. 页面里列出的 chunk 先扫一遍
      2. 没找到就顺着 chunk 里的 chunk 映射表继续找（领取面板是懒加载的独立 chunk）
    找到 createServerReference("<id>",...,"<func_name>") 就返回 id。
    """
    if not page_html:
        return None
    seen, todo, fetched = set(), [], 0
    for m in re.finditer(r"/_next/static/chunks/[^\"'\s]+\.js", page_html):
        if m.group(0) not in seen:
            seen.add(m.group(0))
            todo.append(m.group(0))

    pat = re.compile(r'createServerReference\)\("([0-9a-f]{40,44})"[^)]*?"' + re.escape(func_name) + r'"')
    checked = set()
    while todo and fetched < max_chunks:
        path = todo.pop(0)
        if path in checked:
            continue
        checked.add(path)
        try:
            r = session.get("https://rewards.bing.com" + path, headers=get_headers(PC_UA), timeout=20)
            if r.status_code != 200:
                continue
            fetched += 1
            text = r.text or ""
        except Exception:
            continue
        m = pat.search(text)
        if m:
            log(f"  已挖到 action id: {func_name} = {m.group(1)[:12]}...")
            return m.group(1)
        # 顺着 chunk 映射表继续找
        for mm in re.finditer(r'static/chunks/([^"\'\s]+\.js)', text):
            p2 = "/_next/static/chunks/" + mm.group(1)
            if p2 not in seen:
                seen.add(p2)
                todo.append(p2)
    return None


def claim_points(session):
    """
    领取积分：把「可领取」里的积分转成可用积分。
    流程：抓 dashboard → 解析可领取数 → POST Server Action → 复查归零。
    没有待领取积分时直接跳过，不浪费请求。
    """
    log_title("======= 领取积分 =======")
    html = get_dashboard(session)
    if not html:
        log("  无法获取 dashboard，跳过")
        return None
    before = get_claimable(html)
    if before is None:
        log("  未解析到「可领取」积分，跳过")
        return None
    if before <= 0:
        log("  当前可领取: 0")
        log(" ✅ 暂无待领取积分")
        return 0

    log(f"  当前可领取: {before} 分，开始领取...")
    headers = _action_headers(html, DASHBOARD, CLAIM_ACTION_ID)
    ok = False
    try:
        r = session.post(DASHBOARD, headers=headers, data="[]", timeout=20)
        if r.status_code >= 400:
            # action id 可能随版本失效 → 现挖一个再试
            log("  内置 action id 失效，尝试从线上 JS 重新提取...")
            aid = discover_action_id(session, html, "reportClaimAllPoints")
            if aid:
                r = session.post(DASHBOARD, headers=_action_headers(html, DASHBOARD, aid), data="[]", timeout=20)
        body = r.text or ""
        log(f"  领取请求: HTTP {r.status_code}")
        if "NEXT_REDIRECT" in body and "login" in body:
            log("  ⚠️ 登录态失效（被重定向到登录页），请更新 Cookie")
            return None
        if r.status_code in (200, 204):
            ok = True
    except Exception as e:
        log(f"  领取请求异常: {e}")
        return None

    # 复查：可领取是否归零
    time.sleep(2)
    after = get_claimable(get_dashboard(session))
    if after is not None and after < before:
        log(f" ✅ 领取成功: {before} → {after}（+{before - after} 分）")
        return before
    if after == 0:
        log(f" ✅ 领取成功: {before} → 0")
        return before
    if ok:
        log(f" ⚠️ 已发送领取请求，但复查仍显示可领取 {after} 分")
        log("   可能原因: 积分刚到账有延迟，稍后重跑本脚本即可")
    return before


def collect_pending(earn_html, search_progress, daily_set_done, quiz_pending, notes):
    """汇总今日未完成的任务"""
    items = []
    s_done, s_max = search_progress
    if s_done is not None and s_max and s_done < s_max:
        items.append(f"每日搜索 仅 {s_done}/{s_max} 分")
    if daily_set_done is False:
        items.append("每日集 未全部完成")
    for t in quiz_pending:
        items.append(f"问答「{t}」未完成")
    for o in extract_offers(earn_html):
        # 每日集活动单独统计（进度由 daily_set_done 反映），这里不重复列出
        if "Gamification_DailySet" in o["id"]:
            continue
        if o["completed"] or not re.search(r"bing\.com/search\?", o["dest"]):
            continue
        if any(k in o["dest"] for k in ("rewards.bing.com", "microsoft.com")):
            continue
        if o["locked"]:
            items.append(f"{o['title']}（等级不够，已锁定）")
        elif o["points"] > 0:
            items.append(f"{o['title']}(+{o['points']})")
    # 已提交的任务不再算「未完成」
    for n in notes:
        m = re.match(r"精选任务「(.+?)」已提交", n)
        if m:
            t = m.group(1)
            items = [it for it in items if not it.startswith(t + "(")]
    return items


def show_pending(items):
    """打印未完成任务汇总"""
    if not items:
        log_title("======= 今日任务汇总 =======")
        log(" 🎉 能自动做的任务已全部完成")
        return
    log_title("======= 今日未完成 =======")
    for it in items:
        log(f"  · {it}")




# ============== 福利签到适配层 ==============
NAME = "必应积分"
GROUP = "积分"
DESCRIPTION = "必应 Rewards 国内版：每日搜索、每日集、问答、精选任务、签到与领取积分。"
ADS_REMOVED: list[str] = []
NOTES = [
    "Cookie 从 cn.bing.com 抓取（浏览器 F12 → Cookies），多账号换行分隔；也可写成 备注#Cookie。",
    "签到接口通常只在必应 App 端生效，网页端未生效时会如实提示，不算失败。",
]

FIELDS = [
    {"key": "cookies", "label": "Cookie（每行一个账号，可写 备注#Cookie）", "type": "textarea", "secret": True,
     "default": "", "placeholder": "MUID=...; _EDGE_S=...; ..."},
    {"key": "search_times", "label": "每日搜索目标次数", "type": "int", "default": 20},
    {"key": "delay_min", "label": "任务最小间隔（秒）", "type": "int", "default": 3},
    {"key": "delay_max", "label": "任务最大间隔（秒）", "type": "int", "default": 8},
    {"key": "wait_seconds", "label": "到账等待（秒）", "type": "int", "default": 60},
    {"key": "offers_enable", "label": "执行每日精选任务", "type": "bool", "default": True},
    {"key": "checkin_enable", "label": "尝试每日签到", "type": "bool", "default": True},
    {"key": "claim_enable", "label": "自动领取待领取积分", "type": "bool", "default": True},
]
DEFAULTS = {field["key"]: field.get("default", "") for field in FIELDS}


def _split_cookies(raw):
    items = []
    for index, line in enumerate(str(raw or "").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        if "#" in text:
            name, cookie = text.split("#", 1)
            name, cookie = name.strip(), cookie.strip()
        else:
            name, cookie = "", text
        if cookie:
            items.append((name or f"账号{index}", cookie))
    return items


def _clamp(value, low, high, fallback):
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return fallback


def _run_account(name, cookie, config, d_min, d_max, search_times, wait_sec, log):
    global _LOG
    _LOG = log
    session = make_session(cookie)
    info = _require_rewards_user(session)
    notes = []
    username = info.get("name") or get_username(session) or name
    earn_html = get_earn_page(session)
    pts = info.get("balance")
    if pts is None:
        pts = check_points(session)
    if pts is None and earn_html:
        pts = get_points_from_html(earn_html)
    log(f"[{name}] 账号：{username}，当前积分：{pts if pts is not None else '查询失败'}")
    checkin_ok = None
    if config.get("checkin_enable", True):
        checkin_ok = do_checkin(session)
    dash_html = get_dashboard(session)
    if dash_html:
        show_streaks(dash_html)
    if config.get("claim_enable", True):
        claim_points(session)
    # 每日搜索：先看已得进度，只补差额
    search_done = False
    s_earned, s_limit = None, None
    need_times = search_times
    if earn_html:
        s_earned, s_limit = get_daily_search_status(earn_html)
    if s_earned is None:
        try:
            r_panel = session.get(REWARDS_PANEL, headers=get_headers(PC_UA), timeout=15)
            s_earned, s_limit = get_daily_search_status(r_panel.text)
        except Exception:
            pass
    if s_earned is not None and s_limit:
        # 新版 pc 上限是 60 分，每次搜索 3 分，需要补的是次数不是分数
        need_times = min(search_times, max(0, (s_limit - s_earned + 2) // 3))
    if s_earned is not None and s_limit and s_earned >= s_limit:
        search_done = True
    if search_done:
        log(f"每日搜索进度 {s_earned}/{s_limit}，已完成")
    else:
        log(f"每日搜索：{s_earned}/{s_limit} 分，补 {need_times} 次")
        ok_n = 0
        for i in range(need_times):
            term = get_search_term()
            ok = do_search(session, term)
            ok_n += 1 if ok else 0
            log(f"  搜索[{i+1}/{need_times}] {term[:25]}：{'成功' if ok else '失败'}")
            if i < need_times - 1:
                # 2026-12 实测：间隔 3~8 秒会被限流漏分（12 次只到账 7 次），10 秒以上稳定到账
                time.sleep(max(10, random.randint(d_min, d_max)))
        notes.append(f"每日搜索 补 {ok_n}/{need_times} 次")
    ds_done = complete_daily_set(session, d_min, d_max)
    quiz_pending = []
    earn_html2 = get_earn_page(session) or earn_html
    panel_html = ""
    try:
        r = session.get(REWARDS_PANEL, headers=get_headers(PC_UA), timeout=15)
        if r.status_code == 200:
            panel_html = r.text
    except Exception:
        pass
    try:
        quiz_urls = []
        for source in (earn_html2, panel_html):
            for qurl in extract_quiz_urls(source) if source else []:
                if qurl not in quiz_urls:
                    quiz_urls.append(qurl)
        offer_urls = {_clean_url(o.get("dest")) for o in extract_offers(earn_html2)}
        for qurl in quiz_urls:
            if _clean_url(qurl) in offer_urls:
                continue  # 新版问答其实是普通搜索 offer，交给 complete_offers 用 hash 上报
            title = ""
            for act in _activities_from_html(earn_html2) + _activities_from_html(panel_html):
                if act.get("url") == qurl:
                    title = act.get("title") or ""
                    break
            done, _ = get_quiz_panel_status(earn_html2, qurl)
            if done is None and panel_html:
                done, _ = get_quiz_panel_status(panel_html, qurl)
            if done:
                log(f"每日问答「{title or qurl[:40]}」：已完成")
                continue
            n = complete_quiz(session, qurl, d_min, d_max)
            if n == 0:
                quiz_pending.append(title or qurl[:40])
            time.sleep(random.randint(d_min, d_max))
    except Exception:
        pass
    if config.get("offers_enable", True):
        skip_ids = set()
        for o in extract_offers(earn_html2):
            if re.search(r"rnoreward=1|Gamification_DailySet", o["raw"]) and "search?" in o["dest"]:
                skip_ids.add(o["id"])
        complete_offers(session, earn_html2, skip_ids, d_min, d_max, notes)
    if wait_sec > 0:
        log(f"等待 {wait_sec} 秒让积分到账…")
        time.sleep(wait_sec)
    earn_html3 = get_earn_page(session) or earn_html2
    sp = get_daily_search_status(earn_html3)
    if sp[0] is None and s_earned is not None:
        sp = (min(s_limit, s_earned + need_times) if s_limit else s_earned, s_limit)
    pending = collect_pending(earn_html3, sp, None if ds_done else False, quiz_pending, notes)
    pts2 = get_points_from_html(earn_html3)
    if pts2 is None:
        pts2 = check_points(session)
    show_pending(pending)
    log(f"[{name}] 积分：{pts} → {pts2}")
    return {"name": name, "username": username, "ok": True, "points_before": pts, "points_after": pts2,
            "checkin_ok": checkin_ok, "pending": pending, "notes": notes}


def run(config: dict, log) -> dict:
    accounts = _split_cookies(config.get("cookies", ""))
    if not accounts:
        return {"ok": False, "summary": "未配置 Cookie", "error": "请填写必应 Cookie，或点「快捷登录」用 Microsoft 账号登录（每行一个账号）", "accounts": []}
    d_min = _clamp(config.get("delay_min"), 0, 120, 3)
    d_max = _clamp(config.get("delay_max"), 0, 120, 8)
    if d_min > d_max:
        d_min, d_max = d_max, d_min
    search_times = _clamp(config.get("search_times"), 1, 20, 15)
    wait_sec = _clamp(config.get("wait_seconds"), 0, 300, 60)
    log(f"共 {len(accounts)} 个账号")
    results = []
    for index, (name, cookie) in enumerate(accounts, 1):
        try:
            results.append(_run_account(name, cookie, config, d_min, d_max, search_times, wait_sec, log))
        except Exception as exc:  # noqa: BLE001
            log(f"[{name}] 执行异常：{exc}")
            results.append({"name": name, "username": name, "ok": False, "error": str(exc)})
        if index < len(accounts):
            time.sleep(random.randint(d_min, d_max))
    ok_count = sum(1 for row in results if row.get("ok"))
    return {"ok": ok_count > 0, "summary": f"{ok_count}/{len(results)} 个账号执行完成", "accounts": results}


def status(config: dict, log) -> dict:
    global _LOG
    _LOG = log
    accounts = _split_cookies(config.get("cookies", ""))
    if not accounts:
        raise ValueError("未配置 Cookie")
    rows = []
    for name, cookie in accounts:
        try:
            session = make_session(cookie)
            info = get_rewards_user(session)
            if not info:
                raise ValueError("Cookie 未登录或已失效（缺少完整登录 Cookie），请点「快捷登录」重新登录")
            username = info.get("name") or get_username(session) or name
            pts = info.get("balance")
            if pts is None:
                pts = check_points(session)
            earn_html = get_earn_page(session)
            if pts is None and earn_html:
                pts = get_points_from_html(earn_html)
            s_earned, s_limit = get_daily_search_status(earn_html) if earn_html else (None, None)
            rows.append({"name": name, "username": username, "ok": True, "points": pts,
                         "search_earned": s_earned, "search_limit": s_limit,
                         "claimable": get_claimable(get_dashboard(session)) if True else None})
            log(f"[{name}] {username} 积分 {pts}，搜索 {s_earned}/{s_limit}")
        except Exception as exc:  # noqa: BLE001
            rows.append({"name": name, "ok": False, "error": str(exc)})
            log(f"[{name}] 查询失败：{exc}")
    if rows and not any(row.get("ok") for row in rows):
        raise ValueError(rows[0].get("error") or "查询失败")
    return {"accounts": rows}
