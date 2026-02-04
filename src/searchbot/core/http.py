from __future__ import annotations

import time
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from searchbot.core.config import settings


class HttpClient:
    def __init__(self) -> None:
        self._client = httpx.Client(timeout=settings.request_timeout_seconds, follow_redirects=True, http2=True)

    def close(self) -> None:
        self._client.close()

    def _delay(self) -> None:
        if settings.request_delay_seconds and settings.request_delay_seconds > 0:
            time.sleep(settings.request_delay_seconds)

    @retry(
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=8),
        stop=stop_after_attempt(settings.request_max_retries),
        reraise=True,
    )
    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self._delay()
        return self._client.request(method, url, **kwargs)

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)
