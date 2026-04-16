"""Otobalaban provider - Refactored version."""

from __future__ import annotations

import json
import logging
import time
from decimal import Decimal
from typing import Any

import httpx

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider
from searchbot.providers.otobalaban.api import OtobalabanApiClient
from searchbot.providers.otobalaban.playwright_handler import PlaywrightHandler

logger = logging.getLogger(__name__)


class OtobalabanProvider(Provider):
    """Otobalaban provider - temizlenmiş ve refactor edilmiş versiyon."""

    site = "otobalaban"

    def __init__(self, http: HttpClient, auth: AuthCache) -> None:
        super().__init__(http)
        self._auth = auth
        self._api_client = OtobalabanApiClient(http, auth, self.site)
        self._playwright: PlaywrightHandler | None = None

    def _get_playwright(self) -> PlaywrightHandler:
        """Playwright handler'ı lazy olarak oluşturur."""
        if self._playwright is None:
            self._playwright = PlaywrightHandler(self._api_client.base_url)
        return self._playwright

    def _cleanup_playwright(self) -> None:
        """Playwright kaynaklarını temizler."""
        if self._playwright is not None:
            self._playwright.cleanup()
            self._playwright = None

    def _apply_dom_product_codes(self, rows: list[dict[str, Any]]) -> None:
        """DOM'dan çıkarılan ürün kodlarını API sonuçlarına uygular."""
        if not settings.otba_use_playwright:
            return

        pw = self._get_playwright()
        if pw._pw_page is None:
            return

        dom_data = pw.extract_warehouse_from_dom()
        codes_by_id = dom_data.get("codesById", {})
        codes_by_pc = dom_data.get("codesByProductCode", {})

        if not codes_by_id and not codes_by_pc:
            # DOM üzerinden kod toplama çok pahalı olabiliyor; yine dene ama süreyi sınırlayıp
            # expected_count ile erken çıkmasını sağla.
            expected = len(rows)
            if expected > 400:
                expected = 400
            codes = pw.collect_stock_codes_via_scroll(max_seconds=25.0, expected_count=expected)
            if not codes:
                return
            for idx, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                if row.get("DOMProductCode"):
                    continue
                if idx < len(codes):
                    row["DOMProductCode"] = str(codes[idx]).strip()
            return

        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("DOMProductCode"):
                continue

            rid = row.get("ID")
            if rid is not None:
                key = str(rid).strip()
                if key in codes_by_id:
                    row["DOMProductCode"] = str(codes_by_id[key]).strip()
                    continue

            pc = row.get("ProductCode")
            if pc:
                key = str(pc).strip()
                if key in codes_by_pc:
                    row["DOMProductCode"] = str(codes_by_pc[key]).strip()
                    continue

    def _search_via_playwright(self, query: str) -> list[dict[str, Any]]:
        """Playwright kullanarak arama yapar."""
        pw = self._get_playwright()
        pw.ensure_logged_in()

        try:
            pw._pw_page.goto(f"{pw.base_url}/web/b2b/search", wait_until="domcontentloaded")
        except Exception:
            pass

        try:
            pw._pw_page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

        captured_rows: list[dict[str, Any]] = []
        search_response_data: dict[str, Any] = {}

        def on_response(resp: Any) -> None:
            try:
                url = resp.url
                if "/Service/JsonService.svc/" not in url:
                    return
                if int(getattr(resp, "status", 0)) != 200:
                    return

                try:
                    j = resp.json()
                except Exception:
                    return

                if "ProductSearch" in url:
                    search_response_data["data"] = j
                    logger.debug("Otobalaban Playwright: captured ProductSearch response")

                rows = self._api_client.parse_remaining_products_response(j)
                if rows:
                    captured_rows.extend(rows)
                    logger.debug("Otobalaban Playwright: captured %s rows from response", len(rows))
            except Exception as e:
                logger.debug("Otobalaban Playwright: response handler error: %s", e)

        try:
            pw._pw_context.on("response", on_response)
        except Exception:
            pass

        try:
            pw.trigger_search(query)
        except Exception as e:
            msg = str(e or "")
            if "Redirected to login" in msg or "Search input not found" in msg:
                try:
                    logger.warning("Otobalaban Playwright: retrying after auth/ui failure: %s", msg)
                except Exception:
                    pass
                try:
                    self._cleanup_playwright()
                except Exception:
                    pass
                pw = self._get_playwright()
                pw.ensure_logged_in()
                try:
                    pw._pw_page.goto(f"{pw.base_url}/web/b2b/search", wait_until="domcontentloaded")
                except Exception:
                    pass
                try:
                    pw._pw_page.wait_for_load_state("domcontentloaded", timeout=10000)
                except Exception:
                    pass
                pw.trigger_search(query)
            else:
                raise

        # Some Playwright builds/bindings (especially when frozen) may not expose wait_for_response.
        # Poll for captured responses instead.
        poll_deadline = time.monotonic() + 20.0
        while time.monotonic() < poll_deadline and not captured_rows and not search_response_data.get("data"):
            try:
                if pw._pw_page is not None and hasattr(pw._pw_page, "wait_for_timeout"):
                    pw._pw_page.wait_for_timeout(250)
                else:
                    time.sleep(0.25)
            except Exception:
                time.sleep(0.25)

        try:
            pw._pw_page.wait_for_selector("datatable-body-row", timeout=15000, state="attached")
            logger.debug("Otobalaban Playwright: datatable rows loaded")
        except Exception as e:
            logger.debug("Otobalaban Playwright: datatable wait failed: %s", e)

        # Give a brief window for RemainingProducts to arrive after the table attaches.
        extra_deadline = time.monotonic() + 3.0
        while time.monotonic() < extra_deadline and not captured_rows:
            try:
                if pw._pw_page is not None and hasattr(pw._pw_page, "wait_for_timeout"):
                    pw._pw_page.wait_for_timeout(200)
                else:
                    time.sleep(0.2)
            except Exception:
                time.sleep(0.2)

        try:
            pw._pw_context.remove_listener("response", on_response)
        except Exception:
            pass

        if captured_rows:
            logger.info("Otobalaban Playwright: using %s captured rows", len(captured_rows))
            try:
                self._apply_dom_product_codes(captured_rows)
            except Exception:
                pass
            return captured_rows

        if search_response_data.get("data"):
            logger.info("Otobalaban Playwright: parsing ProductSearch response")
            try:
                data = search_response_data["data"]
                raw = data.get("ProductSearchResult")
                if raw:
                    payload = json.loads(raw)
                    search_id = int(payload.get("SearchID"))
                    
                    warehouse_id_to_name: dict[int, str] = {}
                    wl = payload.get("WarehouseList")
                    if isinstance(wl, list):
                        for w in wl:
                            if not isinstance(w, dict):
                                continue
                            try:
                                wid = int(w.get("WarehouseID"))
                            except Exception:
                                continue
                            name = str(w.get("ColumnName") or w.get("CartTitle") or "").strip()
                            if name:
                                warehouse_id_to_name[wid] = name
                    
                    inline_rows = payload.get("ResultDetailed") or []
                    
                    if warehouse_id_to_name:
                        for row in inline_rows:
                            if not isinstance(row, dict):
                                continue
                            if row.get("WarehouseStock"):
                                continue
                            ws = self._api_client.warehouse_stock_from_availability(
                                row.get("Availability"), warehouse_id_to_name
                            )
                            if ws:
                                row["WarehouseStock"] = ws
                    
                    if inline_rows:
                        logger.info("Otobalaban Playwright: found %s inline rows", len(inline_rows))
                        try:
                            self._apply_dom_product_codes(inline_rows)
                        except Exception:
                            pass
                        return inline_rows
            except Exception as e:
                logger.warning("Otobalaban Playwright: failed to parse ProductSearch: %s", e)

        logger.warning("Otobalaban Playwright: no data captured, returning empty")
        return []

    def _search_via_api(self, query: str) -> list[dict[str, Any]]:
        """API kullanarak arama yapar."""
        search_id, product_ids, last_even_odd, warehouse_id_to_name, inline_rows = (
            self._api_client.product_search(query)
        )

        if product_ids:
            rows = self._api_client.remaining_products(search_id, product_ids, last_even_odd)
        else:
            rows = inline_rows

        if warehouse_id_to_name:
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if row.get("WarehouseStock"):
                    continue
                ws = self._api_client.warehouse_stock_from_availability(
                    row.get("Availability"), warehouse_id_to_name
                )
                if ws:
                    row["WarehouseStock"] = ws

        return rows

    def _fallback_warehouse_id_to_name(self, rows: list[dict[str, Any]]) -> dict[int, str]:
        """Warehouse ID'lerini isimlere map'ler."""
        ids: set[int] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            av = row.get("Availability")
            if not isinstance(av, list):
                continue
            for a in av:
                if not isinstance(a, dict):
                    continue
                try:
                    wid = int(a.get("WarehouseID"))
                except Exception:
                    continue
                if wid > 0:
                    ids.add(wid)

        if not ids:
            return {}

        common = {1: "DEPO1", 2: "PSA", 3: "DEPO2"}
        out: dict[int, str] = {}
        for wid in sorted(ids):
            if wid in common:
                out[wid] = common[wid]
            else:
                out[wid] = f"DEPO{wid}"
        return out

    def search(self, query: str) -> list[NormalizedProduct]:
        """Otobalaban'da arama yapar."""
        if not settings.otba_validation_code:
            raise RuntimeError("OTBA_VALIDATION_CODE is required")

        rows: list[dict[str, Any]]
        warehouse_id_to_name: dict[int, str] = {}

        try:
            if settings.otba_use_playwright:
                rows = self._search_via_playwright(query)
            else:
                rows = self._search_via_api(query)
        except httpx.HTTPError as e:
            logger.exception("HTTP error")
            raise e
        finally:
            if settings.otba_use_playwright:
                self._cleanup_playwright()

        products: list[NormalizedProduct] = []
        if not warehouse_id_to_name:
            try:
                warehouse_id_to_name = self._fallback_warehouse_id_to_name(rows)
            except Exception:
                warehouse_id_to_name = {}

        for idx, it in enumerate(rows):
            if idx == 0:
                logger.debug("Otobalaban API response fields: %s", list(it.keys()))

            name = str(it.get("Name_PType") or "").strip()
            if not name:
                continue

            list_price = None
            net_price_without_vat = None
            net_price_with_vat = None
            cost = None
            currency = None

            for k in ("Currency", "Cur", "Money"):
                if it.get(k) is None:
                    continue
                try:
                    currency = str(it.get(k) or "").strip() or None
                except Exception:
                    currency = None
                if currency:
                    break
            if not currency:
                currency = "TRY"

            for k in ("ListPrice", "ListPriceWoVAT", "ListPriceWoVat", "ListPriceWVat"):
                if it.get(k) is None:
                    continue
                try:
                    list_price = Decimal(str(it.get(k)))
                except Exception:
                    list_price = None
                if list_price is not None:
                    break

            for k in ("NetPriceWoVat", "NetPriceWithoutVat", "NetPrice", "Price"):
                if it.get(k) is None:
                    continue
                try:
                    net_price_without_vat = Decimal(str(it.get(k)))
                except Exception:
                    net_price_without_vat = None
                if net_price_without_vat is not None:
                    break

            for k in ("NetPriceWVat", "NetPriceWithVat", "VatIncludedPrice"):
                if it.get(k) is None:
                    continue
                try:
                    net_price_with_vat = Decimal(str(it.get(k)))
                except Exception:
                    net_price_with_vat = None
                if net_price_with_vat is not None:
                    break

            for k in ("Cost", "KdvliMaliyet", "KDVliMaliyet", "KdvSizMaliyet", "KDVsizMaliyet"):
                if it.get(k) is None:
                    continue
                try:
                    cost = Decimal(str(it.get(k)))
                except Exception:
                    cost = None
                if cost is not None:
                    break

            discount_rate = None
            for k in ("Discount", "DiscountRate", "Iskonto", "IskontoOrani", "IskontoYuzde"):
                if it.get(k) is None:
                    continue
                try:
                    discount_rate = Decimal(str(it.get(k)))
                except Exception:
                    discount_rate = None
                if discount_rate is not None:
                    break

            price = net_price_without_vat

            stock = None
            if it.get("StockAmount") is not None:
                try:
                    stock = int(it.get("StockAmount"))
                except Exception:
                    stock = None

            warehouse_stock = it.get("WarehouseStock")

            if (not warehouse_stock) and warehouse_id_to_name:
                ws = self._api_client.warehouse_stock_from_availability(
                    it.get("Availability"), warehouse_id_to_name
                )
                if ws:
                    warehouse_stock = ws
                    it["WarehouseStock"] = ws

            if idx == 0:
                logger.debug("Otobalaban first product WarehouseStock from API: %s", warehouse_stock)

            api_warehouse_stock = it.get("WarehouseStock")
            if api_warehouse_stock and isinstance(api_warehouse_stock, list):
                warehouse_stock = api_warehouse_stock

            oem_code = str(it.get("OemNr") or it.get("OemCode") or it.get("OEM") or "").strip() or None

            stock_code = str(it.get("DOMProductCode") or "").strip()
            if not stock_code:
                for k in ("SupplierNr", "StockCode", "StokKodu", "Code"):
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
                pc = str(it.get("ProductCode") or "").strip()
                if pc:
                    stock_code = pc
            if not stock_code and oem_code:
                stock_code = str(oem_code)

            image_url = None
            if it.get("PictureExists") or it.get("PictureState") == 1:
                image_url = "available"

            products.append(
                NormalizedProduct(
                    site=self.site,
                    product_name=name,
                    brand=it.get("Brand"),
                    oem_code=oem_code,
                    stock_code=stock_code or None,
                    price=price,
                    stock=stock,
                    list_price=list_price,
                    net_price_without_vat=net_price_without_vat,
                    net_price_with_vat=net_price_with_vat,
                    cost=cost,
                    discount_rate=discount_rate,
                    currency=currency,
                    warehouse_stock=warehouse_stock if warehouse_stock else None,
                    image_url=image_url,
                )
            )

        return products
