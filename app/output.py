"""PDF and CSV files."""
import csv, datetime as D, io, re
import store
from pdf import PDF, W, width
from store import local

INK, SOFT, GRID, BLUE, BAR, DARK, RED = '#191919', '#666666', '#e7e7e7', '#257de0', '#84b9f3', '#0f4a96', '#dc3c3d'
KINDS = {'cut': 'Power cut', 'switch': 'Short switch to battery', 'high': 'High voltage', 'low': 'Low voltage', 'jumps': 'Many jumps', 'load': 'High UPS load', 'lost': 'UPS not answering', 'off': 'No readings'}


def v(x, unit=' V'):
    return '-' if x is None else f'{x:.0f}{unit}'


def clock(ts):
    return local(ts).strftime('%I:%M %p').lstrip('0').lower()


def dm(ts, year=False):
    d = local(ts)
    return f'{d:%a} {d.day} {d:%b}' + (f' {d.year}' if year else '')


def span(s):
    if s is None:
        return 'Still going'
    s = int(s)
    if s < 60:
        return f'{s} s'
    if s < 3600:
        return f'{s // 60} min' + (f' {s % 60} s' if s % 60 and s < 600 else '')
    return f'{s // 3600} h {s % 3600 // 60} min'


def length(e):
    s = span(e['seconds'])
    return 'At least ' + s if e.get('shutdown') else 'About ' + s if e['approx'] else s


def when(e):
    if e.get('span'):
        return f"{dm(e['start'])}, {clock(e['start'])} to {clock(e['start'] + e['span'])}"
    return f"{dm(e['start'])}, {'about ' if e['approx'] else ''}{clock(e['start'])}"


def pct(a, b):
    return '-' if not b else f'{100 * a / b:.0f}%'


def untracked(r, start=None):
    """True when the period began before power cuts were recorded."""
    s = r['cuts_since']
    return bool(s and (r['start'] if start is None else start) < s - 3600)


def headline(r):
    cut = str(r['cuts']) + (f" ({'at least ' if r['cut_min'] else ''}{span(r['cut_seconds'])})" if r['cuts'] else '')
    return [('Average', v(r['avg'])), ('Lowest', v(r['lo'])), ('Highest', v(r['hi'])), (f"Hours reaching over {r['high']} V", pct(r['high_hours'], r['hours'])), ('Power cuts', cut),
            ('Hours with readings', pct(r['hours'], r['total_hours']))]


def slug(r):
    return 'Power report ' + re.sub(r'[^\w -]', '', r['name'])


# ---------------------------------------------------------------- CSV
def _cell(c):
    # A leading = + - or @ in text would run as a formula in a spreadsheet
    return '' if c is None else "'" + c if isinstance(c, str) and c.startswith(('=', '+', '-', '@', '\t', '\r')) and c != '-' else c


def _csv(rows):
    """CSV as bytes, written row by row so a long export doesn't fill the memory."""
    b = io.BytesIO()
    f = io.TextIOWrapper(b, encoding='utf-8-sig', newline='', write_through=False)
    csv.writer(f).writerows([_cell(c) for c in row] for row in rows)
    f.flush()
    f.detach()
    return b.getvalue()


R1 = lambda x: None if x is None else round(x, 1)
stamp = lambda ts: None if ts is None else local(ts).strftime('%Y-%m-%d %H:%M:%S')


def csv_daily(r):
    return _csv([['Date', 'Average V', 'Lowest V', 'Highest V', 'Hours with readings', f"Hours reaching over {r['high']} V", f"Hours dropping under {r['low']} V", 'Minutes of detailed readings',
                  f"Minutes over {r['high']} V", f"Minutes under {r['low']} V", f"Jumps of {r['jump']} V or more", 'Power cuts', 'Power cut seconds', 'Short switches to battery', 'UPS energy kWh (estimate)']]
                + [[d['date'], R1(d['avg']), d['lo'], d['hi'], d['hours'], d['high_hours'], d['low_hours'], d['minutes'], d['high_min'] if d['minutes'] else None, d['low_min'] if d['minutes'] else None,
                    d['jumps'] if d['minutes'] else None, d['cuts'], d['cut_seconds'], d['switches'], None if d['kwh'] is None else round(d['kwh'], 3)] for d in r['days']])


