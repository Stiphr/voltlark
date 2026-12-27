"""Reads the UPS, records readings, spots problems and sends Discord messages."""
import datetime as D, http.client, json, math, os, re, socket, threading, time, urllib.error, urllib.request, uuid
import output, store
from store import get, put, run, db, local

NUT = os.environ.get('NUT_HOST', '127.0.0.1')
PORT = int(os.environ.get('NUT_PORT', '3493'))
UPS = os.environ.get('NUT_UPS', 'ups')
KEEP_DAYS = max(31, int(os.environ.get('MINUTE_DAYS', '400')))
RED, AMBER, GREEN, BLUE = 0xdc3c3d, 0xfbb315, 0x0aac23, 0x338ced


def span(s):
    s = int(round(s or 0))
    if s < 90:
        return f'{s} seconds'
    if s < 5400:
        return f'{round(s / 60)} minutes'
    return f'{s // 3600} h {s % 3600 // 60} min'


def read_ups():
    """Ask the NUT server for the current values. Reading only: this never sends a command to the UPS."""
    with socket.create_connection((NUT, PORT), timeout=4) as s:
        f = s.makefile('rw', encoding='utf-8', errors='replace', newline='\n')
        f.write(f'LIST VAR {UPS}\n')
        f.flush()
        v = {}
        for _ in range(500):
            line = f.readline()
            if not line or line.startswith('ERR'):
                raise OSError(line.strip() or 'connection closed')
            if line.startswith('END'):
                break
            m = re.match(r'VAR \S+ (\S+) "(.*)"', line)
            if m:
                v[m[1]] = m[2]

    def n(k):
        try:
            x = float(v[k])
        except (KeyError, ValueError):
            return None
        return x if math.isfinite(x) else None
    return {'v': n('input.voltage'), 'load': n('ups.load'), 'charge': n('battery.charge'), 'runtime': n('battery.runtime'), 'status': v.get('ups.status', ''),
            'watts': n('ups.realpower.nominal'), 'model': v.get('ups.model', '')}


