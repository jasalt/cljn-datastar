"""Exercise the compiled ClojureNative binaries over real HTTP/1.1 connections."""
import re
import socket
import struct
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection, HTTPResponse
from subprocess import PIPE, Popen
from tempfile import TemporaryFile
from time import monotonic, sleep
from urllib.parse import urlencode


@contextmanager
def server(name, port, log=None):
    with Popen([f'target/{name}'], stderr=log) as proc:
        try:
            for _ in range(100):
                assert proc.poll() is None, f'{name} exited during startup'
                try:
                    conn = HTTPConnection('127.0.0.1', port, timeout=4)
                    conn.connect()
                    conn.close()
                    break
                except ConnectionRefusedError:
                    sleep(.05)
            else:
                raise TimeoutError('server did not start')
            yield port
        finally:
            proc.terminate()
            try:
                assert proc.wait(timeout=8) == 0
            finally:
                if proc.poll() is None:
                    proc.kill()


@contextmanager
def request(port, path, status=200, method='GET', body=None):
    conn = HTTPConnection('127.0.0.1', port, timeout=4)
    try:
        conn.request(method, path, body, {'Accept-Encoding': 'gzip', 'X-Test': 'yes'})
        with conn.getresponse() as res:
            assert res.version == 11 and res.status == status, (path, res.status)
            yield res
    finally:
        conn.close()


probe_log = TemporaryFile()
with server('probe', 18081, probe_log) as port:
    with request(port, '/echo?q=one+two', method='POST', body='abc') as res:
        data = res.read().decode()
        for field in [':request-method :post', ':uri "/echo"', ':protocol "HTTP/1.1"',
                      ':query-string "q=one+two"', ':server-port 18081',
                      ':server-name "127.0.0.1"', ':remote-addr "127.0.0.1"', ':scheme :http', '"q" "one two"', '"x-test" "yes"', ':body "abc"']:
            assert field in data, data
        assert ':form-params' not in data, data
    conn = HTTPConnection('127.0.0.1', port, timeout=4)
    conn.request('POST', '/form?a=query&k=1&k=2&k=1', 'a=body&b=%20x',
                 {'Content-Type': 'application/x-www-form-urlencoded'})
    data = conn.getresponse().read().decode()
    conn.close()
    for field in [':query-params {"a" "query", "k" ["1" "2" "1"]}',
                  ':form-params {"a" "body", "b" " x"}']:
        assert field in data, data
    conn = HTTPConnection('127.0.0.1', port, timeout=4)
    conn.putrequest('GET', '/headers')
    conn.putheader('X-Many', 'a')
    conn.putheader('X-Many', 'b')
    conn.endheaders()
    data = conn.getresponse().read().decode()
    conn.close()
    assert '"x-many" "a, b"' in data, data
    with request(port, '/error', 500) as res:
        assert res.read() == b'Internal server error'
    # Ring defaults: status 200, repeated headers from a vector, seq body.
    with request(port, '/ring') as res:
        assert res.headers.get_all('Set-Cookie') == ['a=1', 'b=2']
        assert res.read() == b'seq body'
    with request(port, '/handled', 201) as res:
        assert res.getheader('X-Extra') == '1'
        assert res.getheader('Content-Type') == 'text/event-stream'
        assert res.read() == b'data: on-open open boom\n\ndata: after late boom\n\n'
    with request(port, '/handled-native') as res:
        assert res.read() == b"data: Can't increment a const char *.\n\n"
    with request(port, '/a%2Fb%20c') as res:
        assert ':uri "/a%2Fb%20c"' in res.read().decode()
    # No libevent default (text/html; charset=ISO-8859-1) for untyped bodies.
    with request(port, '/untyped') as res:
        assert res.getheader('Content-Type') is None and res.read() == b'x'
    with request(port, '/bad-status', 500):
        pass
    with request(port, '/stream-error') as res:
        assert res.read1() == b'data: one\n\n'
    with request(port, '/stream') as res:
        assert res.read() == b'data: one\n\ndata: two\n\n'
    # Another thread writes and closes after on-open has returned.
    with request(port, '/held') as res:
        assert res.read() == b'data: 0\n\ndata: 1\n\ndata: 2\n\n'
    # Concurrent writers on several threads keep each thread's order.
    with ExitStack() as stack:
        bursts = [stack.enter_context(request(port, '/burst')) for _ in range(3)]
        for res in bursts:
            last = {}
            for t, i in re.findall(r'data: \{:t (\d), :i (\d+)', res.read().decode()):
                t, i = int(t), int(i)
                assert last.get(t, -1) == i - 1, (t, i)
                last[t] = i
            assert last == {t: 499 for t in range(4)}, last
    # Streams beyond max-streams get 503; ordinary requests keep their workers.
    with ExitStack() as stack:
        for _ in range(3):
            res = stack.enter_context(request(port, '/park'))
            assert res.readline() == b'data: parked\n'
        with request(port, '/park', 503) as res:
            assert res.getheader('Retry-After') == '1'
        start = monotonic()
        with request(port, '/closed') as res:
            assert res.read() == b'0'
        assert monotonic() - start < .5
    # Idle streams notice the disconnect and run on-close.
    for _ in range(40):
        with request(port, '/closed') as res:
            if res.read() == b'3':
                break
        sleep(.05)
    else:
        raise AssertionError('on-close did not run for parked streams')
    # Unread pipelined input before FIN must not hide the disconnect.
    with socket.create_connection(('127.0.0.1', port)) as raw:
        raw.sendall(b'GET /park HTTP/1.1\r\nHost: x\r\n\r\n')
        assert raw.recv(15) == b'HTTP/1.1 200 OK'
        raw.sendall(b'GET /next HTTP/1.1\r\nHost: x\r\n\r\n')
    for _ in range(40):
        with request(port, '/closed') as res:
            if res.read() == b'4':
                break
        sleep(.05)
    else:
        raise AssertionError('on-close did not run after pipelined input')
    # Keep the socket open without consuming chunks. on-close must run
    # before the client closes it, and other requests must still succeed.
    with request(port, '/slow') as slow:
        for _ in range(60):
            with request(port, '/closed') as res:
                if res.read() == b'5':
                    break
            sleep(.05)
        else:
            raise AssertionError('slow reader was not disconnected')
    with request(port, '/park') as res:
        res.readline()
    # Closing a stream cancels a continuation that is due but still waiting for a worker.
    with ExitStack() as stack:
        with request(port, '/cancel') as res:
            assert res.readline() == b'data: armed\n'
            for _ in range(2):
                conn = HTTPConnection('127.0.0.1', port, timeout=4)
                stack.callback(conn.close)
                conn.request('GET', '/sleepy')
            sleep(.2)
        sleep(.3)
        with request(port, '/fired') as res:
            assert res.read() == b'0'
    # A client that half-closes and then resets while its reply is pending
    # makes the write raise SIGPIPE, which must not kill the server.
    for _ in range(5):
        with socket.create_connection(('127.0.0.1', port)) as raw:
            raw.sendall(b'GET /sleepy HTTP/1.1\r\nHost: x\r\n\r\n')
            sleep(.05)
            raw.shutdown(socket.SHUT_WR)
            raw.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
    # The same for clients that leave in the middle of a busy stream.
    for _ in range(10):
        with socket.create_connection(('127.0.0.1', port)) as raw:
            raw.sendall(b'GET /slow HTTP/1.1\r\nHost: x\r\n\r\n')
            assert raw.recv(1000)
            sleep(.05)
    with request(port, '/sleepy') as res:
        assert res.read() == b'finished'
