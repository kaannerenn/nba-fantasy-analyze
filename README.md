# nbafa — NBA Yahoo Fantasy Asistanı (Aşama 1: veri temeli)

Yahoo NBA **H2H 9-Cat** ligleri için kişisel asistanın veri katmanı.
Kategoriler: PTS, REB, AST, STL, BLK, 3PM, FG%, FT%, TO.

Tek kullanıcılı, Windows bilgisayarda çalışır; sunucu yoktur. Tüm veri tek bir
SQLite dosyasında (`data/nbafa.sqlite3`) tutulur.

> **Gizlilik:** Depo herkese açıktır. Kadro dosyaları (`imports/`) bilerek
> repoda tutulur (bilgisayarlar arası taşıma ve geçmiş için). Veritabanı
> (`data/`), `reports/`, `logs/`, `config.toml`, `.env` ve her türlü
> anahtar/token dosyası `.gitignore`'dadır ve asla commit edilmez.

## Ne yapar?

| Parça | Açıklama |
|---|---|
| `NbaStatsSource` | `nba_api` ile güncel oyuncu havuzu + sezon toplamları. İstekler arası **1 sn bekleme**, hata olursa artan beklemeyle 3 deneme. |
| `ManualImportSource` | `imports/<lig>/` klasörüne bırakılan kopyalanmış Yahoo metni (`.txt`) veya `.csv` kadroları. |
| `YahooApiSource` | Yalnızca iskelet; Yahoo API onayı gelince doldurulacak. Üç kaynak da aynı `DataSource` arayüzünü uygular. |
| Oyuncu eşleme | Yahoo adı ↔ NBA kimliği: aksan temizliği (Dončić → doncic), "Jr./III" temizliği, Yahoo takım kısaltmaları (GS→GSW, NY→NYK…), aynı adlı oyuncularda takımla ayırma, bulanık eşleşme, **elle düzeltme tablosu**. |
| Tarihli kayıt | Kadro ve istatistik anlık görüntüleri günlük tutulur, **silinmez**. İki günün kadrosu karşılaştırılıp her takımın aldığı/bıraktığı oyuncular (takaslar dahil) çıkarılır. |
| 9-Cat z-score | Tek ortak havuz: en az 5 maç oynamış tüm oyuncular. Pozisyona göre z-score yok. FG%/FT% hacim ağırlıklı. |
| Sağlık kontrolü | Lig başına son kadro günü, takım/oyuncu sayısı, eşleşmeyen ve bulanık eşleşen oyuncu sayısı; NBA verisinin son güncellemesi. |
| Add-drop önerileri | Serbest oyuncuları, takımının ligdeki rakiplere karşı haftalık beklenen kategori galibiyetine katkısına göre sıralar (Aşama 2). |
| `nbafa daily` | Hepsini sırayla yapan tek komut (Görev Zamanlayıcı bunu çağırır). |

## İlk kurulum (Windows)

1. **uv'yi kurun** (Python'u da uv getirir). PowerShell:
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
   Yeni bir terminal açıp `uv --version` ile kontrol edin.
2. **Depoyu indirin:**
   ```powershell
   cd $HOME\Documents
   git clone https://github.com/kaannerenn/nba-fantasy-analyze.git
   cd nba-fantasy-analyze
   ```
3. **Bağımlılıkları kurun ve testleri çalıştırın:**
   ```powershell
   uv sync
   uv run pytest
   ```
4. **Ayar dosyasını oluşturun:**
   ```powershell
   Copy-Item config.example.toml config.toml
   Copy-Item .env.example .env      # isteğe bağlı
   ```
   `config.toml` içinde 5 lig hazır (sertfantazi, Not Chaos, ITU Basket, BUM,
   Alelacele). `slug` değerleri `imports/` altındaki klasör adlarıdır.
5. **Veritabanını ve klasörleri hazırlayın:**
   ```powershell
   uv run nbafa init
   ```
6. **NBA verisini ilk kez çekin** (stats.nba.com'a gerçek istek; ev
   bağlantısından çalışır, bulut sunuculardan çalışmaz):
   ```powershell
   uv run nbafa nba
   uv run nbafa zscores --top 20
   ```
7. **Kadroları içe aktarın** (aşağıdaki biçimle), sonra:
   ```powershell
   uv run nbafa daily
   uv run nbafa unmatched          # eşleşmeyen varsa
   ```
8. **Günlük görevi kurun** (aşağıda).

## Kadroları içe aktarma

Her lig için bir klasör: `imports/sertfantazi/`, `imports/not-chaos/`, … Dosya
adında tarih varsa kadro o güne yazılır (`2026-12-14.csv`, `14-12-2026.csv` ya da `14.12.2026.csv`), yoksa
içe aktarma gününe. Aynı içerikteki dosya iki kez işlenmez; dosyalar silinmez.
Aynı güne ikinci bir dosya gelirse o günün o lige ait görüntüsü yenilenir,
önceki günler hiç değişmez.

