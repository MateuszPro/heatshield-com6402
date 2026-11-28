"""Provider contract checks use synthetic responses and never connect to a host."""

from io import BytesIO
import http.client
import json
import ssl
from threading import Event

import pytest

from backend.heatshield_api.errors import ApplicationError
from backend.heatshield_api.services import geocoding as geo

CENTROID = {"postcode": "BL3 5AB", "latitude": 0, "longitude": -180}
PAYLOAD = {"status": 200, "result": CENTROID}


def test_success_requires_a_complete_identity_encoded_json_body():
    # read1() can reach EOF before Content-Length without raising IncompleteRead.
    for header, value, payload in (
        ("Content-Length", "2000", json.dumps(PAYLOAD)),
        ("Content-Length", "-10", json.dumps(PAYLOAD)),
        ("Content-Encoding", "gzip", json.dumps(PAYLOAD)),
        (
            "Content-Type",
            "application/json",
            json.dumps({**PAYLOAD, "extra": float("nan")}),
        ),
    ):
        reply = Reply(200, payload.encode(), "application/json")
        reply.headers[header] = value
        with pytest.raises(ApplicationError) as caught:
            geo._decode_reply(reply, "BL3 5AB", geo._Deadline())
        assert caught.value.http_status == 502


class Reply(BytesIO):
    def __init__(self, status, data, media):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Type": media}


@pytest.fixture
def provider(monkeypatch):
    calls = []

    def configure(status=200, payload=PAYLOAD, media="application/json", failure=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

        class Connection:
            def __init__(self, host, *, timeout, context):
                calls.append((host, timeout, context))
                self.sock = None

            def connect(self):
                if failure:
                    raise failure

            def request(self, method, path, *, headers):
                calls.append((method, path, headers))

            def getresponse(self):
                return Reply(status, data, media)

            def close(self):
                pass

        monkeypatch.setattr(http.client, "HTTPSConnection", Connection)

    return configure, calls


def test_provider_transmits_only_postcode_and_fixed_headers(provider):
    setup, calls = provider
    setup(payload={"status": 200, "result": {**CENTROID, "other_private": "private"}})
    assert geo.GeocodingService().coordinates("BL3 5AB") == (0, -180)
    host, timeout, ctx = calls[0]
    assert host == "api.postcodes.io" and 0 < timeout <= 3
    assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
    assert calls[1] == (
        "GET",
        "/postcodes/BL3%205AB",
        {"Accept": "application/json", "Accept-Encoding": "identity"},
    )
    assert len(calls) == 2


@pytest.mark.parametrize(
    "status,payload,media,expected",
    [
        (404, {"status": 404, "error": "Postcode not found"}, "application/json", 404),
        (
            404,
            {"status": 404, "terminated": CENTROID, "error": "Postcode not found"},
            "application/json",
            404,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "date_of_termination": "199001"}},
            "application/json",
            404,
        ),
        (200, {**PAYLOAD, "terminated": CENTROID}, "application/json", 404),
        (404, {"status": 200, "result": CENTROID}, "application/json", 502),
        (200, {"status": 200.0, "result": CENTROID}, "application/json", 502),
        (200, {"status": 200}, "application/json", 502),
        (200, {"status": 200, "result": []}, "application/json", 502),
        (200, {"status": 404, "result": CENTROID}, "application/json", 502),
        (
            200,
            {"status": 200, "result": {**CENTROID, "postcode": "B33 8TH"}},
            "application/json",
            502,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "latitude": None}},
            "application/json",
            502,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "latitude": "1"}},
            "application/json",
            502,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "latitude": False}},
            "application/json",
            502,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "latitude": float("nan")}},
            "application/json",
            502,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "longitude": 181}},
            "application/json",
            502,
        ),
        (
            200,
            {"status": 200, "result": {**CENTROID, "longitude": float("inf")}},
            "application/json",
            502,
        ),
        (200, PAYLOAD, "text/html", 502),
        (200, b"invalid", "application/json", 502),
        (200, b" " * 16385, "application/json", 502),
        (200, b"\xff", "application/json", 502),
        (301, {}, "text/html", 502),
        (429, {}, "text/html", 503),
        (500, {}, "text/html", 503),
    ],
)
def test_provider_refuses_invalid_or_unavailable_results(
    provider, status, payload, media, expected
):
    setup, _ = provider
    setup(status, payload, media)
    with pytest.raises(ApplicationError) as caught:
        geo.GeocodingService().coordinates("BL3 5AB")
    assert caught.value.http_status == expected
    assert "BL3" not in str(caught.value)


