# Offline Converter v2 — Ürün Planı

Tarih: 2026-09-06 · Durum: kararlar verildi, uygulamaya geçiliyor

## 1. Amaç

Eski tek dosyalık "Office → PDF" aracını, masaüstünde günlük kullanılan, tamamen çevrimdışı çalışan, çok formatlı ciddi bir dönüştürücüye çevirmek. Ölçüt: "Bir dosyayı sürükle, doğru hedefi seç, bas, bitti." Reklamsız, limitsiz, upload'suz.

## 2. Eski kodun sorunları ve alınan dersler

| Sorun | Sonuç | v2'de ne yapılacak |
|---|---|---|
| Tek dosya, GUI + iş mantığı iç içe | Test edilemez, genişletilemez | `core / converters / backends / gui / cli` katmanları |
| Her dosya için ayrı PowerPoint/Word/Excel COM örneği, thread havuzunda paralel | PowerPoint tek örnekli uygulama; paralel çağrılar çakışıyor, yavaş | Her Office uygulaması için **tek adanmış COM thread'i** (STA), Office işleri sıralı; ffmpeg/Pillow/PDF işleri paralel |
| `Visible = 0` | "Hiding the application window is not allowed" hatası (loglarda görüldü) | `WithWindow=False, ReadOnly=True`; Visible'a dokunma |
| Retry + LibreOffice fallback karışık (aynı fallback iki kez) | Anlaşılmaz hata akışı | Tek retry politikası; backend yoksa daha baştan "kullanılamaz" olarak işaretle |
| Ayarlar `~/.converter_settings.json` | Dağınık | `%APPDATA%\OfflineConverter\` altında settings + history + log |
| Sadece Office → PDF | Dar kapsam | Belge, PDF, görsel, ses, video, veri, arşiv, font, altyazı |
| Test yok, paket yok, CLI yok | Güvenilmez | pytest + fixture üretimi, PyInstaller exe, CLI |

Yaklaşım: **refactor değil, yeniden yazım.** Eski koddan sadece dersler ve COM kalıpları alınır; `legacy/` referans olarak kalır.

## 3. Teknoloji seçimi

**Python kalıyor.** Gerekçe: Office COM'a doğrudan erişim (pywin32), ffmpeg'i alt süreç olarak sürmek kolay, PyMuPDF + Pillow tek başına belge/görsel dünyasının çoğunu kapatıyor, mevcut becerilerine uyuyor.

Alternatifler ve neden değil:
- **C# / WPF**: en "yerli" Windows hissi ama yeni dil, ücretsiz PDF kütüphaneleri zayıf.
- **Electron / Tauri**: modern web UI ama Electron ağır, Tauri Rust toolchain ister (kurulu değil).
- **Flet (Flutter)**: şık ama ağır runtime, masaüstü entegrasyonu zayıf.

### GUI: PySide6 (Qt 6) — önerilen
- Gerçek sürükle-bırak, yüksek DPI, koyu/açık tema, tablo/ağaç görünümleri, sistem tepsisi, QThreadPool, QSettings.
- LGPL, ücretsiz. Paket boyutu ~120–200 MB (kabul edilebilir).
- Alternatif: CustomTkinter (hafif, daha az yetenekli), ttkbootstrap (eski koddaki; sınırları görüldü).

### Kütüphaneler (backend'ler)

| Alan | Kütüphane / araç | Not |
|---|---|---|
| PDF motoru | **PyMuPDF** | render, metin çıkarma, birleştir/böl/döndür/sıkıştır/şifre, görsel→PDF, **EPUB/XPS/MOBI/FB2/CBZ/SVG açar** |
| Görsel | **Pillow** + pillow-heif (HEIC/HEIF) + AVIF eklentisi | yeniden boyutlandır, kalite, EXIF temizle, ICO çoklu boyut |
| Ses / video | **ffmpeg + ffprobe** (PATH'te var, 9.0) | alt süreç, `-progress` ile gerçek yüzde; NVENC/QSV algılama |
| Office | **pywin32 (win32com)** | Word/Excel/PowerPoint yüklü; PDF→DOCX (Word PDF Reflow), DOC→DOCX, XLS→XLSX, PPT→PPTX, ODT/ODS/ODP→PDF, RTF |
| Office (Office'siz) | LibreOffice headless (varsa), PyMuPDF Office desteği, python-docx, python-pptx, openpyxl, mammoth, pdf2docx | Office→PDF için 2. ve 3. kademe; DOCX→TXT/MD/HTML, XLSX↔CSV, PDF→DOCX Office olmadan |
| Markdown / HTML | markdown-it-py, markdownify | MD→HTML→PDF (PyMuPDF Story) ve tersi |
| Veri | csv/json (stdlib), PyYAML, tomli-w, openpyxl, (opsiyonel) pandas+pyarrow | CSV↔JSON↔XLSX↔YAML↔XML↔TOML(↔Parquet) |
| Arşiv | zipfile/tarfile (stdlib), py7zr | ZIP↔7Z↔TAR.GZ, çıkar/oluştur |
| Font | fontTools + brotli | TTF↔OTF↔WOFF↔WOFF2 |
| Altyazı | pysubs2 | SRT↔VTT↔ASS |
| OCR (Faz 2) | Windows yerleşik OCR (winsdk) | Tesseract kurulu değil; Windows 11 kendi offline OCR'ını sunuyor |
| Paketleme | PyInstaller (onedir), opsiyonel Inno Setup | Store Python için proje venv'i şart |
| Test | pytest, pytest-qt | fixture'lar offline üretilir (Pillow, ffmpeg lavfi, python-docx, openpyxl) |

Kurulu OLMAYANLAR ve kararı: LibreOffice (MS Office varken gerekmez; opsiyonel fallback olarak algılanır), ImageMagick/Ghostscript (PyMuPDF+Pillow yeterli), pandoc (gerekmez), tesseract (Windows OCR ile ikame).

## 4. Format matrisi (hedef kapsam)

### Belgeler
| Kaynak | Hedef | Backend |
|---|---|---|
| DOC/DOCX/RTF/ODT/TXT/HTML | PDF | Word COM |
| XLS/XLSX/XLSM/CSV/ODS | PDF | Excel COM |
| PPT/PPTX/PPS/ODP | PDF, PNG/JPG (slayt başına) | PowerPoint COM (+PyMuPDF) |
| DOC / XLS / PPT | DOCX / XLSX / PPTX | COM (eski Office → yeni) |
| DOCX | TXT, MD, HTML | python-docx / mammoth (Office gerekmez) |
| MD / HTML | PDF, DOCX | markdown-it-py + PyMuPDF Story / Word COM |
| EPUB / MOBI / FB2 / XPS / CBZ | PDF, TXT | PyMuPDF |
| TXT | PDF (sayfalanmış), encoding/line-ending dönüşümü | PyMuPDF / stdlib |

### PDF işlemleri
PDF → DOCX (Word COM) · PDF → TXT/MD/HTML (PyMuPDF) · PDF → PNG/JPG/WEBP (DPI seçimi, sayfa aralığı) · Görseller → tek PDF · Birleştir · Böl (aralık / N sayfa / tek tek) · Döndür · Sıkıştır (görsel downsample + garbage collect) · Şifre ekle/kaldır · Sayfa çıkar/sırala · Meta veri düzenle · Filigran (Faz 2)

### Görseller
JPG · PNG · WEBP · BMP · GIF · TIFF · ICO · HEIC/HEIF · AVIF · TGA · PPM · PSD(oku) · SVG(oku, PyMuPDF) → aralarında dönüşüm.
Seçenekler: kalite, yeniden boyutlandırma (yüzde / maks. kenar / sabit), EXIF temizle, saydamlığı düzleştir (arka plan rengi), gri ton, DPI, ICO çoklu boyut (favicon/app ikonu), animasyonlu GIF ↔ MP4/WEBM (ffmpeg).

### Ses (ffmpeg)
MP3 · WAV · FLAC · AAC · M4A · OGG · OPUS · WMA · AIFF ↔. Seçenekler: bitrate, örnekleme hızı, kanal, kırpma, loudness normalize, videodan ses çıkarma.

### Video (ffmpeg)
MP4 · MKV · MOV · AVI · WEBM · WMV · FLV · TS · GIF ↔. **AVI → MP4 (H.264 + AAC, her cihazda oynar) birinci sınıf ön ayar ve "hızlı dönüştür" listesinin başında.** Seçenekler: codec (H.264/H.265/VP9/AV1), CRF kalite, çözünürlük (1080p/720p/480p), FPS, kırpma, sessize alma, hedef boyuta sıkıştır (iki geçiş), kare/thumbnail çıkar, donanım hızlandırma (NVENC/QSV varsa). Hazır ön ayarlar: "WhatsApp", "Telegram", "Web", "Arşiv (kayıpsız)".

### Veri · Arşiv · Font · Altyazı
CSV ↔ JSON ↔ XLSX ↔ YAML ↔ XML ↔ TOML (↔ Parquet) · JSON güzelleştir/küçült · encoding dönüşümü · ZIP ↔ 7Z ↔ TAR.GZ · TTF ↔ OTF ↔ WOFF ↔ WOFF2 · SRT ↔ VTT ↔ ASS

## 5. Uygulama deneyimi (UX)

1. **Bırak**: pencerenin her yerine dosya/klasör sürükle; tür otomatik algılanır, gruplanır.
2. **Seç**: her grup için akıllı hedef önerisi (PPTX → PDF, HEIC → JPG, MOV → MP4…). Tek tıkla "hepsini PDF yap" gibi kısayollar.
3. **Ayarla**: hedefe özel seçenek paneli (kalite, çözünürlük, sayfa aralığı…). Ön ayar kaydet/yükle.
4. **Dönüştür**: kuyruk, dosya başına gerçek yüzde (ffmpeg/PDF sayfa bazlı), iptal, hatalıyı yeniden dene, "çıktıyı aç / Explorer'da göster".

Ek özellikler:
- **Çıktı kuralları**: aynı klasör / sabit klasör / "converted" alt klasörü; isim şablonu `{ad}_{hedef}`; üzerine yaz / benzersiz / atla; klasör yapısını koru.
- **Geçmiş**: son işler, tek tıkla tekrar.
- **Backend paneli**: Office / ffmpeg / HEIC / OCR durumu; eksikse ne yapılacağı (ör. `winget install Gyan.FFmpeg`).
- **Windows entegrasyonu**: masaüstü kısayolu, "Gönder" (Send to) menüsü, Explorer sağ tık "Offline Converter ile dönüştür" (HKCU, geri alınabilir), tek örnek (açıkken dosya açılırsa kuyruğa eklenir), görev çubuğu ilerleme, isteğe bağlı sistem tepsisi.
- **İzlenen klasör (Faz 2)**: klasöre düşen dosyayı otomatik dönüştür.
- **Tema**: koyu / açık / sistem. **Dil**: TR / EN.
- **Klavye**: Ctrl+O aç, Ctrl+Enter başlat, Esc iptal, Del kuyruktan çıkar.
- **CLI**: `oc convert ders.pptx --to pdf`, `oc batch ./klasor --to png --recursive --preset web`.

## 6. Mimari (özet)

```
offline_converter/
  core/        registry (kaynak→hedef çözümleme, çok adımlı zincir: docx→pdf→png), job/queue, progress, cancel, settings, history, logging
  backends/    ffmpeg, office_com (STA thread), pymupdf, pillow, probes (kurulu mu?)
  converters/  documents/, pdf/, images/, audio/, video/, data/, archives/, fonts/, subtitles/
  gui/         PySide6: ana pencere, kuyruk, seçenek panelleri, ayarlar, geçmiş, backend durumu
  cli/         argparse tabanlı komut satırı