**Metin (`.txt`) — Yahoo'dan kopyala-yapıştır.** Her takımın başına
`## Takım Adı` (ya da `Takım: Takım Adı`) satırı koyun, altına Yahoo
kadro tablosunu yapıştırın. Şu kalıba uyan satırlar okunur, gerisi (başlıklar,
istatistik sütunları, "Player Note" vb.) yok sayılır:

```
## Kaan'ın Takımı
PG Stephen Curry GS - PG,SG
PF Jaren Jackson Jr. Mem - PF,C  INJ
BN Fred VanVleet Hou - PG
IL Paolo Banchero Orl - PF  O
```

**CSV (`.csv`)** — başlık satırı zorunlu; `,` `;` veya sekme ayracı olur.
Sütunlar: `team` (ya da `takim`), `player` (`oyuncu`), isteğe bağlı
`nba_team`, `positions`, `slot`, `status`. Excel'in Türkçe (ANSI) kaydı da okunur.

Örnekler: [`examples/imports/ornek-lig/`](examples/imports/ornek-lig).

### Eşleşmeyen oyuncuyu düzeltme

```powershell
uv run nbafa unmatched                     # lig, Yahoo adı, takım
uv run nbafa search "morris"               # NBA kimliğini bul (kimlik, ad, takım)
uv run nbafa map "Yahoo'daki Ad" <NBA_ID>  # elle eşle (tüm günler yeniden eşlenir)
uv run nbafa map "Yahoo'daki Ad" <NBA_ID> --team PHI   # yalnızca o takımdayken
```

## Komutlar

| Komut | İş |
|---|---|
| `nbafa daily [--skip-nba] [--date YYYY-MM-DD]` | Günlük akış: NBA verisi → kadro içe aktarma → z-score → kadro farkları → sağlık. Rapor `reports/daily-<gün>.txt`. Bir adım hata verirse diğerleri sürer; çıkış kodu 1 olur. |
| `nbafa import [--force]` | Yalnızca `imports/` klasörü. |
| `nbafa nba` | Yalnızca NBA oyuncu havuzu + istatistik (+ z-score). |
| `nbafa health [--strict]` | Sağlık kontrolü. |
| `nbafa diff <lig> [--from D] [--to D]` | İki günün kadro farkı (varsayılan: son iki gün). |
| `nbafa zscores [--top N] [--date D]` | 9-Cat z-score sıralaması. |
| `nbafa unmatched` / `search` / `map` | Eşleme yönetimi. |
| `nbafa teams <lig>` | Ligdeki takım adları. |
| `nbafa add-drop <lig> [--team] [--top N] [--per-add N] [--punt ...]` | Add-drop önerileri. |

## 9-Cat z-score kuralları

* **Havuz:** o günün istatistik görüntüsünde **en az 5 maç** oynamış tüm
  oyuncular. Bütün araçlar (bugün ve sonraki aşamalarda) bu tek havuzu
  `zscores.load_pool` üzerinden kullanır.
* **Pozisyona göre z-score yoktur.** Pozisyon yalnızca kadro kısıtıdır.
* Sayısal kategoriler: maç başı ortalamanın havuz ortalaması/standart sapmasına göre z'si.
* **TO:** işaret ters (az top kaybı = pozitif z).
* **FG% / FT% hacim ağırlıklı:** `etki = (oyuncu% − havuz%) × deneme/maç`,
  `havuz% = toplam isabet / toplam deneme`; sonra etkinin z'si.

## Windows Görev Zamanlayıcı (her gün 09:15)

Bilgisayarın saat dilimi İstanbul (UTC+3) olmalı; görev yerel saatle çalışır.

