# CLAUDE.md — nbafa (NBA Yahoo fantasy asistanı)

Yeni bir oturum bu dosyayı okuyarak kaldığı yerden devam edebilmeli. Ayrıntılı
kullanım README.md'de; burada bağlam, kararlar ve kurallar var.

## Kullanıcı ve amaç

* Kaan'ın 5 Yahoo NBA **H2H 9-Cat** ligi var (16'şar takım). Kategoriler: PTS, REB,
  AST, STL, BLK, 3PM, FG%, FT%, TO.
  Lig slug'ları (`imports/` klasör adları): `sertfantazi`, `not-chaos`, `itu-basket`,
  `bum`, `alelacele`.
* Uygulama Kaan'ın **Windows** bilgisayarında tek kullanıcılı çalışır; sunucu yok.
  Tek SQLite dosyası (`data/nbafa.sqlite3`). Günlük görev: Windows Görev
  Zamanlayıcı 09:15 (TR) → `scripts\daily.cmd` → `uv run nbafa daily`.
* Kaan teknik ama README okumayı atlayabiliyor: her adımı **PowerShell
  komutlarıyla, sırayla** ver. Yanıtlar ve dokümanlar **Türkçe**; kod, commit
  mesajları İngilizce olabilir.

## Değişmez kurallar

