import datetime as D, json, os, socket, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
os.environ.setdefault('TZ', 'UTC')
import time; time.tzset()
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'app'))
import monitor, output, server, store

HOOK = 'https://discord.com/api/webhooks/123456789/' + 'x' * 40
T0 = int(D.datetime(2026, 12, 21, 10, 0).timestamp())   # a Monday


def rd(v=235, st='OL', charge=100, load=9):
    return {'v': v, 'load': load, 'charge': charge, 'runtime': 4900, 'status': st, 'watts': 600, 'model': 'Test'}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        store.DATA, store.DB = self.dir.name, os.path.join(self.dir.name, 'power.db')
        store.put('webhook', HOOK); store.put('hook_since', T0 + 86400 * 90)
        self.e = monitor.Engine()
        self.t = T0

    def tearDown(self):
        store.db().close(); store._tl.c = None; self.dir.cleanup()

    def feed(self, seconds, r):
        for _ in range(int(seconds / 5)):
            self.e.feed(self.t, r); self.t += 5

    def titles(self):
        return [json.loads(b).get('embed', {}).get('title') for b, in store.db().execute('select body from outbox order by id')]

    def kinds(self):
        return [(e['kind'], e['seconds']) for e in reversed(store.events(0, self.t + 9e6))]

    def cfg(self, fn):
        c = json.loads(json.dumps(store.config())); fn(c); store.put('config', store.clean(c))


