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
from searchbot.providers.dega import DegaProvider
from searchbot.providers.omurotomotiv import OmurOtomotivProvider
from searchbot.providers.martas import MartasProvider


def _product_to_row(product, provider_name: str, site: str) -> dict:
    row = {
        "SITE": site,
        "PROVIDER": provider_name,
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
        "DEPOLAR": [],
    }

    if product.warehouse_stock:
        for ws in product.warehouse_stock:
            row["DEPOLAR"].append(
                {
                    "DEPO_ADI": ws.get("warehouse", "N/A"),
                    "STOK": ws.get("stock", 0),
                }
            )

    if (not row["DEPOLAR"]) and getattr(product, "availability", None):
        av = getattr(product, "availability", None)
        if isinstance(av, dict):
            for wh_name, info in av.items():
                stock_val = 0
                if isinstance(info, (int, float)):
                    stock_val = int(info)
                elif isinstance(info, dict):
                    for k in ("stock", "miktar", "amount", "qty"):
                        if info.get(k) is None:
                            continue
                        try:
                            stock_val = int(info.get(k))
                            break
                        except Exception:
                            continue
                row["DEPOLAR"].append(
                    {
                        "DEPO_ADI": str(wh_name or "N/A"),
                        "STOK": stock_val,
                    }
                )

    return row


def export_all_to_json(query: str, all_rows: list[dict]):
    output = {
        "query": query,
        "timestamp": datetime.now().isoformat(),
        "total_products": len(all_rows),
        "products": all_rows,
    }

    filename = f"results_ALL_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    filepath = Path(__file__).parent / filename

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"✅ JSON exported: {filename}")
    print(f"📄 Results saved to: {filepath}")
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
            print(f"\n📋 First 3 products:")
            for i, product in enumerate(results[:3], 1):
                print(f"  {i}. {product.product_name[:50]}")
                print(f"     Stok Kodu: {product.stock_code or product.oem_code or 'N/A'}")
                print(f"     Marka: {product.brand or 'N/A'}")
                print(f"     Liste Fiyatı: {product.price or 'N/A'} TL")
                print(f"     KDV'li Liste Fiyatı: {float(product.price) * 1.20 if product.price else 'N/A'} TL")
                print(f"     Stok: {product.stock or 'N/A'}")
                if product.warehouse_stock:
                    warehouses = ", ".join([f"{w['warehouse']}:{w['stock']}" for w in product.warehouse_stock[:3]])
                    print(f"     Depolar: {warehouses}")
                print()
        
        return {
            "success": True,
            "provider": name,
            "site": provider.site,
            "products": len(results),
            "time": elapsed,
            "error": None,
            "rows": [_product_to_row(p, provider_name=name, site=provider.site) for p in results],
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
            "error": str(e)[:200],
            "rows": [],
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
        (DegaProvider, "Dega", "BOSCH"),
        (MartasProvider, "Martas", "BOSCH"),
        (OmurOtomotivProvider, "OmurOtomotiv", "BOSCH"),
    ]
    
    results = []
    all_rows: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    for provider_class, name, query in providers:
        result = test_provider(provider_class, name, query)
        results.append(result)
        for row in result.get("rows") or []:
            key = (
                str(row.get("SITE") or ""),
                str(row.get("OEM_NO") or ""),
                str(row.get("URUN_ADI") or ""),
                str(row.get("MARKA") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            all_rows.append(row)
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
    
    try:
        export_all_to_json(query="BOSCH", all_rows=all_rows)
    except Exception as e:
        print(f"❌ Failed to export ALL JSON: {type(e).__name__}: {e}")

    print("\n" + "="*60)
    print("✨ Test completed! Single JSON file created.")
    print("="*60 + "\n")
    
    return successful == len(results)


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
