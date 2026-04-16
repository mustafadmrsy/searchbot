from __future__ import annotations

import multiprocessing
import os
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

from searchbot.cli import _run_site_worker
from searchbot.core.http import HttpClient
from searchbot.providers.registry import PROVIDERS
from searchbot.providers.aksay.provider import AkSayProvider


def _expand_sites(raw_sites: list[str]) -> list[str]:
    expanded: list[str] = []
    for s in raw_sites:
        key = (s or "").strip()
        if not key:
            continue
        if key.lower() == "all":
            expanded = [
                "aksay",
                "omuroto",
                "otobalaban",
                "martas",
                "onlineparca",
                "hasimbalaban",
                "npeko",
                "otoismail",
                "dinamikoto",
                "dega",
            ]
            break
        expanded.append(key)

    seen: set[str] = set()
    out: list[str] = []
    for s in expanded:
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


class SearchRequest(BaseModel):
    query: str
    sites: list[str] = ["all"]
    page_size: int = 50
    playwright_workers: int = 0
    max_workers: int = 0


@dataclass
class SiteStatus:
    site: str
    state: str = "pending"  # pending|running|done|error
    dt_seconds: float | None = None
    products: int = 0
    error: str | None = None


@dataclass
class Job:
    job_id: str
    query: str
    sites: list[str]
    page_size: int
    created_ts: float = field(default_factory=lambda: time.time())
    done: bool = False
    cancelled: bool = False
    first_page_ready: bool = False
    results: list[dict[str, Any]] = field(default_factory=list)
    seen: set[tuple[str, str, str, str, str]] = field(default_factory=set)
    sites_status: dict[str, SiteStatus] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_JOBS: dict[str, Job] = {}
_JOBS_LOCK = threading.Lock()


def _norm_key(site: str, item: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(site or ""),
        str(item.get("oem_code") or "").strip(),
        str(item.get("stock_code") or "").strip(),
        str(item.get("brand") or "").strip(),
        str(item.get("product_name") or "").strip(),
    )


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
    try:
        if out.get("stock") is not None:
            out["stock"] = int(out["stock"])
    except Exception:
        pass
    return out


def _append_results(job: Job, site: str, results: list[dict[str, Any]]) -> int:
    if not results:
        return 0
    added = 0
    with job.lock:
        if job.cancelled:
            return 0
        for it in results:
            if not isinstance(it, dict):
                continue
            it2 = _normalize_product_dict(it)
            key = _norm_key(site, it)
            if key in job.seen:
                continue
            job.seen.add(key)
            job.results.append(it2)
            added += 1
        if not job.first_page_ready and len(job.results) >= int(job.page_size or 50):
            job.first_page_ready = True
    return added


def _run_job(job: Job, playwright_workers: int, max_workers: int) -> None:
    playwright_sites = {"otobalaban", "adaoto", "martas", "omurotomotiv", "omuroto", "dega"}
    pw_list = [s for s in job.sites if (s or "").strip().lower() in playwright_sites]
    http_list = [s for s in job.sites if s not in pw_list]

    if max_workers <= 0:
        max_workers = min(8, len(http_list) + len(pw_list))

    if playwright_workers <= 0:
        playwright_workers = max(1, len(pw_list))
    playwright_workers = min(playwright_workers, max(1, len(pw_list))) if pw_list else 1

    http_workers = max_workers
    if http_list:
        http_workers = min(http_workers, max(1, len(http_list)))
    else:
        http_workers = 1

    futures: dict[Any, str] = {}

    def _mark(site: str, **kwargs: Any) -> None:
        with job.lock:
            st = job.sites_status.get(site)
            if st is None:
                st = SiteStatus(site=site)
                job.sites_status[site] = st
            for k, v in kwargs.items():
                if hasattr(st, k):
                    setattr(st, k, v)

    for s in job.sites:
        _mark(s, state="pending", dt_seconds=None, products=0, error=None)

    def _is_cancelled() -> bool:
        try:
            with job.lock:
                return bool(job.cancelled)
        except Exception:
            return True

    def _aksay_fast_then_full() -> tuple[str, float, list[dict], str | None]:
        # Phase 1: fetch only page-1 and emit immediately for fast TTFB.
        t0 = time.monotonic()
        http = HttpClient()
        try:
            p = AkSayProvider(http)
            # Mimic provider.search's first request to get page 1 fast.
            page_url = p._page_url(job.query)
            url = f"{page_url}?radio=2"
            headers = p._default_headers()
            cookies = p._cookie_header()
            if cookies:
                headers["Cookie"] = cookies
            resp = http.get(url, headers=headers)
            if getattr(resp, "status_code", 0) >= 400:
                raise RuntimeError(f"Ak-Say page fetch failed: {getattr(resp, 'status_code', 0)}")
            first_page = p._parse_products(getattr(resp, "text", "") or "")
            first_dicts: list[dict] = []
            for x in first_page:
                try:
                    first_dicts.append(x.model_dump())
                except Exception:
                    pass
            if first_dicts:
                _append_results(job, "aksay", first_dicts)
                _mark("aksay", products=len(first_dicts))

            # Phase 2: run full provider search (includes pagination) and append only new ones.
            site, dt, full, err = _run_site_worker("aksay", job.query, True)
            if err:
                return (site, dt, [], err)
            _append_results(job, "aksay", full)
            return (site, dt, full, None)
        finally:
            try:
                http.close()
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=http_workers) as ex_http, ThreadPoolExecutor(
        max_workers=playwright_workers
    ) as ex_pw:
        if _is_cancelled():
            with job.lock:
                job.done = True
            return
        for site in http_list:
            _mark(site, state="running")
            if (site or "").strip().lower() == "aksay":
                futures[ex_http.submit(_aksay_fast_then_full)] = site
            else:
                futures[ex_http.submit(_run_site_worker, site, job.query, True)] = site
        for site in pw_list:
            _mark(site, state="running")
            futures[ex_pw.submit(_run_site_worker, site, job.query, True)] = site

        for fut in as_completed(futures):
            if _is_cancelled():
                break
            site = futures.get(fut) or "<unknown>"
            try:
                site2, dt, results, err = fut.result()
            except Exception as exc:
                _mark(site, state="error", dt_seconds=0.0, products=0, error=str(exc))
                continue

            if _is_cancelled():
                break

            if err:
                _mark(site2, state="error", dt_seconds=float(dt), products=0, error=str(err))
                continue

            added = _append_results(job, site2, results)
            # Report provider product count (not global) for debugging.
            _mark(site2, state="done", dt_seconds=float(dt), products=int(len(results)), error=None)

    with job.lock:
        job.done = True


app = FastAPI(title="SearchBot Web")


