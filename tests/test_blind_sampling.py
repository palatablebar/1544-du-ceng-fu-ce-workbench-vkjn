import pytest

from platebath.blind_sampling.contracts import (
    AUTO_DISPATCH, COMPLETED, LATE, LOCKED, MANUAL_REVIEW, MISSING, STARTED,
    SQUEEZED, BlindDraw, DrawTicket, ExtraTest)
from platebath.blind_sampling.sampling import lock_blind_draws, stable_order
from platebath.blind_sampling.occupancy import apply_extra_tests
from platebath.blind_sampling.calibration import (
    calibrate_zones, reconcile_outcomes, calibrated_interval)
from platebath.blind_sampling.service import run_blind_shift, zone_dispatch_view
from platebath.blind_sampling.ledger import BlindLedger, JsonBlindLedger


def tickets():
    return [DrawTicket(k, z, 1) for k, z in [
        ('A1', '甲区'), ('A2', '甲区'), ('A3', '甲区'),
        ('B1', '乙区'), ('B2', '乙区'), ('B3', '乙区'),
        ('C1', '丙区'), ('C2', '丙区')]]


def estimates():
    return {t.key: 2.0 for t in tickets()}


# ---------- 抽样：锁定前不看预测，且确定性、跨区覆盖 ----------

def test_lock_has_no_prediction_field():
    # 契约层面保证抽样拿不到厚差预测
    assert DrawTicket.__slots__ == ('key', 'cohort', 'cost')


def test_lock_is_deterministic_and_zone_balanced():
    draws_a, hash_a = lock_blind_draws(tickets(), 6, shift_salt='S1')
    draws_b, hash_b = lock_blind_draws(tickets(), 6, shift_salt='S1')
    assert [d.key for d in draws_a] == [d.key for d in draws_b]
    assert hash_a == hash_b
    covered = {d.cohort for d in draws_a}
    assert covered == {'甲区', '乙区', '丙区'}
    # 第一轮三个区各拿到一张，避免额度被单区占满
    first_round = sorted(d.cohort for d in draws_a if d.selected_round == 1)
    assert first_round == ['丙区', '乙区', '甲区']
    assert all(d.state == LOCKED for d in draws_a)


def test_lock_independent_of_input_order():
    forward, hf = lock_blind_draws(tickets(), 6, shift_salt='X')
    backward, hb = lock_blind_draws(list(reversed(tickets())), 6, shift_salt='X')
    assert [d.key for d in forward] == [d.key for d in backward]
    assert hf == hb


def test_lock_ignores_risk_even_with_sorted_keys():
    # 抽样由散列决定，不按单号，也没有任何预测入参可影响结果
    pool = [DrawTicket(f'RISK-{i:02d}', '甲区', 1) for i in range(6)]
    draws, _ = lock_blind_draws(pool, 3, shift_salt='salt')
    assert [d.key for d in draws] != [d.key for d in pool[:3]] or len(draws) == 3
    ordered = sorted(pool, key=lambda t: stable_order(t.key, 'salt'))
    assert [d.key for d in draws] == [t.key for t in ordered[:3]]


def test_lock_rejects_duplicate_and_bad_capacity():
    with pytest.raises(ValueError, match='重复'):
        lock_blind_draws([DrawTicket('A1', '甲区', 1), DrawTicket('A1', '乙区', 1)], 4)
    with pytest.raises(ValueError, match='额度'):
        lock_blind_draws(tickets(), -1)


# ---------- 加测挤位：只挤未开测，已开测照做 ----------

def test_extra_test_only_squeezes_unstarted():
    draws, _ = lock_blind_draws(tickets(), 8, shift_salt='S')
    started = frozenset(d.key for d in draws[:2])
    updated, squeezed = apply_extra_tests(draws, [ExtraTest('X1', '丙区', 1)], started)
    assert started.isdisjoint(squeezed)
    by_key = {d.key: d for d in updated}
    assert all(by_key[k].state == STARTED for k in started)
    assert all(by_key[k].note == '现场已开测，照常执行' for k in started)
    assert len(squeezed) == 1
    victim = next(iter(squeezed))
    assert by_key[victim].state == SQUEEZED


