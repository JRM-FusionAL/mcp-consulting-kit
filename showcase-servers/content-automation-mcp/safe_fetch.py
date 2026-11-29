"""Single fetching component for untrusted public URLs (RSS and HTML).

Policy
- Only http/https URLs without embedded credentials.
- Every hop (initial URL and each redirect) is resolved and checked when the
  TCP connection is opened. All resolved addresses must be public; the first
  vetted address is then used for the actual connection, so a second DNS answer
  cannot swap in a different destination. TLS still verifies the original
  hostname (SNI and certificate), because only the TCP target is pinned.
- Redirects are followed manually with a small cap; no proxy settings are read
  from the environment and no credentials or cookies are ever sent.
- The request has a total deadline and a response-size cap. Bytes are fetched
  first; callers hand the bytes to the feed/HTML parser.

This module is for public content only. Authenticated internal service clients
must not use it (and it must not be given their credentials).
"""

from __future__ import annotations

import ipaddress
import socket
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import BoundedSemaphore
from dataclasses import dataclass
from typing import Callable, Iterable, Optional
from urllib.parse import quote, urljoin, urlsplit

import httpcore

MAX_REDIRECTS = 5
TOTAL_TIMEOUT_SECONDS = 15.0
CONNECT_TIMEOUT_SECONDS = 5.0
IO_TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
USER_AGENT = "mcp-content-automation/1.0 (+public-fetch)"

_REDIRECT_STATUSES = {301, 302, 303, 307, 308}

Resolver = Callable[[str, int], Iterable[str]]


class FetchError(ValueError):
    """The URL could not be fetched under the public-fetch policy."""


class ForbiddenDestination(FetchError):
    """The destination is not a permitted public address."""


class ResponseTooLarge(FetchError):
    """The response exceeded the configured size limit."""


# ── Address policy ──

