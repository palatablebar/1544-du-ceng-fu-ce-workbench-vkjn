"""盲抽名单锁定。

抽样规则刻意只接收单号、作业区和工位成本，签名上就拿不到厚差预测，
保证“抽谁不看厚差预测”。名单在任何实绩出现之前锁定，并对输入做哈希
存证；同一班次同一输入重跑得到完全相同的名单。
"""
from hashlib import blake2s

from .contracts import BlindDraw, DrawTicket, LOCKED


def stable_order(key: str, salt: str) -> int:
    """单号的确定性散列，避免按单号顺序或风险高低挑样本。"""
    digest = blake2s(f'{salt}|{key}'.encode(), digest_size=8).digest()
    return int.from_bytes(digest, 'big')


def pool_fingerprint(tickets, capacity, salt):
    body = [(t.key, t.cohort, t.cost) for t in sorted(tickets, key=lambda t: t.key)]
    payload = {'salt': salt, 'capacity': capacity, 'tickets': body}
    from json import dumps
    raw = dumps(payload, sort_keys=True, ensure_ascii=False,
                separators=(',', ':')).encode()
    return blake2s(raw, digest_size=8).hexdigest()


def lock_blind_draws(tickets, capacity, *, shift_salt=''):
    """在工位额度内锁定盲抽，逐轮轮转让每个作业区尽量都有盲抽。

    每一轮按 (区内散列序, 单号) 在每个作业区取一张，直到额度用尽或
    候选池抽空。返回的盲抽均为 ``已锁定`` 状态，带选中轮次证据。
    """
    if type(capacity) is not int or capacity < 0:
        raise ValueError('盲抽工位额度必须为非负整数')
    keys = [t.key for t in tickets]
    if len(set(keys)) != len(keys):
        raise ValueError('盲抽候选单号重复')
    by_zone = {}
    for ticket in tickets:
        if not isinstance(ticket, DrawTicket):
            raise ValueError('盲抽候选必须为 DrawTicket')
        by_zone.setdefault(ticket.cohort, []).append(ticket)
    for zone in by_zone:
        by_zone[zone].sort(key=lambda t: (stable_order(t.key, shift_salt), t.key))

    chosen = []
    remaining = capacity
    round_index = 0
    while remaining > 0:
        progressed = False
        for zone in sorted(by_zone):
            if round_index >= len(by_zone[zone]):
                continue
            ticket = by_zone[zone][round_index]
            if ticket.cost > remaining:
                # 成本放不下时跳过，但后面更省的单据仍可进入
                continue
            chosen.append(BlindDraw(ticket.key, ticket.cohort, ticket.cost,
                                    LOCKED, round_index + 1))
            remaining -= ticket.cost
            progressed = True
        if not progressed:
            break
        round_index += 1
    fingerprint = pool_fingerprint(tuple(tickets), capacity, shift_salt)
    return tuple(chosen), fingerprint
