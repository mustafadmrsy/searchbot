"""Test script for AdaOto provider."""

import json
import logging
import sys
from datetime import datetime
from pathlib import Path

# Add src to Python path
src_path = Path(__file__).parent / "src"
sys.path.insert(0, str(src_path))

from searchbot.core.auth import AuthCache
from searchbot.core.config import settings
from searchbot.core.http import HttpClient
from searchbot.providers.adaoto import AdaOtoProvider

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

logger = logging.getLogger(__name__)


def main() -> None:
    """Test AdaOto provider."""
    http = HttpClient()
    auth = AuthCache()

    provider = AdaOtoProvider(http=http, auth=auth)

    # Test search - geniş çaplı arama
    query = "balata"  # Geniş arama testi
    logger.info(f"Searching for: {query}")

    results = provider.search(query)

    logger.info(f"Found {len(results)} products")

    # Save results to JSON
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"results_AdaOto_{timestamp}.json"

    output = []
    for product in results:
        output.append(
            {
                "site": product.site,
                "stok_kodu": product.stock_code or "",
                "urun_adi": product.product_name,
                "marka": product.brand or "",
                "oem_kodu": product.oem_code or "",
                "liste_fiyati": str(product.list_price) if product.list_price else None,
                "kdvsiz_fiyat": str(product.net_price_without_vat) if product.net_price_without_vat else None,
                "kdvli_fiyat": str(product.net_price_with_vat) if product.net_price_with_vat else None,
                "maliyet": str(product.cost) if product.cost else None,
                "toplam_stok": product.stock,
                "depolar": product.availability if product.availability else {},
                "birim": product.unit or "",
                "min_siparis": product.min_order_quantity,
                "resim_var": product.has_picture,
            }
        )

    with open(filename, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    logger.info(f"Results saved to {filename}")

    # Print first few results
    for i, product in enumerate(results[:5], 1):
        logger.info(f"\n--- Product {i} ---")
        logger.info(f"Site: {product.site}")
        logger.info(f"Stock Code: {product.stock_code}")
        logger.info(f"Name: {product.product_name}")
        logger.info(f"Brand: {product.brand}")
        logger.info(f"OEM: {product.oem_code}")
        logger.info(f"List Price: {product.list_price}")
        logger.info(f"Net Price (w/o VAT): {product.net_price_without_vat}")
        logger.info(f"Net Price (w/ VAT): {product.net_price_with_vat}")
        logger.info(f"Cost: {product.cost}")
        logger.info(f"Total Stock: {product.stock}")
        logger.info(f"Warehouses: {product.availability}")
        logger.info(f"Unit: {product.unit}")
        logger.info(f"Min Order: {product.min_order_quantity}")
        logger.info(f"Has Picture: {product.has_picture}")


if __name__ == "__main__":
    main()
