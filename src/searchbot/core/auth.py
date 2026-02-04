from __future__ import annotations

from dataclasses import dataclass
from threading import RLock


@dataclass
class AuthState:
    authorization: str | None = None


class AuthCache:
    def __init__(self) -> None:
        self._lock = RLock()
        self._state: dict[str, AuthState] = {}

    def get(self, site: str) -> AuthState:
        with self._lock:
            return self._state.get(site, AuthState())

    def set(self, site: str, state: AuthState) -> None:
        with self._lock:
            self._state[site] = state

    def clear(self, site: str) -> None:
        with self._lock:
            self._state.pop(site, None)
