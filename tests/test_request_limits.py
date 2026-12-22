"""
What protects the server before an upload's body is parsed: size limits,
admission control, authentication first, timeouts, and temp file cleanup.
"""
import asyncio
import json
from contextlib import suppress

import pytest

import request_limits
from config import settings
from request_limits import RequestSizeLimitMiddleware, UploadAdmission


# The middleware on its own, with a stand-in app

class Stub:
    """A minimal ASGI app that reads the whole body and answers 200."""

    def __init__(self):
        self.pulled = []
        self.slots = []

    async def __call__(self, scope, receive, send):
        self.slots.append(scope.get(request_limits.SCOPE_SLOT))
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            self.pulled.append(len(message.get("body", b"")))
            more = message.get("more_body", False)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


async def run_middleware(app, headers, chunks, path="/admin/upload", ending="end", method="POST"):
    sent, queue = [], list(chunks)

    async def receive():
        if queue:
            body = queue.pop(0)
            return {"type": "http.request", "body": body, "more_body": bool(queue) or ending != "end"}
        if ending == "end":
            return {"type": "http.request", "body": b"", "more_body": False}
        if ending == "disconnect":
            return {"type": "http.disconnect"}
        await asyncio.sleep(3600)

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": path, "method": method, "headers": [(k.encode(), v.encode()) for k, v in headers]}
    await RequestSizeLimitMiddleware(app)(scope, receive, send)
    status = sent[0]["status"] if sent else None
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, (json.loads(body) if body.startswith(b"{") else body), {k.decode(): v.decode() for k, v in sent[0]["headers"]} if sent else {}


def run(app, headers, chunks, **kw):
    return asyncio.run(run_middleware(app, headers, chunks, **kw))


@pytest.fixture(autouse=True)
def small_limits(monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 0.01)  # about 10 KB
    monkeypatch.setattr(settings, "MAX_REQUEST_KB", 1)
    monkeypatch.setattr(request_limits, "admission", UploadAdmission(5))

    async def allowed(scope):
        return None

    monkeypatch.setattr(request_limits, "_preflight", allowed)


def test_declared_oversize_is_refused_without_reading_the_body():
    app = Stub()
    status, body, _ = run(app, [("content-length", "999999")], [b"x" * 10])

    assert status == 413 and body["code"] == "request_too_large"
    assert app.pulled == [] and app.slots == [], "the app was never called"
    assert request_limits.admission.in_flight == 0


def test_no_content_length_is_counted_as_it_streams():
    app = Stub()

    status, _, _ = run(app, [], [b"x" * 4000] * 10)

    assert status == 413
    assert len(app.pulled) <= 3, "reading stopped near the limit, not after the whole body"


def test_understated_content_length_is_a_bad_request():
    status, body, _ = run(Stub(), [("content-length", "10")], [b"x" * 500])

    assert status == 400 and body["code"] == "bad_content_length"


def test_overstated_content_length_is_the_apps_problem_not_a_size_violation():
    assert run(Stub(), [("content-length", "100")], [b"x" * 100])[0] == 200
    assert run(Stub(), [("content-length", "9000")], [b"x" * 100])[0] == 200


@pytest.mark.parametrize("value", ["abc", "-5", "1e3", "5 5"])
def test_invalid_content_length_is_a_bad_request(value):
    app = Stub()
    status, _, _ = run(app, [("content-length", value)], [b"x"])

    assert status == 400 and app.pulled == []


def test_conflicting_content_lengths_are_a_bad_request():
    assert run(Stub(), [("content-length", "5"), ("content-length", "6")], [b"x" * 5])[0] == 400


def test_other_paths_use_the_small_limit():
    assert run(Stub(), [("content-length", "2000")], [b"x"], path="/auth/login")[0] == 413
    assert run(Stub(), [("content-length", "2000")], [b"x"], path="/admin/upload")[0] == 200


