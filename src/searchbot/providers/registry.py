from __future__ import annotations

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.providers.base import Provider
from searchbot.providers.otobalaban import OtobalabanProvider
from searchbot.providers.aksay import AkSayProvider
from searchbot.providers.adaoto import AdaOtoProvider
from searchbot.providers.dega import DegaProvider
from searchbot.providers.martas import MartasProvider
from searchbot.providers.omurotomotiv import OmurOtomotivProvider
from searchbot.providers.onlineparca import OnlineParcaProvider


PROVIDERS: dict[str, type[Provider]] = {
    "adaoto": AdaOtoProvider,
    "otobalaban": OtobalabanProvider,
    "aksay": AkSayProvider,
    "dega": DegaProvider,
    "martas": MartasProvider,
    "omurotomotiv": OmurOtomotivProvider,
    "omuroto": OmurOtomotivProvider,
    "onlineparca": OnlineParcaProvider,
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
    if site == MartasProvider.site:
        return MartasProvider(http=http, auth=auth)
    if site == OnlineParcaProvider.site:
        return OnlineParcaProvider(http=http, auth=auth)
    if site in ("omurotomotiv", OmurOtomotivProvider.site):
        return OmurOtomotivProvider(http=http, auth=auth)
    raise KeyError(f"Unknown site: {site}")
