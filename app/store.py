"""Database, settings and report figures."""
import datetime as D, json, math, os, re, sqlite3, threading

VERSION = '0.1.0'

DATA = os.environ.get('DATA_DIR', '/data')
DB = os.path.join(DATA, 'power.db')
LOCK = threading.RLock()
_tl = threading.local()

SCHEMA = '''
create table if not exists minute(ts integer primary key, lo real, avg real, hi real, last real, load real, charge real, runtime real, batt integer);
create table if not exists hour(ts integer primary key, lo real, avg real, hi real, load real);
create table if not exists event(id integer primary key, kind text, start integer, end integer, approx integer default 0, data text default '{}');
create index if not exists event_start on event(start);
create table if not exists kv(k text primary key, v text);
create table if not exists outbox(id integer primary key, created integer, body text, tries integer default 0, next integer default 0);
'''


def db():
    c = getattr(_tl, 'c', None)
    if c is None or _tl.path != DB:
        c = _tl.c = sqlite3.connect(DB, timeout=20, isolation_level=None)
        _tl.path = DB
        c.execute('pragma journal_mode=wal')
        c.execute('pragma synchronous=normal')
        c.execute('pragma temp_store=memory')      # the container has no writable temp folder
        c.executescript(SCHEMA)
    return c


def run(sql, args=()):
    with LOCK:
        return db().execute(sql, args)


def get(k, default=None):
    r = db().execute('select v from kv where k=?', (k,)).fetchone()
    return json.loads(r[0]) if r else default


def put(k, v):
    run('insert or replace into kv values(?,?)', (k, json.dumps(v)))


# ---------------------------------------------------------------- settings
DEFAULT = {
    'high': 253, 'low': 207, 'jump': 8,
    'alerts': {
        'cut': {'on': True, 'seconds': 10},
        'high': {'on': True, 'volts': 265, 'minutes': 3},
        'low': {'on': True, 'volts': 200, 'minutes': 2},
        'jumps': {'on': False, 'count': 15},
        'battery': {'on': True, 'percent': 50},
        'load': {'on': True, 'percent': 80},
        'lost': {'on': True, 'minutes': 5},
        'off': {'on': True},
    },
    'cooldown': 60,
    'quiet': {'on': False, 'start': '23:00', 'end': '07:00'},
    'watches': [],
    'reports': {
        'week': {'on': True, 'time': '09:00', 'pdf': True, 'csv': False},
        'month': {'on': True, 'time': '09:00', 'pdf': True, 'csv': True},
        'quarter': {'on': True, 'time': '09:00', 'pdf': True, 'csv': True},
    },
}


class Bad(ValueError):
    pass


def _num(o, k, lo, hi, name, whole=True):
    v = o.get(k)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise Bad(f'{name} must be a number from {lo} to {hi}.')
    return int(round(v)) if whole else round(float(v), 1)


def _time(o, k, name):
    v = o.get(k)
    if not isinstance(v, str) or not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', v):
        raise Bad(f'{name} must be a time such as 09:00.')
    return v


def _date(o, k, name):
    v = o.get(k)
    if not v:
        return None
    try:
        return D.date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        raise Bad(f'{name} must be a date.')


