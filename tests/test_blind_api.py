"""盲抽校准 HTTP 集成测试：复用真实拟合窗回归树与样例单据。"""
import pytest

from platebath.entry import app
from platebath.pipeline import open_fixture
from platebath.blind_app import DrawTicket, _build_dossier, _eligible_live_keys
from platebath.blind_sampling.sampling import lock_blind_draws
from platebath.solution_mix import service as monitor_service
from platebath.retest_bench import service as dispatch_service

ROUTE = '/api/platebath/blind'


@pytest.fixture()
def ledger_path(tmp_path):
    return str(tmp_path / 'blind_ledger.json')


@pytest.fixture()
def client():
    return app.test_client()


@pytest.fixture()
def locked_pool():
    """按 SH-1 盐值预算锁定名单，使请求与应用内抽样一致。"""
    fixture = open_fixture()
    accepted, windows, prepared, forecaster, stamp, live = _build_dossier(
        fixture['records'], fixture['as_of'])
    baseline = monitor_service.fit_baseline(prepared.train, stamp.fingerprint)
    drift = monitor_service.scan_current(baseline, prepared.live, stamp.fingerprint)
    eligible = set(_eligible_live_keys(live, drift.domain))
    pool = []
    for assessment in live:
        if assessment.raw.key in eligible:
            data = dispatch_service.measures(assessment.raw.input_values)
            pool.append(DrawTicket(assessment.raw.key, assessment.raw.cohort,
                                   dispatch_service.expected_load(data)))
    draws, _ = lock_blind_draws(pool, 12, shift_salt='SH-1')
    return draws


def _full_payload(draws, ledger_path, *, shift_id='SH-1'):
    locked = [d.key for d in draws]
    cohort_of = {d.key: d.cohort for d in draws}
    started = [locked[0]]
    readbacks = [[key, 2.0 + 0.03 * i, 95] for i, key in enumerate(locked)]
    readbacks[1] = [locked[1], 2.5, 99]  # 晚到
    missing = next(k for k in locked
                   if cohort_of[k] == '吊镀线' and k not in started and k != locked[1])
    readbacks = [item for item in readbacks if item[0] != missing]  # 缺实绩
    return {'shift_id': shift_id, 'capacity': 12,
            'extras': [{'key': 'PX-1', 'cohort': '补镀线', 'cost': 2}],
            'started_keys': started, 'readbacks': readbacks,
            'lock_day': 96, 'ledger_path': ledger_path}, missing, locked[1]


def test_blind_shift_full_lifecycle(client, ledger_path, locked_pool):
    payload, missing_key, late_key = _full_payload(locked_pool, ledger_path)
    response = client.post(ROUTE + '/shift', json=payload)
    assert response.status_code == 200
    result = response.get_json()
    states = {d['key']: d['state'] for d in result['draws']}

    # 已开测照做、未开测可挤、晚到挂账、缺实绩留痕
    assert states[payload['started_keys'][0]] == '实绩已回'
    assert states[late_key] == '晚到实绩'
    assert states[missing_key] == '缺实绩'
    assert result['squeezed_keys'], '工艺加测应挤掉未开测盲抽'
    assert set(result['squeezed_keys']).isdisjoint(payload['started_keys'])

    zones = {z['作业区']: z for z in result['zones']}
    # 补镀线被挤掉、吊镀线缺实绩 → 人工判读；滚镀线实绩齐全 → 照常派单
    assert zones['补镀线']['下一班处置'] == '人工判读'
    assert zones['吊镀线']['下一班处置'] == '人工判读'
    assert zones['滚镀线']['下一班处置'] == '照常派单'
    assert zones['滚镀线']['区间半宽μm'] is not None
    assert [item['key'] for item in result['staged_late']] == [late_key]

    # 重跑同班次不重复占位，返回相同名单指纹
    rerun = client.post(ROUTE + '/shift', json=payload).get_json()
    assert rerun['source_hash'] == result['source_hash']


def test_ledger_overview_and_zone_history(client, ledger_path, locked_pool):
    payload, _, _ = _full_payload(locked_pool, ledger_path)
    client.post(ROUTE + '/shift', json=payload)
    overview = client.get(ROUTE + f'/shift?ledger_path={ledger_path}').get_json()
    assert [s['班次'] for s in overview['班次记录']] == ['SH-1']
    assert overview['晚到挂账'] and overview['晚到挂账'][0]['consumed'] is False

    history = client.get(ROUTE + f'/zones/补镀线?ledger_path={ledger_path}')
    assert history.status_code == 200
    record = history.get_json()['原签记录'][0]
    assert record['处置'] == '人工判读' and record['校准依据']


def test_blind_validation_errors(client, ledger_path):
    bad_capacity = client.post(ROUTE + '/shift',
                               json={'shift_id': 'x', 'capacity': 99,
                                     'ledger_path': ledger_path})
    assert bad_capacity.status_code == 422
    missing_id = client.post(ROUTE + '/shift',
                             json={'capacity': 3, 'ledger_path': ledger_path})
    assert missing_id.status_code == 422
    bad_extra = client.post(ROUTE + '/shift',
                            json={'shift_id': 'z', 'capacity': 1,
                                  'extras': [{'bad': 1}], 'ledger_path': ledger_path})
    assert bad_extra.status_code == 422
    unknown = client.get(ROUTE + f'/zones/火星区?ledger_path={ledger_path}')
    assert unknown.status_code == 404


def test_blind_page_and_assets_served(client):
    page = client.get('/blind')
    assert page.status_code == 200 and '盲抽' in page.get_data(as_text=True)
    assert client.get('/static/blind.js').status_code == 200
    assert 'href="/blind"' in client.get('/').get_data(as_text=True)


def test_started_draw_is_protected_through_api(client, ledger_path, locked_pool):
    # 把全部锁定单都标为已开测，加测无未开测盲抽可挤 → 422
    locked = [d.key for d in locked_pool]
    payload = {'shift_id': 'SH-1', 'capacity': 12,
               'extras': [{'key': 'PX-9', 'cohort': '补镀线', 'cost': 4}],
               'started_keys': locked, 'readbacks': [],
               'lock_day': 96, 'ledger_path': ledger_path}
    response = client.post(ROUTE + '/shift', json=payload)
    assert response.status_code == 422
    assert '不可挤掉' in response.get_json()['message']