@pytest.mark.parametrize(
    "exception",
    [TimeoutError("private"), ssl.SSLError("private"), ConnectionError("private")],
)
def test_network_errors_are_sanitised(provider, exception):
    setup, _ = provider
    setup(failure=exception)
    with pytest.raises(ApplicationError) as caught:
        geo.GeocodingService().coordinates("BL3 5AB")
    assert caught.value.http_status == 503
    assert "private" not in str(caught.value)


def test_overall_deadline_bounds_stalled_provider_call(monkeypatch):
    started, release = Event(), Event()

    def stalled(*args):
        started.set()
        assert release.wait(2)
        return (0, 0)

    monkeypatch.setattr(geo, "_read_provider", stalled)
    monkeypatch.setattr(geo, "LOOKUP_BUDGET", 0.1)
    try:
        with pytest.raises(ApplicationError) as caught:
            geo.GeocodingService().coordinates("BL3 5AB")
        assert started.is_set()
        assert caught.value.http_status == 503
    finally:
        release.set()


def test_stalled_connections_exhaust_only_the_four_provider_slots(monkeypatch):
    # DNS can return after the caller's deadline. Keep these four workers
    # occupied and verify further requests fail closed without queuing work.
    from concurrent.futures import ThreadPoolExecutor

    release = Event()
    starts = []
    requests = []

    class DelayedConnection:
        sock = None

        def __init__(self, *args, **kwargs):
            pass

        def connect(self):
            starts.append(1)
            assert release.wait(5)

        def request(self, *args, **kwargs):
            requests.append(args)

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", DelayedConnection)
    monkeypatch.setattr(geo, "LOOKUP_BUDGET", 0.1)
    monkeypatch.setattr(ssl, "create_default_context", lambda: None)
    with ThreadPoolExecutor(max_workers=4) as executor:
        monkeypatch.setattr(geo, "_WORKERS", executor)
        try:
            for _ in range(6):
                with pytest.raises(ApplicationError) as caught:
                    geo.GeocodingService().coordinates("BL3 5AB")
                assert caught.value.http_status == 503
        finally:
            release.set()
    assert len(starts) == 4
    assert not requests


@pytest.mark.parametrize("closed", [False, True])
def test_expired_read_interrupts_the_worker_socket(monkeypatch, closed):
    # Simulate a long header read and the race where the socket already closed.
    finished = Event()
    interrupted = Event()

    class StalledSocket:
        def shutdown(self, how):
            assert how == geo.socket.SHUT_RDWR
            interrupted.set()
            if closed:
                raise OSError("socket already closed")

    def read(postcode, deadline):
        deadline.attach(StalledSocket())
        try:
            assert interrupted.wait(5)
            deadline.remaining()
        finally:
            finished.set()

    monkeypatch.setattr(geo, "LOOKUP_BUDGET", 0.1)
    monkeypatch.setattr(geo, "_read_provider", read)
    with pytest.raises(ApplicationError) as caught:
        geo.GeocodingService().coordinates("BL3 5AB")
    assert caught.value.http_status == 503
    assert finished.wait(2)


def test_temporarily_stopped_executor_returns_service_unavailable_without_leaking_slots(
    monkeypatch, provider
):
    from concurrent.futures import ThreadPoolExecutor

    setup, _ = provider
    setup()
    with ThreadPoolExecutor(max_workers=1) as stopped:
        pass
    with monkeypatch.context() as patch:
        patch.setattr(geo, "_WORKERS", stopped)
        for _ in range(5):
            with pytest.raises(ApplicationError) as caught:
                geo.GeocodingService().coordinates("BL3 5AB")
            assert caught.value.http_status == 503
    assert geo.GeocodingService().coordinates("BL3 5AB") == (0, -180)


def test_invalid_service_input_never_constructs_a_provider_request(provider):
    setup, calls = provider
    setup()
    with pytest.raises(ApplicationError):
        geo.GeocodingService().coordinates("https://example.invalid/path")
    assert calls == []
