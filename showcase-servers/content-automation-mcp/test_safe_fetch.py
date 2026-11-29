"""Fetch policy tests: fake resolver and fake network backend, no real sockets."""

import socket

import httpcore
import pytest

import safe_fetch
from safe_fetch import FetchError, ForbiddenDestination, ResponseTooLarge

PUBLIC_IP = "93.184.216.34"
OTHER_PUBLIC_IP = "151.101.1.69"

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Public Feed</title>
<item><title>One</title><link>https://example.com/1</link><description>First</description></item>
<item><title>Two</title><link>https://example.com/2</link><description>Second</description></item>
</channel></rss>"""


def http_response(body: bytes, status: int = 200, headers: dict | None = None, length: bool = True) -> bytes:
    reason = {200: "OK", 301: "Moved", 302: "Found", 404: "Not Found", 500: "Error"}.get(status, "X")
    lines = [f"HTTP/1.1 {status} {reason}"]
    merged = {"Connection": "close"}
    merged.update(headers or {})
    if length:
        merged["Content-Length"] = str(len(body))
    lines += [f"{k}: {v}" for k, v in merged.items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def redirect(location: str, status: int = 302) -> bytes:
    return http_response(b"", status=status, headers={"Location": location})


class FakeStream(httpcore.NetworkStream):
    def __init__(self, backend, address, handler):
        self.backend = backend
        self.address = address
        self.handler = handler
        self.request = b""
        self.pending = None
        self.read_timeout = False

    def write(self, buffer, timeout=None):
        self.request += buffer
        if self.pending is None and b"\r\n\r\n" in self.request:
            head, _, _ = self.request.partition(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            _method, path, _version = lines[0].split(" ")
            hdrs = {k.lower(): v for k, v in (line.split(": ", 1) for line in lines[1:])}
            self.backend.requests.append((self.address, hdrs.get("host"), path, hdrs))
            self.pending = self.handler(hdrs.get("host"), path)

    def read(self, max_bytes, timeout=None):
        assert timeout is not None and 0 < timeout <= safe_fetch.IO_TIMEOUT_SECONDS
        if self.read_timeout:
            raise httpcore.ReadTimeout("slow")
        if not self.pending:
            return b""
        chunk, self.pending = self.pending[:max_bytes], self.pending[max_bytes:]
        self.backend.delivered += len(chunk)
        return chunk

    def close(self):
        pass

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.backend.tls_hostnames.append(server_hostname)
        return self

    def get_extra_info(self, info):
        return None


class FakeBackend(httpcore.NetworkBackend):
    """Records every connection attempt; serves canned responses keyed by Host header."""

    def __init__(self, routes=None):
        self.routes = routes or {}  # host header -> bytes | callable(path) -> bytes
        self.connections = []  # (ip, port) actually dialled
        self.requests = []
        self.tls_hostnames = []
        self.delivered = 0
        self.read_timeout = False

    def handler(self, host, path):
        route = self.routes[host]
        return route(path) if callable(route) else route

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        assert timeout is not None and 0 < timeout <= safe_fetch.CONNECT_TIMEOUT_SECONDS
        self.connections.append((host, port))
        stream = FakeStream(self, host, self.handler)
        stream.read_timeout = self.read_timeout
        return stream

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise AssertionError("unix socket must never be used")

    def sleep(self, seconds):
        pass


class FakeResolver:
    def __init__(self, table):
        self.table = dict(table)
        self.calls = []

    def __call__(self, host, port):
        self.calls.append(host)
        answer = self.table[host]
        if isinstance(answer, Exception):
            raise answer
        return list(answer)


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("real network access attempted")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


@pytest.fixture
def net(monkeypatch):
    resolver = FakeResolver(
        {
            "feeds.example.com": [PUBLIC_IP],
            "other.example.com": [OTHER_PUBLIC_IP],
            "localhost": ["127.0.0.1"],
            "internal.example.com": ["10.1.2.3"],
            "mixed.example.com": [PUBLIC_IP, "192.168.0.9"],
            "meta.example.com": ["169.254.169.254"],
            "v6-private.example.com": ["fd00::1"],
            "mapped.example.com": ["::ffff:10.0.0.1"],
            "empty.example.com": [],
            "nxdomain.example.com": socket.gaierror("nope"),
        }
    )
    backend = FakeBackend({"feeds.example.com": http_response(RSS)})
    monkeypatch.setattr(safe_fetch, "DEFAULT_RESOLVER", resolver)
    monkeypatch.setattr(safe_fetch, "DEFAULT_NETWORK_BACKEND", backend)
    backend.resolver = resolver
    return backend


# ── allowed public URLs ──


def test_public_url_is_fetched_and_pinned_to_vetted_ip(net):
    result = safe_fetch.fetch_bytes("http://feeds.example.com/rss.xml")
    assert result.content == RSS
    assert net.connections == [(PUBLIC_IP, 80)]
    assert net.requests[0][1] == "feeds.example.com"  # Host header keeps the name
    assert net.resolver.calls == ["feeds.example.com"]  # resolved once; no second lookup to rebind
    hdrs = net.requests[0][3]
    assert hdrs["accept-encoding"] == "identity"
    assert "authorization" not in hdrs and "cookie" not in hdrs


def test_https_verifies_original_hostname(net):
    net.routes["feeds.example.com:8443"] = http_response(b"ok")
    safe_fetch.fetch_bytes("https://feeds.example.com:8443/x")
    assert net.connections == [(PUBLIC_IP, 8443)]
    assert net.tls_hostnames == ["feeds.example.com"]
    assert net.requests[0][1] == "feeds.example.com:8443"


def test_public_redirect_chain_is_followed(net):
    net.routes["feeds.example.com"] = lambda path: redirect("https://other.example.com/final") if path == "/old" else RSS
    net.routes["other.example.com"] = http_response(b"<html>ok</html>")
    result = safe_fetch.fetch_bytes("http://feeds.example.com/old")
    assert result.content == b"<html>ok</html>"
    assert result.url == "https://other.example.com/final"
    assert [c[0] for c in net.connections] == [PUBLIC_IP, OTHER_PUBLIC_IP]


def test_relative_redirect_is_resolved_against_hostname(net):
    net.routes["feeds.example.com"] = lambda path: redirect("/moved") if path == "/a" else http_response(b"done")
    assert safe_fetch.fetch_bytes("http://feeds.example.com/a").content == b"done"
    assert [r[1] for r in net.requests] == ["feeds.example.com", "feeds.example.com"]


# ── forbidden destinations: zero outbound connections ──


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1:8080/admin",
        "http://10.0.0.5/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://[::1]/",
        "http://[::]/",
        "http://[fe80::1]/",
        "http://[fd00:ec2::254]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:a9fe:a9fe]/",
        "http://[64:ff9b::7f00:1]/",
        "http://[2002:7f00:1::]/",
        "http://localhost/",
        "http://internal.example.com/",
        "http://mixed.example.com/",
        "http://meta.example.com/",
        "http://v6-private.example.com/",
        "http://mapped.example.com/",
    ],
)
def test_forbidden_destination_makes_no_connection(net, url):
    with pytest.raises(ForbiddenDestination):
        safe_fetch.fetch_bytes(url)
    assert net.connections == []
    assert net.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "ftp://feeds.example.com/x",
        "file:///etc/passwd",
        "gopher://feeds.example.com/",
        "http://user:pw@feeds.example.com/",
        "http:///nohost",
        "http://feeds.example.com:99999/",
        "http://empty.example.com/",
        "http://nxdomain.example.com/",
        "not a url",
    ],
)
def test_invalid_url_or_resolution_failure_makes_no_connection(net, url):
    with pytest.raises(FetchError):
        safe_fetch.fetch_bytes(url)
    assert net.connections == []


def test_redirect_to_private_address_is_blocked_after_one_connection(net):
    net.routes["feeds.example.com"] = redirect("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ForbiddenDestination):
        safe_fetch.fetch_bytes("http://feeds.example.com/")
    assert net.connections == [(PUBLIC_IP, 80)]  # only the original public hop


@pytest.mark.parametrize(
    "location",
    ["http://127.0.0.1/", "http://[::1]/", "http://internal.example.com/", "http://localhost:6379/"],
)
def test_redirect_hops_are_each_vetted(net, location):
    net.routes["feeds.example.com"] = redirect(location, status=307)
    with pytest.raises(ForbiddenDestination):
        safe_fetch.fetch_bytes("http://feeds.example.com/")
    assert net.connections == [(PUBLIC_IP, 80)]


def test_redirect_to_other_scheme_is_blocked(net):
    net.routes["feeds.example.com"] = redirect("file:///etc/passwd")
    with pytest.raises(FetchError):
        safe_fetch.fetch_bytes("http://feeds.example.com/")
    assert net.connections == [(PUBLIC_IP, 80)]


def test_redirect_loop_is_capped(net):
    net.routes["feeds.example.com"] = redirect("http://feeds.example.com/again")
    with pytest.raises(FetchError, match="redirects"):
        safe_fetch.fetch_bytes("http://feeds.example.com/", max_redirects=3)
    assert len(net.connections) == 4


def test_redirect_without_location_is_an_error(net):
    net.routes["feeds.example.com"] = http_response(b"", status=302)
    with pytest.raises(FetchError):
        safe_fetch.fetch_bytes("http://feeds.example.com/")


def test_dns_rebinding_cannot_swap_the_pinned_address(net):
    """A resolver that answers differently on a second lookup is never consulted again."""

    class Rebinder:
        calls = 0

        def __call__(self, host, port):
            Rebinder.calls += 1
            return [PUBLIC_IP] if Rebinder.calls == 1 else ["127.0.0.1"]

    safe_fetch.fetch_bytes("http://feeds.example.com/", resolver=Rebinder())
    assert Rebinder.calls == 1
    assert net.connections == [(PUBLIC_IP, 80)]


# ── size, time and status limits ──


def test_oversized_response_stops_at_the_limit(net):
    big = b"x" * (5 * 1024 * 1024)
    net.routes["feeds.example.com"] = http_response(big, length=False)
    with pytest.raises(ResponseTooLarge):
        safe_fetch.fetch_bytes("http://feeds.example.com/", max_bytes=1000)
    assert net.delivered < 200 * 1024  # stopped long before reading the 5 MiB body


def test_declared_oversize_is_rejected_without_reading_the_body(net):
    big = b"x" * (100 * 1024)
    net.routes["feeds.example.com"] = http_response(big)
    with pytest.raises(ResponseTooLarge):
        safe_fetch.fetch_bytes("http://feeds.example.com/", max_bytes=1000)
    assert net.delivered <= 64 * 1024 < len(big)  # at most one transport read; the rest was never pulled


def test_body_exactly_at_limit_is_accepted(net):
    net.routes["feeds.example.com"] = http_response(b"y" * 1000)
    assert len(safe_fetch.fetch_bytes("http://feeds.example.com/", max_bytes=1000).content) == 1000


def test_upstream_error_status_is_an_error(net):
    net.routes["feeds.example.com"] = http_response(b"nope", status=404)
    with pytest.raises(FetchError, match="404"):
        safe_fetch.fetch_bytes("http://feeds.example.com/")


def test_dns_wait_respects_total_budget_without_connecting(net):
    from threading import Event
    release = Event()

    def slow_lookup(host, port):
        release.wait(3)
        return ["93.184.216.34"]

    try:
        with pytest.raises(FetchError, match="timed out"):
            safe_fetch.fetch_bytes("https://feeds.example.com", resolver=slow_lookup, total_timeout=0.1)
        assert net.connections == []
    finally:
        release.set()


def test_read_timeout_is_an_error(net):
    net.read_timeout = True
    with pytest.raises(FetchError, match="timed out"):
        safe_fetch.fetch_bytes("http://feeds.example.com/")


# ── address policy table ──


@pytest.mark.parametrize(
    "ip,forbidden",
    [
        ("93.184.216.34", False),
        ("8.8.8.8", False),
        ("2606:4700:4700::1111", False),
        ("64:ff9b::808:808", True),  # NAT64 translation prefix is denied outright
        ("::ffff:8.8.8.8", False),
        ("127.0.0.1", True),
        ("10.0.0.1", True),
        ("169.254.169.254", True),
        ("100.64.0.1", True),
        ("192.0.0.192", True),
        ("224.0.0.251", True),
        ("240.0.0.1", True),
        ("0.0.0.0", True),
        ("::1", True),
        ("::", True),
        ("fe80::1", True),
        ("fc00::1", True),
        ("ff02::1", True),
        ("::ffff:10.0.0.1", True),
        ("::ffff:169.254.169.254", True),
        ("64:ff9b::a00:1", True),  # NAT64 of 10.0.0.1
        ("2002:a00:1::", True),  # 6to4 of 10.0.0.1
        ("fd00:ec2::254", True),
    ],
)
def test_address_policy(ip, forbidden):
    import ipaddress

    assert safe_fetch.is_forbidden_ip(ipaddress.ip_address(ip)) is forbidden
