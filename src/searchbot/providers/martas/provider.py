"""Martas provider - Playwright tabanlı."""

from __future__ import annotations

import json
import logging
import time
from decimal import Decimal
from typing import Any

from playwright.sync_api import sync_playwright

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider

logger = logging.getLogger(__name__)


class MartasProvider(Provider):
    """Martas provider - Playwright ile UI'dan arama ve response yakalama."""

    site = "martas"

    def __init__(self, http: HttpClient, auth: AuthCache) -> None:
        super().__init__(http)
        self._auth = auth
        self._pw = None
        self._pw_browser = None
        self._pw_context = None
        self._pw_page = None

    def _cleanup(self) -> None:
        """Playwright kaynaklarını temizle."""
        try:
            if self._pw_page:
                self._pw_page.close()
        except Exception:
            pass
        try:
            if self._pw_context:
                self._pw_context.close()
        except Exception:
            pass
        try:
            if self._pw_browser:
                self._pw_browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._pw_page = None
        self._pw_context = None
        self._pw_browser = None
        self._pw = None

    def _ensure_logged_in(self) -> None:
        """Playwright ile login olur ve session oluşturur."""
        if self._pw_page is not None and self._pw_context is not None and self._pw is not None:
            return

        if not settings.martas_customer_code or not settings.martas_username or not settings.martas_password:
            raise RuntimeError(
                "Martas auto-login requires MARTAS_CUSTOMER_CODE, MARTAS_USERNAME and MARTAS_PASSWORD in .env"
            )

        base_url = settings.martas_base_url.rstrip("/")
        
        self._pw = sync_playwright().start()
        
        # Use a persistent context to keep session across runs and avoid repeated logins.
        context = self._pw.chromium.launch_persistent_context(
            user_data_dir=settings.martas_playwright_profile_dir,
            headless=settings.martas_playwright_headless,
            viewport={"width": 1920, "height": 1080},
            user_agent=settings.martas_user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            locale="tr-TR",
            timezone_id="Europe/Istanbul",
            extra_http_headers={
                "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            },
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-web-security",
                "--disable-features=IsolateOrigins,site-per-process",
            ],
        )
        self._pw_context = context
        try:
            self._pw_browser = getattr(context, "browser", None)
        except Exception:
            self._pw_browser = None
        
        # Automation detection'ı bypass et
        self._pw_context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });
            
            window.navigator.chrome = {
                runtime: {}
            };
            
            Object.defineProperty(navigator, 'plugins', {
                get: () => [1, 2, 3, 4, 5]
            });
            
            Object.defineProperty(navigator, 'languages', {
                get: () => ['tr-TR', 'tr', 'en-US', 'en']
            });
        """)
        
        self._pw_page = self._pw_context.new_page()
        page = self._pw_page

        # Login sayfasına git
        logger.info("Martas: Navigating to login page...")
        page.goto(f"{base_url}/web/login", wait_until="domcontentloaded")

        try:
            page.wait_for_selector("input[name='customercode'], input[name='username'], input[name='password'], input[type='password']", timeout=10000)
        except Exception:
            pass

        # Login formunu doldur
        try:
            # Sayfayı bekle
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass

            # Tüm input'ları bul - Angular form olabilir
            logger.info("Martas: Looking for login inputs...")
            
            # Müşteri kodu - HTML'den: input[name='customercode']
            customer_selectors = [
                "input[name='customercode']",
                "input[name='customerCode']",
                "input#customerCode",
            ]
            
            customer_input = None
            for selector in customer_selectors:
                try:
                    if page.locator(selector).count() > 0:
                        customer_input = page.locator(selector).first
                        logger.info(f"Martas: Found customer input with selector: {selector}")
                        break
                except Exception:
                    continue
            
            if not customer_input:
                raise RuntimeError("Could not find customer code input")
            
            customer_input.fill(str(settings.martas_customer_code))
            try:
                page.keyboard.press("Tab")
            except Exception:
                pass

            # Kullanıcı adı - HTML'den: input[name='username']
            username_selectors = [
                "input[name='username']",
                "input#username",
            ]
            
            username_input = None
            for selector in username_selectors:
                try:
                    if page.locator(selector).count() > 0:
                        username_input = page.locator(selector).first
                        logger.info(f"Martas: Found username input with selector: {selector}")
                        break
                except Exception:
                    continue
            
            if not username_input:
                raise RuntimeError("Could not find username input")
            
            username_input.fill(str(settings.martas_username))
            try:
                page.keyboard.press("Tab")
            except Exception:
                pass

            # Şifre - HTML'den: input[name='password'][type='password']
            password_selectors = [
                "input[name='password']",
                "input[type='password']",
                "input#password",
            ]
            
            password_input = None
            for selector in password_selectors:
                try:
                    if page.locator(selector).count() > 0:
                        password_input = page.locator(selector).first
                        logger.info(f"Martas: Found password input with selector: {selector}")
                        break
                except Exception:
                    continue
            
            if not password_input:
                raise RuntimeError("Could not find password input")
            
            password_input.fill(str(settings.martas_password))

            # Login butonuna tıkla
            login_button_selectors = [
                "button[type='submit']",
                "button:has-text('Giriş')",
                "button:has-text('GİRİŞ')",
                "button:has-text('Login')",
            ]
            
            login_button = None
            for selector in login_button_selectors:
                try:
                    if page.locator(selector).count() > 0:
                        login_button = page.locator(selector).first
                        logger.info(f"Martas: Found login button with selector: {selector}")
                        break
                except Exception:
                    continue
            
            if not login_button:
                raise RuntimeError("Could not find login button")
            
            login_button.click()
            
            logger.info("Martas: Login form submitted, waiting for redirect...")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass

            # Popup kapatma - modal, dialog, close button vb.
            try:
                logger.info("Martas: Checking for popups...")
                # HTML'den: button.ant-modal-close ve button:has-text('Kapat')
                popup_selectors = [
                    "button.ant-modal-close",
                    "button[nz-modal-close]",
                    "button:has-text('Kapat')",
                    "button:has-text('KAPAT')",
                    ".ant-modal-close",
                    "button[aria-label='Close']",
                ]
                
                for selector in popup_selectors:
                    try:
                        if page.locator(selector).count() > 0:
                            page.locator(selector).first.click(timeout=3000)
                            logger.info(f"Martas: Closed popup with selector: {selector}")
                            time.sleep(1)
                            break
                    except Exception:
                        continue
            except Exception as e:
                logger.debug(f"Martas: Popup check failed: {e}")

            # Token kontrolü - storage'da token var mı? (login sonrası biraz gecikebilir)
            deadline = time.time() + int(settings.martas_playwright_login_timeout_seconds or 180)
            token = ""
            while time.time() < deadline:
                try:
                    # Popup varsa kapat (login sonrası borç/uyarı çıkabiliyor)
                    for sel in (
                        "button.ant-modal-close",
                        "button[nz-modal-close]",
                        "button:has-text('Kapat')",
                        ".ant-modal-close",
                        "button[aria-label='Close']",
                    ):
                        try:
                            if page.locator(sel).count() > 0:
                                page.locator(sel).first.click(timeout=800, force=True)
                                break
                        except Exception:
                            continue
                except Exception:
                    pass

                try:
                    token = page.evaluate(
                        """() => {
                          const ss = window.sessionStorage || {};
                          const ls = window.localStorage || {};
                          const keys = ['t','token','access_token','accessToken','jwt','bearer'];
                          for (const k of keys) {
                            const v = (ss.getItem && ss.getItem(k)) || (ls.getItem && ls.getItem(k));
                            if (v && String(v).trim()) return String(v).trim();
                          }
                          // Sometimes token is stored as JSON
                          const cand = (ls.getItem && (ls.getItem('auth') || ls.getItem('user') || ls.getItem('session'))) || '';
                          if (cand) {
                            try {
                              const o = JSON.parse(cand);
                              const v2 = o && (o.t || o.token || o.access_token || o.accessToken);
                              if (v2 && String(v2).trim()) return String(v2).trim();
                            } catch(e) {}
                          }
                          return '';
                        }"""
                    )
                except Exception:
                    token = ""

                if token and str(token).strip():
                    logger.info("Martas: Login successful! Token found.")
                    try:
                        self._auth.set(self.site, "token", str(token).strip())
                    except Exception:
                        pass
                    return

                # Eğer hala login sayfasındaysak, beklemeye devam et
                try:
                    cur_url = str(getattr(page, "url", "") or "")
                    if "/login" not in cur_url.lower() and "/web/login" not in cur_url.lower():
                        # login'den çıktık ama token yoksa yine biraz bekle
                        pass
                except Exception:
                    pass

                time.sleep(1)

            raise RuntimeError("Martas login failed: token not found (timeout)")

        except Exception as e:
            logger.error(f"Martas: Login failed: {e}")
            raise RuntimeError(f"Martas login failed: {e}")

    def search(self, query: str) -> list[NormalizedProduct]:
        """Ürün araması yap - UI'dan tetikle ve response yakala."""
        try:
            self._ensure_logged_in()
            
            page = self._pw_page
            base_url = settings.martas_base_url.rstrip("/")

            # Response yakalama için listener - ÖNCE ekle (page.on kullan, context.on değil!)
            captured = {}

            def on_response(resp: Any) -> None:
                try:
                    url = resp.url
                    if "/Service/JsonService.svc/" not in url:
                        return
                    if resp.status != 200:
                        return

                    if "RemainingProducts" in url:
                        logger.info(f"Martas: Captured RemainingProducts response from {url}")
                        try:
                            captured["data"] = resp.json()
                        except Exception:
                            try:
                                txt = resp.text()
                                captured["data"] = json.loads(txt) if txt else {}
                            except Exception:
                                captured["data"] = {}
                    elif "ProductSearch" in url:
                        logger.info(f"Martas: Captured ProductSearch response from {url}")
                        try:
                            captured["product_search"] = resp.json()
                        except Exception:
                            pass
                except Exception as e:
                    logger.debug(f"Martas: Response handler error: {e}")

            page.on("response", on_response)
            logger.info("Martas: Response listener attached to page")

            # Search sayfasına git - login sayfasındaysa tekrar login ol
            logger.info("Martas: Navigating to search page...")
            page.goto(f"{base_url}/web/b2b/search", wait_until="domcontentloaded")
            time.sleep(3)
            
            # Login sayfasına dönmüş mü kontrol et
            current_url = page.url or ""
            if "/login" in current_url.lower():
                logger.warning("Martas: Redirected to login page, re-authenticating...")
                self._pw_page = None
                self._pw_context = None
                self._pw = None
                self._ensure_logged_in()
                page = self._pw_page
                
                # Listener'ı tekrar ekle
                page.on("response", on_response)
                
                # Search sayfasına tekrar git
                page.goto(f"{base_url}/web/b2b/search", wait_until="domcontentloaded")
                time.sleep(3)

            # Stokta Olanlar butonuna tıkla - ARAMA YAPMADAN ÖNCE (JavaScript evaluate ile)
            try:
                stock_radio_clicked = page.evaluate(
                    """() => {
                      // Look for radio button with value="2" (Stokta Olanlar)
                      const radios = Array.from(document.querySelectorAll('input[type="radio"][name="radio"]'));
                      for (const radio of radios) {
                        if (radio.value === '2') {
                          radio.click();
                          return true;
                        }
                      }
                      // Fallback: click the stockOptionsBtn div that contains "Stokta Olanlar"
                      const stockBtns = Array.from(document.querySelectorAll('.stockOptionsBtn'));
                      for (const btn of stockBtns) {
                        const text = btn.innerText.toLowerCase();
                        if (text.includes('stokta olan')) {
                          btn.click();
                          return true;
                        }
                      }
                      return false;
                    }"""
                )
                if stock_radio_clicked:
                    logger.info("Martas: Clicked 'Stokta Olanlar' radio button via JavaScript")
                    time.sleep(1)
                else:
                    logger.warning("Martas: 'Stokta Olanlar' radio button not found")
            except Exception as e:
                logger.warning(f"Martas: Failed to click stock radio: {e}")

            # Depo isimlerini DOM'dan çek
            warehouse_names = {}
            try:
                warehouse_headers = page.locator("div.header-cell span.warehouseSpan").all()
                for idx, header in enumerate(warehouse_headers):
                    try:
                        warehouse_name = header.inner_text(timeout=1000)
                        if warehouse_name:
                            warehouse_names[idx] = warehouse_name.strip()
                            logger.debug(f"Martas Warehouse {idx}: {warehouse_name.strip()}")
                    except Exception:
                        continue
                logger.info(f"Martas: Found {len(warehouse_names)} warehouse names from DOM")
            except Exception as e:
                logger.warning(f"Martas: Failed to extract warehouse names: {e}")

            # Stok kodlarını DOM'dan çek - productCode-cell class'ından
            product_codes = {}
            try:
                time.sleep(2)  # Ürünlerin yüklenmesini bekle
                code_cells = page.locator("div.productCode-cell").all()
                for idx, cell in enumerate(code_cells):
                    try:
                        # JavaScript ile temiz stok kodunu al - span ve diğer elementleri hariç tut
                        code = page.evaluate(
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
                            logger.debug(f"Martas Product Code {idx}: {code}")
                    except Exception as e:
                        logger.debug(f"Failed to extract product code {idx}: {e}")
                        continue
                logger.info(f"Martas: Found {len(product_codes)} product codes from DOM")
            except Exception as e:
                logger.warning(f"Martas: Failed to extract product codes: {e}")

            # Arama inputunu bul ve doldur - JavaScript evaluate ile (timeout sorununu çözmek için)
            try:
                search_triggered = page.evaluate(
                    """(query) => {
                      const searchInput = document.querySelector('textarea#searchInput.productSearch') ||
                                         document.querySelector('textarea#searchInput') ||
                                         document.querySelector('input#searchInput');
                      if (!searchInput) return false;
                      
                      searchInput.focus();
                      searchInput.value = query;
                      
                      // Trigger input event for Angular
                      searchInput.dispatchEvent(new Event('input', { bubbles: true }));
                      searchInput.dispatchEvent(new Event('change', { bubbles: true }));
                      
                      // Trigger Enter key
                      const enterEvent = new KeyboardEvent('keydown', {
                        key: 'Enter',
                        code: 'Enter',
                        keyCode: 13,
                        which: 13,
                        bubbles: true
                      });
                      searchInput.dispatchEvent(enterEvent);
                      
                      return true;
                    }""",
                    query
                )
                
                if search_triggered:
                    logger.info(f"Martas: Search triggered with query: {query}")
                else:
                    logger.warning("Martas: Failed to find search input")
            except Exception as e:
                logger.warning(f"Martas: Failed to trigger search: {e}")

            # Response'ların gelmesini bekle - RemainingProducts için
            logger.info("Martas: Waiting for RemainingProducts response...")
            deadline = time.time() + 25
            while time.time() < deadline and "data" not in captured:
                try:
                    page.wait_for_timeout(250)
                except Exception:
                    time.sleep(0.25)
            
            logger.info(f"Martas: Captured data: {'data' in captured}")

            # Response'lardan ürünleri çıkar
            rows: list[dict[str, Any]] = []

            if "data" in captured:
                data = captured.get("data")
                
                # RemainingProducts response'unu parse et
                if isinstance(data, dict):
                    # RemainingProductsResult içinde olabilir
                    if "RemainingProductsResult" in data:
                        raw = data.get("RemainingProductsResult")
                        if raw:
                            try:
                                payload = json.loads(raw) if isinstance(raw, str) else raw
                                if isinstance(payload, dict):
                                    parsed_rows = payload.get("ResultDetailed", [])
                                    if parsed_rows:
                                        rows.extend(parsed_rows)
                            except Exception as e:
                                logger.warning(f"Martas: Failed to parse RemainingProductsResult: {e}")
                    
                    # Direkt ResultDetailed olabilir
                    elif "ResultDetailed" in data:
                        parsed_rows = data.get("ResultDetailed", [])
                        if parsed_rows:
                            rows.extend(parsed_rows)

            # ProductSearch'ten de dene
            if not rows and "product_search" in captured:
                data = captured.get("product_search")
                if isinstance(data, dict):
                    if "ProductSearchResult" in data:
                        raw = data.get("ProductSearchResult")
                        if raw:
                            try:
                                payload = json.loads(raw) if isinstance(raw, str) else raw
                                if isinstance(payload, dict):
                                    parsed_rows = payload.get("ResultDetailed", [])
                                    if parsed_rows:
                                        rows.extend(parsed_rows)
                            except Exception as e:
                                logger.warning(f"Martas: Failed to parse ProductSearchResult: {e}")

            logger.info(f"Martas: Captured {len(rows)} products from API responses")

            # Depo isimlerini ve stok kodlarını row'lara ekle
            for idx, row in enumerate(rows):
                row["_warehouse_names"] = warehouse_names
                # DOM'dan gelen stok kodunu ekle
                if idx in product_codes:
                    row["_product_code_dom"] = product_codes[idx]

            # Normalize et
            products: list[NormalizedProduct] = []
            for row in rows:
                product = self._normalize_product(row)
                if product:
                    products.append(product)

            logger.info(f"Martas: Normalized {len(products)} products")
            return products

        except Exception as e:
            logger.error(f"Martas search error: {e}")
            return []
        finally:
            self._cleanup()

    def _normalize_product(self, row: dict[str, Any]) -> NormalizedProduct | None:
        """Ürün verisini normalize et."""
        try:
            # Ürün adı
            name = row.get("Name_PType", "")
            if not name:
                return None

            # Marka
            brand = row.get("Brand", "")

            # OEM kodu
            oem_code = row.get("OemNr", "")

            # Stok kodu - DOM'dan gelen temiz kodu kullan (PUR-LS1042 gibi)
            stock_code = (row.get("_product_code_dom") or "").strip()
            if not stock_code:
                for k in ("SupplierNr", "StockCode", "ProductCode", "Code", "StokKodu"):
                    v = row.get(k)
                    if isinstance(v, str) and v.strip():
                        stock_code = v.strip()
                        break
                    if v is not None:
                        try:
                            sv = str(v).strip()
                            if sv:
                                stock_code = sv
                                break
                        except Exception:
                            pass
            if not stock_code:
                stock_code = (oem_code or "").strip()

            # Fiyatlar
            list_price = self._to_decimal(row.get("ListPriceWoVAT"))
            if list_price is None:
                for k in ("ListPrice", "ListPriceWoVat", "ListPriceWoVAT", "ListPriceWVat"):
                    if row.get(k) is None:
                        continue
                    list_price = self._to_decimal(row.get(k))
                    if list_price is not None:
                        break

            net_price_without_vat = self._to_decimal(row.get("NetPriceWoVat"))
            if net_price_without_vat is None:
                for k in ("NetPrice", "Price", "NetPriceWithoutVat"):
                    if row.get(k) is None:
                        continue
                    net_price_without_vat = self._to_decimal(row.get(k))
                    if net_price_without_vat is not None:
                        break

            net_price_with_vat = self._to_decimal(row.get("NetPriceWVat"))
            if net_price_with_vat is None:
                for k in ("NetPriceWithVat", "VatIncludedPrice"):
                    if row.get(k) is None:
                        continue
                    net_price_with_vat = self._to_decimal(row.get(k))
                    if net_price_with_vat is not None:
                        break

            cost = None
            for k in ("Cost", "KdvliMaliyet", "KDVliMaliyet", "KdvSizMaliyet", "KDVsizMaliyet"):
                if row.get(k) is None:
                    continue
                cost = self._to_decimal(row.get(k))
                if cost is not None:
                    break

            discount_rate = None
            for k in ("Discount", "DiscountRate", "Iskonto", "IskontoOrani", "IskontoYuzde"):
                if row.get(k) is None:
                    continue
                discount_rate = self._to_decimal(row.get(k))
                if discount_rate is not None:
                    break

            currency = None
            try:
                c = row.get("Currency")
                currency = str(c).strip() if c is not None else None
            except Exception:
                currency = None
            if not currency:
                currency = "TRY"

            # DOM'dan gelen depo isimleri
            dom_warehouse_names = row.get("_warehouse_names", {})

            # Depo bilgileri
            availability = row.get("Availability", [])
            warehouses = {}
            total_stock = 0

            for idx, warehouse_info in enumerate(availability):
                warehouse_id = warehouse_info.get("WarehouseID")
                amount = warehouse_info.get("Amount", 0)
                availability_state = warehouse_info.get("AvailabilityState", 0)

                # Sadece stok > 0 olanları ekle
                if amount and amount > 0:
                    # DOM'dan gelen ismi kullan
                    warehouse_name = dom_warehouse_names.get(idx, f"Depo {warehouse_id}")

                    warehouses[warehouse_name] = {
                        "miktar": amount,
                        "durum": "Stokta Var" if availability_state == 1 else ("Sınırlı Stok" if availability_state in [8, 9] else "Bilinmiyor"),
                    }

                    total_stock += amount

            # Resim var mı?
            has_picture = row.get("PictureExists", False)

            # Birim
            unit = row.get("UnitType", "")

            # Minimum sipariş miktarı
            min_order = row.get("MinimumOrderAmount", 1)

            return NormalizedProduct(
                site=self.site,
                stock_code=stock_code,
                product_name=name,
                brand=brand,
                oem_code=oem_code,
                price=net_price_without_vat,
                stock=total_stock,
                list_price=list_price,
                net_price_without_vat=net_price_without_vat,
                net_price_with_vat=net_price_with_vat,
                cost=cost,
                discount_rate=discount_rate,
                currency=currency,
                availability=warehouses if warehouses else None,
                unit=unit,
                min_order_quantity=min_order,
                has_picture=has_picture,
            )

        except Exception as e:
            logger.warning(f"Martas normalize error: {e}")
            return None

    def _to_decimal(self, value: Any) -> Decimal | None:
        """Değeri Decimal'e çevir."""
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except Exception:
            return None
