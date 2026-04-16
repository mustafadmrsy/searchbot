from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections import deque
from decimal import Decimal
from io import BytesIO
from typing import Iterable

import httpx
from bs4 import BeautifulSoup
from openpyxl import load_workbook

from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider

logger = logging.getLogger(__name__)


class AkSayProvider(Provider):
    site = "aksay"

    def __init__(self, http: HttpClient, auth: object | None = None) -> None:
        super().__init__(http)
        self._base = settings.aksay_base_url.rstrip("/")

    def _slugify(self, value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value)
        ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
        lowered = ascii_only.lower()
        replaced = re.sub(r"\s+", "-", lowered)
        cleaned = re.sub(r"[^a-z0-9-_]", "", replaced)
        return cleaned or "arama"

    def _page_url(self, query: str) -> str:
        slug = self._slugify(query)
        # Don't add radio=2 here - will be added in search() method to avoid URL issues
        return f"{self._base}/urunler/__key__{slug}/"

    def _default_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "*/*",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Connection": "keep-alive",
            "User-Agent": settings.aksay_user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "X-Requested-With": "XMLHttpRequest",
        }
        if settings.aksay_search_referer:
            headers["Referer"] = settings.aksay_search_referer
        return headers

    def _cookie_header(self) -> str:
        parts: list[str] = []
        if settings.aksay_csrf_token:
            parts.append(f"csrftoken={settings.aksay_csrf_token}")
        if settings.aksay_sessionid:
            parts.append(f"sessionid={settings.aksay_sessionid}")
        return "; ".join(parts)

    def _parse_products(self, html: str) -> list[NormalizedProduct]:
        soup = BeautifulSoup(html, "html.parser")
        rows = []
        for tr in soup.select("tr.trProducts"):
            name_td = tr.find("td", attrs={"name": "URUNADI"})
            brand_span = name_td.find("span", style=lambda s: s and "font-weight: bold" in s) if name_td else None
            brand = brand_span.get_text(strip=True) if brand_span else None
            name_span = None
            if name_td:
                for span in name_td.find_all("span"):
                    ng_init = span.get("ng-init")
                    if ng_init and "Products" in ng_init:
                        name_span = span
                        break
            product_name = name_span.get_text(strip=True) if name_span else None
            oem_code_span = name_td.find("span", class_="StockCode") if name_td else None
            oem_code = oem_code_span.get_text(strip=True) if oem_code_span else None

            currency = None
            unit_price = None
            discount_rate = None
            vat_included_price = None

            unit_td = tr.find("td", attrs={"name": "BIRIMFIYAT"})
            if unit_td:
                unit_txt = unit_td.get_text(" ", strip=True)
                if unit_txt:
                    currency = self._guess_currency(unit_txt)
                    unit_price = self._parse_price(unit_txt)

            size_td = tr.find("td", attrs={"name": "SIZEOZEL"})
            if size_td:
                size_txt = size_td.get_text(" ", strip=True)
                if size_txt:
                    if currency is None:
                        currency = self._guess_currency(size_txt)
                    discount_rate = self._parse_discount_rate(size_txt)

            fx_prices: dict[str, Decimal] = {}
            price_td = tr.find("td", attrs={"name": "FIYAT"}) or tr.find("td", attrs={"name": "Fiyat"})
            price_txt = price_td.get_text("\n", strip=True) if price_td else None

            main_try_price = None
            if price_txt:
                # Example lines: "992,34 TL" then "18,82 EUR" then "22,19 USD"
                for line in [x.strip() for x in price_txt.split("\n") if x.strip()]:
                    cur = self._guess_currency(line)
                    val = self._parse_price(line)
                    if val is None:
                        continue
                    if cur == "TRY" and main_try_price is None:
                        main_try_price = val
                    elif cur in ("EUR", "USD", "TRY"):
                        fx_prices[cur] = val

            discounted_td = tr.find("td", attrs={"name": "SIZEOZEL"})
            discounted_span = (
                discounted_td.find("span", id=lambda s: s and s.startswith("id_DiscountedPrice"))
                if discounted_td
                else None
            )
            discounted_txt = discounted_span.get_text(strip=True) if discounted_span else None

            # Prefer main TRY price from FIYAT cell; otherwise fall back to discounted/parsed text.
            price = main_try_price
            if price is None:
                price = self._parse_price(discounted_txt or (price_txt or ""))
            if currency is None:
                currency = "TRY" if main_try_price is not None else self._guess_currency(discounted_txt or price_txt or "")

            kdv_td = tr.find("td", attrs={"name": "KDVDAHIL"}) or tr.find("td", attrs={"name": "KDVDHIL"})
            if kdv_td:
                kdv_txt = kdv_td.get_text(" ", strip=True)
                if kdv_txt:
                    vat_included_price = self._parse_price(kdv_txt)

            stock_td = tr.find("td", attrs={"name": "MIKTAR"})
            stock_p = stock_td.find("p", class_="blackBold") if stock_td else None
            stock = self._parse_stock(stock_p.get_text(strip=True) if stock_p else None)

            # Extract warehouse stocks from DEPOLAR td (radio buttons with labels)
            warehouse_stock = []
            depolar_td = tr.find("td", attrs={"name": "DEPOLAR"}) or tr.find("td", attrs={"name": "Depolar"})
            if depolar_td:
                # Find all radio inputs with name="stock"
                for radio_input in depolar_td.find_all("input", type="radio"):
                    label_for = radio_input.get("id")
                    if label_for:
                        # Find corresponding label
                        label = depolar_td.find("label", attrs={"for": label_for})
                        if label:
                            # Get full label text including nested spans
                            label_text = label.get_text(" ", strip=True)
                            # Extract warehouse name and stock: "İZMİR DEPO 1470"
                            # Try to find bold number (stock amount)
                            bold_span = label.find("span", style=lambda s: s and "font-weight: bold" in s)
                            if not bold_span:
                                bold_span = label.find("span")
                            
                            if bold_span:
                                stock_text = bold_span.get_text(strip=True)
                                stock_amount = None
                                try:
                                    digits = "".join(ch for ch in stock_text if ch.isdigit())
                                    if digits:
                                        stock_amount = int(digits)
                                    elif "20+" in stock_text:
                                        stock_amount = 20
                                except Exception:
                                    stock_amount = None

                                if stock_amount is not None:
                                    warehouse_name = label_text.replace(stock_text, " ").strip()
                                    warehouse_name = " ".join(warehouse_name.split())
                                    if stock_amount > 0 and warehouse_name:
                                        warehouse_stock.append({"warehouse": warehouse_name, "stock": stock_amount})
                            else:
                                # Fallback: split by last space
                                parts = label_text.rsplit(maxsplit=1)
                                if len(parts) == 2:
                                    warehouse_name = parts[0]
                                    try:
                                        digits = "".join(ch for ch in str(parts[1]) if ch.isdigit())
                                        stock_amount = int(digits) if digits else (20 if "20+" in str(parts[1]) else 0)
                                        if stock_amount > 0:
                                            warehouse_stock.append({"warehouse": warehouse_name, "stock": stock_amount})
                                    except Exception:
                                        pass

            if not product_name:
                continue
            # Skip products without stock (null or 0)
            if stock is None or stock <= 0:
                continue
            
            rows.append(
                NormalizedProduct(
                    site=self.site,
                    product_name=product_name,
                    brand=brand,
                    oem_code=oem_code,
                    price=price,
                    currency=currency,
                    unit_price=unit_price,
                    discount_rate=discount_rate,
                    vat_included_price=vat_included_price,
                    fx_prices=fx_prices if fx_prices else None,
                    stock=stock,
                    warehouse_stock=warehouse_stock,
                )
            )
        return rows

    def _guess_currency(self, text: str) -> str | None:
        t = (text or "").upper()
        if "EUR" in t or "€" in t:
            return "EUR"
        if "USD" in t or "$" in t:
            return "USD"
        if "TRY" in t or "TL" in t or "₺" in t:
            return "TRY"
        return None

    def _parse_discount_rate(self, text: str) -> Decimal | None:
        if not text:
            return None
        t = text.replace("%", " ")
        m = re.search(r"(\d{1,3}(?:[\.,]\d{1,2})?)\s*(?:iskonto|indirim)", t, flags=re.IGNORECASE)
        if not m:
            return None
        raw = (m.group(1) or "").strip().replace(".", "").replace(",", ".")
        try:
            return Decimal(raw)
        except Exception:
            return None

    def _extract_page_numbers(self, soup: BeautifulSoup) -> list[int]:
        pages: set[int] = set()
        for anchor in soup.select("ul.pagination a[href*='?page=']"):
            href = anchor.get("href") or ""
            match = re.search(r"[?&]page=(\d+)", href)
            if match:
                try:
                    pages.add(int(match.group(1)))
                except ValueError:
                    continue
        return sorted(pages)

    def _parse_price(self, text: str | None) -> Decimal | None:
        if not text:
            return None
        cleaned = text.split()[0].replace(".", "").replace(",", ".")
        try:
            return Decimal(cleaned)
        except Exception:
            return None

    def _parse_stock(self, text: str | None) -> int | None:
        if not text:
            return None
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits:
            if "20+" in text:
                return 20
            return None
        try:
            return int(digits)
        except Exception:
            return None

    def search(self, query: str) -> list[NormalizedProduct]:
        if not settings.aksay_sessionid or not settings.aksay_csrf_token:
            raise RuntimeError("AKSAY_SESSIONID and AKSAY_CSRF_TOKEN must be set in .env")
        page_url = self._page_url(query)
        # Add stock filter parameter to show only in-stock items
        page_url_with_filter = f"{page_url}?radio=2"
        headers = self._default_headers()
        cookies = self._cookie_header()
        if cookies:
            headers["Cookie"] = cookies
        resp = self.http.get(page_url_with_filter, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"Ak-Say page fetch failed: {resp.status_code}")
        soup = BeautifulSoup(resp.text, "html.parser")
        csrf_input = soup.find("input", {"name": "csrfmiddlewaretoken"})
        csrf_token = csrf_input["value"] if csrf_input else settings.aksay_csrf_token
        if not csrf_token:
            raise RuntimeError("Ak-Say csrf token not found")

        # Skip Excel export when using stock filter - it causes 500 errors
        # Use HTML pagination instead (faster and more reliable with filters)

        first_page_rows = self._parse_products(resp.text)
        all_rows = list(first_page_rows)
        if first_page_rows:
            logger.info("Ak-Say HTML parse produced %d rows (page 1)", len(first_page_rows))

        first_page_soup = BeautifulSoup(resp.text, "html.parser")
        visited_pages: set[int] = {1}
        pages_to_visit: deque[int] = deque()
        for page_no in self._extract_page_numbers(first_page_soup):
            if page_no > 1 and page_no <= settings.aksay_max_pages and page_no not in pages_to_visit:
                pages_to_visit.append(page_no)

        # Fetch pages in parallel batches for much faster performance
        async def fetch_page(client: httpx.AsyncClient, page_no: int) -> tuple[int, str | None]:
            page_url_with_param = f"{page_url}?radio=2&page={page_no}"
            try:
                resp = await client.get(page_url_with_param, headers=headers)
                if resp.status_code >= 400:
                    logger.warning("Ak-Say page %s returned %s", page_no, resp.status_code)
                    return (page_no, None)
                return (page_no, resp.text)
            except httpx.HTTPError as exc:
                logger.warning("Ak-Say page %s fetch failed: %s", page_no, exc)
                return (page_no, None)

        async def fetch_batch(client: httpx.AsyncClient, page_numbers: list[int]) -> list[tuple[int, str | None]]:
            tasks = [fetch_page(client, pn) for pn in page_numbers]
            return await asyncio.gather(*tasks)

        async def run_pagination() -> list[NormalizedProduct]:
            timeout = httpx.Timeout(settings.request_timeout_seconds)
            limits = httpx.Limits(max_connections=30, max_keepalive_connections=30)
            async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
                max_pages = int(getattr(settings, "aksay_max_pages", 10) or 10)
                if max_pages < 1:
                    max_pages = 1
                if max_pages > 10:
                    max_pages = 10
                # Process pages in batches of 30 for maximum speed (complete in <1 min)
                batch_size = 30
                while pages_to_visit:
                    batch: list[int] = []
                    for _ in range(batch_size):
                        if not pages_to_visit:
                            break
                        page_no = pages_to_visit.popleft()
                        if page_no in visited_pages:
                            continue
                        if page_no > max_pages:
                            continue
                        batch.append(page_no)

                    if not batch:
                        break

                    try:
                        results = await fetch_batch(client, batch)
                    except Exception as exc:
                        logger.warning("Ak-Say batch fetch failed: %s", exc)
                        continue

                    for page_no, html in results:
                        if html is None:
                            continue

                        visited_pages.add(page_no)
                        page_rows = self._parse_products(html)
                        if page_rows:
                            logger.info("Ak-Say HTML parse produced %d rows (page %s)", len(page_rows), page_no)
                            all_rows.extend(page_rows)

                        page_soup = BeautifulSoup(html, "html.parser")
                        for extra_page in self._extract_page_numbers(page_soup):
                            if (
                                extra_page > 1
                                and extra_page <= max_pages
                                and extra_page not in visited_pages
                                and extra_page not in pages_to_visit
                            ):
                                pages_to_visit.append(extra_page)

            return all_rows

        try:
            all_rows = asyncio.run(run_pagination())
        except Exception as exc:
            logger.warning("Ak-Say pagination failed: %s", exc)

        if not all_rows:
            logger.warning("Ak-Say parse returned 0 rows for query '%s'", query)
        return all_rows

    def _parse_workbook(self, content: bytes) -> list[NormalizedProduct]:
        try:
            wb = load_workbook(BytesIO(content), data_only=True)
        except Exception as exc:
            logger.error("Ak-Say workbook load failed: %s", exc)
            return []
        ws = wb.active
        rows: list[NormalizedProduct] = []
        header_row: Iterable[str] | None = None
        header_map: dict[str, int] = {}
        for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if idx == 1:
                header_row = [str(cell).strip() if cell else "" for cell in row]
                for pos, name in enumerate(header_row):
                    header_map[name.lower()] = pos
                continue
            product_name = self._cell_str(row, header_map, "ürün adı")
            if not product_name:
                continue
            brand = self._cell_str(row, header_map, "marka")
            oem_code = self._cell_str(row, header_map, "stok kodu")
            price = self._cell_decimal(row, header_map, "size özel") or self._cell_decimal(row, header_map, "fiyat")
            stock = self._cell_int(row, header_map, "stok") or 0
            rows.append(
                NormalizedProduct(
                    site=self.site,
                    product_name=product_name,
                    brand=brand,
                    oem_code=oem_code,
                    price=price,
                    stock=stock,
                )
            )
        return rows

    def _cell_str(self, row: tuple, header_map: dict[str, int], key: str) -> str | None:
        pos = header_map.get(key.lower())
        if pos is None or pos >= len(row):
            return None
        value = row[pos]
        if value is None:
            return None
        return str(value).strip()

    def _cell_decimal(self, row: tuple, header_map: dict[str, int], key: str) -> Decimal | None:
        value = self._cell_str(row, header_map, key)
        if value is None:
            return None
        value = value.replace(".", "").replace(",", ".")
        try:
            return Decimal(value)
        except Exception:
            return None

    def _cell_int(self, row: tuple, header_map: dict[str, int], key: str) -> int | None:
        value = self._cell_str(row, header_map, key)
        if value is None:
            return None
        digits = "".join(ch for ch in value if ch.isdigit())
        if not digits:
            return None
        try:
            return int(digits)
        except Exception:
            return None
