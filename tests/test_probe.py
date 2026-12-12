"""Offline, deterministic tests for availability probing.

Everything that could touch the network (DNS resolution and TCP/TLS
connections) is replaced by fakes, so the suite never leaves the machine
and never depends on wall-clock timing: timeouts are forced by expiring
budgets or by mocking ``asyncio.wait_for``, and concurrency is proven
with event barriers instead of sleeps.
"""

import asyncio
import ssl
from collections.abc import Coroutine, Iterable
from ipaddress import IPv4Address, IPv6Address
from typing import Any

import dns.asyncresolver
import dns.exception
import dns.resolver
import pytest

from backend import probe
from backend.probe import is_available

OK = b"HTTP/1.1 200 OK\r\n"


class FakeReader:
    def __init__(self, line: bytes) -> None:
        self.line = line

    async def readline(self) -> bytes:
        return self.line


class OverflowReader(FakeReader):
    """Reader whose first line exceeds the stream reader's limit."""

    async def readline(self) -> bytes:
        raise ValueError("Separator is found, but chunk is longer than limit")


class HangingReader(FakeReader):
    def __init__(self) -> None:
        super().__init__(b"")

    async def readline(self) -> bytes:
        await asyncio.Event().wait()
        return b""


class FakeWriter:
    def __init__(self) -> None:
        self.sent = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.sent += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeResolver:
    """Stand-in for the async resolver; records every call."""

    def __init__(
        self,
        answers: dict[str, list[str]] | None = None,
        error: dns.exception.DNSException | None = None,
    ) -> None:
        self.answers = answers or {}
        self.error = error
        self.calls: list[tuple[str, str, float | None, bool | None]] = []

    async def resolve(
        self,
        qname: str,
        rdtype: str,
        *,
        lifetime: float | None,
        search: bool | None,
    ) -> Iterable[object]:
        self.calls.append((qname, rdtype, lifetime, search))
        if self.error is not None:
            raise self.error
        if rdtype not in self.answers:
            raise dns.resolver.NXDOMAIN(qname)  # type: ignore[no-untyped-call]
        return self.answers[rdtype]


