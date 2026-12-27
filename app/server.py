"""Voltlark: web page and API. Python standard library only."""
import datetime as D, ipaddress, json, os, re, signal, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit
import monitor, output, store

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')
FILES = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8'),
         '/icon.svg': ('icon.svg', 'image/svg+xml'), '/icon.png': ('icon.png', 'image/png')}
BUSY = threading.BoundedSemaphore(1)       # one heavy request at a time, to stay within the memory limit
HOSTS = [h.strip().lower() for h in os.environ.get('ALLOWED_HOSTS', '').split(',') if h.strip()]


class Busy:
    def __enter__(self):
        if not BUSY.acquire(timeout=20):
            raise store.Bad('The server is busy with other reports. Try again in a moment.')

    def __exit__(self, *a):
        BUSY.release()


def host_ok(h):
    """Only answer to an address or a home name, so another website can't reach this page through the browser."""
    name = (h or '').rsplit(':', 1)[0].strip('[]').lower() if not (h or '').endswith(']') else h.strip('[]')
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(name) and ('.' not in name or name.endswith(('.local', '.lan', '.home.arpa')) or name in HOSTS)


def day(s):
    try:
        d = D.date.fromisoformat(s)
    except (TypeError, ValueError):
        d = None
    if not d or not 2000 <= d.year <= 2100:
        raise store.Bad('That date is not valid.')
    return d


def make_report(q):
    kind = q.get('kind', 'week')
    if kind == 'custom':
        return store.report_custom(day(q.get('from')), day(q.get('to')))
    return store.report_for(kind, day(q['date']) if q.get('date') else D.date.today())


def public_config():
    return {'version': store.VERSION, 'config': store.config(), 'webhook': bool(store.get('webhook')), 'hook_state': store.get('hook_state')}


