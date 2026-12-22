"""Search text must not reach the access log."""
import logging
import socket
import threading
import time

import httpx
import pytest
import uvicorn

import log_privacy
import main

SECRET = "hunter2-" + "not-real-value"


@pytest.mark.parametrize("path, masked", [
    ("/health", "/health"),
    (f"/search/runbooks?query={SECRET}&top_k=5", "/search/runbooks?query=***&top_k=5"),
    ("/logs/3/entries?q=a%20b&level=error&limit=50", "/logs/3/entries?q=***&level=error&limit=50"),
    ("/logs/3/entries?start=2026-01-02T03%3A04%3A05Z&include_total=true",
     "/logs/3/entries?start=2026-01-02T03%3A04%3A05Z&include_total=true"),
    (f"/x?limit={SECRET}&level={SECRET}", "/x?limit=***&level=***"),
    (f"/x?{SECRET}", "/x?***"),
    (f"/x?{SECRET}=1", "/x?***=***"),
    ("/x?q=", "/x?q="),
])
def test_masking(path, masked):
    assert log_privacy.mask_query(path) == masked
    assert SECRET not in log_privacy.mask_query(path)


def test_installed_once():
    log_privacy.install()
    log_privacy.install()

    filters = logging.getLogger("uvicorn.access").filters
    assert sum(isinstance(f, log_privacy.MaskQueryStrings) for f in filters) == 1


def test_a_real_uvicorn_access_line_is_masked():
    """The filter depends on uvicorn's record format, so check it against uvicorn."""
    lines = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    handler = Collect()
    access = logging.getLogger("uvicorn.access")
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        access.addHandler(handler)
        access.setLevel(logging.INFO)
        httpx.get(f"http://127.0.0.1:{port}/hello", params={"name": SECRET}, trust_env=False)
        while not lines and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        access.removeHandler(handler)
        server.should_exit = True
        thread.join(10)

    assert lines and "/hello?name=***" in lines[0]
    assert SECRET not in "".join(lines)
