from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.logging_config import configure_logging
from searchbot.manager import BotManager


DEFAULT_SITES = ["otobalaban", "aksay", "adaoto", "dega", "martas", "omuroto"]


def _query_variants(q: str) -> list[str]:
    raw = (q or "").strip()
    if not raw:
        return []

    no_space = "".join(raw.split())
    upper = raw.upper()
    no_space_upper = no_space.upper()
    
    # Remove dashes/hyphens for variant matching
    no_dash = raw.replace("-", "").replace("−", "")
    no_dash_upper = no_dash.upper()

    out: list[str] = []
    for v in (raw, no_space, upper, no_space_upper, no_dash, no_dash_upper):
        vv = (v or "").strip()
        if not vv:
            continue
        if vv not in out:
            out.append(vv)
    return out


def _query_variants_for_site(site: str, q: str) -> list[str]:
    qs = _query_variants(q)
    if not qs:
        return []

    # Playwright tabanlı sitelerde varyant sayısını azaltıp süreyi düşür.
    # Genelde en faydalı iki form: raw ve boşluksuz.
    slow_sites = {"adaoto", "martas", "omuroto", "otobalaban", "dega"}
    if (site or "").strip().lower() in slow_sites:
        raw = qs[0]
        no_space = "".join((q or "").strip().split())
        out: list[str] = []
        for v in (raw, no_space):
            vv = (v or "").strip()
            if vv and vv not in out:
                out.append(vv)
        return out or [raw]

    return qs


