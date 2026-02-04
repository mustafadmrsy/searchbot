from __future__ import annotations

from abc import ABC, abstractmethod

from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct


class Provider(ABC):
    site: str

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    @abstractmethod
    def search(self, query: str) -> list[NormalizedProduct]:
        raise NotImplementedError
