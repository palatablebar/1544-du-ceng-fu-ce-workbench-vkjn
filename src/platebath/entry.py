import argparse
from functools import cache
from json import dumps
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, request, render_template
from flask.views import MethodView
from werkzeug.exceptions import BadRequest, UnsupportedMediaType, RequestEntityTooLarge

from .pipeline import DISPLAY, MODULES, execute, open_fixture, preview
from . import blind_app
from .blind_sampling.ledger import JsonBlindLedger
from dataclasses import asdict

app=Flask(__name__,static_folder='web/static',template_folder='web/templates')
app.config['MAX_CONTENT_LENGTH']=1500000
app.json.sort_keys=False


def limits(capacity=12,strategy='balanced'):
    if type(capacity)!=int or capacity not in range(1,61) or strategy not in ('balanced','focus'):
        raise ValueError('请检查额度和派单选项')
    return SimpleNamespace(capacity=capacity,strategy=strategy)


def public_plan(payload):
    if not isinstance(payload,dict):
        raise ValueError('须为 JSON 对象')
    legal={'records','as_of','capacity','strategy'} if 'records' in payload else {'capacity','strategy'}
    if payload.keys()-legal:
        raise ValueError('单据字段未登记')
    options=limits(payload.get('capacity',12),payload.get('strategy','balanced'))
    if 'records' not in payload:
        return preview(options.capacity,options.strategy)
    return execute(payload['records'],options.capacity,options.strategy,as_of=payload.get('as_of',96))


class WorkbenchView(MethodView):
    def get(self, stage=None):
        if stage is None:
            return preview()
        paths=[item[0] for item in MODULES]
        if stage not in paths:
            return {'code':'UNKNOWN_STAGE','message':'没有该环节'},404
        try:
            use=limits(int(request.args.get('capacity','12')),request.args.get('strategy','balanced'))
            dialog=preview(use.capacity,use.strategy)
            return {**dialog['sections'][paths.index(stage)],'run_id':dialog['run_id']}
        except ValueError as rejected:
            return {'code':'INVALID_BATCH','message':str(rejected)},422

    def post(self):
        try:
            return public_plan(request.get_json())
        except (BadRequest,UnsupportedMediaType):
            return {'code':'INVALID_JSON','message':'无法解析行业单据 JSON'},400
        except ValueError as rejected:
            return {'code':'INVALID_BATCH','message':str(rejected)},422


@app.get('/')
def home():
    return render_template('desk.html',modules=MODULES,display=DISPLAY)


@app.get('/blind')
def blind_desk():
    return render_template('blind.html')


@app.get('/health')
def health():
    return dict(service='platebath',status='ok')


@app.errorhandler(RequestEntityTooLarge)
def too_large(_):
    return {'code':'PAYLOAD_TOO_LARGE','message':'请分开上传多个班次'},413


handler=WorkbenchView.as_view('workbench')
app.add_url_rule('/api/platebath/overview',view_func=handler,methods=['GET'])
app.add_url_rule('/api/platebath/stages/<stage>',view_func=handler,methods=['GET'])
app.add_url_rule('/api/platebath/run',view_func=handler,methods=['POST'])


def _blind_payload(payload):
    if not isinstance(payload,dict):
        raise ValueError('须为 JSON 对象')
    legal={'records','as_of','shift_id','capacity','extras','started_keys',
           'readbacks','lock_day','ledger_path'}
    if payload.keys()-legal:
        raise ValueError('盲抽字段未登记')
    shift_id=payload.get('shift_id')
    if not isinstance(shift_id,str) or not shift_id:
        raise ValueError('必须提供班次号 shift_id')
    capacity=payload.get('capacity')
    if type(capacity) is not int or capacity not in range(0,61):
        raise ValueError('盲抽工位额度须为 0 至 60 的整数')
    extras=payload.get('extras',[])
    readbacks=payload.get('readbacks',[])
    started=payload.get('started_keys',[])
    if not isinstance(extras,list) or not isinstance(readbacks,list) or not isinstance(started,list):
        raise ValueError('加测、实绩、开测名单须为数组')
    for item in extras:
        if set(item)!={'key','cohort','cost'}:
            raise ValueError('加测项须含 key、cohort、cost')
    for item in readbacks:
        if not isinstance(item,(list,tuple)) or len(item)!=3:
            raise ValueError('实绩项须为 [key, outcome, result_day]')
    return payload


class BlindShiftView(MethodView):
    def post(self):
        try:
            payload=_blind_payload(request.get_json())
            if 'records' in payload:
                records=payload['records']
                as_of=payload.get('as_of',96)
            else:
                fixture=open_fixture()
                records=fixture['records']
                as_of=payload.get('as_of',fixture['as_of'])
            ledger_path=payload.get('ledger_path',blind_app.default_ledger_path())
            package,view,ledger=blind_app.blind_shift(
                records,as_of,shift_id=payload['shift_id'],capacity=payload['capacity'],
                extras=payload.get('extras',()),started_keys=payload.get('started_keys',()),
                readbacks=payload.get('readbacks',()),lock_day=payload.get('lock_day'),
                ledger_path=ledger_path)
            return {'shift_id':package.shift_id,'lock_day':package.lock_day,
                    'source_hash':package.source_hash,'capacity':package.capacity,
                    'zones':view,
                    'draws':[asdict(d) for d in package.draws],
                    'squeezed_keys':sorted(package.squeezed_keys),
                    'staged_late':[asdict(item) for item in ledger.staged_late()]}
        except (BadRequest,UnsupportedMediaType):
            return {'code':'INVALID_JSON','message':'无法解析盲抽请求 JSON'},400
        except (ValueError,KeyError) as rejected:
            return {'code':'INVALID_BLIND_SHIFT','message':str(rejected)},422

    def get(self):
        try:
            ledger_path=request.args.get('ledger_path',blind_app.default_ledger_path())
            return blind_app.ledger_overview(ledger_path)
        except OSError as rejected:
            return {'code':'LEDGER_UNREADABLE','message':str(rejected)},422


