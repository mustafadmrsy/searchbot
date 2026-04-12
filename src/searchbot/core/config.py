from __future__ import annotations

import sys
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def _resolve_env_file() -> str:
    # When running as a frozen exe, current working directory can be System32.
    # Ensure we load .env next to the exe.
    candidates: list[Path] = []
    try:
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).resolve().parent / ".env")
        else:
            # .../src/searchbot/core/config.py -> project root
            candidates.append(Path(__file__).resolve().parents[3] / ".env")
    except Exception:
        pass

    # Fallbacks: current working directory (double-click / shortcut can change it)
    try:
        candidates.append(Path.cwd() / ".env")
    except Exception:
        pass

    for p in candidates:
        try:
            if p.exists() and p.is_file():
                return str(p)
        except Exception:
            continue

    # Default to first candidate (even if missing) for predictable behavior.
    if candidates:
        return str(candidates[0])
    return ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_resolve_env_file(), env_file_encoding="utf-8", extra="ignore")

    log_level: str = "INFO"

    request_timeout_seconds: float = 30
    request_delay_seconds: float = 0.6
    request_max_retries: int = 4

    otba_base_url: str = "https://otobalaban.com"
    otba_customer_code: str = ""
    otba_validation_code: str = ""
    otba_load_type: int = 20
    otba_include_group: bool = True

    otba_username: str | None = None
    otba_password: str | None = None

    otba_authorization: str | None = None
    otba_aspnet_sessionid: str | None = None
    otba_cookie: str | None = None
    otba_user_agent: str | None = None

    otba_extra_headers_json: str | None = None

    otba_use_playwright: bool = False
    otba_playwright_headless: bool = False
    otba_playwright_profile_dir: str = ".playwright/otobalaban"
    otba_playwright_login_timeout_seconds: int = 180
    otba_playwright_cdp_url: str | None = None

    otba_ig: str | None = None
    otba_gcs_osm1: str | None = None
    otba_gcs_osm2: str | None = None
    otba_gcs_osm3: str | None = None

    otba_osm1: str | None = None
    otba_osm2: str | None = None
    otba_osm3: str | None = None

    aksay_base_url: str = "https://ak-say.com.tr"
    aksay_csrf_token: str | None = None
    aksay_sessionid: str | None = None
    aksay_user_agent: str | None = None
    aksay_search_referer: str | None = None
    aksay_excel_timeout_seconds: int = 180
    aksay_max_pages: int = 10

    dega_base_url: str = "https://b4b.de-ga.com.tr"
    dega_cookie: str | None = None
    dega_user_agent: str | None = None
    dega_max_pages: int = 10

    dega_username: str | None = None
    dega_password: str | None = None
    dega_use_playwright: bool = False
    dega_playwright_headless: bool = False
    dega_playwright_profile_dir: str = ".playwright/dega"
    dega_playwright_login_timeout_seconds: int = 180

    ada_base_url: str = "https://bayi.adaoto.com.tr"
    ada_customer_code: str | None = None
    ada_username: str | None = None
    ada_password: str | None = None
    ada_authorization: str | None = None
    ada_sessionid: str | None = None
    ada_cookie_extra: str | None = None
    ada_user_agent: str | None = None
    ada_ig: str | None = None
    ada_osm1: str | None = None
    ada_osm2: str | None = None
    ada_osm3: str | None = None
    ada_validation_code: str | None = None
    ada_include_group: bool = True
    ada_load_type: int = 20
    ada_not_in_stock_option: int | None = None
    ada_verify_ssl: bool = True
    ada_use_playwright: bool = False
    ada_playwright_headless: bool = False
    ada_playwright_profile_dir: str = ".playwright/adaoto"
    ada_playwright_login_timeout_seconds: int = 180
    ada_playwright_cdp_url: str | None = None
    ada_playwright_clear_storage_on_cleanup: bool = False

    omur_base_url: str = "https://b2b.omurotomotiv.com.tr"
    omur_authorization: str | None = None
    omur_cookie: str | None = None
    omur_user_agent: str | None = None

    omur_aspnet_sessionid: str | None = None
    omur_ig: str | None = None
    omur_osm1: str | None = None
    omur_osm2: str | None = None
    omur_osm3: str | None = None

    omur_validation_code: str | None = None
    omur_load_type: int = 20
    omur_include_group: bool = True

    omur_customer_code: str | None = None
    omur_username: str | None = None
    omur_password: str | None = None
    omur_use_playwright: bool = False
    omur_playwright_headless: bool = False
    omur_playwright_profile_dir: str = ".playwright/omuroto"
    omur_playwright_login_timeout_seconds: int = 180

    martas_base_url: str = "https://online.martas.com.tr"
    martas_customer_code: str | None = None
    martas_username: str | None = None
    martas_password: str | None = None
    martas_user_agent: str | None = None
    martas_use_playwright: bool = True
    martas_playwright_headless: bool = False
    martas_playwright_profile_dir: str = ".playwright/martas"
    martas_playwright_login_timeout_seconds: int = 180

    onlineparca_base_url: str = "https://onlineparca.com"
    onlineparca_username: str | None = None
    onlineparca_password: str | None = None
    onlineparca_user_agent: str | None = None



settings = Settings()
