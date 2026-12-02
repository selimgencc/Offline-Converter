# Durum ve devam notları

Son güncelleme: 2026-12-03 · Sürüm: **v2.1.0** (arayüz yenilemesi) · `main` GitHub ile eşit

Bu belge, işe ara verdiğimiz noktayı ve kaldığımız yerden devam etmek için gerekenleri tutar.
Tasarımın kendisi `DESIGN.md`, ürün kararları `PRODUCT_PLAN.md`, format matrisi `FORMATS.md`.

---

## 1. Nerede duruyoruz

Uygulama **çalışır durumda**. Hem komut satırı hem pencere arayüzü gerçek dosyalarla denendi.

| Ölçüm | Değer |
|---|---|
| Test | 1885 geçiyor, 65 atlanıyor; Office COM testleri (`-m office`) 60/60 geçiyor |
| Lint (ruff) | Temiz |
| Kaynak dosya | 82 Python dosyası, ~21 bin satır |
| Test dosyası | 50 dosya, ~15 bin satır |
| Dönüştürücü | 17 modül, 307 yetenek |
| Tanınan format | 144 kaynak, 90 hedef, 2606 doğrudan rota |
| Aynı-format işlemi | 16 (birleştir, böl, sıkıştır, döndür, şifrele, çıkar…) |

