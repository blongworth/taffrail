from __future__ import annotations

import pytest

from taffrail import run


@pytest.fixture
def uvicorn_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(run.uvicorn, "run", lambda app, **kw: calls.append(kw))
    for var in ("SSL_CERTFILE", "SSL_KEYFILE", "COLLECT", "LIVE_HOST"):
        monkeypatch.delenv(var, raising=False)
    for var in ("TRACKER_INGEST_TOKEN",):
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


def test_open_ingest_on_loopback_is_allowed(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["taffrail", "--host", "127.0.0.1"])
    run.main()
    assert uvicorn_calls[0]["host"] == "127.0.0.1"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.20.50", "box.example.org"])
def test_reachable_host_needs_token(monkeypatch, uvicorn_calls, host):
    monkeypatch.setattr("sys.argv", ["taffrail", "--host", host])
    with pytest.raises(SystemExit):
        run.main()
    assert uvicorn_calls == []


@pytest.mark.parametrize("token", ["change-me", "  "])
def test_reachable_host_refuses_placeholder_token(monkeypatch, uvicorn_calls, token):
    monkeypatch.setattr("sys.argv", ["taffrail", "--host", "0.0.0.0"])
    monkeypatch.setenv("TRACKER_INGEST_TOKEN", token)
    with pytest.raises(SystemExit):
        run.main()
    assert uvicorn_calls == []


def test_reachable_host_with_token(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["taffrail", "--host", "0.0.0.0"])
    monkeypatch.setenv("TRACKER_INGEST_TOKEN", "secret")
    run.main()
    assert uvicorn_calls[0]["host"] == "0.0.0.0"