def clean(c):
    """Rebuild the settings from what the browser sent, keeping known fields only."""
    if not isinstance(c, dict):
        raise Bad('Settings are missing.')
    a, q, r = (c.get(k) if isinstance(c.get(k), dict) else {} for k in ('alerts', 'quiet', 'reports'))
    A = lambda k: a.get(k) if isinstance(a.get(k), dict) else {}
    out = {
        'high': _num(c, 'high', 231, 300, 'The high limit'),
        'low': _num(c, 'low', 100, 229, 'The low limit'),
        'jump': _num(c, 'jump', 3, 100, 'The jump size'),
        'alerts': {
            'cut': {'on': A('cut').get('on') is True, 'seconds': _num(A('cut'), 'seconds', 5, 600, 'Power cut seconds')},
            'high': {'on': A('high').get('on') is True, 'volts': _num(A('high'), 'volts', 231, 300, 'The high alert'), 'minutes': _num(A('high'), 'minutes', 1, 240, 'High alert minutes')},
            'low': {'on': A('low').get('on') is True, 'volts': _num(A('low'), 'volts', 100, 229, 'The low alert'), 'minutes': _num(A('low'), 'minutes', 1, 240, 'Low alert minutes')},
            'jumps': {'on': A('jumps').get('on') is True, 'count': _num(A('jumps'), 'count', 2, 60, 'Jumps an hour')},
            'battery': {'on': A('battery').get('on') is True, 'percent': _num(A('battery'), 'percent', 5, 99, 'Battery percent')},
            'load': {'on': A('load').get('on') is True, 'percent': _num(A('load'), 'percent', 5, 100, 'Load percent')},
            'lost': {'on': A('lost').get('on') is True, 'minutes': _num(A('lost'), 'minutes', 1, 240, 'Minutes without readings')},
            'off': {'on': A('off').get('on') is True},
        },
        'cooldown': _num(c, 'cooldown', 1, 1440, 'Minutes between repeats'),
        'quiet': {'on': q.get('on') is True, 'start': _time(q, 'start', 'Quiet hours start'), 'end': _time(q, 'end', 'Quiet hours end')},
        'watches': [], 'reports': {},
    }
    for k in ('week', 'month', 'quarter'):
        x = r.get(k) if isinstance(r.get(k), dict) else {}
        out['reports'][k] = {'on': x.get('on') is True, 'time': _time(x, 'time', 'The report time'), 'pdf': x.get('pdf') is True, 'csv': x.get('csv') is True}
    ws = c.get('watches')
    if not isinstance(ws, list) or len(ws) > 20:
        raise Bad('You can have up to 20 watch schedules.')
    seen = set()
    for w in ws:
        if not isinstance(w, dict):
            raise Bad('A watch schedule is not valid.')
        name = ' '.join(str(w.get('name') or '').encode('utf-8', 'ignore').decode().split())[:60].strip()
        if not name:
            raise Bad('Give the watch schedule a name.')
        days = sorted({d for d in (w.get('days') if isinstance(w.get('days'), list) else []) if type(d) is int and 0 <= d <= 6})
        if not days:
            raise Bad(f'Pick at least one day for "{name}".')
        i = w.get('id')
        if not isinstance(i, str) or not re.fullmatch(r'[a-z0-9]{4,16}', i) or i in seen:
            i = os.urandom(5).hex()
        seen.add(i)
        n = {'id': i, 'name': name, 'on': w.get('on') is True, 'days': days, 'start': _time(w, 'start', 'The start time'), 'end': _time(w, 'end', 'The end time'),
             'from': _date(w, 'from', 'The first day'), 'to': _date(w, 'to', 'The last day'),
             'high': _num(w, 'high', 231, 300, 'The high limit'), 'low': _num(w, 'low', 100, 229, 'The low limit'), 'minutes': _num(w, 'minutes', 1, 240, 'Minutes over the limit'),
             'alert': w.get('alert') is True, 'summary': w.get('summary') is True, 'created': w.get('created') if type(w.get('created')) is int else int(D.datetime.now().timestamp())}
        if n['start'] == n['end']:
            raise Bad(f'"{name}" starts and ends at the same time.')
        if n['from'] and n['to'] and n['to'] < n['from']:
            raise Bad(f'"{name}" ends before it starts.')
        out['watches'].append(n)
    return out


def config():
    return get('config') or json.loads(json.dumps(DEFAULT))


# ---------------------------------------------------------------- time helpers
def local(ts):
    return D.datetime.fromtimestamp(ts)


def day_ts(d):
    return int(D.datetime(d.year, d.month, d.day).timestamp())


def at(d, hm):
    return int(D.datetime(d.year, d.month, d.day, int(hm[:2]), int(hm[3:])).timestamp())


