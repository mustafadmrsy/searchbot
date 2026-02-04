"""AdaOto API client."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from curl_cffi import requests as curl_requests

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient

logger = logging.getLogger(__name__)


class AdaOtoApiClient:
    """AdaOto API çağrıları için client sınıfı."""

    def __init__(self, http: HttpClient, auth: AuthCache, site: str) -> None:
        self.http = http
        self._auth = auth
        self.site = site
        self._curl_session: curl_requests.Session | None = None
        self._session_key: str | None = None
        self._auth_token: str | None = None
        self._playwright_cookies: str | None = None

    @property
    def base_url(self) -> str:
        return settings.ada_base_url.rstrip("/")

    def api_url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def get_curl_session(self) -> curl_requests.Session:
        """Curl session'ı oluşturur veya mevcut olanı döner."""
        if self._curl_session is not None:
            return self._curl_session

        s = curl_requests.Session(impersonate="chrome")

        if settings.ada_user_agent:
            s.headers["user-agent"] = settings.ada_user_agent

        # Önce Playwright'tan gelen cookie'leri kullan
        cookie_source = self._playwright_cookies or settings.ada_cookie_extra
        
        if cookie_source:
            cookies = cookie_source.split("; ")
            for cookie in cookies:
                if "=" in cookie:
                    key, value = cookie.split("=", 1)
                    s.cookies.set(key.strip(), value.strip(), domain="bayi.adaoto.com.tr", path="/")

        self._curl_session = s
        return s

    def common_headers(self) -> dict[str, str]:
        """Ortak HTTP header'ları döner."""
        h: dict[str, str] = {
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json;charset=UTF-8",
            "origin": self.base_url,
            "referer": f"{self.base_url}/",
        }
        
        if settings.ada_user_agent:
            h["user-agent"] = settings.ada_user_agent
        if settings.ada_ig:
            h["ig"] = settings.ada_ig
        if settings.ada_osm1:
            h["osm1"] = settings.ada_osm1
        if settings.ada_osm2:
            h["osm2"] = settings.ada_osm2
        if settings.ada_osm3:
            h["osm3"] = settings.ada_osm3
        
        # Önce Playwright'tan gelen token'ı kullan, yoksa .env'den al
        if self._auth_token:
            h["authorization"] = self._auth_token
        elif settings.ada_authorization:
            h["authorization"] = settings.ada_authorization
            
        return h

    def curl_request(
        self, method: str, url: str, headers: dict[str, str], json_body: Any | None
    ) -> curl_requests.Response:
        """Curl ile HTTP request yapar."""
        self.http._delay()
        s = self.get_curl_session()

        for attempt in range(2):
            resp = s.request(method=method, url=url, headers=headers, json=json_body, verify=settings.ada_verify_ssl)
            if resp.status_code not in (401, 403) or attempt == 1:
                return resp
            time.sleep(0.4)
        return resp

    def get_client_session(self, playwright_handler=None) -> dict[str, Any]:
        """GetClientSession endpoint'ini çağırır ve session bilgilerini alır."""
        url = self.api_url("/Service/JsonService.svc/GetClientSession")
        headers = self.common_headers()

        logger.debug(f"GetClientSession URL: {url}")
        logger.debug(f"GetClientSession Headers: {headers}")

        # Playwright kullanılıyorsa onun üzerinden çağır
        if playwright_handler is not None:
            try:
                data = playwright_handler.post_json_with_headers(url, {}, headers)
                result_str = data.get("GetClientSessionResult", "{}")
                result = json.loads(result_str)
                
                # SessionKey'i sakla
                self._session_key = result.get("SessionKey")
                logger.info(f"Session başarıyla alındı (Playwright). SessionValue: {result.get('SessionValue')}")
                
                return result
            except Exception as e:
                logger.error(f"GetClientSession (Playwright) error: {e}")
                raise

        # Playwright yoksa curl ile çağır
        resp = self.curl_request("POST", url, headers=headers, json_body={})
        
        if resp.status_code >= 400:
            logger.error(f"GetClientSession failed: {resp.status_code}")
            logger.error(f"Response body: {resp.text[:500]}")
            raise RuntimeError(f"GetClientSession failed: {resp.status_code}")

        try:
            data = resp.json()
            result_str = data.get("GetClientSessionResult", "{}")
            result = json.loads(result_str)
            
            # SessionKey'i sakla
            self._session_key = result.get("SessionKey")
            logger.info(f"Session başarıyla alındı. SessionValue: {result.get('SessionValue')}")
            
            return result
        except Exception as e:
            logger.error(f"GetClientSession parse error: {e}")
            raise

    def search_products(self, query: str, search_id: int | None = None, playwright_handler=None) -> dict[str, Any]:
        """SearchProduct endpoint'ini çağırır."""
        url = self.api_url("/Service/JsonService.svc/SearchProduct")
        headers = self.common_headers()

        # Request body
        body = {
            "SearchTerm": query,
            "ValidationCode": settings.ada_validation_code,
            "LoadType": settings.ada_load_type,
            "IncludeGroup": settings.ada_include_group,
            "SearchID": search_id or 0,
            "BrandID": None,
            "RequestedAmount": None
        }

        # Playwright kullanılıyorsa onun üzerinden çağır
        if playwright_handler is not None:
            try:
                data = playwright_handler.post_json_with_headers(url, body, headers)
                result_str = data.get("SearchProductResult", "{}")
                result = json.loads(result_str)
                return result
            except Exception as e:
                logger.error(f"SearchProduct (Playwright) error: {e}")
                raise

        # Playwright yoksa curl ile çağır
        resp = self.curl_request("POST", url, headers=headers, json_body=body)
        
        if resp.status_code >= 400:
            logger.error(f"SearchProduct failed: {resp.status_code}")
            raise RuntimeError(f"SearchProduct failed: {resp.status_code}")

        try:
            data = resp.json()
            result_str = data.get("SearchProductResult", "{}")
            result = json.loads(result_str)
            return result
        except Exception as e:
            logger.error(f"SearchProduct parse error: {e}")
            raise

    def get_remaining_products(self, product_ids: list[int], search_id: int, last_even_odd: bool = False) -> dict[str, Any]:
        """RemainingProducts endpoint'ini çağırır."""
        url = self.api_url("/Service/JsonService.svc/RemainingProducts")
        headers = self.common_headers()

        body = {
            "productIds": product_ids,
            "searchID": search_id,
            "lastEvenOdd": last_even_odd
        }

        resp = self.curl_request("POST", url, headers=headers, json_body=body)
        
        if resp.status_code >= 400:
            logger.error(f"RemainingProducts failed: {resp.status_code}")
            return {"RemainingProductsResult": "[]"}

        try:
            data = resp.json()
            return data
        except Exception as e:
            logger.error(f"RemainingProducts parse error: {e}")
            return {"RemainingProductsResult": "[]"}
