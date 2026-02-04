"""Enhanced test script with JSON export for all providers."""

import sys
import time
import json
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent / "src"))

from searchbot.core.auth import AuthCache
from searchbot.core.http import HttpClient
from searchbot.providers.otobalaban import OtobalabanProvider
from searchbot.providers.adaoto import AdaOtoProvider
from searchbot.providers.aksay import AkSayProvider
from searchbot.providers.omurotomotiv import OmurOtomotivProvider


def export_to_json(provider_name: str, results: list, query: str):
    """Export results to JSON with specified headers."""
    output = {
        "provider": provider_name,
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
    
    filename = f"results_{provider_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    filepath = Path(__file__).parent / filename
    
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    
    print(f"✅ JSON exported: {filename}")
    return filepath


def test_provider(provider_class, name: str, test_query: str = "BOSCH"):
    """Test a single provider."""
    print(f"\n{'='*60}")
    print(f"🧪 Testing: {name}")
    print(f"{'='*60}")
    
    try:
        http = HttpClient()
        auth = AuthCache()
        provider = provider_class(http=http, auth=auth)
        
        print(f"✓ Provider initialized: {provider.site}")
        print(f"🔍 Searching for: '{test_query}'")
        
        start_time = time.time()
        results = provider.search(test_query)
        elapsed = time.time() - start_time
        
        print(f"✓ Search completed in {elapsed:.2f}s")
        print(f"📦 Found {len(results)} products")
        
        if results:
            json_file = export_to_json(name, results, test_query)
            print(f"📄 Results saved to: {json_file}")
            
            print(f"\n📋 First 3 products:")
            for i, product in enumerate(results[:3], 1):
                print(f"  {i}. {product.product_name[:50]}")
                print(f"     Stok Kodu: {product.stock_code or product.oem_code or 'N/A'}")
                print(f"     Marka: {product.brand or 'N/A'}")
                print(f"     Liste Fiyatı: {product.price or 'N/A'} TL")
                print(f"     KDV'li Liste Fiyatı: {float(product.price) * 1.20 if product.price else 'N/A'} TL")
                print(f"     Stok: {product.stock or 'N/A'}")
                if product.warehouse_stock:
                    warehouses = ', '.join([f"{w['warehouse']}:{w['stock']}" for w in product.warehouse_stock[:3]])
                    print(f"     Depolar: {warehouses}")
                print()
        
        return {
            "success": True,
            "provider": name,
            "site": provider.site,
            "products": len(results),
            "time": elapsed,
            "error": None
        }
        
    except Exception as e:
        print(f"❌ Error: {type(e).__name__}: {str(e)[:200]}")
        import traceback
        traceback.print_exc()
        return {
            "success": False,
            "provider": name,
            "site": provider_class.site if hasattr(provider_class, 'site') else 'unknown',
            "products": 0,
            "time": 0,
            "error": str(e)[:200]
        }


def main():
    """Run tests for all providers."""
    print("\n" + "="*60)
    print("🚀 SEARCHBOT PROVIDER TEST SUITE WITH JSON EXPORT")
    print("="*60)
    
    providers = [
        (OtobalabanProvider, "Otobalaban", "BOSCH"),
        (AdaOtoProvider, "AdaOto", "BOSCH"),
        (AkSayProvider, "AkSay", "BOSCH"),
        (OmurOtomotivProvider, "OmurOtomotiv", "BOSCH"),
    ]
    
    results = []
    for provider_class, name, query in providers:
        result = test_provider(provider_class, name, query)
        results.append(result)
        time.sleep(1)
    
    print("\n" + "="*60)
    print("📊 TEST SUMMARY")
    print("="*60)
    
    successful = sum(1 for r in results if r["success"])
    failed = len(results) - successful
    total_products = sum(r["products"] for r in results)
    
    print(f"\n✅ Successful: {successful}/{len(results)}")
    print(f"❌ Failed: {failed}/{len(results)}")
    print(f"📦 Total products found: {total_products}")
    
    print(f"\n{'Provider':<20} {'Status':<10} {'Products':<10} {'Time':<10}")
    print("-" * 60)
    
    for r in results:
        status = "✓ OK" if r["success"] else "✗ FAIL"
        products = str(r["products"]) if r["success"] else "N/A"
        time_str = f"{r['time']:.2f}s" if r["success"] else "N/A"
        print(f"{r['provider']:<20} {status:<10} {products:<10} {time_str:<10}")
    
    if failed > 0:
        print(f"\n⚠️  Failed providers:")
        for r in results:
            if not r["success"]:
                print(f"  • {r['provider']}: {r['error']}")
    
    print("\n" + "="*60)
    print("✨ Test completed! JSON files created for each provider.")
    print("="*60 + "\n")
    
    return successful == len(results)


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
