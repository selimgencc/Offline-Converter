# Durum ve devam notları

Son güncelleme: 2026-09-07 · Son commit: `6478d23`

Bu belge, işe ara verdiğimiz noktayı ve kaldığımız yerden devam etmek için gerekenleri tutar.
Tasarımın kendisi `DESIGN.md`, ürün kararları `PRODUCT_PLAN.md`, format matrisi `FORMATS.md`.

---

## 1. Nerede duruyoruz

Uygulama **çalışır durumda**. Hem komut satırı hem pencere arayüzü gerçek dosyalarla denendi.

| Ölçüm | Değer |
|---|---|
| Test | 1754 geçiyor, 64 atlanıyor |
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

### 3.1 Paketleme — **başlıca kalan iş**
İskele hazır ve commit edildi: `packaging/OfflineConverter.spec`, `build.ps1`, `app.manifest`,
`runtime_hook.py`, `make_icon.py`, `make_version_info.py`, `app.svg`, `tests/packaging/test_frozen_smoke.py`.

Durum: PyInstaller derlemesi **bir kez başlatıldı ama tamamlanmadı**. Kesildiğinde
`dist/OfflineConverter/OfflineConverter.exe` (13,5 MB) ve `_internal/` üretilmişti; ikinci
çalıştırılabilir (`offconv.exe`), duman testi ve zip aşamalarına gelinmemişti. Yarım çıktı silindi.

Devam ederken:
1. `powershell -File packaging/build.ps1 -SkipTests` ile hızlı bir tur at, hatayı gör.
2. Sonra tam tur: testler + ikon + iki exe + ffmpeg kopyalama + duman testi + zip.
3. Ölç ve not et: klasör boyutu, zip boyutu, soğuk açılış süresi.
4. `dist/OfflineConverter/offconv.exe doctor` çıktısını kontrol et.
5. Donmuş uygulamayla gerçek dönüşüm yap: dört ders sunumu → PDF.
6. **Kritik doğrulama:** donmuş exe Store-Python yönlendirmesinden etkilenmemeli.
   `paths.writes_are_redirected()` donmuş derlemede `False` döner; ayarların gerçekten
   `%APPDATA%\OfflineConverter` altına düştüğünü ve başka bir süreçten görüldüğünü doğrula.

### 3.2 Eksik küçük parçalar
- `CHANGELOG.md` yazılmadı (README var, 363 satır).
- README `docs/screenshot.png` dosyasına atıf yapıyor, o dosya yok.
  **Dikkat:** elimdeki ekran görüntüsünde kullanıcı adı (`C:\Users\selim\Desktop`) ve ders
  dosyası adları görünüyor. Public repo için nötr örnek dosyalarla ve nötr çıktı yoluyla
  yeniden çekilmeli.
- Windows entegrasyonu (kısayol, Send-to, sağ tık menüsü) kod olarak yazıldı ama **gerçek
  makinede kurulup denenmedi**. `offconv shell install --all` ile denenmeli, sonra
  `offconv shell uninstall` ile geri alınıp kayıt defterinde iz kalmadığı doğrulanmalı.

### 3.3 GitHub'a push
Depo `selimgencc/Offline-Converter` uzağına bağlı, SSH çalışıyor. **Henüz push edilmedi.**
`main` dalı uzaktan 6 commit ileride. Push öncesi son bir kez `git ls-files` ile içerik
gözden geçirilmeli (kişisel yol, e-posta, üretilmiş dosya olmamalı).

---

## 4. Bilinen açık konular (ajanların bildirdiği, henüz yapılmayanlar)

- **Hata kodları kullanılmıyor.** `errors.CODES` içine beş yeni kod eklendi
  (geçersiz sayfa aralığı, eksik sayfa/sekme, şifreli arşiv, yeniden paketleme reddi,
  akış yok) ama dönüştürücüler hâlâ `generic` bildiriyor. Arayüzün doğru seçeneği
  vurgulayabilmesi için her dönüştürücüde ilgili koda geçilmeli.
- **`pillow.tiff_exif()` bağlanmadı.** JPEG EXIF bloğu TIFF yazıcısını kırıyordu; yardımcı
  fonksiyon yazıldı ve test edildi ama `save_kwargs` içine takılmadı, çünkü bu
  `test_images.py` içindeki "meta veri düşürüldü" testini kırıyor. Tek satırlık bağlama +
  o testin güncellenmesi gerekiyor.
- **Arşiv oluşturma kenarları gürültülü.** Her formattan zip/7z/tar üretimi tanımlı olduğu
  için (144 kaynak × 6 hedef), her dosyanın hedef listesinde arşiv seçenekleri çıkıyor.
  Arayüzde çok kalabalık görünüyorsa arşiv hedefleri "Tümü" bölümünde ayrı bir alt başlığa
  alınmalı veya yalnızca çoklu seçimde önerilmeli.
- **HTML çıktıları yan klasörünü kaybediyor.** Word/Excel `<ad>_files` klasörü yazıyor,
  motor tek dosya taşıdığı için görseller kayboluyor; şu an sadece uyarı veriliyor.
- **`docs/FORMATS.md` yeniden üretilmeli** her dönüştürücü değişikliğinden sonra:
  `offconv formats --markdown`.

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
