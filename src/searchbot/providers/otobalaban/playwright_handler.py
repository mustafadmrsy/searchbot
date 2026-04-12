"""Otobalaban Playwright handler."""

from __future__ import annotations

import atexit
import json
import logging
import time
from typing import Any

from playwright.sync_api import sync_playwright

from searchbot.core.config import settings
from searchbot.providers.otobalaban.javascript import (
    CLICK_STOCK_FILTER_JS,
    COLLECT_STOCK_CODES_JS,
    DISPATCH_SEARCH_CLICK_JS,
    INSTALL_HOOKS_JS,
    WAREHOUSE_EXTRACTION_JS,
)

logger = logging.getLogger(__name__)


class PlaywrightHandler:
    """Otobalaban için Playwright işlemlerini yöneten sınıf."""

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

    def post_json_with_headers(self, url: str, body: Any, headers: dict[str, str]) -> Any:
        """Playwright page üzerinden JSON POST request yapar."""
        self.ensure_logged_in()
        assert self._pw_page is not None

        safe_headers: dict[str, str] = {}
        for k, v in (headers or {}).items():
            lk = str(k).lower().strip()
            if lk in {"host", "content-length"}:
                continue
            kk = str(k).strip()
            if not kk:
                continue
            safe_headers[kk] = str(v)

        cookie = self.get_cookie_header()
        if cookie:
            safe_headers["Cookie"] = cookie

        lowered = {str(k).lower(): k for k in safe_headers.keys()}
        if "content-type" not in lowered:
            safe_headers["content-type"] = "application/json"
        if "accept" not in lowered:
            safe_headers["accept"] = "application/json, text/plain, */*"

        payload_json = json.dumps(body)
        js = """
        async ({ url, headers, payload }) => {
          const r = await fetch(url, {
            method: 'POST',
            headers,
            body: payload,
            credentials: 'include'
          });
          let j = null;
          let t = null;
          try { j = await r.json(); } catch (e) { j = null; }
          try { t = await r.text(); } catch (e) { t = null; }
          return { status: r.status, ok: r.ok, json: j, text: t };
        }
        """

        result = self._pw_page.evaluate(js, {"url": url, "headers": safe_headers, "payload": payload_json})
        status = int(result.get("status") or 0)
        if status != 200:
            snippet = ""
            try:
                snippet = json.dumps(result.get("json"), ensure_ascii=False)[:400]
            except Exception:
                snippet = ""
            if not snippet:
                try:
                    snippet = str(result.get("text") or "")[:400]
                except Exception:
                    snippet = ""
            time.sleep(2)
            raise RuntimeError(f"Playwright(fetch) failed: {status} {snippet}")

        return result.get("json")

    def dismiss_popups(self, page: Any) -> bool:
        """Popup'ları kapatmaya çalışır."""
        dismissed = False

        # Ant Design modal (e.g. "Borç Hatırlatma") can block the UI.
        # Close it via the header X button or the footer "Kapat" button.
        try:
            modal = page.locator(".ant-modal-content, .ant-modal-wrap .ant-modal-content").first
            if modal.count() > 0:
                try:
                    close_btn = page.locator(
                        "button.ant-modal-close, button[nz-modal-close], button[aria-label='Close'], .ant-modal-wrap button.ant-modal-close, .ant-modal-wrap button[nz-modal-close], .ant-modal-wrap button[aria-label='Close']"
                    ).first
                    if close_btn.count() > 0:
                        close_btn.click(timeout=1200, force=True)
                        return True
                except Exception:
                    pass

                try:
                    kapat = page.locator(
                        ".ant-modal-footer button:has-text('Kapat'), .ant-modal-wrap .ant-modal-footer button:has-text('Kapat')"
                    ).first
                    if kapat.count() > 0:
                        kapat.click(timeout=1200, force=True)
                        return True
                except Exception:
                    pass

                try:
                    page.keyboard.press("Escape")
                    dismissed = True
                except Exception:
                    pass
        except Exception:
            pass

        # If the modal exists but click is intercepted by overlays, force a DOM-level click.
        try:
            forced = page.evaluate(
                """() => {
                  const root = document.querySelector('.ant-modal-wrap') || document;
                  const q = (sel) => root.querySelector(sel) || document.querySelector(sel);
                  const click = (el) => {
                    if (!el) return false;
                    try {
                      el.scrollIntoView({ block: 'center', inline: 'center' });
                    } catch (e) {}
                    try {
                      el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                      el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
                      el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
                      el.dispatchEvent(new MouseEvent('click', { bubbles: true }));
                    } catch (e) {}
                    try { el.click(); } catch (e) {}
                    return true;
                  };

                  const modal = q('.ant-modal-content');
                  if (!modal) return false;

                  // Header close
                  if (click(q('button[nz-modal-close]')) || click(q('button.ant-modal-close')) || click(q('button[aria-label="Close"]'))) {
                    return true;
                  }
                  // Footer button
                  const btns = Array.from(document.querySelectorAll('.ant-modal-footer button'));
                  const kapat = btns.find(b => /kapat/i.test((b.innerText||'').trim()));
                  if (click(kapat)) return true;

                  // Last resort: remove modal from DOM
                  const wrap = document.querySelector('.ant-modal-wrap');
                  if (wrap) { wrap.remove(); return true; }
                  const mask = document.querySelector('.ant-modal-mask');
                  if (mask) { mask.remove(); return true; }
                  return false;
                }"""
            )
            if forced:
                return True
        except Exception:
            pass

        # Some modals appear a split-second after route change; retry once quickly.
        try:
            modal2 = page.locator(".ant-modal-content").first
            if modal2.count() > 0:
                try:
                    time.sleep(0.2)
                except Exception:
                    pass
                try:
                    close_btn2 = page.locator("button.ant-modal-close, button[nz-modal-close], .ant-modal-close").first
                    if close_btn2.count() > 0:
                        close_btn2.click(timeout=1200, force=True)
                        return True
                except Exception:
                    pass
        except Exception:
            pass

        try:
            btn = page.locator(".swal-modal .swal-button--confirm, .swal-modal .swal-button").first
            if btn.count() > 0:
                try:
                    btn.click(timeout=800, force=True)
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
                    return True
                except Exception:
                    pass
        except Exception:
            pass

        try:
            warn = page.locator("text=/t(ü|u)m\\s+alanlar(ı|i)\\s+doldur(unuz|unuz).*/i").first
            if warn.count() > 0:
                dismissed = True
        except Exception:
            pass

        try:
            warn = page.locator("text=/tekrar\\s+.*kullan(ı|i)cı\\s+giri(ş|s).*/i").first
            if warn.count() > 0:
                dismissed = True
        except Exception:
            pass

        for sel in (
            "button:has-text('Tamam')",
            "button:has-text('OK')",
            "button:has-text('Ok')",
            "button:has-text('Evet')",
            "button:has-text('Kapat')",
            "button:has-text('Devam')",
            "input[type='button'][value='OK']",
            "input[type='button'][value='Tamam']",
            "input[type='submit'][value='OK']",
            "input[type='submit'][value='Tamam']",
        ):
            try:
                b = page.locator(sel).first
                if b.count() == 0:
                    continue
                b.click(timeout=800)
                return True
            except Exception:
                continue

        return dismissed

    def install_js_hooks(self, page: Any) -> None:
        """Sayfaya JavaScript hook'larını yükler."""
        try:
            page.evaluate(INSTALL_HOOKS_JS)
        except Exception:
            return

    def get_token(self) -> str:
        """Session storage'dan token'ı alır."""
        self.ensure_logged_in()
        assert self._pw_page is not None

        token = self._pw_page.evaluate(
            "() => (window.sessionStorage && window.sessionStorage.getItem('t')) || (window.localStorage && window.localStorage.getItem('t'))"
        )
        token = str(token or "").strip()
        if not token:
            raise RuntimeError("Playwright sessionStorage['t'] token not found")
        return token

    def ensure_logged_in(self) -> None:
        """Kullanıcının giriş yapmış olduğundan emin olur."""
        if self._pw_page is not None and self._pw_context is not None:
            return

        pw = sync_playwright().start()
        self._pw = pw

        if settings.otba_playwright_cdp_url:
            browser = pw.chromium.connect_over_cdp(settings.otba_playwright_cdp_url)
            self._pw_browser = browser
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.new_page()
        else:
            context = pw.chromium.launch_persistent_context(
                user_data_dir=settings.otba_playwright_profile_dir,
                headless=settings.otba_playwright_headless,
            )
            try:
                self._pw_browser = getattr(context, "browser", None)
            except Exception:
                self._pw_browser = None
            page = context.new_page()

        page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded")
        self.install_js_hooks(page)

        try:
            page.on(
                "dialog",
                lambda d: (
                    logger.debug("Otobalaban Playwright: auto-accepting dialog: %s", getattr(d, "message", lambda: "")()),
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
            if not settings.otba_username or not settings.otba_password:
                return

            try:
                cur_url = str(getattr(page, "url", "") or "")
            except Exception:
                cur_url = ""
            now = time.time()

            if "/web/login" in cur_url:
                min_delay = 1.0
            else:
                min_delay = 3.0
            if last_auto_login_url == cur_url and (now - last_auto_login_ts) < 3:
                if (now - last_auto_login_ts) < min_delay:
                    return
            last_auto_login_url = cur_url
            last_auto_login_ts = now

            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass

            self.dismiss_popups(page)

            try:
                logger.debug("Otobalaban Playwright: attempting auto-login; url=%s", getattr(page, "url", ""))
            except Exception:
                pass

            try:
                if "/web/login" in str(getattr(page, "url", "") or ""):
                    page.wait_for_selector("input[type='password'], input[name='password']", timeout=8000, state="visible")
            except Exception:
                pass

            try:
                pw_loc = page.locator(
                    "input[type='password'], input[name*='pass' i], input[id*='pass' i], input[placeholder*='şifre' i], input[placeholder*='sifre' i]"
                ).first
                if pw_loc.count() == 0:
                    return
            except Exception:
                return

            attempted_auto_login = True

            try:
                if settings.otba_customer_code:
                    for sel in (
                        "input[name='customercode']",
                        "input[id*='cari' i]",
                        "input[name*='cari' i]",
                        "input[id*='customer' i]",
                        "input[name*='customer' i]",
                        "input[placeholder*='cari' i]",
                        "input[placeholder*='musteri' i]",
                        "input[placeholder*='müşteri' i]",
                    ):
                        loc = page.locator(sel).first
                        if loc.count() == 0:
                            continue
                        try:
                            loc.fill(str(settings.otba_customer_code))
                            break
                        except Exception:
                            continue
            except Exception:
                pass

            try:
                form_filled = page.evaluate(
                    """({ customerCode, username, password }) => {
                      const pw = document.querySelector("input[type='password']")
                        || document.querySelector("input[name*='pass' i]")
                        || document.querySelector("input[id*='pass' i]");
                      if (!pw) return { ok: false, reason: 'no_password' };
                      const form = pw.closest('form') || pw.closest('div') || document;
                      const norm = (s) => (s||'').toLowerCase();
                      const attrs = (i) => norm([i.name, i.id, i.placeholder, i.getAttribute('aria-label')].filter(Boolean).join(' '));
                      const isText = (i) => {
                        const t = norm(i.type);
                        return !t || t === 'text' || t === 'email' || t === 'tel' || t === 'number' || t === 'search';
                      };

                      if (password) {
                        pw.focus();
                        pw.value = password;
                        pw.dispatchEvent(new Event('input', { bubbles: true }));
                        pw.dispatchEvent(new Event('change', { bubbles: true }));
                      }

                      const others = Array.from(form.querySelectorAll('input')).filter(i => i !== pw);
                      const customerInput = others.find(i => isText(i) && /cari|musteri|müşteri|customer|code|kod/.test(attrs(i)));
                      const userInput = others.find(i => isText(i) && /kullan|user|login|email|e-?posta|mail/.test(attrs(i)));

                      let filled = 0;
                      if (customerCode && customerInput) {
                        customerInput.focus();
                        customerInput.value = customerCode;
                        customerInput.dispatchEvent(new Event('input', { bubbles: true }));
                        customerInput.dispatchEvent(new Event('change', { bubbles: true }));
                        filled += 1;
                      }
                      if (username && userInput) {
                        userInput.focus();
                        userInput.value = username;
                        userInput.dispatchEvent(new Event('input', { bubbles: true }));
                        userInput.dispatchEvent(new Event('change', { bubbles: true }));
                        filled += 1;
                      }

                      if (filled < 2) {
                        const textInputs = Array.from(form.querySelectorAll('input')).filter(i => i !== pw && isText(i));
                        if (textInputs.length >= 2) {
                          if (customerCode && !customerInput) {
                            textInputs[0].focus();
                            textInputs[0].value = customerCode;
                            textInputs[0].dispatchEvent(new Event('input', { bubbles: true }));
                            textInputs[0].dispatchEvent(new Event('change', { bubbles: true }));
                          }
                          if (username && !userInput) {
                            textInputs[1].focus();
                            textInputs[1].value = username;
                            textInputs[1].dispatchEvent(new Event('input', { bubbles: true }));
                            textInputs[1].dispatchEvent(new Event('change', { bubbles: true }));
                          }
                          return { ok: true, filled_guess: textInputs.length, mapped: { customer: !!customerInput, user: !!userInput } };
                        }
                        return { ok: false, reason: 'not_enough_inputs', count: textInputs.length, mapped: { customer: !!customerInput, user: !!userInput } };
                      }

                      return { ok: true, mapped: { customer: !!customerInput, user: !!userInput } };
                    }""",
                    {
                        "customerCode": str(settings.otba_customer_code or ""),
                        "username": str(settings.otba_username or ""),
                        "password": str(settings.otba_password or ""),
                    },
                )
                logger.debug("Otobalaban Playwright: form_fill=%s", form_filled)
            except Exception:
                pass

            try:
                pw_loc.fill(str(settings.otba_password))
            except Exception:
                pass

            for sel in (
                "button[type='submit']",
                "input[type='submit']",
                "button:has-text('Giriş')",
                "button:has-text('GİRİŞ')",
                "button:has-text('GIRIS')",
                "button:has-text('Oturum')",
                "button:has-text('OTURUM')",
                "button:has-text('Login')",
                "button:has-text('LOGIN')",
            ):
                btn = page.locator(sel).first
                if btn.count() == 0:
                    continue
                try:
                    btn.click(timeout=3000)
                    break
                except Exception:
                    continue

            try:
                pw_loc.press("Enter")
            except Exception:
                pass

            try:
                page.evaluate(
                    """() => {
                      const match = (t) => /g[ıi]r[ıi]ş|oturum|login/i.test((t||'').trim());
                      const btns = Array.from(document.querySelectorAll('button, input[type=submit]'));
                      for (const b of btns) {
                        const txt = (b.tagName.toLowerCase() === 'input') ? (b.value||'') : (b.innerText||'');
                        if (match(txt)) { b.click(); return true; }
                      }
                      return false;
                    }"""
                )
            except Exception:
                pass

            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:
                    pass

            self.dismiss_popups(page)

        deadline = time.time() + settings.otba_playwright_login_timeout_seconds
        while time.time() < deadline:
            self.dismiss_popups(page)
            try:
                token = page.evaluate(
                    "() => (window.sessionStorage && window.sessionStorage.getItem('t')) || (window.localStorage && window.localStorage.getItem('t'))"
                )
            except Exception:
                token = None

            if token and str(token).strip():
                self._pw_context = context
                self._pw_page = page
                try:
                    page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded")
                except Exception:
                    pass
                try:
                    page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=10000)
                    except Exception:
                        pass

                # A debt reminder modal may appear right after login and block the UI.
                try:
                    deadline2 = time.monotonic() + 3.0
                    while time.monotonic() < deadline2:
                        if not self.dismiss_popups(page):
                            try:
                                if page.locator(".ant-modal-content").count() == 0:
                                    break
                            except Exception:
                                break
                        time.sleep(0.2)
                except Exception:
                    pass

                self.install_js_hooks(page)
                return

            maybe_auto_login()

            if int(time.time()) % 10 == 0:
                try:
                    token_dbg = None
                    try:
                        token_dbg = page.evaluate(
                            "() => ({ url: location.href, ss: window.sessionStorage ? window.sessionStorage.getItem('t') : null, ls: window.localStorage ? window.localStorage.getItem('t') : null })"
                        )
                    except Exception:
                        token_dbg = None
                    logger.debug(
                        "Otobalaban Playwright: waiting for token; state=%s",
                        token_dbg,
                    )
                except Exception:
                    pass

            time.sleep(1)

        raise RuntimeError(
            "Playwright login timeout. A browser window was opened; please login to Otobalaban in that window, then re-run."
        )

    def extract_warehouse_from_dom(self) -> dict[str, Any]:
        """DOM'dan warehouse bilgilerini çıkarır."""
        if self._pw_page is None:
            return {}

        try:
            return self._pw_page.evaluate(WAREHOUSE_EXTRACTION_JS) or {}
        except Exception:
            return {}

    def collect_stock_codes_via_scroll(self, max_seconds: float = 18.0, expected_count: int | None = None) -> list[str]:
        """Scroll yaparak stok kodlarını toplar."""
        if self._pw_page is None:
            return []

        try:
            res = self._pw_page.evaluate(
                COLLECT_STOCK_CODES_JS,
                {"maxSeconds": float(max_seconds), "expectedCount": int(expected_count) if expected_count else 0},
            )
        except Exception:
            res = None
        if not isinstance(res, list):
            return []
        out: list[str] = []
        for x in res:
            s = str(x or "").strip()
            if s:
                out.append(s)
        try:
            logger.debug("Otobalaban: collected %s unique stock codes from DOM", len(out))
        except Exception:
            pass
        return out

    def trigger_search(self, query: str) -> None:
        """Arama işlemini tetikler."""
        assert self._pw_page is not None

        # Session may expire; if we're redirected back to login, re-login and return to search.
        try:
            cur_url = str(getattr(self._pw_page, "url", "") or "")
        except Exception:
            cur_url = ""
        if "/web/login" in cur_url or cur_url.rstrip("/").endswith("/web/login"):
            raise RuntimeError("Redirected to login")

        # Popups (especially Ant Design modals) can appear after route changes and block typing.
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                dismissed = False
                try:
                    dismissed = self.dismiss_popups(self._pw_page)
                except Exception:
                    dismissed = False
                try:
                    if self._pw_page.locator(".ant-modal-content").count() == 0 and not dismissed:
                        break
                except Exception:
                    if not dismissed:
                        break
                time.sleep(0.2)
        except Exception:
            pass

        candidates = [
            "textarea#searchInput",
            "textarea.productSearch",
            "textarea.form-control.productSearch",
            "textarea[placeholder*='Ara' i]",
            "textarea[aria-label*='Ara' i]",
            "input[placeholder*='Ara' i]",
            "input[placeholder*='arama' i]",
            "input[aria-label*='Ara' i]",
            "input[type='search']",
            "input[type='text']:not([name*='cari' i]):not([id*='cari' i]):not([name*='customer' i]):not([id*='customer' i]):not([name*='user' i]):not([id*='user' i]):not([name*='login' i]):not([id*='login' i])",
            "input:not([type]):not([name*='cari' i]):not([id*='cari' i]):not([name*='customer' i]):not([id*='customer' i]):not([name*='user' i]):not([id*='user' i]):not([name*='login' i]):not([id*='login' i])",
        ]

        def find_input(timeout_ms: int) -> Any | None:
            for sel in candidates:
                loc = self._pw_page.locator(sel).first
                try:
                    loc.wait_for(timeout=timeout_ms, state="visible")
                    return loc
                except Exception:
                    continue
            return None

        inp = find_input(2500)
        if inp is None:
            # Recovery path: popups sometimes block the input or we're on a wrong route.
            try:
                self.dismiss_popups(self._pw_page)
            except Exception:
                pass
            try:
                self._pw_page.goto(f"{self.base_url}/web/b2b/search", wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass
            try:
                self._pw_page.wait_for_load_state("domcontentloaded", timeout=12000)
            except Exception:
                pass
            try:
                self.install_js_hooks(self._pw_page)
            except Exception:
                pass
            inp = find_input(8000)

        if inp is None:
            try:
                logger.warning("Otobalaban Playwright: search input not found; url=%s", getattr(self._pw_page, "url", ""))
            except Exception:
                pass
            raise RuntimeError("Search input not found")

        try:
            stock_radio_clicked = self._pw_page.evaluate(CLICK_STOCK_FILTER_JS)
            if stock_radio_clicked:
                logger.debug("Otobalaban Playwright: clicked stock filter radio button")
                time.sleep(1)
        except Exception:
            pass

        try:
            inp.click()
        except Exception:
            pass
        try:
            inp.fill("")
        except Exception:
            pass
        try:
            inp.click()
            self._pw_page.keyboard.type(str(query), delay=35)
        except Exception:
            try:
                inp.fill(query)
            except Exception:
                pass
        try:
            inp.evaluate(
                """(el, value) => {
                  el.focus();
                  el.value = value;
                  el.dispatchEvent(new Event('input', { bubbles: true }));
                  el.dispatchEvent(new Event('change', { bubbles: true }));
                  el.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', bubbles: true }));
                  el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true }));
                }""",
                query,
            )
        except Exception:
            pass

        time.sleep(1.5)

        try:
            inp.press("Enter")
        except Exception:
            try:
                self._pw_page.keyboard.press("Enter")
            except Exception:
                pass

        try:
            clicked = self._pw_page.evaluate(DISPATCH_SEARCH_CLICK_JS)
            if clicked:
                logger.debug("Otobalaban Playwright: dispatched click on div.searchBarB2")
                time.sleep(1.5)
        except Exception as e:
            logger.debug("Otobalaban Playwright: failed to dispatch click on searchBarB2: %s", e)

        for btn_sel in [
            "button:has-text('Ara')",
            "button:has-text('ARA')",
            "button:has-text('Search')",
            "button:has-text('Sorgula')",
            "button[type='submit']",
            "button.btn-primary",
            "button.search-button",
            "i.fa-search",
        ]:
            try:
                b = self._pw_page.locator(btn_sel).first
                if b.count() > 0:
                    b.click(timeout=1500)
                    logger.debug("Otobalaban Playwright: clicked search trigger: %s", btn_sel)
                    time.sleep(1)
                    break
            except Exception:
                continue