def period(kind, d):
    """First day, day after the last, and name of the week, month or quarter holding d."""
    if kind == 'week':
        a = d - D.timedelta(d.weekday())
        b = a + D.timedelta(7)
        e = b - D.timedelta(1)
        name = f'{a.day} {a:%b} to {e.day} {e:%b %Y}'
    elif kind == 'month':
        a = d.replace(day=1)
        b = (a + D.timedelta(32)).replace(day=1)
        name = f'{a:%B %Y}'
    elif kind == 'quarter':
        a = D.date(d.year, (d.month - 1) // 3 * 3 + 1, 1)
        b = (a + D.timedelta(95)).replace(day=1)
        e = b - D.timedelta(1)
        name = f'{a:%b} to {e:%b %Y} (Q{(a.month - 1) // 3 + 1})'
    else:
        raise Bad('Unknown period.')
    return a, b, name


def occurrence(w, d):
    """Start and end of a watch on day d, or None. A window past midnight belongs to the day it starts."""
    if d.weekday() not in w['days'] or (w['from'] and d.isoformat() < w['from']) or (w['to'] and d.isoformat() > w['to']):
        return None
    return at(d, w['start']), at(d if w['end'] > w['start'] else d + D.timedelta(1), w['end'])


def active(w, ts):
    d = local(ts).date()
    for x in (d, d - D.timedelta(1)):
        o = occurrence(w, x)
        if o and o[0] <= ts < o[1]:
            return o
    return None


# ---------------------------------------------------------------- figures
def events(t0, t1, limit=20000, kind=None):
    out = []
    for i, k, s, e, ap, data in db().execute('select * from event where start<? and coalesce(end,start)>=? and (? is null or kind=?) order by start desc limit ?', (t1, t0, kind, kind, limit)):
        x = json.loads(data)
        out.append({'id': i, 'kind': k, 'start': s, 'end': e, 'approx': bool(ap), 'seconds': x.pop('secs', None) if x.get('secs') is not None else (e - s if e else None), **x})
    return out


def units(t0, t1, high, low, jump):
    """One entry per hour. Uses minute readings, or the hourly record where there are none."""
    u, cover, p, tod = {}, {}, None, [[0, 0, 0] for _ in range(24)]
    off = None
    for ts, lo, avg, hi, last, load in db().execute('select ts,lo,avg,hi,last,load from minute where ts>=? and ts<? order by ts', (t0 - 60, t1)):
        if off is None or ts >= nxt:
            x = local(ts)
            off = int(x.replace(minute=0, second=0).timestamp())
            nxt, hr = off + 3600, x.hour
        j = 1 if last and p and p[1] and ts - p[0] == 60 and abs(last - p[1]) >= jump else 0
        p = (ts, last)
        if ts < t0:
            continue
        q = u.get(off)
        if q is None:
            q = u[off] = {'ts': off, 'hour': hr, 'lo': None, 'hi': None, 's': 0, 'n': 0, 'hm': 0, 'lm': 0, 'j': 0, 'w': 0, 'wn': 0, 'm': 0}
        q['m'] += 1
        b = ts // 3600
        cover[b] = cover.get(b, 0) + 1
        if load is not None:
            q['w'] += load
            q['wn'] += 1
        if avg is None:
            continue
        q['lo'] = lo if q['lo'] is None else min(q['lo'], lo)
        q['hi'] = hi if q['hi'] is None else max(q['hi'], hi)
        q['s'] += avg
        q['n'] += 1
        q['j'] += j
        t = tod[hr]
        t[0] += 1
        t[2] += j
        if avg > high:
            q['hm'] += 1
            t[1] += 1
        elif avg < low:
            q['lm'] += 1
    for q in u.values():
        q['avg'] = q['s'] / q['n'] if q['n'] else None
    for ts, lo, avg, hi in db().execute('select ts,lo,avg,hi from hour where ts>=? and ts<?', (t0, t1)):
        if ts // 3600 not in cover:         # otherwise the same hour would count twice
            u[ts + .5] = {'ts': ts, 'hour': local(ts).hour, 'lo': lo, 'hi': hi, 'avg': avg, 'n': 60, 'm': 0, 'hm': 0, 'lm': 0, 'j': 0, 'w': 0, 'wn': 0}
    return [u[k] for k in sorted(u)], tod


def summarise(us, ev, high, low, watts):
    good = [q for q in us if q['hi'] is not None]
    lows = [q for q in good if q['lo'] is not None]
    avgs = [(q['avg'], q['n']) for q in good if q['avg'] is not None]
    mins = sum(q['n'] for q in us if q['m'])
    cuts = [e for e in ev if e['kind'] == 'cut']
    hi = max(good, key=lambda q: q['hi']) if good else None
    lo = min(lows, key=lambda q: q['lo']) if lows else None
    return {
        'hours': len(good), 'avg': sum(a * n for a, n in avgs) / sum(n for _, n in avgs) if avgs else None,
        'hi': hi and hi['hi'], 'hi_ts': hi and hi['ts'], 'lo': lo and lo['lo'], 'lo_ts': lo and lo['ts'],
        'high_hours': sum(q['hi'] > high for q in good), 'low_hours': sum(q['lo'] < low for q in lows),
        'minutes': mins, 'high_min': sum(q['hm'] for q in us), 'low_min': sum(q['lm'] for q in us),
        'jumps': sum(q['j'] for q in us), 'jumps_h': sum(q['j'] for q in us) * 60 / mins if mins else None,
        'cuts': len(cuts), 'cut_days': len({local(e['start']).date() for e in cuts}),
        'cut_seconds': sum(e.get('so_far', e['seconds']) or 0 for e in cuts), 'cut_min': any(e.get('shutdown') or 'so_far' in e for e in cuts),
        'switches': sum(e['kind'] == 'switch' for e in ev),
        'kwh': sum(q['w'] for q in us) * watts / 100 / 60000 if any(q['wn'] for q in us) else None,
    }


def squeeze(days):
    """Join three or more days in a row without readings or events into one entry."""
    out, run_ = [], []

    def close():
        if len(run_) > 2:
            out.append({**run_[0], 'to': run_[-1]['date']})
        else:
            out.extend(run_)
        run_.clear()
    for d in days:
        if d['hours'] or d['cuts']:
            close()
            out.append(d)
        else:
            run_.append(d)
    close()
    return out


def report(t0, t1, name, kind, prev=None):
    c, now = config(), int(D.datetime.now().timestamp())
    end = min(t1, now)
    watts = get('watts', 600)
    us, tod = units(t0, end, c['high'], c['low'], c['jump'])
    ev = events(t0, end)
    ev = [{**e, 'so_far': end - e['start']} if e['seconds'] is None else e for e in ev if e['start'] >= t0]
    byday = {}
    for q in us:
        byday.setdefault(local(q['ts']).date(), []).append(q)
    eday = {}
    for e in ev:
        eday.setdefault(local(e['start']).date(), []).append(e)
    days, d = [], local(t0).date()
    while day_ts(d) < end:
        days.append({'date': d.isoformat(), **summarise(byday.get(d, []), eday.get(d, []), c['high'], c['low'], watts)})
        d += D.timedelta(1)
    r = {'kind': kind, 'name': name, 'start': t0, 'end': t1, 'until': end, 'partial': t1 > now, 'high': c['high'], 'low': c['low'], 'jump': c['jump'],
         'total_hours': max(1, math.ceil((end - t0) / 3600)), 'cuts_since': get('cuts_since'), **summarise(us, ev, c['high'], c['low'], watts),
         'days': days, 'rows': squeeze(days), 'events': ev,
         'tod': [{'minutes': a, 'high': 100 * b / a if a else None, 'jumps': 60 * j / a if a else None} for a, b, j in tod],
         'hourly': [[q['ts'], q['lo'], q['avg'] and round(q['avg'], 1), q['hi']] for q in us] if t1 - t0 <= 10 * 86400 else []}
    if prev:
        us, _ = units(prev[0], prev[1], c['high'], c['low'], c['jump'])
        pe = [e for e in events(prev[0], prev[1]) if e['start'] >= prev[0]]
        r['prev'] = {'name': prev[2], 'total_hours': round((prev[1] - prev[0]) / 3600), 'start': prev[0], **summarise(us, pe, c['high'], c['low'], watts)}
    return r


def report_for(kind, d):
    a, b, name = period(kind, d)
    pa, pb, pn = period(kind, a - D.timedelta(1))
    return report(day_ts(a), day_ts(b), name, kind, (day_ts(pa), day_ts(pb), pn))


def report_custom(a, b):
    """Days a to b, both included."""
    if not (2000 <= a.year and b.year <= 2100) or b < a or (b - a).days > 400:
        raise Bad('Pick a range of up to 400 days that ends after it starts.')
    name = f'{a.day} {a:%b %Y} to {b.day} {b:%b %Y}'
    return report(day_ts(a), day_ts(b + D.timedelta(1)), name, 'custom')


def watch_stats(w, t0, t1):
    """Compare the watched hours with every other hour."""
    c, spans = config(), []
    t0 = max(t0, db().execute('select min(ts) from minute').fetchone()[0] or t0)
    d = local(t0).date() - D.timedelta(1)
    while day_ts(d) < t1:
        o = occurrence(w, d)
        if o:
            spans.append(o)
        d += D.timedelta(1)
    z = {k: {'n': 0, 's': 0, 'high': 0, 'low': 0, 'jumps': 0, 'lo': None, 'hi': None} for k in ('in', 'out')}
    i, p = 0, None
    for ts, lo, avg, hi, last in db().execute('select ts,lo,avg,hi,last from minute where ts>=? and ts<? order by ts', (t0, t1)):
        while i < len(spans) and ts >= spans[i][1]:
            i += 1
        q = z['in' if i < len(spans) and ts >= spans[i][0] else 'out']
        if avg is not None:
            q['n'] += 1
            q['s'] += avg
            q['high'] += avg > w['high']
            q['low'] += avg < w['low']
            q['lo'] = lo if q['lo'] is None else min(q['lo'], lo)
            q['hi'] = hi if q['hi'] is None else max(q['hi'], hi)
            q['jumps'] += bool(last and p and p[1] and ts - p[0] == 60 and abs(last - p[1]) >= c['jump'])
        p = (ts, last)
    for k, q in z.items():
        n = q.pop('n')
        s = q.pop('s')
        q.update(minutes=n, avg=s / n if n else None, high_pct=100 * q['high'] / n if n else None, jumps_h=60 * q['jumps'] / n if n else None)
    cuts = [e for e in events(t0, t1) if e['kind'] == 'cut' and e['start'] >= t0]
    z['in']['cuts'] = sum(any(a <= e['start'] < b for a, b in spans) for e in cuts)
    z['out']['cuts'] = len(cuts) - z['in']['cuts']
    z['from'] = t0
    return z


def series(t0, t1, points=600):
    b = max(60, round((t1 - t0) / points / 60) * 60)
    first = db().execute('select min(ts) from minute').fetchone()[0] or t1
    out = [list(r) for r in db().execute('select ts/?*?, min(lo), round(avg(avg),1), max(hi), avg(load), min(charge) from minute where ts>=? and ts<? group by 1 order by 1', (b, b, t0, t1))]
    if t0 < first:
        hb = max(3600, b)
        out = [list(r) + [None] for r in db().execute('select ts/?*?, min(lo), round(avg(avg),1), max(hi), null from hour where ts>=? and ts<? group by 1 order by 1', (hb, hb, t0, min(first, t1)))] + out
        b = max(b, hb)
    return {'bucket': b, 'points': out}