Atlanan 64 testin tamamı dış araç gerektiriyor: Office COM testleri `OFFCONV_TEST_OFFICE=1`
olmadan atlanıyor (elle çalıştırıldı, 10'u da geçiyor), gerisi ffmpeg/bsdtar/GUI işaretli.

### Gerçek dosyalarla doğrulananlar

- Masaüstündeki dört ders sunumu → PDF: **192 sayfa, 32 saniye**, arkada Office süreci kalmıyor.
- AVI → MP4 ön ayarı: H.264 + AAC üretiyor (ffprobe ile doğrulandı).
- HEIC → JPG, PDF birleştirme (58 sayfa), PDF sıkıştırma (5,13 MB → 4,54 MB), PDF → 17 PNG.
- Arayüz gerçek pencerede açıldı, dört sunum kuyruğa girdi, boyutlar ve hedef doğru göründü.

---

## 2. Mimari özeti

```
src/offconv/
  core/        motor, kuyruk, rota bulma, adlandırma, doğrulama, ayarlar, ön ayarlar, geçmiş, hatalar
  backends/    office (COM), ffmpeg, mupdf, pillow, bsdtar, libreoffice (yoklama)
  converters/  17 dönüştürücü; registry bunları otomatik keşfeder (CONVERTERS listesi)
  cli/         argparse tabanlı komut satırı
  gui/         PySide6 arayüz (pencere, kuyruk modeli, 11 bileşen, 8 diyalog)
  resources/   i18n katalogları, yerleşik ön ayarlar, ikonlar
```

Kurallar: `core`, `backends`, `converters`, `cli` **PySide6 import edemez** (test zorluyor).
Arayüz motora yalnızca `Session` ve `EngineBridge` üzerinden konuşur.

Şeritler: Word / PowerPoint / Excel için birer adanmış STA thread (sıralı), `cpu` 8 paralel,
`media` 2 paralel, `io` 2 paralel.

---

## 3. Yarım kalan iş (öncelik sırasıyla)

### 3.1 Paketleme — çalışıyor, doğrulandı (2026-12-02)
`packaginguild.ps1 -NoVenv -SkipTests` uçtan uca geçiyor: ikon, iki exe, ffmpeg kopyalama,
duman testleri, iki zip. `OFFCONV_FROZEN_DIST` ile 5 paketleme testi de geçiyor.

| Ölçüm | Değer |
|---|---|
| Derleme süresi | ~2,5–3 dk |
| Klasör | 608 MB (`toolsfmpeg` 424 MB, `_internal` 159 MB) |
| Zip (normal / portable) | 253 MB / 253 MB |
| Pencere açılışı | ~1 sn |
| Dört ders sunumu → PDF (donmuş `offconv.exe`) | 50 sn, arkada PowerPoint kalmıyor |

Store-Python doğrulaması yapıldı: donmuş exe `settings.json` ve `history.db` dosyalarını gerçek
`%APPDATA%\OfflineConverter` altına yazıyor, Store dışı bir süreç (PowerShell) onları görüyor.

**Engel — Smart App Control.** Bu makinede Smart App Control açık. Son derlemede imzasız
`OfflineConverter.exe` engellendi ("Uygulama Denetimi ilkesi bu dosyayı engelledi"), `offconv.exe`
çalışıyor. Önceki iki derleme çalışmıştı; karar dosya hash'ine göre veriliyor. Bu yüzden
build.ps1'in arayüz duman testi son turda başarısız oldu. Aynı engel, Smart App Control açık
olan her kullanıcıda da çıkar ("Yine de çalıştır" seçeneği yoktur): yayın için **kod imzalama**
gerekir (SignPath açık kaynak programı veya Azure Trusted Signing).

`dist\` içindeki zip'ler başlatıcı düzeltmesinden (`41dde1e`) **önceki** derlemeye ait;
yayınlamadan önce yeniden derlenmeli.

### 3.2 Windows entegrasyonu — bağlandı ve gerçek makinede denendi
`offconv shell install --all` 6 öğeyi kuruyor (Başlat, Masaüstü, Gönder, ön ayar başına Gönder,
sağ tık menüsü, App Paths), `offconv shell uninstall` 10 kaydın hepsini siliyor; kayıt defterinde
ve kısayol klasörlerinde iz kalmıyor. Arayüzde ilk çalıştırma diyaloğu ve Ayarlar → Tümleştirme
sekmesi artık gerçekten kuruyor/kaldırıyor. Sağ tık "PDF'e çevir" komutunun Gezgin'den
tetiklenmesi Smart App Control yüzünden donmuş arayüzle denenemedi.

### 3.3 Yayınlar
- **v2.0.0** (2026-12-02) ve **v2.1.0** (2026-12-03, arayüz yenilemesi) GitHub Releases'ta, iki zip ile.
- Kod imzalama bilerek ertelendi; derleme `-NoVenv -SkipTests -SkipSmoke` ile alınıyor
  (Smart App Control yeni exe'nin duman testini engelliyor). Masaüstü kısayolundan açılıyor.
- Arayüzün tasarım dili `docs/UI_REFRESH.md`'de; ekran görüntüleri `scripts/screenshots.py` ile alınır.
  Tasarımın baştan sona elden geçirilmesi planlanıyor.

### 3.4 Arayüzde bilinen kusurlar
- PDF sıkıştır seçiliyken diğer PDF işlemlerinin seçenekleri de görünüyor.
- Pencere en küçük boyuttayken durum çubuğundaki arka uç etiketi kesiliyor.

---

## 4. Bilinen açık konular

- **Arşiv hedefleri kalabalık.** Her formattan zip/7z/tar üretimi tanımlı (144 kaynak × 6 hedef).
  Hedef seçicide "Tümü" altında kategoriye göre gruplanıyor; yine de kalabalık görünürse yalnızca
  çoklu seçimde önerilmeli.
- **Ön ayarlar değişince entegrasyon yenilenmiyor.** Sabitlenmiş ön ayarlar değişirse sağ tık
  alt komutları ve ön ayar başına Gönder kısayolları eski haliyle kalıyor; yeniden kurmak gerekiyor.
- **Store Python kontrolü iki farklı yerden yapılıyor.** Diyaloglar `paths.is_store_python()`,
  entegrasyon modülü `writes_are_redirected()` kullanıyor; ikisi tek kurala indirilmeli.
- **`ffmpeg_hw_unavailable` kullanılmıyor.** Uygulama henüz donanım kodlayıcı seçmiyor.
- **Eski şifreli .doc/.xls** dosyaları Office açılmadan yakalanamıyor; COM hata eşlemesine kalıyor.
- **TIFF EXIF kısmen korunuyor.** Ana etiketler (Make, Model, Orientation…) kalıyor; EXIF/GPS alt
  bölümleri (DateTimeOriginal, pozlama, konum) TIFF'e taşınmıyor.
- **`docs/FORMATS.md`** her dönüştürücü değişikliğinden sonra `offconv formats --markdown` ile
  yeniden üretilmeli (artık yönlendirilen çıktı UTF-8).
- Testler `HKCU\Software\OfflineConverterTest` adlı boş bir anahtar bırakıyor.
- ~~Ara sıra Qt çökmesi~~ — çözüldü: `tests/gui/conftest.py` her testin sonunda kapanan
  pencereleri siliyor (DeferredDelete).

---

## 5. Ortamla ilgili unutulmaması gerekenler

- **Store Python yönlendirmesi.** Bu makinedeki Python, Microsoft Store sürümü.
  `%APPDATA%` ve `%LOCALAPPDATA%\OfflineConverter` altına yazdıkları paketin özel
  önbelleğine yönleniyor ve **başka süreçler göremiyor**. ffmpeg ve tar bizim alt
  süreçlerimiz olduğu için etkilenmiyor; Office'i COM servisi ayrı başlattığı için
  etkileniyordu. Çözüm: `paths.temp_dir()` yönlendirme varken `%TEMP%` altına geçiyor.
  Bu, kaynaktan çalıştırmada Office dönüşümlerinin tamamen çalışmamasına yol açan hataydı.
- **PowerPoint COM.** `Application.Visible = 0` reddediliyor; `Open(WithWindow=False,
  ReadOnly=True)` kullanılıyor. `ExportAsFixedFormat` içinde `PrintRange=None` tip hatası
  veriyor, gerçek bir `Ranges` nesnesi gerekiyor. `PrintHiddenSlides` Office 16'da etkisiz.
- **COM kapanış gürültüsü.** Son referans bırakılırken RPC kanalı yıkılıyor ve Windows
  seviyesinde yakalanamayan istisnalar oluşuyor. Süreç zaten ölmüşse işaretçi
  sıfırlanıyor (`detach_com_pointer`); kalan gürültü yalnızca faulthandler açıkken
  görünüyor, bu yüzden Office testlerinde bilinçli olarak susturuldu.
- **Sanal ortam.** `.venv` yalnızca `PySide6-Essentials` içermeli; tam `PySide6` veya
  `PySide6-Addons` kurulursa donmuş paket gereksiz yere ~80 MB şişer.

---

## 6. Sık kullanılan komutlar

```powershell
# testler ve lint
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m ruff check src tests

# Office testleri (gerçek COM, yavaş)
$env:OFFCONV_TEST_OFFICE=1; .venv\Scripts\python.exe -m pytest tests -q -m office

# günlük kullanım
.venv\Scripts\python.exe -m offconv                     # arayüz
.venv\Scripts\python.exe -m offconv.cli doctor          # motor durumu
.venv\Scripts\python.exe -m offconv.cli convert <klasör> --to pdf --out-dir <hedef>
.venv\Scripts\python.exe -m offconv.cli formats --markdown > docs\FORMATS.md

# paketleme (yarım kaldı)
powershell -File packaging\build.ps1 -SkipTests
```
