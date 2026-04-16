from __future__ import annotations

import atexit
import json
import logging
import time
import threading
from decimal import Decimal
from typing import Any, Iterable

from playwright.sync_api import sync_playwright

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider

logger = logging.getLogger(__name__)


def _parse_cookie_kv(cookie_header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (cookie_header or "").split(";"):
        p = part.strip()
        if not p or "=" not in p:
            continue
        k, v = p.split("=", 1)
        k = k.strip()
        v = v.strip()
        if not k:
            continue
        out[k] = v
    return out


class OmurOtomotivProvider(Provider):
    site = "omuroto"

    def __init__(self, http: HttpClient, auth: AuthCache) -> None:
        super().__init__(http)
        self._auth = auth
        self._base = settings.omur_base_url.rstrip("/")
        self._pw = None
        self._pw_context = None
        self._pw_page = None
        self._pw_listeners_attached = False
        self._pw_runtime_headers: dict[str, str] = {}
        self._pw_runtime_headers_remaining: dict[str, str] = {}
        self._pw_runtime_cookie: str | None = None
        atexit.register(self._pw_cleanup)

    def _pw_ensure_app_page(self) -> None:
        """Ensure Playwright is on Omur's domain and preferably on the search page.

        Persistent contexts can restore the last opened tab (sometimes an external URL like Google).
        If we keep using that page, the search UI won't exist and the automation looks broken.
        """
        if self._pw_context is None or self._pw_page is None:
            return

        base = (self._base or "").rstrip("/")
        if not base:
            return

        try:
            for p in list(getattr(self._pw_context, "pages", []) or []):
                try:
                    u = str(getattr(p, "url", "") or "")
                except Exception:
                    u = ""
                if u.startswith(base):
                    self._pw_page = p
                    break
        except Exception:
            pass

        page = self._pw_page
        try:
            cur = str(getattr(page, "url", "") or "")
        except Exception:
            cur = ""

        if cur and not cur.startswith(base):
            try:
                page.goto(f"{base}/web/b2b/search", wait_until="domcontentloaded")
            except Exception:
                try:
                    page.goto(f"{base}/web/b2b/search")
                except Exception:
                    pass

    def _pw_attach_listeners(self) -> None:
        if self._pw_listeners_attached:
            return
        if self._pw_page is None:
            return

        page = self._pw_page

        def _on_request(req: Any) -> None:
            try:
                url = str(getattr(req, "url", "") or "")
                if not url:
                    return
                headers = getattr(req, "headers", None)
                if not isinstance(headers, dict):
                    return

                if "/Service/JsonService.svc/ProductSearch" in url:
                    for k in ("ig", "osm1", "osm2", "osm3"):
                        v = headers.get(k)
                        if isinstance(v, str) and v.strip():
                            self._pw_runtime_headers[k] = v.strip()
                    try:
                        self._pw_capture_cookie_header()
                    except Exception:
                        pass

                if "/Service/JsonService.svc/RemainingProducts" in url:
                    self._pw_runtime_headers_remaining = {str(k): str(v) for k, v in headers.items()}
                    try:
                        self._pw_capture_cookie_header()
                    except Exception:
                        pass
            except Exception:
                return

        try:
            page.on("request", _on_request)
            self._pw_listeners_attached = True
        except Exception:
            self._pw_listeners_attached = False

    def _sanitize_pw_headers(self, headers: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in (headers or {}).items():
            if not k:
                continue
            lk = str(k)
            if lk.startswith(":"):
                continue
            if lk.lower() == "content-length":
                continue
            out[lk] = str(v)

        # Ensure the most commonly validated browser headers are present.
        out.setdefault("origin", self._base)
        out.setdefault("referer", f"{self._base}/web/b2b/search")
        out.setdefault("accept", "application/json, text/plain, */*")
        out.setdefault("content-type", "application/json")
        out.setdefault("accept-language", "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7")
        out.setdefault("cache-control", "no-cache")
        out.setdefault("pragma", "no-cache")
        # Browser usually advertises brotli/zstd; some servers validate this.
        out.setdefault("accept-encoding", "gzip, deflate, br, zstd")

        if settings.omur_authorization and "authorization" not in {k.lower(): k for k in out}.keys():
            out["authorization"] = settings.omur_authorization

        cookie_final = self._pw_runtime_cookie
        if cookie_final:
            out["cookie"] = cookie_final
            out["Cookie"] = cookie_final

        return out

    def _pw_fetch_remaining_products(self, url: str, body: dict[str, Any]) -> Any:
        if self._pw_page is None:
            raise RuntimeError("OMUR Playwright page missing for RemainingProducts")

        page = self._pw_page
        try:
            self._pw_attach_listeners()
        except Exception:
            pass

        auth = settings.omur_authorization or ""
        try:
            result = page.evaluate(
                """(args) => {
                  const { url, body, authorization } = args;
                  const get = (k) => {
                    try {
                      return (window.localStorage && window.localStorage.getItem(k)) ||
                             (window.sessionStorage && window.sessionStorage.getItem(k)) ||
                             null;
                    } catch (e) {
                      return null;
                    }
                  };
                  const headers = {
                    'accept': 'application/json, text/plain, */*',
                    'content-type': 'application/json',
                    'cache-control': 'no-cache',
                    'pragma': 'no-cache'
                  };
                  const ig = get('ig');
                  const osm1 = get('osm1');
                  const osm2 = get('osm2');
                  const osm3 = get('osm3');
                  if (ig) headers['ig'] = ig;
                  if (osm1) headers['osm1'] = osm1;
                  if (osm2) headers['osm2'] = osm2;
                  if (osm3) headers['osm3'] = osm3;
                  if (authorization) headers['authorization'] = authorization;

                  return fetch(url, {
                    method: 'POST',
                    credentials: 'include',
                    headers,
                    body: JSON.stringify(body)
                  }).then(async (r) => {
                    const text = await r.text();
                    return { ok: r.ok, status: r.status, text };
                  });
                }""",
                {"url": url, "body": body, "authorization": auth},
            )
        except Exception as exc:
            raise RuntimeError(f"OMUR Playwright in-page RemainingProducts failed: {exc}")

        if not isinstance(result, dict):
            raise RuntimeError("OMUR Playwright in-page RemainingProducts returned invalid result")

        status = int(result.get("status") or 0)
        text = str(result.get("text") or "")
        if status >= 400:
            snip = text[:400]
            if snip:
                logger.warning("OMUR RemainingProducts in-page %s body (snippet): %s", status, snip)
            raise RuntimeError(f"OMUR RemainingProducts in-page failed: {status}")

        try:
            return json.loads(text) if text else {}
        except Exception as exc:
            raise RuntimeError("OMUR RemainingProducts in-page response was not JSON") from exc

    def _pw_search_rows(self, query: str) -> list[dict[str, Any]]:
        if self._pw_page is None or self._pw_context is None:
            self._pw_login_and_get_cookie()
        if self._pw_page is None:
            raise RuntimeError("OMUR Playwright page missing")

        try:
            self._pw_ensure_app_page()
        except Exception:
            pass

        page = self._pw_page
        try:
            self._pw_attach_listeners()
        except Exception:
            pass

        try:
            if "/web/login" in (page.url or "") or "/login" in (page.url or ""):
                page.goto(f"{self._base}/web/b2b/search", wait_until="domcontentloaded")
        except Exception:
            pass

        input_sel = None
        for sel in (
            "div.search-container textarea#searchInput",
            "div.search-container textarea.productSearch",
            "textarea#searchInput.productSearch",
            "textarea#searchInput",
            "input#searchInput",
            "textarea[name='searchInput']",
            "input[name='searchInput']",
            "textarea[placeholder*='Ara']",
            "input[placeholder*='Ara']",
        ):
            try:
                if page.locator(sel).count() > 0:
                    input_sel = sel
                    break
            except Exception:
                continue
        if not input_sel:
            raise RuntimeError("OMUR Playwright: could not find search input on the page")

        def _is_remaining_products(r: Any) -> bool:
            try:
                return "/Service/JsonService.svc/RemainingProducts" in (r.url or "")
            except Exception:
                return False

        captured: dict[str, Any] = {}

        def _on_response(r: Any) -> None:
            try:
                if not _is_remaining_products(r):
                    return
                if getattr(r, "status", None) != 200:
                    return
                try:
                    logger.debug("OMUR Playwright captured RemainingProducts 200: %s", getattr(r, "url", ""))
                except Exception:
                    pass
                try:
                    captured["data"] = r.json()
                except Exception:
                    try:
                        txt = r.text()
                        captured["data"] = json.loads(txt) if txt else {}
                    except Exception:
                        captured["data"] = {}
            except Exception:
                return

        try:
            page.on("response", _on_response)
        except Exception:
            pass

        # Click "Stokta Olanlar" radio button before search
        try:
            stock_radio_clicked = page.evaluate(
                """() => {
                  // Look for radio button with value="2" (Stokta Olanlar)
                  const radios = Array.from(document.querySelectorAll('input[type="radio"][name="radio"]'));
                  for (const radio of radios) {
                    if (radio.value === '2') {
                      radio.click();
                      return true;
                    }
                  }
                  // Fallback: click the stockOptionsBtn div that contains "Stokta Olanlar"
                  const stockBtns = Array.from(document.querySelectorAll('.stockOptionsBtn'));
                  for (const btn of stockBtns) {
                    const text = btn.innerText.toLowerCase();
                    if (text.includes('stokta olan')) {
                      btn.click();
                      return true;
                    }
                  }
                  return false;
                }"""
            )
            if stock_radio_clicked:
                logger.debug("OMUR Playwright: clicked stock filter radio button")
                time.sleep(1)
        except Exception:
            pass

        inp = page.locator(input_sel).first
        try:
            inp.click(timeout=1500)
        except Exception:
            pass
        try:
            inp.fill("")
            inp.type(query, delay=25)
        except Exception:
            try:
                page.click(input_sel)
                page.keyboard.press("Control+A")
                page.keyboard.type(query)
            except Exception as exc:
                raise RuntimeError(f"OMUR Playwright: failed to fill search input: {exc}")

        try:
            page.evaluate(
                """(sel) => {
                  const el = document.querySelector(sel);
                  if (!el) return;
                  el.focus();
                  el.dispatchEvent(new Event('input', { bubbles: true }));
                  el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                "textarea#searchInput, input#searchInput, textarea[name='searchInput'], input[name='searchInput'], textarea[placeholder*='Ara'], input[placeholder*='Ara']",
            )
        except Exception:
            pass

        try:
            try:
                inp.press("Enter")
            except Exception:
                page.keyboard.press("Enter")
        except Exception:
            pass

        # Some UIs call ProductSearch first and RemainingProducts later; wait for the latter.
        deadline = time.time() + 25
        while time.time() < deadline and "data" not in captured:
            try:
                page.wait_for_timeout(250)
            except Exception:
                time.sleep(0.25)

        # Depo isimlerini DOM'dan çek
        warehouse_names = {}
        try:
            time.sleep(2)  # Sayfanın yüklenmesini bekle
            warehouse_headers = page.locator("div.header-cell span.warehouseSpan").all()
            for idx, header in enumerate(warehouse_headers):
                try:
                    warehouse_name = header.inner_text(timeout=1000)
                    if warehouse_name:
                        warehouse_names[idx] = warehouse_name.strip()
                        logger.debug(f"OMUR Warehouse {idx}: {warehouse_name.strip()}")
                except Exception:
                    continue
            logger.info(f"OMUR: Found {len(warehouse_names)} warehouse names from DOM")
        except Exception as e:
            logger.warning(f"OMUR: Failed to extract warehouse names: {e}")

        if "data" in captured:
            data = captured.get("data")

            rows = self._remaining_products_parse_rows(data)
            if rows:
                # Depo isimlerini row'lara ekle
                for row in rows:
                    row["_warehouse_names"] = warehouse_names
                return rows

            # Some deployments embed the payload in RemainingProductsResult string.
            if isinstance(data, dict) and isinstance(data.get("RemainingProductsResult"), str):
                try:
                    parsed = json.loads(data.get("RemainingProductsResult") or "")
                    if isinstance(parsed, dict) and isinstance(parsed.get("ResultDetailed"), list):
                        result_rows = parsed.get("ResultDetailed") or []
                        # Depo isimlerini row'lara ekle
                        for row in result_rows:
                            row["_warehouse_names"] = warehouse_names
                        return result_rows
                except Exception:
                    pass

        # Fallback: parse visible products from DOM if API response not captured
        logger.warning("OMUR Playwright: RemainingProducts not captured, attempting DOM fallback")
        try:
            page.wait_for_selector("datatable-body-row, table tr, [role='row']", timeout=2000, state="attached")
            time.sleep(0.5)
        except Exception:
            pass

        js_extract = r"""() => {
          const norm = (s) => (s||'').replace(/\s+/g,' ').trim();
          const visible = (el) => {
            try {
              const r = el.getBoundingClientRect();
              return r.width > 0 && r.height > 0;
            } catch (e) { return false; }
          };

          const hasStock = (row) => {
            try {
              // Check price cells - if price > 0, product is available
              const priceCells = row.querySelectorAll('.flex-right, [class*="price"]');
              for (const cell of priceCells) {
                const text = norm(cell.innerText);
                if (text && text.includes('₺')) {
                  const priceMatch = text.match(/[\d.,]+/);
                  if (priceMatch) {
                    const price = parseFloat(priceMatch[0].replace('.', '').replace(',', '.'));
                    if (price > 0) {
                      return true;
                    }
                  }
                }
              }
              return false;
            } catch (e) {
              return false;
            }
          };

          // Extract warehouse headers
          const warehouseHeaders = [];
          const headerCells = Array.from(document.querySelectorAll('datatable-header-cell, th'));
          for (const cell of headerCells) {
            const text = norm(cell.innerText);
            if (text && (text.includes('Depo') || text.includes('DEPO'))) {
              warehouseHeaders.push(text);
            }
          }

          // Try datatable-body-row first
          const datatableRows = Array.from(document.querySelectorAll('datatable-body-row'));
          if (datatableRows.length > 0 && visible(datatableRows[0])) {
            return {
              warehouses: warehouseHeaders,
              rows: datatableRows.filter(row => hasStock(row)).slice(0, 200).map(row => {
                const cells = Array.from(row.querySelectorAll('datatable-body-cell'));
                return cells.map(c => norm(c.innerText)).filter(Boolean);
              }).filter(r => r.length >= 2)
            };
          }

          // Fallback to table rows
          const rows = Array.from(document.querySelectorAll('table tr, [role="row"]')).filter(visible);
          if (rows.length > 0) {
            return {
              warehouses: warehouseHeaders,
              rows: rows.filter(row => hasStock(row)).slice(0, 200).map(r => {
                const cells = norm(r.innerText).split(/\t|\n/).map(norm).filter(Boolean);
                return cells.length >= 2 ? cells : null;
              }).filter(Boolean)
            };
          }

          return {warehouses: [], rows: []};
        }"""

        try:
            dom_data = page.evaluate(js_extract)
        except Exception:
            dom_data = {}

        # Extract warehouse names and rows from the result
        warehouses = []
        dom_rows = []
        if isinstance(dom_data, dict):
            warehouses = dom_data.get("warehouses", [])
            dom_rows = dom_data.get("rows", [])
        elif isinstance(dom_data, list):
            # Fallback for old format
            dom_rows = dom_data

        parsed_rows: list[dict[str, Any]] = []
        if isinstance(dom_rows, list) and dom_rows:
            for r in dom_rows:
                if not isinstance(r, list) or len(r) < 2:
                    continue
                cells = [str(x or '').strip() for x in r if str(x or '').strip()]
                if not cells:
                    continue
                # OmurOto column order: [Stok Kodu, Ref. No (OEM), Marka, Ürün Adı, Kamera?, Depo1, Depo2, Depo3, Br., Liste Fiyatı ₺, KDV'siz Maliyet, KDV'li Maliyet, İskonto]
                stock_code = cells[0] if len(cells) >= 1 else ""
                oem_code = cells[1] if len(cells) >= 2 else ""
                brand = cells[2] if len(cells) >= 3 else None
                name = cells[3] if len(cells) >= 4 else ""
                
                # Use OEM code as the primary code, fallback to stock code
                code = oem_code if oem_code else stock_code
                
                # Extract stock from warehouse columns and price from price columns
                # OmurOto typically has 3 warehouse columns after product name (around index 4-7)
                total_stock = 0
                price = None
                warehouse_details = []
                warehouse_index = 0
                
                for i in range(4, len(cells)):
                    cell_text = cells[i]
                    
                    # Extract price (KDV'li Maliyet - usually the bold one)
                    if '₺' in cell_text and price is None:
                        try:
                            # Extract numeric value from price string like "567,20 ₺"
                            price_match = cell_text.replace('₺', '').replace('.', '').replace(',', '.').strip()
                            price_val = float(price_match)
                            if price_val > 0:
                                price = price_val
                        except:
                            pass
                    
                    # Skip cells with currency or unit markers for stock extraction
                    if '₺' in cell_text or 'ad.' in cell_text.lower():
                        continue
                    
                    # Extract stock numbers and map to warehouse names
                    try:
                        cleaned = cell_text.replace(',', '').replace('.', '').strip()
                        if cleaned.isdigit():
                            stock_val = int(cleaned)
                            if 0 < stock_val < 10000:  # Reasonable stock range
                                total_stock += stock_val
                                # Map to warehouse name if available
                                if warehouse_index < len(warehouses):
                                    warehouse_details.append({
                                        "warehouse": warehouses[warehouse_index],
                                        "stock": stock_val
                                    })
                                warehouse_index += 1
                    except:
                        continue
                
                if name:
                    result = {
                        "Name_PType": name,
                        "Brand": brand,
                        "OemNr": code,
                        "StockAmount": total_stock if total_stock > 0 else None,
                        "NetPriceWoVat": price
                    }
                    # Add warehouse details if available
                    if warehouse_details:
                        result["WarehouseStock"] = warehouse_details
                    parsed_rows.append(result)

        logger.debug("OMUR DOM fallback extracted %s rows", len(parsed_rows))
        return parsed_rows

    def _api(self, path: str) -> str:
        return f"{self._base}{path}"

    def _pw_cleanup(self) -> None:
        try:
            if self._pw_page is not None:
                try:
                    self._pw_page.close()
                except Exception:
                    pass
            if self._pw_context is not None:
                try:
                    # launch_persistent_context may keep an underlying browser process alive;
                    # close both the context and the browser if present.
                    try:
                        b = getattr(self._pw_context, "browser", None)
                    except Exception:
                        b = None
                    try:
                        if b is not None:
                            b.close()
                    except Exception:
                        pass
                    self._pw_context.close()
                except Exception:
                    pass
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
        finally:
            self._pw_page = None
            self._pw_context = None
            self._pw = None
            self._pw_listeners_attached = False
            self._pw_runtime_headers = {}
            self._pw_runtime_headers_remaining = {}
            self._pw_runtime_cookie = None

    def _run_in_thread(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        out: dict[str, Any] = {}

        def _worker() -> None:
            try:
                out["value"] = fn(*args, **kwargs)
            except Exception as exc:
                out["exc"] = exc
            finally:
                # Cleanup must happen in the same thread where Playwright was initialized
                try:
                    self._pw_cleanup()
                except Exception:
                    pass

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join()
        if "exc" in out:
            raise out["exc"]
        return out.get("value")

    def _headers(self, cookie: str | None) -> dict[str, str]:
        # Prefer runtime cookie values (e.g. from Playwright login) because ig/osm values
        # are often session-bound and may change when a new ASP.NET_SessionId is issued.
        cookie_kv: dict[str, str] = {}
        if settings.omur_cookie:
            cookie_kv.update(_parse_cookie_kv(settings.omur_cookie))
        if cookie:
            cookie_kv.update(_parse_cookie_kv(cookie))

        h: dict[str, str] = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Content-Type": "application/json",
            "User-Agent": settings.omur_user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        }
        if settings.omur_authorization:
            h["authorization"] = settings.omur_authorization

        # Omur Oto B2B expects these as custom headers (matching DevTools), not as cookie key/values.
        ig = cookie_kv.get("ig") or self._pw_runtime_headers.get("ig") or settings.omur_ig
        osm1 = cookie_kv.get("osm1") or self._pw_runtime_headers.get("osm1") or settings.omur_osm1
        osm2 = cookie_kv.get("osm2") or self._pw_runtime_headers.get("osm2") or settings.omur_osm2
        osm3 = cookie_kv.get("osm3") or self._pw_runtime_headers.get("osm3") or settings.omur_osm3

        if ig:
            h["ig"] = ig
        if osm1:
            h["osm1"] = osm1
        if osm2:
            h["osm2"] = osm2
        if osm3:
            h["osm3"] = osm3

        cookie_final = cookie or self._pw_runtime_cookie
        if cookie_final:
            h["Cookie"] = cookie_final
        return h

    def _pw_capture_cookie_header(self) -> None:
        if self._pw_context is None:
            return
        try:
            ck = self._pw_context.cookies(self._base)
        except Exception:
            ck = []
        if not ck:
            return
        parts: list[str] = []
        for c in ck:
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue
            parts.append(f"{name}={value}")
        if parts:
            self._pw_runtime_cookie = "; ".join(parts)

    def _pw_capture_runtime_headers(self) -> None:
        """Try to capture ig/osm values from the logged-in SPA context (often stored in storage, not cookies)."""
        if self._pw_page is None:
            return

        page = self._pw_page
        try:
            vals = page.evaluate(
                """() => {
                  const get = (k) => {
                    try {
                      return (window.localStorage && window.localStorage.getItem(k)) ||
                             (window.sessionStorage && window.sessionStorage.getItem(k)) ||
                             null;
                    } catch (e) {
                      return null;
                    }
                  };
                  return { ig: get('ig'), osm1: get('osm1'), osm2: get('osm2'), osm3: get('osm3') };
                }"""
            )
        except Exception:
            vals = None

        if isinstance(vals, dict):
            for k in ("ig", "osm1", "osm2", "osm3"):
                v = vals.get(k)
                if isinstance(v, str) and v.strip():
                    self._pw_runtime_headers[k] = v.strip()

    def _pw_product_search_payload(self, query: str) -> dict[str, Any]:
        """Perform ProductSearch via the web UI and capture the backend response + request headers.

        This is needed because some sessions generate ig/osm values dynamically (not in cookies) and
        server-side validation rejects HTTP calls unless headers match the current session.
        """
        if self._pw_page is None or self._pw_context is None:
            self._pw_login_and_get_cookie()

        try:
            self._pw_ensure_app_page()
        except Exception:
            pass

        page = self._pw_page

        try:
            self._pw_attach_listeners()
        except Exception:
            pass

        # Ensure we're on a post-login page.
        try:
            if "/web/login" in (page.url or "") or "/login" in (page.url or ""):
                page.goto(f"{self._base}/web/b2b/search", wait_until="domcontentloaded")
        except Exception:
            pass

        # Some persistent sessions restore a random internal view; force search route if needed.
        try:
            url_now = str(page.url or "")
        except Exception:
            url_now = ""
        try:
            if url_now and ("/web/b2b/search" not in url_now.lower()):
                page.goto(f"{self._base}/web/b2b/search", wait_until="domcontentloaded")
        except Exception:
            pass
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass

        def _pick_search_locator() -> Any | None:
            selectors = (
                "div.search-container textarea#searchInput",
                "div.search-container textarea.productSearch",
                "textarea#searchInput.productSearch",
                "textarea#searchInput",
                "input#searchInput",
                "textarea[name='searchInput']",
                "input[name='searchInput']",
                "textarea[placeholder*='Ara']",
                "input[placeholder*='Ara']",
                "textarea[placeholder*='ara']",
                "input[placeholder*='ara']",
                "textarea[id*='search']",
                "input[id*='search']",
                "textarea[name*='search']",
                "input[name*='search']",
            )

            # Try main page.
            for sel in selectors:
                try:
                    loc = page.locator(sel)
                    if loc.count() > 0:
                        return loc.first
                except Exception:
                    continue

            # Try frames (some SPAs embed search in an iframe).
            try:
                frames = list(getattr(page, "frames", []) or [])
            except Exception:
                frames = []
            for fr in frames:
                for sel in selectors:
                    try:
                        loc = fr.locator(sel)
                        if loc.count() > 0:
                            return loc.first
                    except Exception:
                        continue
            return None

        inp = _pick_search_locator()
        if inp is None:
            try:
                cur2 = str(page.url or "")
            except Exception:
                cur2 = ""
            raise RuntimeError(f"OMUR Playwright: could not find search input on the page (url={cur2})")

        # Trigger the API call and capture response.
        def _is_product_search(r: Any) -> bool:
            try:
                return "/Service/JsonService.svc/ProductSearch" in (r.url or "")
            except Exception:
                return False

        try:
            inp.click(timeout=1500)
        except Exception:
            pass
        try:
            inp.fill("")
            inp.type(query, delay=30)
        except Exception:
            try:
                inp.click(timeout=1500)
                page.keyboard.press("Control+A")
                page.keyboard.type(query)
            except Exception as exc:
                raise RuntimeError(f"OMUR Playwright: failed to fill search input: {exc}")

        # Some SPAs only react after input/change events (not just value change).
        try:
            page.evaluate(
                """(sel) => {
                  const el = document.querySelector(sel);
                  if (!el) return;
                  el.focus();
                  el.dispatchEvent(new Event('input', { bubbles: true }));
                  el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                input_sel,
            )
        except Exception:
            pass

        # Some UIs search on Enter; others on a button.
        resp = None
        try:
            with page.expect_response(lambda r: _is_product_search(r), timeout=15000) as w:
                try:
                    # First give the UI a moment in case it searches on debounce without Enter.
                    try:
                        page.wait_for_response(lambda r: _is_product_search(r), timeout=2500)
                    except Exception:
                        pass

                    inp.press("Enter")
                except Exception:
                    page.keyboard.press("Enter")
            resp = w.value
        except Exception:
            # As a last resort, synthesize an Enter key event on the textarea.
            try:
                with page.expect_response(lambda r: _is_product_search(r), timeout=15000) as w:
                    page.evaluate(
                        """(sel) => {
                          const el = document.querySelector(sel);
                          if (!el) return;
                          el.focus();
                          const opts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true };
                          el.dispatchEvent(new KeyboardEvent('keydown', opts));
                          el.dispatchEvent(new KeyboardEvent('keypress', opts));
                          el.dispatchEvent(new KeyboardEvent('keyup', opts));
                        }""",
                        input_sel,
                    )
                resp = w.value
            except Exception:
                resp = None

        if resp is None:
            for btn_sel in (
                "button:has-text('Ara')",
                "button:has-text('Search')",
                "button[type='submit']",
            ):
                try:
                    b = page.locator(btn_sel).first
                    if b.count() == 0:
                        continue
                    with page.expect_response(lambda r: _is_product_search(r), timeout=15000) as w:
                        b.click(timeout=1500)
                    resp = w.value
                    break
                except Exception:
                    continue
        if resp is None:
            raise RuntimeError("OMUR Playwright: ProductSearch response not captured")

        try:
            if resp.status != 200:
                txt = ""
                try:
                    txt = (resp.text() or "")[:400]
                except Exception:
                    txt = ""
                raise RuntimeError(f"OMUR Playwright: ProductSearch returned {resp.status} body={txt}")
        except Exception:
            raise

        # Keep runtime cookie in sync with the active Playwright session.
        try:
            self._pw_capture_cookie_header()
        except Exception:
            pass

        # Capture runtime headers directly from the request Playwright sent.
        try:
            req_headers = getattr(resp.request, "headers", None) or {}
            if isinstance(req_headers, dict):
                for k in ("ig", "osm1", "osm2", "osm3"):
                    v = req_headers.get(k)
                    if isinstance(v, str) and v.strip():
                        self._pw_runtime_headers[k] = v.strip()
        except Exception:
            pass

        # Try to capture RemainingProducts request headers from the UI session.
        try:
            page.wait_for_response(lambda r: "/Service/JsonService.svc/RemainingProducts" in (r.url or ""), timeout=2500)
        except Exception:
            pass

        # Note: RemainingProducts may be triggered later by the UI; we capture its headers when we
        # actually fall back to Playwright-based RemainingProducts requests.

        # Also try storage-based capture in case headers are transformed.
        try:
            self._pw_capture_runtime_headers()
        except Exception:
            pass

        try:
            data = resp.json()
        except Exception as exc:
            raise RuntimeError("OMUR Playwright: ProductSearch response was not JSON") from exc

        if not isinstance(data, dict):
            raise RuntimeError("OMUR Playwright: ProductSearch JSON body malformed")

        raw = data.get("ProductSearchResult")
        if raw is None:
            raise RuntimeError("OMUR Playwright: ProductSearchResult missing")
        if isinstance(raw, dict):
            return raw
        try:
            parsed = json.loads(raw)
        except Exception as exc:
            raise RuntimeError("OMUR Playwright: ProductSearchResult is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("OMUR Playwright: ProductSearchResult malformed")
        return parsed

    def _cookie_header(self) -> str | None:
        if settings.omur_cookie:
            return settings.omur_cookie.strip()
        if settings.omur_authorization and (settings.omur_ig or settings.omur_osm1 or settings.omur_osm2 or settings.omur_osm3):
            # Cookie is typically only ASP.NET_SessionId for these backends; other values are expected as headers.
            pass
        parts: list[str] = []
        if settings.omur_aspnet_sessionid:
            parts.append(f"ASP.NET_SessionId={settings.omur_aspnet_sessionid}")
        return "; ".join(parts) if parts else None

    def _chunk(self, items: list[int], size: int) -> Iterable[list[int]]:
        for i in range(0, len(items), size):
            yield items[i : i + size]

    def _remaining_products_parse_rows(self, data: Any) -> list[dict[str, Any]]:
        if not isinstance(data, dict):
            return []

        raw = data.get("RemainingProductsResult")
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict) and isinstance(parsed.get("ResultDetailed"), list):
                return parsed.get("ResultDetailed") or []

        if isinstance(data.get("ResultDetailed"), list):
            return data.get("ResultDetailed") or []

        return []

    def _looks_validation_error_4(self, resp_text: str) -> bool:
        t = (resp_text or "")
        return "Validation Error 4" in t or "Validation Error 4".lower() in t.lower()

    def _remaining_products_paged(self, search_id: int, last_even_odd: bool, cookie: str | None) -> list[dict[str, Any]]:
        """Fallback paging strategy used by similar B2B backends.

        Some deployments reject large productIds lists (Validation Error 4). In that case the UI usually
        pages results by repeatedly calling RemainingProducts with productIds=[] and toggling lastEvenOdd.
        """
        url = self._api("/Service/JsonService.svc/RemainingProducts")
        all_rows: list[dict[str, Any]] = []
        toggle = bool(last_even_odd)
        page_no = 0

        def _pw_post(body: dict[str, Any]) -> Any:
            if self._pw_context is None:
                # Only login once here if needed.
                if settings.omur_use_playwright:
                    self._pw_login_and_get_cookie()
                if self._pw_context is None:
                    raise RuntimeError("OMUR Playwright context missing for RemainingProducts")

            if self._pw_page is not None and not self._pw_listeners_attached:
                try:
                    self._pw_attach_listeners()
                except Exception:
                    pass

            # Prefer in-page fetch to mimic the real browser request flow (credentials/CORS/session headers).
            try:
                return self._pw_fetch_remaining_products(url, body)
            except Exception as exc:
                logger.warning("OMUR RemainingProducts paged(pw-page) failed: %s", exc)

            if self._pw_runtime_headers_remaining:
                headers = self._sanitize_pw_headers(self._pw_runtime_headers_remaining)
            else:
                headers = self._sanitize_pw_headers(self._headers(self._pw_runtime_cookie))
            return self._pw_context.request.post(url, headers=headers, data=json.dumps(body, ensure_ascii=False))

        while True:
            page_no += 1
            body = {"lastEvenOdd": bool(toggle), "productIds": [], "searchID": int(search_id)}
            # Prefer Playwright request context first to keep the same in-browser session and avoid logout loops.
            if settings.omur_use_playwright and self._pw_context is not None:
                try:
                    pw_resp = _pw_post(body)
                    if isinstance(pw_resp, dict):
                        data = pw_resp
                    else:
                        if pw_resp.status >= 400:
                            snip = ""
                            try:
                                snip = (pw_resp.text() or "")[:400]
                            except Exception:
                                snip = ""
                            if snip:
                                logger.warning("OMUR RemainingProducts paged(pw) %s body (snippet): %s", pw_resp.status, snip)
                            raise RuntimeError(f"OMUR RemainingProducts paged(pw) failed: {pw_resp.status}")

                        data = pw_resp.json()
                    rows = self._remaining_products_parse_rows(data)
                    logger.debug(
                        "OMUR RemainingProducts paged(pw) page=%s search_id=%s toggle=%s rows=%s",
                        page_no,
                        search_id,
                        toggle,
                        len(rows),
                    )
                    if not rows:
                        break
                    all_rows.extend(rows)
                    if len(rows) < 26:
                        break
                    toggle = not toggle
                    time.sleep(0.3)
                    continue
                except Exception as exc:
                    logger.warning("OMUR RemainingProducts paged(pw) failed: %s", exc)

            resp = self.http.post(url, headers=self._headers(cookie), json=body)
            
            if resp.status_code >= 400:
                snip = ""
                try:
                    snip = (resp.text or "")[:400]
                except Exception:
                    snip = ""
                if snip:
                    logger.warning("OMUR RemainingProducts paged %s body (snippet): %s", resp.status_code, snip)
                raise RuntimeError(f"OMUR RemainingProducts paged failed: {resp.status_code}")

            try:
                data = resp.json()
            except Exception:
                data = None

            rows = self._remaining_products_parse_rows(data)
            logger.debug(
                "OMUR RemainingProducts paged page=%s search_id=%s toggle=%s rows=%s",
                page_no,
                search_id,
                toggle,
                len(rows),
            )

            if not rows:
                break
            all_rows.extend(rows)

            # Heuristic stop: most of these backends return up to ~26 rows per page.
            if len(rows) < 26:
                break

            toggle = not toggle
            time.sleep(0.3)

        return all_rows

    def _looks_unauthorized(self, resp_text: str) -> bool:
        t = (resp_text or "").lower()
        return "login" in t and "password" in t

    def _pw_dismiss_popups(self, page: Any) -> bool:
        dismissed = False

        # Specific warning: "başka bir bilgisayardan giriş yapılmış" (another device logged in)
        try:
            warn = page.locator(r"text=/ba(ş|s)ka\s+bir\s+bilgisayardan\s+giri(ş|s)\s+yap(ı|i)lm(ı|i)(ş|s).*/i").first
            if warn.count() > 0:
                dismissed = True
        except Exception:
            pass
        # SweetAlert (v1)
        try:
            btn = page.locator(".swal-modal .swal-button--confirm, .swal-modal .swal-button").first
            if btn.count() > 0:
                btn.click(timeout=800, force=True)
                return True
        except Exception:
            pass

        # SweetAlert2
        try:
            btn = page.locator("button.swal2-confirm, button.swal2-cancel, .swal2-actions button").first
            if btn.count() > 0:
                btn.click(timeout=800, force=True)
                return True
        except Exception:
            pass

        for sel in (
            "button:has-text('Tamam')",
            "button:has-text('OK')",
            "button:has-text('Ok')",
            "button:has-text('Evet')",
            "button:has-text('Kapat')",
            "button:has-text('Devam')",
            "input[type='button'][value='OK']",
            "input[type='button'][value='Tamam']",
            "input[type='submit'][value='OK']",
            "input[type='submit'][value='Tamam']",
        ):
            try:
                b = page.locator(sel).first
                if b.count() == 0:
                    continue
                b.click(timeout=800, force=True)
                return True
            except Exception:
                continue

        return dismissed

    def _pw_login_and_get_cookie(self) -> str:
        if not settings.omur_customer_code or not settings.omur_username or not settings.omur_password:
            raise RuntimeError("OMUR customer_code/username/password are required for Playwright login")

        if self._pw_page is None or self._pw_context is None:
            pw = sync_playwright().start()
            self._pw = pw
            context = pw.chromium.launch_persistent_context(
                user_data_dir=settings.omur_playwright_profile_dir,
                headless=settings.omur_playwright_headless,
            )
            self._pw_context = context
            page = context.pages[0] if context.pages else context.new_page()
            self._pw_page = page

            try:
                self._pw_attach_listeners()
            except Exception:
                pass

        page = self._pw_page
        context = self._pw_context

        def _login_looks_ok() -> bool:
            # Try to detect a post-login page / search UI.
            for sel in (
                "div.search-container textarea#searchInput",
                "div.search-container textarea.productSearch",
                "textarea#searchInput.productSearch",
                "textarea#searchInput",
                "input#searchInput",
                "textarea[name='searchInput']",
                "input[name='searchInput']",
                "textarea[placeholder*='Ara']",
                "input[placeholder*='Ara']",
            ):
                try:
                    if page.locator(sel).count() > 0:
                        return True
                except Exception:
                    continue

            try:
                u = str(getattr(page, "url", "") or "")
                if "/web/b2b" in u or "/b2b/" in u or "/search" in u:
                    return True
            except Exception:
                pass

            return False

        def _on_dialog(d: Any) -> None:
            try:
                d.accept()
            except Exception:
                try:
                    d.dismiss()
                except Exception:
                    pass

        try:
            page.on("dialog", _on_dialog)
        except Exception:
            pass

        # Only navigate to login page if we don't already look logged-in.
        if not _login_looks_ok():
            for login_path in ("/web/login", "/login"):
                try:
                    page.goto(f"{self._base}{login_path}", wait_until="domcontentloaded")
                    break
                except Exception:
                    continue

        def _maybe_fill_and_submit() -> None:
            try:
                page.fill('input[name="customercode"]', settings.omur_customer_code)
            except Exception:
                pass
            try:
                page.fill('input[name="username"]', settings.omur_username)
            except Exception:
                pass
            try:
                page.fill('input[name="password"]', settings.omur_password)
            except Exception:
                pass
            for sel in (
                "button:has-text('Giriş')",
                "button[type='submit']",
                "input[type='submit']",
            ):
                try:
                    b = page.locator(sel).first
                    if b.count() == 0:
                        continue
                    b.click(timeout=1500)
                    return
                except Exception:
                    continue
            try:
                page.keyboard.press("Enter")
            except Exception:
                pass

        deadline = time.time() + settings.omur_playwright_login_timeout_seconds
        while time.time() < deadline:
            # If another-device/session popup appears, dismiss it and give the SPA a moment before retrying.
            dismissed = self._pw_dismiss_popups(page)
            if dismissed:
                time.sleep(2)
            _maybe_fill_and_submit()
            try:
                page.wait_for_load_state("networkidle", timeout=2500)
            except Exception:
                pass

            # A more reliable signal than merely having ASP.NET_SessionId.
            if not _login_looks_ok():
                try:
                    page.wait_for_response(
                        lambda r: "/Service/JsonService.svc/Session" in r.url and r.status == 200,
                        timeout=2000,
                    )
                except Exception:
                    pass

            if not _login_looks_ok():
                time.sleep(1)
                continue

            # Capture possible ig/osm values from SPA storage after we are sure we're logged in.
            try:
                self._pw_capture_runtime_headers()
            except Exception:
                pass

            try:
                self._pw_capture_cookie_header()
            except Exception:
                pass

            try:
                ck = context.cookies(self._base)
            except Exception:
                ck = []
            if ck:
                parts: list[str] = []
                for c in ck:
                    name = c.get("name")
                    value = c.get("value")
                    if not name or value is None:
                        continue
                    parts.append(f"{name}={value}")
                if parts:
                    cookie_header = "; ".join(parts)
                    if "ASP.NET_SessionId=" in cookie_header:
                        self._pw_runtime_cookie = cookie_header
                        return cookie_header
            time.sleep(1)

        raise RuntimeError("OMUR Playwright login timed out")

    def _product_search(self, query: str, cookie: str | None) -> tuple[int, list[int], bool]:
        url = self._api("/Service/JsonService.svc/ProductSearch")
        body = {
            "text": query,
            "searchDetails": {
                "IncludeGroup": settings.omur_include_group,
                "LoadType": settings.omur_load_type,
                "BrandId": None,
                "NotInStockOption": None,
            },
            "validationCode": settings.omur_validation_code,
        }
        resp = self.http.post(url, headers=self._headers(cookie), json=body)
        if resp.status_code in (401, 403) and settings.omur_use_playwright:
            # Avoid repeated relogin loops: go straight to UI search on the existing Playwright session.
            payload = self._pw_product_search_payload(query)
            return self._parse_product_search_payload(payload)

        if resp.status_code >= 400:
            snip = ""
            try:
                snip = (resp.text or "")[:400]
            except Exception:
                snip = ""
            if snip:
                logger.warning("OMUR ProductSearch %s body (snippet): %s", resp.status_code, snip)
            raise RuntimeError(f"OMUR ProductSearch failed: {resp.status_code}")
        data = resp.json()

        raw = data.get("ProductSearchResult") if isinstance(data, dict) else None
        if raw is None:
            raise RuntimeError("OMUR ProductSearchResult missing")

        if isinstance(raw, dict):
            payload = raw
        else:
            try:
                payload = json.loads(raw)
            except Exception as exc:
                raise RuntimeError("OMUR ProductSearchResult is not valid JSON") from exc

        if not isinstance(payload, dict):
            raise RuntimeError("OMUR ProductSearchResult malformed")

        # Some responses come back as a CAPTCHA/session challenge even though status=200.
        if ("CaptchaGuid" in payload or "CaptchaExpireMinute" in payload) and settings.omur_use_playwright:
            logger.warning(
                "OMUR ProductSearch returned CAPTCHA payload; attempting Playwright login and retrying once. UserMessage=%r",
                payload.get("UserMessage") or payload.get("Message") or payload.get("message"),
            )
            # Many deployments validate session-bound headers (ig/osm/etc.) and will reject raw HTTP
            # retries with "Validation Error 2" even after a successful Playwright login.
            # So we always perform the retry by triggering the UI ProductSearch and capturing
            # the backend response + request headers via Playwright.
            self._pw_login_and_get_cookie()
            payload = self._pw_product_search_payload(query)
            return self._parse_product_search_payload(payload)

        return self._parse_product_search_payload(payload)

    def _parse_product_search_payload(self, payload: dict[str, Any]) -> tuple[int, list[int], bool]:
        search_id_raw = None
        for k in ("SearchID", "SearchId", "searchID", "searchId"):
            if k in payload and payload.get(k) is not None:
                search_id_raw = payload.get(k)
                break
        if search_id_raw is None:
            if "CaptchaGuid" in payload or "CaptchaExpireMinute" in payload:
                user_msg = payload.get("UserMessage") or payload.get("Message") or payload.get("message")
                guid = payload.get("CaptchaGuid")
                exp = payload.get("CaptchaExpireMinute")
                raise RuntimeError(
                    "OMUR ProductSearch requires CAPTCHA. "
                    f"UserMessage={user_msg!r} CaptchaGuid={guid!r} CaptchaExpireMinute={exp!r}. "
                    "Open Omur in a browser/Playwright (headless=false), complete the CAPTCHA, then re-run."
                )
            msg = payload.get("Message") or payload.get("message") or payload.get("Error") or payload.get("error")
            if msg:
                raise RuntimeError(f"OMUR SearchID missing (message={msg})")
            raise RuntimeError(f"OMUR SearchID missing (keys={sorted(list(payload.keys()))[:40]})")

        search_id = int(search_id_raw)

        product_ids = None
        for k in ("RemainingProductIds", "RemainingProductIDs", "remainingProductIds", "remainingProductIDs"):
            if k in payload:
                product_ids = payload.get(k)
                break
        if product_ids is None:
            product_ids = []
        if not isinstance(product_ids, list):
            raise RuntimeError("OMUR RemainingProductIds invalid")
        product_ids_int = [int(x) for x in product_ids]

        last_even_odd = False
        for k in ("LastEvenOdd", "lastEvenOdd", "LastEvenOddToggle"):
            if k in payload:
                last_even_odd = bool(payload.get(k))
                break
        return search_id, product_ids_int, last_even_odd

    def _remaining_products(self, search_id: int, product_ids: list[int], last_even_odd: bool, cookie: str | None) -> list[dict[str, Any]]:
        url = self._api("/Service/JsonService.svc/RemainingProducts")
        out: list[dict[str, Any]] = []

        for batch in self._chunk(product_ids, size=300):
            body = {"lastEvenOdd": bool(last_even_odd), "productIds": batch, "searchID": int(search_id)}
            resp = self.http.post(url, headers=self._headers(cookie), json=body)
            if resp.status_code in (401, 403) and settings.omur_use_playwright:
                cookie2 = self._pw_login_and_get_cookie()
                resp = self.http.post(url, headers=self._headers(cookie2), json=body)
                cookie = cookie2

            if resp.status_code >= 400:
                snip = ""
                try:
                    snip = (resp.text or "")[:400]
                except Exception:
                    snip = ""
                if snip:
                    logger.warning("OMUR RemainingProducts %s body (snippet): %s", resp.status_code, snip)
                # Fallback: some deployments reject productIds list with Validation Error 4.
                if self._looks_validation_error_4(snip) and settings.omur_use_playwright:
                    logger.warning("OMUR RemainingProducts rejected productIds list; switching to paged mode")
                    return self._remaining_products_paged(search_id, last_even_odd, cookie)
                raise RuntimeError(f"OMUR RemainingProducts failed: {resp.status_code}")

            data = resp.json()
            rows = self._remaining_products_parse_rows(data)
            if rows:
                out.extend(rows)

        return out

    def search(self, query: str) -> list[NormalizedProduct]:
        try:
            if settings.omur_use_playwright:
                rows = self._run_in_thread(self._pw_search_rows, query)
            else:
                cookie = self._cookie_header()
                if not cookie and settings.omur_use_playwright:
                    cookie = self._pw_login_and_get_cookie()

                # Always prefer freshest Playwright session cookie if available.
                if self._pw_runtime_cookie:
                    cookie = self._pw_runtime_cookie

                search_id, product_ids, last_even_odd = self._product_search(query, cookie)

                # ProductSearch may have refreshed the Playwright session; keep cookie synced.
                if self._pw_runtime_cookie:
                    cookie = self._pw_runtime_cookie

                rows = self._remaining_products(search_id, product_ids, last_even_odd, cookie)

            products: list[NormalizedProduct] = []
            for it in rows:
                name = str(it.get("Name_PType") or "").strip()
                if not name:
                    continue

                brand = it.get("Brand")
                oem = it.get("OemNr") or it.get("OemCode") or it.get("OEM")
                
                # Stok kodu - bazı sonuçlarda SupplierNr boş geliyor, fallback kullan
                stock_code = (it.get("SupplierNr") or "").strip()
                if not stock_code:
                    for k in ("_product_code_dom", "ProductCode", "StockCode", "Code", "StokKodu"):
                        v = it.get(k)
                        if isinstance(v, str) and v.strip():
                            stock_code = v.strip()
                            break
                        if v is not None:
                            try:
                                sv = str(v).strip()
                                if sv:
                                    stock_code = sv
                                    break
                            except Exception:
                                pass
                if not stock_code:
                    stock_code = str(oem or "").strip()

                # Fiyatlar
                list_price = self._to_decimal(it.get("ListPrice"))
                net_price_without_vat = self._to_decimal(it.get("NetPriceWoVat"))
                net_price_with_vat = self._to_decimal(it.get("NetPriceWVat"))
                cost = self._to_decimal(it.get("Cost"))

                # Ana fiyat
                price = net_price_without_vat
                if price is None:
                    for k in ("NetPrice", "Price"):
                        if it.get(k) is None:
                            continue
                        try:
                            price = Decimal(str(it.get(k)))
                            break
                        except Exception:
                            price = None

                # DOM'dan gelen depo isimleri
                dom_warehouse_names = it.get("_warehouse_names", {})
                
                # Depo bilgileri - Availability array'inden al
                availability = it.get("Availability", [])
                warehouses = {}
                total_stock = 0
                
                for idx, warehouse_info in enumerate(availability):
                    warehouse_id = warehouse_info.get("WarehouseID")
                    amount = warehouse_info.get("Amount", 0)
                    availability_state = warehouse_info.get("AvailabilityState", 0)
                    
                    # Sadece stok > 0 olanları ekle
                    if amount and amount > 0:
                        # DOM'dan gelen ismi kullan
                        warehouse_name = dom_warehouse_names.get(idx, f"Depo {warehouse_id}")
                        
                        warehouses[warehouse_name] = {
                            "miktar": amount,
                            "durum": "Stokta Var" if availability_state == 1 else ("Sınırlı Stok" if availability_state == 8 else "Bilinmiyor"),
                        }
                        
                        total_stock += amount

                # Toplam stok - eğer Availability'den hesaplanamadıysa StockAmount'u kullan
                if total_stock == 0:
                    for k in ("StockAmount", "Stock", "StockQty"):
                        if it.get(k) is None:
                            continue
                        try:
                            total_stock = int(it.get(k))
                            break
                        except Exception:
                            total_stock = 0

                # Resim var mı?
                has_picture = it.get("PictureExists", False)

                # Birim
                unit = it.get("UnitType", "")

                # Minimum sipariş miktarı
                min_order = it.get("MinimumOrderAmount", 1)
                
                products.append(
                    NormalizedProduct(
                        site=self.site,
                        stock_code=stock_code,
                        product_name=name,
                        brand=brand,
                        oem_code=oem,
                        price=price,
                        stock=total_stock,
                        list_price=list_price,
                        net_price_without_vat=net_price_without_vat,
                        net_price_with_vat=net_price_with_vat,
                        cost=cost,
                        availability=warehouses if warehouses else None,
                        unit=unit,
                        min_order_quantity=min_order,
                        has_picture=has_picture,
                    )
                )

            return products
        finally:
            self._pw_cleanup()

    def _to_decimal(self, value: Any) -> Decimal | None:
        """Değeri Decimal'e çevirir."""
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except Exception:
            return None
