from __future__ import annotations

import importlib.util

import pytest
from conftest import ROOT

spec = importlib.util.spec_from_file_location(
    "update_dns", ROOT / "deploy" / "sbc" / "update_dns.py"
)
update_dns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_dns)

HOST = "box1.tracker.example.org"


class FakeCloudflare:
    """Just enough of the Cloudflare v4 API: one zone, its A records."""

    def __init__(self, zone="example.org", records=None):
        self.zone = zone
        self.records = records or []
        self.calls = []

    def __call__(self, method, path, body):
        self.calls.append((method, path, body))
        if path.startswith("/zones?"):
            return [{"id": "z1"}] if path == f"/zones?name={self.zone}" else []
        if method == "GET":
            return list(self.records)
        if method == "POST":
            self.records.append({"id": "r1", **body})
            return self.records[-1]
        if method == "PATCH":
            self.records[0].update(body)
            return self.records[0]
        raise AssertionError(f"unexpected {method} {path}")

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PATCH")]


def test_creates_missing_record_unproxied():
    api = FakeCloudflare()
    assert update_dns.upsert_a_record(api, HOST, "192.168.20.50") == "created"
    assert api.writes() == [
        (
            "POST",
            "/zones/z1/dns_records",
            {
                "type": "A",
                "name": HOST,
                "content": "192.168.20.50",
                "ttl": 60,
                "proxied": False,
            },
        )
    ]


def test_updates_record_when_box_moves_to_another_ship():
    api = FakeCloudflare(
        records=[{"id": "r1", "name": HOST, "content": "192.168.20.50"}]
    )
    assert update_dns.upsert_a_record(api, HOST, "10.1.4.23") == "updated"
    assert api.writes() == [
        ("PATCH", "/zones/z1/dns_records/r1", {"content": "10.1.4.23"})
    ]


def test_same_address_writes_nothing():
    api = FakeCloudflare(records=[{"id": "r1", "name": HOST, "content": "10.1.4.23"}])
    assert update_dns.upsert_a_record(api, HOST, "10.1.4.23") == "unchanged"
    assert api.writes() == []


def test_finds_delegated_subzone_before_parent():
    api = FakeCloudflare(zone="tracker.example.org")
    update_dns.upsert_a_record(api, HOST, "10.1.4.23")
    lookups = [c[1] for c in api.calls if c[1].startswith("/zones?")]
    assert lookups == [
        "/zones?name=box1.tracker.example.org",
        "/zones?name=tracker.example.org",
    ]


def test_no_zone_is_an_error():
    with pytest.raises(RuntimeError, match="no Cloudflare zone"):
        update_dns.upsert_a_record(FakeCloudflare(zone="other.net"), HOST, "10.1.4.23")


def test_main_publishes_override_address(monkeypatch, capsys):
    api = FakeCloudflare()
    monkeypatch.setattr(update_dns, "cloudflare_api", lambda token: api)
    monkeypatch.setenv("TLS_HOSTNAME", HOST + ".")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    monkeypatch.setenv("DNS_LAN_IP", "192.168.20.50")
    assert update_dns.main() == 0
    assert api.records[0]["content"] == "192.168.20.50"
    assert f"{HOST} -> 192.168.20.50 (created)" in capsys.readouterr().out


def test_main_reports_api_failure_without_traceback(monkeypatch, capsys):
    def offline(method, path, body):
        raise OSError("Network is unreachable")

    monkeypatch.setattr(update_dns, "cloudflare_api", lambda token: offline)
    monkeypatch.setenv("TLS_HOSTNAME", HOST)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    monkeypatch.setenv("DNS_LAN_IP", "192.168.20.50")
    assert update_dns.main() == 1
    assert "retried by the timer" in capsys.readouterr().err


def test_main_needs_hostname_and_token(monkeypatch):
    monkeypatch.delenv("TLS_HOSTNAME", raising=False)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    assert update_dns.main() == 2


def test_lan_ip_is_the_interface_toward_the_probe():
    assert update_dns.lan_ip("127.0.0.1") == "127.0.0.1"
