"""盲抽实绩核对与分区预测区间校准。"""
from math import isfinite

from .contracts import (AUTO_DISPATCH, CalibrationPoint, BlindDraw,
                        BLOCKED_STATES, COMPLETED, LATE, MISSING,
                        LOCKED, MANUAL_REVIEW, MIN_CALIBRATION_SAMPLES,
                        STARTED, ZoneCalibration)


def reconcile_outcomes(draws, readbacks, lock_day):
    """把回传实绩与盲抽名单对账。

    ``readbacks`` 为 ``(key, outcome, result_day)``。
    - 已开测/已锁定且在锁窗（``result_day <= lock_day``）前回传 → 实绩已回；
    - 晚于锁窗 → 晚到实绩，留给下一次校准，不进本次区间；
    - 执行后未回传 → 缺实绩，本区下一班转人工判读；
    - 被挤掉的盲抽不会有实绩，原样保留。
    """
    if type(lock_day) is not int or lock_day < 0:
        raise ValueError('锁窗工日必须为非负整数')
    book = {}
    for entry in readbacks:
        key, outcome, result_day = entry
        if key in book:
            raise ValueError(f'盲抽 {key} 实绩重复回传')
        if not isfinite(outcome):
            raise ValueError(f'盲抽 {key} 实绩必须为有限值')
        if type(result_day) is not int or result_day < 0:
            raise ValueError(f'盲抽 {key} 实绩工日非法')
        book[key] = (outcome, result_day)

    resolved, late = [], []
    known = {d.key for d in draws}
    unknown = set(book) - known
    if unknown:
        raise ValueError(f'实绩对应单号不在盲抽名单: {sorted(unknown)}')

    for draw in draws:
        if draw.state not in (STARTED, LOCKED):
            resolved.append(draw)
            continue
        if draw.key not in book:
            resolved.append(BlindDraw(draw.key, draw.cohort, draw.cost, MISSING,
                                      draw.selected_round, note='锁窗前未回传实绩'))
            continue
        outcome, result_day = book[draw.key]
        if result_day > lock_day:
            shifted = BlindDraw(draw.key, draw.cohort, draw.cost, LATE,
                                draw.selected_round, outcome, result_day,
                                '晚到实绩，留给下一次校准')
            resolved.append(shifted)
            late.append(shifted)
        else:
            resolved.append(BlindDraw(draw.key, draw.cohort, draw.cost, COMPLETED,
                                      draw.selected_round, outcome, result_day,
                                      '按时回传，参与本班校准'))
    return tuple(resolved), tuple(late)


def _two_sided_band(points):
    """独立盲抽残差的双侧区间半宽（对称分位口径，单位 μm）。"""
    errors = sorted(abs(p.residual) for p in points)
    # 最近秩 90% 分位，小样本也能稳定复算
    rank = max(0, int(round(0.90 * len(errors))) - 1)
    band = errors[min(rank, len(errors) - 1)]
    lower_q = min(p.residual for p in points)
    upper_q = max(p.residual for p in points)
    return band, lower_q, upper_q


def calibrate_zones(draws, estimates, late_by_zone=None):
    """按作业区汇总盲抽实绩，给出下一班处置与区间依据。

    ``estimates`` 为 ``{key: 树预测值}``，只在校准阶段读取，抽样阶段
    无法接触。任一区出现被挤掉或缺实绩，或可用样本不足，下一班一律
    转人工判读并保留原因；其余区用盲抽残差校准预测区间、照常派单。
    """
    late_by_zone = late_by_zone or {}
    by_zone = {}
    for draw in draws:
        by_zone.setdefault(draw.cohort, []).append(draw)

    zones = []
    for cohort in sorted(by_zone):
        items = by_zone[cohort]
        blocked = [d for d in items if d.state in BLOCKED_STATES]
        usable = [d for d in items if d.state == COMPLETED]
        late_draws = tuple(d for d in items if d.state == LATE)
        seen = {d.key for d in late_draws}
        late = late_draws + tuple(d for d in late_by_zone.get(cohort, ())
                                   if d.key not in seen)
        points = []
        for draw in usable:
            if draw.key not in estimates:
                raise ValueError(f'盲抽 {draw.key} 缺少树预测，无法校准')
            points.append(CalibrationPoint(draw.key, cohort,
                                           estimates[draw.key], draw.outcome))
        if blocked:
            reason = '、'.join(sorted({d.state for d in blocked})) + '，下一班转人工判读'
            zones.append(ZoneCalibration(cohort, MANUAL_REVIEW, len(points),
                                         None, None, None, tuple(points), reason, late))
            continue
        # 上一班晚到、本次才可用的实绩补入校准点，但在 late_outcomes 留痕
        for staged in late:
            if staged.key in estimates and staged.key not in {p.key for p in points}:
                points.append(CalibrationPoint(staged.key, cohort,
                                               estimates[staged.key], staged.outcome))
        points.sort(key=lambda p: p.key)
        if len(points) < MIN_CALIBRATION_SAMPLES:
            zones.append(ZoneCalibration(cohort, MANUAL_REVIEW, len(points),
                                         None, None, None, tuple(points),
                                         '可用盲抽样本不足，下一班转人工判读', late))
            continue
        band, lower_q, upper_q = _two_sided_band(points)
        zones.append(ZoneCalibration(cohort, AUTO_DISPATCH, len(points),
                                     round(band, 5), round(lower_q, 5),
                                     round(upper_q, 5), tuple(points),
                                     '盲抽残差校准预测区间，下一班照常派单', late))
    return tuple(zones)


def calibrated_interval(zone: ZoneCalibration, estimate: float):
    """用某区校准结论给一个预测值套上下界；人工判读区不给区间。"""
    if not zone.calibrated or zone.band is None:
        return None, None
    return round(estimate - zone.band, 5), round(estimate + zone.band, 5)
