import datetime as D, json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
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
        for u in ('http://discord.com/api/webhooks/123456/' + 'x' * 40, HOOK.replace('discord.com', 'discord.com.evil.io'), 'https://evil.io/?' + HOOK, HOOK + '/../x', 'http://192.168.1.1/'): self.assertFalse(ok(u), u)

    def test_hosts(self):
        for h in ('192.168.1.10:8090', 'localhost:1', 'tower', 'tower.local:8090', '[::1]:80'): self.assertTrue(server.host_ok(h), h)
        for h in ('evil.com', 'evil.com:8090', '', None, '192.168.1.10.evil.com'): self.assertFalse(server.host_ok(h), h)

    def test_csv_formulas(self):
        self.assertTrue(output._csv([['=1+1', -5, None]]).startswith("'=1+1,-5,"))


class Http(Base):
    def test_web(self):
        srv = server.Server(('127.0.0.1', 0), server.Web); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        base = f'http://127.0.0.1:{srv.server_port}'

        def go(path, body=None, **hd):
            q = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, hd)
            try:
                with urllib.request.urlopen(q, timeout=9) as r: return r.status, r.read()
            except urllib.error.HTTPError as x: return x.code, x.read()
        J = {'Content-Type': 'application/json', 'X-Voltlark': '1'}
        for p in ('/', '/app.js', '/style.css', '/api/now', '/api/series', '/api/report', '/api/report.pdf', '/api/report.csv?data=minute', '/api/events', '/api/config', '/api/watches', '/health'): self.assertEqual(go(p)[0], 200, p)
        for p, c in (('/../store.py', 404), ('/api/report?kind=year', 400), ('/api/report?date=x', 400), ('/api/report.csv?data=../x', 400), ('/api/series?hours=nan', 400), ('/api/report?kind=custom&from=2020-01-01&to=2026-01-01', 400)): self.assertEqual(go(p)[0], c, p)
        self.assertEqual(go('/api/config', Host='evil.com')[0], 403)
        self.assertEqual(go('/api/test', {}, **{'Content-Type': 'application/json'})[0], 403)
        self.assertEqual(go('/api/webhook', {'url': 'http://192.168.1.1/'}, **J)[0], 400)
        self.assertEqual(go('/api/webhook', {'url': HOOK}, **J)[0], 200)
        self.assertNotIn(b'xxxxxxxx', go('/api/config')[1])
        self.assertEqual(go('/api/config', {'high': 1}, **J)[0], 400); self.assertEqual(go('/api/config', store.DEFAULT, **J)[0], 200)


if __name__ == '__main__':
    unittest.main()