def csv_hourly(r):
    us, _ = store.units(r['start'], r['until'], r['high'], r['low'], r['jump'])
    return _csv([['Hour starting', 'Lowest V', 'Average V', 'Highest V', 'Minutes of detailed readings', f"Minutes over {r['high']} V", 'Jumps', 'UPS load %']]
                + [[stamp(q['ts']), q['lo'], R1(q['avg']), q['hi'], q['m'], q['hm'] if q['m'] else None, q['j'] if q['m'] else None, R1(q['w'] / q['wn']) if q['wn'] else None] for q in us])


def csv_minute(r):
    def rows():
        yield ['Minute', 'Lowest V', 'Average V', 'Highest V', 'UPS load %', 'Battery %', 'On battery']
        for a, b, c, d, e, f, g in store.db().execute('select ts,lo,avg,hi,load,charge,batt from minute where ts>=? and ts<? order by ts', (r['start'], r['until'])):
            yield [stamp(a), b, c, d, e, f, 'yes' if g else 'no']
    return _csv(rows())


def csv_events(r):
    return _csv([['What', 'Start', 'End', 'Seconds', 'Estimated', 'Peak', 'Lowest battery %', 'Watch schedule', 'Note']] + [
        [KINDS.get(e['kind'], e['kind']), stamp(e['start']), None if e.get('span') else stamp(e['end']), e['seconds'], 'yes' if e['approx'] else 'no', e.get('peak'), e.get('min_charge'), e.get('watch'),
         e.get('note') or ('Server shut down during this cut' if e.get('shutdown') else None)] for e in reversed(r['events'])])


CSV = {'daily': csv_daily, 'hourly': csv_hourly, 'minute': csv_minute, 'events': csv_events}