class Recorder(Base):
    def test_power_cut(self):
        self.feed(120, rd()); self.feed(160, rd(0, 'OB DISCHRG', 71)); self.feed(60, rd(240, 'OL CHRG', 72))
        self.assertEqual(self.kinds(), [('cut', 160)])
        self.assertEqual(self.titles(), ['Power cut', 'Power is back'])
        self.assertEqual(store.events(0, self.t)[0]['min_charge'], 71)

    def test_short_switch_makes_no_noise(self):
        self.feed(60, rd()); self.feed(5, rd(290, 'OB')); self.feed(60, rd())
        self.assertEqual(self.kinds(), [('switch', 5)]); self.assertEqual(self.titles(), [])

    def test_battery_alert_once(self):
        self.feed(60, rd()); self.feed(60, rd(0, 'OB', 80)); self.feed(60, rd(0, 'OB', 49)); self.feed(60, rd(0, 'OB LB', 9))
        self.assertEqual(self.titles(), ['Power cut', 'UPS battery is getting low'])

    def test_zero_volts_not_in_averages(self):
        self.feed(300, rd(240)); self.feed(300, rd(0, 'OB', 80)); self.feed(300, rd(240))
        r = store.report(T0, T0 + 3600, 'x', 'custom')
        self.assertEqual((r['lo'], round(r['avg']), r['cuts'], r['cut_seconds']), (240, 240, 1, 300))

    def test_high_voltage(self):
        self.feed(120, rd()); self.feed(600, rd(270)); self.feed(300, rd())
        self.assertEqual(self.titles(), ['Voltage is too high'])
        k = store.events(0, self.t)
        self.assertEqual((k[0]['kind'], k[0]['seconds'], k[0]['peak']), ('high', 600, 270))
        self.feed(600, rd(270)); self.feed(180, rd())
        self.assertEqual(len(self.titles()), 1, 'repeat inside the cooldown')
        self.feed(3600, rd()); self.feed(600, rd(270)); self.feed(120, rd())
        self.assertEqual(len(self.titles()), 2)

    def test_brief_high_is_ignored(self):
        self.feed(120, rd()); self.feed(60, rd(270)); self.feed(180, rd()); self.assertEqual(self.kinds(), [])

    def test_low_voltage(self):
        self.feed(120, rd()); self.feed(240, rd(190)); self.feed(180, rd()); self.assertEqual(self.titles(), ['Voltage is too low'])

    def test_jumps(self):
        self.cfg(lambda c: c['alerts']['jumps'].update(on=True, count=5))
        for i in range(10): self.feed(60, rd(230 if i % 2 else 245))
        self.assertEqual(self.titles(), ['The voltage is jumping around']); self.assertEqual(self.kinds()[0][0], 'jumps')

    def test_ups_lost(self):
        self.feed(120, rd()); self.feed(400, None); self.feed(60, rd())
        self.assertEqual(self.titles(), ['The UPS is not answering', 'The UPS is answering again']); self.assertEqual(self.kinds()[0][0], 'lost')

    def test_ups_missing_from_the_start(self):
        self.feed(400, None); self.assertEqual(self.titles(), ['The UPS is not answering'])

    def test_quiet_hours(self):
        self.cfg(lambda c: c['quiet'].update(on=True, start='09:00', end='12:00'))
        self.feed(120, rd()); self.feed(600, rd(270)); self.feed(120, rd()); self.feed(60, rd(0, 'OB')); self.feed(60, rd())
        self.assertEqual(self.titles(), ['Power cut', 'Power is back'])

    def test_shutdown_in_a_cut(self):
        self.feed(120, rd()); self.feed(1200, rd(0, 'OB', 60)); self.e.flush()
        e2 = monitor.Engine(); e2.start(self.t + 7200)
        ev = {e['kind']: e for e in store.events(0, self.t + 9000)}
        self.assertTrue(ev['cut']['shutdown']); self.assertTrue(ev['off']['during_cut']); self.assertEqual(self.titles()[-1], 'Monitoring is running again')

    def test_quick_restart_is_silent(self):
        self.feed(180, rd()); self.e.flush(); monitor.Engine().start(self.t + 60); self.assertEqual((self.kinds(), self.titles()), ([], []))

    def test_no_webhook_no_queue(self):
        store.put('webhook', None); self.feed(60, rd()); self.feed(60, rd(0, 'OB')); self.feed(30, rd())
        self.assertEqual(self.titles(), []); self.assertEqual(len(self.kinds()), 1)

    def test_restart_during_a_cut_carries_on(self):
        self.feed(120, rd()); self.feed(180, rd(0, 'OB', 70)); self.e.flush()
        self.e = monitor.Engine(); self.t += 20; self.e.start(self.t); self.feed(60, rd(0, 'OB', 65)); self.feed(30, rd())
        self.assertEqual(self.kinds(), [('cut', 260)]); self.assertEqual(self.titles(), ['Power cut', 'Power is back'])

    def test_restarts_while_ups_is_missing(self):
        for _ in range(3):
            self.e.start(self.t); self.feed(400, None); self.e = monitor.Engine()
        self.assertEqual([k for k, s in self.kinds()], ['lost'] * 3); self.assertEqual(sum(s is None for k, s in self.kinds()), 1)

    def test_cut_on_a_ups_without_voltage(self):
        self.feed(60, rd(None)); self.feed(60, rd(None, 'OB')); self.feed(30, rd(None)); self.assertEqual(self.kinds(), [('cut', 60)])

    def test_alert_after_quiet_hours(self):
        self.cfg(lambda c: c['quiet'].update(on=True, start='09:00', end='10:30'))
        self.feed(1500, rd(270)); self.assertEqual(self.titles(), []); self.feed(900, rd(270)); self.assertEqual(self.titles(), ['Voltage is too high'])

    def test_wrong_clock_keeps_readings(self):
        self.feed(300, rd()); n = lambda: store.db().execute('select count(*) from minute where ts<?', (T0 + 9999,)).fetchone()[0]
        a = n(); self.t += 86400 * 5000; self.feed(300, rd()); self.assertGreaterEqual(n(), a)
        self.t = T0 + 600; self.feed(400, None); self.assertIn('lost', [k for k, s in self.kinds()])

    def test_old_minutes_are_removed(self):
        store.run('insert into minute(ts) values(?)', (T0 - (monitor.KEEP_DAYS + 1) * 86400,)); self.feed(7300, rd())
        self.assertGreaterEqual(store.db().execute('select min(ts) from minute').fetchone()[0], T0)

    def test_hour_counted_once(self):
        self.feed(1200, rd()); self.e.flush(); self.e.roll(T0 // 3600 * 3600)
        r = store.report(T0, T0 + 3600, 'x', 'custom'); self.assertEqual((r['hours'], r['total_hours']), (1, 1))

    def test_last_cut_behind_many_events(self):
        self.e.add('cut', T0, T0 + 60)
        for i in range(500): self.e.add('high', T0 + 100 + i, T0 + 101 + i)
        self.assertEqual(server.now()['last_cut']['start'], T0)

    def test_restart_right_after_an_alert(self):
        self.feed(60, rd()); self.feed(30, rd(0, 'OB', 40)); self.e = monitor.Engine(); self.e.start(self.t); self.feed(60, rd(0, 'OB', 39)); self.feed(10, rd())
        self.assertEqual(self.titles(), ['Power cut', 'UPS battery is getting low', 'Power is back'] if self.titles()[0] == 'Power cut' else ['UPS battery is getting low', 'Power cut', 'Power is back'])

    def test_gap_ends_a_high_run(self):
        self.feed(120, rd(270)); self.t += 86400; self.feed(120, rd(270)); self.feed(180, rd()); self.assertEqual(self.kinds(), [])
        self.feed(600, rd(270)); self.t += 86400; self.feed(600, rd(270)); self.feed(180, rd()); self.assertEqual(self.kinds(), [('high', 600)] * 2)

    def test_load_alert_after_quiet_hours(self):
        self.cfg(lambda c: c['quiet'].update(on=True, start='09:00', end='10:30'))
        self.feed(1500, rd(load=95)); self.assertEqual(self.titles(), []); self.feed(900, rd(load=95)); self.feed(120, rd())
        self.assertEqual(self.titles(), ['The UPS load is high']); self.assertEqual(self.kinds(), [('load', 2400)])

    def test_clock_set_back_in_a_cut(self):
        self.feed(60, rd()); self.feed(5, rd(0, 'OB')); self.t -= 3600; self.feed(120, rd(0, 'OB')); self.feed(10, rd())
        self.assertEqual(self.titles(), ['Power cut', 'Power is back']); self.assertEqual(self.kinds(), [('cut', 120)])

    def test_clock_far_ahead_for_hours(self):
        self.feed(6000, rd()); self.e.flush(); n = lambda: store.db().execute('select count(*) from minute where ts between ? and ?', (T0, T0 + 9999)).fetchone()[0]; a = n()
        for day in range(3, 9): store.run('insert into minute(ts) values(?)', (T0 - 86400 * day,))      # at most one day goes each hour
        self.t += 86400 * 5000; self.feed(7300, rd()); self.assertEqual(n(), a)
        t = T0 + 86400; monitor.Engine().start(t); self.assertEqual(self.titles()[-1:], ['Monitoring is running again']); self.assertTrue(all((s or 0) < 86400 for k, s in self.kinds()))

    def test_slow_cut_alert_is_not_late(self):
        self.cfg(lambda c: c['alerts']['cut'].update(seconds=300)); self.feed(60, rd()); self.feed(320, rd(0, 'OB'))
        self.assertLess(self.t - store.db().execute('select created from outbox').fetchone()[0], 60)

    def test_report_during_a_cut(self):
        now = int(time.time()); self.e.add('cut', now - 600); r = store.report(now - 3600, now + 3600, 'x', 'custom')
        self.assertTrue(r['cut_min']); self.assertAlmostEqual(r['cut_seconds'], 600, delta=5)

    def test_hour_rollup(self):
        self.feed(3700, rd(240)); self.assertGreaterEqual(store.db().execute('select count(*) from hour').fetchone()[0], 1)


W = {'name': 'Workshop', 'on': True, 'days': [0], 'start': '09:00', 'end': '10:30', 'from': None, 'to': None, 'high': 250, 'low': 210, 'minutes': 2, 'alert': True, 'summary': True, 'created': 1}


class Schedules(Base):
    def test_watch_limits_and_summary(self):
        self.cfg(lambda c: c['watches'].append(dict(W)))
        self.feed(120, rd()); self.feed(300, rd(255)); self.feed(1500, rd())
        self.assertEqual(self.titles(), ['Voltage is too high'])
        self.assertEqual(store.events(0, self.t)[0]['watch'], 'Workshop')
        self.e.flush(); self.e.schedules(self.t + 120); self.e.schedules(self.t + 200)
        self.assertEqual(self.titles()[1:], ['Watch finished: Workshop'])
        self.feed(300, rd(255)); self.feed(120, rd()); self.assertEqual(len(self.titles()), 2, 'outside the watch the normal limit applies')

    def test_overnight(self):
        w = {**W, 'start': '22:00', 'end': '06:00'}
        mon = D.datetime(2026, 12, 28)
        f = lambda h: bool(store.active(w, int((mon + D.timedelta(hours=h)).timestamp())))
        self.assertEqual([f(5), f(21), f(23), f(29), f(31), f(47)], [False, False, True, True, False, False])

    def test_turning_on_sends_no_old_summary(self):
        self.cfg(lambda c: c['watches'].append({**W, 'on': False, 'id': 'abcd'})); c = store.config(); c['watches'][0]['on'] = True
        srv = server.Server(('127.0.0.1', 0), server.Web); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        q = urllib.request.Request(f'http://127.0.0.1:{srv.server_port}/api/config', json.dumps(c).encode(), {'Content-Type': 'application/json', 'X-Voltlark': '1'})
        with urllib.request.urlopen(q, timeout=9): pass
        self.assertAlmostEqual(store.config()['watches'][0]['created'], time.time(), delta=5)

    def test_dates(self):
        w = {**W, 'from': '2027-01-01', 'to': '2027-01-04'}
        self.assertIsNone(store.occurrence(w, D.date(2026, 12, 28))); self.assertTrue(store.occurrence(w, D.date(2027, 1, 4))); self.assertIsNone(store.occurrence(w, D.date(2027, 1, 11)))

    def test_reports_sent_once(self):
        store.put('hook_since', T0 - 86400 * 40)
        at = lambda *a: int(D.datetime(*a).timestamp())
        rows = lambda: [(b['report'], b['date']) for b in (json.loads(x) for x, in store.db().execute('select body from outbox order by id'))]
        self.e.schedules(at(2026, 12, 28, 8, 59)); a = rows()
        self.assertEqual(a, [('month', '2026-11-01')])
        self.e.schedules(at(2026, 12, 28, 9, 0)); self.e.schedules(at(2026, 12, 28, 9, 5)); self.assertEqual(rows()[1:], [('week', '2026-12-21')])
        self.e.schedules(at(2027, 1, 1, 9, 0)); self.assertEqual(rows()[2:], [('month', '2026-12-01'), ('quarter', '2026-10-01')])

    def test_new_webhook_sends_nothing_old(self):
        store.put('hook_since', T0); self.e.schedules(T0 + 86400 * 2); self.assertEqual(store.db().execute('select count(*) from outbox').fetchone()[0], 1)  # today's Monday report only

    def test_periods(self):
        p = lambda k, *d: store.period(k, D.date(*d))
        self.assertEqual(p('quarter', 2026, 12, 31)[:2], (D.date(2026, 10, 1), D.date(2027, 1, 1)))
        self.assertEqual(p('month', 2028, 2, 29)[:2], (D.date(2028, 2, 1), D.date(2028, 3, 1)))
        self.assertEqual(p('week', 2027, 1, 1)[:2], (D.date(2026, 12, 28), D.date(2027, 1, 4)))


class Discord(Base):
    def serve(self, codes):
        got = []

        class H(BaseHTTPRequestHandler):
            def do_POST(s):
                got.append((s.headers, s.rfile.read(int(s.headers['Content-Length'])))); c = codes.pop(0) if codes else 204
                s.send_response(c)
                if c == 429: s.send_header('Retry-After', '7')
                s.send_header('Content-Length', '0'); s.end_headers()
            def log_message(s, *a): pass
        srv = HTTPServer(('127.0.0.1', 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        store.put('webhook', f'http://127.0.0.1:{srv.server_port}/hook'); return got

    def test_report_with_files(self):
        got = self.serve([]); self.feed(3700, rd(240))
        self.e.queue(self.t, {'report': 'week', 'date': '2026-12-21', 'pdf': True, 'csv': True})
        self.assertEqual(monitor.send_next(self.t), .5); b = got[0][1]
        self.assertIn(b'Weekly power report', b); self.assertIn(b'%PDF-1.4', b); self.assertIn(b'daily.csv', b); self.assertIsNone(monitor.send_next(self.t))

    def test_retry_and_drop(self):
        got = self.serve([429, 500, 404]); self.e.queue(self.t, {'embed': {'title': 'a'}})
        self.assertEqual(monitor.send_next(self.t), 7); self.assertGreater(monitor.send_next(self.t + 1), 5); self.assertEqual(len(got), 1)
        monitor.send_next(self.t + 10); monitor.send_next(self.t + 100); self.assertEqual(len(got), 3)
        self.assertIsNone(monitor.send_next(self.t + 101)); self.assertIn('deleted or is wrong', store.get('hook_state')['error'])

    def test_broken_answer_is_retried(self):
        s = socket.create_server(('127.0.0.1', 0)); self.addCleanup(s.close)

        def bad():
            c, _ = s.accept(); c.recv(65536); c.sendall(b'nonsense\r\n\r\n'); c.close()
        threading.Thread(target=bad, daemon=True).start(); store.put('webhook', f'http://127.0.0.1:{s.getsockname()[1]}/hook')
        self.e.queue(self.t, {'embed': {'title': 'Power cut'}}); self.assertEqual(monitor.send_next(self.t), 15); self.assertEqual(self.titles(), ['Power cut'])

    def test_outage_answers_are_retried(self):
        for code in (408, 520, 522, 524):
            self.serve([code]); store.run('delete from outbox'); self.e.queue(self.t, {'embed': {'title': 'a'}}); self.assertEqual(monitor.send_next(self.t), 30, code); self.assertEqual(len(self.titles()), 1)

    def test_offline_then_late(self):
        store.put('webhook', 'http://127.0.0.1:9/hook'); self.e.queue(self.t, {'embed': {'title': 'Power cut'}}); self.assertEqual(monitor.send_next(self.t), 15)
        got = self.serve([]); monitor.send_next(self.t + 900); self.assertIn(b'Sent late', got[0][1])


class Settings(Base):
    def test_bad_values(self):
        for f in (lambda c: c.update(high=9999), lambda c: c.update(high=True), lambda c: c['quiet'].update(start='25:00'), lambda c: c['watches'].append({**W, 'days': []}), lambda c: c['watches'].append({**W, 'name': ' '}),
                  lambda c: c['watches'].append({**W, 'end': '09:00'}), lambda c: c['watches'].append({**W, 'from': 'soon'}), lambda c: c['alerts'].pop('cut'), lambda c: c.update(watches='x')):
            with self.assertRaises(store.Bad): self.cfg(f)

    def test_unknown_fields_dropped(self):
        c = json.loads(json.dumps(store.DEFAULT)); c['evil'] = 1; self.assertNotIn('evil', store.clean(c)); self.assertEqual(store.clean(store.DEFAULT), store.DEFAULT)

    def test_webhook_addresses(self):
        ok = monitor.HOOK.fullmatch
        self.assertTrue(ok(HOOK)); self.assertTrue(ok(HOOK.replace('discord.com', 'canary.discord.com')))
        for u in ('http://discord.com/api/webhooks/123456/' + 'x' * 40, HOOK.replace('discord.com', 'discord.com.evil.io'), 'https://evil.io/?' + HOOK, HOOK + '/../x', 'http://192.168.1.1/', HOOK[:-1] + '\u00e9', HOOK.replace('1234', '\u0663\u0663\u0663\u0663')): self.assertFalse(ok(u), u)

    def test_hosts(self):
        for h in ('192.168.1.10:8090', 'localhost:1', 'tower', 'tower.local:8090', '[::1]:80'): self.assertTrue(server.host_ok(h), h)
        for h in ('evil.com', 'evil.com:8090', '', None, '192.168.1.10.evil.com'): self.assertFalse(server.host_ok(h), h)

    def test_broken_name(self):
        self.cfg(lambda c: c['watches'].append({**W, 'name': 'a\ud83d\n b'})); self.assertEqual(store.config()['watches'][0]['name'], 'a b')

    def test_no_temp_files(self):
        self.assertEqual(store.db().execute('pragma temp_store').fetchone()[0], 2)

    def test_csv_formulas(self):
        self.assertTrue(output._csv([['=1+1', -5, None]]).decode('utf-8-sig').startswith("'=1+1,-5,"))


class Nut(Base):
    def test_values(self):
        s = socket.create_server(('127.0.0.1', 0)); self.addCleanup(s.close)

        def ups():
            c, _ = s.accept(); c.recv(99); c.sendall(b'BEGIN LIST VAR ups\nVAR ups input.voltage "nan"\nVAR ups ups.load "inf"\nVAR ups battery.charge "97"\nVAR ups ups.status "OL"\nEND LIST VAR ups\n'); c.close()
        threading.Thread(target=ups, daemon=True).start(); old = monitor.PORT; monitor.PORT = s.getsockname()[1]
        try: r = monitor.read_ups()
        finally: monitor.PORT = old
        self.assertEqual((r['v'], r['load'], r['charge'], r['status']), (None, None, 97, 'OL'))


class Http(Base):
    def serve(self):
        srv = server.Server(('127.0.0.1', 0), server.Web); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown); return srv.server_port

    def raw(self, port, data):
        with socket.create_connection(('127.0.0.1', port), timeout=5) as s:
            s.sendall(data); s.settimeout(1); out = b''
            try:
                while x := s.recv(65536): out += x
            except (TimeoutError, ConnectionResetError): pass
            return out

    def test_no_hidden_second_request(self):
        """The unread body of a refused request must never run as a request of its own."""
        port = self.serve(); store.put('webhook', None); body = json.dumps({'url': HOOK}).encode(); J = b'X-Voltlark: 1\r\nContent-Type: application/json\r\n'
        hidden = b'POST /api/webhook HTTP/1.1\r\nHost: 127.0.0.1\r\n' + J + b'Content-Length: %d\r\n\r\n' % len(body) + body; n = b'Content-Length: %d\r\n' % len(hidden)
        for start in (b'POST / HTTP/1.1\r\nHost: evil.example\r\n' + n, b'GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n' + n, b'HEAD / HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n', b'POST /api/test HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: \xb2\r\n',
                      b'POST /api/test HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0\r\n' + n, b'POST /api/test HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\nContent-Length: 0\r\n', b'POST /api/test HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 99999999\r\n'):
            self.raw(port, start + b'\r\n' + hidden); self.assertIsNone(store.get('webhook'), start)
        self.raw(port, hidden); self.assertEqual(store.get('webhook'), HOOK)

    def test_connection_is_reused(self):
        out = self.raw(self.serve(), b'GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n' * 2); self.assertEqual(out.count(b'HTTP/1.1 200'), 2)

    def test_connection_limit(self):
        port = self.serve(); before = threading.active_count(); idle = [socket.create_connection(('127.0.0.1', port)) for _ in range(120)]
        time.sleep(.3); self.assertLessEqual(threading.active_count() - before, 41)
        for s in idle: s.close()
        time.sleep(.3); self.assertIn(b'200 OK', self.raw(port, b'GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n'))

    def test_web(self):
        srv = server.Server(('127.0.0.1', 0), server.Web); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        base = f'http://127.0.0.1:{srv.server_port}'

        def go(path, body=None, **hd):
            q = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, hd)
            try:
                with urllib.request.urlopen(q, timeout=9) as r: return r.status, r.read()
            except urllib.error.HTTPError as x: return x.code, x.read()
        J = {'Content-Type': 'application/json', 'X-Voltlark': '1'}
        self.assertEqual(go('/api/report')[0], 403); self.assertEqual(go('/api/report.csv', **{'Sec-Fetch-Site': 'cross-site'})[0], 403); self.assertEqual(go('/api/report.pdf')[0], 200)
        for p in ('/', '/app.js', '/style.css', '/api/now', '/api/series', '/api/report', '/api/report.pdf', '/api/report.csv?data=minute', '/api/events', '/api/config', '/api/watches', '/health'): self.assertEqual(go(p, **J)[0], 200, p)
        for p, c in (('/../store.py', 404), ('/api/report?kind=year', 400), ('/api/report?date=x', 400), ('/api/report.csv?data=../x', 400), ('/api/series?hours=nan', 400), ('/api/report?kind=custom&from=0001-01-01&to=0001-01-02', 400), ('/api/report?kind=custom&from=9999-12-30&to=9999-12-31', 400), ('/api/report?kind=custom&from=2020-01-01&to=2026-01-01', 400), ('/api/series?hours=9600', 400)): self.assertEqual(go(p, **J)[0], c, p)
        self.assertEqual(go('/api/config', Host='evil.com')[0], 403)
        self.assertEqual(go('/api/test', {}, **{'Content-Type': 'application/json'})[0], 403)
        self.assertEqual(go('/api/webhook', {'url': 'http://192.168.1.1/'}, **J)[0], 400)
        self.assertEqual(go('/api/webhook', {'url': HOOK}, **J)[0], 200)
        self.assertNotIn(b'xxxxxxxx', go('/api/config', **J)[1])
        self.assertEqual(go('/api/send', {'kind': 'week', 'date': '0001-01-01'}, **J)[0], 400)
        self.assertEqual({go('/api/test', {}, **J)[0] for _ in range(30)}, {200}); self.assertEqual(go('/api/test', {}, **J)[0], 400, 'too many waiting')
        self.assertEqual(go('/api/config', {**store.DEFAULT, 'watches': [{**W, 'days': 5}]}, **J)[0], 400)
        self.assertEqual(go('/api/config', {'high': 1}, **J)[0], 400); self.assertEqual(go('/api/config', store.DEFAULT, **J)[0], 200)


if __name__ == '__main__':
    unittest.main()