probe_log.seek(0)
log = probe_log.read().decode()
assert 'handler failed for GET /error' in log and 'handler boom' in log, log
assert 'stream failed for GET /stream-error' in log and 'stream boom' in log, log
assert 'handler failed for GET /bad-status' in log and 'unknown error' not in log, log


# SIGTERM lets a running handler finish its reply.
with Popen(['target/probe']) as proc:
    for _ in range(100):
        try:
            conn = HTTPConnection('127.0.0.1', 18081, timeout=4)
            conn.request('GET', '/sleepy')
            break
        except ConnectionRefusedError:
            sleep(.05)
    sleep(.1)
    proc.terminate()
    res = conn.getresponse()
    assert res.status == 200 and res.read() == b'finished'
    assert proc.wait(timeout=8) == 0
    conn.close()

# SIGTERM still exits after the grace period when a stream callback never returns.
with Popen(['target/probe'], stderr=PIPE) as proc:
    for _ in range(100):
        try:
            conn = HTTPConnection('127.0.0.1', 18081, timeout=4)
            conn.request('GET', '/stuck')
            res = conn.getresponse()
            break
        except ConnectionRefusedError:
            sleep(.05)
    assert res.readline() == b'data: stuck\n'
    start = monotonic()
    proc.terminate()
    assert proc.wait(timeout=12) == 0
    assert 4 < monotonic() - start < 8, monotonic() - start
    assert b'workers were detached' in proc.stderr.read()
    conn.close()

