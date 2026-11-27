"""盲抽校准班次编排。"""
from .calibration import calibrate_zones, reconcile_outcomes
from .contracts import BlindDraw, DrawTicket, ExtraTest, LATE, ShiftPackage
from .ledger import BlindLedger
from .occupancy import apply_extra_tests
from .sampling import lock_blind_draws


def run_blind_shift(*, shift_id, tickets, capacity, estimates,
                    extras=(), started_keys=frozenset(), readbacks=(),
                    lock_day, ledger=None, shift_salt=''):
    """执行一个完整盲抽校准班次并签出。

    参数
    ----
    tickets: 当班可入盲抽池的单据（不含预测，抽样不看厚差）。
    estimates: ``{key: 拟合窗回归树预测值}``，只在校准阶段读取。
    extras: 工艺加测申请，只能挤掉未开测盲抽。
    started_keys: 名单锁定后现场已开测的盲抽单号。
    readbacks: ``(key, outcome, result_day)`` 实绩回传。
    ledger: 提供时启用幂等：同一 ``shift_id`` 重跑返回原签，不重复占位。
    """
    ledger = ledger if ledger is not None else BlindLedger()
    if ledger.has_shift(shift_id):
        return ledger.get_shift(shift_id)

    tickets = tuple(tickets)
    extras = tuple(extras)
    _validate_inputs(tickets, extras)
    draws, source_hash = lock_blind_draws(tickets, capacity, shift_salt=shift_salt or shift_id)
    occupied, squeezed = apply_extra_tests(draws, extras, frozenset(started_keys))
    resolved, late = reconcile_outcomes(occupied, tuple(readbacks), lock_day)

    # 上一班挂账的晚到实绩在本次校准一并入池（按区追加为校准点）；
    # 本班刚产生的晚到留在 draws 中，只留痕、不进本次区间
    staged = ledger.staged_late()
    current_late = {d.key for d in resolved if d.state == LATE}
    staged_by_zone = {}
    for item in staged:
        if item.key in estimates and item.key not in current_late:
            staged_by_zone.setdefault(item.cohort, []).append(item)
    zones = calibrate_zones(resolved, estimates, late_by_zone=_staged_to_draws(staged_by_zone))

    package = ShiftPackage(shift_id, lock_day, source_hash, capacity,
                           resolved, extras, zones,
                           frozenset(started_keys), squeezed)
    saved = ledger.save_shift(package)
    if staged:
        ledger.consume_staged([item.key for item in staged if item.key in estimates])
    return saved


def _staged_to_draws(staged_by_zone):
    result = {}
    for cohort, items in staged_by_zone.items():
        result[cohort] = tuple(
            BlindDraw(item.key, item.cohort, 1, LATE, 0,
                      item.outcome, item.result_day, '上一班晚到实绩补入校准')
            for item in items)
    return result


def _validate_inputs(tickets, extras):
    ticket_keys = set()
    for ticket in tickets:
        if not isinstance(ticket, DrawTicket):
            raise ValueError('盲抽入参必须为 DrawTicket')
        ticket_keys.add(ticket.key)
    for extra in extras:
        if not isinstance(extra, ExtraTest):
            raise ValueError('加测入参必须为 ExtraTest')
        if extra.key in ticket_keys:
            raise ValueError(f'加测单号 {extra.key} 与盲抽候选冲突')


def zone_dispatch_view(package: ShiftPackage):
    """工作台分区处置视图：每区处置、样本量、区间依据、晚到挂账。"""
    view = []
    for zone in package.zones:
        view.append({
            '作业区': zone.cohort,
            '下一班处置': zone.disposition,
            '校准样本': zone.sample_size,
            '区间半宽μm': zone.band,
            '残差下界': zone.lower_q,
            '残差上界': zone.upper_q,
            '校准依据': zone.reason,
            '晚到挂账': [d.key for d in zone.late_outcomes],
            '盲抽明细': [{'单号': d.key, '状态': d.state, '工位': d.cost,
                          '实绩': d.outcome, '备注': d.note}
                         for d in package.draws if d.cohort == zone.cohort],
        })
    return view