* Repo **herkese açık**. `data/`, `reports/`, `logs/`, `config.toml`, `.env` ve her
  türlü anahtar/token asla commit edilmez. `imports/` (kadro CSV'leri) **bilerek**
  repoda (Kaan'ın kararı; bilgisayarlar arası taşıma ve bulut oturumlarında gerçek
  veriyle çalışmak için).
* **stats.nba.com ve ESPN bulut IP'lerinden erişilemez.** Testlerde ve bulut
  oturumunda canlı çağrı yapma; kaynaklara sahte `fetcher` ver (`tests/conftest.py`:
  `FakeFetcher`, `fake_game_logs`, `fake_schedule`, `espn_payload`). nba_api
  isteklerinde en az 1 sn bekleme var.
* HTTPS için Windows sertifika deposu kullanılır (`truststore`); doğrulama asla
  kapatılmaz.
* Geliştirme dalı: `claude/kind-faraday-bxpe0q` (Kaan bu dalı kullanıyor).

## Mimari (`src/nbafa/`)

| Modül | İş |
|---|---|
| `sources/` | Ortak `DataSource` arayüzü: `NbaStatsSource` (havuz, sezon toplamı, maç kütüğü `leaguegamelog`, takvim `scheduleleaguev2`), `EspnInjurySource`, `ManualImportSource` (imports/ CSV/metin), `YahooApiSource` (boş iskelet, API onayı yok) |
| `matching.py` | Yahoo adı ↔ NBA kimliği (aksan, Jr., takım kısaltması, bulanık, elle düzeltme tablosu) |
| `snapshots.py` | Tarihli kadro/istatistik görüntüleri (silinmez), kadro farkları, eşleşmeler |
| `zscores.py` | 9-Cat z-score — TEK havuz |
| `injuries.py`, `schedule.py`, `projections.py` | Sakatlık çözümü, fantasy haftası, oyuncu projeksiyonu |
| `adddrop.py`, `matchup.py` | Add-drop önerileri, haftalık eşleşme |
| `season_totals.py` | Yahoo gerçekleşen sezon toplamları + puan durumu |
| `analysis.py` | Claude için analiz paketleri (JSON) |
| `mcp_server.py` | MCP sunucusu (mcp 2.x `MCPServer`, stdio, Claude masaüstü) |
| `pipeline.py`, `cli.py`, `health.py` | Günlük akış, komutlar, sağlık kontrolü |

## Model kararları (değiştirmeden önce Kaan'a sor)

* **z-score:** havuz = o günün istatistiğinde en az 5 maç oynamış herkes; tüm
  araçlar aynı havuzu kullanır. Pozisyona göre z YOK (pozisyon yalnızca kadro
  kısıtı/uyarısı). FG%/FT% hacim ağırlıklı: `(oyuncu% − havuz%) × deneme`.
* **Projeksiyon:** oran = `0.7·sezon + 0.3·son10` (son 10'da ≥5 maç). Beklenen maç =
  takvimdeki maç günleri × o gün oynama olasılığı.
* **Sakatlık önceliği:** elle not > ESPN > Yahoo durumu. Out+tarih → dönüşe kadar 0;
  Out tarihsiz → ilk 3 gün 0 sonra 0.7; DTD/Q/GTD 0.6; Doubtful 0.25; Probable 0.9
  (ilk 3 gün); sezon → 0. Uzun süreli = dönüşe >21 gün.
* **IL:** otomatik dışlanmaz; katkıyı sakatlık bilgisi belirler.
* **Ufuklar:** `ros` (sezonun kalanı, ortalama haftaya çevrilmiş; varsayılan),
  `week_rem` (bu haftanın kalanı), `next_week`. Fantasy haftası pazartesi-pazar, ABD
  doğu saati.
* **Add-drop ölçüsü:** ligdeki her rakibe karşı haftalık beklenen kategori galibiyeti
  `Σ_kategori ort_rakip Φ(fark / takımlar arası std)`; punt kategorileri hariç; Δ'ya
  göre sıralanır.
* **Eşleşme:** `Φ(fark / √(var_ben + var_rakip))`, varyans maç kütüğünden.
* **Projeksiyon ≠ Yahoo sezon toplamı.** `team_analysis.categories` gelecek (bugünkü
  kadro); `yahoo_season_to_date`/`standings` geçmiş. Kaan bu farkı sordu; ikisi
  ayrı tutulur ve açıkça etiketlenir.
* Bench/günlük aktif kadro sınırı modellenmiyor (Kaan: bench oyuncuları maçı olduğu
  gün genelde oynuyor; etki küçük ve tüm takımlar için simetrik).

## Veri dosyaları

* Kadro: `imports/<lig>/<tarih>.csv` (tarih `14-12-2026`, `14.12.2026` ya da
  `2026-12-14`). Sütunlar: `team, player, nba_team, positions, slot, status`, isteğe
  bağlı `opponent` (o takımın bu haftaki rakibi → eşleşme tablosu). Kaan kadroları
  tarayıcıdaki Claude'a (Chrome eklentisi) Yahoo'dan çektiriyor.
* Yahoo sezon toplamları: `imports/<lig>/sezon/<tarih>.csv` (team, W-L-T, FGM/FGA,
  FG%, FTM/FTA, FT%, 3PTM, PTS, REB, AST, ST, BLK, TO).
* Ayarlar: `config.toml` (gitignore'da): lig başına `my_team`, `punt`.

## Geliştirme

```bash
uv sync
uv run pytest          # canlı çağrı yok; hepsi geçmeli
```
Yeni veri kaynağı = `DataSource` alt sınıfı + enjekte edilebilir fetcher + sahte
veriyle test. Şema değişikliği = yalnızca yeni tablo/`CREATE IF NOT EXISTS`
(Kaan'ın mevcut veritabanı yerinde yükseltilir); `SCHEMA_VERSION` artır.

## Durum ve sıradakiler

* Tamam: Aşama 1 (veri temeli), 2 (add-drop), 3 (form/sakatlık/takvim
  projeksiyonu, eşleşme, MCP sunucusu, Yahoo sezon toplamları).
* Bekleyen: Kaan ev bilgisayarına geçecek (data/, imports/, config.toml taşınacak),
  orada Görev Zamanlayıcı ve Claude masaüstü MCP kurulumu (`uv run nbafa mcp-config`).
* Kaan, add-drop önerilerinde beğenmediği noktaları henüz örnekle paylaşmadı; sor.
* Fikirler (sırası Kaan'la belirlenecek): boş gece/kalabalık gece değeri (stream
  için günlük kadro simülasyonu), web/telefon için uzak MCP (tünel + yetkilendirme;
  şimdilik ertelendi), takas modeli, sabah e-posta raporu, Yahoo API kaynağı, ekran
  görüntüsünden kadro okuma.