**Kolay yol (PowerShell, depo klasöründe):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1
Start-ScheduledTask -TaskName nbafa-gunluk     # hemen bir kez dene
Get-Content logs\daily.log -Tail 40           # çıktıyı gör
```
Betik görevi şu ayarlarla kaydeder: her gün 09:15, bilgisayar o saatte
kapalı/uykudaysa **açılınca çalıştır**, pilde de çalış, 30 dk zaman sınırı,
hata olursa 10 dk arayla 2 yeniden deneme.

**Elle (GUI) kurmak isterseniz:** Görev Zamanlayıcı → *Temel Görev Oluştur* →
Günlük, 09:15 → *Program başlat* → Program: `cmd.exe`, Bağımsız değişkenler:
`/c "C:\...\nba-fantasy-analyze\scripts\daily.cmd"`, Başlangıç konumu: depo
klasörü. Ardından görevin *Ayarlar* sekmesinde "Zamanlanmış başlatma
kaçırılırsa görevi en kısa sürede çalıştır" seçeneğini işaretleyin.

`scripts\daily.cmd` depo klasörüne geçer, `uv run --frozen nbafa daily`
çalıştırır ve çıktıyı `logs\daily.log` dosyasına ekler. `uv` bulunamazsa
dosyadaki `PATH` satırına `uv.exe`'nin tam klasörünü yazın (`where uv`).

## Add-drop önerileri

**Kurulum (bir kez):** her lig için kendi takımının adını `config.toml`'a yaz.
```powershell
uv run nbafa teams sertfantazi       # ligdeki takım adlarını listeler
```
```toml
[[leagues]]
slug = "sertfantazi"
name = "sertfantazi"
my_team = "Takımının Adı"      # teams çıktısındaki gibi (büyük/küçük harf, aksan önemsiz)
punt = []                      # isteğe bağlı, ör. ["FT%", "TO"]
```

**Kullanım:**
```powershell
uv run nbafa add-drop sertfantazi
uv run nbafa add-drop bum --top 15 --per-add 2 --punt FT% TO
```
`my_team` tanımlı her lig için en iyi 3 öneri günlük rapora da eklenir.

**Nasıl hesaplanır?**
* **Serbest oyuncu:** z havuzundaki (en az 5 maç) ama o ligde hiçbir kadroda
  olmayan oyuncu. Bu yüzden ligdeki **tüm takımların** kadrosu içe aktarılmalı.
* **Takım gücü:** aktif oyuncuların maç başı ortalamalarının toplamı; IL/IL+
  slotundakiler sayılmaz ve bırakma adayı olmaz. FG%/FT% takımın toplam
  isabet/denemesinden hesaplanır.
* **Ölçü:** her rakibe karşı her kategoride kazanma olasılığı
  `Φ(fark / takımlar arası standart sapma)` (TO'da az olan kazanır). Rakipler
  üzerinden ortalanır, kategoriler üzerinden toplanır: "haftalık beklenen
  kategori galibiyeti" (0-9). `punt` kategorileri toplamdan çıkar.
* **Δ:** "Y'yi al, X'i bırak" değişikliğinin bu sayıya etkisi. Zaten çok önde
  ya da çok geride olduğun kategorideki iyileşme az puan getirir.
* **Pozisyon:** yalnızca uyarı olarak: bir pozisyon grubunda (G/F/C) oynayabilen
  son oyuncu gidiyorsa `!` ile belirtilir. Serbest oyuncunun pozisyonu, herhangi
  bir ligin kadrosunda görüldüyse Yahoo'dan bilinir, yoksa "bilinmiyor" yazar.

**Henüz hesaba katılmayanlar:** haftalık maç sayısı (takvim), son 14/30 gün
formu, serbest oyuncuların sakatlığı ve waiver durumu.

## SSL sertifika hatası (`CERTIFICATE_VERIFY_FAILED`)

Python normalde kendi sertifika listesini kullanır ve Windows'un güvendiği kök
sertifikaları görmez. nbafa bu yüzden NBA isteklerinde **Windows sertifika
deposunu** kullanır ([truststore](https://pypi.org/project/truststore/)).
Doğrulama hiçbir zaman kapatılmaz.

Hata yine de sürerse sertifikayı kimin verdiğine bakın (PowerShell):
```powershell
$r = [Net.HttpWebRequest]::Create("https://stats.nba.com"); try { $r.GetResponse() | Out-Null } catch {}; $r.ServicePoint.Certificate.Issuer
```
* Sonuçta **Kaspersky, ESET, Avast, AVG, Bitdefender** gibi bir ad varsa
  antivirüs HTTPS trafiğini tarıyordur. Antivirüsün "HTTPS/SSL tarama"
  ayarında `stats.nba.com` için istisna ekleyin.
* Kurum ağındaysanız kurumun kök sertifikasını bir `.pem` dosyasına
  aktarıp `.env` içinde `REQUESTS_CA_BUNDLE=C:\yol\kurum.pem` tanımlayın.
* Windows deposunu kullanmayı kapatmak için: `.env` içinde `NBAFA_SYSTEM_CERTS=0`.

## Geliştirme

```bash
uv sync
uv run pytest
```
Testler stats.nba.com'a **hiç istek atmaz**; `NbaStatsSource`'a sahte bir
`fetcher` verilir (`tests/conftest.py`).

Yapı:
```
src/nbafa/
  config.py        ayarlar (.env + config.toml), sezon etiketi
  db.py            SQLite şeması
  models.py        ortak veri tipleri
  sources/         base.py (arayüz), nba_stats.py, manual.py, yahoo_api.py
  matching.py      oyuncu eşleme + elle düzeltme
  snapshots.py     tarihli kayıt + kadro farkları
  zscores.py       9-Cat z-score (tek havuz)
  adddrop.py       add-drop önerileri (haftalık beklenen kategori galibiyeti)
  health.py        sağlık kontrolü
  pipeline.py      günlük akış
  cli.py           komut satırı
```

## Sonraki aşamalar (henüz yok)

Takas modeli, MCP sunucusu, e-posta raporu, ekran
görüntüsünden kadro okuma, Yahoo API kaynağının doldurulması.