tests/         fixture üreticiler + birim/entegrasyon (Office/ffmpeg yoksa skip)
tools/         build.ps1 (PyInstaller), shortcut/sendto/context-menu kurulumu
docs/          DESIGN.md, PRODUCT_PLAN.md
```

Her converter: `sources`, `targets`, `backend`, `options` şeması, `available()` ve `convert(job, progress)`; kayıt defteri (registry) dosya uzantısından hedef listesini üretir, doğrudan yol yoksa BFS ile zincir kurar.

## 7. Teslim fazları

### v2.0 (ilk çalışan sürüm)
- PySide6 arayüz + kuyruk + sürükle-bırak + seçenek panelleri + ön ayar + geçmiş + ayarlar
- Backend'ler: Office COM (Office→PDF, PDF→DOCX, eski→yeni Office), PyMuPDF (tüm PDF işlemleri, e-kitap→PDF), Pillow (+HEIC/AVIF), ffmpeg (ses/video temel set + ön ayarlar), veri (CSV/JSON/XLSX/YAML)
- CLI, testler, PyInstaller exe, masaüstü kısayolu, Send-to
- GitHub'a push, README

### v2.1
- Explorer sağ tık, tek örnek + tepsi, izlenen klasör
- Arşiv, font, altyazı, hedef boyuta video sıkıştırma, donanım hızlandırma
- Windows OCR (görsel/PDF → aranabilir metin), Inno Setup kurulum paketi

### v2.2
- Toplu yeniden adlandırma, görsel kırp/döndür/filigran, PDF filigran/imza
- Ön ayar paylaşımı (dışa/içe aktar), ayrıntılı log görüntüleyici

## 8. Riskler

| Risk | Önlem |
|---|---|
| Office COM kararsızlığı (kilitlenme, açık pencere) | Tek STA thread, zaman aşımı, süreç izleme, sonda `Quit`; Office yoksa python-docx/openpyxl yolları |
| Store Python + PyInstaller uyumsuzluğu | Proje venv'i; gerekirse winget ile standart Python |
| Büyük exe | onedir; ffmpeg PATH'ten kullanılır, paket içine kopyalanmaz (opsiyonel) |
| HEIC/AVIF codec eksikliği | pillow-heif wheel'leri codec'i taşır; probe ile durum panelinde gösterilir |
| Antivirüs yanlış pozitifi (PyInstaller) | onedir + imzasız uyarısı README'de |

## 9. Kararlar (2026-09-06)

| Konu | Karar |
|---|---|
| GUI | PySide6 / Qt 6 |
| Dil | Türkçe + İngilizce, varsayılan Türkçe; README İngilizce |
| v2.0 kapsamı | Belge+PDF, görsel, ses+video, veri+arşiv+font+altyazı — dördü de |
| Öne çıkan dönüşüm | AVI → MP4 (H.264/AAC) ön ayar olarak ilk sırada |
| Ad | "Offline Converter" kalıyor |
| Office | Üç kademe, otomatik seçim: (1) MS Office COM → (2) LibreOffice headless (kuruluysa) → (3) yerleşik temel motor (PyMuPDF Office desteği + mammoth/python-docx → HTML → PDF). Office'siz PDF→DOCX için pdf2docx. Bu makinede LibreOffice kurulmaz. |
| ffmpeg | Derlemede exe klasörüne `tools/ffmpeg/` olarak kopyalanır; çalışma anında önce paket içi, sonra PATH; yoksa panelde kurulum yönergesi |
| Dağıtım | v2.0: exe klasörü + masaüstü kısayolu + Send-to/Explorer sağ tık (HKCU). v2.1: tepsi + izlenen klasör. Kurulum paketi (Inno Setup) şimdilik yok. |

### Dağıtım seçenekleri (açıklama)

1. **Exe klasörü + masaüstü kısayolu** — PyInstaller tüm Python'u ve kütüphaneleri tek klasöre koyar; Python kurulu olmasa da çalışır. Kurulum yok, kopyala-çalıştır. Masaüstü kısayolu + görev çubuğuna sabitleme.
2. **Send-to + Explorer sağ tık** — Dosyaya sağ tık → "Offline Converter ile dönüştür"; dosya doğrudan kuyruğa düşer. Yalnızca kendi kullanıcı hesabına (HKCU) birkaç kayıt defteri anahtarı; uygulama içinden geri alınır; yönetici izni gerekmez.
3. **Inno Setup kurulum paketi** — Klasik Setup.exe (İleri → Bitir), Program Files'a kurar, Başlat menüsü ve "Programlar ve Özellikler"den kaldırma. Başkalarına dağıtmak (GitHub Releases) için anlamlı; makineye Inno Setup aracı kurulması gerekir.
4. **Sistem tepsisi + izlenen klasör** — Kapatınca tepsiye küçülür; belirlediğin klasöre attığın her dosya seçili kurala göre otomatik dönüşür (ör. her AVI → MP4). Arka planda hafif bir süreç çalışır.
