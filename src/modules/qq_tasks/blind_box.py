"""Claim existing free blind-box tickets through the official HTTP endpoints.

Medal and lyric-card boxes have separate eligibility and reward checks. This
module never reports advertisements or consumes ordinary card-draw balances.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

from modules.qq_tasks import card_tasks

_MEDAL = 'music.medalLotteryMachine.MedalLotteryMachineSrv'
_CARD = 'music.medalCard.MedalCardTaskSrv'
_IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,128}')
_BEIJING = timezone(timedelta(hours=8))


class BlindBoxError(Exception):
    pass


def _count(value, maximum=1_000_000):
    if type(value) is not int or not 0 <= value <= maximum:
        raise BlindBoxError('盲盒次数未确认')
    return value


def _call(client, module, method, params):
    try:
        code, data = client._medal_call(module, method, params)
        if type(code) is not int:
            raise ValueError
    except Exception:
        raise BlindBoxError('盲盒 HTTP 响应未确认，未重试') from None
    if code != 0:
        raise BlindBoxError(f'盲盒请求被拒绝（code={code}），未重试')
    if not isinstance(data, dict):
        raise BlindBoxError('盲盒响应缺少状态，未重试')
    return data


def _eligibility(data, ticket_key):
    drawn = data.get('HasDrawedToday')
    if type(drawn) is not bool:
        raise BlindBoxError('盲盒当日领取状态未确认')
    return {'tickets': _count(data.get(ticket_key)), 'drawn_today': drawn}


def _medal_state(client, medal):
    data = _call(client, _MEDAL, 'GetBlindBoxLotteryInfo', {'MedalID': medal})
    ticket = data.get('BlindBoxTicket')
    if not isinstance(ticket, dict):
        raise BlindBoxError('欧气盲盒票数未确认')
    state = _eligibility({**data, 'Cnt': ticket.get('Cnt')}, 'Cnt')
    play = ticket.get('PlayID')
    if state['tickets'] and (not isinstance(play, str) or not _IDENTIFIER.fullmatch(play)):
        raise BlindBoxError('欧气盲盒奖池未确认')
    return state, play


def _journal(client, context, directory):
    # Persist before any order or draw. An uncertain submission is never replayed
    # on a later invocation on the same task day, even after restarting the app.
    if directory is None:
        from app.paths import DATA_ROOT
        directory = DATA_ROOT / 'qq_tasks' / 'blind_box_runs'
    account = getattr(client, 'uin', None)
    if not isinstance(account, (str, int)) or not re.fullmatch(r'[1-9][0-9]{0,19}', str(account)):
        raise BlindBoxError('盲盒账号归属未确认，未提交领奖')
    key = hashlib.sha256(json.dumps([str(account), context], separators=(',', ':')).encode()).hexdigest()
    path = Path(directory) / f'{datetime.now(_BEIJING):%Y%m%d}_{key}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='utf-8') as handle:
            json.dump({'submitted': True}, handle)
    except FileExistsError:
        return None
    return path


def _idle(state, name):
    if state['drawn_today']:
        reason = f'{name}今天已领取'
    else:
        reason = f'{name}当前可用票数为 0，广告任务仍待完成'
    return {'ok': True, 'changed': False, 'claimed': False, 'claim_verified': False,
            'reward_verified': False, **state, 'msg': reason}


def _unknown(before, message, after=None):
    return {'ok': False, 'changed': True, 'claimed': False, 'claim_verified': False,
            'reward_verified': False, 'before': before, 'after': after, 'msg': message}


def claim_free_medal_box(client, medal_id, *, journal_dir=None):
    medal = str(medal_id)
    if not re.fullmatch(r'[1-9][0-9]{0,18}', medal):
        raise BlindBoxError('欧气盲盒缺少有效勋章')
    before, play = _medal_state(client, medal)
    if before['drawn_today'] or before['tickets'] == 0:
        return _idle(before, '欧气盲盒')
    marker = _journal(client, ['medal', medal], journal_dir)
    if marker is None:
        return _unknown(before, '欧气盲盒本任务日已有提交记录，结果仍待确认，未重复领取')
    error = None
    try:
        order = _call(client, _MEDAL, 'GenerateBillNo', {'MedalID': medal})
        bill = order.get('BillNo')
        if not isinstance(bill, str) or not _IDENTIFIER.fullmatch(bill):
            raise BlindBoxError('欧气盲盒流水号未确认，未继续领取')
        _call(client, _MEDAL, 'DrawBlindBoxLottery',
              {'MedalID': medal, 'PlayID': play, 'BillNo': bill})
    except BlindBoxError as exc:
        error = str(exc)
    try:
        after, after_play = _medal_state(client, medal)
    except BlindBoxError:
        return _unknown(before, '欧气盲盒已提交，领取状态回读失败，未重复提交')
    if (after_play == play and after['drawn_today'] is True
            and after['tickets'] == before['tickets'] - 1):
        return {'ok': True, 'changed': True, 'claimed': True, 'claim_verified': True,
                'reward_verified': False, 'before': before, 'after': after,
                'msg': '欧气盲盒票数和当日领取状态已核实，奖品资产尚未独立核实'}
    return _unknown(before, error or '欧气盲盒已提交，领取变化尚未确认，未重复提交', after)


def card_box_state(client, pool_id, tasks=None):
    pool = card_tasks._pool(pool_id)
    rows = card_tasks._tasks(client, pool) if tasks is None else tasks
    boxes = [row for row in rows if type(row.get('TaskType')) is int and row['TaskType'] == 7]
    if not boxes:
        return None
    if len(boxes) != 1 or card_tasks._identity(boxes[0]) is None:
        raise BlindBoxError('歌词卡盲盒任务身份未确认')
    task = boxes[0]
    batch = _call(client, _CARD, 'GetTaskInfoBatch',
                  {'TaskIDs': [task['TaskID']], 'From': 1, 'GroupKeyType': 1, 'GroupKey': pool})
    inner = batch.get('TaskList')
    if (not isinstance(inner, list) or len(inner) != 1 or not isinstance(inner[0], dict)
            or type(inner[0].get('TaskID')) is not int or inner[0]['TaskID'] != task['TaskID']):
        raise BlindBoxError('歌词卡盲盒子任务归属未确认')
    row = inner[0]
    lottery = row.get('Lottery')
    lid = lottery.get('LotteryID') if isinstance(lottery, dict) else None
    if not isinstance(lid, str) or not _IDENTIFIER.fullmatch(lid):
        raise BlindBoxError('歌词卡盲盒活动未确认')
    finish, total = _count(row.get('AchievedTimes')), _count(row.get('TotalTimes'))
    if total < 1 or finish > total:
        raise BlindBoxError('歌词卡盲盒广告子进度未确认')
    data = _call(client, _CARD, 'GetLotteryInfo', {'PoolID': pool, 'LotteryID': lid})
    state = {**_eligibility(data, 'LeftTicketNum'), 'finish': finish, 'need': total}
    return state, lid


def claim_free_card_box(client, pool_id, *, journal_dir=None):
    pool = card_tasks._pool(pool_id)
    balance = card_tasks._home(client, pool)
    context = card_box_state(client, pool)
    if context is None:
        return {'ok': True, 'changed': False, 'claimed': False, 'msg': '当前卡池没有歌词卡盲盒任务'}
    before, lottery = context
    if before['drawn_today'] or before['tickets'] == 0:
        return _idle(before, '歌词卡盲盒')
    if _journal(client, ['card', pool, lottery], journal_dir) is None:
        return _unknown(before, '歌词卡盲盒本任务日已有提交记录，结果仍待确认，未重复领取')
    error, award = None, None
    try:
        order = _call(client, _CARD, 'GenerateBillNo', {'PoolID': pool})
        bill = order.get('BillNo')
        if not isinstance(bill, str) or not _IDENTIFIER.fullmatch(bill):
            raise BlindBoxError('歌词卡盲盒流水号未确认，未继续领取')
        result = _call(client, _CARD, 'DrawLottery',
                       {'LotteryID': lottery, 'PoolID': pool, 'BillNo': bill})
        awards = result.get('AwardList')
        if (isinstance(awards, list) and len(awards) == 1
                and isinstance(awards[0], dict)):
            award = _count(awards[0].get('Num'), maximum=100)
    except BlindBoxError as exc:
        error = str(exc)
    try:
        current = card_box_state(client, pool)
        if current is None or current[1] != lottery:
            raise BlindBoxError('歌词卡盲盒活动已变化')
        after = current[0]
        balance_after = card_tasks._home(client, pool)
    except (BlindBoxError, card_tasks.CardTaskError):
        return _unknown(before, '歌词卡盲盒已提交，奖励回读失败，未重复提交')
    claim_verified = after['drawn_today'] is True and after['tickets'] == before['tickets'] - 1
    reward_verified = claim_verified and award is not None and balance_after == balance + award
    if claim_verified:
        message = (f'歌词卡盲盒已领取，抽卡余额独立核实增加 {award} 次' if reward_verified
                   else '歌词卡盲盒领取状态已核实，抽卡奖励资产尚未核实')
        return {'ok': reward_verified, 'changed': True, 'claimed': True,
                'claim_verified': True, 'reward_verified': reward_verified,
                'reward': award if reward_verified else None, 'before': before, 'after': after,
                'balance_before': balance, 'balance_after': balance_after, 'msg': message}
    return _unknown(before, error or '歌词卡盲盒领取变化尚未确认，未重复提交', after)
