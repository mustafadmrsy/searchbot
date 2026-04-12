from __future__ import annotations

import logging
import re
from decimal import Decimal

from bs4 import BeautifulSoup

from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider

logger = logging.getLogger(__name__)


class OnlineParcaProvider(Provider):
    site = "onlineparca"

    def __init__(self, http: HttpClient, auth: object | None = None) -> None:
        super().__init__(http)
        self._base = settings.onlineparca_base_url.rstrip("/")

    def _default_headers(self) -> dict[str, str]:
        return {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Connection": "keep-alive",
            "User-Agent": settings.onlineparca_user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        }

    def _parse_try_decimal(self, value: str | None) -> Decimal | None:
        if not value:
            return None
        t = str(value)
        t = t.replace("\u00a0", " ").strip()
        t = t.replace("₺", "").replace("TL", "").strip()
        t = re.sub(r"\(.*?\)", "", t).strip()  # remove (+KDV) etc
        if not t:
            return None
        # Turkish format: 25.626,01
        t = t.replace(".", "").replace(",", ".")
        t = re.sub(r"[^0-9.\-]", "", t)
        if not t:
            return None
        try:
            return Decimal(t)
        except Exception:
            return None

    def _extract_verification_token(self, html: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        inp = soup.select_one("input[name='__RequestVerificationToken']")
        if not inp:
            return None
        token = (inp.get("value") or "").strip()
        return token or None

    def _ensure_logged_in(self) -> None:
        username = (settings.onlineparca_username or "").strip()
        password = (settings.onlineparca_password or "").strip()
        if not username or not password:
            raise RuntimeError("OnlineParca credentials missing: set ONLINEPARCA_USERNAME and ONLINEPARCA_PASSWORD")

        # Quick check: if we can load /search without being redirected to /login, assume logged in.
        try:
            r = self.http.get(f"{self._base}/search", headers=self._default_headers())
            if "/login" not in str(r.url) and "ico-login" not in (r.text or ""):
                return
        except Exception:
            pass

        login_url = f"{self._base}/login?returnUrl=%2F"
        r = self.http.get(login_url, headers=self._default_headers())
        token = self._extract_verification_token(r.text)
        if not token:
            raise RuntimeError("OnlineParca: __RequestVerificationToken not found on login page")

        form = {
            "Username": username,
            "Password": password,
            "RememberMe": "true",
            "__RequestVerificationToken": token,
        }

        headers = self._default_headers()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["Origin"] = self._base
        headers["Referer"] = login_url

        pr = self.http.post(login_url, data=form, headers=headers)

        # Some NopCommerce installs require accepting cookie law (optional).
        try:
            if pr.status_code in (200, 302):
                self.http.post(
                    f"{self._base}/eucookielawaccept",
                    data={"__RequestVerificationToken": token},
                    headers=headers,
                )
        except Exception:
            pass

        # Validate login
        chk = self.http.get(f"{self._base}/search", headers=self._default_headers())
        if "/login" in str(chk.url) or "ico-login" in (chk.text or ""):
            raise RuntimeError("OnlineParca: login failed (still seeing login page)")

    def _parse_products(self, html: str) -> list[NormalizedProduct]:
        soup = BeautifulSoup(html, "html.parser")
        out: list[NormalizedProduct] = []

        for tr in soup.select("table.cart tbody tr"):
            sku = None
            sku_div = tr.select_one("td.sku .mobim-product-sku")
            if sku_div:
                sku = sku_div.get_text(" ", strip=True) or None

            name = None
            name_h3 = tr.select_one("td.sku .mobim-product-name h3")
            if name_h3:
                name = name_h3.get_text(" ", strip=True) or None

            brand = None
            img = tr.select_one("td.product-picture img")
            if img:
                brand = (img.get("alt") or img.get("title") or "").strip() or None

            list_price = None
            list_price_span = tr.select_one("td.mobim-unit-price span.old-price")
            if list_price_span:
                list_price = self._parse_try_decimal(list_price_span.get_text(" ", strip=True))

            price = None
            price_span = tr.select_one("td.mobim-price span.actual-price")
            if price_span:
                price = self._parse_try_decimal(price_span.get_text(" ", strip=True))

            stock_text = (tr.get_text(" ", strip=True) or "").lower()
            stock: int | None = None
            if "stokta var" in stock_text:
                stock = 1
            elif "stokta yok" in stock_text:
                stock = 0

            if not name and not sku:
                continue

            out.append(
                NormalizedProduct(
                    site=self.site,
                    product_name=name or (sku or ""),
                    brand=brand,
                    oem_code=sku,
                    stock_code=sku,
                    price=price,
                    list_price=list_price,
                    stock=stock,
                )
            )

        return out

    def search(self, query: str) -> list[NormalizedProduct]:
        self._ensure_logged_in()

        url = f"{self._base}/search?q={query}"
        r = self.http.get(url, headers=self._default_headers())
        return self._parse_products(r.text)
