from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.logging_config import configure_logging
from searchbot.manager import BotManager
from searchbot.providers.registry import PROVIDERS


logger = logging.getLogger(__name__)


def _run_site_worker(site: str, query: str, no_delay: bool) -> tuple[str, float, list[dict], str | None]:
    http = HttpClient()
    auth = AuthCache()
    if no_delay:
        try:
            settings.request_delay_seconds = 0
        except Exception:
            pass
    t0 = time.monotonic()
    try:
        mgr = BotManager(http=http, auth=auth)
        res = mgr.search(site=site, query=query)
        dt = time.monotonic() - t0
        # Return JSON-serializable dicts (avoid pickling pydantic/Decimal types across processes)
        out: list[dict] = []
        for p in res:
            try:
                if hasattr(p, "model_dump"):
                    out.append(p.model_dump())
                elif isinstance(p, dict):
                    out.append(p)
                else:
                    out.append({"value": str(p)})
            except Exception:
                out.append({"value": str(p)})
        return (site, dt, out, None)
    except Exception as exc:
        dt = time.monotonic() - t0
        return (site, dt, [], str(exc))
    finally:
        try:
            http.close()
        except Exception:
            pass


def _resolve_log_path() -> str | None:
    try:
        if getattr(sys, "frozen", False):
            base_dir = Path(sys.executable).resolve().parent
        else:
            base_dir = Path(__file__).resolve().parents[3]
        return str((base_dir / "searchbot.log").resolve())
    except Exception:
        return None


