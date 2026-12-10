from __future__ import annotations

import pytest

from sharp_tracker import run


@pytest.fixture
def uvicorn_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(run.uvicorn, "run", lambda app, **kw: calls.append(kw))
    for var in ("SSL_CERTFILE", "SSL_KEYFILE", "COLLECT"):
        monkeypatch.delenv(var, raising=False)
    return calls


def test_plain_http_by_default(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["sharp-tracker"])
    run.main()
    assert uvicorn_calls[0]["ssl_certfile"] is None
    assert uvicorn_calls[0]["ssl_keyfile"] is None


def test_https_from_env(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["sharp-tracker"])
    monkeypatch.setenv("SSL_CERTFILE", "/tls/fullchain.pem")
    monkeypatch.setenv("SSL_KEYFILE", "/tls/privkey.pem")
    run.main()
    assert uvicorn_calls[0]["ssl_certfile"] == "/tls/fullchain.pem"
    assert uvicorn_calls[0]["ssl_keyfile"] == "/tls/privkey.pem"


def test_cert_without_key_is_refused(monkeypatch, uvicorn_calls):
    monkeypatch.setattr("sys.argv", ["sharp-tracker"])
    monkeypatch.setenv("SSL_CERTFILE", "/tls/fullchain.pem")
    with pytest.raises(SystemExit):
        run.main()
    assert uvicorn_calls == []
