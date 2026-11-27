'use strict';
// 盲抽校准跨班签出：名单先锁、加测挤未开测、实绩按时回填、分区处置可查。
const byId = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 4});
const BASE = '/api/platebath/blind';

function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function badge(state) {
    const span = el('span', state, 'state');
    span.dataset.state = state;
    return span;
}

function table(headers, rows) {
    const t = el('table');
    const head = t.createTHead().insertRow();
    headers.forEach((h) => { const th = el('th', h); th.scope = 'col'; head.append(th); });
    const body = t.createTBody();
    rows.forEach((cells) => {
        const tr = body.insertRow();
        cells.forEach((cell) => {
            const td = tr.insertCell();
            if (cell instanceof Node) td.append(cell);
            else td.textContent = cell === null || cell === undefined ? '—' : fmt.format(cell);
        });
    });
    return t;
}

async function call(path, options) {
    const res = await fetch(BASE + path, options);
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || '请求失败');
    return data;
}

function renderZones(zones, target) {
    target.replaceChildren();
    if (!zones.length) { target.append(el('p', '暂无分区签出', 'empty')); return; }
    const rows = zones.map((z) => [
        z['作业区'], badge(z['下一班处置']), z['校准样本'],
        z['区间半宽μm'], z['残差下界'], z['残差上界'],
        (z['晚到挂账'] || []).join('、') || '—', z['校准依据'],
    ]);
    target.append(table(['作业区', '下一班处置', '校准样本', '区间半宽μm',
        '残差下界', '残差上界', '晚到挂账', '校准依据'], rows));
}

function renderDraws(draws, target) {
    target.replaceChildren();
    const rows = draws.map((d) => [
        d.key, d.cohort, badge(d.state), d.cost, d.outcome, d.result_day, d.note,
    ]);
    target.append(table(['单号', '作业区', '状态', '工位', '实绩μm', '实绩工日', '备注'], rows));
}

function renderLedger(data) {
    const wrap = byId('ledger-zones');
    wrap.replaceChildren();
    for (const shift of data['班次记录'] || []) {
        const card = el('details', undefined, 'blind-card');
        card.append(el('summary',
            `班次 ${shift['班次']} · 锁窗 ${shift['锁窗工日']} · 指纹 ${shift['名单指纹'].slice(0, 8)}`));
        const box = el('div', undefined, 'table-scroll');
        renderZones(shift['分区处置'], box);
        card.append(box);
        wrap.append(card);
    }
    const staged = data['晚到挂账'] || [];
    byId('staged').replaceChildren(staged.length
        ? table(['班次', '单号', '作业区', '实绩', '工日'],
            staged.map((s) => [s.shift_id, s.key, s.cohort, s.outcome, s.result_day]))
        : el('p', '没有晚到挂账', 'empty'));
}

async function refreshLedger() {
    try { renderLedger(await call('/shift')); }
    catch (err) { byId('blind-status').textContent = err.message; }
}

function parseJson(text, label) {
    if (!text.trim()) return [];
    try { return JSON.parse(text); }
    catch { throw new Error(`${label} 不是合法 JSON`); }
}

byId('blind-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const status = byId('blind-status');
    status.textContent = '正在签出…';
    try {
        const payload = {
            shift_id: byId('shift-id').value.trim(),
            capacity: byId('blind-capacity').valueAsNumber,
            lock_day: byId('lock-day').valueAsNumber,
            extras: parseJson(byId('extras').value, '工艺加测'),
            started_keys: parseJson(byId('started').value, '已开测名单'),
            readbacks: parseJson(byId('readbacks').value, '实绩回传'),
        };
        if (!payload.shift_id) throw new Error('必须填写班次号');
        const result = await call('/shift', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        status.textContent = `班次 ${result.shift_id} 已签出 · 挤掉 ${result.squeezed_keys.length} 张盲抽`;
        renderZones(result.zones, byId('zone-result'));
        renderDraws(result.draws, byId('draw-result'));
        refreshLedger();
    } catch (err) {
        status.textContent = err.message;
        status.dataset.warning = 'true';
    }
});

byId('query-zone').addEventListener('click', async () => {
    const cohort = byId('zone-name').value.trim();
    const target = byId('zone-history');
    if (!cohort) return;
    try {
        const data = await call(`/zones/${encodeURIComponent(cohort)}`);
        target.replaceChildren(table(['班次', '处置', '校准样本', '区间半宽μm', '残差下界', '残差上界', '晚到挂账', '校准依据'],
            data['原签记录'].map((h) => [h['班次'], badge(h['处置']), h['校准样本'],
                h['区间半宽μm'], h['残差下界'], h['残差上界'],
                (h['晚到挂账'] || []).join('、') || '—', h['校准依据']])));
    } catch (err) { target.replaceChildren(el('p', err.message, 'empty')); }
});

refreshLedger();
