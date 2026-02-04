"""Otobalaban test scripti - Playwright ile otomatik login ve JSON export."""

import sys
import json
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent / "src"))

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.providers.otobalaban import OtobalabanProvider


def main():
    """Otobalaban'ı test et ve JSON'a kaydet."""
    query = sys.argv[1] if len(sys.argv) > 1 else "Hava Filtresi"
    
    print(f"\n{'='*60}")
    print(f"🧪 Otobalaban Test - Query: '{query}'")
    print(f"{'='*60}\n")
    
    http = HttpClient()
    auth = AuthCache()
    provider = OtobalabanProvider(http=http, auth=auth)
    
    print(f"✓ Provider initialized: {provider.site}")
    print(f"🔍 Searching for: '{query}'")
    print(f"🌐 Playwright ile login yapılıyor...\n")
    
    results = provider.search(query)
    
    print(f"\n✓ Search completed!")
    print(f"📦 Found {len(results)} products\n")
    
    if results:
        output = {
            "provider": "Otobalaban",
            "query": query,
            "timestamp": datetime.now().isoformat(),
            "total_products": len(results),
            "products": []
        }
        
        for product in results:
            product_data = {
                "STOK_KODU": product.stock_code or product.oem_code or "N/A",
                "URUN_ADI": product.product_name,
                "MARKA": product.brand or "N/A",
                "OEM_NO": product.oem_code or "N/A",
                "RESIM": product.image_url or "Yok",
                "LISTE_FIYATI": float(product.price) if product.price else 0.0,
                "KDVLI_LISTE_FIYATI": float(product.price) * 1.20 if product.price else 0.0,
                "KDVSIZ_LISTE_FIYATI": float(product.price) if product.price else 0.0,
                "KDVLI_MALIYET": float(product.price) * 1.20 if product.price else 0.0,
                "STOK": product.stock or 0,
                "DEPOLAR": []
            }
            
            if product.warehouse_stock:
                for ws in product.warehouse_stock:
                    product_data["DEPOLAR"].append({
                        "DEPO_ADI": ws.get('warehouse', 'N/A'),
                        "STOK": ws.get('stock', 0)
                    })
            
            output["products"].append(product_data)
        
        filename = f"otobalaban_results_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        filepath = Path(__file__).parent / filename
        
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(output, f, ensure_ascii=False, indent=2)
        
        print(f"✅ JSON exported: {filename}")
        print(f"📄 File location: {filepath}\n")
        
        print(f"📋 First 5 products:")
        for i, product in enumerate(results[:5], 1):
            print(f"\n  {i}. {product.product_name[:60]}")
            print(f"     Stok Kodu: {product.stock_code or product.oem_code or 'N/A'}")
            print(f"     Marka: {product.brand or 'N/A'}")
            print(f"     Liste Fiyatı: {product.price or 'N/A'} TL")
            print(f"     KDV'li: {float(product.price) * 1.20 if product.price else 'N/A'} TL")
            print(f"     Stok: {product.stock or 'N/A'}")
            if product.warehouse_stock:
                warehouses = ', '.join([f"{w['warehouse']}:{w['stock']}" for w in product.warehouse_stock[:3]])
                print(f"     Depolar: {warehouses}")
    else:
        print("⚠️  No products found!")
    
    print(f"\n{'='*60}")
    print("✨ Test completed!")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