# on-close waits for a callback that outlives the grace period.
with Popen(['target/probe'], stdout=PIPE, stderr=PIPE) as proc:
    for _ in range(100):
        try:
            conn = HTTPConnection('127.0.0.1', 18081, timeout=4)
            conn.request('GET', '/late')
            res = conn.getresponse()
            break
        except ConnectionRefusedError:
            sleep(.05)
    assert res.readline() == b'data: late\n'
    proc.terminate()
    out = proc.communicate(timeout=12)[0]
    assert proc.returncode == 0 and out == b'on-open done\non-close\n', out
    conn.close()


def parts(res):
    """Yield (content type, body) of a multipart/x-mixed-replace response."""
    assert res.getheader('Content-Type') == 'multipart/x-mixed-replace; boundary=frame'
    assert res.readline() == b'--frame\r\n'
    while True:
        kind = res.readline()
        if not kind:
            return
        length = int(res.readline().split(b':')[1])
        assert res.readline() == b'\r\n'
        body = res.read(length)
        # The boundary comes with the frame, not with the next one.
        assert res.readline() == b'\r\n' and res.readline() == b'--frame\r\n'
        yield kind.split(b': ')[1].strip().decode(), body


def number(frame):
    kind, body = frame
    n = int(body[2:10])
    assert kind == 'image/jpeg' and len(body) == 100000
    assert body[:2] == b'\xff\xd8' and body[-2:] == b'\xff\xd9' and set(body[10:-2]) == {n % 7}
    return n


def viewers(port, n):
    for _ in range(60):
        with request(port, '/viewers') as res:
            if res.read() == b'%d' % n:
                return
        sleep(.05)
    raise AssertionError(f'expected {n} viewers')


def peak(port):
    """The probe's peak memory so far, in KiB."""
    with request(port, '/peak') as res:
        return int(res.read())


# Video feeds: each viewer gets the newest frame, never a backlog.
with Popen(['target/probe']) as proc:
    try:
        port = 18081
        for _ in range(100):
            try:
                viewers(port, 0)
                break
            except ConnectionRefusedError:
                sleep(.05)
        # A frame published before the viewer came, and nothing after it.
        with request(port, '/still') as res:
            assert next(parts(res)) == ('text/plain', b'only')
        with request(port, '/video', method='HEAD') as res:
            assert res.read() == b''
        # Closing a feed ends its responses; it can't be opened again.
        with request(port, '/brief') as res:
            frames = parts(res)
            assert next(frames) == ('text/plain', b'bye')
            with request(port, '/close-brief') as closed:
                assert closed.read() == b'true false'
            assert list(frames) == []
        with request(port, '/brief', 500):
            pass
        # One viewer stops reading; the other must not notice.
        stalled = socket.socket()
        stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        stalled.connect(('127.0.0.1', port))
        stalled.sendall(b'GET /video HTTP/1.1\r\nHost: x\r\n\r\n')
        with stalled, request(port, '/video') as res:
            viewers(port, 2)
            frames = parts(res)
            numbers, before, start = [number(next(frames))], peak(port), monotonic()
            while monotonic() - start < 4:
                numbers.append(number(next(frames)))
            assert all(a < b for a, b in zip(numbers, numbers[1:])), numbers
            published = numbers[-1] - numbers[0]
            assert published > 150 and len(numbers) > .8 * published, (len(numbers), published)
            # Queuing would have taken 100 KB per published frame, over 15 MB.
            grown = peak(port) - before
            # Resume: a few frames from the socket buffers, then current ones.
            stalled.settimeout(4)
            old = HTTPResponse(stalled)
            old.begin()
            late = parts(old)
            seen = [number(next(late)) for _ in range(30)]
            jump = max(range(1, 30), key=lambda i: seen[i] - seen[i - 1])
            assert seen[jump] >= numbers[-1] and jump <= 12, (seen, numbers[-1])
            print(f'video: {len(numbers)} of {published + 1} frames to a reader, peak memory {grown:+} KiB, '
                  f'stalled viewer resumed after {jump} old frames')
            assert grown < 8000, grown
            old.close()  # it holds the socket open too
        viewers(port, 0)
        # SIGTERM ends open videos, also for a viewer that isn't reading.
        with socket.create_connection(('127.0.0.1', port)) as raw, request(port, '/video') as res:
            raw.sendall(b'GET /video HTTP/1.1\r\nHost: x\r\n\r\n')
            viewers(port, 2)
            start = monotonic()
            proc.terminate()
            assert proc.wait(timeout=8) == 0 and monotonic() - start < 2, monotonic() - start
    finally:
        if proc.poll() is None:
            proc.kill()


