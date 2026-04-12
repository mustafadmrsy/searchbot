"""AdaOto Playwright handler."""

from __future__ import annotations

import atexit
import json
import logging
import time
from typing import Any

from playwright.sync_api import sync_playwright

from searchbot.core.config import settings

logger = logging.getLogger(__name__)


class PlaywrightHandler:
    """AdaOto için Playwright işlemlerini yöneten sınıf."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self._pw = None
        self._pw_browser = None
        self._pw_context = None
        self._pw_page = None
        atexit.register(self.cleanup)

    def cleanup(self) -> None:
        """Playwright kaynaklarını temizler."""
        try:
            if self._pw_page is not None:
                try:
                    if settings.ada_playwright_clear_storage_on_cleanup:
                        try:
                            self._pw_page.evaluate(
                                """() => { try { window.localStorage && window.localStorage.clear(); } catch (e) {} try { window.sessionStorage && window.sessionStorage.clear(); } catch (e) {} }"""
                            )
                        except Exception:
                            pass
                    self._pw_page.close()
                except Exception:
                    pass
            if self._pw_context is not None:
                try:
                    if settings.ada_playwright_clear_storage_on_cleanup:
                        try:
                            self._pw_context.clear_cookies()
                        except Exception:
                            pass
                    self._pw_context.close()
                except Exception:
                    pass
            if self._pw_browser is not None:
                try:
                    self._pw_browser.close()
                except Exception:
                    pass
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
        finally:
            self._pw_page = None
            self._pw_context = None
            self._pw_browser = None
            self._pw = None

    def get_cookie_header(self) -> str:
        """Context'ten cookie header'ı oluşturur."""
        if self._pw_context is None:
            return ""
        try:
            cookies = self._pw_context.cookies()
        except Exception:
            cookies = []
        parts: list[str] = []
        for c in cookies:
            try:
                name = c.get("name")
                value = c.get("value")
            except Exception:
                continue
            if not name or value is None:
                continue
            parts.append(f"{name}={value}")
        return "; ".join(parts)

    def get_authorization_header(self) -> str:
        """LocalStorage'dan authorization token'ı alır."""
        if self._pw_page is None:
            return ""
        try:
            token = self._pw_page.evaluate(
                "() => (window.localStorage && window.localStorage.getItem('t')) || (window.sessionStorage && window.sessionStorage.getItem('t'))"
            )
            return str(token or "").strip()
        except Exception:
            return ""

    def dismiss_popups(self, page: Any) -> bool:
        """Popup'ları kapatmaya çalışır."""
        dismissed = False

        # SweetAlert modal'ları
        try:
            btn = page.locator(".swal-modal .swal-button--confirm, .swal-modal .swal-button").first
            if btn.count() > 0:
                try:
                    btn.click(timeout=800, force=True)
                    logger.debug("AdaOto: SweetAlert popup kapatıldı")
                    return True
                except Exception:
                    pass
        except Exception:
            pass

        try:
            btn = page.locator("button.swal2-confirm, button.swal2-cancel, .swal2-actions button").first
            if btn.count() > 0:
                try:
                    btn.click(timeout=800)
                    logger.debug("AdaOto: SweetAlert2 popup kapatıldı")
                    return True
                except Exception:
                    pass
        except Exception:
            pass

        # Genel butonlar
        for sel in (
            "button:has-text('Tamam')",
            "button:has-text('TAMAM')",
            "button:has-text('OK')",
            "button:has-text('Ok')",
            "button:has-text('Evet')",
            "button:has-text('EVET')",
            "button:has-text('Kapat')",
            "button:has-text('KAPAT')",
            "button:has-text('Devam')",
            "button:has-text('DEVAM')",
            "button:has-text('Onayla')",
            "button:has-text('ONAYLA')",
            "button:has-text('Kabul')",
            "button:has-text('KABUL')",
            "input[type='button'][value='OK']",
            "input[type='button'][value='Tamam']",
            "input[type='button'][value='Evet']",
        ):
            try:
                b = page.locator(sel).first
                if b.count() == 0:
                    continue
                b.click(timeout=800)
                logger.debug(f"AdaOto: Popup kapatıldı - {sel}")
                return True
            except Exception:
                continue

        # "Zaten oturum açılmış" gibi mesajları içeren popup'lar
        try:
            popup_text = page.locator("text=/zaten.*oturum/i, text=/already.*logged/i, text=/başka.*bilgisayar/i").first
            if popup_text.count() > 0:
                # Bu popup'ın yakınındaki butonu bul
                try:
                    close_btn = page.locator("button").first
                    if close_btn.count() > 0:
                        close_btn.click(timeout=800)
                        logger.debug("AdaOto: 'Zaten oturum açılmış' popup'ı kapatıldı")
                        return True
                except Exception:
                    pass
        except Exception:
            pass

        return dismissed

    def ensure_logged_in(self) -> None:
        """Kullanıcının giriş yapmış olduğundan emin olur."""
        if self._pw_page is not None and self._pw_context is not None:
            return

        if not settings.ada_username or not settings.ada_password:
            raise RuntimeError(
                "AdaOto auto-login requires ADA_USERNAME and ADA_PASSWORD (and optionally ADA_CUSTOMER_CODE)."
            )

        pw = sync_playwright().start()
        self._pw = pw

        if settings.ada_playwright_cdp_url:
            browser = pw.chromium.connect_over_cdp(settings.ada_playwright_cdp_url)
            self._pw_browser = browser
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.new_page()
        else:
            context = pw.chromium.launch_persistent_context(
                user_data_dir=settings.ada_playwright_profile_dir,
                headless=settings.ada_playwright_headless,
            )
            try:
                self._pw_browser = getattr(context, "browser", None)
            except Exception:
                self._pw_browser = None
            page = context.new_page()

        page.goto(f"{self.base_url}/web/login", wait_until="domcontentloaded")

        try:
            token = page.evaluate(
                "() => (window.localStorage && window.localStorage.getItem('t')) || (window.sessionStorage && window.sessionStorage.getItem('t'))"
            )
        except Exception:
            token = None
        if token and str(token).strip():
            self._pw_context = context
            self._pw_page = page
            try:
                page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded", timeout=10000)
            except Exception:
                pass
            return

        try:
            page.on(
                "dialog",
                lambda d: (
                    logger.debug("AdaOto Playwright: auto-accepting dialog: %s", getattr(d, "message", lambda: "")()),
                    d.accept(),
                ),
            )
        except Exception:
            pass

        attempted_auto_login = False
        last_auto_login_ts = 0.0
        last_auto_login_url: str | None = None

        def maybe_auto_login() -> None:
            nonlocal attempted_auto_login, last_auto_login_ts, last_auto_login_url
            try:
                cur_url = str(getattr(page, "url", "") or "")
            except Exception:
                cur_url = ""
            now = time.time()

            # Her 2 saniyede bir login deneyebilir
            if last_auto_login_url == cur_url and (now - last_auto_login_ts) < 2:
                return
            last_auto_login_url = cur_url
            last_auto_login_ts = now

            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass

            # Önce popup'ları kapat
            self.dismiss_popups(page)
            time.sleep(0.5)
            self.dismiss_popups(page)

            try:
                logger.debug("AdaOto Playwright: attempting auto-login; url=%s", getattr(page, "url", ""))
            except Exception:
                pass

            # AdaOto login formu - müşteri kodu, kullanıcı adı, şifre
            # Önce şifre alanını kontrol et - varsa login formu açık demektir
            try:
                pw_loc = page.locator(
                    "input[type='password'], input[name*='pass' i], input[id*='pass' i], input[placeholder*='şifre' i]"
                ).first
                
                if pw_loc.count() == 0:
                    # Şifre alanı yok, login formu açık değil
                    return
                
                attempted_auto_login = True
                logger.debug("AdaOto: Login formu bulundu, alanlar dolduruluyor...")
                
                # Müşteri kodu
                if settings.ada_customer_code:
                    for sel in (
                        "input[name='customercode']",
                        "input[id*='cari' i]",
                        "input[name*='cari' i]",
                        "input[placeholder*='cari' i]",
                        "input[placeholder*='müşteri' i]",
                        "input[placeholder*='musteri' i]",
                    ):
                        try:
                            loc = page.locator(sel).first
                            if loc.count() > 0:
                                loc.clear()
                                loc.fill(str(settings.ada_customer_code))
                                logger.debug(f"AdaOto: Müşteri kodu dolduruldu - {sel}")
                                break
                        except Exception:
                            continue

                # Kullanıcı adı
                if settings.ada_username:
                    for sel in (
                        "input[name='username']",
                        "input[id*='user' i]",
                        "input[name*='user' i]",
                        "input[placeholder*='kullanıcı' i]",
                        "input[placeholder*='kullanici' i]",
                    ):
                        try:
                            loc = page.locator(sel).first
                            if loc.count() > 0:
                                loc.clear()
                                loc.fill(str(settings.ada_username))
                                logger.debug(f"AdaOto: Kullanıcı adı dolduruldu - {sel}")
                                break
                        except Exception:
                            continue

                # Şifre
                try:
                    pw_loc.clear()
                    pw_loc.fill(str(settings.ada_password))
                    logger.debug("AdaOto: Şifre dolduruldu")
                except Exception as e:
                    logger.debug(f"AdaOto: Şifre doldurulamadı: {e}")

                time.sleep(0.2)

                # Giriş butonuna tıkla
                login_clicked = False
                for sel in (
                    "button[type='submit']",
                    "input[type='submit']",
                    "button:has-text('Giriş')",
                    "button:has-text('GİRİŞ')",
                    "button:has-text('Login')",
                ):
                    try:
                        btn = page.locator(sel).first
                        if btn.count() > 0:
                            btn.click(timeout=3000)
                            logger.debug(f"AdaOto: Login butonu tıklandı - {sel}")
                            login_clicked = True
                            break
                    except Exception:
                        continue

                # Buton bulunamadıysa Enter'a bas
                if not login_clicked:
                    try:
                        pw_loc.press("Enter")
                        logger.debug("AdaOto: Enter tuşuna basıldı")
                    except Exception:
                        pass
                        
            except Exception as e:
                logger.debug(f"AdaOto: Login form doldurma hatası: {e}")

            try:
                page.wait_for_load_state("domcontentloaded", timeout=6000)
            except Exception:
                pass

            # Login sonrası popup'ları kapat
            time.sleep(0.8)
            self.dismiss_popups(page)
            time.sleep(0.4)
            self.dismiss_popups(page)

        deadline = time.time() + settings.ada_playwright_login_timeout_seconds
        last_popup_check = 0.0
        last_debug_log = 0.0
        last_auto_login_attempt = 0.0
        
        while time.time() < deadline:
            now = time.time()
            
            # Her 1 saniyede bir popup kontrolü yap
            if now - last_popup_check >= 1.0:
                popup_dismissed = self.dismiss_popups(page)
                if popup_dismissed:
                    logger.debug("AdaOto: Popup kapatıldı, login deneniyor...")
                    maybe_auto_login()
                last_popup_check = now
            
            # Token kontrolü - localStorage veya sessionStorage'da 't' var mı?
            try:
                token = page.evaluate(
                    "() => (window.localStorage && window.localStorage.getItem('t')) || (window.sessionStorage && window.sessionStorage.getItem('t'))"
                )
            except Exception:
                token = None

            # Bazı hesaplarda token storage'a yazılmayabiliyor. Bu durumda sayfaya erişim
            # (örn. search input'un görünmesi) ile login'i doğrula.
            logged_in_by_dom = False
            try:
                if "/web/login" not in str(getattr(page, "url", "") or ""):
                    loc = page.locator("textarea#searchInput, textarea.productSearch, input[placeholder*='Ara' i]").first
                    if loc.count() > 0:
                        try:
                            loc.wait_for(timeout=700, state="visible")
                            logged_in_by_dom = True
                        except Exception:
                            pass
            except Exception:
                logged_in_by_dom = False

            if (token and str(token).strip()) or logged_in_by_dom:
                self._pw_context = context
                self._pw_page = page
                
                if token and str(token).strip():
                    logger.info("AdaOto Playwright: Token bulundu! Login başarılı!")
                else:
                    logger.info("AdaOto Playwright: Login başarılı (DOM doğrulandı; token storage boş olabilir)")
                
                # Login başarılı, son bir kez popup'ları temizle
                time.sleep(0.6)
                self.dismiss_popups(page)
                time.sleep(0.3)
                self.dismiss_popups(page)
                
                # Search sayfasına git (API çağrıları için gerekli - eski kodda böyle)
                try:
                    logger.info("AdaOto: Navigating to /web/b2b/search...")
                    page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded", timeout=10000)
                    time.sleep(0.6)
                    self.dismiss_popups(page)
                    logger.info("AdaOto: Search page loaded successfully")
                except Exception as e:
                    logger.debug(f"Search sayfasına gidilemedi: {e}")
                
                return

            # Token yoksa login dene
            if (now - last_auto_login_attempt) >= 2.0:
                last_auto_login_attempt = now
                maybe_auto_login()
            
            time.sleep(0.2)

            if (now - last_debug_log) >= 10.0:
                last_debug_log = now
                try:
                    token_dbg = None
                    try:
                        token_dbg = page.evaluate(
                            "() => ({ url: location.href, ss: window.sessionStorage ? window.sessionStorage.getItem('t') : null, ls: window.localStorage ? window.localStorage.getItem('t') : null })"
                        )
                    except Exception:
                        token_dbg = None
                    logger.debug(
                        "AdaOto Playwright: waiting for token; state=%s",
                        token_dbg,
                    )
                except Exception:
                    pass

            time.sleep(0.2)

        raise RuntimeError("AdaOto Playwright auto-login timed out")

    def trigger_search_and_capture(self, query: str) -> list[dict[str, Any]]:
        """UI'dan arama tetikle ve API response'larını yakala (eski kod mantığı)."""
        self.ensure_logged_in()
        assert self._pw_page is not None
        assert self._pw_context is not None

        # Navigate to search page
        logger.info("AdaOto: Navigating to search page...")
        try:
            if "/web/b2b/search" not in (self._pw_page.url or ""):
                self._pw_page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded", timeout=10000)
        except Exception:
            self._pw_page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded", timeout=10000)
        try:
            self._pw_page.wait_for_load_state("domcontentloaded", timeout=6000)
        except Exception:
            pass
        logger.info("AdaOto: Search page loaded")
        
        # Click "Stokta Olanlar" button
        try:
            stock_button = self._pw_page.locator("div.stockOptionsBtn input[type='radio'][value='2']")
            stock_button.click()
            try:
                self._pw_page.wait_for_timeout(250)
            except Exception:
                pass
            logger.info("AdaOto: Clicked 'Stokta Olanlar' button")
        except Exception as e:
            logger.warning("AdaOto: Failed to click 'Stokta Olanlar' button: %s", e)

        # Setup response/request capture
        captured_product_search_rows: list[dict[str, Any]] = []
        captured_remaining_rows: list[dict[str, Any]] = []

        def on_response(resp: Any) -> None:
            try:
                url = resp.url
                if "/Service/JsonService.svc/" not in url:
                    return
                if resp.status != 200:
                    return

                try:
                    data = resp.json()
                except Exception:
                    return

                if "RemainingProducts" in url:
                    raw = None
                    try:
                        raw = data.get("RemainingProductsResult")
                    except Exception:
                        raw = None
                    if raw:
                        try:
                            payload = json.loads(raw) if isinstance(raw, str) else raw
                        except Exception:
                            payload = None
                        if isinstance(payload, dict):
                            parsed_rows = payload.get("ResultDetailed", [])
                            if isinstance(parsed_rows, list) and parsed_rows:
                                captured_remaining_rows.extend([r for r in parsed_rows if isinstance(r, dict)])
                elif "ProductSearch" in url:
                    raw = None
                    try:
                        raw = data.get("ProductSearchResult")
                    except Exception:
                        raw = None
                    if raw:
                        try:
                            search_payload = json.loads(raw) if isinstance(raw, str) else raw
                        except Exception:
                            search_payload = None
                        if isinstance(search_payload, dict):
                            inline_rows = search_payload.get("ResultDetailed", [])
                            if isinstance(inline_rows, list) and inline_rows:
                                captured_product_search_rows.clear()
                                captured_product_search_rows.extend([r for r in inline_rows if isinstance(r, dict)])
            except Exception:
                pass

        self._pw_context.on("response", on_response)

        # Trigger search
        try:
            search_input = self._pw_page.locator("textarea#searchInput")
            if search_input.count() > 0:
                logger.info("AdaOto: Found textarea#searchInput")
                search_input.fill(query)
                search_input.press("Enter")
                logger.info("AdaOto: Search triggered with query: %s", query)
            else:
                search_input = self._pw_page.locator("input[placeholder*='Ara']").first
                logger.info("AdaOto: Found input placeholder Ara")
                search_input.fill(query)
                search_input.press("Enter")
                logger.info("AdaOto: Search triggered with query: %s", query)
        except Exception as e:
            logger.warning("AdaOto: Failed to trigger search: %s", e)

        # Wait for API responses (ProductSearch or RemainingProducts)
        capture_timeout_s = float(getattr(settings, "request_timeout_seconds", 30) or 30)
        capture_timeout_s = max(8.0, min(25.0, capture_timeout_s))
        deadline = time.time() + capture_timeout_s
        logger.info("AdaOto: Waiting for API responses...")
        while time.time() < deadline:
            if captured_product_search_rows or captured_remaining_rows:
                break
            try:
                self._pw_page.wait_for_timeout(250)
            except Exception:
                time.sleep(0.25)

        # RemainingProducts sometimes arrives later than ProductSearch
        if captured_product_search_rows and not captured_remaining_rows:
            extra_s = max(2.0, min(6.0, capture_timeout_s / 4.0))
            extra_deadline = time.time() + extra_s
            while time.time() < extra_deadline and not captured_remaining_rows:
                try:
                    self._pw_page.wait_for_timeout(250)
                except Exception:
                    time.sleep(0.25)

        # Wait for results to load
        logger.info("AdaOto: Waiting for results to load...")
        try:
            self._pw_page.wait_for_selector(
                "div.productCode-cell, datatable-body-row, [role='row']",
                timeout=8000,
                state="attached",
            )
        except Exception:
            pass

        # Depo isimlerini DOM'dan çek
        warehouse_names = {}
        try:
            warehouse_headers = self._pw_page.locator("div.header-cell span.warehouseSpan").all()
            for idx, header in enumerate(warehouse_headers):
                try:
                    warehouse_name = header.inner_text(timeout=1000)
                    if warehouse_name:
                        # WarehouseID'yi bilmiyoruz ama sırayla eşleştireceğiz
                        warehouse_names[idx] = warehouse_name.strip()
                        logger.debug(f"Warehouse {idx}: {warehouse_name.strip()}")
                except Exception:
                    continue
            logger.info(f"AdaOto: Found {len(warehouse_names)} warehouse names from DOM")
        except Exception as e:
            logger.warning(f"AdaOto: Failed to extract warehouse names: {e}")

        # Stok kodlarını DOM'dan çek - productCode-cell class'ından
        product_codes = {}
        try:
            try:
                self._pw_page.wait_for_selector("div.productCode-cell", timeout=4000, state="attached")
            except Exception:
                pass
            code_cells = self._pw_page.locator("div.productCode-cell").all()
            for idx, cell in enumerate(code_cells):
                try:
                    # JavaScript ile temiz stok kodunu al - span ve diğer elementleri hariç tut
                    code = self._pw_page.evaluate(
                        """(idx) => {
                            const cells = document.querySelectorAll('div.productCode-cell');
                            if (!cells[idx]) return '';
                            
                            // Cell'in direkt text içeriğini al (child node'ları hariç)
                            let text = '';
                            for (const node of cells[idx].childNodes) {
                                if (node.nodeType === Node.TEXT_NODE) {
                                    text += node.textContent;
                                }
                            }
                            
                            return text.trim();
                        }""",
                        idx
                    )
                    
                    if code:
                        product_codes[idx] = code
                        logger.debug(f"AdaOto Product Code {idx}: {code}")
                except Exception as e:
                    logger.debug(f"Failed to extract product code {idx}: {e}")
                    continue
            logger.info(f"AdaOto: Found {len(product_codes)} product codes from DOM")
        except Exception as e:
            logger.warning(f"AdaOto: Failed to extract product codes: {e}")

        rows: list[dict[str, Any]] = []

        # Prefer RemainingProducts (more complete), otherwise fallback to ProductSearch inline rows.
        if captured_remaining_rows:
            parsed_rows = captured_remaining_rows
            try:
                logger.debug(
                    "RemainingProducts sample row keys: %s",
                    list(parsed_rows[0].keys()) if parsed_rows else [],
                )
            except Exception:
                pass
            for idx, row in enumerate(parsed_rows):
                row["_warehouse_names"] = warehouse_names
                if idx in product_codes:
                    row["_product_code_dom"] = product_codes[idx]
            rows.extend(parsed_rows)

        # Try ProductSearch inline results
        if not rows and captured_product_search_rows:
            try:
                inline_rows = captured_product_search_rows
                if inline_rows:
                    logger.info(
                        "ProductSearch sample row: %s",
                        json.dumps(inline_rows[0], ensure_ascii=False)[:1000],
                    )
                    if inline_rows[0].get("Availability"):
                        logger.info(
                            "Availability sample: %s",
                            json.dumps(inline_rows[0]["Availability"][:2], ensure_ascii=False),
                        )
                    for idx, row in enumerate(inline_rows):
                        row["_warehouse_names"] = warehouse_names
                        if idx in product_codes:
                            row["_product_code_dom"] = product_codes[idx]
                    rows.extend(inline_rows)
            except Exception:
                pass

        # Remove listener
        try:
            self._pw_context.remove_listener("response", on_response)
        except Exception:
            pass

        logger.info(f"AdaOto: Captured {len(rows)} products from API responses")
        return rows

    def post_json_with_headers(self, url: str, body: Any, headers: dict[str, str]) -> Any:
        """Post JSON using in-page fetch (eski kod gibi)."""
        self.ensure_logged_in()
        assert self._pw_page is not None

        # Header'ları manuel göndermeden fetch yap - tarayıcı otomatik ekler
        js_code = """async ({url, body}) => {
            const response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json;charset=UTF-8'
                },
                body: JSON.stringify(body),
                credentials: 'include'
            });
            
            const text = await response.text();
            let json = null;
            try {
                json = JSON.parse(text);
            } catch (e) {
                json = null;
            }
            
            return {
                status: response.status,
                ok: response.ok,
                text: text,
                json: json
            };
        }"""

        try:
            result = self._pw_page.evaluate(js_code, {"url": url, "body": body})
            status = result.get("status", 0)
            
            if status != 200:
                logger.error(f"AdaOto API call failed: {url} - Status: {status}")
                logger.error(f"Response text: {result.get('text', '')[:500]}")
                return {}
            
            json_result = result.get("json")
            if not json_result:
                logger.error(f"AdaOto API returned empty JSON: {url}")
                logger.error(f"Response text: {result.get('text', '')[:500]}")
                return {}
            
            logger.debug(f"AdaOto API call successful: {url}")
            return json_result
        except Exception as e:
            logger.error(f"AdaOto in-page fetch failed: {e}")
            return {}