def _find_frontend_dir() -> Path | None:
    env_dir = (os.environ.get("SEARCHBOT_WEB_FRONTEND_DIR") or "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        if p.is_dir():
            return p

    # Repo layout: src/searchbot/web_app.py -> repo_root/adaotouı
    here = Path(__file__).resolve()
    for base in [here.parent, here.parent.parent, here.parent.parent.parent, here.parent.parent.parent.parent]:
        cand = (base / "adaotouı").resolve()
        if cand.is_dir():
            return cand
    return None


_FRONTEND_DIR = _find_frontend_dir()

# The extracted frontend build in ./adaotouı may not include assets/ and media/ folders.
# To avoid losing icons/fonts, optionally fetch missing static assets from the original site.
_UI_REMOTE_ORIGIN = (os.environ.get("SEARCHBOT_UI_REMOTE_ORIGIN") or "https://bayi.adaoto.com.tr/web").rstrip("/")
_UI_REMOTE_ENABLED = (os.environ.get("SEARCHBOT_UI_REMOTE_ENABLED") or "1").strip().lower() not in {"0", "false", "no", "off"}
_UI_REMOTE_SSL_VERIFY = (os.environ.get("SEARCHBOT_UI_REMOTE_SSL_VERIFY") or "0").strip().lower() not in {"0", "false", "no", "off"}
_UI_REMOTE_CACHE: dict[str, bytes] = {}
_UI_REMOTE_CACHE_LOCK = threading.Lock()
_UI_REMOTE_CLIENT = httpx.Client(verify=_UI_REMOTE_SSL_VERIFY, follow_redirects=True, timeout=15.0)



@app.get("/ui/panel-shell", response_class=HTMLResponse)
def ui_panel_shell() -> str:
    # Design-only static panel shell (no Angular/auth). Uses existing /ui asset serving.
    styles_href = "/ui/styles.css"
    try:
        if _FRONTEND_DIR is not None:
            matches = sorted(_FRONTEND_DIR.glob("styles-*.css"))
            if matches:
                styles_href = f"/ui/{matches[0].name}"
    except Exception:
        pass

    html = """<!doctype html>
<html lang=\"tr\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <base href=\"/ui/\">
  <title>Panel Shell</title>
  <link rel=\"stylesheet\" href=\"__STYLES_HREF__\">
  <style>
    html, body { height: 100%; }
    body { margin: 0; background: #fff; }
    .shell-root { height: 100%; display: flex; flex-direction: column; }
    .shell-fill { flex: 1; min-height: 0; background: #fff; }
    a { pointer-events: none; }

    .shell-results { height: 100%; min-height: 0; display: flex; flex-direction: column; }
    .results-toolbar { display:flex; justify-content: space-between; align-items:center; padding: 6px 8px; background: #e5e5e5; border-bottom: 1px solid #bcbcbc; }
    .results-left { display:flex; align-items:center; gap: 8px; min-width: 0; }
    .results-right { display:flex; align-items:center; gap: 6px; }
    .job-state { font-size: 12px; color: #333; }
    .pager-btn { font-size: 12px; padding: 2px 8px; border: 1px solid #8b8b8b; background: #f6f6f6; cursor: pointer; }
    .pager-btn:disabled { opacity: 0.6; cursor: default; }
    .page-label { display:inline-block; min-width: 24px; text-align:center; font-size: 12px; }

    .site-tabs { display:flex; align-items:center; gap: 6px; flex-wrap: wrap; }
    .site-tab { font-size: 12px; padding: 2px 10px; border: 1px solid #8b8b8b; background: linear-gradient(#ffffff, #eaeaea); cursor: pointer; user-select:none; border-radius: 3px; }
    .site-tab:hover { background: linear-gradient(#ffffff, #e0e0e0); }
    .site-tab.active { background: linear-gradient(#eaf2ff, #cfe0ff); border-color: #5d86cf; }

    .th-wrap { display:flex; align-items:center; gap: 6px; min-width: 0; }
    .th-ico { width: 12px; height: 12px; flex: 0 0 12px; opacity: 0.85; }
    .th-txt { min-width: 0; overflow: hidden; text-overflow: ellipsis; }

    .row-detail td { background: #f8f8f8; border-top: 1px solid #d8d8d8; }
    .detail-box { padding: 8px 10px; font-size: 12px; color: #222; }
    .detail-box .wh { display:inline-block; margin-right: 12px; white-space: nowrap; }

    .results-table-wrap { flex: 1; min-height: 0; overflow: auto; background: #fff; }
    table.results-table { width: 100%; border-collapse: collapse; font-size: 12px; table-layout: fixed; }
    .results-table thead th { position: sticky; top: 0; z-index: 2; background: linear-gradient(#f4f4f4, #d9d9d9); border-bottom: 1px solid #a9a9a9; border-right: 1px solid #c0c0c0; padding: 4px 6px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .results-table tbody td { border-bottom: 1px solid #e1e1e1; border-right: 1px solid #ededed; padding: 2px 6px; vertical-align: middle; overflow: hidden; text-overflow: ellipsis; height: 22px; }
    .results-table tbody tr:nth-child(even) td { background: #fafafa; }
    .results-table td.name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .results-table td.code, .results-table td.ref { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 600; color: #1f1f1f; font-family: Consolas, "Courier New", monospace; }
    .results-table td.code, .results-table td.ref { user-select: text; }
    .results-table td.site { white-space: nowrap; color: #555; }
    .results-table td.num, .results-table th.num { text-align: right; white-space: nowrap; }
    .results-table td.wh, .results-table th.wh { text-align: center; width: 52px; }
    .results-table .ok { display:inline-block; min-width: 18px; padding: 1px 4px; border-radius: 3px; background: #2e8b57; color: #fff; font-weight: 700; }
    .results-table .no { display:inline-block; width: 18px; color: #c40000; font-weight: 700; }

    .options-tabs-wrapper { display:flex; justify-content:flex-end; align-items:center; gap: 6px; padding: 6px 8px; background: #f1f1f1; border-bottom: 1px solid #bcbcbc; }
    .options-tabs-wrapper .campaingButton { height: 22px; border: 0; color: #fff; font-size: 12px; cursor: pointer; padding: 0 10px; border-radius: 2px; }
    .options-tabs-wrapper .stockOptionsBtn { height: 22px; display:flex; align-items:center; gap: 6px; padding: 0 8px; font-size: 12px; border-radius: 2px; cursor: pointer; user-select:none; }
    .options-tabs-wrapper .stockOptionsBtn input { margin: 0; }
    .options-tabs-wrapper .changeViewButton { height: 22px; display:flex; align-items:center; gap: 6px; padding: 0 10px; font-size: 12px; border: 1px solid #5c5a5a; background: #e0e0e0; color: #5c5a5a; border-radius: 2px; user-select:none; }

    .site-status { font-size: 11px; color: #444; max-width: 70vw; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .site-status b { color: #000; }
    .site-status .err { color: #b00000; }

    /* --- Compact header like original desktop panel --- */
    .navbar00 { background: linear-gradient(#ece9d8, #c4c1b4); border-bottom: 1px solid #999; }
    .header-split { display:flex; align-items: stretch; gap: 6px; padding: 2px 6px; }
    .header-left { flex: 1 1 50%; min-width: 0; display:flex; flex-direction: column; gap: 2px; }
    .header-right { flex: 1 1 50%; min-width: 0; display:flex; }
    .navigation-bar { display: flex; align-items: center; gap: 6px; padding: 0; }
    .nav-left { display:flex; align-items:center; gap: 6px; min-width: 0; flex: 1; }
    .ad-banner {
      width: 100%;
      min-height: 76px;
      border: 1px solid #bdbdbd;
      background: linear-gradient(#ffffff, #efefef);
      display:flex;
      align-items:center;
      justify-content:space-between;
      padding: 0 10px;
      overflow: hidden;
      gap: 10px;
    }
    .ad-banner .t1 { font-weight: 800; color: #1f70d1; font-size: 14px; white-space: nowrap; }
    .ad-banner .t2 { font-weight: 700; color: #0c55a9; font-size: 13px; white-space: nowrap; }
    .ad-banner img { height: 30px; width: auto; object-fit: contain; display:block; }

    .nav-left .logo {
      display: inline-flex;
      align-items: center;
      justify-content: flex-start;
      height: 36px;
      padding: 0 6px 0 2px;
      flex: 0 0 auto;
      font-weight: 900;
      font-size: 22px;
      letter-spacing: -0.5px;
      font-style: italic;
      color: #111;
      user-select: none;
    }
    .navButtons { display: flex; align-items: center; gap: 4px; flex-wrap: nowrap; overflow: hidden; min-width: 0; }
    .navButtons a { display: inline-flex; text-decoration: none !important; }
    .navButtons button.btn {
      display: inline-flex;
      position: relative;
      flex-direction: column;
      justify-content: center;
      align-items: center;
      gap: 3px;
      width: 46px;
      height: 44px;
      padding: 3px 4px;
      border: 1px solid #999;
      border-top-color: #ddd;
      border-left-color: #ddd;
      border-radius: 0;
      background: #fff;
      background-image: none !important;
      color: #111;
      font-size: 11px;
      line-height: 1;
      box-shadow: none;
      white-space: nowrap;
      text-align: center;
      text-decoration: none !important;
    }
    .navButtons button.btn img.btnImg { width: 20px; height: 20px; object-fit: contain; }
    .navButtons button.btn span,
    .navButtons button.btn b { display: inline; }
    .buttonCount {
      position: absolute;
      right: 4px;
      top: 4px;
      margin-left: 0;
      min-width: 16px;
      height: 16px;
      padding: 0 4px;
      border-radius: 999px;
      background: #d33;
      color: #fff;
      font-size: 10px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }

    /* Filters row */
    .ddRow { background: linear-gradient(#e4e1d4, #c0bdb0); border: 1px solid #999; border-top-color: #ddd; padding: 3px 4px; }
    .brand-filter-container { display:flex; align-items:center; gap: 4px; }
    .filter-input-wrapper { display:flex; align-items:center; }
    .filter-input { height: 24px; font-size: 12px; }
    .filter-icon { height: 22px !important; width: auto; }
    .filter-box { display: inline-flex; align-items: stretch; }
    .filter-box .filter-input { margin-right: 0 !important; }
    .dropClear, .dropDown {
      height: 24px;
      width: 24px;
      object-fit: contain;
      margin-left: 0;
      flex: 0 0 auto;
    }
    .dropClear { margin-left: -1px; }
    .dropDown { margin-left: -1px; }
    .uretici-wrap { position: relative; }
    .treeNode {
      position: absolute;
      left: 3px;
      top: calc(100% + 2px);
      z-index: 60;
      display: none;
      width: 260px;
      max-width: 40vw;
    }
    .uretici-wrap:focus-within .treeNode { display: block; }
    .treeNode .fake-ant-tree {
      background: #fff;
      border: 1px solid #8f8f8f;
      box-shadow: 0 4px 10px rgba(0,0,0,.18);
      max-height: 220px;
      overflow: auto;
      padding: 4px 0;
    }
    .treeNode .fake-ant-tree .node {
      font-size: 12px;
      padding: 4px 10px;
      min-width: 35px;
      line-height: 1.2;
      white-space: nowrap;
      cursor: default;
    }
    .treeNode .fake-ant-tree .node:hover { background: #e9e9e9; }
    .wide-search { margin-top: 4px; display:flex; gap: 6px; }
    .wide-search input {
      width: 100%;
      height: 26px;
      border-radius: 999px;
      border: 1px solid #bdbdbd;
      padding: 0 12px;
      font-size: 12px;
      background: #fff;
    }

    /* Tabs row (classic top-rounded tabs like reference) */
    .tab-wrapper {
      display:flex;
      align-items:flex-end;
      padding: 3px 4px 0 4px;
      background: linear-gradient(#dedad2, #c0bdb0);
      border-bottom: 2px solid #888;
      gap: 2px;
      min-height: 26px;
      overflow: hidden;
    }
    .tab-wrapper .mobile-detail-tabs-wrapper { display: none !important; }
    .tab-wrapper .detail-tabs-wrapper { display:flex; align-items:center; gap: 2px; }
    .tab-wrapper .options-tabs-wrapper {
      margin-left: auto;
      display:flex;
      align-items:center;
      gap: 3px;
      min-width: 0;
      padding-bottom: 2px;
    }
    .tab-wrapper .tab {
      display:inline-flex;
      align-items:center;
      gap: 3px;
      padding: 2px 9px;
      font-size: 11px;
      color: #111;
      border: 1px solid #999;
      border-bottom: none;
      background: linear-gradient(#dddad0, #b8b5aa);
      border-radius: 4px 4px 0 0;
      white-space: nowrap;
      flex-shrink: 0;
      cursor: default;
      margin-bottom: -1px;
      height: 21px;
    }
    .tab-wrapper .tab b { color: #000; }
    .tab-wrapper .tab img { width: 14px; height: 14px; margin: 0; }
    .activeTab {
      background: #fff !important;
      border-color: #888 !important;
      color: #000088 !important;
      font-weight: bold !important;
      height: 23px;
      border-bottom: 1px solid #fff;
    }
    .activeTab b { color: #000088 !important; }

    .options-tabs-wrapper .campaingButton {
      height: 20px;
      border-radius: 0;
      border: 1px solid #777;
      color: #111;
      font-size: 11px;
      padding: 0 9px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      white-space: nowrap;
    }
    .options-tabs-wrapper .stockOptionsBtn {
      height: 20px;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 0 6px;
      border-radius: 0;
      font-size: 11px;
      white-space: nowrap;
    }
    .options-tabs-wrapper .stockOptionsBtn p {
      margin: 0;
      padding: 0;
      font-size: 11px;
      line-height: 1;
    }
    .options-tabs-wrapper .stockOptionsBtn input[type=radio] { margin: 0; }
    .options-tabs-wrapper .changeViewButton {
      height: 20px;
      position: relative;
      display: inline-flex;
      align-items: center;
      padding: 0 6px 0 20px;
      border: 1px solid #999;
      background: #e0e0e0;
      color: #5c5a5a;
      border-radius: 0;
      font-size: 11px;
      white-space: nowrap;
    }
    .options-tabs-wrapper .changeViewButton img { position: absolute; left: 6px; top: 3px; }
  </style>
</head>
<body>
  <div class=\"shell-root\">
    <section>
      <div class=\"header-split\">
        <div class=\"header-left\">
          <div class=\"navbar00\">
            <div class=\"navigation-bar\">
              <div class=\"nav-left\">
                <div class=\"logo\">ozcanoto</div>
                <div class=\"navButtons me-1\">
            <a href=\"/web/b2b/search\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton main-screen-background-lighter\"><img src=\"assets/icon/SearchMenuIcon.png\" alt=\"Arama\" class=\"btnImg\"> Arama </button></a>
            <a href=\"/web/b2b/cart\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/CartFullMenuIcon.png\" alt=\"Sepet\" class=\"btnImg\"> Sepet </button></a>
            <a class=\"hide-on-mobile\" href=\"/web/b2b/backorder\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/UndeliveredMenuIcon.png\" alt=\"Bakiye\" class=\"btnImg\"> Bakiye </button></a>
            <a href=\"/web/b2b/order\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/OrdersMenuIcon.png\" alt=\"Sipariş\" class=\"btnImg\"> Sipariş </button></a>
            <a class=\"hide-on-mobile\" href=\"/web/b2b/oem\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/OemPriceMenuIcon.png\" alt=\"OEM\" class=\"btnImg\"> OEM </button></a>
            <a href=\"/web/b2b/account\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/AccountingMenuIcon.png\" alt=\"Hesap\" class=\"btnImg\"> Hesap<span class=\"buttonCount\">2</span></button></a>
            <a><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/VPOSMenuIcon.png\" alt=\"Pos\" class=\"btnImg\"> POS </button></a>
            <a class=\"hide-on-mobile\" href=\"/web/b2b/catalog\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/CatalogsMenuIcon.png\" alt=\"Katalog\" class=\"btnImg\"> Katalog </button></a>
            <a class=\"hide-on-mobile\" href=\"/web/b2b/suggestion\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/MessagesIcon.png\" alt=\"Öneri\" class=\"btnImg\"> Öneri </button></a>
            <span class=\"hide-on-mobile\"><a><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/imgs/Maestro.png\" class=\"btnImg\"> Maestro </button></a></span>
            <a class=\"p-relative hide-on-mobile\"><button type=\"button\" class=\"btn btn-info main-screen-background marginButton\"><img src=\"assets/icon/PreferencesMenuIcon.png\" alt=\"Diğer\" class=\"btnImg\"> Diğer </button></a>
                </div>
              </div>
            </div>
          </div>

          <div class=\"ddRow\" tabindex=\"0\">
            <div class=\"brand-filter-container\">
              <img src=\"assets/icon/SearchBrand.png\" class=\"filter-icon\" style=\"margin-right:-3px;\" onerror=\"this.style.display='none'\">
              <div class=\"filter-input-wrapper uretici-wrap\">
                <div class=\"filter-box\">
                  <input type=\"text\" id=\"uretici\" autocomplete=\"off\" class=\"form-control filter-input\" style=\"margin-left:3px;margin-right:2px;border-radius:0!important;\" placeholder=\"Üretici yazınız...\">
                  <img src=\"assets/icon/SearchBarDropClear.png\" class=\"dropClear\" onerror=\"this.style.display='none'\">
                  <img src=\"assets/icon/SearchBarDropOpen.png\" class=\"dropDown\" onerror=\"this.style.display='none'\">
                </div>
                <div id=\"dropDown1\" class=\"treeNode\">
                  <div class=\"fake-ant-tree\">
                    <div class=\"node\">3M</div>
                    <div class=\"node\">ABA</div>
                    <div class=\"node\">ABA - Ağır Vasıta</div>
                    <div class=\"node\">ABORN</div>
                    <div class=\"node\">ABORN - Ağır Vasıta</div>
                    <div class=\"node\">ACHR</div>
                    <div class=\"node\">ACV</div>
                    <div class=\"node\">ADM</div>
                    <div class=\"node\">AE</div>
                    <div class=\"node\">AEM</div>
                    <div class=\"node\">AER DIESEL-AV</div>
                    <div class=\"node\">AHEN-AV</div>
                    <div class=\"node\">AIRMOTION-AV</div>
                    <div class=\"node\">AIRSTAR</div>
                    <div class=\"node\">AIRTEX</div>
                    <div class=\"node\">AISIN</div>
                    <div class=\"node\">AKD</div>
                    <div class=\"node\">AKK</div>
                    <div class=\"node\">AKKD</div>
                  </div>
                </div>
              </div>
              <div class=\"filter-input-wrapper\">
                <img src=\"assets/icon/SearchCar.png\" class=\"filter-icon\" style=\"margin-right:-3px;\" onerror=\"this.style.display='none'\">
                <div class=\"filter-box\">
                  <input type=\"text\" autocomplete=\"off\" class=\"form-control filter-input\" style=\"margin-right:2px;border-radius:0!important;\" placeholder=\"Araç yazınız...\">
                  <img src=\"assets/icon/SearchBarDropClear.png\" class=\"dropClear\" onerror=\"this.style.display='none'\">
                  <img src=\"assets/icon/SearchBarDropOpen.png\" class=\"dropDown\" onerror=\"this.style.display='none'\">
                </div>
              </div>
              <div class=\"filter-input-wrapper\">
                <img src=\"assets/icon/SearchParts.png\" class=\"filter-icon\" style=\"margin-right:-2px;\" onerror=\"this.style.display='none'\">
                <div class=\"filter-box\">
                  <input type=\"text\" id=\"q\" autocomplete=\"off\" class=\"form-control filter-input\" style=\"margin-right:2px;border-radius:0!important;\" placeholder=\"Parça yazınız...\">
                  <img src=\"assets/icon/SearchBarDropClear.png\" class=\"dropClear\" onerror=\"this.style.display='none'\">
                  <img src=\"assets/icon/SearchBarDropOpen.png\" class=\"dropDown\" onerror=\"this.style.display='none'\">
                </div>
              </div>
            </div>
            <div class=\"wide-search\">
              <input type=\"text\" autocomplete=\"off\" placeholder=\"Ara...\" />
            </div>
          </div>
        </div>

        <div class=\"header-right\">
          <div class=\"ad-banner\">
            <div>
              <div class=\"t1\">GEBA</div>
              <div class=\"t2\">DİNAMİK OTOMOTİV</div>
            </div>
            <img src=\"assets/imgs/background-main.jpg\" alt=\"ad\" onerror=\"this.style.display='none'\" />
          </div>
        </div>
      </div>

      <div class=\"tab-wrapper\" style=\"white-space:nowrap; overflow:hidden;\">
        <button class=\"tab search-result-btn activeTab\"><img src=\"assets/imgs/magnifier-right.png\"><b>Arama Sonucu</b></button>
        <div class=\"mobile-detail-tabs-wrapper\">
          <button class=\"tab\">Tablo Görünümü</button>
          <button class=\"tab\">Tüm Ürünler</button>
          <button class=\"tab\">Aldıklarım <span>(467)</span></button>
        </div>
        <div class=\"detail-tabs-wrapper\">
          <button class=\"tab\">Eşdeğer Ürünler</button>
          <button class=\"tab\">Oem</button>
          <button class=\"tab\">Araçlar</button>
          <button class=\"tab\">Stok Geçmişi</button>
          <button class=\"tab\">Aldıklarım <span>(467)</span></button>
        </div>
        <div class=\"options-tabs-wrapper d-none d-md-flex justify-content-end\">
          <button id="btnFirsat" class=\"campaingButton\" style=\"width:95px;background-color:rgba(137,185,57,.7);\"><span>Fırsat Depo</span></button>
          <button id="btnAcik" class=\"campaingButton\" style=\"width:95px;background-color:rgba(22,112,190,.7);\"><span>Açık Depo</span></button>
          <div class=\"stockOptionsBtn\" style=\"background-color:#e0e0e0;border:1px solid #5c5a5a;color:#5c5a5a;max-width:160px;min-width:120px;\"><p id="totalPoints" class=\"text-center\" style=\"margin:0;\">T. Puan: 0</p></div>
          <div class=\"changeViewButton\" style=\"float:right;margin-right:5px;\"><img alt=\"\" style=\"width:16px;position:absolute;left:5px;top:3px;\" src=\"assets/icon/table.ico\"><span>Tablo Görünümü</span></div>
          <label class=\"stockOptionsBtn\" style=\"background-color:#e0e0e0;border:1px solid #5c5a5a;color:#5c5a5a;\"><input id="radAll" type=\"radio\" name=\"stockMode\" checked style=\"float:left;\"><p style=\"margin:0 0 0 17px;padding:0;\">Tüm Ürünler</p></label>
          <label class=\"stockOptionsBtn\" style=\"color:#20730d;border:1px solid #20730d;background-color:rgba(74,187,29,.75);\"><input id="radInStock" type=\"radio\" name=\"stockMode\" style=\"float:left;\"><p style=\"margin-left:17px;padding:0;\">Stokta Olanlar</p></label>
        </div>
      </div>
    </section>

    <div class=\"shell-fill\">
      <div class=\"shell-results\">
        <div class=\"results-toolbar\">
          <div class=\"results-left\">
            <span id=\"jobState\" class=\"job-state\">Hazır</span>
            <span id=\"siteStatus\" class=\"site-status\"></span>
          </div>
          <div class=\"results-right\">
            <button id=\"prevPage\" class=\"pager-btn\" type=\"button\">Önceki</button>
            <span id=\"pageLabel\" class=\"page-label\">1</span>
            <button id=\"nextPage\" class=\"pager-btn\" type=\"button\">Sonraki</button>
          </div>
        </div>
        <div class=\"results-table-wrap\">
          <table class="results-table" cellspacing="0" cellpadding="0">
            <colgroup>
              <col style="width:110px">
              <col style="width:110px">
              <col style="width:110px">
              <col style="width:420px">
              <col style="width:70px">
              <col style="width:100px">
              <col style="width:110px">
              <col style="width:120px">
              <col style="width:120px">
              <col style="width:110px">
              <col style="width:90px">
              <col style="width:80px">
            </colgroup>
            <thead>
              <tr>
                <th colspan="12" style="padding:4px 6px;">
                  <div class="site-tabs">
                    <span class="site-tab active" data-site="">Tümü</span>
                    <span class="site-tab" data-site="aksay">aksay</span>
                    <span class="site-tab" data-site="martas">martas</span>
                    <span class="site-tab" data-site="omuroto">omuroto</span>
                    <span class="site-tab" data-site="onlineparca">onlineparca</span>
                    <span class="site-tab" data-site="otobalaban">otobalaban</span>
                  </div>
                </th>
              </tr>
              <tr>
                <th>
                  <div class="th-wrap">
                    <svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 7h16"/><path d="M4 12h10"/><path d="M4 17h16"/></svg>
                    <span class="th-txt">Stok Kodu</span>
                  </div>
                </th>
                <th>
                  <div class="th-wrap">
                    <svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 3h7v7"/><path d="M10 14L21 3"/><path d="M5 7v14h14"/></svg>
                    <span class="th-txt">Ref. No</span>
                  </div>
                </th>
                <th>
                  <div class="th-wrap">
                    <svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg>
                    <span class="th-txt">Marka</span>
                  </div>
                </th>
                <th>
                  <div class="th-wrap">
                    <svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/></svg>
                    <span class="th-txt">Ürün Adı</span>
                  </div>
                </th>
                <th>
                  <div class="th-wrap">
                    <svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12h18"/><path d="M12 3v18"/></svg>
                    <span class="th-txt">Br.</span>
                  </div>
                </th>
                <th>
                  <div class="th-wrap">
                    <svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 0 20"/><path d="M12 2a15.3 15.3 0 0 0 0 20"/></svg>
                    <span class="th-txt">Site</span>
                  </div>
                </th>
                <th class="num"><div class="th-wrap" style="justify-content:flex-end;"><svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 1v22"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7H15a3.5 3.5 0 0 1 0 7H6"/></svg><span class="th-txt">Liste Fiyatı</span></div></th>
                <th class="num"><div class="th-wrap" style="justify-content:flex-end;"><svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 3h18v4H3z"/><path d="M7 7v14"/><path d="M17 7v14"/><path d="M3 17h18"/></svg><span class="th-txt">KDV'siz</span></div></th>
                <th class="num"><div class="th-wrap" style="justify-content:flex-end;"><svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 1v22"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7H15a3.5 3.5 0 0 1 0 7H6"/></svg><span class="th-txt">KDV'li</span></div></th>
                <th class="num"><div class="th-wrap" style="justify-content:flex-end;"><svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg><span class="th-txt">Maliyet</span></div></th>
                <th class="num"><div class="th-wrap" style="justify-content:flex-end;"><svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M19 5L5 19"/><path d="M6.5 6.5h.01"/><path d="M17.5 17.5h.01"/></svg><span class="th-txt">İsk%</span></div></th>
                <th><div class="th-wrap"><svg class="th-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 1v22"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7H15a3.5 3.5 0 0 1 0 7H6"/></svg><span class="th-txt">Dvz</span></div></th>
              </tr>
            </thead>
            <tbody id="rows"></tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

  <script>
    (function() {
      const qEl = document.getElementById('q');
      const rowsEl = document.getElementById('rows');
      const jobStateEl = document.getElementById('jobState');
      const siteStatusEl = document.getElementById('siteStatus');
      const prevBtn = document.getElementById('prevPage');
      const nextBtn = document.getElementById('nextPage');
      const pageLabel = document.getElementById('pageLabel');
      const siteTabs = Array.from(document.querySelectorAll('.site-tab'));
      const btnFirsat = document.getElementById('btnFirsat');
      const btnAcik = document.getElementById('btnAcik');
      const radAll = document.getElementById('radAll');
      const radInStock = document.getElementById('radInStock');
      const totalPointsEl = document.getElementById('totalPoints');

      let jobId = null;
      let pollTimer = null;
      let page = 1;
      const pageSize = 50;
      let selectedSite = '';
      let warehouseFilter = '';
      let inStockOnly = false;
      const openDetailKeys = new Set();

      const detailKeyOf = (it) => {
        return String(it.site || '') + '|' + String(it.stock_code || '') + '|' + String(it.oem_code || '') + '|' + String(it.product_name || '');
      };

      const renderDetailRow = (afterTr, it, key) => {
        if (!afterTr || !afterTr.parentElement) return;
        const ws = Array.isArray(it.warehouse_stock) ? it.warehouse_stock : [];
        const parts = [];
        for (const x of ws) {
          if (!x) continue;
          const wname = String(x.warehouse || '').trim();
          const st = (x.stock !== undefined && x.stock !== null) ? String(x.stock) : '';
          if (!wname) continue;
          parts.push('<span class="wh"><b>' + wname + '</b>: ' + st + '</span>');
        }
        const html = parts.length ? parts.join('') : '<span>Depo bilgisi yok</span>';

        const dtr = document.createElement('tr');
        dtr.className = 'row-detail';
        dtr.setAttribute('data-parent', key);
        const dtd = document.createElement('td');
        dtd.colSpan = 12;
        const box = document.createElement('div');
        box.className = 'detail-box';
        box.innerHTML = html;
        dtd.appendChild(box);
        dtr.appendChild(dtd);

        afterTr.insertAdjacentElement('afterend', dtr);
      };

      const fmt = (v) => {
        if (v === null || v === undefined) return '';
        if (typeof v === 'number') return String(v);
        return String(v);
      };

      const fmtPrice = (v) => {
        if (v === null || v === undefined || v === '') return '';
        const s = String(v);
        return s;
      };

      const setState = (text) => {
        if (jobStateEl) jobStateEl.textContent = text;
      };

      const renderRows = (items) => {
        const frag = document.createDocumentFragment();
        const openKeysToRestore = new Set(openDetailKeys);
        const restoreQueue = [];
        for (const it of (items || [])) {
          const tr = document.createElement('tr');
          const td = (txt, cls) => {
            const el = document.createElement('td');
            if (cls) el.className = cls;
            el.textContent = txt;
            return el;
          };

          const tdHtml = (html, cls) => {
            const el = document.createElement('td');
            if (cls) el.className = cls;
            el.innerHTML = html;
            return el;
          };

          const copyToClipboard = async (text) => {
            const t = (text || '').toString();
            if (!t) return;
            try {
              await navigator.clipboard.writeText(t);
              if (jobStateEl) jobStateEl.textContent = `Kopyalandı: ${t}`;
              setTimeout(() => { try { if (jobStateEl && jobId) {} } catch(e){} }, 300);
            } catch (e) {}
          };

          const stockTd = td(fmt(it.stock_code || ''), 'code');
          stockTd.style.cursor = 'copy';
          stockTd.title = 'Tıkla kopyala';
          stockTd.addEventListener('click', (ev) => { ev.stopPropagation(); copyToClipboard(it.stock_code || ''); });
          tr.appendChild(stockTd);

          const refTd = td(fmt(it.oem_code || ''), 'ref');
          refTd.style.cursor = 'copy';
          refTd.title = 'Tıkla kopyala';
          refTd.addEventListener('click', (ev) => { ev.stopPropagation(); copyToClipboard(it.oem_code || ''); });
          tr.appendChild(refTd);
          tr.appendChild(td(fmt(it.brand || ''), ''));
          tr.appendChild(td(fmt(it.product_name || ''), 'name'));
          tr.appendChild(td(fmt(it.unit || ''), ''));
          tr.appendChild(td(fmt(it.site || ''), 'site'));

          const pList = (it.list_price !== undefined && it.list_price !== null) ? it.list_price : '';
          const pNoVat = (it.net_price_without_vat !== undefined && it.net_price_without_vat !== null && String(it.net_price_without_vat) !== '')
            ? it.net_price_without_vat
            : (it.price !== undefined && it.price !== null ? it.price : '');
          const pWithVat = (it.net_price_with_vat !== undefined && it.net_price_with_vat !== null && String(it.net_price_with_vat) !== '')
            ? it.net_price_with_vat
            : ((it.vat_included_price !== undefined && it.vat_included_price !== null) ? it.vat_included_price : '');
          const pCost = (it.cost !== undefined && it.cost !== null) ? it.cost : '';
          const pDisc = (it.discount_rate !== undefined && it.discount_rate !== null) ? it.discount_rate : '';
          const pCur = (it.currency !== undefined && it.currency !== null) ? it.currency : '';

          tr.appendChild(td(fmtPrice(pList), 'num'));
          // AkSay sometimes provides multi-currency equivalents; render as multi-line if present.
          let noVatCell = '';
          const fx = it.fx_prices;
          if (fx && typeof fx === 'object') {
            const lines = [];
            lines.push(`<div>${fmtPrice(pNoVat)}</div>`);
            if (fx.EUR !== undefined && fx.EUR !== null && String(fx.EUR) !== '') lines.push(`<div style="font-size:11px;color:#666;">${fmtPrice(fx.EUR)} EUR</div>`);
            if (fx.USD !== undefined && fx.USD !== null && String(fx.USD) !== '') lines.push(`<div style="font-size:11px;color:#666;">${fmtPrice(fx.USD)} USD</div>`);
            noVatCell = lines.join('');
          }
          if (noVatCell) {
            tr.appendChild(tdHtml(noVatCell, 'num'));
          } else {
            tr.appendChild(td(fmtPrice(pNoVat), 'num'));
          }
          tr.appendChild(td(fmtPrice(pWithVat), 'num'));
          tr.appendChild(td(fmtPrice(pCost), 'num'));
          tr.appendChild(td(fmt(pDisc), 'num'));
          tr.appendChild(td(fmt(pCur), ''));

          const key = detailKeyOf(it);
          tr.dataset.key = key;
          tr.style.cursor = 'pointer';
          tr.addEventListener('click', () => {
            if (!rowsEl) return;
            const existing = rowsEl.querySelector('tr.row-detail[data-parent="' + CSS.escape(key) + '"]');
            if (existing) {
              existing.remove();
              openDetailKeys.delete(key);
              return;
            }
            openDetailKeys.add(key);
            renderDetailRow(tr, it, key);
          });
          frag.appendChild(tr);

          if (openKeysToRestore.has(key)) {
            restoreQueue.push({ tr, it, key });
          }
        }
        rowsEl.innerHTML = '';
        rowsEl.appendChild(frag);

        // Restore open detail rows after re-render (polling / pagination / filtering).
        for (const x of restoreQueue) {
          const stillOpen = openDetailKeys.has(x.key);
          if (!stillOpen) continue;
          const exists = rowsEl.querySelector('tr.row-detail[data-parent="' + CSS.escape(x.key) + '"]');
          if (exists) continue;
          renderDetailRow(x.tr, x.it, x.key);
        }
      };

      const fetchResults = async () => {
        if (!jobId) return;
        const siteQ = selectedSite ? `&site=${encodeURIComponent(selectedSite)}` : '';
        const stockQ = inStockOnly ? `&in_stock=1` : '';
        const whQ = warehouseFilter ? `&warehouse=${encodeURIComponent(warehouseFilter)}` : '';
        const url = `/api/jobs/${jobId}/results?page=${page}&page_size=${pageSize}${siteQ}${stockQ}${whQ}`;
        const r = await fetch(url, { method: 'GET' });
        if (!r.ok) return;
        const data = await r.json();
        renderRows(data.items || []);
        if (nextBtn) nextBtn.disabled = !data.has_more;
        if (prevBtn) prevBtn.disabled = page <= 1;
      };

      const fetchStatus = async () => {
        if (!jobId) return;
        const r = await fetch(`/api/jobs/${jobId}/status`, { method: 'GET' });
        if (!r.ok) return;
        const st = await r.json();
        const total = Number(st.total_results || 0);
        if (totalPointsEl) totalPointsEl.textContent = `T. Puan: ${total.toLocaleString('tr-TR')}`;
        if (st.done) {
          setState(`Tamamlandı (${total})`);
        } else {
          setState(`Yükleniyor... (${total})`);
        }

        if (siteStatusEl) {
          const ss = Array.isArray(st.sites_status) ? st.sites_status : [];
          const parts = [];
          for (const x of ss) {
            if (!x || !x.site) continue;
            const state = x.state || '';
            const err = x.error || '';
            if (err) {
              parts.push(`<b>${String(x.site)}</b>: <span class="err">${String(err).slice(0, 60)}</span>`);
            } else {
              parts.push(`<b>${String(x.site)}</b>: ${String(state)}`);
            }
          }
          siteStatusEl.innerHTML = parts.join(' | ');
        }
      };

      const startSearch = async () => {
        const q = (qEl && qEl.value) ? qEl.value.trim() : '';
        if (!q) return;
        const prevJobId = jobId;
        if (pollTimer) {
          clearInterval(pollTimer);
          pollTimer = null;
        }
        if (prevJobId) {
          try {
            await fetch(`/api/jobs/${prevJobId}/cancel`, { method: 'POST' });
          } catch (e) {}
        }
        jobId = null;
        page = 1;
        selectedSite = '';
        warehouseFilter = '';
        inStockOnly = false;
        openDetailKeys.clear();
        try {
          for (const el of (siteTabs || [])) {
            el.classList.toggle('active', (el.getAttribute('data-site') || '') === '');
          }
        } catch (e) {}
        if (pageLabel) pageLabel.textContent = String(page);
        rowsEl.innerHTML = '';
        setState('Başlatılıyor...');

        const r = await fetch('/api/search', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ query: q, sites: ['all'], page_size: pageSize })
        });
        if (!r.ok) {
          setState('Hata');
          return;
        }
        const data = await r.json();
        jobId = data.job_id;
        setState('Yükleniyor... (0)');

        await fetchResults();
        await fetchStatus();
        pollTimer = setInterval(async () => {
          try {
            await fetchResults();
            await fetchStatus();
          } catch (e) {}
        }, 700);
      };

      if (qEl) {
        qEl.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            startSearch();
          }
        });
      }

      if (prevBtn) {
        prevBtn.addEventListener('click', async () => {
          if (page <= 1) return;
          page -= 1;
          if (pageLabel) pageLabel.textContent = String(page);
          await fetchResults();
        });
      }

      if (nextBtn) {
        nextBtn.addEventListener('click', async () => {
          page += 1;
          if (pageLabel) pageLabel.textContent = String(page);
          await fetchResults();
        });
      }

      for (const el of (siteTabs || [])) {
        el.addEventListener('click', async () => {
          selectedSite = (el.getAttribute('data-site') || '').trim();
          page = 1;
          openDetailKeys.clear();
          if (pageLabel) pageLabel.textContent = String(page);
          try {
            for (const x of (siteTabs || [])) {
              x.classList.toggle('active', x === el);
            }
          } catch (e) {}
          await fetchResults();
        });
      }

      const applyFilters = async () => {
        page = 1;
        openDetailKeys.clear();
        if (pageLabel) pageLabel.textContent = String(page);
        await fetchResults();
      };

      if (btnFirsat) {
        btnFirsat.addEventListener('click', async () => {
          warehouseFilter = (warehouseFilter === 'firsat') ? '' : 'firsat';
          await applyFilters();
        });
      }
      if (btnAcik) {
        btnAcik.addEventListener('click', async () => {
          warehouseFilter = (warehouseFilter === 'acik') ? '' : 'acik';
          await applyFilters();
        });
      }
      if (radAll) {
        radAll.addEventListener('change', async () => {
          if (!radAll.checked) return;
          inStockOnly = false;
          await applyFilters();
        });
      }
      if (radInStock) {
        radInStock.addEventListener('change', async () => {
          if (!radInStock.checked) return;
          inStockOnly = true;
          await applyFilters();
        });
      }
    })();
  </script>
</body>
</html>"""

    return html.replace("__STYLES_HREF__", styles_href)


@app.get("/")
def index() -> RedirectResponse:
    return RedirectResponse(url="/ui/", status_code=307)


@app.get("/ui")
def ui_noslash() -> RedirectResponse:
    return RedirectResponse(url="/ui/", status_code=307)


@app.get("/ui/", response_class=HTMLResponse)
def ui_index() -> str:
    return RedirectResponse(url="/ui/panel-shell", status_code=307)


@app.get("/ui/{path:path}")
def ui_files(path: str) -> Response:
    if _FRONTEND_DIR is None:
        raise HTTPException(status_code=500, detail="frontend assets directory not found")

    req_path = (path or "").lstrip("/")
    if not req_path:
        return RedirectResponse(url="/ui/", status_code=307)

    # Security: ensure path stays within the frontend directory.
    file_path = (_FRONTEND_DIR / req_path).resolve()
    if _FRONTEND_DIR not in file_path.parents and file_path != _FRONTEND_DIR:
        raise HTTPException(status_code=404, detail="Not Found")

    if file_path.is_file():
        try:
            data = file_path.read_bytes()
        except Exception:
            raise HTTPException(status_code=404, detail="Not Found")

        ext = file_path.suffix.lower()
        if ext == ".js":
            mt = "application/javascript"
        elif ext == ".css":
            mt = "text/css"
        elif ext == ".json":
            mt = "application/json"
        elif ext == ".svg":
            mt = "image/svg+xml"
        elif ext == ".png":
            mt = "image/png"
        elif ext in {".jpg", ".jpeg"}:
            mt = "image/jpeg"
        elif ext == ".webp":
            mt = "image/webp"
        elif ext == ".ico":
            mt = "image/x-icon"
        else:
            mt = "application/octet-stream"
        return Response(content=data, media_type=mt)

    # Minimal remote fallback ONLY for static assets (icons/fonts/images).
    # This keeps panel-shell clean while preventing missing icons when the extracted build
    # doesn't include assets/ or media/ folders.
    req_path_l = req_path.lower()
    ext_missing = Path(req_path).suffix.lower()
    is_font = ext_missing in {".ttf", ".otf", ".woff", ".woff2"}
    if _UI_REMOTE_ENABLED and (req_path_l.startswith(("assets/", "media/")) or is_font):
        remote_url = f"{_UI_REMOTE_ORIGIN}/{req_path}"
        with _UI_REMOTE_CACHE_LOCK:
            cached = _UI_REMOTE_CACHE.get(remote_url)
        if cached is None:
            try:
                resp = _UI_REMOTE_CLIENT.get(remote_url)
                if resp.status_code < 400:
                    cached = bytes(resp.content)
                    with _UI_REMOTE_CACHE_LOCK:
                        if len(_UI_REMOTE_CACHE) < 256:
                            _UI_REMOTE_CACHE[remote_url] = cached
            except Exception:
                cached = None

        if cached is not None:
            ext = Path(req_path).suffix.lower()
            if ext == ".js":
                mt = "application/javascript"
            elif ext == ".css":
                mt = "text/css"
            elif ext == ".json":
                mt = "application/json"
            elif ext == ".svg":
                mt = "image/svg+xml"
            elif ext == ".png":
                mt = "image/png"
            elif ext in {".jpg", ".jpeg"}:
                mt = "image/jpeg"
            elif ext == ".webp":
                mt = "image/webp"
            elif ext == ".ico":
                mt = "image/x-icon"
            elif ext == ".ttf":
                mt = "font/ttf"
            elif ext == ".otf":
                mt = "font/otf"
            elif ext == ".woff":
                mt = "font/woff"
            elif ext == ".woff2":
                mt = "font/woff2"
            else:
                mt = "application/octet-stream"
            return Response(content=cached, media_type=mt)

    # UI-only: for client-side paths without an extension, redirect to the panel shell.
    if "." not in req_path and not req_path.lower().startswith(("assets/", "media/")):
        return RedirectResponse(url="/ui/panel-shell", status_code=307)

    raise HTTPException(status_code=404, detail="Not Found")


@app.post("/api/search")
def api_search(req: SearchRequest) -> dict[str, Any]:
    query = (req.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query is required")

    sites = _expand_sites(req.sites or ["all"])
    if not sites:
        raise HTTPException(status_code=400, detail="sites is empty")

    job_id = uuid.uuid4().hex
    job = Job(job_id=job_id, query=query, sites=sites, page_size=max(1, int(req.page_size or 50)))

    with _JOBS_LOCK:
        _JOBS[job_id] = job

    t = threading.Thread(
        target=_run_job,
        args=(job, int(req.playwright_workers or 0), int(req.max_workers or 0)),
        daemon=True,
    )
    t.start()

    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}/status")
def api_status(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")

    with job.lock:
        sites_status = [
            {
                "site": st.site,
                "state": st.state,
                "dt_seconds": st.dt_seconds,
                "products": st.products,
                "error": st.error,
            }
            for st in job.sites_status.values()
        ]
        return {
            "job_id": job.job_id,
            "query": job.query,
            "sites": job.sites,
            "done": bool(job.done),
            "cancelled": bool(job.cancelled),
            "first_page_ready": bool(job.first_page_ready),
            "total_results": int(len(job.results)),
            "sites_status": sites_status,
        }


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    with job.lock:
        job.cancelled = True
        job.done = True
    return {"job_id": job_id, "cancelled": True}


@app.get("/api/jobs/{job_id}/results")
def api_results(
    job_id: str,
    page: int = 1,
    page_size: int = 50,
    site: str | None = None,
    in_stock: int = 0,
    min_price: float | None = None,
    max_price: float | None = None,
    warehouse: str | None = None,
) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")

    if page <= 0:
        page = 1
    if page_size <= 0:
        page_size = 50
    page_size = max(1, min(200, int(page_size)))

    with job.lock:
        items_all = list(job.results)
        done = bool(job.done)

    def _tr_norm(s: str) -> str:
        repl = str.maketrans({"ı": "i", "ğ": "g", "ş": "s", "ç": "c", "ö": "o", "ü": "u"})
        return (s or "").strip().lower().translate(repl)

    site_f = _tr_norm(site or "")
    wh_f = _tr_norm(warehouse or "")
    filtered: list[dict[str, Any]] = []
    for it in items_all:
        if not isinstance(it, dict):
            continue
        if site_f and _tr_norm(str(it.get("site") or "")) != site_f:
            continue

        if in_stock:
            try:
                st = int(it.get("stock") or 0)
            except Exception:
                st = 0
            if st <= 0:
                ws = it.get("warehouse_stock")
                ok = False
                if isinstance(ws, list):
                    for x in ws:
                        if not isinstance(x, dict):
                            continue
                        try:
                            if int(x.get("stock") or 0) > 0:
                                ok = True
                                break
                        except Exception:
                            continue
                if not ok:
                    continue

        if min_price is not None or max_price is not None:
            pv = it.get("price")
            try:
                pf = float(pv) if pv is not None and str(pv) != "" else None
            except Exception:
                pf = None
            if pf is None:
                continue
            if min_price is not None and pf < float(min_price):
                continue
            if max_price is not None and pf > float(max_price):
                continue

        if wh_f:
            ws = it.get("warehouse_stock")
            found = False
            if isinstance(ws, list):
                for x in ws:
                    if not isinstance(x, dict):
                        continue
                    name = _tr_norm(str(x.get("warehouse") or ""))
                    if wh_f in name:
                        found = True
                        break
            if not found:
                continue

        filtered.append(it)

    def _sort_key(it: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(it.get("stock_code") or "").strip().lower(),
            str(it.get("oem_code") or "").strip().lower(),
            str(it.get("product_name") or "").strip().lower(),
            str(it.get("site") or "").strip().lower(),
        )

    try:
        filtered.sort(key=_sort_key)
    except Exception:
        pass

    total = len(filtered)
    start = (page - 1) * page_size
    end = start + page_size

    def _canonical_wh_slot(name: str) -> int:
        n_raw = (name or "").strip().lower()
        if not n_raw:
            return 5

        repl = str.maketrans({"ı": "i", "ğ": "g", "ş": "s", "ç": "c", "ö": "o", "ü": "u"})
        n = n_raw.translate(repl)
        n = " ".join(n.replace("/", " ").replace("-", " ").split())

        n_compact = n.replace(" ", "")

        # Depo 5: numeric or code-like depots (e.g. 20, 38, D999)
        if n_compact.isdigit():
            return 4
        if (len(n_compact) >= 2) and (n_compact[0] == "d") and n_compact[1:].isdigit():
            return 4

        # Depo 4 (Marmara / Istanbul alt depoları) should win over generic 'ist'
        if any(k in n for k in ("gebze", "ikitelli", "avrupa", "anadolu", "marmara", "psa")):
            return 3
        if any(k in n_compact for k in ("depo1", "depo2", "istanbul2", "ist2")):
            return 3

        # Depo 1 (Istanbul)
        if "istanbul" in n:
            return 0
        if any(k in n for k in ("ist av", "ist hd")):
            return 0
        if n_compact.startswith("ist"):
            return 0

        # Depo 2 (Izmir)
        if any(k in n for k in ("izmir", "izm")):
            return 1

        # Depo 3 (Ankara)
        if any(k in n for k in ("ankara", "ank")):
            return 2
        if "06" in n_compact:
            return 2

        # Depo 5 (Other cities + depot types)
        if any(
            k in n
            for k in (
                "denizli",
                "bursa",
                "adana",
                "adn",
                "samsun",
                "gaziantep",
                "erz",
                "erzurum",
                "acik depo",
                "acik",
                "merkez depo",
                "merkez",
                "tedarik depo",
                "tedarik",
            )
        ):
            return 4

        return 5

    def _warehouse_slots(item: dict[str, Any], max_slots: int = 6) -> list[int]:
        ws = item.get("warehouse_stock")
        if not isinstance(ws, list) or not ws:
            return [0] * max_slots

        out = [0] * max_slots
        for x in ws:
            if not isinstance(x, dict):
                continue
            wh = str(x.get("warehouse") or "").strip()
            try:
                st = int(x.get("stock") or 0)
            except Exception:
                st = 0
            if st <= 0:
                continue
            idx = _canonical_wh_slot(wh)
            if 0 <= idx < max_slots:
                out[idx] += int(st)
        return out

    items_raw = filtered[start:end]
    items: list[dict[str, Any]] = []
    for it in items_raw:
        if not isinstance(it, dict):
            continue
        it2 = dict(it)
        it2["warehouse_slots"] = _warehouse_slots(it2)
        items.append(it2)
    has_more = end < total or not done

    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "has_more": bool(has_more),
        "items": items,
    }


def main() -> None:
    import uvicorn

    host = "127.0.0.1"
    port = 8000

    def _open() -> None:
        try:
            webbrowser.open(f"http://{host}:{port}/", new=2)
        except Exception:
            pass

    try:
        # In Windows/PyInstaller + ProcessPool scenarios, child processes can end up importing
        # this module. Only auto-open the browser in the main process to avoid multiple tabs.
        if multiprocessing.current_process().name == "MainProcess":
            threading.Timer(0.7, _open).start()
    except Exception:
        pass
    uvicorn.run(app, host=host, port=port, log_level="info", use_colors=False)


if __name__ == "__main__":
    main()
    