def test_started_draw_can_never_be_squeezed():
    draws = (BlindDraw('A1', '甲区', 2, LOCKED, 1),
             BlindDraw('B1', '乙区', 1, LOCKED, 1))
    # 只有 A1 一张未开测（成本2），加测要 3 个工位且 B1 已开测 → 无法满足
    with pytest.raises(ValueError, match='不可挤掉'):
        apply_extra_tests(draws, [ExtraTest('X1', '乙区', 3)], frozenset(['B1']))


def test_unknown_started_key_rejected():
    draws, _ = lock_blind_draws(tickets(), 4, shift_salt='S')
    with pytest.raises(ValueError, match='不在名单'):
        apply_extra_tests(draws, (), frozenset(['GHOST']))


def test_extra_borrows_across_zone_without_splitting_ticket():
    # 甲区只有一张成本 2 的未开测盲抽，加测要 3：整单不拆零，
    # 同区挤掉 2 后向乙区借 1，不碰已开测单。
    draws = (BlindDraw('A1', '甲区', 2, LOCKED, 1),
             BlindDraw('B1', '乙区', 1, LOCKED, 1),
             BlindDraw('B2', '乙区', 1, LOCKED, 2))
    updated, squeezed = apply_extra_tests(
        draws, [ExtraTest('X1', '甲区', 3)], frozenset(['B2']))
    assert squeezed == frozenset({'A1', 'B1'})
    by_key = {d.key: d for d in updated}
    assert by_key['B2'].state == STARTED
    assert by_key['A1'].state == SQUEEZED and by_key['B1'].state == SQUEEZED


def test_extra_never_takes_oversized_ticket():
    # 仅剩一张成本 3 的盲抽，加测只要 2，整单放不下 → 拒绝
    draws = (BlindDraw('A1', '甲区', 3, LOCKED, 1),)
    with pytest.raises(ValueError, match='不可挤掉'):
        apply_extra_tests(draws, [ExtraTest('X1', '甲区', 2)], frozenset())


# ---------- 实绩核对：按时、晚到、缺实绩 ----------

def _locked_draws(keys_zones):
    return tuple(BlindDraw(k, z, 1, LOCKED, i + 1)
                 for i, (k, z) in enumerate(keys_zones))


def test_reconcile_classifies_on_time_late_missing():
    draws = _locked_draws([('A1', '甲区'), ('B1', '乙区'), ('C1', '丙区')])
    readbacks = [('A1', 2.1, 95), ('B1', 2.0, 97)]  # C1 缺实绩，B1 晚到
    resolved, late = reconcile_outcomes(draws, readbacks, lock_day=96)
    states = {d.key: d.state for d in resolved}
    assert states == {'A1': COMPLETED, 'B1': LATE, 'C1': MISSING}
    assert [d.key for d in late] == ['B1']
    completed = next(d for d in resolved if d.key == 'A1')
    assert completed.outcome == 2.1 and completed.result_day == 95


def test_squeezed_draw_keeps_state_without_outcome():
    draws = (BlindDraw('A1', '甲区', 1, SQUEEZED, 1, note='x'),)
    resolved, late = reconcile_outcomes(draws, (), 96)
    assert resolved[0].state == SQUEEZED and late == ()


def test_reconcile_rejects_duplicate_and_unknown_outcome():
    draws = _locked_draws([('A1', '甲区')])
    with pytest.raises(ValueError, match='重复'):
        reconcile_outcomes(draws, [('A1', 1.0, 95), ('A1', 1.1, 95)], 96)
    with pytest.raises(ValueError, match='不在盲抽名单'):
        reconcile_outcomes(draws, [('ZZ', 1.0, 95)], 96)


# ---------- 分区校准：挤掉/缺实绩转人工，其余照常 ----------

