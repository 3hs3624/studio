"""Load test: virtual users against a running server over HTTP (L1, ADR-047).

Standard library only, so it runs wherever the product runs. Each virtual user signs in through the login form
(CSRF and session cookies like a browser), then repeats a scenario for the test duration:

- agents: home, work list of incidents, incident queue API, one incident detail, and every `write_every`-th
  iteration creates an incident through the API;
- requesters: home, portal list, own incidents API, and every `write_every`-th iteration reports an incident.

Latency is recorded per step after the ramp-up (every user signed in); the report gives requests, errors, p50/p95/p99 and throughput, and `verdict`
checks them against thresholds. Behind a TLS-terminating proxy the server sees `X-Forwarded-Proto: https`
(TRUST_PROXY_HEADERS=1); the cookie jar here keeps Secure cookies on plain HTTP for that reason.
"""
import http.client
import json
import random
import re
import statistics
import threading
import time
import uuid
from urllib.parse import urlencode, urlsplit

CSRF_INPUT = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class Client:
    """One browser-like session: cookies, CSRF, redirects within the same host."""

    def __init__(self, base_url, forwarded_https=False, timeout=30):
        parts = urlsplit(base_url)
        self.scheme, self.host = parts.scheme, parts.netloc
        self.forwarded_https = forwarded_https
        self.timeout = timeout
        self.cookies = {}
        self.local = None

    def _connection(self):
        if self.local is None:
            cls = http.client.HTTPSConnection if self.scheme == 'https' else http.client.HTTPConnection
            self.local = cls(self.host, timeout=self.timeout)
        return self.local

    def request(self, method, path, body=None, headers=None, follow=True):
        headers = dict(headers or {})
        if self.cookies: headers['Cookie'] = '; '.join(f'{k}={v}' for k, v in self.cookies.items())
        if self.forwarded_https: headers['X-Forwarded-Proto'] = 'https'
        origin = ('https' if self.forwarded_https else self.scheme) + '://' + self.host
        if method != 'GET': headers.setdefault('Referer', origin + '/'); headers.setdefault('Origin', origin)
        for attempt in range(2):
            try:
                connection = self._connection()
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                data = response.read()
                break
            except (http.client.HTTPException, OSError):
                self.local = None  # the server closed a kept-alive connection: reconnect once
                if attempt: raise
        for name, value in response.getheaders():
            if name.lower() == 'set-cookie':
                pair = value.split(';', 1)[0]
                key, _, val = pair.partition('=')
                self.cookies[key.strip()] = val.strip()
        if follow and response.status in (301, 302, 303) and method in ('GET', 'POST'):
            location = response.getheader('Location', '/')
            target = urlsplit(location)
            return self.request('GET', (target.path or '/') + (('?' + target.query) if target.query else ''), follow=True)
        return response.status, data

    def login(self, username, password):
        status, page = self.request('GET', '/login/')
        match = CSRF_INPUT.search(page.decode('utf-8', 'replace'))
        if status != 200 or not match: raise RuntimeError(f'login page {status}')
        body = urlencode(dict(username=username, password=password, csrfmiddlewaretoken=match.group(1)))
        status, page = self.request('POST', '/login/', body, {'Content-Type': 'application/x-www-form-urlencoded'})
        if status != 200 or 'name="password"' in page.decode('utf-8', 'replace'):  # the form came back: refused
            raise RuntimeError(f'login failed {status}: ' + re.sub(r'\s+', ' ', page.decode('utf-8', 'replace'))[:160])
        return True

    def api(self, method, path, payload=None):
        headers = {'Accept': 'application/json'}
        body = None
        if method != 'GET':
            headers.update({'Content-Type': 'application/json', 'X-CSRFToken': self.cookies.get('csrftoken', ''), 'Idempotency-Key': uuid.uuid4().hex})
            body = json.dumps(payload or {})
        status, data = self.request(method, path, body, headers, follow=False)
        try: return status, json.loads(data or b'{}')
        except ValueError: return status, {}


class Recorder:
    def __init__(self, measure_from=0.0):
        self.measure_from = measure_from  # perf_counter value: earlier requests (ramp-up, sign-in storm) are not counted
        self.lock = threading.Lock()
        self.samples = {}  # step -> [ms]
        self.errors = {}   # step -> count
        self.examples = {}

    def add(self, step, started, ok, detail=''):
        elapsed = (time.perf_counter() - started) * 1000
        if started < self.measure_from: return
        with self.lock:
            self.samples.setdefault(step, []).append(elapsed)
            if not ok:
                self.errors[step] = self.errors.get(step, 0) + 1
                self.examples.setdefault(step, detail)


def percentile(values, p):
    ordered = sorted(values)
    if not ordered: return 0.0
    index = max(0, min(len(ordered) - 1, int(round(p / 100 * len(ordered))) - 1))
    return ordered[index]


def timed(recorder, step, call, expect=(200,)):
    started = time.perf_counter()
    try:
        status, data = call()
    except Exception as exc:  # network errors count as failures, never stop the user
        recorder.add(step, started, False, type(exc).__name__)
        return None
    recorder.add(step, started, status in expect, f'HTTP {status}')
    return data if status in expect else None


