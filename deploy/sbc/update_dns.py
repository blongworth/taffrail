"""Point the ship box's HTTPS name at its current LAN address (taffrail-dns.timer).

The box keeps one permanent name (TLS_HOSTNAME, e.g. box1.tracker.example.org)
and one certificate for it, whatever ship it is on. Each ship gives the box a
different LAN address, so this script publishes that address as the name's A
record through the Cloudflare API: dynamic DNS with a private IP. It needs
internet only while it runs; at sea without internet it fails harmlessly and
the timer retries. Stdlib only.

Env: TLS_HOSTNAME, CLOUDFLARE_API_TOKEN (Zone:Read + DNS:Edit on the zone),
DNS_LAN_IP (optional: skip detection), NMEA_SOURCE/NMEA_HOST (the ship-LAN
host used to find which interface faces the ship network).
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from urllib.parse import urlencode

API = "https://api.cloudflare.com/client/v4"
TTL_SECONDS = 60

# (method, path, body) -> the response's "result"
Api = Callable[[str, str, "dict | None"], object]


def lan_ip(probe_host: str) -> str:
    """Address of the interface that routes to probe_host (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((probe_host, 9))
        return s.getsockname()[0]


def cloudflare_api(token: str) -> Api:
    def call(method: str, path: str, body: dict | None = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.load(resp)
        except urllib.error.HTTPError as exc:
            payload = json.load(exc)
        if not payload.get("success"):
            raise RuntimeError(f"Cloudflare {method} {path}: {payload.get('errors')}")
        return payload["result"]

    return call


def find_zone(api: Api, hostname: str) -> str:
    """Zone id for the longest suffix of hostname that is a zone on the account."""
    labels = hostname.split(".")
    for i in range(len(labels) - 1):
        zones = api("GET", "/zones?" + urlencode({"name": ".".join(labels[i:])}), None)
        if zones:
            return zones[0]["id"]
    raise RuntimeError(f"no Cloudflare zone on this token covers {hostname}")


def upsert_a_record(api: Api, hostname: str, ip: str) -> str:
    """Create or update hostname's A record; returns what was done."""
    zone = find_zone(api, hostname)
    query = urlencode({"type": "A", "name": hostname})
    records = api("GET", f"/zones/{zone}/dns_records?{query}", None)
    if not records:
        body = {
            "type": "A",
            "name": hostname,
            "content": ip,
            "ttl": TTL_SECONDS,
            "proxied": False,
        }
        api("POST", f"/zones/{zone}/dns_records", body)
        return "created"
    record = records[0]
    if record["content"] == ip:
        return "unchanged"
    api("PATCH", f"/zones/{zone}/dns_records/{record['id']}", {"content": ip})
    return "updated"


def main() -> int:
    hostname = os.getenv("TLS_HOSTNAME", "").strip().rstrip(".")
    token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not hostname or not token:
        print("TLS_HOSTNAME and CLOUDFLARE_API_TOKEN must be set", file=sys.stderr)
        return 2
    ip = os.getenv("DNS_LAN_IP", "").strip()
    if not ip:
        tcp = os.getenv("NMEA_SOURCE", "tcp") == "tcp" and os.getenv("NMEA_HOST")
        probe = os.environ["NMEA_HOST"] if tcp else "1.1.1.1"
        try:
            ip = lan_ip(probe)
        except OSError as exc:
            print(
                f"can't find the LAN address (route to {probe}): {exc}", file=sys.stderr
            )
            return 1
    ipaddress.IPv4Address(ip)  # fail loudly on a typo in DNS_LAN_IP
    try:
        done = upsert_a_record(cloudflare_api(token), hostname, ip)
    except (OSError, RuntimeError, ValueError) as exc:  # URLError is an OSError
        print(f"DNS update failed (retried by the timer): {exc}", file=sys.stderr)
        return 1
    print(f"{hostname} -> {ip} ({done})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
