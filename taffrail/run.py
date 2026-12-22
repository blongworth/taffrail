"""`taffrail` entry point: serve the web app, optionally with the collector.

    taffrail                          # map + ingest (shore/server laptop)
    taffrail --collect                # also read NMEA, log locally, forward (ship)
    taffrail --host 0.0.0.0           # reachable from other machines

SSL_CERTFILE + SSL_KEYFILE (or --ssl-certfile/--ssl-keyfile) serve HTTPS instead
of HTTP on the same port (the ship box: deploy/sbc/setup_tls.sh).
"""

from __future__ import annotations

import argparse
import logging
import os

import uvicorn
from dotenv import load_dotenv

load_dotenv()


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
