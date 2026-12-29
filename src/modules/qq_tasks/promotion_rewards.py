"""Claim server-earned electric rewards without reporting ads or actions.

Uses the batch task reader used by the official powering page. No individual
task getter, advertisement, playback, signature or participation API is called.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlsplit
import uuid

from modules.qq_tasks import music_promotion as transport

Error = transport.MusicPromotionError
_BASE = 'https://tmead.y.qq.com/mpproxy/v2/'
_TYPES = (1, 2, 3, 8)


def _number(value):
    if type(value) is str and re.fullmatch('[0-9]{1,16}', value):
        value = int(value)
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _identity(client):
    account = str(getattr(client, 'uin', ''))
    cookie = getattr(client, 'cookie', None)
    if (not re.fullmatch('[1-9][0-9]{0,19}', account)
            or type(cookie) is not str or not 1 <= len(cookie) <= 65536
            or any(ord(c) < 32 or ord(c) == 127 for c in cookie)):
        raise Error('电力值奖励账号参数未确认', error_source='request')
    return account, cookie


def parse_target(task):
    if type(task) is not dict or task.get('type') != 'mp_reward_light':
        raise Error('电力值奖励缺少当前推广入口', error_source='request')
    try:
        url = urlsplit(task.get('url'))
        values = parse_qs(url.query, keep_blank_values=True).get('singerId', [])
        valid = (url.scheme == 'https' and url.hostname == 'y.qq.com'
                 and url.port in (None, 443) and not url.username and not url.password
                 and not url.fragment and url.path == '/tmead/promotion/h5/fans-medal'
                 and len(values) == 1 and re.fullmatch('[1-9][0-9]{0,18}', values[0]))
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise Error('电力值奖励推广入口未确认', error_source='request')
    return values[0]


def _call(client, method, params):
    if method not in ('GetUserElectricTasks', 'GetUserElectricValue', 'ClaimReward'):
        raise Error('电力值奖励接口不受支持', error_source='request')
    account, cookie = _identity(client)
    user = quote(json.dumps({'uin': account, 'dev': {'app_ver': '', 'qimei36': ''}},
                            separators=(',', ':')), safe='')
    url = _BASE + method
    request = urllib.request.Request(url, method='POST',
        data=json.dumps(params, separators=(',', ':')).encode(),
        headers={'Cookie': cookie, 'User-Agent': transport._USER_AGENT,
                 'Accept': 'application/json', 'Content-Type': 'application/json',
                 'Origin': 'https://y.qq.com', 'Referer': transport._REFERER,
                 'X-MP-SOURCE': '3', 'X-MP-REPORT': '{"adtag":"","search_id":""}',
                 'X-MP-User': user, 'X-MP-TRACEID': str(uuid.uuid4())})
    try:
        with urllib.request.build_opener(transport._NoRedirect()).open(request, timeout=20) as response:
            if type(response.status) is not int or response.status != 200 or response.geturl() != url:
                raise Error('电力值奖励 HTTP 响应未确认', error_source='http')
            raw = response.read(1024 * 1024 + 1)
            if type(raw) is not bytes or len(raw) > 1024 * 1024:
                raise ValueError
        result = json.loads(raw, object_pairs_hook=transport._object)
        if type(result) is not dict:
            raise ValueError
        transport._check_codes(result, ('ret_code', 'code', 'ret'), required=True)
        if type(result.get('data')) is not dict:
            raise ValueError
        transport._check_codes(result['data'], ('ret_code', 'retCode'))
        return result['data']
    except urllib.error.HTTPError as exc:
        code = transport._safe_code(exc.code)
        exc.close()
        raise Error('电力值奖励 HTTP 请求失败，未重试', error_source='http', error_code=code) from None
    except Error:
        raise
    except Exception:
        raise Error('电力值奖励响应未确认，未重试', error_source='transport') from None


def parse_tasks(data):
    tasks = data.get('tasks') if type(data) is dict else None
    if type(tasks) is not list or len(tasks) > 100:
        raise Error('电力值任务清单未确认', error_source='response')
    result, seen = [], set()
    for task in tasks:
        if type(task) is not dict:
            raise Error('电力值任务状态未确认', error_source='response')
        kind, status = task.get('task_type'), task.get('progress_status')
        if type(kind) is not int or kind not in _TYPES or kind in seen:
            raise Error('电力值任务类型或标识未确认', error_source='response')
        seen.add(kind)
        edition = task.get('edition')
        try:
            if type(edition) is not str or not re.fullmatch('[0-9]{8}', edition):
                raise ValueError
            datetime.strptime(edition, '%Y%m%d')
        except ValueError:
            raise Error('电力值任务日未确认', error_source='response') from None
        extra = task.get('extra')
        round_id = _number(extra.get('round')) if type(extra) is dict else None
        # Round changes are preserved as opaque task-version metadata. A
        # pending marker also covers every version of this node for the day.
        context = {'type': kind, 'day': edition, 'round': round_id}
        nodes = task.get('nodes')
        if type(status) is not int or type(nodes) is not list or len(nodes) > 100:
            raise Error('电力值任务状态未确认', error_source='response')
        rows = nodes if kind == 2 else [task]
        node_ids = set()
        for row in rows:
            if type(row) is not dict:
                raise Error('电力值奖励节点未确认', error_source='response')
            node = row.get('node_id') if kind == 2 else 0
            progress = row.get('progress_status')
            if (type(node) is not int or not 0 <= node <= 2**53 - 1 or node in node_ids
                    or type(progress) is not int):
                raise Error('电力值奖励节点标识未确认', error_source='response')
            node_ids.add(node)
            reward = row.get('reward')
            asset = _number(reward.get('reward_id')) if type(reward) is dict else None
            amount = _number(reward.get('reward_num')) if type(reward) is dict else None
            eligible = (progress == 2 and round_id is not None and round_id > 0
                        and asset == 100001 and amount is not None
                        and (amount > 0 or kind == 3))
            result.append({**context, 'node': node, 'status': progress,
                           'amount': amount, 'claimable': eligible})
    return result


def _snapshot(client, singer):
    rows = parse_tasks(_call(client, 'GetUserElectricTasks',
        {'singer_id': singer, 'task_types': list(_TYPES)}))
    balance = _number(_call(client, 'GetUserElectricValue',
        {'singer_id': singer, 'need_expire_notice': False}).get('curr_ev'))
    if balance is None:
        raise Error('电力值余额未确认', error_source='response')
    return rows, balance


def _reserve(client, singer, target, directory):
    from app.paths import DATA_ROOT
    directory = Path(directory) if directory is not None else DATA_ROOT / 'qq_tasks' / 'promotion_reward_runs'
    directory.mkdir(parents=True, exist_ok=True)
    account, _ = _identity(client)
    context = [account, singer, target['day'], target['type'], target['node']]
    key = hashlib.sha256(json.dumps(context, separators=(',', ':')).encode()).hexdigest()
    pending = directory / (key + '.pending')
    receipt = directory / (key + '_' + str(target['round']) + '.json')
    if receipt.exists():
        return None
    try:
        with pending.open('x', encoding='utf8') as handle:
            json.dump({'submitted': True}, handle)
    except FileExistsError:
        return None
    if receipt.exists():
        pending.unlink()
        return None
    return pending, receipt


def claim_earned_rewards(client, medal_id, task, *, journal_dir=None):
    """Only claim WaitClaim rewards, without changing the medal task capability."""
    medal = str(medal_id)
    if not re.fullmatch('[1-9][0-9]{0,18}', medal):
        raise Error('电力值奖励勋章归属未确认', error_source='request')
    singer = parse_target(task)
    rows, balance = _snapshot(client, singer)
    result = {'ok': True, 'attempted': 0, 'claimed': 0, 'credited': 0,
              'balance_before': balance, 'balance_after': balance, 'receipts': [],
              'ad_performed': False, 'medal_verified': False, 'reward_verified': False,
              'claimable': sum(row['claimable'] for row in rows),
              'tasks': rows,
              'unsupported_claims': sum(row['status'] == 2 and not row['claimable'] for row in rows)}
    result['claimable_before'] = result['claimable']
    targets = [row for row in rows if row['claimable']]
    seen = set()
    while targets:
        target = targets.pop(0)
        identity = tuple(target[key] for key in ('type', 'node', 'day', 'round'))
        if identity in seen:
            continue
        seen.add(identity)
        current = next((row for row in rows if all(row[k] == target[k]
                        for k in ('type', 'node', 'day', 'round'))), None)
        if current is None or not current['claimable']:
            continue
        try:
            marker = _reserve(client, singer, target, journal_dir)
        except OSError:
            marker = None
        if marker is None:
            result.update(ok=False, reason='该电力值奖励已有提交记录或记录未确认，未重复领取')
            break
        result['attempted'] += 1
        payload, code = None, None
        try:
            payload = _call(client, 'ClaimReward', {'task_type': target['type'],
                'node_id': target['node'], 'singer_id': singer})
        except Error as exc:
            code = exc.error_code
        try:
            rows, after = _snapshot(client, singer)
        except Error:
            result.update(ok=False, reason='电力值奖励已提交，状态或余额回读失败，未重试')
            break
        matches = [row for row in rows if all(row[k] == target[k]
                   for k in ('type', 'node', 'day', 'round'))]
        result['tasks'] = rows
        result['claimable'] = sum(row['claimable'] for row in rows)
        result['unsupported_claims'] = sum(row['status'] == 2 and not row['claimable'] for row in rows)
        claimed = len(matches) == 1 and matches[0]['status'] == 3
        award = payload.get('reward') if type(payload) is dict else None
        amount = _number(award.get('reward_num')) if type(award) is dict else None
        asset = _number(award.get('reward_id')) if type(award) is dict else None
        verified = (claimed and amount is not None and amount > 0 and asset == 100001
                    and (target['type'] == 3 or amount == target['amount'])
                    and after == balance + amount)
        receipt = {'type': target['type'], 'node': target['node'],
                   'claim_verified': claimed, 'reward_verified': verified,
                   'credited': amount if verified else 0, 'error_code': code}
        result['receipts'].append(receipt)
        result['claimed'] += int(claimed)
        result['credited'] += receipt['credited']
        result['balance_after'] = after
        balance = after
        if claimed:
            try:
                marker[1].write_text(json.dumps(receipt), encoding='utf8')
                marker[0].unlink()
            except OSError:
                result.update(ok=False, reason='领取状态已核对，本地记录更新未确认，未继续领取')
                break
        if not verified:
            reason = (f'电力值领奖请求被拒绝（code={code}），未重试' if code is not None else
                      '电力值领取状态与余额未同时确认，未继续领取')
            result.update(ok=False, reason=reason)
            break
        targets = [row for row in rows if row['claimable'] and
                   tuple(row[key] for key in ('type', 'node', 'day', 'round')) not in seen]
    result['reward_verified'] = (bool(result['claimed'])
        and len(result['receipts']) == result['attempted']
        and all(receipt['reward_verified'] for receipt in result['receipts']))
    result['msg'] = (f"电力值已确认补领 {result['claimed']} 项，独立核实到账 {result['credited']}"
                     if result['attempted'] else f"电力值当前待领奖 {result['claimable']} 项，余额 {balance}")
    if result.get('reason'):
        result['msg'] += '，' + result['reason']
    if result['unsupported_claims']:
        result['msg'] += f"，另有 {result['unsupported_claims']} 项待领奖励的状态或资产类型待核对"
    return result