class BarrierResolver:
    """Resolver whose lookups only finish once both families started."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.both_started = asyncio.Event()

    async def resolve(
        self,
        qname: str,
        rdtype: str,
        *,
        lifetime: float | None,
        search: bool | None,
    ) -> Iterable[object]:
        self.calls.append(rdtype)
        if len(self.calls) == 2:
            self.both_started.set()
        # Deadlock guard: a sequential implementation fails here quickly
        # instead of hanging the suite.
        await asyncio.wait_for(self.both_started.wait(), timeout=5.0)
        answers = {"A": ["1.1.1.1"], "AAAA": ["2001:4860:4860::8888"]}
        return answers[rdtype]


def install_resolver(monkeypatch: pytest.MonkeyPatch, resolver: FakeResolver) -> None:
    monkeypatch.setattr(probe, "_make_resolver", lambda: resolver)


def install_connector(
    monkeypatch: pytest.MonkeyPatch,
    responses: dict[int, bytes | None],
) -> list[tuple[str, int, str, ssl.SSLContext | None]]:
    """Route ``_open_connection`` to canned status lines keyed by port.

    ``None`` means the connection itself fails. Returns the recorded calls.
    """
    calls: list[tuple[str, int, str, ssl.SSLContext | None]] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        calls.append((ip, port, host, ssl_context))
        response = responses[port]
        if response is None:
            raise ConnectionRefusedError("connection refused")
        return FakeReader(response), FakeWriter()

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    return calls


def install_forbidden_connector(monkeypatch: pytest.MonkeyPatch) -> None:
    async def forbidden(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        raise AssertionError(f"must not connect to {ip}")

    monkeypatch.setattr(probe, "_open_connection", forbidden)


# --- explicit schemes -------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (b"HTTP/1.1 200 OK\r\n", True),
        (b"HTTP/1.1 204 No Content\r\n", True),
        (b"HTTP/1.1 301 Moved Permanently\r\n", True),
        (b"HTTP/1.1 302 Found\r\n", True),
        (b"HTTP/1.1 307 Temporary Redirect\r\n", True),
        (b"HTTP/2 200\r\n", True),
        (b"HTTP/1.1 400 Bad Request\r\n", False),
        (b"HTTP/1.1 404 Not Found\r\n", False),
        (b"HTTP/1.1 500 Internal Server Error\r\n", False),
        (b"HTTP/1.1 503 Unavailable\r\n", False),
        (b"garbage\r\n", False),
        (b"", False),
        (b"HTTP/1.1 20\r\n", False),
        # Malformed status versions and unterminated lines are unusable.
        (b"HTTP/9.9 200 OK\r\n", False),
        (b"HTTP/1.1 200 OK", False),
    ],
)
async def test_status_truth_table(
    monkeypatch: pytest.MonkeyPatch, line: bytes, expected: bool
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    install_connector(monkeypatch, {80: line, 443: line})
    assert await is_available("https://example.com/x") is expected


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_explicit_scheme_probes_only_itself(
    monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    calls = install_connector(monkeypatch, {80: OK, 443: OK})
    assert await is_available(f"{scheme}://example.com/x") is True
    expected_port = 80 if scheme == "http" else 443
    assert [call[1] for call in calls] == [expected_port]


async def test_connection_failure_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    install_connector(monkeypatch, {80: None, 443: None})
    assert await is_available("http://example.com/x") is False


async def test_tls_verification_failure_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))

    async def failing_open(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        raise ssl.SSLCertVerificationError("certificate verify failed")

    monkeypatch.setattr(probe, "_open_connection", failing_open)
    assert await is_available("https://example.com/x") is False


async def test_oversized_status_line_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))

    async def overflowing_open(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        return OverflowReader(b""), FakeWriter()

    monkeypatch.setattr(probe, "_open_connection", overflowing_open)
    assert await is_available("http://example.com/x") is False


# --- DNS resolution and pinning --------------------------------------------


async def test_make_resolver_disables_search_suffixes() -> None:
    resolver = probe._make_resolver()
    assert resolver.search == []
    assert resolver.use_search_by_default is False


async def test_dns_lookup_is_bounded_and_searchless(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = FakeResolver({"A": ["1.1.1.1"]})
    result = await probe._resolve_public_addresses("example.com", resolver)
    assert result == [IPv4Address("1.1.1.1")]
    assert resolver.calls == [
        ("example.com", "A", probe._DNS_LIFETIME_SECONDS, False),
        ("example.com", "AAAA", probe._DNS_LIFETIME_SECONDS, False),
    ]


async def test_dns_lookups_run_concurrently(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each family's lookup waits until the other has started; sequential
    # lookups would deadlock on the barrier and fail the guard timeout.
    resolver = BarrierResolver()
    monkeypatch.setattr(probe, "_make_resolver", lambda: resolver)
    install_connector(monkeypatch, {80: OK})
    assert await is_available("http://example.com/x") is True
    assert sorted(resolver.calls) == ["A", "AAAA"]


async def test_resolver_construction_failure_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_resolver() -> dns.asyncresolver.Resolver:
        raise dns.exception.DNSException("broken resolv.conf")  # type: ignore[no-untyped-call]

    monkeypatch.setattr(probe, "_make_resolver", broken_resolver)
    install_forbidden_connector(monkeypatch)
    assert await is_available("http://example.com/x") is False


async def test_only_public_addresses_are_kept_one_per_family() -> None:
    resolver = FakeResolver(
        {
            "A": [
                "127.0.0.1",
                "10.0.0.5",
                "169.254.1.1",
                "224.0.0.1",
                "0.0.0.0",
                "192.88.99.1",
                "100.64.0.1",
                "1.1.1.1",
                "8.8.8.8",
            ],
            "AAAA": [
                "::1",
                "fe80::1",
                "ff02::1",
                "::ffff:8.8.8.8",
                "64:ff9b::1",
                "2002:0700::1",
                "2001:4860:4860::8888",
            ],
        }
    )
    result = await probe._resolve_public_addresses("example.com", resolver)
    assert result == [IPv4Address("1.1.1.1"), IPv6Address("2001:4860:4860::8888")]


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("1.1.1.1", [IPv4Address("1.1.1.1")]),
        ("2001:4860:4860::8888", [IPv6Address("2001:4860:4860::8888")]),
        ("127.0.0.1", []),
        ("::1", []),
        ("169.254.169.254", []),
        ("224.0.0.1", []),
    ],
)
async def test_ip_literals_skip_dns(host: str, expected: list[object]) -> None:
    resolver = FakeResolver({"A": ["9.9.9.9"], "AAAA": ["2001:4860:4860::8888"]})
    result = await probe._resolve_public_addresses(host, resolver)
    assert result == expected
    assert resolver.calls == []


@pytest.mark.parametrize(
    "error",
    [
        dns.resolver.NXDOMAIN("example.com"),  # type: ignore[no-untyped-call]
        dns.resolver.LifetimeTimeout("example.com"),  # type: ignore[no-untyped-call]
    ],
)
async def test_dns_failure_makes_probe_unavailable(
    monkeypatch: pytest.MonkeyPatch, error: dns.exception.DNSException
) -> None:
    install_resolver(monkeypatch, FakeResolver(error=error))
    install_forbidden_connector(monkeypatch)
    assert await is_available("http://example.com/x") is False


async def test_ipv4_failure_falls_back_to_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(
        monkeypatch, FakeResolver({"A": ["1.1.1.1"], "AAAA": ["2001:4860:4860::8888"]})
    )
    calls: list[str] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        calls.append(ip)
        if ip == "1.1.1.1":
            raise ConnectionRefusedError("refused")
        return FakeReader(OK), FakeWriter()

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    assert await is_available("http://example.com/x") is True
    assert calls == ["1.1.1.1", "2001:4860:4860::8888"]


# --- TLS behaviour ----------------------------------------------------------


async def test_https_pins_ip_and_verifies_original_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    captured: dict[str, object] = {}

    async def fake_open(
        host: str,
        port: int,
        *,
        ssl: ssl.SSLContext | None = None,
        server_hostname: str | None = None,
        **kwargs: object,
    ) -> tuple[FakeReader, FakeWriter]:
        captured.update(host=host, port=port, ssl=ssl, server_hostname=server_hostname)
        return FakeReader(OK), FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open)
    assert await is_available("https://example.com/deep/path?q=1") is True
    assert captured["host"] == "1.1.1.1"
    assert captured["port"] == 443
    assert captured["server_hostname"] == "example.com"
    context = captured["ssl"]
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname is True
    assert context.verify_mode is ssl.VerifyMode.CERT_REQUIRED


async def test_http_connects_without_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    captured: dict[str, object] = {}

    async def fake_open(
        host: str,
        port: int,
        *,
        ssl: ssl.SSLContext | None = None,
        server_hostname: str | None = None,
        **kwargs: object,
    ) -> tuple[FakeReader, FakeWriter]:
        captured.update(ssl=ssl, server_hostname=server_hostname)
        return FakeReader(OK), FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open)
    assert await is_available("http://example.com/x") is True
    assert captured["ssl"] is None
    assert captured["server_hostname"] is None


async def test_open_connection_passes_line_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    captured: dict[str, object] = {}

    async def fake_open(
        host: str,
        port: int,
        *,
        ssl: ssl.SSLContext | None = None,
        server_hostname: str | None = None,
        limit: int = 0,
    ) -> tuple[FakeReader, FakeWriter]:
        captured["limit"] = limit
        return FakeReader(OK), FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open)
    assert await is_available("http://example.com/x") is True
    assert captured["limit"] == probe._LINE_LIMIT_BYTES


# --- request shape ----------------------------------------------------------


async def test_request_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    writers: list[FakeWriter] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        writer = FakeWriter()
        writers.append(writer)
        return FakeReader(OK), writer

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    assert await is_available("https://example.com:8443/a/b?q=1#frag") is True
    sent = writers[0].sent
    assert sent.startswith(b"HEAD /a/b?q=1 HTTP/1.1\r\n")
    assert b"Host: example.com:8443\r\n" in sent
    assert b"Connection: close\r\n" in sent
    assert b"frag" not in sent
    assert writers[0].closed is True


async def test_host_header_omits_default_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    writers: list[FakeWriter] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        writer = FakeWriter()
        writers.append(writer)
        return FakeReader(OK), writer

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    assert await is_available("http://example.com/x") is True
    assert b"Host: example.com\r\n" in writers[0].sent


async def test_host_header_brackets_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch, FakeResolver({"AAAA": ["2001:4860:4860::8888"]}))
    calls: list[tuple[str, int]] = []
    writers: list[FakeWriter] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        calls.append((ip, port))
        writer = FakeWriter()
        writers.append(writer)
        return FakeReader(OK), writer

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    assert await is_available("http://[2001:4860:4860::8888]:8080/x") is True
    assert calls == [("2001:4860:4860::8888", 8080)]
    assert b"Host: [2001:4860:4860::8888]:8080\r\n" in writers[0].sent


async def test_empty_path_becomes_root_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    writers: list[FakeWriter] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        writer = FakeWriter()
        writers.append(writer)
        return FakeReader(OK), writer

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    assert await is_available("http://example.com") is True
    assert writers[0].sent.startswith(b"HEAD / HTTP/1.1\r\n")


async def test_redirects_are_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    calls: list[str] = []
    writers: list[FakeWriter] = []

    async def open_connection(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        calls.append(ip)
        writer = FakeWriter()
        writers.append(writer)
        return (
            FakeReader(b"HTTP/1.1 302 Found\r\nLocation: http://elsewhere/y\r\n\r\n"),
            writer,
        )

    monkeypatch.setattr(probe, "_open_connection", open_connection)
    assert await is_available("http://example.com/x") is True
    assert calls == ["1.1.1.1"]
    assert len(writers) == 1


# --- time budgets -----------------------------------------------------------


async def test_probe_wraps_everything_in_the_overall_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[float] = []

    async def instant_timeout(coro: Coroutine[Any, Any, bool], timeout: float) -> bool:
        captured.append(timeout)
        coro.close()
        raise TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", instant_timeout)
    assert await is_available("http://example.com/x") is False
    assert captured == [probe.PROBE_TIMEOUT_SECONDS]


async def test_status_line_wait_uses_its_own_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_wait_for = asyncio.wait_for
    captured: list[float] = []

    async def spy(coro: Coroutine[Any, Any, Any], timeout: float) -> Any:
        captured.append(timeout)
        if timeout == probe.STATUS_LINE_TIMEOUT_SECONDS:
            # Expire the status-line budget immediately and deterministically.
            timeout = 0.0
        return await real_wait_for(coro, timeout)

    async def hanging_open(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        return HangingReader(), FakeWriter()

    monkeypatch.setattr(asyncio, "wait_for", spy)
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    monkeypatch.setattr(probe, "_open_connection", hanging_open)
    assert await is_available("http://example.com/x") is False
    assert captured == [probe.PROBE_TIMEOUT_SECONDS, probe.STATUS_LINE_TIMEOUT_SECONDS]


async def test_cancellation_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch, FakeResolver({"A": ["1.1.1.1"]}))
    entered = asyncio.Event()

    async def hanging_open(
        ip: str, port: int, host: str, ssl_context: ssl.SSLContext | None
    ) -> tuple[FakeReader, FakeWriter]:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(probe, "_open_connection", hanging_open)
    task = asyncio.create_task(is_available("http://example.com/x"))
    try:
        # Wait until the probe is inside the connection attempt; the
        # generous timeout is a deadlock guard, not a timing assertion.
        await asyncio.wait_for(entered.wait(), timeout=5.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# --- non-public targets are never contacted --------------------------------


async def test_non_public_literals_are_never_contacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_forbidden_connector(monkeypatch)
    for url in [
        "http://127.0.0.1/x",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.1.2.3/",
        "http://192.168.0.1/",
        "http://224.0.0.1/",
        "http://[fe80::1]/",
        "http://[fec0::1]/",
        "http://[ff02::1]/",
        "http://0.0.0.0/",
        "http://[::ffff:1.1.1.1]/",
    ]:
        assert await is_available(url) is False, url


async def test_dns_returning_only_private_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(
        monkeypatch,
        FakeResolver({"A": ["127.0.0.1", "10.0.0.1"], "AAAA": ["::1"]}),
    )
    install_forbidden_connector(monkeypatch)
    assert await is_available("http://example.com/x") is False


# --- validation -------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "example.com/x",  # scheme selection belongs to the urls layer
        "127.0.0.1",
        "ftp://example.com",
        "javascript:alert(1)",
        "http://user:pw@example.com",
        "http://user@example.com",
        "http://",
        "http://example.com:99999",
        "http://example.com:abc",
        "http://exa mple.de",
        "http://example.com/\x00",
    ],
)
async def test_non_explicit_or_malformed_urls_raise(url: str) -> None:
    with pytest.raises(ValueError):
        await is_available(url)


async def test_non_string_url_raises() -> None:
    with pytest.raises(TypeError):
        await is_available(123)  # type: ignore[arg-type]
