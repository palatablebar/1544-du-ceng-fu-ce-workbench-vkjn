from dataclasses import dataclass, field

# 盲抽状态机
LOCKED = '已锁定'        # 名单已锁定，等待占用工位
STARTED = '已开测'       # 现场已开测，加测不可挤掉
SQUEEZED = '被挤掉'      # 未开测，被工艺加测占用工位
COMPLETED = '实绩已回'   # 按时回传实绩，参与本班校准
LATE = '晚到实绩'        # 锁窗之后才回传，留给下一次校准
MISSING = '缺实绩'       # 工位执行后未在锁窗前回传

DRAW_STATES = (LOCKED, STARTED, SQUEEZED, COMPLETED, LATE, MISSING)
# 实绩按时、可用于本次校准的状态
USABLE_STATES = (COMPLETED,)
# 本区无法用盲抽校准、下一班转人工判读的状态
BLOCKED_STATES = (SQUEEZED, MISSING)

AUTO_DISPATCH = '照常派单'
MANUAL_REVIEW = '人工判读'

MIN_CALIBRATION_SAMPLES = 2


@dataclass(frozen=True, slots=True)
class DrawTicket:
    """进入盲抽候选池的当班单据（只含抽样允许查看的信息）。"""
    key: str
    cohort: str
    cost: int

    def __post_init__(self):
        if not self.key or not self.cohort:
            raise ValueError('盲抽单据缺少单号或作业区')
        if type(self.cost) is not int or self.cost < 1:
            raise ValueError('工位占用必须为正整数')


@dataclass(frozen=True, slots=True)
class ExtraTest:
    """工艺临时加测请求：占用工位，只能挤掉未开测的盲抽。"""
    key: str
    cohort: str
    cost: int

    def __post_init__(self):
        if not self.key or not self.cohort:
            raise ValueError('加测单据缺少单号或作业区')
        if type(self.cost) is not int or self.cost < 1:
            raise ValueError('加测工位占用必须为正整数')


@dataclass(frozen=True, slots=True)
class BlindDraw:
    """一张锁定的盲抽名单及其在本班的处置轨迹。"""
    key: str
    cohort: str
    cost: int
    state: str
    selected_round: int
    outcome: float | None = None
    result_day: int | None = None
    note: str = ''

    def __post_init__(self):
        if self.state not in DRAW_STATES:
            raise ValueError('未知盲抽状态')
        if self.state == COMPLETED and self.outcome is None:
            raise ValueError('已回实绩的盲抽必须带实绩值')


@dataclass(frozen=True, slots=True)
class CalibrationPoint:
    """一条进入校准的盲抽实绩与对应的树预测。"""
    key: str
    cohort: str
    estimate: float
    outcome: float

    @property
    def residual(self):
        return self.estimate - self.outcome


@dataclass(frozen=True, slots=True)
class ZoneCalibration:
    """单个作业区的盲抽校准结论（拟合窗回归树预测区间）。"""
    cohort: str
    disposition: str
    sample_size: int
    band: float | None
    lower_q: float | None
    upper_q: float | None
    points: tuple[CalibrationPoint, ...]
    reason: str
    late_outcomes: tuple[BlindDraw, ...] = ()

    @property
    def calibrated(self):
        return self.disposition == AUTO_DISPATCH


@dataclass(frozen=True, slots=True)
class ShiftPackage:
    """一次盲抽校准班次的完整签出包，可逐项审计、可重放。"""
    shift_id: str
    lock_day: int
    source_hash: str
    capacity: int
    draws: tuple[BlindDraw, ...]
    extras: tuple[ExtraTest, ...]
    zones: tuple[ZoneCalibration, ...]
    started_keys: frozenset = field(default_factory=frozenset)
    squeezed_keys: frozenset = field(default_factory=frozenset)

    def zone(self, cohort):
        for item in self.zones:
            if item.cohort == cohort:
                return item
        raise KeyError(cohort)

    @property
    def cohorts(self):
        return tuple(item.cohort for item in self.zones)


@dataclass(frozen=True, slots=True)
class StagedResult:
    """晚到实绩挂账记录，留给下一次校准。"""
    shift_id: str
    key: str
    cohort: str
    outcome: float
    result_day: int
    consumed: bool = False