class Engine:
    def __init__(self):
        self.now = None          # latest good reading
        self.seen = None         # time of the latest good reading
        self.buf, self.bufmin = [], None
        self.batt = None         # on battery right now
        self.lost = None
        self.run_ = {'high': [], 'low': []}
        self.open = {'high': None, 'low': None}
        self.calm = {'high': 0, 'low': 0}
        self.overload, self.load_id, self.load_told = 0, None, False
        self.wake = threading.Event()

    # -- events
    def add(self, kind, start, end=None, approx=0, **data):
        return run('insert into event(kind,start,end,approx,data) values(?,?,?,?,?)', (kind, int(start), end and int(end), approx, json.dumps(data))).lastrowid

    def finish(self, i, end, **data):
        old = json.loads(db().execute('select data from event where id=?', (i,)).fetchone()[0])
        run('update event set end=?, data=? where id=?', (int(end), json.dumps({**old, **data}), i))

    def mark(self, i, **data):
        run('update event set data=? where id=?', (json.dumps({**json.loads(db().execute('select data from event where id=?', (i,)).fetchone()[0]), **data}), i))

    # -- messages
    def say(self, ts, key, title, text, color, critical=False, cooldown=None, fields=(), began=None):
        c = store.config()
        if not get('webhook'):
            return False
        if not critical and c['quiet']['on']:
            hm, q = local(ts).strftime('%H:%M'), c['quiet']
            if (q['start'] <= hm < q['end']) if q['start'] <= q['end'] else (hm >= q['start'] or hm < q['end']):
                return False
        if cooldown:
            last = get('last:' + key, 0)
            if 0 <= ts - last < cooldown * 60:
                return False
            put('last:' + key, int(ts))
        self.queue(ts, {'embed': {'title': title, 'description': text, 'color': color, 'timestamp': D.datetime.fromtimestamp(began or ts, D.timezone.utc).isoformat(),
                                  'fields': [{'name': a, 'value': str(b), 'inline': True} for a, b in fields], 'footer': {'text': 'Voltlark'}}})
        return True

    def queue(self, ts, body):
        run('insert into outbox(created,body) values(?,?)', (int(ts), json.dumps(body)))
        self.wake.set()

    # -- start-up
    def start(self, ts):
        r = db().execute('select max(ts) from minute where ts<=?', (ts,)).fetchone()[0]
        alive = get('alive', 0)
        last = min(max(r + 60 if r else 0, alive if alive <= ts else 0), int(ts))
        if not last:
            return
        cut = None
        for i, k, s, data in db().execute('select id,kind,start,data from event where end is null').fetchall():
            if k == 'cut' or k == 'switch':
                gone = ts - last > 300
                if not gone and self.batt is None:      # a quick restart during a power cut: carry on with it
                    q, x = db().execute('select min(charge) from minute where ts>=?', (s - 60,)).fetchone()[0], json.loads(data)
                    self.batt = {'start': s, 'dead': k == 'cut', 'told': x.get('told', False), 'low': x.get('low_told', False), 'charge': q, 'id': i}
                    continue
                self.finish(i, max(s, last), **({'shutdown': True} if gone else {}))
                cut = cut or (gone and k == 'cut')
            else:
                self.finish(i, max(s, last))
        if ts - last > 300:
            self.add('off', last, ts, during_cut=bool(cut))
            if store.config()['alerts']['off']['on']:
                self.say(ts, 'off', 'Monitoring is running again', f'There were no readings for {span(ts - last)}, from {local(last):%a %d %b, %H:%M} to {local(ts):%H:%M}.'
                         + (' It stopped during a power cut, so the server had probably shut itself down.' if cut else ' No power cut was seen just before it stopped.'), AMBER, critical=True)

    # -- one reading, or None when the UPS could not be read
    def feed(self, ts, r):
        a = store.config()['alerts']
        m = int(ts) // 60 * 60
        if self.bufmin is not None and m != self.bufmin:
            self.flush()
        if m != self.bufmin:
            put('alive', int(ts))
        self.bufmin = m
        if self.seen and self.seen > ts:        # the clock was set back
            self.seen = ts
        if r is None or not r['status']:
            since = self.seen or ts
            if self.seen is None:
                self.seen = ts
            if self.lost is None and ts - since >= a['lost']['minutes'] * 60:
                self.lost = self.add('lost', since)
                if a['lost']['on']:
                    self.say(ts, 'lost', 'The UPS is not answering', f'No readings for {span(ts - since)}. Check the USB cable and the UPS settings in Unraid.', AMBER, critical=True)
            return
        if self.lost is not None:
            self.finish(self.lost, ts)
            self.lost = None
            if a['lost']['on']:
                self.say(ts, 'found', 'The UPS is answering again', 'Readings are back.', GREEN, critical=True)
        self.seen, self.now = ts, r
        self.buf.append(r)
        self.battery(ts, r, a)

    def battery(self, ts, r, a):
        v, st = r['v'], r['status'].split()
        dead = v is None or v < 50          # some UPSes give no voltage at all
        if 'OB' in st:
            b = self.batt
            if b and ts < b['start']:       # the clock was set back
                b['start'] = ts
                run('update event set start=? where id=?', (int(ts), b['id']))
            if b is None:
                b = self.batt = {'start': ts, 'dead': dead, 'told': False, 'low': False, 'charge': r['charge'], 'id': self.add('cut' if dead else 'switch', ts)}
            if dead and not b['dead']:
                b['dead'] = True
                run("update event set kind='cut' where id=?", (b['id'],))
            if r['charge'] is not None:
                b['charge'] = min(r['charge'], b['charge'] if b['charge'] is not None else 100)
            left = [('Battery', f"{r['charge']:.0f}%")] if r['charge'] is not None else []
            if r['runtime']:
                left.append(('UPS estimate', span(r['runtime'])))
            if not b['told'] and ts - b['start'] >= a['cut']['seconds']:
                b['told'] = True
                self.mark(b['id'], told=True)
                if a['cut']['on']:
                    if b['dead']:
                        self.say(ts, 'cut', 'Power cut', 'There is no mains power. The server is running on the UPS battery.', RED, critical=True, fields=left, began=b['start'])
                    else:
                        self.say(ts, 'cut', 'Running on battery', f'The UPS switched to battery. It last read {v:.0f} V.' if v is not None else 'The UPS switched to battery.', RED, critical=True, fields=left, began=b['start'])
            if not b['low'] and ('LB' in st or (r['charge'] is not None and r['charge'] <= a['battery']['percent'])):
                b['low'] = True
                self.mark(b['id'], low_told=True)
                if a['battery']['on']:
                    self.say(ts, 'battery', 'UPS battery is getting low', 'The power is still out. The server will shut down when the battery runs down or its time limit is reached.', RED, critical=True, fields=left)
        elif self.batt and 'OL' in st:
            b, self.batt = self.batt, None
            secs = max(0, int(ts - b['start']))
            self.finish(b['id'], max(ts, b['start']), min_charge=b['charge'])
            if b['told'] and a['cut']['on']:
                self.say(ts, 'back', 'Power is back', f"The power was out for {span(secs)}." if b['dead'] else f"The UPS ran on battery for {span(secs)}.", GREEN, critical=True,
                         fields=[(n, f'{x:.0f}{s}') for n, x, s in (('Battery', b['charge'], '%'), ('Voltage now', v, ' V')) if x is not None])

    def flush(self):
        """Store the finished minute, then check the limits."""
        b, m = self.buf, self.bufmin
        self.buf = []
        if not b:
            return
        vs = [r['v'] for r in b if r['v'] is not None and r['v'] >= 50]
        mean = lambda k: (lambda x: round(sum(x) / len(x), 1) if x else None)([r[k] for r in b if r[k] is not None])
        avg = round(sum(vs) / len(vs), 1) if vs else None
        last = b[-1]['v'] if b[-1]['v'] and b[-1]['v'] >= 50 else None
        run('insert or replace into minute values(?,?,?,?,?,?,?,?,?)', (m, min(vs, default=None), avg, max(vs, default=None), last, mean('load'), b[-1]['charge'], b[-1]['runtime'],
                                                                      sum('OB' in r['status'].split() for r in b)))
        h = m // 3600 * 3600
        if get('hour') != h:
            before = get('hour')
            if before:
                self.roll(before)
            put('hour', h)
            if before == h - 3600:      # not after a jump, so a wrong clock can't wipe the readings
                # A day's worth at most each hour, so a wrong clock can't empty the table
                run('delete from minute where ts<? and ts<(select min(ts) from minute)+86400', (m - KEEP_DAYS * 86400,))
        self.limits(m, avg, min(vs, default=None), max(vs, default=None), mean('load'))

    def roll(self, h):
        r = db().execute('select min(lo),avg(avg),max(hi),avg(load),count(avg) from minute where ts>=? and ts<?', (h, h + 3600)).fetchone()
        if r[4]:
            run('insert or replace into hour values(?,?,?,?,?)', (h, r[0], r[1], r[2], r[3]))

    def limits(self, m, avg, lo, hi, load):
        c = store.config()
        a = c['alerts']
        ws = [w for w in c['watches'] if w['on'] and w['alert'] and store.active(w, m)]
        for side in ('high', 'low'):
            up = side == 'high'
            n = self.run_[side]
            if n and not 0 < m - n[-1][0] <= 180:       # a gap in the readings ends it
                if self.open[side]:
                    self.finish(self.open[side]['id'], n[-1][0] + 60)
                self.open[side], self.run_[side], self.calm[side] = None, [], 0
            rule = {'volts': a[side]['volts'], 'minutes': a[side]['minutes'], 'on': a[side]['on'], 'name': None}
            for w in ws:             # the strictest active watch wins
                if rule['name'] is None or (w[side] < rule['volts'] if up else w[side] > rule['volts']):
                    rule = {'volts': w[side], 'minutes': w['minutes'], 'on': True, 'name': w['name']}
            over = avg is not None and (avg >= rule['volts'] if up else avg <= rule['volts'])
            o = self.open[side]
            if over:
                self.calm[side] = 0
                self.run_[side].append((m, hi if up else lo))
                n = self.run_[side]
                peak = (max if up else min)(x for _, x in n)
                if o is None and len(n) >= rule['minutes']:
                    i = self.add(side, n[0][0], volts=rule['volts'], peak=peak, watch=rule['name'])
                    o = self.open[side] = {'id': i, 'told': False}
                elif o is not None:
                    self.finish(o['id'], m + 60, peak=peak)
                    run('update event set end=null where id=?', (o['id'],))
                # Held back by quiet hours or the repeat limit? Then it is sent once that ends, if it is still going on.
                if o is not None and not o['told'] and rule['on'] and len(n) >= rule['minutes']:
                    o['told'] = self.say(
                        m + 60, side + (':' + rule['name'] if rule['name'] else ''), 'Voltage is too high' if up else 'Voltage is too low',
                        f"It has been {'at or above' if up else 'at or below'} {rule['volts']} V for {span(len(n) * 60)}." + (f"\nWatch schedule: {rule['name']}" if rule['name'] else ''),
                        AMBER, cooldown=min(15, c['cooldown']) if rule['name'] else c['cooldown'], fields=[('Now', f'{avg:.0f} V'), ('Highest' if up else 'Lowest', f'{peak:.0f} V')])
            else:
                self.calm[side] += 1
                if o is None:
                    self.run_[side] = []
                elif self.calm[side] >= 2 or avg is None:
                    n = self.run_[side]
                    self.finish(o['id'], n[-1][0] + 60)
                    self.open[side], self.run_[side] = None, []
        rows = db().execute('select ts,last from minute where ts>? order by ts', (m - 3600,)).fetchall()
        j = sum(bool(x[1] and y[1] and y[0] - x[0] == 60 and abs(y[1] - x[1]) >= c['jump']) for x, y in zip(rows, rows[1:]))
        self.jumps = j
        if j >= a['jumps']['count'] and a['jumps']['on'] and not 0 <= m - get('last:jumps', 0) < c['cooldown'] * 60:
            self.add('jumps', m - 3540, m + 60, count=j)
            if not self.say(m + 60, 'jumps', 'The voltage is jumping around', f"It jumped {j} times in the past hour, by {c['jump']} V or more each time.", AMBER, cooldown=c['cooldown']):
                put('last:jumps', m)
        self.overload = self.overload + 1 if load is not None and load >= a['load']['percent'] else 0
        if self.overload < 2:
            self.load_id, self.load_told = None, False
            return
        if self.load_id is None:
            self.load_id, self.load_peak = self.add('load', m - 60, m + 60, peak=load), load
        self.load_peak = max(self.load_peak, load)
        self.finish(self.load_id, m + 60, peak=self.load_peak)
        if a['load']['on'] and not self.load_told:
            self.load_told = self.say(m + 60, 'load', 'The UPS load is high', f'It is carrying {load:.0f}% of its maximum. The battery will run out sooner in a power cut.', AMBER, cooldown=c['cooldown'])

    # -- schedules
    def schedules(self, ts):
        c, hook = store.config(), get('webhook')
        today = local(ts).date()
        for kind, r in c['reports'].items():
            if not r['on'] or not hook:
                continue
            a, b, name = store.period(kind, store.period(kind, today)[0] - D.timedelta(1))
            key = 'sent:' + kind
            if ts >= store.at(b, r['time']) and store.day_ts(b) >= get('hook_since', 0) - 86400 and get(key) != a.isoformat():
                put(key, a.isoformat())
                self.queue(ts, {'report': kind, 'date': a.isoformat(), 'pdf': r['pdf'], 'csv': r['csv']})
        for w in c['watches']:
            if not (w['on'] and w['summary'] and hook):
                continue
            for d in (today - D.timedelta(1), today):
                o = store.occurrence(w, d)
                if o and o[1] + 60 <= ts < o[1] + 6 * 3600 and w['created'] < o[1] and get('watch:' + w['id'], '') < d.isoformat():
                    put('watch:' + w['id'], d.isoformat())
                    self.queue(ts, {'embed': watch_embed(w, o)})