def now():
    e, t = monitor.ENGINE, int(time.time())
    c, r = store.config(), e.now
    today = store.day_ts(D.date.today())
    us, _ = store.units(today, t, c['high'], c['low'], c['jump'])
    ev = [x for x in store.events(today, t) if x['start'] >= today]
    cut = next(iter(store.events(0, t, 1, 'cut')), None)
    fresh = r and e.seen and t - e.seen < 60
    return {'time': t, 'offset': int(D.datetime.now().astimezone().utcoffset().total_seconds() // 60), 'ok': bool(fresh), 'reading': {k: r[k] for k in ('v', 'load', 'charge', 'runtime', 'status', 'model')} if r else None, 'seen': e.seen and int(e.seen), 'watts': store.get('watts', 600),
            'on_battery': bool(e.batt), 'jumps': getattr(e, 'jumps', None), 'today': store.summarise(us, ev, c['high'], c['low'], store.get('watts', 600)), 'last_cut': cut,
            'high': c['high'], 'low': c['low'], 'watching': [w['name'] for w in c['watches'] if w['on'] and store.active(w, t)], 'waiting': store.db().execute('select count(*) from outbox').fetchone()[0]}


class Web(BaseHTTPRequestHandler):
    server_version, sys_version, protocol_version, timeout = 'Voltlark', '', 'HTTP/1.1', 30

    def log_message(self, *a):
        pass

    def reply(self, code, body, kind='application/json', name=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for k, v in (('Content-Type', kind), ('Content-Length', len(body)), ('Cache-Control', 'no-cache'), ('X-Content-Type-Options', 'nosniff'), ('X-Frame-Options', 'DENY'), ('Referrer-Policy', 'no-referrer'), ('Cross-Origin-Resource-Policy', 'same-site'),
                     ('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")):
            self.send_header(k, str(v))
        if self.close_connection:
            self.send_header('Connection', 'close')
        if name:
            self.send_header('Content-Disposition', f"attachment; filename*=UTF-8''{quote(name)}")
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def handle_all(self, fn):
        # If a request body is left unread, its bytes would be taken for the next request, and a website could hide one there.
        # So the connection is closed after anything with a body, unless post() has read all of it.
        keep, self.close_connection = self.close_connection, True
        if self.command != 'POST' and not self.headers.get('Transfer-Encoding') and self.headers.get('Content-Length', '0') == '0':
            self.close_connection = keep
        self.keep = keep
        try:
            if not host_ok(self.headers.get('Host')):
                return self.reply(403, {'error': 'This address is not allowed. Add it to ALLOWED_HOSTS in the container settings.'})
            fn()
        except store.Bad as x:
            self.reply(400, {'error': str(x)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as x:
            self.close_connection = True
            print('web error:', repr(self.path.split('?')[0]), type(x).__name__, x, flush=True)
            self.reply(500, {'error': 'Something went wrong. The container log has details.'})

    def do_GET(self):
        self.handle_all(self.get)

    do_HEAD = do_GET

    def do_POST(self):
        self.handle_all(self.post)

    def get(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in FILES:
            f, kind = FILES[u.path]
            with open(os.path.join(HERE, f), 'rb') as h:
                return self.reply(200, h.read(), kind)
        # Another website can make a browser ask for these pages. It can't read the answers, but the work would load the server.
        file = u.path in ('/api/report.pdf', '/api/report.csv')         # opened as links, which can't carry the header
        if u.path.startswith('/api/') and (self.headers.get('Sec-Fetch-Site') == 'cross-site' or not file and self.headers.get('X-Voltlark') != '1'):
            return self.reply(403, {'error': 'Not allowed.'})
        if u.path == '/health':
            e = monitor.ENGINE
            ok = bool(e.seen and e.now and time.time() - e.seen < 180)
            return self.reply(200, {'ok': True, 'reading_ups': ok})
        if u.path == '/api/now':
            return self.reply(200, now())
        if u.path == '/api/series':
            try:
                h = float(q.get('hours', 24))
            except ValueError:
                raise store.Bad('Unknown range.')
            if not 0 < h <= 24 * 31:
                raise store.Bad('Unknown range.')
            t = int(time.time())
            t0 = int(t - h * 3600)
            with Busy():
                s = store.series(t0, t + 60)
            return self.reply(200, {**s, 'from': t0, 'to': t, 'events': [e for e in store.events(t0, t) if e['kind'] in ('cut', 'switch', 'off')]})
        if u.path in ('/api/report', '/api/report.pdf', '/api/report.csv'):
            data = q.get('data', 'daily')
            if data not in output.CSV:
                raise store.Bad('Unknown CSV type.')
            with Busy():
                r = make_report(q)
                if u.path == '/api/report':
                    return self.reply(200, r)
                if u.path == '/api/report.pdf':
                    return self.reply(200, output.pdf(r), 'application/pdf', output.slug(r) + '.pdf')
                return self.reply(200, output.CSV[data](r), 'text/csv; charset=utf-8', f'{output.slug(r)} {data}.csv')
        if u.path == '/api/events':
            return self.reply(200, store.events(0, int(time.time()) + 1, 500))
        if u.path == '/api/config':
            return self.reply(200, public_config())
        if u.path == '/api/watches':
            t = int(time.time())
            with Busy():
                s = {w['id']: {'active': bool(store.active(w, t)), **store.watch_stats(w, t - 30 * 86400, t)} for w in store.config()['watches']}
            return self.reply(200, s)
        self.reply(404, {'error': 'Not found.'})

    def post(self):
        n = self.headers.get_all('Content-Length') or ['']
        if len(n) != 1 or not re.fullmatch('[0-9]{1,5}', n[0]) or int(n[0]) > 65536 or self.headers.get('Transfer-Encoding'):
            return self.reply(413, {'error': 'Too much data.'})
        raw = self.rfile.read(int(n[0]))
        self.close_connection = self.keep
        # A page on another site can't add this header without permission
        if self.headers.get('X-Voltlark') != '1' or self.headers.get_content_type() != 'application/json':
            return self.reply(403, {'error': 'Not allowed.'})
        try:
            b = json.loads(raw)
            assert isinstance(b, dict)
        except (ValueError, AssertionError, RecursionError):
            raise store.Bad('The request is not valid.')
        p = self.path
        if p == '/api/config':
            new, off = store.clean(b), {w['id'] for w in store.config()['watches'] if not w['on']}
            for w in new['watches']:
                if w['on'] and w['id'] in off:          # no summary for hours it was turned off
                    w['created'] = int(time.time())
            store.put('config', new)
            return self.reply(200, public_config())
        if p == '/api/webhook':
            url = str(b.get('url') or '').strip()
            if url and not monitor.HOOK.fullmatch(url):
                raise store.Bad('That is not a Discord webhook address. It starts with https://discord.com/api/webhooks/')
            store.put('webhook', url or None)
            store.put('hook_state', None)
            store.put('hook_since', int(time.time()))
            if not url:
                store.run('delete from outbox')
            return self.reply(200, public_config())
        if p in ('/api/test', '/api/send'):
            if not store.get('webhook'):
                raise store.Bad('Add a Discord webhook in Settings first.')
            if store.db().execute('select count(*) from outbox').fetchone()[0] >= 30:
                raise store.Bad('Too many messages are already waiting to be sent.')
            if p == '/api/test':
                store.put('hook_state', None)
                monitor.ENGINE.queue(time.time(), {'embed': {'title': 'Test message', 'description': 'Voltlark can send messages to this channel.', 'color': monitor.BLUE, 'footer': {'text': 'Voltlark'}}})
            else:
                kind = b.get('kind')
                if kind not in ('week', 'month', 'quarter'):
                    raise store.Bad('Only weekly, monthly and quarterly reports can be sent.')
                monitor.ENGINE.queue(time.time(), {'report': kind, 'date': day(b.get('date')).isoformat(), 'pdf': True, 'csv': b.get('csv') is True})
            return self.reply(200, {'ok': True})
        self.reply(404, {'error': 'Not found.'})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    slots = threading.BoundedSemaphore(40)

    # Many idle connections must not use up every thread and stop the monitoring
    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        print('web error:', type(sys.exc_info()[1]).__name__, flush=True)


def main():
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # stop at once when Docker asks
    os.makedirs(store.DATA, exist_ok=True)
    store.db()
    for f in (monitor.collect, monitor.send):
        threading.Thread(target=f, daemon=True).start()
    port = int(os.environ.get('PORT', '8090'))
    print(f'Voltlark is ready on port {port}', flush=True)
    Server((os.environ.get('BIND', '0.0.0.0'), port), Web).serve_forever()


if __name__ == '__main__':
    main()