_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_USE = ipaddress.ip_network("64:ff9b:1::/48")
_SIX_TO_FOUR = ipaddress.ip_network("2002::/16")
_TEREDO = ipaddress.ip_network("2001::/32")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
_EXTRA_DENIED = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "100.64.0.0/10",  # shared address space, used by some cloud metadata endpoints
        "192.0.0.0/24",
        "198.18.0.0/15",
        "240.0.0.0/4",
        "fd00:ec2::/32",  # AWS IPv6 metadata
    )
)


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> Optional[ipaddress.IPv4Address]:
    """Return an IPv4 address carried inside a translation/tunnel IPv6 address."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    packed = ip.packed
    if ip in _SIX_TO_FOUR:
        return ipaddress.IPv4Address(packed[2:6])
    if ip in _NAT64_WELL_KNOWN or ip in _IPV4_COMPATIBLE:
        return ipaddress.IPv4Address(packed[12:16])
    if ip in _NAT64_LOCAL_USE:
        return ipaddress.IPv4Address(packed[12:16])
    if ip in _TEREDO:
        # Teredo: client IPv4 is the last 32 bits, obfuscated by XOR with ones.
        return ipaddress.IPv4Address(bytes(b ^ 0xFF for b in packed[12:16]))
    return None


def is_forbidden_ip(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    """True unless ``ip`` is a public unicast address (IPv4, IPv6, mapped/embedded)."""
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None and is_forbidden_ip(embedded):
            return True
        if (
            ip in _TEREDO
            or ip in _SIX_TO_FOUR
            or ip in _IPV4_COMPATIBLE
            or ip in _NAT64_WELL_KNOWN
            or ip in _NAT64_LOCAL_USE
        ):
            # Tunnel/translation ranges are denied outright: they can reach internal
            # IPv4 space through a gateway and are not needed for public web hosts.
            return True
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return True
    return any(ip in net for net in _EXTRA_DENIED if net.version == ip.version)


def _parse_ip(text: str) -> Optional["ipaddress.IPv4Address | ipaddress.IPv6Address"]:
    try:
        return ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None


def default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def vet_addresses(host: str, port: int, resolver: Resolver) -> list[str]:
    """Resolve ``host`` and return addresses to connect to; reject if any is forbidden."""
    literal = _parse_ip(host)
    if literal is not None:
        candidates = [str(literal)]
    else:
        try:
            candidates = list(resolver(host, port))
        except OSError as exc:
            raise FetchError("Unable to resolve hostname") from exc
    if not candidates:
        raise FetchError("Unable to resolve hostname")
    vetted: list[str] = []
    for text in candidates:
        ip = _parse_ip(text)
        if ip is None or is_forbidden_ip(ip):
            raise ForbiddenDestination("Access to private or internal network addresses is not allowed")
        vetted.append(str(ip))
    return vetted


# ── Connection-time enforcement ──


# System name resolution has no per-call socket timeout. Reserve a worker
# before submitting so stalled lookups can neither block callers indefinitely
# nor accumulate an unbounded queue of abandoned futures.
_DNS_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="content-dns")
_DNS_SLOTS = BoundedSemaphore(4)


def remaining(deadline: float, limit: Optional[float] = None) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise FetchError("Request timed out")
    return seconds if limit is None else min(seconds, limit)


class DeadlineStream(httpcore.NetworkStream):
    def __init__(self, inner, deadline):
        self.inner = inner
        self.deadline = deadline

    def read(self, max_bytes, timeout=None):
        return self.inner.read(max_bytes, timeout=remaining(self.deadline, timeout))

    def write(self, buffer, timeout=None):
        self.inner.write(buffer, timeout=remaining(self.deadline, timeout))

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        stream = self.inner.start_tls(ssl_context, server_hostname, timeout=remaining(self.deadline, timeout))
        return DeadlineStream(stream, self.deadline)

    def close(self):
        self.inner.close()

    def get_extra_info(self, info):
        return self.inner.get_extra_info(info)


class PinnedBackend(httpcore.NetworkBackend):
    """Resolve and vet the host when a connection opens, then connect to the vetted IP."""

    def __init__(self, resolver: Resolver, deadline: float, inner: Optional[httpcore.NetworkBackend] = None):
        self.deadline = deadline
        self._resolver = resolver
        self._inner = inner or httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        connect_deadline = time.monotonic() + remaining(self.deadline, timeout)
        if not _DNS_SLOTS.acquire(timeout=remaining(connect_deadline)):
            raise FetchError("Request timed out")
        try:
            lookup = _DNS_POOL.submit(vet_addresses, host, port, self._resolver)
        except Exception:
            _DNS_SLOTS.release()
            raise
        lookup.add_done_callback(lambda _: _DNS_SLOTS.release())
        try:
            addresses = lookup.result(timeout=remaining(connect_deadline))
        except FutureTimeout as exc:
            raise FetchError("Request timed out") from exc
        last_error: Optional[Exception] = None
        for address in addresses:
            try:
                stream = self._inner.connect_tcp(
                    address,
                    port,
                    timeout=remaining(connect_deadline),
                    local_address=local_address,
                    socket_options=socket_options,
                )
                return DeadlineStream(stream, self.deadline)
            except httpcore.ConnectError as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise ForbiddenDestination("Unix sockets are not permitted")

    def sleep(self, seconds):
        self._inner.sleep(seconds)


# ── URL checks ──


def _check_url(url: str) -> tuple[str, str, int]:
    """Validate scheme/host/port of one hop. Returns (scheme, host, port)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise FetchError("Invalid URL") from exc
    if parts.scheme not in ("http", "https"):
        raise FetchError("Only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise FetchError("URLs with embedded credentials are not allowed")
    host = parts.hostname
    if not host:
        raise FetchError("URL has no hostname")
    host = host.rstrip(".").lower()
    if "%" in host:
        raise FetchError("Invalid hostname")
    if _parse_ip(host) is None:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise FetchError("Invalid hostname") from exc
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    elif not (0 < port <= 65535):
        raise FetchError("URL has an invalid port")
    return parts.scheme, host, port


@dataclass
class FetchResult:
    url: str
    status: int
    content: bytes
    content_type: str


# Looked up at call time so tests can substitute a fake resolver or transport.
DEFAULT_RESOLVER: Resolver = default_resolver
DEFAULT_NETWORK_BACKEND: Optional[httpcore.NetworkBackend] = None


def fetch_bytes(
    url: str,
    *,
    accept: str = "*/*",
    max_bytes: Optional[int] = None,
    max_redirects: Optional[int] = None,
    total_timeout: Optional[float] = None,
    resolver: Optional[Resolver] = None,
    network_backend: Optional[httpcore.NetworkBackend] = None,
) -> FetchResult:
    """GET a public URL and return its (size-bounded) body bytes."""
    max_bytes = MAX_RESPONSE_BYTES if max_bytes is None else max_bytes
    max_redirects = MAX_REDIRECTS if max_redirects is None else max_redirects
    total_timeout = TOTAL_TIMEOUT_SECONDS if total_timeout is None else total_timeout
    resolver = resolver or DEFAULT_RESOLVER
    deadline = time.monotonic() + total_timeout
    backend = PinnedBackend(resolver, deadline, network_backend or DEFAULT_NETWORK_BACKEND)
    current = url

    pool = httpcore.ConnectionPool(
        network_backend=backend,
        max_connections=1,
        max_keepalive_connections=0,
        http1=True,
        http2=False,
        retries=0,
    )
    try:
        for _hop in range(max_redirects + 1):
            scheme, host, port = _check_url(current)
            budget = remaining(deadline)
            timeouts = {
                "connect": min(CONNECT_TIMEOUT_SECONDS, budget),
                "read": min(IO_TIMEOUT_SECONDS, budget),
                "write": min(IO_TIMEOUT_SECONDS, budget),
                "pool": min(IO_TIMEOUT_SECONDS, budget),
            }
            parts = urlsplit(current)
            default_port = 443 if scheme == "https" else 80
            host_header = f"[{host}]" if ":" in host else host
            if port != default_port:
                host_header = f"{host_header}:{port}"
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            request_url = f"{scheme}://{host_header}{path}"
            if parts.query:
                request_url += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=-._~?")
            headers = [
                (b"Host", host_header.encode("ascii")),
                (b"User-Agent", USER_AGENT.encode()),
                (b"Accept", accept.encode()),
                (b"Accept-Encoding", b"identity"),
            ]
            try:
                with pool.stream(
                    "GET",
                    request_url,
                    headers=headers,
                    extensions={"timeout": timeouts},
                ) as response:
                    status = response.status
                    resp_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in response.headers}
                    if status in _REDIRECT_STATUSES:
                        location = resp_headers.get("location")
                        if not location:
                            raise FetchError("Redirect without a Location header")
                        current = urljoin(current, location)
                        continue
                    if not 200 <= status < 300:
                        raise FetchError(f"Upstream returned HTTP {status}")
                    declared = resp_headers.get("content-length")
                    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                        raise ResponseTooLarge("Response is larger than the allowed size")
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_stream():
                        total += len(chunk)
                        if total > max_bytes:
                            raise ResponseTooLarge("Response is larger than the allowed size")
                        chunks.append(chunk)
                        if time.monotonic() > deadline:
                            raise FetchError("Request timed out")
                    remaining(deadline)
                    return FetchResult(
                        url=current,
                        status=status,
                        content=b"".join(chunks),
                        content_type=resp_headers.get("content-type", ""),
                    )
            except httpcore.TimeoutException as exc:
                raise FetchError("Request timed out") from exc
            except httpcore.NetworkError as exc:
                raise FetchError("Connection failed") from exc
            except httpcore.ProtocolError as exc:
                raise FetchError("Invalid response from upstream") from exc
        raise FetchError("Too many redirects")
    finally:
        pool.close()
