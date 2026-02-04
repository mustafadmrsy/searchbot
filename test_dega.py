"""Test Dega provider."""

import json
import logging
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

# Add src to Python path
src_path = Path(__file__).parent / "src"
sys.path.insert(0, str(src_path))

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.providers.dega.provider import DegaProvider

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)


def main():
    """Test Dega provider."""
    http = HttpClient()
    auth = AuthCache()
    
    provider = DegaProvider(http=http, auth=auth)
    
    # Test search
    query = "filtre"
    print(f"\nSearching for: {query}")
    
    try:
        products = provider.search(query)
        print(f"\nFound {len(products)} products")
        
        # Save to JSON
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"results_Dega_{timestamp}.json"
        
        # Decimal'leri string'e çevir
        def decimal_default(obj):
            if isinstance(obj, Decimal):
                return str(obj)
            raise TypeError
        
        products_dict = [p.model_dump() for p in products]
        
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(products_dict, f, ensure_ascii=False, indent=2, default=decimal_default)
        
        print(f"Results saved to {filename}")
        
        # Print first 3 products
        print("\n--- First 3 Products ---")
        for i, product in enumerate(products[:3], 1):
            print(f"\n{i}. {product.product_name}")
            print(f"   Stok Kodu: {product.stock_code}")
            print(f"   Marka: {product.brand}")
            print(f"   OEM: {product.oem_code}")
            print(f"   Fiyat: {product.price}")
            print(f"   Toplam Stok: {product.stock}")
            if product.warehouse_stock:
                warehouses = [w['warehouse'] for w in product.warehouse_stock[:3]]
                print(f"   Depolar: {warehouses}")
            
    except Exception as e:
        print(f"\nError: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()