def watch_embed(w, o):
    z = store.watch_stats({**w, 'days': list(range(7)), 'from': None, 'to': None}, o[0], o[1])['in']
    when = f'{local(o[0]):%a %d %b, %H:%M} to {local(o[1]):%H:%M}'
    if not z['minutes']:
        return {'title': f"Watch finished: {w['name']}", 'description': f'{when}\nThere were no voltage readings in this time.', 'color': AMBER, 'footer': {'text': 'Voltlark'}}
    bad = z['high'] or z['low'] or z['cuts']
    f = [('Average', f"{z['avg']:.0f} V"), ('Lowest', f"{z['lo']:.0f} V"), ('Highest', f"{z['hi']:.0f} V"), (f"Above {w['high']} V", f"{z['high']} min"), (f"Below {w['low']} V", f"{z['low']} min"),
         ('Jumps an hour', f"{z['jumps_h']:.1f}"), ('Power cuts', z['cuts'])]
    return {'title': f"Watch finished: {w['name']}", 'description': when, 'color': AMBER if bad else GREEN, 'fields': [{'name': a, 'value': str(b), 'inline': True} for a, b in f], 'footer': {'text': 'Voltlark'}}


# ---------------------------------------------------------------- Discord
HOOK = re.compile(r'https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{5,25}/[\w-]{20,120}', re.ASCII)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def post(url, payload, files=()):
    b = uuid.uuid4().hex
    out = [f'--{b}\r\nContent-Disposition: form-data; name="payload_json"\r\nContent-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n'.encode()]
    for i, (name, kind, data) in enumerate(files):
        out += [f'--{b}\r\nContent-Disposition: form-data; name="files[{i}]"; filename="{name}"\r\nContent-Type: {kind}\r\n\r\n'.encode(), data, b'\r\n']
    out.append(f'--{b}--\r\n'.encode())
    q = urllib.request.Request(url, b''.join(out), {'Content-Type': f'multipart/form-data; boundary={b}', 'User-Agent': f'DiscordBot (https://github.com/Stiphr/voltlark, {store.VERSION})'})
    # A 2xx status is enough. The answer itself is not read, so a huge or slow one can't hold things up.
    urllib.request.build_opener(NoRedirect).open(q, timeout=25).close()