def test_zone_with_blocked_draw_goes_manual():
    draws = (BlindDraw('A1', '甲区', 1, COMPLETED, 1, 2.1, 95),
             BlindDraw('A2', '甲区', 1, SQUEEZED, 2),
             BlindDraw('B1', '乙区', 1, COMPLETED, 1, 2.2, 95),
             BlindDraw('B2', '乙区', 1, COMPLETED, 2, 1.8, 95))
    zones = calibrate_zones(draws, {'A1': 2.0, 'B1': 2.0, 'B2': 2.0})
    by_zone = {z.cohort: z for z in zones}
    assert by_zone['甲区'].disposition == MANUAL_REVIEW
    assert by_zone['甲区'].band is None and '被挤掉' in by_zone['甲区'].reason
    assert by_zone['乙区'].disposition == AUTO_DISPATCH
    assert by_zone['乙区'].sample_size == 2 and by_zone['乙区'].band is not None
    lower, upper = calibrated_interval(by_zone['乙区'], 2.0)
    assert lower < 2.0 < upper and upper - lower == pytest.approx(2 * by_zone['乙区'].band)


def test_missing_outcome_zone_goes_manual():
    draws = (BlindDraw('A1', '甲区', 1, COMPLETED, 1, 2.1, 95),
             BlindDraw('A2', '甲区', 1, MISSING, 2))
    zones = calibrate_zones(draws, {'A1': 2.0})
    assert zones[0].disposition == MANUAL_REVIEW and '缺实绩' in zones[0].reason


def test_insufficient_samples_goes_manual():
    draws = (BlindDraw('A1', '甲区', 1, COMPLETED, 1, 2.1, 95),)
    zones = calibrate_zones(draws, {'A1': 2.0})
    assert zones[0].disposition == MANUAL_REVIEW and '样本不足' in zones[0].reason


def test_late_outcome_excluded_from_current_band():
    # 本班晚到（仍在 draws 中）不凑本次校准：样本不足转人工。
    # 真实链路中本班晚到单的预测不进本次 estimates。
    draws = (BlindDraw('A1', '甲区', 1, COMPLETED, 1, 2.1, 95),
             BlindDraw('A2', '甲区', 1, LATE, 2, 5.0, 99))
    zones = calibrate_zones(draws, {'A1': 2.0})
    assert zones[0].sample_size == 1 and zones[0].disposition == MANUAL_REVIEW
    assert [d.key for d in zones[0].late_outcomes] == ['A2']


def test_staged_late_from_prior_shift_feeds_next_calibration():
    # 跨班挂账的晚到实绩在下一次校准补入样本，同时保留留痕
    draws = (BlindDraw('A1', '甲区', 1, COMPLETED, 1, 2.1, 95),)
    staged = (BlindDraw('A2', '甲区', 1, LATE, 0, 5.0, 99,
                        note='上一班晚到实绩补入校准'),)
    zones = calibrate_zones(draws, {'A1': 2.0, 'A2': 2.0},
                            late_by_zone={'甲区': staged})
    assert zones[0].sample_size == 2 and zones[0].disposition == AUTO_DISPATCH
    assert {p.key for p in zones[0].points} == {'A1', 'A2'}
    assert [d.key for d in zones[0].late_outcomes] == ['A2']


# ---------- 端到端班次：幂等、台账、晚到挂账 ----------

def _shift_one(ledger, shift_id='S1', lock_day=96, **overrides):
    kwargs = dict(shift_id=shift_id, tickets=tickets(), capacity=8,
                  estimates=estimates(),
                  extras=(ExtraTest('X1', '丙区', 1),),
                  started_keys=frozenset(['A1']),
                  readbacks=[('A1', 2.1, 95), ('A2', 1.9, 95),
                             ('A3', 2.0, 95), ('B1', 2.2, 95),
                             ('B2', 1.8, 95), ('B3', 2.1, 95),
                             ('C1', 2.05, 95)],
                  lock_day=lock_day, ledger=ledger)
    kwargs.update(overrides)
    return run_blind_shift(**kwargs)


def test_end_to_end_zone_dispositions_and_rerun_idempotent():
    ledger = BlindLedger()
    package = _shift_one(ledger)
    view = {row['作业区']: row for row in zone_dispatch_view(package)}
    # 甲区、乙区实绩齐全 → 照常派单；丙区被加测挤掉一张 → 人工判读
    assert view['甲区']['下一班处置'] == AUTO_DISPATCH
    assert view['乙区']['下一班处置'] == AUTO_DISPATCH
    assert view['丙区']['下一班处置'] == MANUAL_REVIEW
    assert 'A1' not in package.squeezed_keys  # 已开测未被挤
    # 重跑不重复占位，直接返回同一签出凭证
    again = _shift_one(ledger)
    assert again is package
    assert ledger.list_shifts() == ('S1',)


