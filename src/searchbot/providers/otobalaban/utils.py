"""Otobalaban provider için yardımcı fonksiyonlar."""

from __future__ import annotations


def mask_value(value: str | None, keep: int = 6) -> str | None:
    """Hassas değerleri maskeleyerek loglamak için kullanılır."""
    if value is None:
        return None
    v = value.strip()
    if len(v) <= keep * 2:
        return "***"
    return f"{v[:keep]}***{v[-keep:]}"


def parse_cookie_header(cookie_header: str) -> dict[str, str]:
    """Cookie header string'ini dict'e çevirir."""
    out: dict[str, str] = {}
    for part in cookie_header.split(";"):
        p = part.strip()
        if not p or "=" not in p:
            continue
        k, v = p.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k:
            out[k] = v
    return out


def normalize_text(text: str | None) -> str:
    """Metni normalize eder (boşlukları temizler)."""
    import re
    return re.sub(r"\s+", " ", text or "").strip()


def chunk_list(items: list, size: int) -> list[list]:
    """Listeyi belirtilen boyutta parçalara böler."""
    return [items[i : i + size] for i in range(0, len(items), size)]


def looks_like_full_cookie(cookie_str: str) -> bool:
    """Cookie string'inin tam bir cookie header olup olmadığını kontrol eder."""
    s = (cookie_str or "").strip()
    return (";" in s) or ("TS" in s) or ("__" in s)