class BlindZoneView(MethodView):
    def get(self, cohort):
        try:
            ledger_path=request.args.get('ledger_path',blind_app.default_ledger_path())
            ledger=JsonBlindLedger(ledger_path)
            history=[{'班次':shift_id,
                      '处置':zone.disposition,
                      '校准样本':zone.sample_size,
                      '区间半宽μm':zone.band,
                      '残差下界':zone.lower_q,'残差上界':zone.upper_q,
                      '校准依据':zone.reason,
                      '晚到挂账':[d.key for d in zone.late_outcomes]}
                     for shift_id,zone in ledger.zone_history(cohort)]
            if not history:
                return {'code':'UNKNOWN_ZONE','message':'该作业区暂无盲抽校准记录'},404
            return {'作业区':cohort,'原签记录':history}
        except OSError as rejected:
            return {'code':'LEDGER_UNREADABLE','message':str(rejected)},422


blind_handler=BlindShiftView.as_view('blind_shift')
app.add_url_rule('/api/platebath/blind/shift',view_func=blind_handler,methods=['GET','POST'])
app.add_url_rule('/api/platebath/blind/zones/<cohort>',
                 view_func=BlindZoneView.as_view('blind_zone'),methods=['GET'])


def cli_evaluate(options):
    request_data={'capacity':options.capacity,'strategy':options.strategy}
    if options.input:
        request_data.update(open_fixture(options.input))
    return dumps(public_plan(request_data),ensure_ascii=False,indent=2,allow_nan=False)+'\n'


def _load_blind_request(options):
    if options.input:
        document=open_fixture(options.input)
        records=document['records']
        as_of=document['as_of']
    else:
        fixture=open_fixture()
        records=fixture['records']
        as_of=fixture['as_of']
    import json as _json
    extras=_json.loads(Path(options.extras).read_text(encoding='utf-8')) if options.extras else ()
    started=_json.loads(Path(options.started).read_text(encoding='utf-8')) if options.started else ()
    readbacks=_json.loads(Path(options.readbacks).read_text(encoding='utf-8')) if options.readbacks else ()
    return records,as_of,extras,started,readbacks


def cli_blind(options):
    records,as_of,extras,started,readbacks=_load_blind_request(options)
    package,view,ledger=blind_app.blind_shift(
        records,as_of,shift_id=options.shift_id,capacity=options.capacity,
        extras=extras,started_keys=started,readbacks=readbacks,
        lock_day=options.lock_day,ledger_path=options.ledger)
    payload={'shift_id':package.shift_id,'lock_day':package.lock_day,
             'source_hash':package.source_hash,'capacity':package.capacity,
             'zones':view,'draws':[asdict(d) for d in package.draws],
             'squeezed_keys':sorted(package.squeezed_keys),
             'staged_late':[asdict(item) for item in ledger.staged_late()]}
    return dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)+'\n'


def cli_blind_ledger(options):
    return dumps(blind_app.ledger_overview(options.ledger),ensure_ascii=False,
                 indent=2,allow_nan=False)+'\n'


def main():
    parser=argparse.ArgumentParser(description=DISPLAY['title'])
    parser.add_argument('command',choices=('evaluate','serve','blind-run','blind-ledger'))
    parser.add_argument('--port',type=int,default=8000)
    parser.add_argument('--capacity',type=int,default=12)
    parser.add_argument('--strategy',default='balanced')
    parser.add_argument('--input',type=Path)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--shift-id',dest='shift_id')
    parser.add_argument('--lock-day',dest='lock_day',type=int)
    parser.add_argument('--extras',type=Path,help='工艺加测 JSON 文件')
    parser.add_argument('--started',type=Path,help='已开测盲抽单号 JSON 数组文件')
    parser.add_argument('--readbacks',type=Path,help='盲抽实绩 JSON 数组文件')
    parser.add_argument('--ledger',type=Path,default=blind_app.default_ledger_path(),
                        help='盲抽签出台账路径')
    options=parser.parse_args()
    if options.command=='serve':
        from waitress import serve
        preview()
        serve(app,host='0.0.0.0',port=options.port,threads=4)
        return
    if options.command=='blind-ledger':
        rendered=cli_blind_ledger(options)
        _emit(options,rendered)
        return
    if options.command=='blind-run':
        if not options.shift_id:
            parser.error('blind-run 必须提供 --shift-id')
        rendered=cli_blind(options)
        _emit(options,rendered)
        return
    try:
        rendered=cli_evaluate(options)
        _emit(options,rendered)
    except (ValueError,OSError) as rejected:
        parser.error(str(rejected))


def _emit(options,rendered):
    if options.output:
        options.output.write_text(rendered,encoding='utf-8')
    else:
        print(rendered,end='')


if __name__=='__main__':
    main()
