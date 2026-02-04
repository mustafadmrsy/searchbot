from __future__ import annotations

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.registry import build_provider


class BotManager:
    def __init__(self, http: HttpClient, auth: AuthCache) -> None:
        self._http = http
        self._auth = auth

    def search(self, site: str, query: str) -> list[NormalizedProduct]:
        provider = build_provider(site=site, http=self._http, auth=self._auth)
        products = provider.search(query)
        return [p for p in products if p.stock is None or int(p.stock) != 0]
