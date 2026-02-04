from __future__ import annotations

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.providers.base import Provider
from searchbot.providers.otobalaban import OtobalabanProvider
from searchbot.providers.aksay import AkSayProvider
from searchbot.providers.adaoto import AdaOtoProvider
from searchbot.providers.dega import DegaProvider
from searchbot.providers.omurotomotiv import OmurOtomotivProvider

PROVIDERS: dict[str, type[Provider]] = {
    "adaoto": AdaOtoProvider,
    "otobalaban": OtobalabanProvider,
    "aksay": AkSayProvider,
    "dega": DegaProvider,
    "omurotomotiv": OmurOtomotivProvider,
}


def build_provider(site: str, http: HttpClient, auth: AuthCache) -> Provider:
    if site == OtobalabanProvider.site:
        return OtobalabanProvider(http=http, auth=auth)
    if site == AkSayProvider.site:
        return AkSayProvider(http=http, auth=auth)
    if site == AdaOtoProvider.site:
        return AdaOtoProvider(http=http, auth=auth)
    if site == DegaProvider.site:
        return DegaProvider(http=http, auth=auth)
    if site == OmurOtomotivProvider.site:
        return OmurOtomotivProvider(http=http, auth=auth)
    raise KeyError(f"Unknown site: {site}")
