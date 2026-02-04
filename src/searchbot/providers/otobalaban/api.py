"""Otobalaban API client."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from curl_cffi import requests as curl_requests
import httpx

from searchbot.core.auth import AuthCache, AuthState
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.providers.otobalaban.utils import chunk_list, mask_value, parse_cookie_header

logger = logging.getLogger(__name__)


class OtobalabanApiClient:
    """Otobalaban API çağrıları için client sınıfı."""

    def __init__(self, http: HttpClient, auth: AuthCache, site: str) -> None:
        self.http = http
        self._auth = auth
        self.site = site
        self._curl_session: curl_requests.Session | None = None

    @property
    def base_url(self) -> str:
        return settings.otba_base_url.rstrip("/")

    def api_url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def get_curl_session(self) -> curl_requests.Session:
        """Curl session'ı oluşturur veya mevcut olanı döner."""
        if self._curl_session is not None:
            return self._curl_session

        s = curl_requests.Session(impersonate="chrome")

        if settings.otba_user_agent:
            s.headers["user-agent"] = settings.otba_user_agent

        if settings.otba_cookie:
            for k, v in parse_cookie_header(settings.otba_cookie).items():
                s.cookies.set(k, v, domain="otobalaban.com", path="/")
        elif settings.otba_aspnet_sessionid:
            s.cookies.set("ASP.NET_SessionId", settings.otba_aspnet_sessionid, domain="otobalaban.com", path="/")

        self._curl_session = s
        return s

    def curl_request(
        self, method: str, url: str, headers: dict[str, str], json_body: Any | None
    ) -> curl_requests.Response:
        """Curl ile HTTP request yapar."""
        self.http._delay()
        s = self.get_curl_session()

        for attempt in range(2):
            resp = s.request(method=method, url=url, headers=headers, json=json_body)
            if resp.status_code not in (401, 403) or attempt == 1:
                return resp
            time.sleep(0.4)
        return resp

    def common_headers(self) -> dict[str, str]:
        """Ortak HTTP header'ları döner."""
        h: dict[str, str] = {
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
            "origin": self.base_url,
            "referer": f"{self.base_url}/web/b2b/search",
        }
        if settings.otba_extra_headers_json:
            try:
                extra = json.loads(settings.otba_extra_headers_json)
            except json.JSONDecodeError as e:
                raise RuntimeError("OTBA_EXTRA_HEADERS_JSON is not valid JSON") from e
            if not isinstance(extra, dict):
                raise RuntimeError("OTBA_EXTRA_HEADERS_JSON must be a JSON object")
            for k, v in extra.items():
                if v is None:
                    continue
                h[str(k).lower()] = str(v)
        if settings.otba_user_agent:
            h["user-agent"] = settings.otba_user_agent
        if settings.otba_ig:
            h["ig"] = settings.otba_ig
        if settings.otba_osm1:
            h["osm1"] = settings.otba_osm1
        if settings.otba_osm2:
            h["osm2"] = settings.otba_osm2
        if settings.otba_osm3:
            h["osm3"] = settings.otba_osm3
        return h

    def gcs_headers(self) -> dict[str, str]:
        """GetClientSession için header'lar."""
        h = self.common_headers()
        if settings.otba_gcs_osm1:
            h["osm1"] = settings.otba_gcs_osm1
        if settings.otba_gcs_osm2:
            h["osm2"] = settings.otba_gcs_osm2
        if settings.otba_gcs_osm3:
            h["osm3"] = settings.otba_gcs_osm3
        return h

    def log_auth_snapshot(self, prefix: str) -> None:
        """Auth bilgilerini loglar."""
        logger.warning(
            "%s auth snapshot: authorization=%s cookie=%s ig=%s osm1=%s osm2=%s osm3=%s gcs_osm1=%s gcs_osm2=%s gcs_osm3=%s",
            prefix,
            mask_value(settings.otba_authorization or self._auth.get(self.site).authorization),
            mask_value(settings.otba_cookie),
            settings.otba_ig,
            mask_value(settings.otba_osm1),
            mask_value(settings.otba_osm2),
            mask_value(settings.otba_osm3),
            mask_value(settings.otba_gcs_osm1),
            mask_value(settings.otba_gcs_osm2),
            mask_value(settings.otba_gcs_osm3),
        )

    def init_cookie_session(self) -> None:
        """Cookie session'ı başlatır."""
        url = f"{self.base_url}/web/b2b/search"
        resp = self.curl_request("GET", url, headers=self.common_headers(), json_body=None)
        if resp.status_code >= 400:
            raise RuntimeError(f"Init page failed: {resp.status_code}")

    def init_api_session(self, token: str) -> None:
        """API session'ı başlatır."""
        url = self.api_url("/Service/JsonService.svc/GetClientSession")
        headers = self.gcs_headers()
        headers["authorization"] = token

        resp = self.curl_request("POST", url, headers=headers, json_body={})
        if resp.status_code in (401, 403):
            self.log_auth_snapshot("GetClientSession")
            try:
                body_snip = (resp.text or "")[:400]
            except Exception:
                body_snip = ""
            if body_snip:
                logger.warning("GetClientSession 401 body (snippet): %s", body_snip)
            logger.warning(
                "GetClientSession(authorized) returned %s; continuing anyway (ProductSearch may still work).",
                resp.status_code,
            )
            return
        if resp.status_code >= 400:
            raise RuntimeError(f"GetClientSession failed: {resp.status_code}")

    def get_token(self) -> str:
        """API token'ı alır."""
        state = self._auth.get(self.site)
        if state.authorization:
            return state.authorization

        if settings.otba_authorization:
            token = settings.otba_authorization
            self.init_cookie_session()
            self.init_api_session(token)
            self._auth.set(self.site, AuthState(authorization=token))
            return token

        self.init_cookie_session()

        url = self.api_url("/Service/JsonService.svc/GetClientSession")
        headers = self.gcs_headers()

        resp = self.curl_request("POST", url, headers=headers, json_body={})
        if resp.status_code == 401:
            raise RuntimeError(
                "GetClientSession returned 401. This API requires a logged-in browser session or extra headers. "
                "Put these into .env from DevTools Network request: OTBA_ASPNET_SESSIONID, OTBA_IG, OTBA_OSM1, OTBA_OSM2, OTBA_OSM3. "
                "As a workaround, you can also paste the current token into OTBA_AUTHORIZATION."
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"GetClientSession failed: {resp.status_code}")
        data = resp.json()

        raw = data.get("GetClientSessionResult")
        if not raw:
            raise RuntimeError("GetClientSessionResult missing")

        session_json = json.loads(raw)
        token = session_json.get("Token")
        if not token:
            raise RuntimeError("Token missing in GetClientSessionResult")

        self._auth.set(self.site, AuthState(authorization=token))
        return token

    def authorized_headers(self) -> dict[str, str]:
        """Token içeren header'ları döner."""
        token = self.get_token()
        h = self.common_headers()
        h["authorization"] = token
        return h

    def post_json_with_reauth(self, url: str, body: Any) -> Any:
        """JSON POST request yapar, gerekirse yeniden auth olur."""
        headers = self.authorized_headers()

        resp = self.curl_request("POST", url, headers=headers, json_body=body)
        if resp.status_code in (401, 403):
            self._auth.clear(self.site)
            headers = self.authorized_headers()
            resp = self.curl_request("POST", url, headers=headers, json_body=body)
        if resp.status_code >= 400:
            if resp.status_code in (401, 403):
                self.log_auth_snapshot("API Request")
                try:
                    body_snip = (resp.text or "")[:400]
                except Exception:
                    body_snip = ""
                if body_snip:
                    logger.warning("%s 401 body (snippet): %s", url, body_snip)
            raise httpx.HTTPStatusError(
                f"HTTP {resp.status_code}",
                request=None,
                response=None,
            )
        return resp.json()

    def product_search(self, query: str) -> tuple[int, list[int], bool, dict[int, str], list[dict[str, Any]]]:
        """ProductSearch API'sini çağırır."""
        url = self.api_url("/Service/JsonService.svc/ProductSearch")
        body = {
            "text": query,
            "searchDetails": {
                "IncludeGroup": settings.otba_include_group,
                "LoadType": settings.otba_load_type,
                "BrandId": None,
                "NotInStockOption": None,
            },
            "validationCode": settings.otba_validation_code,
        }

        data = self.post_json_with_reauth(url, body)
        raw = data.get("ProductSearchResult")
        if not raw:
            raise RuntimeError("ProductSearchResult missing")

        payload = json.loads(raw)
        search_id = int(payload.get("SearchID"))
        product_ids = payload.get("RemainingProductIds") or []
        last_even_odd = True
        for k in ("LastEvenOdd", "lastEvenOdd", "LastEvenOddToggle"):
            if k in payload:
                last_even_odd = bool(payload.get(k))
                break

        warehouse_id_to_name: dict[int, str] = {}
        try:
            wl = payload.get("WarehouseList")
        except Exception:
            wl = None
        if isinstance(wl, list):
            for w in wl:
                if not isinstance(w, dict):
                    continue
                try:
                    wid = int(w.get("WarehouseID"))
                except Exception:
                    continue
                name = (
                    str(w.get("ColumnName") or w.get("CartTitle") or w.get("WarehouseName") or "").strip()
                )
                if name:
                    warehouse_id_to_name[wid] = name

        inline_rows: list[dict[str, Any]] = []
        try:
            rd = payload.get("ResultDetailed")
        except Exception:
            rd = None
        if isinstance(rd, list):
            inline_rows = [r for r in rd if isinstance(r, dict)]

        if not search_id:
            raise RuntimeError("SearchID missing")
        if not isinstance(product_ids, list):
            raise RuntimeError("RemainingProductIds invalid")

        product_ids_int = [int(x) for x in product_ids]
        return search_id, product_ids_int, last_even_odd, warehouse_id_to_name, inline_rows

    def parse_remaining_products_response(self, data: Any) -> list[dict[str, Any]]:
        """RemainingProducts response'unu parse eder."""
        if not isinstance(data, dict):
            return []

        raw = data.get("RemainingProductsResult")
        if raw and isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and "ResultDetailed" in parsed:
                return parsed.get("ResultDetailed") or []

        if "ResultDetailed" in data:
            return data.get("ResultDetailed") or []

        return []

    def remaining_products_paged(
        self,
        search_id: int,
        last_even_odd: bool,
    ) -> list[dict[str, Any]]:
        """RemainingProducts API'sini sayfalı olarak çağırır."""
        all_rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        toggle = bool(last_even_odd)
        page_no = 0
        no_new_pages = 0

        url = self.api_url("/Service/JsonService.svc/RemainingProducts")

        while True:
            page_no += 1
            body = {"lastEvenOdd": bool(toggle), "productIds": [], "searchID": int(search_id)}
            data = self.post_json_with_reauth(url, body)
            rows = self.parse_remaining_products_response(data)
            logger.debug(
                "Otobalaban RemainingProducts paged page=%s search_id=%s toggle=%s rows=%s",
                page_no,
                search_id,
                toggle,
                len(rows),
            )

            if not rows:
                break

            added = 0
            for r in rows:
                if not isinstance(r, dict):
                    continue
                try:
                    rid = int(r.get("ID"))
                except Exception:
                    rid = 0
                if rid and rid in seen:
                    continue
                if rid:
                    seen.add(rid)
                all_rows.append(r)
                added += 1

            if added == 0:
                no_new_pages += 1
            else:
                no_new_pages = 0

            if no_new_pages >= 2:
                break

            toggle = not toggle
            time.sleep(0.3)

        return all_rows

    def remaining_products(
        self, search_id: int, product_ids: list[int], last_even_odd: bool
    ) -> list[dict[str, Any]]:
        """RemainingProducts API'sini çağırır."""
        url = self.api_url("/Service/JsonService.svc/RemainingProducts")

        if not product_ids:
            return self.remaining_products_paged(search_id, last_even_odd)

        out: list[dict[str, Any]] = []
        for batch in chunk_list(product_ids, size=300):
            body = {"lastEvenOdd": last_even_odd, "productIds": batch, "searchID": search_id}
            data = self.post_json_with_reauth(url, body)
            out.extend(self.parse_remaining_products_response(data))

        return out

    def warehouse_stock_from_availability(
        self, availability: Any, warehouse_id_to_name: dict[int, str]
    ) -> list[dict[str, Any]] | None:
        """Availability verisinden warehouse stock bilgisini çıkarır."""
        if not isinstance(availability, list):
            return None

        out: list[dict[str, Any]] = []
        for a in availability:
            if not isinstance(a, dict):
                continue

            try:
                wid = int(a.get("WarehouseID"))
            except Exception:
                continue

            name = warehouse_id_to_name.get(wid)
            if not name:
                continue

            stock_val = None
            try:
                stock_val = int(a.get("Amount"))
            except Exception:
                try:
                    stock_val = int(a.get("Stock"))
                except Exception:
                    stock_val = None

            state = a.get("AvailabilityState") or a.get("State")
            if stock_val is None:
                try:
                    st = int(state) if state is not None else 0
                except Exception:
                    st = 0
                if st != 0:
                    stock_val = 1

            if stock_val is None or stock_val <= 0:
                continue

            out.append({"warehouse": name, "stock": stock_val})

        return out or None
