from __future__ import annotations

import pytest

from taffrail import run


@pytest.fixture
def uvicorn_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(run.uvicorn, "run", lambda app, **kw: calls.append(kw))
    for var in ("SSL_CERTFILE", "SSL_KEYFILE", "COLLECT"):
        monkeypatch.delenv(var, raising=False)
    return calls


def test_plain_http_by_default(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["taffrail"])
    run.main()
    assert uvicorn_calls[0]["ssl_certfile"] is None
    assert uvicorn_calls[0]["ssl_keyfile"] is None


def test_shutdown_does_not_wait_for_open_streams(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["taffrail"])
    run.main()
    assert uvicorn_calls[0]["timeout_graceful_shutdown"] == 5


def test_https_from_env(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["taffrail"])
    monkeypatch.setenv("SSL_CERTFILE", "/tls/fullchain.pem")
    monkeypatch.setenv("SSL_KEYFILE", "/tls/privkey.pem")
    run.main()
    assert uvicorn_calls[0]["ssl_certfile"] == "/tls/fullchain.pem"
    assert uvicorn_calls[0]["ssl_keyfile"] == "/tls/privkey.pem"


def test_cert_without_key_is_refused(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["taffrail"])
    monkeypatch.setenv("SSL_CERTFILE", "/tls/fullchain.pem")
    with pytest.raises(SystemExit):
        run.main()
    assert uvicorn_calls == []