def test_non_http_scopes_pass_through():
    called = []

    async def inner(scope, receive, send):
        called.append(scope["type"])

    asyncio.run(RequestSizeLimitMiddleware(inner)({"type": "lifespan"}, None, None))
    assert called == ["lifespan"]


# Admission control

def test_excess_uploads_are_refused_before_anything_is_read(monkeypatch):
    monkeypatch.setattr(request_limits, "admission", UploadAdmission(1))

    async def scenario():
        gate = asyncio.Event()

        class Slow(Stub):
            async def __call__(self, scope, receive, send):
                await gate.wait()
                await super().__call__(scope, receive, send)

        first = asyncio.create_task(run_middleware(Slow(), [], [b"x"]))
        await asyncio.sleep(0.05)
        second_app = Stub()
        second = await run_middleware(second_app, [], [b"x"])
        gate.set()
        return second, second_app, await first

    (status, body, headers), second_app, (first_status, _, _) = asyncio.run(scenario())

    assert status == 503 and body["code"] == "upload_capacity" and headers["retry-after"]
    assert second_app.pulled == [] and second_app.slots == []
    assert first_status == 200
    assert request_limits.admission.in_flight == 0


def test_the_slot_is_released_when_the_app_fails():
    async def failing(scope, receive, send):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run(failing, [], [b"x"])

    assert request_limits.admission.in_flight == 0


def test_a_handed_off_slot_stays_until_its_new_owner_releases_it():
    class HandsOff(Stub):
        async def __call__(self, scope, receive, send):
            scope[request_limits.SCOPE_SLOT].handed_off = True
            self.slot = scope[request_limits.SCOPE_SLOT]
            await super().__call__(scope, receive, send)

    app = HandsOff()
    run(app, [], [b"x"])

    assert request_limits.admission.in_flight == 1, "the request ended but the worker still owns the slot"
    app.slot.release()
    app.slot.release()  # releasing twice is harmless
    assert request_limits.admission.in_flight == 0


def test_only_uploads_are_admitted_and_counted():
    app = Stub()
    run(app, [], [b"x"], path="/auth/login")
    run(app, [], [b"x"], path="/admin/upload", method="GET")

    assert app.slots == [None, None]


# Slow clients

def test_a_client_that_stops_sending_is_cut_off(monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_BODY_IDLE_TIMEOUT_SECONDS", 0.2)
    app = Stub()

    status, body, _ = run(app, [], [b"x" * 100], ending="hang")

    assert status == 408 and body["code"] == "request_timeout"
    assert request_limits.admission.in_flight == 0


def test_a_client_that_trickles_is_cut_off_by_the_total_timeout(monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_BODY_IDLE_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(settings, "UPLOAD_BODY_TOTAL_TIMEOUT_SECONDS", 0.4)
    queue = [b"x"] * 1000

    async def scenario():
        async def receive():
            await asyncio.sleep(0.05)
            return {"type": "http.request", "body": queue.pop(), "more_body": True}

        sent = []

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "path": "/admin/upload", "method": "POST", "headers": []}
        await RequestSizeLimitMiddleware(Stub())(scope, receive, send)
        return sent[0]["status"]

    assert asyncio.run(scenario()) == 408
    assert len(queue) > 900, "stopped after a few chunks, not after all of them"
    assert request_limits.admission.in_flight == 0


def test_a_disconnect_while_the_body_is_arriving_ends_the_request():
    status, body, _ = run(Stub(), [], [b"x" * 100], ending="disconnect")

    assert status == 400 and body["code"] == "client_disconnected"
    assert request_limits.admission.in_flight == 0


def test_timeouts_do_not_apply_after_the_body_is_complete(monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_BODY_IDLE_TIMEOUT_SECONDS", 0.05)

    class SlowAfterwards(Stub):
        async def __call__(self, scope, receive, send):
            await super().__call__(scope, receive, send)

    assert run(SlowAfterwards(), [], [b"x"])[0] == 200