def main() -> None:
    configure_logging()

    parser = argparse.ArgumentParser(prog="searchbot")
    parser.add_argument("--site", required=True, help="Single site key or comma-separated list")
    parser.add_argument("--query", required=True)
    parser.add_argument("--output", help="Optional file path to write JSON output")
    parser.add_argument(
        "--timing",
        action="store_true",
        help="Print per-site timing summary to logs",
    )
    parser.add_argument(
        "--log-level",
        default="",
        help="Override log level for this run (e.g. INFO, DEBUG)",
    )
    parser.add_argument(
        "--no-delay",
        action="store_true",
        help="Disable per-request delay (REQUEST_DELAY_SECONDS=0) for this run",
    )
    parser.add_argument(
        "--parallel",
        action="store_true",
        help="Run sites in parallel (each site runs in its own worker thread)",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=0,
        help="Max parallel workers when --parallel is set (0 => auto)",
    )
    parser.add_argument(
        "--playwright-workers",
        type=int,
        default=0,
        help="Max concurrent Playwright-based sites when --parallel is set (0 => auto)",
    )
    args = parser.parse_args()

    if args.log_level:
        try:
            settings.log_level = str(args.log_level)
        except Exception:
            pass
        try:
            level = getattr(logging, str(args.log_level).upper(), logging.INFO)
            root = logging.getLogger()
            root.setLevel(level)
            for h in list(root.handlers):
                try:
                    h.setLevel(level)
                except Exception:
                    pass
        except Exception:
            pass

    # CLI'de loglar konsola basılmayabilir (file handler). Log dosyası yolunu yazdır.
    try:
        lp = _resolve_log_path()
        if lp:
            print(f"Log file: {lp}")
    except Exception:
        pass

    def _expand_sites(raw_sites: list[str]) -> list[str]:
        expanded: list[str] = []
        for s in raw_sites:
            key = (s or "").strip()
            if not key:
                continue
            if key.lower() == "all":
                # "all" => all unique provider site keys, excluding dega
                classes = set(PROVIDERS.values())
                for cls in sorted(classes, key=lambda c: str(getattr(c, "site", ""))):
                    site_key = str(getattr(cls, "site", "")).strip()
                    if not site_key:
                        continue
                    if site_key.lower() == "dega":
                        continue
                    expanded.append(site_key)
                continue
            expanded.append(key)
        # De-dup while preserving order
        seen: set[str] = set()
        out: list[str] = []
        for s in expanded:
            if s in seen:
                continue
            seen.add(s)
            out.append(s)
        return out

    def _normalize_warehouse_stock(value: object) -> list[dict] | None:
        if not isinstance(value, list):
            return None
        out: list[dict] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            warehouse = item.get("warehouse") or item.get("name") or item.get("depo") or item.get("warehouse_name")
            stock = item.get("stock")
            if stock is None:
                stock = item.get("qty")
            if stock is None:
                stock = item.get("quantity")
            try:
                stock_int = int(stock) if stock is not None else None
            except Exception:
                stock_int = None
            if not warehouse or stock_int is None:
                continue
            out.append({"warehouse": str(warehouse).strip(), "stock": stock_int})
        return out

    def _normalize_product_dict(d: object) -> dict:
        if not isinstance(d, dict):
            return {"value": d}
        out = dict(d)
        ws = _normalize_warehouse_stock(out.get("warehouse_stock"))
        if ws is not None:
            out["warehouse_stock"] = ws
        elif isinstance(out.get("availability"), dict) and out.get("availability"):
            # Some providers (e.g. Martas) may provide per-warehouse stock under `availability`.
            # Convert it to the unified `warehouse_stock` list.
            avail = out.get("availability")
            converted: list[dict] = []
            try:
                for wh, info in avail.items():
                    if not wh:
                        continue
                    qty = None
                    if isinstance(info, dict):
                        qty = info.get("miktar")
                        if qty is None:
                            qty = info.get("amount")
                        if qty is None:
                            qty = info.get("stock")
                        if qty is None:
                            qty = info.get("qty")
                    try:
                        qty_int = int(qty) if qty is not None else None
                    except Exception:
                        qty_int = None
                    if qty_int is None:
                        continue
                    converted.append({"warehouse": str(wh).strip(), "stock": qty_int})
            except Exception:
                converted = []
            if converted:
                out["warehouse_stock"] = converted
        # Ensure stock is int when present
        try:
            if out.get("stock") is not None:
                out["stock"] = int(out["stock"])
        except Exception:
            pass
        return out

    products: list = []
    sites = _expand_sites([s.strip() for s in args.site.split(",") if s.strip()])
    if not sites:
        parser.error("--site must include at least one site key")

    if args.no_delay:
        try:
            settings.request_delay_seconds = 0
        except Exception:
            pass

    total_t0 = time.monotonic()
    timing_rows: list[tuple[str, float, int, str | None]] = []

    def run_site(site: str) -> tuple[str, float, list, str | None]:
        site, dt, res, err = _run_site_worker(site=site, query=args.query, no_delay=bool(args.no_delay))
        logger.info(
            "site=%s dt=%0.2fs %s",
            site,
            dt,
            (f"products={len(res)}" if not err else f"FAILED error={err}"),
        )
        return (site, dt, res, err)

    if args.parallel and len(sites) > 1:
        playwright_sites = {"otobalaban", "adaoto", "martas", "omurotomotiv", "omuroto", "dega"}
        pw_list = [s for s in sites if (s or "").strip().lower() in playwright_sites]
        http_list = [s for s in sites if s not in pw_list]

        max_workers = int(args.max_workers or 0)
        if max_workers <= 0:
            max_workers = min(8, len(http_list) + len(pw_list))

        pw_workers = int(args.playwright_workers or 0)
        if pw_workers <= 0:
            pw_workers = max(1, len(pw_list))
        pw_workers = min(pw_workers, max(1, len(pw_list)))

        http_workers = max_workers
        if http_list:
            http_workers = min(http_workers, max(1, len(http_list)))
        else:
            http_workers = 1

        futures: dict = {}
        # HTTP-only sites can share a process safely; Playwright/asyncio sites must be isolated
        # to avoid 'Event loop is closed' and similar cross-thread event loop issues.
        with ThreadPoolExecutor(max_workers=http_workers) as ex_http, ProcessPoolExecutor(
            max_workers=pw_workers
        ) as ex_pw:
            for site in http_list:
                futures[ex_http.submit(run_site, site)] = site
            for site in pw_list:
                futures[ex_pw.submit(_run_site_worker, site, args.query, bool(args.no_delay))] = site

            for fut in as_completed(futures):
                try:
                    site, dt, results, err = fut.result()
                except Exception:
                    site = futures.get(fut) or "<unknown>"
                    logger.exception("Site '%s' failed; continuing", site)
                    continue

                if err:
                    logger.error("Site '%s' failed (%0.1fs): %s", site, dt, err)
                products.extend(results)
                timing_rows.append((site, dt, len(results), err))
    else:
        for site in sites:
            site, dt, results, err = run_site(site)
            if err:
                logger.exception("Site '%s' failed; continuing", site)
                timing_rows.append((site, dt, 0, err))
                continue
            products.extend(results)
            timing_rows.append((site, dt, len(results), None))

    if args.timing:
        total_dt = time.monotonic() - total_t0
        try:
            logger.info("=== Timing summary ===")
            for site, dt, cnt, err in sorted(timing_rows, key=lambda x: x[1], reverse=True):
                if err:
                    logger.info("%s: %0.1fs (FAILED) %s", site, dt, err)
                else:
                    logger.info("%s: %0.1fs products=%d", site, dt, cnt)
            logger.info("TOTAL wall time: %0.1fs sites=%d products=%d", total_dt, len(sites), len(products))
        except Exception:
            pass

    payload = json.dumps([
        _normalize_product_dict(p.model_dump() if hasattr(p, "model_dump") else p) for p in products
    ], ensure_ascii=False, indent=2, default=str)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(payload)

        try:
            status_rows = []
            for site, dt, cnt, err in sorted(timing_rows, key=lambda x: str(x[0])):
                status_rows.append(
                    {
                        "site": site,
                        "dt_seconds": round(float(dt), 3),
                        "products": int(cnt),
                        "error": err,
                    }
                )
            base, _ext = os.path.splitext(str(args.output))
            status_path = f"{base}.sites.json"
            with open(status_path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(status_rows, ensure_ascii=False, indent=2, default=str))
            logger.info("Wrote per-site status JSON: %s", status_path)
        except Exception:
            pass
    else:
        print(payload)


if __name__ == "__main__":
    main()
