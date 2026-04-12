from __future__ import annotations

import logging
import re
import atexit
import time
from decimal import Decimal
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider

logger = logging.getLogger(__name__)


class DegaProvider(Provider):
    site = "dega"

    def __init__(self, http: HttpClient, auth: object | None = None) -> None:
        super().__init__(http)
        self._base = settings.dega_base_url.rstrip("/")
        self._pw = None
        self._pw_context = None
        self._pw_page = None
        atexit.register(self._pw_cleanup)

    def _pw_cleanup(self) -> None:
        try:
            if self._pw_page is not None:
                try:
                    self._pw_page.close()
                except Exception:
                    pass
            if self._pw_context is not None:
                try:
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

    def _looks_like_login_page(self, html: str) -> bool:
        low = (html or "").lower()
        return ("/login" in low or "login" in low) and "password" in low

    def _pw_cookie_header(self) -> str:
        assert self._pw_context is not None
        cookies = self._pw_context.cookies()
        parts: list[str] = []
        for c in cookies:
            name = c.get("name")
            value = c.get("value")
            if not name or value is None:
                continue
            parts.append(f"{name}={value}")
        return "; ".join(parts)

    def _pw_click_stock_filter(self) -> None:
        """Click the stock filter button to show only in-stock items."""
        if self._pw_page is None:
            return
        
        try:
            # Click the filters button first
            filters_clicked = self._pw_page.evaluate(
                """() => {
                  const filterBtn = document.querySelector('.filters-button');
                  if (filterBtn) {
                    filterBtn.click();
                    return true;
                  }
                  return false;
                }"""
            )
            if filters_clicked:
                logger.debug("DEGA Playwright: clicked filters button")
                time.sleep(1)
                
                # Now click the stock filter option ("Stokta Olanlar" or similar)
                stock_clicked = self._pw_page.evaluate(
                    """() => {
                      // Look for stock filter checkbox/radio
                      const labels = Array.from(document.querySelectorAll('label'));
                      for (const label of labels) {
                        const text = label.innerText.toLowerCase();
                        if (text.includes('stokta olan') || text.includes('mevcut')) {
                          label.click();
                          return true;
                        }
                      }
                      // Fallback: look for input with stock-related attributes
                      const inputs = Array.from(document.querySelectorAll('input[type="checkbox"], input[type="radio"]'));
                      for (const input of inputs) {
                        const id = (input.id || '').toLowerCase();
                        const name = (input.name || '').toLowerCase();
                        if (id.includes('stock') || id.includes('stok') || name.includes('stock') || name.includes('stok')) {
                          input.click();
                          return true;
                        }
                      }
                      return false;
                    }"""
                )
                if stock_clicked:
                    logger.debug("DEGA Playwright: clicked stock filter")
                    time.sleep(1)
        except Exception as e:
            logger.debug("DEGA Playwright: failed to click stock filter: %s", e)

    def _pw_ensure_logged_in(self) -> str:
        """Ensure we have a valid logged-in session via Playwright, return Cookie header string."""
        if not settings.dega_username or not settings.dega_password:
            raise RuntimeError("DEGA_USERNAME and DEGA_PASSWORD are required for Playwright auto-login")

        if self._pw_page is not None and self._pw_context is not None:
            return self._pw_cookie_header()

        pw = sync_playwright().start()
        self._pw = pw
        context = pw.chromium.launch_persistent_context(
            user_data_dir=settings.dega_playwright_profile_dir,
            headless=settings.dega_playwright_headless,
        )
        page = context.pages[0] if context.pages else context.new_page()

        # Navigate to a known page; if session is still valid it may already be logged in.
        page.goto(f"{self._base}/productsearch?groupId=1", wait_until="domcontentloaded")

        # If redirected to login, fill credentials.
        deadline = time.time() + settings.dega_playwright_login_timeout_seconds
        while time.time() < deadline:
            try:
                cur_url = str(getattr(page, "url", "") or "")
            except Exception:
                cur_url = ""

            if "/login" not in cur_url:
                # Not on login page. Consider ourselves logged in.
                self._pw_context = context
                self._pw_page = page
                return self._pw_cookie_header()

            # Try to fill login form. Input names/ids appear randomized; use visible inputs by placeholder.
            try:
                filled = page.evaluate(
                    """({ username, password }) => {
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        const style = window.getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                      };

                      const byPlaceholder = (type, re) => {
                        const els = Array.from(document.querySelectorAll(`input${type ? `[type='${type}']` : ''}`)).filter(vis);
                        return els.find(i => re.test((i.getAttribute('placeholder')||'').toLowerCase())) || null;
                      };

                      const user = byPlaceholder('', /kullan(ı|i)c(ı|i)\s*ad(ı|i)/);
                      const pass = byPlaceholder('password', /şifre|sifre/);

                      if (user && username) {
                        user.focus();
                        user.value = username;
                        user.dispatchEvent(new Event('input', { bubbles: true }));
                        user.dispatchEvent(new Event('change', { bubbles: true }));
                      }
                      if (pass && password) {
                        pass.focus();
                        pass.value = password;
                        pass.dispatchEvent(new Event('input', { bubbles: true }));
                        pass.dispatchEvent(new Event('change', { bubbles: true }));
                      }

                      const okUser = !!(user && user.value);
                      const okPass = !!(pass && pass.value);

                      // Prefer submitting the form that contains the password field.
                      const form = (pass && pass.closest('form')) || (user && user.closest('form'));
                      if (form) {
                        if (form.requestSubmit) form.requestSubmit(); else form.submit();
                      } else {
                        const btn = Array.from(document.querySelectorAll('button[type=submit], input[type=submit]')).filter(vis)[0];
                        if (btn) btn.click();
                      }

                      return { okUser, okPass, hasForm: !!form, userId: user ? user.id : null, passId: pass ? pass.id : null };
                    }""",
                    {"username": str(settings.dega_username), "password": str(settings.dega_password)},
                )
                logger.debug("DEGA Playwright: login fill result=%s", filled)
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
            except Exception:
                pass

            time.sleep(1)

        raise RuntimeError("DEGA Playwright login timed out")

    def _pw_login_with_retries(self, attempts: int = 3) -> str:
        last_exc: Exception | None = None
        for i in range(1, max(1, int(attempts)) + 1):
            try:
                if i > 1:
                    logger.warning("DEGA: Playwright login retry %s/%s", i, attempts)
                return self._pw_ensure_logged_in()
            except Exception as exc:
                last_exc = exc
                try:
                    self._pw_cleanup()
                except Exception:
                    pass
                time.sleep(1)
        raise RuntimeError(f"DEGA Playwright login failed after {attempts} attempts: {last_exc}")

    def _default_headers(self) -> dict[str, str]:
        ua = (
            settings.dega_user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        headers: dict[str, str] = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": ua,
        }
        if settings.dega_cookie:
            headers["Cookie"] = settings.dega_cookie
        return headers

    def _headers_with_cookie(self, cookie: str | None) -> dict[str, str]:
        headers = self._default_headers()
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _search_url(self, query: str, stock_filter: bool = True) -> str:
        # The UI uses a GET form: /productsearch?groupId=1 with name=key
        # Using groupId=1 ("Tüm Ürünler") is the safest default.
        # manuRadio=10 is "Mevcut Olanlar" (in-stock only) checkbox
        q = query.strip()
        url = f"{self._base}/productsearch?groupId=1&key={quote_plus(q)}"
        if stock_filter:
            url += "&manuRadio=10"
        return url

    def _search_url_page(self, query: str, page: int) -> str:
        base = self._search_url(query)
        if page <= 1:
            return base
        # Common pagination pattern used by many MVC templates.
        return f"{base}&page={page}"

    def _extract_page_numbers(self, html: str) -> list[int]:
        soup = BeautifulSoup(html, "html.parser")
        pages: set[int] = set()
        for a in soup.select("a[href*='page=']"):
            href = a.get("href") or ""
            m = re.search(r"[?&]page=(\d+)", href)
            if not m:
                continue
            try:
                pages.add(int(m.group(1)))
            except Exception:
                continue
        return sorted(pages)

    def _parse_price(self, text: str | None) -> Decimal | None:
        if not text:
            return None
        cleaned = (
            text.replace("\xa0", " ")
            .replace("₺", "")
            .replace("TL", "")
            .strip()
        )
        cleaned = re.sub(r"\s+", " ", cleaned)
        # Keep only first token that looks numeric
        m = re.search(r"(\d{1,3}(?:\.\d{3})*(?:,\d+)?|\d+(?:,\d+)?)", cleaned)
        if not m:
            return None
        num = m.group(1).replace(".", "").replace(",", ".")
        try:
            return Decimal(num)
        except Exception:
            return None

    def _parse_stock(self, text: str | None) -> int | None:
        if not text:
            return None
        
        # "Var" kelimesi varsa stok var demektir ama miktarı bilmiyoruz - None dön
        text_lower = text.lower().strip()
        if text_lower == "var" or "var" in text_lower:
            return None
        
        # Sadece rakamları al
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits:
            return None
        try:
            return int(digits)
        except Exception:
            return None

    def _row_texts(self, tr: Any) -> list[str]:
        tds = tr.find_all("td")
        out: list[str] = []
        for td in tds:
            txt = td.get_text(" ", strip=True)
            if txt:
                out.append(txt)
        return out

    def _parse_products(self, html: str) -> list[NormalizedProduct]:
        soup = BeautifulSoup(html, "html.parser")

        rows: list[NormalizedProduct] = []
        for tr in soup.select("tbody tr.contextSearchRow"):
            # Example: <tr ... product-code=ALF0714003>
            oem_code = tr.get("product-code") or tr.get("product_code") or tr.get("data-product-code")
            if isinstance(oem_code, list):
                oem_code = oem_code[0] if oem_code else None

            # Price: there are multiple <div class="divPrice">..</div> cells; take first numeric.
            price = None
            for div in tr.select("div.divPrice"):
                price = self._parse_price(div.get_text(" ", strip=True))
                if price is not None:
                    break

            # Extract warehouse headers from table header (İST. AV., İST. HD., ADN, ANK, ERZ, İZM)
            warehouse_headers = []
            table = tr.find_parent("table")
            if table:
                header_row = table.find("thead")
                if header_row:
                    for th in header_row.find_all("th"):
                        th_text = th.get_text(strip=True)
                        # Warehouse columns: İST. AV., İST. HD., ADN, ANK, ERZ, İZM
                        if th_text and len(th_text) <= 10 and not any(x in th_text for x in ["Kodu", "Adı", "MARKA", "Üretici", "Orjinal", "İskonto", "Fiyat", "KDV"]):
                            warehouse_headers.append(th_text)

            # Stock: extract from warehouse columns and map to warehouse names
            stock = None
            warehouse_stock = []
            try:
                tds = tr.find_all("td")
                nums = []
                # Try to map warehouse columns (typically columns 8-13 based on header structure)
                warehouse_start_idx = 8  # After Kodu, Adı, MARKA, Üretici, Orjinal Kod, Camera
                for i, td in enumerate(tds):
                    # Sadece depo kolonlarını kontrol et (warehouse_start_idx'ten sonra)
                    if i < warehouse_start_idx:
                        continue
                    
                    # Badge içindeki değeri al - "Var", "0", "1", "35" gibi
                    badge = td.find("span", class_=lambda x: x and "badge" in x)
                    if badge:
                        badge_text = badge.get_text(strip=True)
                        v = self._parse_stock(badge_text)
                        if v is not None and v > 0:
                            nums.append(v)
                            # Map to warehouse if in warehouse column range
                            warehouse_idx = i - warehouse_start_idx
                            if 0 <= warehouse_idx < len(warehouse_headers):
                                warehouse_stock.append({
                                    "warehouse": warehouse_headers[warehouse_idx],
                                    "stock": v
                                })
                
                if nums:
                    # Total stock is sum of all warehouse stocks
                    stock = sum(nums)
            except Exception:
                stock = None

            # Product name / brand: we need a stable selector. Best-effort for now.
            texts = self._row_texts(tr)
            product_name = None
            brand = None
            if texts:
                # Often the first meaningful text contains code/brand/name. If code exists, skip it.
                for t in texts:
                    if oem_code and t.strip() == str(oem_code).strip():
                        continue
                    # Skip price-like strings
                    if "₺" in t or re.search(r"\d+\.\d{3},\d+", t) or re.search(r"\d+,\d+", t):
                        continue
                    product_name = t
                    break

            if not product_name:
                # Without a name we can't normalize properly; keep OEM code as a fallback.
                product_name = str(oem_code) if oem_code else None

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
                    oem_code=str(oem_code) if oem_code else None,
                    price=price,
                    stock=stock,
                    warehouse_stock=warehouse_stock,
                )
            )

        return rows

    def search(self, query: str) -> list[NormalizedProduct]:
        # Cookie mode kullan - URL parametresi ile stok filtresi (manuRadio=10)
        try:
            cookie = settings.dega_cookie
            headers = self._headers_with_cookie(cookie)
            
            logger.info(f"DEGA: Searching with stock filter (manuRadio=10)...")
            resp = self.http.get(self._search_url_page(query, 1), headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(f"DEGA productsearch fetch failed: {resp.status_code}")
            
            if self._looks_like_login_page(resp.text):
                # Playwright ile login dene (sadece cookie expire olduysa)
                if settings.dega_use_playwright:
                    try:
                        logger.warning("DEGA: Cookie expired, trying Playwright login...")
                        cookie = self._pw_login_with_retries(attempts=3)
                        headers = self._headers_with_cookie(cookie)
                        resp = self.http.get(self._search_url_page(query, 1), headers=headers)
                        if resp.status_code >= 400:
                            raise RuntimeError(f"DEGA productsearch fetch failed after login: {resp.status_code}")
                        if self._looks_like_login_page(resp.text):
                            raise RuntimeError("DEGA auto-login did not establish a valid session")
                    except Exception as exc:
                        logger.warning("DEGA Playwright login failed; skipping DEGA: %s", exc)
                        return []
                else:
                    logger.warning(
                        "DEGA session is not logged in (got login page). Update DEGA_COOKIE or enable DEGA_USE_PLAYWRIGHT."
                    )
                    return []

            all_rows = list(self._parse_products(resp.text))
            if not all_rows:
                logger.warning("DEGA parse returned 0 rows for query '%s' (page 1)", query)
                return []

            # Try to discover pagination.
            discovered_pages = self._extract_page_numbers(resp.text)
            max_pages = max(1, int(settings.dega_max_pages or 1))
            pages_to_visit = [p for p in discovered_pages if 2 <= p <= max_pages]
            if not pages_to_visit:
                # Fallback: attempt sequential pages until empty.
                pages_to_visit = list(range(2, max_pages + 1))

            for page_no in pages_to_visit:
                page_resp = self.http.get(self._search_url_page(query, page_no), headers=headers)
                if page_resp.status_code >= 400:
                    logger.warning("DEGA page %s fetch failed: %s", page_no, page_resp.status_code)
                    break
                if self._looks_like_login_page(page_resp.text):
                    logger.warning("DEGA page %s looks like login page; cookie may be expired", page_no)
                    if settings.dega_use_playwright:
                        try:
                            cookie = self._pw_login_with_retries(attempts=3)
                        except Exception as exc:
                            logger.warning("DEGA Playwright re-login failed; stopping DEGA pagination: %s", exc)
                            break
                        headers = self._headers_with_cookie(cookie)
                        page_resp = self.http.get(self._search_url_page(query, page_no), headers=headers)
                        if self._looks_like_login_page(page_resp.text):
                            break
                    else:
                        break
                page_rows = self._parse_products(page_resp.text)
                if not page_rows:
                    # If sequential mode, stop early when empty.
                    if not discovered_pages:
                        break
                    continue
                all_rows.extend(page_rows)

            return all_rows
        finally:
            if settings.dega_use_playwright:
                try:
                    self._pw_cleanup()
                except Exception:
                    pass
