"""`taffrail` entry point: serve the web app, optionally with the collector.

    taffrail                          # map + ingest (shore/server laptop)
    taffrail --collect                # also read NMEA, log locally, forward (ship)
    taffrail --host 0.0.0.0           # reachable from other machines

Listening beyond loopback (--host 0.0.0.0, a LAN address) requires
TRACKER_INGEST_TOKEN (other than the example configs' change-me), so nobody else on the network can post positions.

SSL_CERTFILE + SSL_KEYFILE (or --ssl-certfile/--ssl-keyfile) serve HTTPS instead
of HTTP on the same port (the ship box: deploy/sbc/setup_tls.sh).
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os

import uvicorn
from dotenv import load_dotenv

load_dotenv()

# The example configs' value; refused like an unset token.
PLACEHOLDER_TOKEN = "change-me"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # a hostname
        return False


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Serve the Taffrail map and ingest API."
    )
    parser.add_argument("--host", default=os.getenv("LIVE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("LIVE_PORT", "8090")))
    parser.add_argument(
        "--collect",
        action="store_true",
        help="also run the NMEA collector in this process (same as COLLECT=1)",
    )
    parser.add_argument(
        "--ssl-certfile",
        default=os.getenv("SSL_CERTFILE") or None,
        help="serve HTTPS with this certificate chain (PEM); needs --ssl-keyfile",
    )
    parser.add_argument(
        "--ssl-keyfile",
        default=os.getenv("SSL_KEYFILE") or None,
        help="private key for --ssl-certfile (PEM)",
    )
    args = parser.parse_args()
    if bool(args.ssl_certfile) != bool(args.ssl_keyfile):
        parser.error("set both SSL_CERTFILE and SSL_KEYFILE (or neither)")
    token = os.getenv("TRACKER_INGEST_TOKEN", "").strip()
    if not _is_loopback(args.host) and token in ("", PLACEHOLDER_TOKEN):
        parser.error(
            f"--host {args.host} is reachable from other machines: set "
            "TRACKER_INGEST_TOKEN (not the example's change-me) so only your "
            "collectors can post positions"
        )

    if args.collect:
        os.environ["COLLECT"] = "1"
    # Root logging for the collector; uvicorn configures only its own loggers.
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    uvicorn.run(
        "taffrail.live:app",
        host=args.host,
        port=args.port,
        ssl_certfile=args.ssl_certfile,
        ssl_keyfile=args.ssl_keyfile,
        # Open /track SSE streams never end on their own; without a limit uvicorn
        # waits for them forever and systemd has to kill it on restart.
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