def _is_zero_stock(v: object) -> bool:
    if v is None:
        return False
    try:
        if isinstance(v, bool):
            return False
        if isinstance(v, int):
            return v == 0
        if isinstance(v, float):
            return v == 0.0
        s = str(v).strip()
        if not s:
            return False
        return s in {"0", "0.0", "0,0"}
    except Exception:
        return False


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("SearchBot")
        self.geometry("980x660")

        self._bg = "#0b1220"
        self._card = "#0f1b2e"
        self._card2 = "#10233d"
        self._text = "#e5e7eb"
        self._muted = "#9ca3af"
        self._accent = "#3b82f6"
        self._accent2 = "#2563eb"
        self._danger = "#ef4444"
        self._border = "#1f2a44"
        self.configure(bg=self._bg)

        self._running = False
        self._results: list[dict] = []
        self._run_start_ts: float | None = None
        self._timer_after_id: str | None = None

        self._style = ttk.Style()
        try:
            self._style.theme_use("clam")
        except Exception:
            pass
        self._style.configure(
            "SB.Treeview",
            background=self._card,
            fieldbackground=self._card,
            foreground=self._text,
            rowheight=26,
            bordercolor=self._border,
            lightcolor=self._border,
            darkcolor=self._border,
        )
        self._style.configure(
            "SB.Treeview.Heading",
            background=self._card2,
            foreground=self._text,
            relief="flat",
            padding=(8, 6),
        )
        self._style.map(
            "SB.Treeview",
            background=[("selected", "#1e3a8a")],
            foreground=[("selected", "#ffffff")],
        )
        self._style.configure(
            "SB.TScrollbar",
            background=self._card2,
            troughcolor=self._card,
            bordercolor=self._border,
            lightcolor=self._border,
            darkcolor=self._border,
            arrowcolor=self._text,
        )
        self._style.configure(
            "SB.Horizontal.TProgressbar",
            background=self._accent,
            troughcolor=self._card,
            bordercolor=self._border,
            lightcolor=self._border,
            darkcolor=self._border,
        )

        self.option_add("*Font", "SegoeUI 10")

        container = tk.Frame(self, bg=self._bg)
        container.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)

        header = tk.Frame(container, bg=self._bg)
        header.pack(fill=tk.X)
        tk.Label(
            header,
            text="SearchBot",
            fg=self._text,
            bg=self._bg,
            font=("SegoeUI", 14, "bold"),
        ).pack(side=tk.LEFT)
        self.status_pill_var = tk.StringVar(value="Hazır")
        self.status_pill = tk.Label(
            header,
            textvariable=self.status_pill_var,
            fg=self._muted,
            bg=self._bg,
            font=("SegoeUI", 10),
        )
        self.status_pill.pack(side=tk.RIGHT)

        grid = tk.Frame(container, bg=self._bg)
        grid.pack(fill=tk.BOTH, expand=True, pady=(14, 0))

        left = tk.Frame(grid, bg=self._bg)
        left.pack(side=tk.LEFT, fill=tk.Y)
        right = tk.Frame(grid, bg=self._bg)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        top_card = tk.Frame(left, bg=self._card, highlightbackground=self._border, highlightthickness=1)
        top_card.pack(fill=tk.X)
        top_inner = tk.Frame(top_card, bg=self._card)
        top_inner.pack(fill=tk.X, padx=14, pady=14)

        tk.Label(top_inner, text="Sorgu", fg=self._muted, bg=self._card).grid(row=0, column=0, sticky="w")
        self.query_var = tk.StringVar(value="")
        self.query_entry = tk.Entry(
            top_inner,
            textvariable=self.query_var,
            width=34,
            bg="#0b162a",
            fg=self._text,
            insertbackground=self._text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self._border,
            highlightcolor=self._accent,
        )
        self.query_entry.grid(row=1, column=0, sticky="we", pady=(6, 0))

        actions = tk.Frame(top_inner, bg=self._card)
        actions.grid(row=2, column=0, sticky="we", pady=(12, 0))
        self.run_btn = tk.Button(
            actions,
            text="Çalıştır",
            command=self.on_run,
            bg=self._accent,
            fg="#ffffff",
            activebackground=self._accent2,
            activeforeground="#ffffff",
            relief="flat",
            padx=14,
            pady=8,
        )
        self.run_btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.install_btn = tk.Button(
            actions,
            text="Chromium Kur",
            command=self.on_install_chromium,
            bg="#111827",
            fg=self._text,
            activebackground="#0b1220",
            activeforeground=self._text,
            relief="flat",
            padx=14,
            pady=8,
        )
        self.install_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(10, 0))

        top_inner.grid_columnconfigure(0, weight=1)

        sites_card = tk.Frame(left, bg=self._card, highlightbackground=self._border, highlightthickness=1)
        sites_card.pack(fill=tk.X, pady=(14, 0))
        sites_inner = tk.Frame(sites_card, bg=self._card)
        sites_inner.pack(fill=tk.X, padx=14, pady=14)
        tk.Label(sites_inner, text="Siteler", fg=self._muted, bg=self._card).pack(anchor="w")
        self.sites_list = tk.Listbox(
            sites_inner,
            selectmode=tk.MULTIPLE,
            height=7,
            exportselection=False,
            bg="#0b162a",
            fg=self._text,
            selectbackground="#1e3a8a",
            selectforeground="#ffffff",
            highlightthickness=1,
            highlightbackground=self._border,
            relief="flat",
        )
        for s in DEFAULT_SITES:
            self.sites_list.insert(tk.END, s)
        for i in range(len(DEFAULT_SITES)):
            self.sites_list.selection_set(i)
        self.sites_list.pack(fill=tk.X, pady=(10, 0))

        out_card = tk.Frame(left, bg=self._card, highlightbackground=self._border, highlightthickness=1)
        out_card.pack(fill=tk.X, pady=(14, 0))
        out_inner = tk.Frame(out_card, bg=self._card)
        out_inner.pack(fill=tk.X, padx=14, pady=14)
        tk.Label(out_inner, text="Çıktı", fg=self._muted, bg=self._card).pack(anchor="w")
        self.output_var = tk.StringVar(value=self._default_output_path())
        self.output_entry = tk.Entry(
            out_inner,
            textvariable=self.output_var,
            bg="#0b162a",
            fg=self._text,
            insertbackground=self._text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self._border,
            highlightcolor=self._accent,
        )
        self.output_entry.pack(fill=tk.X, pady=(10, 0))

        out_actions = tk.Frame(out_inner, bg=self._card)
        out_actions.pack(fill=tk.X, pady=(10, 0))
        tk.Button(
            out_actions,
            text="Kaydet...",
            command=self.on_choose_output,
            bg="#111827",
            fg=self._text,
            activebackground="#0b1220",
            activeforeground=self._text,
            relief="flat",
            padx=10,
            pady=6,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Button(
            out_actions,
            text="Klasörü Aç",
            command=self.on_open_output_folder,
            bg="#111827",
            fg=self._text,
            activebackground="#0b1220",
            activeforeground=self._text,
            relief="flat",
            padx=10,
            pady=6,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(10, 0))
        tk.Button(
            out_actions,
            text="CSV Dışa Aktar",
            command=self.on_export_csv,
            bg="#111827",
            fg=self._text,
            activebackground="#0b1220",
            activeforeground=self._text,
            relief="flat",
            padx=10,
            pady=6,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(10, 0))

        left.configure(width=340)
        left.pack_propagate(False)

        filter_card = tk.Frame(right, bg=self._card, highlightbackground=self._border, highlightthickness=1)
        filter_card.pack(fill=tk.X)
        filter_inner = tk.Frame(filter_card, bg=self._card)
        filter_inner.pack(fill=tk.X, padx=14, pady=12)

        tk.Label(filter_inner, text="Filtre", fg=self._muted, bg=self._card).pack(side=tk.LEFT)
        self.filter_var = tk.StringVar(value="")
        self.filter_entry = tk.Entry(
            filter_inner,
            textvariable=self.filter_var,
            bg="#0b162a",
            fg=self._text,
            insertbackground=self._text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=self._border,
            highlightcolor=self._accent,
        )
        self.filter_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(10, 10))
        tk.Button(
            filter_inner,
            text="Temizle",
            command=lambda: self.filter_var.set(""),
            bg="#111827",
            fg=self._text,
            activebackground="#0b1220",
            activeforeground=self._text,
            relief="flat",
            padx=10,
            pady=6,
        ).pack(side=tk.LEFT)

        table_card = tk.Frame(right, bg=self._card, highlightbackground=self._border, highlightthickness=1)
        table_card.pack(fill=tk.BOTH, expand=True, pady=(14, 0))
        table_inner = tk.Frame(table_card, bg=self._card)
        table_inner.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        cols = ("site", "stock_code", "oem_code", "brand", "product_name", "price", "stock", "depolar")
        self.table = ttk.Treeview(table_inner, columns=cols, show="headings", style="SB.Treeview")
        self.table.heading("site", text="Site")
        self.table.heading("stock_code", text="Stok Kodu")
        self.table.heading("oem_code", text="OEM")
        self.table.heading("brand", text="Marka")
        self.table.heading("product_name", text="Ürün")
        self.table.heading("price", text="Fiyat")
        self.table.heading("stock", text="Stok")
        self.table.heading("depolar", text="Depolar")

        self.table.column("site", width=90, anchor="w")
        self.table.column("stock_code", width=140, anchor="w")
        self.table.column("oem_code", width=160, anchor="w")
        self.table.column("brand", width=120, anchor="w")
        self.table.column("product_name", width=260, anchor="w")
        self.table.column("price", width=90, anchor="e")
        self.table.column("stock", width=60, anchor="e")
        self.table.column("depolar", width=220, anchor="w")

        yscroll = ttk.Scrollbar(table_inner, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=yscroll.set)
        self.table.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)

        bottom_card = tk.Frame(container, bg=self._bg)
        bottom_card.pack(fill=tk.X, pady=(12, 0))
        bottom = tk.Frame(bottom_card, bg=self._bg)
        bottom.pack(fill=tk.X)
        self.status_var = tk.StringVar(value="Hazır")
        tk.Label(bottom, textvariable=self.status_var, fg=self._muted, bg=self._bg).pack(side=tk.LEFT)

        self.elapsed_var = tk.StringVar(value="")
        tk.Label(bottom, textvariable=self.elapsed_var, fg=self._muted, bg=self._bg).pack(side=tk.RIGHT)

        self.progress = ttk.Progressbar(bottom, mode="indeterminate", style="SB.Horizontal.TProgressbar")
        self.progress.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(10, 10))

        self.filter_var.trace_add("write", lambda *_: self.refresh_table())

        self.query_entry.focus_set()

    def _default_output_path(self) -> str:
        ts = time.strftime("%Y%m%d_%H%M%S")
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(desktop):
            desktop = os.getcwd()
        return os.path.join(desktop, f"results_{ts}.json")

    def append_log(self, msg: str) -> None:
        self.status_var.set(msg)
        try:
            self.status_pill_var.set(msg)
        except Exception:
            pass

    def on_choose_output(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("All files", "*.*")],
            initialfile=os.path.basename(self.output_var.get() or "results.json"),
        )
        if path:
            self.output_var.set(path)

    def selected_sites(self) -> list[str]:
        idx = list(self.sites_list.curselection())
        if not idx:
            return []
        return [self.sites_list.get(i) for i in idx]

    def set_running(self, running: bool) -> None:
        self._running = running
        state = tk.DISABLED if running else tk.NORMAL
        self.run_btn.config(state=state)
        self.install_btn.config(state=state)
        self.query_entry.config(state=state)
        self.sites_list.config(state=state)

        if running:
            self._run_start_ts = time.time()
            self.progress.start(10)
            self._start_timer()
        else:
            self._run_start_ts = None
            self.progress.stop()
            self.progress.configure(value=0)
            self._stop_timer()
            self.elapsed_var.set("")

    def _start_timer(self) -> None:
        self._stop_timer()

        def _tick() -> None:
            if not self._running or self._run_start_ts is None:
                return
            elapsed = int(time.time() - self._run_start_ts)
            mm = elapsed // 60
            ss = elapsed % 60
            self.elapsed_var.set(f"Süre: {mm:02d}:{ss:02d}")
            self._timer_after_id = self.after(250, _tick)

        self._timer_after_id = self.after(0, _tick)

    def _stop_timer(self) -> None:
        if self._timer_after_id is not None:
            try:
                self.after_cancel(self._timer_after_id)
            except Exception:
                pass
        self._timer_after_id = None

    def _chromium_missing(self) -> bool:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                exe = p.chromium.executable_path
                return not exe or not os.path.exists(exe)
        except Exception:
            return True

    def on_install_chromium(self) -> None:
        if self._running:
            return
        if not self._chromium_missing():
            messagebox.showinfo("Bilgi", "Chromium zaten kurulu görünüyor")
            return

        ok = messagebox.askyesno(
            "Chromium Kurulumu",
            "Chromium ilk kurulumda indirilecektir (internet gerekir). Devam edilsin mi?",
        )
        if not ok:
            return

        self.set_running(True)
        self.append_log("Chromium kurulumu başlatılıyor...")

        def _worker() -> None:
            try:
                os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "0")
                from playwright.__main__ import main as playwright_main

                old_argv = sys.argv[:]
                try:
                    sys.argv = ["playwright", "install", "chromium"]
                    playwright_main()
                finally:
                    sys.argv = old_argv

                self.after(0, lambda: self.append_log("Chromium kurulumu tamamlandı."))
                self.after(0, lambda: messagebox.showinfo("Tamam", "Chromium kurulumu tamamlandı"))
            except Exception as exc:
                self.after(0, lambda e=str(exc): messagebox.showerror("Hata", e))
            finally:
                self.after(0, lambda: self.set_running(False))

        threading.Thread(target=_worker, daemon=True).start()

    def on_open_output_folder(self) -> None:
        path = (self.output_var.get() or "").strip()
        folder = os.path.dirname(path) if path else ""
        if not folder:
            folder = os.getcwd()
        try:
            os.startfile(folder)
        except Exception:
            messagebox.showerror("Hata", "Klasör açılamadı")

    def on_export_csv(self) -> None:
        if not self._results:
            messagebox.showinfo("Bilgi", "Dışa aktarılacak veri yok")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("All files", "*.*")],
            initialfile="results.csv",
        )
        if not path:
            return
        try:
            cols = ["site", "stock_code", "oem_code", "brand", "product_name", "price", "stock", "depolar"]
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                for it in self._results:
                    w.writerow({k: it.get(k) for k in cols})
            messagebox.showinfo("Tamam", "CSV kaydedildi")
        except Exception as exc:
            messagebox.showerror("Hata", str(exc))

    def on_run(self) -> None:
        if self._running:
            return

        query = (self.query_var.get() or "").strip()
        sites = self.selected_sites()
        out_path = (self.output_var.get() or "").strip()

        if not query:
            messagebox.showerror("Hata", "Sorgu boş olamaz")
            return
        if not sites:
            messagebox.showerror("Hata", "En az bir site seçmelisiniz")
            return
        if not out_path:
            messagebox.showerror("Hata", "Çıktı dosya yolu boş olamaz")
            return

        self.set_running(True)
        self.status_var.set(f"Aranıyor... | Sorgu: {query} | Siteler: {', '.join(sites)}")

        t = threading.Thread(target=self._run_search, args=(query, sites, out_path), daemon=True)
        t.start()

    def refresh_table(self) -> None:
        filt = (self.filter_var.get() or "").strip().lower()

        for iid in self.table.get_children():
            self.table.delete(iid)

        shown = 0
        max_rows = 5000
        for it in self._results:
            hay = " ".join(
                [
                    str(it.get("site") or ""),
                    str(it.get("stock_code") or ""),
                    str(it.get("product_name") or ""),
                    str(it.get("brand") or ""),
                    str(it.get("oem_code") or ""),
                    str(it.get("price") or ""),
                    str(it.get("stock") or ""),
                    str(it.get("depolar") or ""),
                ]
            ).lower()
            if filt and filt not in hay:
                continue
            if shown >= max_rows:
                break

            self.table.insert(
                "",
                tk.END,
                values=(
                    it.get("site"),
                    it.get("stock_code"),
                    it.get("oem_code"),
                    it.get("brand"),
                    it.get("product_name"),
                    it.get("price"),
                    it.get("stock"),
                    it.get("depolar"),
                ),
            )
            shown += 1

        total = len(self._results)
        if total > max_rows:
            self.status_var.set(
                f"Gösterilen: {shown} / {total} (performans için {max_rows} satır limiti; tümü JSON dosyasında)"
            )
        else:
            self.status_var.set(f"Gösterilen: {shown} / {total}")

    def _run_search(self, query: str, sites: list[str], out_path: str) -> None:
        configure_logging()

        # Required for Playwright to find bundled browsers in a one-file exe.
        # Also harmless during normal python runs.
        try:
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "0")
        except Exception:
            pass

        http = HttpClient()
        auth = AuthCache()
        try:
            # GUI mode invariants:
            # - Do not show any Playwright browser windows to the user.
            # - Prefer Playwright flows for sites that otherwise require manual cookie/header injection.
            try:
                settings.request_delay_seconds = 0
            except Exception:
                pass
            try:
                settings.otba_use_playwright = True
                settings.otba_playwright_headless = True
            except Exception:
                pass
            try:
                settings.omur_use_playwright = True
                settings.omur_playwright_headless = True
            except Exception:
                pass
            try:
                settings.ada_use_playwright = True
                settings.ada_playwright_headless = True
            except Exception:
                pass
            try:
                settings.dega_use_playwright = True
                settings.dega_playwright_headless = True
            except Exception:
                pass
            try:
                settings.martas_use_playwright = True
                settings.martas_playwright_headless = True
            except Exception:
                pass

            if self._chromium_missing():
                self.after(
                    0,
                    lambda: self.append_log(
                        "Chromium kurulu görünmüyor. Önce 'Chromium Kur' butonuna basmanız gerekebilir."
                    ),
                )
            mgr = BotManager(http=http, auth=auth)
            all_products: list[dict] = []
            errors: list[str] = []
            seen: set[tuple[str, str, str, str]] = set()
            total_sites = len(sites)
            for i, site in enumerate(sites, start=1):
                try:
                    site_t0 = time.monotonic()
                    self.after(0, lambda s=site, i=i, t=total_sites: self.status_var.set(f"Aranıyor... ({i}/{t}) {s}"))
                    qs = _query_variants_for_site(site, query)
                    merged: list[dict] = []
                    for qv in qs:
                        q_t0 = time.monotonic()
                        results = mgr.search(site=site, query=qv)
                        try:
                            self.after(
                                0,
                                lambda s=site, q=qv, dt=(time.monotonic() - q_t0): self.append_log(
                                    f"{s}: sorgu='{q}' süre={dt:.1f}s"
                                ),
                            )
                        except Exception:
                            pass
                        for p in results:
                            d = p.model_dump()
                            depolar_items: list[dict] = []
                            try:
                                ws = d.get("warehouse_stock")
                                if isinstance(ws, list):
                                    for itx in ws:
                                        if not isinstance(itx, dict):
                                            continue
                                        depolar_items.append(
                                            {
                                                "warehouse": itx.get("warehouse") or itx.get("DEPO_ADI") or "N/A",
                                                "stock": itx.get("stock") or itx.get("STOK") or 0,
                                            }
                                        )
                            except Exception:
                                depolar_items = []

                            if not depolar_items:
                                av = d.get("availability")
                                if isinstance(av, dict):
                                    for wh, info in av.items():
                                        stock_val = 0
                                        if isinstance(info, (int, float)):
                                            stock_val = int(info)
                                        elif isinstance(info, dict):
                                            for kk in ("stock", "miktar", "amount", "qty"):
                                                if info.get(kk) is None:
                                                    continue
                                                try:
                                                    stock_val = int(info.get(kk))
                                                    break
                                                except Exception:
                                                    continue
                                        depolar_items.append({"warehouse": str(wh or "N/A"), "stock": stock_val})

                            depolar_str = ", ".join(
                                [f"{str(x.get('warehouse') or 'N/A')}:{x.get('stock') or 0}" for x in depolar_items[:6]]
                            )
                            d = {
                                "site": d.get("site"),
                                "stock_code": d.get("stock_code") or d.get("oem_code") or "",
                                "oem_code": d.get("oem_code") or "",
                                "brand": d.get("brand") or "",
                                "product_name": d.get("product_name") or "",
                                "price": d.get("price"),
                                "stock": d.get("stock"),
                                "depolar": depolar_str,
                                "depolar_items": depolar_items,
                            }
                            if _is_zero_stock(d.get("stock")):
                                continue
                            key = (
                                str(d.get("site") or ""),
                                str(d.get("oem_code") or ""),
                                str(d.get("product_name") or ""),
                                str(d.get("brand") or ""),
                            )
                            if key in seen:
                                continue
                            seen.add(key)
                            merged.append(d)
                    all_products.extend(merged)
                    try:
                        dt_site = time.monotonic() - site_t0
                        self.after(0, lambda s=site, n=len(merged), dt=dt_site: self.append_log(f"{s}: bitti ürün={n} süre={dt:.1f}s"))
                    except Exception:
                        pass
                    self.after(0, lambda s=site, n=len(merged): self.status_var.set(f"Bitti: {s} ({n})"))
                except Exception as exc:
                    msg = f"{site}: {exc}"
                    errors.append(msg)
                    self.after(0, lambda s=site, e=str(exc): self.status_var.set(f"Hata: {s} ({e})"))

            payload = json.dumps(all_products, ensure_ascii=False, indent=2, default=str)
            os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(payload)

            self._results = all_products
            self.after(0, self.refresh_table)
            self.after(0, lambda n=len(all_products): self.status_var.set(f"Tamamlandı. Toplam ürün: {n}"))
            if errors:
                try:
                    import logging

                    logging.getLogger(__name__).warning("Some sites failed during GUI run: %s", errors)
                except Exception:
                    pass
            self.after(0, lambda: messagebox.showinfo("Tamam", "İşlem tamamlandı"))
        finally:
            try:
                http.close()
            except Exception:
                pass
            self.after(0, lambda: self.set_running(False))


def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