def report_message(body):
    r = store.report_for(body['report'], D.date.fromisoformat(body['date']))
    kind = {'week': 'Weekly', 'month': 'Monthly', 'quarter': 'Quarterly'}[body['report']]
    e = {'title': f'{kind} power report', 'description': r['name'], 'color': BLUE, 'footer': {'text': 'Voltlark'},
         'fields': [{'name': a, 'value': b, 'inline': True} for a, b in output.headline(r)]}
    files, slug = [], output.slug(r)
    if body.get('pdf'):
        files.append((slug + '.pdf', 'application/pdf', output.pdf(r)))
    if body.get('csv'):
        files.append((slug + ' daily.csv', 'text/csv', output.csv_daily(r)))
    return e, files


def send_next(now):
    """Send the oldest waiting message. Returns seconds until the next try, or None when nothing is waiting."""
    r = db().execute('select id,created,body,tries,next from outbox order by id limit 1').fetchone()
    if not r:
        return None
    i, created, body, tries, nxt = r
    if now < nxt < now + 1000:          # a time further away means the clock was wrong
        return nxt - now
    url, body = get('webhook'), json.loads(body)
    if not url or now - created > 86400:
        run('delete from outbox where id=?', (i,))
        return 0
    try:
        e, files = report_message(body) if 'report' in body else (body['embed'], [])
        if now - created > 180:
            e = {**e, 'footer': {'text': f'Voltlark. Sent late: this is from {local(created):%a %d %b, %H:%M}.'}}
        post(url, {'username': 'Voltlark', 'embeds': [e], 'allowed_mentions': {'parse': []}}, files)
        run('delete from outbox where id=?', (i,))
        put('hook_state', {'ok': True, 'ts': int(now)})
        return 0.5
    except urllib.error.HTTPError as x:
        if x.code in (408, 429) or x.code >= 500:
            try:
                wait = float(x.headers.get('Retry-After') or 30)
            except ValueError:
                wait = 30
            wait = min(max(wait, 1), 900) if math.isfinite(wait) else 30
        else:                       # wrong or deleted webhook, or a message Discord refuses
            run('delete from outbox where id=?', (i,))
            put('hook_state', {'ok': False, 'ts': int(now), 'error': f'Discord refused the message ({x.code}).' + (' The webhook was deleted or is wrong.' if x.code in (401, 403, 404) else '')})
            return 0.5
    except (OSError, http.client.HTTPException):
        wait = min(15 * 2 ** min(tries, 6), 600)
        put('hook_state', {'ok': False, 'ts': int(now), 'error': 'Could not reach Discord. It will try again.'})
    except Exception as x:          # one bad message must not block the rest
        print('message dropped:', type(x).__name__, flush=True)     # the text could hold the webhook address
        run('delete from outbox where id=?', (i,))
        return 0.5
    run('update outbox set tries=tries+1, next=? where id=?', (int(now + wait) + 1, i))
    return wait


ENGINE = Engine()


def collect():
    first, said = True, None
    while True:
        t, began = time.time(), time.monotonic()
        try:
            r, err = read_ups(), None
        except Exception as x:
            r, err = None, str(x)
        if err != said:
            print('UPS:', err or 'reading normally', flush=True)
            said = err
        try:
            if first:
                first = False
                ENGINE.start(t)
            if r and r['watts'] and r['watts'] != get('watts'):
                put('watts', r['watts'])
            ENGINE.feed(t, r)
        except Exception as x:
            print('recorder error:', type(x).__name__, x, flush=True)
        time.sleep(max(.5, 5 - (time.monotonic() - began)))


def send():
    tick = -99
    while True:
        wait = 5
        try:
            now = time.time()
            if time.monotonic() - tick >= 20:
                tick = time.monotonic()
                ENGINE.schedules(now)
            w = send_next(now)
            if w is not None:
                wait = min(w, 20)
        except Exception as x:
            print('sender error:', type(x).__name__, x, flush=True)
        ENGINE.wake.wait(max(wait, .3))
        ENGINE.wake.clear()