# ---------------------------------------------------------------- PDF
def pdf(r):
    L, Rr = 42, W - 42
    p = PDF(slug(r))
    p.page()
    y = 58
    p.text(L, y, 'Home power report', 20, bold=True)
    y += 18
    p.text(L, y, r['name'] + (f", up to {dm(r['until'])}, {clock(r['until'])}" if r['partial'] else ''), 10.5, SOFT)
    y += 20
    if not r['hours']:
        p.text(L, y, 'There are no voltage readings for this period.', 10.5)
        return p.bytes()
    bits = [f"Voltage averaged {v(r['avg'])}. It went over {r['high']} V in {r['high_hours']} of {r['hours']} hours with readings and under {r['low']} V in {r['low_hours']}."]
    if untracked(r):
        bits.append(f"Power cuts were only recorded from {dm(r['cuts_since'], True)}.")
    if r['hours'] < .95 * r['total_hours']:
        bits.append(f"Readings are missing for {r['total_hours'] - r['hours']} of {r['total_hours']} hours.")
    y = p.wrap(L, y, ' '.join(bits), Rr - L, 10) + 4
    # headline figures
    p.line(L, y, Rr, y, '#c2c2c2')
    cells = [(v(r['hi']), f"highest, {dm(r['hi_ts'])}"), (v(r['lo']), f"lowest, {dm(r['lo_ts'])}" if r['lo_ts'] else 'lowest'), (pct(r['high_hours'], r['hours']), f"of hours reached over {r['high']} V"),
             (str(r['cuts']), 'power cuts' if r['cuts'] != 1 else 'power cut')]
    for i, (a, b) in enumerate(cells):
        x = L + i * (Rr - L) / 4
        p.text(x, y + 24, a, 18, bold=True)
        p.text(x, y + 38, b, 8.5, SOFT)
    y += 50
    p.line(L, y, Rr, y, '#c2c2c2')
    y += 24
    # range chart
    hourly = bool(r['hourly'])
    p.text(L, y, 'Hour by hour' if hourly else 'Day by day', 12.5, bold=True)
    y = p.wrap(L, y + 14, f"Light blue: lowest to highest. Dark line: average. Dashed lines: {r['low']} and {r['high']} V limits. Red marker: power cut.", Rr - L, 8.5, SOFT)
    x0, x1, h = L + 26, Rr - 34, 150
    y += 12
    vals = [q for d in r['days'] for q in (d['lo'], d['hi']) if q is not None] + [r['low'], r['high']]
    lo, hi = min(vals) // 10 * 10, -(-max(vals) // 10) * 10
    Y = lambda q: y + (hi - q) / (hi - lo) * h
    T0, T1 = r['start'], r['end']
    X = lambda t: x0 + (t - T0) / (T1 - T0) * (x1 - x0)
    step = 20 if hi - lo > 60 else 10
    for q in range(int(lo // step * step), int(hi) + 1, step):
        if q >= lo:
            p.line(x0, Y(q), x1, Y(q))
            p.text(x0 - 5, Y(q) + 3, q, 7.5, SOFT, align='r')
    if hourly:
        runs, prev = [], None
        for t, a, b, c in r['hourly']:
            if a is None or b is None:
                prev = None
                continue
            if prev is None or t - prev > 5400:
                runs.append([])
            runs[-1].append((X(t + 1800), a, b, c))
            prev = t
        for g in runs:
            if len(g) == 1:
                g = [(g[0][0] - 1, *g[0][1:]), (g[0][0] + 1, *g[0][1:])]
            p.poly([(x, Y(c)) for x, a, b, c in g] + [(x, Y(a)) for x, a, b, c in reversed(g)], fill='#b6d5f8')
            p.poly([(x, Y(b)) for x, a, b, c in g], stroke=BLUE, w=1.3)
    else:
        w = min(14, (x1 - x0) / max(1, round((T1 - T0) / 86400)) * .66)
        for d in r['days']:
            if d['hi'] is None or d['lo'] is None:
                continue
            x = X(store.day_ts(D.date.fromisoformat(d['date'])) + 43200)
            p.rect(x - w / 2, Y(d['hi']), w, max(1, Y(d['lo']) - Y(d['hi'])), BAR)
            p.rect(x - w / 2, Y(d['avg']) - .8, w, 1.6, DARK)
    for q in (r['high'], r['low']):
        p.line(x0, Y(q), x1, Y(q), INK, .8, (4, 3))
        p.text(x1 + 4, Y(q) + 3, f'{q} V', 7.5, INK)
    marks = set()
    for e in r['events']:
        if e['kind'] == 'cut':
            marks.add(round(X(e['start'] if hourly else store.day_ts(local(e['start']).date()) + 43200), 1))
    for x in marks:
        p.poly([(x - 3, y - 9), (x + 3, y - 9), (x, y - 3)], fill=RED)
    p.line(x0, y + h, x1, y + h, '#c2c2c2')
    n = round((T1 - T0) / 86400)
    every = 1 if n <= 10 else 7 if n <= 45 else 14 if n <= 130 else 31
    for i in range(0, n, every):
        d = local(T0).date() + D.timedelta(i)
        p.text(X(store.day_ts(d) + 43200), y + h + 12, f'{d:%a} {d.day}' if n <= 10 else f'{d.day} {d:%b}', 7.5, SOFT, align='c')
    y += h + 38
    # comparison
    if r.get('prev') and r['prev']['hours']:
        q = r['prev']
        p.text(L, y, 'Compared with the period before', 12.5, bold=True)
        rows = [('Average voltage', v(r['avg']), v(q['avg'])), ('Lowest', v(r['lo']), v(q['lo'])), ('Highest', v(r['hi']), v(q['hi'])),
                (f"Hours reaching over {r['high']} V", pct(r['high_hours'], r['hours']), pct(q['high_hours'], q['hours'])),
                ('Power cuts', str(r['cuts']) + ('*' if untracked(r) else ''), str(q['cuts']) + ('*' if untracked(r, q['start']) else '')),
                ('Hours with readings', f"{r['hours']} of {r['total_hours']}", f"{q['hours']} of {q['total_hours']}")]
        y = table(p, L, y + 16, [170, 170, 170], ['', r['name'], q['name']], rows, None)
        if untracked(r, q['start']):
            y = p.wrap(L, y + 4, f"* Power cuts were only recorded from {dm(r['cuts_since'], True)}.", Rr - L, 8, SOFT)
        y += 20
    # time of day
    if sum(t['minutes'] for t in r['tod']) >= 1440:
        if y > 640:
            p.page()
            y = 58
        p.text(L, y, 'When the voltage runs high', 12.5, bold=True)
        y = p.wrap(L, y + 14, f"Share of the time over {r['high']} V, by hour of the day." + ('' if r['minutes'] > .9 * r['hours'] * 60 else ' Only days with minute-by-minute readings are counted.'), Rr - L, 8.5, SOFT) + 6
        top = max(10, -(-max(t['high'] or 0 for t in r['tod']) // 10) * 10)
        for q in (0, top / 2, top):
            yy = y + 80 - q / top * 80
            p.line(x0, yy, Rr, yy, '#c2c2c2' if q == 0 else GRID)
            p.text(x0 - 5, yy + 3, f'{q:.0f}%', 7.5, SOFT, align='r')
        bw = (Rr - x0) / 24
        for i, t in enumerate(r['tod']):
            if t['high']:
                p.rect(x0 + i * bw + bw * .2, y + 80 - t['high'] / top * 80, bw * .6, t['high'] / top * 80, BLUE)
            if i % 3 == 0:
                p.text(x0 + i * bw + bw / 2, y + 92, f"{i % 12 or 12} {'am' if i < 12 else 'pm'}", 7.5, SOFT, align='c')
        y += 116
    # events
    cuts = [e for e in reversed(r['events']) if e['kind'] in ('cut', 'switch', 'off')]
    if y > 660:
        p.page()
        y = 58
    p.text(L, y, 'Power cuts', 12.5, bold=True)
    if cuts:
        def note(e):
            if e.get('note'):
                return e['note']
            if e['kind'] == 'off':
                return 'Began during a power cut' if e.get('during_cut') else ''
            a = [f"Battery down to {e['min_charge']:.0f}%"] if e.get('min_charge') is not None else []
            return ', '.join(a + (['server shut down'] if e.get('shutdown') else []))
        y = table(p, L, y + 16, [108, 168, 80, 155], ['What', 'When', 'How long', 'Note'], [(KINDS[e['kind']], when(e), length(e), note(e)) for e in cuts], 'Power cuts, continued')
    else:
        p.text(L, y + 16, 'None recorded.', 9.5)
        y += 18
    y += 24
    # days
    if y > 640:
        p.page()
        y = 58
    p.text(L, y, 'Every day', 12.5, bold=True)
    rows = []
    for d in store.squeeze(r['days']):
        x = D.date.fromisoformat(d['date'])
        if d.get('to'):
            z = D.date.fromisoformat(d['to'])
            rows.append((f'{x.day} {x:%b} to {z.day} {z:%b}', '', '', '', 'No readings', '', ''))
            continue
        rows.append((f'{x:%a} {x.day} {x:%b}', v(d['avg']), v(d['lo']), v(d['hi']), f"{d['high_hours']} of {d['hours']}" if d['hours'] else 'No readings', f"{d['high_min'] / 60:.1f} h" if d['minutes'] > 600 else '-',
                     str(d['cuts']) if d['cuts'] else ''))
    y = table(p, L, y + 16, [92, 60, 60, 60, 105, 88, 46], ['Day', 'Average', 'Lowest', 'Highest', f"Hours over {r['high']} V", f"Time over {r['high']} V", 'Cuts'], rows, 'Every day, continued')
    if y > 720:
        p.page()
        y = 50
    y = p.wrap(L, y + 14, 'Measured by the UPS, which is not a calibrated meter: readings can be a few volts off. Short spikes and dips between readings can be missed. '
               'An hour counts as reaching the limit if the voltage passed it at any moment. "Time over" needs minute-by-minute readings, and shows a dash without them.', Rr - L, 8, SOFT)
    for i, o in enumerate(p.pages):
        p.o = o
        p.text(L, 815, 'Made ' + dm(D.datetime.now().timestamp(), True), 7.5, SOFT)
        p.text(Rr, 815, f'Page {i + 1} of {len(p.pages)}', 7.5, SOFT, align='r')
    return p.bytes()


def table(p, x, y, ws, head, rows, again):
    end = x + sum(ws)

    def header(y):
        q = x
        for w, h in zip(ws, head):
            p.text(q, y, fit(h, w - 6, 8.5, True), 8.5, SOFT, bold=True)
            q += w
        p.line(x, y + 5, end, y + 5, '#c2c2c2')
        return y + 16
    y = header(y)
    for r in rows:
        if y > 785:
            p.page()
            y = 58
            if again:
                p.text(x, y, again, 11, bold=True)
                y += 16
            y = header(y)
        q = x
        for w, c in zip(ws, r):
            p.text(q, y, fit(c, w - 6, 8.8), 8.8)
            q += w
        p.line(x, y + 4.5, end, y + 4.5)
        y += 14.5
    return y - 4


def fit(s, w, size, bold=False):
    if width(s, size, bold) <= w:
        return s
    while s and width(s + '...', size, bold) > w:
        s = s[:-1]
    return s + '...'
