"""AdaOto provider."""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.core.models import NormalizedProduct
from searchbot.providers.base import Provider
from searchbot.providers.adaoto.api import AdaOtoApiClient
from searchbot.providers.adaoto.playwright_handler import PlaywrightHandler

logger = logging.getLogger(__name__)


class AdaOtoProvider(Provider):
    """AdaOto provider."""

    site = "adaoto"

    def __init__(self, http: HttpClient, auth: AuthCache) -> None:
        super().__init__(http)
        self._auth = auth
        self._api_client = AdaOtoApiClient(http, auth, self.site)
        self._playwright: PlaywrightHandler | None = None

    def _get_playwright(self) -> PlaywrightHandler:
        """Playwright handler'ı lazy olarak oluşturur."""
        if self._playwright is None:
            self._playwright = PlaywrightHandler(self._api_client.base_url)
        return self._playwright

    def _cleanup_playwright(self) -> None:
        """Playwright kaynaklarını temizler."""
        if self._playwright is not None:
            self._playwright.cleanup()
            self._playwright = None

    def search(self, query: str) -> list[NormalizedProduct]:
        """Ürün araması yapar - eski working kod mantığı."""
        try:
            # Playwright ile UI'dan arama tetikle ve response'ları yakala
            if settings.ada_use_playwright:
                pw = self._get_playwright()
                
                # UI'dan arama tetikle ve API response'larını yakala
                rows = pw.trigger_search_and_capture(query)
                
                logger.info(f"UI'dan {len(rows)} ürün yakalandı")
                
                # Normalize et
                products: list[NormalizedProduct] = []
                for row in rows:
                    product = self._normalize_product(row)
                    if product:
                        products.append(product)
                
                logger.info(f"Toplam {len(products)} ürün normalize edildi")
                return products
            else:
                raise RuntimeError("AdaOto requires Playwright mode (ADA_USE_PLAYWRIGHT=true)")
                
        except Exception as e:
            logger.error(f"AdaOto search hatası: {e}")
            return []
            
            # İlk sonuçları al
            products = search_result.get("ResultList", [])
            search_id = search_result.get("SearchID", 0)
            
            logger.info(f"İlk aramada {len(products)} ürün bulundu. SearchID: {search_id}")

            # Eğer daha fazla ürün varsa RemainingProducts ile çek
            if len(products) > 0 and search_id:
                # İlk batch'teki ürün ID'lerini al
                product_ids = [p.get("ID") for p in products if p.get("ID")]
                
                # Kalan ürünleri çek (eğer varsa)
                try:
                    remaining_result = self._api_client.get_remaining_products(
                        product_ids=product_ids,
                        search_id=search_id,
                        last_even_odd=products[-1].get("EvenOdd", False) if products else False
                    )
                    
                    remaining_str = remaining_result.get("RemainingProductsResult", "[]")
                    import json
                    remaining_products = json.loads(remaining_str) if isinstance(remaining_str, str) else remaining_str
                    
                    if remaining_products:
                        logger.info(f"RemainingProducts ile {len(remaining_products)} ek ürün bulundu")
                        products.extend(remaining_products)
                except Exception as e:
                    logger.warning(f"RemainingProducts hatası (devam ediliyor): {e}")

            # Normalize et
            normalized = []
            for product in products:
                try:
                    norm = self._normalize_product(product)
                    if norm:
                        normalized.append(norm)
                except Exception as e:
                    logger.warning(f"Ürün normalize hatası: {e}")
                    continue

            logger.info(f"Toplam {len(normalized)} ürün normalize edildi")
            return normalized

        except Exception as e:
            logger.error(f"AdaOto search hatası: {e}", exc_info=True)
            return []

    def _normalize_product(self, row: dict[str, Any]) -> NormalizedProduct | None:
        """Ürün verisini normalize eder."""
        try:
            # Ürün adı
            name = row.get("Name_PType", "")
            if not name:
                return None

            # Marka
            brand = row.get("Brand", "")

            # OEM kodu
            oem_code = row.get("OemNr", "") or row.get("OemNR", "") or row.get("Oem", "")

            # Stok kodu - DOM'dan gelen temiz kodu kullan (öncelikli)
            stock_code = row.get("_product_code_dom", "") or row.get("SupplierNr", "")

            # Fiyatlar
            list_price = self._to_decimal(row.get("ListPrice"))
            net_price_without_vat = self._to_decimal(row.get("NetPriceWoVat"))
            net_price_with_vat = self._to_decimal(row.get("NetPriceWVat"))
            cost = self._to_decimal(row.get("Cost"))

            # DOM'dan gelen depo isimleri (Playwright handler'dan)
            dom_warehouse_names = row.get("_warehouse_names", {})
            
            # Depo bilgileri - Availability array'inden al
            availability = row.get("Availability", [])
            warehouses = {}
            total_stock = 0
            
            for idx, warehouse_info in enumerate(availability):
                warehouse_id = warehouse_info.get("WarehouseID")
                amount = warehouse_info.get("Amount", 0)
                availability_state = warehouse_info.get("AvailabilityState", 0)
                
                # Sadece stok > 0 olanları ekle
                if amount and amount > 0:
                    # DOM'dan gelen ismi kullan (sıra ile eşleştir)
                    warehouse_name = dom_warehouse_names.get(idx, f"Depo {warehouse_id}")
                    
                    # State: 0 = stokta yok, 1 = stokta var, 8 = sınırlı stok
                    warehouses[warehouse_name] = {
                        "miktar": amount,
                        "durum": "Stokta Var" if availability_state == 1 else ("Sınırlı Stok" if availability_state == 8 else "Bilinmiyor"),
                    }
                    
                    # Toplam stok hesapla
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
                price=net_price_without_vat,  # Ana fiyat olarak KDV'siz fiyat
                stock=total_stock,
                list_price=list_price,
                net_price_without_vat=net_price_without_vat,
                net_price_with_vat=net_price_with_vat,
                cost=cost,
                availability=warehouses,
                unit=unit,
                min_order_quantity=min_order,
                has_picture=has_picture,
            )

        except Exception as e:
            logger.warning(f"Normalize hatası: {e}")
            return None

    def _to_decimal(self, value: Any) -> Decimal | None:
        """Değeri Decimal'e çevirir."""
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except Exception:
            return None
