"""盲抽校准工作台应用层。

把既有拟合窗回归树链路与 ``blind_sampling`` 领域包接起来：
- 盲抽池只取当班、未被硬规则暂停的单据，抽样入参不含预测；
- 树预测在锁定之后才按单号取回，仅用于校准残差；
- 工艺加测、已开测名单、实绩回传由请求显式给出；
- 台账落 JSON，重跑同班次返回原签、不重复占位。
"""
from dataclasses import asdict
import os
from pathlib import Path

from .blind_sampling.contracts import DrawTicket, ExtraTest
from .blind_sampling.ledger import JsonBlindLedger
from .blind_sampling.service import run_blind_shift, zone_dispatch_view
from .hanger_tickets import service as intake_service
from .bath_lots import service as cohort_service
from .deposit_factors import service as feature_service
from .thickness_tree import service as model_service
from .gauge_bands import service as calibration_service
from .retest_bench import service as dispatch_service
from .solution_mix import service as monitor_service


def default_ledger_path():
    """台账位置可由环境变量覆盖，默认落在仓库外的运行数据目录，不污染样例。"""
    return Path(os.environ.get(
        'PLATEBATH_BLIND_LEDGER',
        Path(__file__).resolve().parents[2] / 'data' / 'blind_ledger.json'))


def _build_dossier(records, as_of):
    accepted = intake_service.load_samples(records, as_of)
    windows = cohort_service.build_windows(accepted.entries)
    cohort_service.model_inputs(windows)
    stamp = feature_service.fit_features(windows.train)
    prepared = feature_service.transform_windows(windows, stamp)
    forecaster = model_service.fit_model(prepared.train, stamp.fingerprint)
    checked, predictions = _grading(prepared, forecaster, stamp)
    live = calibration_service.validate_predictions(predictions['live'], checked)
    return accepted, windows, prepared, forecaster, stamp, live


def _grading(prepared, forecaster, stamp):
    predictions = {}
    for name, points in prepared.segments():
        if name != 'train':
            predictions[name] = model_service.predict(forecaster, points, stamp.fingerprint)
    checked = calibration_service.prepare_verification(predictions['calibration'])
    return checked, predictions


def _eligible_live_keys(live, attention):
    """盲抽池排除硬规则暂停单（DENSITY_LIMIT）与漂移关注单，其余当班单可入抽。"""
    attention = frozenset(attention)
    keys = []
    for assessment in live:
        data = dispatch_service.measures(assessment.raw.input_values)
        hits = dispatch_service.signals(data, assessment.estimate, assessment.raw.missing)
        if hits and hits[0].hard:
            continue
        if assessment.raw.key in attention:
            continue
        keys.append(assessment.raw.key)
    return keys


def blind_shift(records, as_of, *, shift_id, capacity, extras=(),
                started_keys=(), readbacks=(), lock_day=None,
                ledger_path=default_ledger_path()):
    """基于自备/样例单据跑一个盲抽校准班次并持久化签出。"""
    accepted, windows, prepared, forecaster, stamp, live = _build_dossier(records, as_of)
    # 漂移关注区不进盲抽池（这些单本就转人工，不能代表区校准）
    baseline = monitor_service.fit_baseline(prepared.train, stamp.fingerprint)
    drift = monitor_service.scan_current(baseline, prepared.live, stamp.fingerprint)
    eligible = set(_eligible_live_keys(live, drift.domain))

    cost_lookup = {}
    for assessment in live:
        key = assessment.raw.key
        if key in eligible:
            data = dispatch_service.measures(assessment.raw.input_values)
            cost_lookup[key] = dispatch_service.expected_load(data)
    cohort_lookup = {a.raw.key: a.raw.cohort for a in live}
    tickets = [DrawTicket(key, cohort_lookup[key], cost_lookup[key])
               for key in sorted(cost_lookup)]
    estimates = {a.raw.key: round(a.estimate, 5) for a in live if a.raw.key in eligible}

    extra_tests = [ExtraTest(item['key'], item['cohort'], int(item['cost']))
                   for item in extras]
    lock_day = as_of if lock_day is None else lock_day
    ledger = JsonBlindLedger(ledger_path)
    package = run_blind_shift(
        shift_id=shift_id, tickets=tickets, capacity=capacity,
        estimates=estimates, extras=extra_tests,
        started_keys=frozenset(started_keys),
        readbacks=tuple(tuple(item) for item in readbacks),
        lock_day=lock_day, ledger=ledger, shift_salt=shift_id)
    return package, zone_dispatch_view(package), ledger


def ledger_overview(ledger_path=default_ledger_path()):
    """工作台查询：各班次、分区处置与校准依据、晚到挂账。"""
    ledger = JsonBlindLedger(ledger_path)
    shifts = []
    for shift_id in ledger.list_shifts():
        package = ledger.get_shift(shift_id)
        shifts.append({
            '班次': shift_id,
            '锁窗工日': package.lock_day,
            '名单指纹': package.source_hash,
            '工位额度': package.capacity,
            '分区处置': zone_dispatch_view(package),
        })
    return {'班次记录': shifts,
            '晚到挂账': [asdict(item) for item in ledger.staged_late()]}
