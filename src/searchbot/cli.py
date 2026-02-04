from __future__ import annotations

import argparse
import json
import logging

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.core.logging_config import configure_logging
from searchbot.manager import BotManager


logger = logging.getLogger(__name__)


def main() -> None:
    configure_logging()

    parser = argparse.ArgumentParser(prog="searchbot")
    parser.add_argument("--site", required=True, help="Single site key or comma-separated list")
    parser.add_argument("--query", required=True)
    parser.add_argument("--output", help="Optional file path to write JSON output")
    args = parser.parse_args()

    http = HttpClient()
    auth = AuthCache()
    try:
        mgr = BotManager(http=http, auth=auth)
        products: list = []
        sites = [s.strip() for s in args.site.split(",") if s.strip()]
        if not sites:
            parser.error("--site must include at least one site key")
        for site in sites:
            try:
                results = mgr.search(site=site, query=args.query)
            except Exception:
                logger.exception("Site '%s' failed; continuing", site)
                continue
            products.extend(results)

        payload = json.dumps([p.model_dump() for p in products], ensure_ascii=False, indent=2, default=str)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(payload)
        else:
            print(payload)
    finally:
        http.close()


if __name__ == "__main__":
    main()