def test_late_outcome_staged_and_consumed_next_shift():
    ledger = BlindLedger()
    first = _shift_one(
        ledger,
        readbacks=[('A1', 2.1, 95), ('A2', 1.9, 95), ('A3', 2.0, 95),
                   ('B1', 2.2, 95), ('B2', 1.8, 97),  # B2 晚到
                   ('B3', 2.1, 95), ('C1', 2.05, 95)])
    assert ledger.staged_late()[0].key == 'B2'
    zone_b = first.zone('乙区')
    assert [d.key for d in zone_b.late_outcomes] == ['B2']

    # 下一班 B2 有了树预测，晚到实绩补入校准并从挂账移除
    t2 = [DrawTicket(k, z, 1) for k, z in
          [('A1', '甲区'), ('A2', '甲区'), ('B1', '乙区'), ('B3', '乙区')]]
    e2 = {k: 2.0 for k in ('A1', 'A2', 'B1', 'B3', 'B2')}
    second = run_blind_shift(
        shift_id='S2', tickets=t2, capacity=4, estimates=e2,
        readbacks=[('A1', 2.1, 103), ('A2', 1.9, 103),
                   ('B1', 2.2, 103), ('B3', 2.1, 103)],
        lock_day=104, ledger=ledger)
    assert ledger.staged_late() == ()
    zone_b2 = second.zone('乙区')
    assert zone_b2.sample_size == 3  # B1、B3 当班 + B2 晚到补入
    assert zone_b2.disposition == AUTO_DISPATCH


def test_json_ledger_persists_across_instances(tmp_path):
    path = tmp_path / 'blind_ledger.json'
    ledger = JsonBlindLedger(path)
    package = _shift_one(ledger)
    reloaded = JsonBlindLedger(path)
    assert reloaded.list_shifts() == ('S1',)
    fetched = reloaded.get_shift('S1')
    assert fetched.source_hash == package.source_hash
    assert [d.key for d in fetched.draws] == [d.key for d in package.draws]
    history = reloaded.zone_history('丙区')
    assert history and history[0][1].disposition == MANUAL_REVIEW


def test_extra_test_key_must_not_clash_with_pool():
    ledger = BlindLedger()
    with pytest.raises(ValueError, match='冲突'):
        run_blind_shift(shift_id='S', tickets=tickets(), capacity=8,
                        estimates=estimates(),
                        extras=(ExtraTest('A1', '甲区', 1),),
                        readbacks=(), lock_day=96, ledger=ledger)


def test_source_hash_tracks_pool_and_capacity():
    d1, h1 = lock_blind_draws(tickets(), 8, shift_salt='S')
    d2, h2 = lock_blind_draws(tickets(), 6, shift_salt='S')
    d3, h3 = lock_blind_draws(tickets()[1:], 8, shift_salt='S')
    assert len({h1, h2, h3}) == 3


def test_empty_pool_and_zero_capacity_produce_no_zones():
    ledger = BlindLedger()
    pkg = run_blind_shift(shift_id='E0', tickets=[], capacity=0, estimates={},
                          readbacks=(), lock_day=96, ledger=ledger)
    assert pkg.draws == () and pkg.zones == ()
    pkg2 = run_blind_shift(shift_id='E1', tickets=tickets()[:1], capacity=0,
                           estimates={'A1': 2.0}, readbacks=(),
                           lock_day=96, ledger=ledger)
    assert pkg2.draws == () and pkg2.zones == ()


def test_zone_with_any_draw_but_no_readback_goes_manual():
    ledger = BlindLedger()
    pool = [DrawTicket(f'K{i}', '甲区', 1) for i in range(3)]
    pkg = run_blind_shift(shift_id='E2', tickets=pool, capacity=3,
                          estimates={f'K{i}': 2.0 for i in range(3)},
                          readbacks=(), lock_day=96, ledger=ledger)
    assert len(pkg.zones) == 1
    assert pkg.zones[0].disposition == MANUAL_REVIEW
    assert all(d.state == MISSING for d in pkg.draws)
