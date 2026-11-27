"""盲抽签出台账：持久化、幂等重跑、晚到挂账。

内存实现供单测使用，JSON 文件实现供工作台跨班留存。重跑同一班次直接
返回已存凭证，不重复占位；晚到实绩只挂账，等下一次校准消费。
"""
import json
from dataclasses import asdict, replace
from pathlib import Path

from .contracts import (BlindDraw, CalibrationPoint, ExtraTest,
                        ShiftPackage, StagedResult, ZoneCalibration)


class BlindLedger:
    def __init__(self):
        self._shifts = {}
        self._staged = {}

    def save_shift(self, package: ShiftPackage):
        if package.shift_id in self._shifts:
            return self._shifts[package.shift_id]
        self._shifts[package.shift_id] = package
        for zone in package.zones:
            for late in zone.late_outcomes:
                self._staged[late.key] = StagedResult(
                    package.shift_id, late.key, late.cohort, late.outcome,
                    late.result_day)
        return package

    def get_shift(self, shift_id):
        return self._shifts.get(shift_id)

    def has_shift(self, shift_id):
        return shift_id in self._shifts

    def list_shifts(self):
        return tuple(sorted(self._shifts))

    def staged_late(self, cohort=None):
        items = [item for item in self._staged.values() if not item.consumed]
        if cohort is not None:
            items = [item for item in items if item.cohort == cohort]
        return tuple(sorted(items, key=lambda item: (item.shift_id, item.key)))

    def consume_staged(self, keys):
        for key in keys:
            if key in self._staged:
                self._staged[key] = replace(self._staged[key], consumed=True)

    def zone_history(self, cohort):
        """原签认可查：返回某区历次校准依据。"""
        history = []
        for shift_id in self.list_shifts():
            package = self._shifts[shift_id]
            for zone in package.zones:
                if zone.cohort == cohort:
                    history.append((shift_id, zone))
        return tuple(history)


class JsonBlindLedger(BlindLedger):
    """JSON 文件台账，进程重启后仍可查原签。"""

    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        if self.path.exists():
            self._load()

    def _load(self):
        document = json.loads(self.path.read_text(encoding='utf-8'))
        for raw in document.get('shifts', []):
            self._shifts[raw['shift_id']] = _package_from_dict(raw)
        for raw in document.get('staged', []):
            self._staged[raw['key']] = StagedResult(**raw)

    def save_shift(self, package):
        if package.shift_id in self._shifts:
            return self._shifts[package.shift_id]
        super().save_shift(package)
        self._flush()
        return package

    def consume_staged(self, keys):
        super().consume_staged(keys)
        self._flush()

    def _flush(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        document = {'shifts': [_package_to_dict(p) for p in self._shifts.values()],
                    'staged': [asdict(item) for item in self._staged.values()]}
        self.path.write_text(json.dumps(document, ensure_ascii=False, indent=2),
                             encoding='utf-8')


def _package_to_dict(package: ShiftPackage):
    return {'shift_id': package.shift_id, 'lock_day': package.lock_day,
            'source_hash': package.source_hash, 'capacity': package.capacity,
            'draws': [asdict(d) for d in package.draws],
            'extras': [asdict(e) for e in package.extras],
            'zones': [_zone_to_dict(z) for z in package.zones],
            'started_keys': sorted(package.started_keys),
            'squeezed_keys': sorted(package.squeezed_keys)}


def _zone_to_dict(zone):
    return {'cohort': zone.cohort, 'disposition': zone.disposition,
            'sample_size': zone.sample_size, 'band': zone.band,
            'lower_q': zone.lower_q, 'upper_q': zone.upper_q,
            'points': [asdict(p) for p in zone.points], 'reason': zone.reason,
            'late_outcomes': [asdict(d) for d in zone.late_outcomes]}


def _package_from_dict(raw):
    draws = tuple(BlindDraw(**d) for d in raw['draws'])
    extras = tuple(ExtraTest(**e) for e in raw['extras'])
    zones = []
    for z in raw['zones']:
        points = tuple(CalibrationPoint(**p) for p in z.pop('points'))
        late = tuple(BlindDraw(**d) for d in z.pop('late_outcomes'))
        zones.append(ZoneCalibration(points=points, late_outcomes=late, **z))
    return ShiftPackage(raw['shift_id'], raw['lock_day'], raw['source_hash'],
                        raw['capacity'], draws, extras, tuple(zones),
                        frozenset(raw['started_keys']),
                        frozenset(raw['squeezed_keys']))
