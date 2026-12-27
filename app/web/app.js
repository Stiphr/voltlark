'use strict';
const $ = s => document.querySelector(s), main = $('#main');
const NS = 'http://www.w3.org/2000/svg';
const SVG = new Set(['svg', 'path', 'line', 'rect', 'text', 'circle', 'g']);
function h(tag, attrs, ...kids) {
  const e = SVG.has(tag) ? document.createElementNS(NS, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'value' || k === 'checked' || k === 'disabled') e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(3)) if (c != null && c !== false) e.append(c);
  return e;
}
// Like replaceChildren, but skips empty parts
const fill = (el, ...kids) => el.replaceChildren(...kids.flat(3).filter(k => k != null && k !== false));
async function api(path, body) {
  let r;
  try {
    r = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Voltlark': '1' }, body: JSON.stringify(body) } : { headers: { 'X-Voltlark': '1' } });
  } catch { throw new Error("Can't reach the server. Check that the container is running."); }
  const j = await r.json().catch(() => ({ error: 'The server sent an unexpected answer.' }));
  if (!r.ok) throw new Error(j.error || 'Something went wrong.');
  return j;
}
let toastT;
function toast(msg, bad) {
  const t = $('#toast');
  t.textContent = msg; t.className = 'show' + (bad ? ' err' : '');
  clearTimeout(toastT); toastT = setTimeout(() => { t.className = ''; }, bad ? 6000 : 3000);
}
const act = fn => async ev => {
  const b = ev.currentTarget; b.disabled = true;
  try { await fn(ev); } catch (e) { toast(e.message, true); } finally { b.disabled = false; }
};

