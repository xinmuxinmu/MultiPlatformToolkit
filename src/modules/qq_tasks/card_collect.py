"""Claim earned lyric-card collection draw rewards without drawing or paying."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from modules.qq_tasks import card_tasks

_SERVICE = 'music.medalCard.MedalCardTaskSrv'
_DRAW_REWARD = 6


class CollectError(Exception):
    pass


def _uint(value, *, minimum=0):
    return value if type(value) is int and minimum <= value <= 999_999_999_999 else None


def parse_status(data):
    """Return only counters and known enums, never raw reward URLs or proofs."""
    if not isinstance(data, dict):
        raise CollectError('歌词卡收集奖励响应未确认')
    progress, total = (_uint(data.get(key)) for key in ('Progress', 'Total'))
    tasks = data.get('TaskList')
    if (progress is None or total is None or progress > total or not isinstance(tasks, list)):
        raise CollectError('歌词卡收集进度或奖励清单未确认')
    rows, seen = [], set()
    for task in tasks:
        task = task if isinstance(task, dict) else {}
        kind, step, status, threshold = (_uint(task.get(key))
                                         for key in ('TaskType', 'Step', 'Status', 'Progress'))
        identity = (kind, step) if kind is not None and kind > 0 and step is not None else None
        if identity is not None:
            if identity in seen:
                raise CollectError('歌词卡收集奖励标识重复，未提交领取')
            seen.add(identity)
        known = (identity is not None and kind in range(1, 8) and status in range(1, 6)
                 and threshold is not None and threshold <= total
                 and (status == 1 or progress >= threshold))
        info = task.get('RewardInfo')
        draws = _uint(info.get('Num'), minimum=1) if isinstance(info, dict) else None
        supported = (known and kind == _DRAW_REWARD and status in (1, 2, 3)
                     and draws is not None and draws <= 1_000_000)
        if kind == _DRAW_REWARD and not supported:
            known = False
        rows.append({'type': kind, 'step': step, 'status': status, 'threshold': threshold,
                     'draws': draws if kind == _DRAW_REWARD else None,
                     'verified': known, 'supported': supported})
    unknown = sum(not row['verified'] for row in rows)
    return {'finish': progress, 'need': total, 'reward_tasks': len(rows),
            'claimable': sum(row['status'] == 2 for row in rows),
            'supported_claimable': sum(row['status'] == 2 and row['supported'] for row in rows),
            'unsupported_claimable': sum(row['status'] == 2 and not row['supported'] for row in rows),
            'unclaimed': sum(row['status'] in (1, 2) or not row['verified'] for row in rows),
            'unknown': unknown, 'verified': unknown == 0, 'tasks': rows}


def read_status(client, pool_id):
    pool = card_tasks._pool(pool_id)
    data = card_tasks._call(client, _SERVICE, 'GetCollectTaskList',
                            {'GroupKeyType': 1, 'GroupKey': pool})
    return parse_status(data)


def _reserve(client, pool, target, journal_dir):
    account = str(getattr(client, 'uin', ''))
    if not re.fullmatch(r'[1-9][0-9]{0,19}', account):
        raise CollectError('歌词卡收集奖励账号未确认，未提交领取')
    if journal_dir is None:
        from app.paths import DATA_ROOT
        journal_dir = DATA_ROOT / 'qq_tasks' / 'collect_reward_runs'
    # Collection milestones are one-time per pool, not daily ad tasks. Keep an
    # uncertain submission reserved across days and process restarts.
    context = [account, pool, target['type'], target['step']]
    key = hashlib.sha256(json.dumps(context, separators=(',', ':')).encode()).hexdigest()
    path = Path(journal_dir) / (key + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='utf-8') as handle:
            json.dump({'submitted': True}, handle)
    except FileExistsError:
        return False
    return True


def claim_available(client, pool_id, *, journal_dir=None):
    """Use the official collection-claim request, then read status and balance."""
    pool = card_tasks._pool(pool_id)
    before = state = read_status(client, pool)
    confirmed, attempted, credited, pending = [], 0, 0, 0
    balance = None
    error, request_code = '', None

    def result():
        msg = (f'收集奖励已确认 {len(confirmed)} 项，抽卡余额增加 {credited} 次' if confirmed
               else '当前没有已核实可自动领取的收集抽卡奖励')
        if state['unsupported_claimable']:
            msg += f"，另有 {state['unsupported_claimable']} 项可领奖励的核验流程尚未接入"
        if state['unknown']:
            msg += f"，{state['unknown']} 项收集奖励状态待核对"
        if error:
            msg += '，' + error
        return {'ok': not error, 'changed': attempted > 0, 'attempted': attempted,
                'claimed': confirmed, 'reward': credited, 'pending': pending,
                'error_code': request_code,
                'reward_verified': bool(confirmed) and not pending,
                'before': before, 'after': state, 'balance_after': balance, 'msg': msg}

    targets = [row for row in before['tasks'] if row['status'] == 2 and row['supported']]
    if not targets:
        return result()
    balance = card_tasks._home(client, pool)
    seen = set()
    while targets:
        target = targets[0]
        seen.add((target['type'], target['step']))
        try:
            reserved = _reserve(client, pool, target, journal_dir)
        except (CollectError, OSError):
            error = '收集奖励提交记录或账号未确认，未继续领取'
            break
        if not reserved:
            error = '该收集奖励已有提交记录，先前结果待确认，未重复领取'
            pending += 1
            break
        attempted += 1
        accepted = False
        try:
            data = card_tasks._call(client, _SERVICE, 'GetCollectTaskReward',
                                     {'GroupKeyType': 1, 'GroupKey': pool,
                                      'TaskType': target['type'], 'Step': target['step']})
            accepted = ('Status' not in data or type(data['Status']) is int and data['Status'] == 3)
        except card_tasks.CardTaskError as exc:
            request_code = exc.code
        try:
            after = read_status(client, pool)
            after_balance = card_tasks._home(client, pool)
        except (CollectError, card_tasks.CardTaskError):
            error = '收集奖励已提交，状态或余额回读失败，未重试'
            pending += 1
            break
        state = after
        matches = [row for row in after['tasks']
                   if (row['type'], row['step']) == (target['type'], target['step'])]
        claim_ok = (len(matches) == 1 and matches[0]['status'] == 3
                    and all(matches[0][key] == target[key]
                            for key in ('type', 'step', 'threshold', 'draws', 'supported')))
        reward_ok = accepted and claim_ok and after_balance == balance + target['draws']
        balance = after_balance
        if not reward_ok:
            error = (f'收集奖励请求被拒绝（code={request_code}），未重试' if request_code is not None else
                     '收集奖励领取状态已核对，抽卡到账尚未确认，未继续领取' if claim_ok else
                     '收集奖励提交结果尚未确认，未重试')
            pending += 1
            break
        confirmed.append({'type': target['type'], 'step': target['step'], 'draws': target['draws'],
                          'claim_verified': True, 'reward_verified': True})
        credited += target['draws']
        if after['need'] != before['need'] or after['finish'] < before['finish']:
            error = '收集活动进度已变化，保留已确认奖励，未继续领取'
            break
        targets = [row for row in state['tasks'] if row['status'] == 2 and row['supported']
                   and (row['type'], row['step']) not in seen]
    return result()
