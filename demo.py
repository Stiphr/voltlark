"""Try Voltlark without a UPS: made-up readings, a pretend UPS, and a throwaway database.

Run: python demo.py   then open http://localhost:8090
"""
import json, math, os, random, socketserver, sys, tempfile, threading, time

tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=tmp.name, NUT_HOST='127.0.0.1', NUT_PORT='34931', BIND='127.0.0.1')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app'))
import server, store

rnd = random.Random(7)


def volts(ts, drift):
    h = ts % 86400 / 3600
    return 232 + 7 * math.cos((h - 3) / 24 * 2 * math.pi) + drift


def fill(days=100):
    now = int(time.time()) // 60 * 60
    start, cuts, rows, drift = now - days * 86400, [], [], 0
    for d in range(4, days, 11):
        a = start + d * 86400 + rnd.randrange(86400) // 60 * 60
        cuts.append((a, a + 60 * rnd.choice([2, 4, 9, 17])))
    for ts in range(start, now, 60):
        drift = drift * .985 + rnd.gauss(0, 1.1)
        out = any(a <= ts < b for a, b in cuts)
        v = round(volts(ts, drift))
        rows.append((ts, None, None, None, None, 24, 80, 1500, 12) if out else (ts, v - rnd.randrange(3), v, v + rnd.randrange(3), v, 22 + rnd.randrange(5), 100, 2400, 0))
    c = store.db()
    c.execute('begin')
    c.executemany('insert into minute values(?,?,?,?,?,?,?,?,?)', rows)
    for a, b in cuts:
        c.execute('insert into event(kind,start,end,data) values(?,?,?,?)', ('cut', a, b, json.dumps({'min_charge': 100 - (b - a) // 40})))
    c.execute('commit')
    w = {'name': 'Workshop hours', 'on': True, 'days': [0, 1, 2, 3, 4], 'start': '09:00', 'end': '17:00', 'from': None, 'to': None, 'high': 245, 'low': 215, 'minutes': 2, 'alert': True, 'summary': True, 'created': start}
    store.put('config', store.clean({**store.DEFAULT, 'high': 242, 'low': 218, 'watches': [w]}))


class Pretend(socketserver.StreamRequestHandler):
    def handle(self):
        while self.rfile.readline():
            v = {'input.voltage': round(volts(time.time(), rnd.gauss(0, 1))), 'ups.load': 23, 'battery.charge': 100, 'battery.runtime': 2400, 'ups.status': 'OL', 'ups.realpower.nominal': 600, 'ups.model': 'Pretend UPS'}
            self.wfile.write(''.join(f'VAR ups {k} "{x}"\n' for k, x in v.items()).encode() + b'END LIST VAR ups\n')
            self.wfile.flush()


if __name__ == '__main__':
    fill()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    ups = socketserver.ThreadingTCPServer(('127.0.0.1', 34931), Pretend)
    ups.daemon_threads = True
    threading.Thread(target=ups.serve_forever, daemon=True).start()
    try:
        server.main()
    except KeyboardInterrupt:
        pass
