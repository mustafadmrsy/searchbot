 # SearchBot

 Modüler B2B arama botu.

 `searchbot`, birden fazla tedarikçi/B2B kaynağında aynı arama sorgusunu çalıştırıp sonuçları normalize ederek tek bir JSON çıktı üretir. Proje hem CLI hem de GUI (Tkinter) ile çalışır. Bazı sitelerde oturum/cookie ihtiyacı için Playwright tabanlı akışlar desteklenir.

 ## Özellikler

 - **Çoklu site araması**: Aynı sorguyu birden fazla sağlayıcıda çalıştırma.
 - **Normalize çıktı**: Tek formatta ürün listesi.
 - **CLI + GUI**: Terminal kullanımı ve masaüstü arayüz.
 - **Playwright desteği**: Gerekli sitelerde otomatik login/oturum.
 - **Windows EXE**: PyInstaller ile tek dosya EXE üretimi.

 ## Desteklenen site anahtarları

 Sağlayıcı anahtarları `src/searchbot/providers/registry.py` içinde tanımlıdır. Mevcut anahtarlar:

 - `adaoto`
 - `otobalaban`
 - `aksay`
 - `dega`
 - `omurotomotiv`

 ## Gereksinimler

 - Python `3.11+`

 ## Kurulum

 Tercih edilen yöntem (paket olarak kurulum):

 ```bash
 python -m venv .venv
 .\.venv\Scripts\activate
 python -m pip install -U pip
 pip install -e .
 ```

 Alternatif (sadece bağımlılıklar):

 ```bash
 pip install -r requirements.txt
 ```

 Playwright kullanılan akışlar için (ilk kurulumda gerekli olabilir):

 ```bash
 python -m playwright install chromium
 ```

 ## Konfigürasyon (.env)

 Proje ayarları `.env` üzerinden okunur (exe çalıştırıldığında `.env`, exe ile aynı dizinden de okunabilir). Örnek şablon için `.env.example` dosyasını kopyalayın:

 ```bash
 copy .env.example .env
 ```

 Tüm olası ayarlar `src/searchbot/core/config.py` içindedir. İhtiyacınız olan site(ler)e göre ilgili alanları doldurmanız yeterlidir.

 Güvenlik:

 - `.env` hassas bilgi içerir; repoya eklemeyin.
 - Üretilen `results_*.json` dosyaları da genelde commitlenmemelidir.

 ## Kullanım (CLI)

 Kurulumdan sonra:

 ```bash
 searchbot --site adaoto --query "balata"
 ```

 Birden fazla site (virgülle):

 ```bash
 searchbot --site adaoto,otobalaban,dega --query "balata" --output results.json
 ```

 Paket kurmadan çalıştırmak istersen:

 ```bash
 set PYTHONPATH=src
 python -m searchbot.cli --site adaoto --query "balata" --output results.json
 ```

 Parametreler:

 - `--site`: Tek site anahtarı veya virgülle ayrılmış liste
 - `--query`: Arama metni
 - `--output`: JSON çıktısı için dosya yolu (opsiyonel)

 ## Kullanım (GUI)

 ```bash
 searchbot-gui
 ```

 GUI, seçilen sitelerde arama yapar ve sonucu JSON olarak diske yazar; ayrıca tablo görünümünde filtreleme sunar. Performans için tablo tarafında gösterim limiti vardır; tüm sonuçlar JSON dosyasındadır.

 ## Çıktı Formatı

 JSON listesi şeklinde ürünler döner. Tipik alanlar:

 - `site`
 - `product_name`
 - `brand`
 - `oem_code`
 - `price`
 - `stock`

 Not: Sağlayıcıya göre bazı alanlar boş/`null` olabilir.

 ## EXE Build (Windows)

 Repoda bunun için otomasyon scripti var:

 ```powershell
 .\build_exe.ps1
 ```

 Script;

 - `.venv` oluşturur
 - bağımlılıkları kurar
 - Playwright Chromium indirir
 - PyInstaller ile `dist/SearchBot.exe` üretir

 ## Proje Yapısı

 - `src/searchbot/cli.py`: CLI giriş noktası
 - `src/searchbot/gui_app.py`: GUI uygulaması
 - `src/searchbot/manager.py`: Sağlayıcı seçimi + orchestration
 - `src/searchbot/providers/`: Site bazlı sağlayıcılar
 - `src/searchbot/core/`: HTTP, config, logging, modeller

 ## Troubleshooting

 - Playwright ile ilgili hata alırsan önce `python -m playwright install chromium` çalıştır.
 - GUI EXE modunda loglar `searchbot.log` dosyasına yazılır.
 - Bazı siteler login/cookie ister; ilgili `.env` alanlarının dolu olduğundan emin ol.