// ---------- wording
const DAY = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const KIND = { cut: 'Power cut', switch: 'Short switch to battery', high: 'High voltage', low: 'Low voltage', jumps: 'Many jumps', load: 'High UPS load', lost: 'UPS not answering', off: 'No readings' };
const volts = x => x == null ? '–' : Math.round(x) + ' V';
const pct = (a, b) => b ? Math.round(100 * a / b) + '%' : '–';
const D = ts => new Date(ts * 1000);
const time = ts => D(ts).toLocaleTimeString('en-GB', { hour: 'numeric', minute: '2-digit', hour12: true });
const date = ts => D(ts).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' }).replace(',', '');
const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const clock = hm => { const [a, b] = hm.split(':').map(Number); return `${a % 12 || 12}${b ? ':' + String(b).padStart(2, '0') : ''} ${a < 12 ? 'am' : 'pm'}`; };
function span(s) {
  if (s == null) return 'Still going';
  s = Math.round(s);
  if (s < 60) return s + ' s';
  if (s < 3600) return Math.floor(s / 60) + ' min' + (s < 600 && s % 60 ? ` ${s % 60} s` : '');
  return `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
}
const length = e => e.shutdown ? 'At least ' + span(e.seconds) : e.approx ? 'About ' + span(e.seconds) : span(e.seconds);
const when = e => e.span ? `${date(e.start)}, ${time(e.start)} to ${time(e.start + e.span)}` : `${date(e.start)}, ${e.approx ? 'about ' : ''}${time(e.start)}`;
function detail(e) {
  if (e.note) return e.note;
  const a = [];
  if (e.kind === 'off' && e.during_cut) a.push('Began during a power cut');
  if (e.peak != null) a.push(e.kind === 'load' ? `Reached ${Math.round(e.peak)}%` : `${e.kind === 'low' ? 'Lowest' : 'Highest'} ${Math.round(e.peak)} V`);
  if (e.count) a.push(`${e.count} in an hour`);
  if (e.min_charge != null) a.push(`Battery down to ${Math.round(e.min_charge)}%`);
  if (e.shutdown) a.push('Server shut down');
  if (e.watch) a.push(`Watch: ${e.watch}`);
  return a.join(', ');
}
const daysText = d => d.length === 7 ? 'Every day' : String(d) === '0,1,2,3,4' ? 'Monday to Friday' : String(d) === '0,1,2,3,4,5' ? 'Monday to Saturday' : String(d) === '5,6' ? 'Weekends' : d.map(i => DAY[i]).join(', ');

// ---------- charts
const tip = $('#tip');
function showTip(x, y, lines) {
  fill(tip, ...lines.map((l, i) => h('div', {}, i ? l : h('b', {}, l))));
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - r.width - 8)) + 'px';
  tip.style.top = Math.max(8, y - r.height - 12) + 'px';
}
const hideTip = () => { tip.hidden = true; };
const key = cuts => h('div', { class: 'key' }, h('span', { class: 'k-avg' }, h('b'), 'Average'), h('span', { class: 'k-band' }, h('b'), 'Lowest to highest'), h('span', { class: 'k-lim' }, h('b'), 'Your limits'), cuts && h('span', { class: 'k-cut' }, h('b'), 'Power cut'));

function frame(box, height) {
  const W = Math.max(300, box.clientWidth || 700), L = 34, R = 46, T = 10, B = 24;
  return { W, H: height, L, R, T, B, x1: W - R, y1: height - B, svg: h('svg', { viewBox: `0 0 ${W} ${height}`, role: 'img' }) };
}
function yAxis(f, lo, hi, unit) {
  const Y = v => f.T + (hi - v) / (hi - lo) * (f.y1 - f.T), step = hi - lo > 60 ? 20 : hi - lo > 30 ? 10 : 5;
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) f.svg.append(h('line', { x1: f.L, x2: f.x1, y1: Y(v), y2: Y(v), stroke: '#262626' }), h('text', { x: f.L - 8, y: Y(v) + 4, 'text-anchor': 'end' }, v + (unit || '')));
  return Y;
}
function limits(f, Y, high, low) {
  for (const v of [high, low]) f.svg.append(h('line', { x1: f.L, x2: f.x1, y1: Y(v), y2: Y(v), stroke: '#8a8a8a', 'stroke-dasharray': '4 4' }), h('text', { x: f.x1 + 6, y: Y(v) + 4 }, v + ' V'));
}
function timeTicks(f, X, t0, t1) {
  const hrs = (t1 - t0) / 3600, narrow = f.W < 560, d = D(t0);
  if (hrs <= 50) {
    const step = hrs <= 4 ? .5 : hrs <= 26 ? (narrow ? 6 : 3) : 6;
    d.setMinutes(0, 0, 0); if (step >= 1) d.setHours(Math.floor(d.getHours() / step) * step);
    for (let t = d / 1000; t <= t1; t += step * 3600) if (t >= t0 && X(t) > f.L + 14 && X(t) < f.x1 - 10) f.svg.append(h('text', { x: X(t), y: f.H - 6, 'text-anchor': 'middle' }, D(t).getMinutes() ? time(t) : clock(D(t).getHours() + ':00')));
  } else {
    d.setHours(0, 0, 0, 0);
    const n = hrs / 24, step = Math.ceil(n / (narrow ? 5 : 9));
    for (let i = 0; i <= n + 1; i += step) { const a = new Date(d); a.setDate(a.getDate() + i); const t = a / 1000 + 43200; if (t > t0 && t < t1 && X(t) < f.x1 - 10) f.svg.append(h('text', { x: X(t), y: f.H - 6, 'text-anchor': 'middle' }, n <= 10 ? `${DAY[(a.getDay() + 6) % 7]} ${a.getDate()}` : a.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }))); }
  }
}
// points: [ts, low, average, high]
function rangeChart(box, o) {
  const f = frame(box, 270), pts = o.points.filter(p => p[1] != null && p[2] != null);
  if (!pts.length) { fill(box, h('p', { class: 'empty' }, 'No readings for this time yet.')); return; }
  const lo = Math.floor(Math.min(o.low, ...pts.map(p => p[1])) / 10) * 10, hi = Math.ceil(Math.max(o.high, ...pts.map(p => p[3])) / 10) * 10;
  const X = t => f.L + (t - o.t0) / (o.t1 - o.t0) * (f.x1 - f.L), Y = yAxis(f, lo, hi), half = o.bucket / 2;
  const runs = []; let prev = null;
  for (const p of pts) { if (prev == null || p[0] - prev > o.bucket * 2.6) runs.push([]); runs[runs.length - 1].push(p); prev = p[0]; }
  const xy = (p, i) => `${Math.min(f.x1, X(p[0] + half)).toFixed(1)} ${Y(p[i]).toFixed(1)}`;
  for (const r of runs) f.svg.append(h('path', { d: 'M' + r.map(p => xy(p, 3)).join('L') + 'L' + r.slice().reverse().map(p => xy(p, 1)).join('L') + 'Z', fill: '#1d3f66', stroke: '#1d3f66', 'stroke-width': 1 }));
  for (const r of runs) f.svg.append(h('path', { d: 'M' + r.map(p => xy(p, 2)).join('L'), fill: 'none', stroke: '#338ced', 'stroke-width': 1.8, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  limits(f, Y, o.high, o.low);
  for (const e of o.events || []) if (e.kind === 'cut' && e.start >= o.t0) f.svg.append(h('rect', { x: X(e.start), y: f.T, width: Math.max(2, X(e.start + (e.seconds || 0)) - X(e.start)), height: f.y1 - f.T, fill: '#dc3c3d', opacity: .75 }));
  f.svg.append(h('line', { x1: f.L, x2: f.x1, y1: f.y1, y2: f.y1, stroke: '#3a3a3a' }));
  timeTicks(f, X, o.t0, o.t1);
  const cur = h('line', { y1: f.T, y2: f.y1, stroke: '#777', visibility: 'hidden' }), dot = h('circle', { r: 4.5, fill: '#338ced', stroke: '#191919', 'stroke-width': 2, visibility: 'hidden' });
  f.svg.append(cur, dot);
  f.svg.setAttribute('aria-label', `Voltage chart. Lowest ${Math.min(...pts.map(p => p[1]))} volts, highest ${Math.max(...pts.map(p => p[3]))} volts.`);
  const off = () => { hideTip(); cur.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden'); };
  f.svg.addEventListener('pointermove', ev => {
    const b = f.svg.getBoundingClientRect(), x = (ev.clientX - b.left) * f.W / b.width, t = o.t0 + (x - f.L) / (f.x1 - f.L) * (o.t1 - o.t0) - half;
    let a = 0, z = pts.length - 1; while (a < z) { const m = (a + z) >> 1; if (pts[m][0] < t) a = m + 1; else z = m; }
    const p = a && Math.abs(pts[a - 1][0] - t) < Math.abs(pts[a][0] - t) ? pts[a - 1] : pts[a], px = Math.min(f.x1, X(p[0] + half));
    if (x < f.L - 6 || x > f.x1 + 6) return off();
    for (const k of ['x1', 'x2']) cur.setAttribute(k, px);
    dot.setAttribute('cx', px); dot.setAttribute('cy', Y(p[2])); cur.setAttribute('visibility', 'visible'); dot.setAttribute('visibility', 'visible');
    const cut = (o.events || []).find(e => e.kind === 'cut' && e.start < p[0] + o.bucket && e.start + (e.seconds || 0) >= p[0]);
    showTip(ev.clientX, ev.clientY, [volts(p[2]) + ' average', `${volts(p[1])} to ${volts(p[3])}`, `${date(p[0])}, ${time(p[0])}` + (o.bucket >= 3600 ? ` to ${time(p[0] + o.bucket)}` : ''), cut && `Power cut, ${length(cut).toLowerCase()}`].filter(Boolean));
  });
  f.svg.addEventListener('pointerleave', off);
  fill(box, f.svg);
}
function dayChart(box, r) {
  const f = frame(box, 270), ds = r.days, n = Math.max(1, Math.round((r.end - r.start) / 86400)), good = ds.filter(d => d.lo != null);
  if (!good.length) { fill(box, h('p', { class: 'empty' }, 'No readings for this time.')); return; }
  const lo = Math.floor(Math.min(r.low, ...good.map(d => d.lo)) / 10) * 10, hi = Math.ceil(Math.max(r.high, ...good.map(d => d.hi)) / 10) * 10, Y = yAxis(f, lo, hi);
  const w = (f.x1 - f.L) / n, bw = Math.min(16, w * .66);
  limits(f, Y, r.high, r.low);
  ds.forEach((d, i) => {
    const x = f.L + w * (i + .5), t = new Date(d.date + 'T12:00') / 1000, hit = h('rect', { x: f.L + w * i, y: f.T, width: w, height: f.y1 - f.T, fill: 'transparent' });
    if (d.lo != null) f.svg.append(h('rect', { x: x - bw / 2, y: Y(d.hi), width: bw, height: Math.max(2, Y(d.lo) - Y(d.hi)), rx: Math.min(4, bw / 2), fill: '#2a5a92' }), h('rect', { x: x - bw / 2, y: Y(d.avg) - 1.25, width: bw, height: 2.5, fill: '#9dc8f7' }));
    if (d.cuts) f.svg.append(h('path', { d: `M${x - 4} 0h8l-4 7z`, fill: '#dc3c3d' }));
    hit.addEventListener('pointermove', ev => { hit.setAttribute('fill', '#ffffff0c'); showTip(ev.clientX, ev.clientY, [date(t), d.lo == null ? 'No readings' : `${volts(d.avg)} average`, d.lo != null && `${volts(d.lo)} to ${volts(d.hi)}`, d.lo != null && `Over ${r.high} V in ${d.high_hours} of ${d.hours} hours`, d.cuts && `${d.cuts} power cut${d.cuts > 1 ? 's' : ''}`].filter(Boolean)); });
    hit.addEventListener('pointerleave', () => { hit.setAttribute('fill', 'transparent'); hideTip(); });
    f.svg.append(hit);
    const step = Math.ceil(n / (f.W < 560 ? 5 : 9));
    if (i % step === 0) f.svg.append(h('text', { x, y: f.H - 6, 'text-anchor': 'middle' }, new Date(t * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })));
  });
  f.svg.append(h('line', { x1: f.L, x2: f.x1, y1: f.y1, y2: f.y1, stroke: '#3a3a3a' }));
  f.svg.setAttribute('aria-label', 'Lowest, average and highest voltage each day');
  fill(box, f.svg);
}
function hourChart(box, tod, field, unit, label) {
  const f = frame(box, 180), top = Math.max(unit === '%' ? 10 : 2, ...tod.map(t => t[field] || 0)), hi = unit === '%' ? Math.ceil(top / 10) * 10 : Math.ceil(top / 2) * 2;
  const Y = v => f.T + (hi - v) / hi * (f.y1 - f.T), x1 = f.W - 4, w = (x1 - f.L) / 24;
  for (const v of [0, hi / 2, hi]) f.svg.append(h('line', { x1: f.L, x2: x1, y1: Y(v), y2: Y(v), stroke: v ? '#262626' : '#3a3a3a' }), h('text', { x: f.L - 6, y: Y(v) + 4, 'text-anchor': 'end' }, v + unit));
  tod.forEach((t, i) => {
    const v = t[field] || 0, x = f.L + w * i, y = Y(v), r = Math.min(4, f.y1 - y), b = w * .64, hit = h('rect', { x, y: f.T, width: w, height: f.y1 - f.T, fill: 'transparent' });
    if (v) f.svg.append(h('path', { d: `M${x + w * .18} ${f.y1}V${y + r}q0 ${-r} ${r} ${-r}h${b - 2 * r}q${r} 0 ${r} ${r}V${f.y1}z`, fill: '#338ced' }));
    if (i % (f.W < 560 ? 6 : 3) === 0) f.svg.append(h('text', { x: x + w / 2, y: f.H - 6, 'text-anchor': 'middle' }, clock(i + ':00')));
    hit.addEventListener('pointermove', ev => showTip(ev.clientX, ev.clientY, [t[field] == null ? 'No readings' : (unit === '%' ? Math.round(v) + '%' : v.toFixed(1)) + ' ' + label, `${clock(i + ':00')} to ${clock((i + 1) % 24 + ':00')}`]));
    hit.addEventListener('pointerleave', hideTip);
    f.svg.append(hit);
  });
  f.svg.setAttribute('aria-label', label + ' by hour of the day');
  fill(box, f.svg);
}
const fig = (name, value, sub) => h('div', {}, h('dt', {}, name.replace(/ V\b/g, '\u00a0V')), h('dd', {}, value, sub && h('small', {}, sub)));
const seg = (opts, cur, pick) => { const s = h('div', { class: 'seg' }); for (const [k, n] of opts) s.append(h('button', { type: 'button', 'aria-pressed': String(k === cur), onclick: ev => { for (const b of s.children) b.setAttribute('aria-pressed', String(b === ev.currentTarget)); pick(k); } }, n)); return s; };
function eventTable(list, none) {
  if (!list.length) return h('p', { class: 'empty' }, none);
  return h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, h('tr', {}, ['What', 'When', 'How long', 'Details'].map(t => h('th', {}, t)))), h('tbody', {}, list.map(e => h('tr', {}, h('td', {}, h('span', { class: 'dot ' + e.kind }), KIND[e.kind] || e.kind), h('td', {}, when(e)), h('td', {}, length(e)), h('td', { class: 'wrap soft' }, detail(e)))))));
}

// ---------- pages
let timers = [], redraw = null, visit = 0;
const every = (s, fn) => timers.push(setInterval(() => { if (!document.hidden) fn(); }, s * 1000));
const pages = {};

pages.live = async mine => {
  let hours = 24;
  const top = h('section', { class: 'card now' }), chart = h('div', { class: 'chart' }), ev = h('div'), warn = h('div');
  fill(main, h('h1', {}, 'Live'), warn, top,
    h('section', { class: 'card' }, h('div', { class: 'row between' }, h('h2', {}, 'Voltage'), seg([[3, '3 hours'], [24, '24 hours'], [168, '7 days'], [720, '30 days']], 24, k => { hours = k; draw().catch(e => toast(e.message, true)); })), chart, key(true)),
    h('section', { class: 'card' }, h('div', { class: 'row between' }, h('h2', {}, 'Latest events'), h('a', { class: 'btn', href: '#events' }, 'See all')), ev));
  let data, lim = { high: 253, low: 207 };
  const paint = () => data && rangeChart(chart, { points: data.points, bucket: data.bucket, t0: data.from, t1: data.to, events: data.events, ...lim });
  const draw = async () => { const want = hours, d = await api('/api/series?hours=' + want); if (want === hours && mine()) { data = d; paint(); } };
  const tick = async () => {
    const n = await api('/api/now'); if (!mine()) return;
    lim = { high: n.high, low: n.low };
    const r = n.reading, t = n.today, v = r && r.v;
    const st = !r ? ['', '…', 'Waiting for the first reading'] : !n.ok ? ['warn', '!', 'The UPS is not answering'] : n.on_battery ? ['bad', '!', v != null && v < 50 ? 'Power cut, running on battery' : 'Running on battery'] : v > n.high ? ['warn', '!', `Too high, over ${n.high} V`] : v < n.low ? ['warn', '!', `Too low, under ${n.low} V`] : ['good', '✓', 'Normal'];
    fill(warn, n.watching.length > 0 && h('p', { class: 'small soft' }, 'Watching now: ' + n.watching.join(', ')),
      n.offset !== -new Date().getTimezoneOffset() && h('p', { class: 'note small soft' }, 'The server and this device use different time zones. Days, schedules and reports follow the server. Set TZ in the container settings if that is wrong.'));
    fill(top, 
      h('div', {}, h('div', { class: 'big' }, r && n.ok && v != null ? String(Math.round(v)) : '–', h('span', {}, 'V')), h('div', { class: 'state ' + st[0] }, h('i', { 'aria-hidden': 'true' }, st[1]), st[2])),
      h('dl', { class: 'figs' },
        fig('Today', t.lo == null ? '–' : `${Math.round(t.lo)} to ${Math.round(t.hi)} V`, t.avg && `${volts(t.avg)} average`),
        fig(`Over ${n.high} V today`, span(t.high_min * 60), t.minutes ? `${pct(t.high_min, t.minutes)} of the time` : null),
        fig('Jumps, past hour', n.jumps == null ? '–' : String(n.jumps)),
        fig('Battery', r && r.charge != null ? Math.round(r.charge) + '%' : '–', r && r.runtime ? `UPS estimates ${span(r.runtime)}` : null),
        fig('UPS load', r && r.load != null ? `About ${Math.round(r.load * n.watts / 100)} W` : '–', r && r.load != null ? `${Math.round(r.load)}% of its maximum` : null),
        fig('Last power cut', n.last_cut ? date(n.last_cut.start) : 'None yet', n.last_cut ? `${time(n.last_cut.start)}, ${length(n.last_cut).toLowerCase()}` : null)));
  };
  const evs = async () => { const l = await api('/api/events'); if (mine()) fill(ev, eventTable(l.slice(0, 6), 'Nothing has happened yet.')); };
  redraw = paint;
  await tick(); await Promise.all([draw(), evs()]);
  const quiet = f => () => f().catch(() => {});
  every(5, quiet(tick)); every(60, quiet(draw)); every(60, quiet(evs));
};

const rep = { kind: 'week', date: iso(new Date()), from: iso(new Date(Date.now() - 29 * 864e5)), to: iso(new Date()) };
pages.reports = async mine => {
  const body = h('div'), bar = h('div', { class: 'row' }), out = h('div', { class: 'row' });
  const query = () => rep.kind === 'custom' ? `kind=custom&from=${rep.from}&to=${rep.to}` : `kind=${rep.kind}&date=${rep.date}`;
  const move = n => { const d = new Date(rep.date + 'T12:00'); if (rep.kind === 'week') d.setDate(d.getDate() + 7 * n); else { d.setDate(1); d.setMonth(d.getMonth() + (rep.kind === 'month' ? 1 : 3) * n); } rep.date = iso(d); load(); };
  const title = h('strong'), next = h('button', { type: 'button', 'aria-label': 'Next period', onclick: () => move(1) }, '›');
  const from = h('input', { type: 'date', value: rep.from, 'aria-label': 'First day', onchange: e => { rep.from = e.target.value; load(); } }), to = h('input', { type: 'date', value: rep.to, 'aria-label': 'Last day', onchange: e => { rep.to = e.target.value; load(); } });
  const csv = h('select', { 'aria-label': 'What to put in the CSV' }, [['daily', 'One row a day'], ['hourly', 'One row an hour'], ['minute', 'One row a minute'], ['events', 'Events']].map(([k, n]) => h('option', { value: k }, n)));
  const save = path => { const a = h('a', { href: path, download: '' }); document.body.append(a); a.click(); a.remove(); };
  const sendB = h('button', { type: 'button', onclick: act(async () => { await api('/api/send', { kind: rep.kind, date: rep.date, csv: false }); toast('The report is on its way to Discord.'); }) }, 'Send to Discord');
  out.append(h('button', { class: 'main', type: 'button', onclick: () => save('/api/report.pdf?' + query()) }, 'Export PDF'), h('button', { type: 'button', onclick: () => save(`/api/report.csv?${query()}&data=${csv.value}`) }, 'Export CSV'), csv, sendB);
  fill(main, h('div', { class: 'row between' }, h('h1', {}, 'Reports'), seg([['week', 'Week'], ['month', 'Month'], ['quarter', 'Quarter'], ['custom', 'Custom']], rep.kind, k => { rep.kind = k; load(); })), h('section', { class: 'card row between' }, bar, out), body);
  let seq = 0;
  async function load() {
    const my = ++seq, custom = rep.kind === 'custom';
    fill(bar, ...(custom ? [from, 'to', to] : [h('button', { type: 'button', 'aria-label': 'Previous period', onclick: () => move(-1) }, '‹'), title, next]));
    sendB.hidden = custom;
    body.style.opacity = '.5';
    let r;
    try { r = await api('/api/report?' + query()); } catch (e) { if (my === seq) { body.style.opacity = ''; fill(body, h('p', { class: 'empty' }, e.message)); } return; }
    if (my !== seq || !mine()) return;
    body.style.opacity = '';
    title.textContent = r.name; next.disabled = r.partial;
    if (!r.hours) { redraw = null; fill(body, h('section', { class: 'card' }, h('p', { class: 'empty' }, 'There are no voltage readings for this period.'))); return; }
    const untracked = s => r.cuts_since && s < r.cuts_since - 3600, p = r.prev;
    const c1 = h('div', { class: 'chart' }), c2 = h('div', { class: 'chart' }), c3 = h('div', { class: 'chart' }), hourly = r.hourly.length > 0, detailed = r.minutes >= 1440;
    const vs = (a, b) => p && p.hours ? `${b} the ${r.kind} before` : null;
    fill(body, 
      h('section', { class: 'card' }, h('dl', { class: 'figs' },
        fig('Average', volts(r.avg), vs(0, volts(p && p.avg))), fig('Highest', volts(r.hi), date(r.hi_ts)), fig('Lowest', volts(r.lo), r.lo_ts && date(r.lo_ts)),
        fig(`Hours reaching over ${r.high} V`, pct(r.high_hours, r.hours), vs(0, p && pct(p.high_hours, p.hours))),
        fig('Power cuts', String(r.cuts), r.cuts ? `${r.cut_min ? 'at least ' : ''}${span(r.cut_seconds)} in total` : null),
        r.kwh != null && fig('UPS energy', `${r.kwh.toFixed(1)} kWh`, 'estimated from the load')),
        (r.hours < .95 * r.total_hours || untracked(r.start)) && h('p', { class: 'note small soft' }, [r.hours < .95 * r.total_hours && `Readings are missing for ${r.total_hours - r.hours} of ${r.total_hours} hours. `, untracked(r.start) && `Power cuts were only recorded from ${date(r.cuts_since)} ${D(r.cuts_since).getFullYear()}.`])),
      h('section', { class: 'card' }, h('h2', {}, hourly ? 'Hour by hour' : 'Day by day'), c1, key(r.cuts > 0)),
      detailed && h('div', { class: 'grid2' }, h('section', { class: 'card' }, h('h2', {}, `Time over ${r.high} V`), h('p', { class: 'small soft' }, 'Share of each hour of the day'), c2), h('section', { class: 'card' }, h('h2', {}, `Jumps of ${r.jump} V or more`), h('p', { class: 'small soft' }, 'Average per hour, by hour of the day'), c3)),
      h('section', { class: 'card' }, h('h2', {}, 'Events'), eventTable(r.events, 'Nothing was recorded in this period.')),
      h('section', { class: 'card' }, h('h2', {}, 'Every day'), h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, h('tr', {}, ['Day', 'Average', 'Lowest', 'Highest', `Hours reaching over ${r.high} V`, `Time over ${r.high} V`, 'Jumps an hour', 'Power cuts'].map(t => h('th', {}, t)))),
        h('tbody', {}, r.rows.map(d => h('tr', {}, h('td', {}, date(new Date(d.date + 'T12:00') / 1000) + (d.to ? ' to ' + date(new Date(d.to + 'T12:00') / 1000) : '')), ...(d.hours ? [volts(d.avg), volts(d.lo), volts(d.hi), `${d.high_hours} of ${d.hours}`, d.minutes > 600 ? span(d.high_min * 60) : '–', d.minutes > 600 ? d.jumps_h.toFixed(1) : '–', d.cuts || ''] : ['No readings', '', '', '', '', '', d.cuts || '']).map(x => h('td', {}, String(x))))))))));
    redraw = () => { if (hourly) rangeChart(c1, { points: r.hourly, bucket: 3600, t0: r.start, t1: r.end, high: r.high, low: r.low, events: r.events }); else dayChart(c1, r); if (detailed) { hourChart(c2, r.tod, 'high', '%', `of the time over ${r.high} V`); hourChart(c3, r.tod, 'jumps', '', 'jumps an hour'); } };
    redraw();
  }
  await load();
};

pages.events = async mine => {
  const l = await api('/api/events'); if (!mine()) return;
  const box = h('div'), groups = { all: () => true, power: e => ['cut', 'switch'].includes(e.kind), volt: e => ['high', 'low', 'jumps'].includes(e.kind), sys: e => ['lost', 'off', 'load'].includes(e.kind) };
  const show = k => fill(box, eventTable(l.filter(groups[k]), 'Nothing here yet.'));
  fill(main, h('div', { class: 'row between' }, h('h1', {}, 'Events'), seg([['all', 'All'], ['power', 'Power cuts'], ['volt', 'Voltage'], ['sys', 'UPS and server']], 'all', show)), h('section', { class: 'card' }, box, l.length >= 500 && h('p', { class: 'small soft' }, 'Showing the latest 500. Export older ones from Reports.')));
  show('all');
};

const saveConfig = c => api('/api/config', c);
pages.schedules = async mine => {
  let { config: c, webhook } = await api('/api/config'), stats = {};
  if (!mine()) return;
  const list = h('div'), form = h('div'), rp = h('div');
  // One save at a time, each on top of the newest settings, so nothing changed elsewhere is lost
  let last = Promise.resolve();
  const store = (change, msg) => { const p = last.then(() => saveNow(change, msg)); last = p.catch(() => {}); return p; };
  const saveNow = async (change, msg) => { const n = (await api('/api/config')).config; change(n); c = (await saveConfig(n)).config; if (mine()) { toast(msg); draw(); refresh().catch(() => {}); } };
  const cell = (z, w) => [z.minutes ? volts(z.avg) : '–', z.minutes ? `${Math.round(z.high_pct)}%` : '–', z.minutes ? z.jumps_h.toFixed(1) : '–', String(z.cuts)];
  function draw() {
    fill(list, ...(c.watches.length ? c.watches.map(w => {
      const s = stats[w.id];
      return h('section', { class: 'card' }, h('div', { class: 'row between' }, h('div', {}, h('div', { class: 'row' }, h('h2', {}, w.name), !w.on ? h('span', { class: 'tag off' }, 'Off') : s && s.active ? h('span', { class: 'tag' }, 'Watching now') : null),
        h('p', { class: 'small soft' }, `${daysText(w.days)}, ${clock(w.start)} to ${clock(w.end)}` + (w.from || w.to ? `, ${w.from ? 'from ' + date(new Date(w.from + 'T12:00') / 1000) : ''}${w.from && w.to ? ' ' : ''}${w.to ? 'until ' + date(new Date(w.to + 'T12:00') / 1000) : ''}` : '')),
        h('p', { class: 'small soft' }, `${w.alert ? `Alerts at ${w.high} V and above or ${w.low} V and below, after ${w.minutes} min` : 'No alerts'}${w.summary ? ', summary at the end' : ''}`)),
        h('div', { class: 'row' }, h('button', { type: 'button', onclick: act(() => store(n => { const x = n.watches.find(q => q.id === w.id); if (x) x.on = !w.on; }, w.on ? 'Schedule turned off.' : 'Schedule turned on.')) }, w.on ? 'Turn off' : 'Turn on'), h('button', { type: 'button', onclick: () => edit(w) }, 'Edit'),
          h('button', { type: 'button', class: 'plain danger', onclick: act(async () => { if (confirm(`Delete the schedule "${w.name}"? Your readings are kept.`)) await store(n => { n.watches = n.watches.filter(q => q.id !== w.id); }, 'Schedule deleted.'); }) }, 'Delete'))),
        s && h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, h('tr', {}, ['Since ' + date(s.from), 'Average', `Over ${w.high} V`, 'Jumps an hour', 'Power cuts'].map(t => h('th', {}, t)))), h('tbody', {}, h('tr', {}, h('td', {}, 'During these hours'), cell(s.in).map(x => h('td', {}, x))), h('tr', {}, h('td', {}, 'All other hours'), cell(s.out).map(x => h('td', {}, x)))))));
    }) : [h('section', { class: 'card' }, h('p', { class: 'empty' }, 'No watch schedules yet. Add one to keep a closer eye on certain hours, such as when heavy machines are running.'))]));
    fill(rp, ...[['week', 'Weekly report', 'Every Monday, for the week before'], ['month', 'Monthly report', 'On the 1st, for the month before'], ['quarter', 'Quarterly report', 'On 1 January, April, July and October']].map(([k, n, d]) => {
      const r = c.reports[k], ch = f => act(ev => { const v = ev.target.type === 'checkbox' ? ev.target.checked : ev.target.value; return store(x => { x.reports[k][f] = v; }, 'Saved.').catch(e => { draw(); throw e; }); });
      return h('div', { class: 'set' }, h('div', {}, h('label', { class: 'name', for: 'r' + k }, n), h('p', { class: 'small soft' }, d)), h('div', { class: 'row' }, h('input', { type: 'time', value: r.time, 'aria-label': n + ' time', onchange: ch('time') }), h('label', { class: 'row small' }, h('input', { type: 'checkbox', checked: r.pdf, onchange: ch('pdf') }), 'PDF'), h('label', { class: 'row small' }, h('input', { type: 'checkbox', checked: r.csv, onchange: ch('csv') }), 'CSV'), h('label', { class: 'row small' }, h('input', { type: 'checkbox', id: 'r' + k, checked: r.on, onchange: ch('on') }), 'Send')));
    }));
  }
  const refresh = async () => { const s = await api('/api/watches'); if (mine()) { stats = s; draw(); } };
  function edit(w) {
    const x = w ? structuredClone(w) : { name: '', on: true, days: [0, 1, 2, 3, 4, 5], start: '08:00', end: '18:00', from: null, to: null, high: 260, low: 205, minutes: 2, alert: true, summary: true };
    const inp = (label, k, type, extra) => h('label', { class: extra && extra.wide ? 'wide' : null }, label, h('input', { type, value: x[k] == null ? '' : x[k], maxlength: type === 'text' ? 60 : null, placeholder: extra && extra.ph, oninput: ev => { x[k] = type === 'number' ? ev.target.valueAsNumber : ev.target.value || null; } }));
    const chk = (label, k) => h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: x[k], onchange: ev => { x[k] = ev.target.checked; } }), label);
    fill(form, h('section', { class: 'card' }, h('h2', {}, w ? 'Edit schedule' : 'New watch schedule'), h('form', { onsubmit: async ev => {
      ev.preventDefault(); const b = ev.submitter; if (b) b.disabled = true;
      try { x.days.sort(); await store(n => { const i = n.watches.findIndex(q => q.id === x.id); if (i >= 0) n.watches[i] = x; else n.watches.push(x); }, 'Schedule saved.'); fill(form, ); } catch (e) { toast(e.message, true); if (b) b.disabled = false; }
    } }, h('div', { class: 'fields' }, inp('Name', 'name', 'text', { wide: true, ph: 'Workshop hours' }),
      h('div', { class: 'f wide' }, 'Days', h('div', { class: 'days' }, DAY.map((d, i) => h('button', { type: 'button', 'aria-pressed': String(x.days.includes(i)), onclick: ev => { x.days = x.days.includes(i) ? x.days.filter(q => q !== i) : [...x.days, i]; ev.currentTarget.setAttribute('aria-pressed', String(x.days.includes(i))); } }, d)))),
      inp('From', 'start', 'time'), inp('Until', 'end', 'time'), inp('First day (optional)', 'from', 'date'), inp('Last day (optional)', 'to', 'date'),
      inp('Alert at or above (V)', 'high', 'number'), inp('Alert at or below (V)', 'low', 'number'), inp('After this many minutes', 'minutes', 'number'),
      h('div', { class: 'f wide' }, chk('Alert during these hours', 'alert'), chk('Send a summary when it ends', 'summary'))),
      h('div', { class: 'row', }, h('button', { class: 'main', type: 'submit' }, 'Save schedule'), h('button', { type: 'button', class: 'plain', onclick: () => fill(form, ) }, 'Cancel')))));
    form.querySelector('.fields').nextSibling.style.marginTop = '18px';
    form.scrollIntoView({ block: 'nearest' }); form.querySelector('input').focus();
  }
  fill(main, h('div', { class: 'row between' }, h('div', {}, h('h1', {}, 'Schedules'), h('p', { class: 'soft small' }, 'Watch certain hours more closely, with their own limits.')), h('button', { class: 'main', type: 'button', onclick: () => edit() }, 'Add watch schedule')),
    !webhook && h('p', { class: 'note soft small' }, 'Messages and reports need a Discord webhook. ', h('a', { href: '#settings', class: 'btn' }, 'Add it in Settings')), form, list,
    h('section', { class: 'card' }, h('h2', {}, 'Reports to Discord'), rp));
  draw(); await refresh();
};

pages.settings = async mine => {
  let s = await api('/api/config'); if (!mine()) return;
  let c = structuredClone(s.config);
  const bar = h('div', { class: 'save', hidden: true }, h('span', {}, 'You have unsaved changes'), h('div', { class: 'row' }, h('button', { type: 'button', class: 'plain', onclick: () => go() }, 'Undo'), h('button', { type: 'button', class: 'main', onclick: act(async () => { const fresh = (await api('/api/config')).config; c.watches = fresh.watches; c.reports = fresh.reports; await saveConfig(c); toast('Settings saved.'); await go(); }) }, 'Save changes')));
  const touch = () => { bar.hidden = false; };
  const num = (o, k, unit, label) => h('span', { class: 'row' }, h('input', { type: 'number', value: o[k], 'aria-label': label, oninput: ev => { o[k] = ev.target.valueAsNumber; touch(); } }), h('span', { class: 'small soft' }, unit));
  const sw = (o, k, id) => h('input', { type: 'checkbox', id, checked: o[k], onchange: ev => { o[k] = ev.target.checked; touch(); } });
  const line = (id, name, text, ...right) => h('div', { class: 'set' }, h('div', {}, h('label', { class: 'name', for: id }, name), h('p', { class: 'small soft' }, text)), h('div', { class: 'row' }, right));
  const a = c.alerts, hook = h('div');
  const drawHook = () => {
    const url = h('input', { type: 'password', autocomplete: 'off', placeholder: 'https://discord.com/api/webhooks/…', 'aria-label': 'Discord webhook address' });
    url.style.flex = '1'; url.style.minWidth = '220px';
    const st = s.hook_state;
    fill(hook, h('p', { class: 'small soft' }, s.webhook ? 'A webhook is saved. It is kept on the server and never shown again.' : 'In Discord, open the channel settings, then Integrations, then Webhooks. Create one, copy its address and paste it here.'),
      st && !st.ok && h('p', { class: 'note small' }, st.error),
      h('div', { class: 'row' }, url, h('button', { type: 'button', class: 'main', onclick: act(async () => { if (!url.value.trim()) throw new Error('Paste the webhook address first.'); s = await api('/api/webhook', { url: url.value }); drawHook(); toast('Webhook saved.'); }) }, s.webhook ? 'Replace' : 'Save webhook'),
        s.webhook && h('button', { type: 'button', onclick: act(async () => { await api('/api/test', {}); await new Promise(r => setTimeout(r, 2500)); s = await api('/api/config'); drawHook(); toast(s.hook_state && s.hook_state.ok ? 'Test message sent. Check Discord.' : (s.hook_state && s.hook_state.error) || 'The test message is waiting to be sent.', !(s.hook_state && s.hook_state.ok)); }) }, 'Send a test'),
        s.webhook && h('button', { type: 'button', class: 'plain danger', onclick: act(async () => { if (confirm('Remove the webhook? Alerts and reports will stop.')) { s = await api('/api/webhook', { url: '' }); drawHook(); toast('Webhook removed.'); } }) }, 'Remove')));
    hook.lastChild.style.marginTop = '12px';
  };
  drawHook();
  fill(main, h('h1', {}, 'Settings'),
    h('section', { class: 'card' }, h('h2', {}, 'Discord'), hook),
    h('section', { class: 'card' }, h('h2', {}, 'Alerts'),
      line('a1', 'Power cut', 'When the UPS switches to battery, and again when power returns', num(a.cut, 'seconds', 'seconds or longer', 'Seconds'), sw(a.cut, 'on', 'a1')),
      line('a2', 'Voltage too high', 'When it stays at or above this', num(a.high, 'volts', 'V for', 'High volts'), num(a.high, 'minutes', 'min', 'High minutes'), sw(a.high, 'on', 'a2')),
      line('a3', 'Voltage too low', 'When it stays at or below this', num(a.low, 'volts', 'V for', 'Low volts'), num(a.low, 'minutes', 'min', 'Low minutes'), sw(a.low, 'on', 'a3')),
      line('a4', 'Many jumps', 'When the voltage keeps jumping', num(a.jumps, 'count', 'jumps in an hour', 'Jumps'), sw(a.jumps, 'on', 'a4')),
      line('a5', 'Battery low', 'During a power cut', num(a.battery, 'percent', '% or less', 'Battery percent'), sw(a.battery, 'on', 'a5')),
      line('a6', 'High UPS load', 'When too much is plugged in', num(a.load, 'percent', '% or more', 'Load percent'), sw(a.load, 'on', 'a6')),
      line('a7', 'UPS not answering', 'When no readings arrive', num(a.lost, 'minutes', 'minutes', 'Minutes'), sw(a.lost, 'on', 'a7')),
      line('a8', 'Server was off', 'After a restart, with how long it was off', sw(a.off, 'on', 'a8')),
      line('cd', 'Time between repeats', 'Voltage and load alerts wait this long before repeating', num(c, 'cooldown', 'minutes', 'Minutes between repeats')),
      line('q', 'Quiet hours', 'Only power cut, battery, UPS and server alerts come through', h('input', { type: 'time', value: c.quiet.start, 'aria-label': 'Quiet hours start', oninput: ev => { c.quiet.start = ev.target.value; touch(); } }), h('span', { class: 'small soft' }, 'to'), h('input', { type: 'time', value: c.quiet.end, 'aria-label': 'Quiet hours end', oninput: ev => { c.quiet.end = ev.target.value; touch(); } }), sw(c.quiet, 'on', 'q'))),
    h('section', { class: 'card' }, h('h2', {}, 'Limits in charts and reports'),
      line('l1', 'High', 'Hours above this are counted as too high', num(c, 'high', 'V', 'High limit')), line('l2', 'Low', 'Hours below this are counted as too low', num(c, 'low', 'V', 'Low limit')), line('l3', 'Jump', 'A change this big from one minute to the next counts as a jump', num(c, 'jump', 'V', 'Jump size'))),
    h('p', { class: 'small soft' }, 'Voltlark ' + s.version),
    bar);
};

async function go() {
  const my = ++visit, name = Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : 'live';
  timers.forEach(clearInterval); timers = []; redraw = null; hideTip();
  for (const a of document.querySelectorAll('nav a')) a.hash === '#' + name ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
  document.title = name[0].toUpperCase() + name.slice(1) + ' · Voltlark';
  try { await pages[name](() => my === visit); } catch (e) { if (my === visit) fill(main, h('section', { class: 'card' }, h('p', {}, e.message), h('p', { class: 'row' }, h('button', { type: 'button', onclick: go }, 'Try again')))); }
}
addEventListener('hashchange', () => { scrollTo(0, 0); go(); });
let rz; addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => redraw && redraw(), 120); });
addEventListener('scroll', hideTip, { passive: true });
go();