def endpoint(signals):
    return '/hello-world?' + urlencode({'datastar': signals})


with server('core', 8080) as port:
    for path in ['/missing', '/hello-world/']:
        with request(port, path, 404):
            pass
    with request(port, '/counter/inc', 405) as res:
        assert res.getheader('Allow') == 'POST'
    with request(port, '/', 405, method='DELETE') as res:
        assert res.getheader('Allow') == 'GET, HEAD'
    with request(port, '/', method='HEAD') as res:
        assert res.getheader('Content-Type').startswith('text/html') and res.read() == b''
    with request(port, '/hello-world', method='HEAD') as res:
        assert res.getheader('Content-Type') == 'text/event-stream' and res.read() == b''
    for raw in ['{', '[]', '{"delay":-1}', '{"delay":501}', '{"delay":"50"}', '{"delay":0.5}']:
        with request(port, endpoint(raw), 400) as res:
            assert res.getheader('Content-Type') == 'text/plain'
    for _ in range(2):
        with request(port, '/hello-world') as res:
            assert res.getheader('Content-Type') == 'text/event-stream'
            assert res.getheader('Transfer-Encoding') == 'chunked'
            assert res.getheader('Cache-Control') == 'no-cache'
            assert not res.getheader('Content-Encoding')
            assert res.readline() == b'event: datastar-patch-elements\n'
            start = monotonic()
            with request(port, '/') as home:
                assert b'data-bind:delay' in home.read()
            data = res.read()
            assert monotonic() - start > .5, 'events were buffered'
            assert data.count(b'data: elements ') == 13
            assert data.endswith(b'Hello, world!</div>\n\n')
    # More timers than workers: even while waiting for the second letter,
    # all first letters and an unrelated response must be served promptly.
    with ExitStack() as stack:
        start = monotonic()
        for _ in range(10):
            res = stack.enter_context(request(port, endpoint('{"delay":500}')))
            assert res.readline().startswith(b'event: ')
        with request(port, '/') as res:
            res.read()
        assert monotonic() - start < 1
    # More disconnects than workers: leaked producers would stall the next GET.
    for _ in range(12):
        with request(port, endpoint('{"delay":500}')) as res:
            assert res.readline().startswith(b'event: ')
    with request(port, endpoint('{"delay":0}')) as res:
        assert res.read().count(b'data: elements ') == 13
    # HTTP/1.0 streams end by closing the connection, even if keep-alive was requested.
    for extra in ['', 'Connection: keep-alive\r\n']:
        with socket.create_connection(('127.0.0.1', port), timeout=4) as raw:
            raw.sendall(f'GET {endpoint("{\"delay\":0}")} HTTP/1.0\r\n{extra}\r\n'.encode())
            with raw.makefile('rb') as f:
                head, _, data = f.read().partition(b'\r\n\r\n')
        assert b'keep-alive' not in head and b'Content-Length' not in head, head
        assert data.count(b'data: elements ') == 13, data
    # Non-GET Datastar actions send signals in the body.
    with request(port, '/hello-world', method='POST', body='{"delay":0}') as res:
        assert res.read().count(b'data: elements ') == 13
    with request(port, '/hello-world', 400, method='POST', body='{"delay":900}'):
        pass
    # Clicks are broadcast to every open counter stream.
    with request(port, '/counter') as a, request(port, '/counter') as b:
        for res in (a, b):
            assert res.readline() == b'event: datastar-patch-elements\n'
            first = res.readline()
            res.readline()
            assert res.readline() == b': keepalive\n'
            res.readline()
        n = int(first.split(b'>')[1].split(b'<')[0])
        with request(port, '/counter/inc', 204, method='POST'):
            pass
        for res in (a, b):
            assert res.readline() == b'event: datastar-patch-elements\n'
            assert res.readline() == b'data: elements <span id="count">%d</span>\n' % (n + 1)

# SIGTERM ends open streams promptly instead of waiting for them.
with Popen(['target/core']) as proc:
    for _ in range(100):
        try:
            conn = HTTPConnection('127.0.0.1', 8080, timeout=4)
            conn.request('GET', endpoint('{"delay":500}'))
            res = conn.getresponse()
            break
        except ConnectionRefusedError:
            sleep(.05)
    assert res.readline().startswith(b'event: ')
    start = monotonic()
    proc.terminate()
    assert proc.wait(timeout=8) == 0
    assert monotonic() - start < 1.5, monotonic() - start
    assert res.read().count(b'data: elements ') < 13
    conn.close()
print('HTTP integration tests passed')
