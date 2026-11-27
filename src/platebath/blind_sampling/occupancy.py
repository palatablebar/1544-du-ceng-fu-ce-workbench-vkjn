"""工位占用：工艺加测只能挤掉尚未开测的盲抽。"""
from .contracts import BlindDraw, ExtraTest, LOCKED, SQUEEZED, STARTED


def apply_extra_tests(draws, extras, started_keys=frozenset()):
    """返回加测占座后的盲抽状态序列。

    已开测（``started_keys``）的盲抽一律照做；加测按单号确定序逐个
    占座，只允许把 ``已锁定`` 且未开测的盲抽改成 ``被挤掉``。
    加测额度不足时抛错，由调用方决定如何削减加测申请。
    """
    started = frozenset(started_keys)
    unknown = started - {d.key for d in draws}
    if unknown:
        raise ValueError(f'开测状态引用了不在名单中的盲抽: {sorted(unknown)}')
    squeezed = set()
    for extra in sorted(extras, key=lambda e: (e.cohort, e.key)):
        need = extra.cost
        # 盲抽按整单占用工位，不拆零。先同区后跨区，每轮取成本最小且
        # 整张放得下的未开测盲抽，尽量保留跨区盲抽覆盖。
        for prefer_same_zone in (True, False):
            candidates = [
                d for d in draws
                if d.state == LOCKED and d.key not in started
                and d.key not in squeezed and d.cost <= need
                and (d.cohort == extra.cohort) == prefer_same_zone]
            candidates.sort(key=lambda d: (d.cost, d.cohort, d.key))
            for victim in candidates:
                if need <= 0:
                    break
                if victim.cost <= need:
                    squeezed.add(victim.key)
                    need -= victim.cost
        if need > 0:
            raise ValueError(
                f'加测 {extra.key} 需 {extra.cost} 个工位，未开测盲抽不足，'
                '已开测盲抽不可挤掉')

    updated = []
    for draw in draws:
        if draw.key in started:
            updated.append(_replace(draw, STARTED, '现场已开测，照常执行'))
        elif draw.key in squeezed:
            updated.append(_replace(draw, SQUEEZED, '工位让给工艺加测'))
        else:
            updated.append(draw)
    return tuple(updated), frozenset(squeezed)


def _replace(draw: BlindDraw, state, note):
    return BlindDraw(draw.key, draw.cohort, draw.cost, state,
                     draw.selected_round, draw.outcome, draw.result_day, note)
