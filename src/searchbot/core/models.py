from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel


class NormalizedProduct(BaseModel):
    site: str
    product_name: str
    brand: str | None = None
    oem_code: str | None = None
    stock_code: str | None = None
    price: Decimal | None = None
    stock: int | None = None
    warehouse_stock: list[dict[str, Any]] | None = None
    image_url: str | None = None
    
    # Fiyat detayları
    list_price: Decimal | None = None
    net_price_without_vat: Decimal | None = None
    net_price_with_vat: Decimal | None = None
    cost: Decimal | None = None
    discount_rate: Decimal | None = None
    currency: str | None = None
    unit_price: Decimal | None = None
    vat_included_price: Decimal | None = None
    fx_prices: dict[str, Decimal] | None = None
    
    # Depo bilgileri (warehouse_id -> {amount, state, rack_address})
    availability: dict[str, Any] | None = None
    
    # Diğer bilgiler
    unit: str | None = None
    min_order_quantity: int | None = None
    has_picture: bool | None = None