def agent_iteration(client, recorder, iteration, write_every):
    timed(recorder, 'GET /', lambda: client.request('GET', '/'))
    timed(recorder, 'GET /work/incidents', lambda: client.request('GET', '/work/incidents'))
    data = timed(recorder, 'GET /api/v1/incidents?scope=queue', lambda: client.api('GET', '/api/v1/incidents?scope=queue&limit=25'))
    items = (data or {}).get('items') or []
    if items:
        ident = random.choice(items)['id']
        timed(recorder, 'GET /work/incidents/<id>', lambda: client.request('GET', f'/work/incidents/{ident}'))
    if write_every and iteration % write_every == 0:
        timed(recorder, 'POST /api/v1/incidents', lambda: client.api('POST', '/api/v1/incidents',
              dict(title=f'부하 시험 {uuid.uuid4().hex[:6]}', description='load test', impact=3, urgency=3)), expect=(201,))


def requester_iteration(client, recorder, iteration, write_every):
    timed(recorder, 'GET /', lambda: client.request('GET', '/'))
    timed(recorder, 'GET /portal/incidents', lambda: client.request('GET', '/portal/incidents'))
    timed(recorder, 'GET /api/v1/incidents?scope=mine', lambda: client.api('GET', '/api/v1/incidents?scope=mine&limit=25'))
    if write_every and iteration % write_every == 0:
        timed(recorder, 'POST /api/v1/incidents', lambda: client.api('POST', '/api/v1/incidents',
              dict(title=f'부하 시험 {uuid.uuid4().hex[:6]}', description='load test', impact=3, urgency=3)), expect=(201,))


def run(base_url, accounts, password, duration=60, ramp=10, think_ms=0, write_every=10, forwarded_https=False):
    """accounts: [(username, 'agent'|'requester')]. Returns the report dict."""
    recorder = Recorder(time.perf_counter() + ramp)  # steady state only: sign-ins (password hashing) load the ramp
    logins = Recorder()
    deadline = [None]
    iterations = [0]
    lock = threading.Lock()

    def user(index, username, kind):
        time.sleep(ramp * index / max(1, len(accounts)))
        client = Client(base_url, forwarded_https)
        started = time.perf_counter()
        try:
            client.login(username, password)
            logins.add('login', started, True)
        except Exception as exc:
            logins.add('login', started, False, str(exc)); return
        step = agent_iteration if kind == 'agent' else requester_iteration
        iteration = 0
        while time.monotonic() < deadline[0]:
            iteration += 1
            step(client, recorder, iteration, write_every)
            if think_ms: time.sleep(random.uniform(0, 2 * think_ms) / 1000)
        with lock: iterations[0] += iteration

    deadline[0] = time.monotonic() + ramp + duration
    threads = [threading.Thread(target=user, args=(i, name, kind), daemon=True) for i, (name, kind) in enumerate(accounts)]
    started = time.monotonic()
    for t in threads: t.start()
    for t in threads: t.join(timeout=ramp + duration + 120)
    elapsed = time.monotonic() - started - ramp
    return report(recorder, logins, elapsed, len(accounts), iterations[0])


def report(recorder, logins, elapsed, users, iterations):
    steps = []
    total = errors = 0
    for step, values in sorted(recorder.samples.items()):
        err = recorder.errors.get(step, 0)
        total += len(values); errors += err
        steps.append(dict(step=step, requests=len(values), errors=err, p50=statistics.median(values), p95=percentile(values, 95),
                          p99=percentile(values, 99), max=max(values), example=recorder.examples.get(step, '')))
    everything = [v for values in recorder.samples.values() for v in values]
    login_values = logins.samples.get('login', [])
    return dict(users=users, elapsed=elapsed, iterations=iterations, requests=total, errors=errors,
                error_rate=(errors / total) if total else 1.0, throughput=total / elapsed if elapsed else 0.0,
                p50=statistics.median(everything) if everything else 0.0, p95=percentile(everything, 95), p99=percentile(everything, 99),
                logins=len(login_values), login_errors=logins.errors.get('login', 0), login_p95=percentile(login_values, 95),
                login_example=logins.examples.get('login', ''), steps=steps)


def verdict(result, p95_ms, max_error_rate):
    """List of threshold violations (empty = pass)."""
    problems = []
    if result['login_errors']: problems.append(f"로그인 실패 {result['login_errors']}건 ({result['login_example']})")
    if result['requests'] == 0: problems.append('요청이 없습니다')
    if result['error_rate'] > max_error_rate: problems.append(f"오류율 {result['error_rate']:.2%} > {max_error_rate:.2%}")
    for step in result['steps']:
        if step['p95'] > p95_ms: problems.append(f"{step['step']} p95 {step['p95']:.0f}ms > {p95_ms}ms")
    return problems


def markdown(result, title='부하 시험 결과'):
    lines = [f'# {title}', '',
             f"- 가상 사용자 {result['users']}명 · 측정 구간 {result['elapsed']:.0f}초 · 반복 {result['iterations']:,}회 · 요청 {result['requests']:,}건 · 처리량 {result['throughput']:.1f} req/s",
             f"- 오류 {result['errors']}건 ({result['error_rate']:.2%}) · 전체 p50 {result['p50']:.0f}ms · p95 {result['p95']:.0f}ms · p99 {result['p99']:.0f}ms",
             f"- 로그인 {result['logins']}건 · 실패 {result['login_errors']}건 · p95 {result['login_p95']:.0f}ms", '',
             '| 단계 | 요청 | 오류 | p50 (ms) | p95 (ms) | p99 (ms) | 최대 (ms) |', '|---|---|---|---|---|---|---|']
    for s in result['steps']:
        lines.append(f"| {s['step']} | {s['requests']:,} | {s['errors']} | {s['p50']:.0f} | {s['p95']:.0f} | {s['p99']:.0f} | {s['max']:.0f} |")
    return '\n'.join(lines) + '\n'
