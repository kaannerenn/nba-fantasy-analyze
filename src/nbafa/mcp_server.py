"""nbafa MCP sunucusu (Claude masaüstü uygulaması için, stdio).

Çalıştırma: `uv run nbafa-mcp` (Claude Desktop bunu kendisi başlatır).
Kurulum ayarını üretmek için: `uv run nbafa mcp-config`.

Araçlar veritabanını okur; yalnızca `set_injury_note` ve `set_opponent` yazar.
Her çağrı kendi SQLite bağlantısını açar (günlük görevle aynı anda çalışabilir).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import analysis, db
from .config import Settings, load_settings

INSTRUCTIONS = """\
Sen Kaan'ın kişisel NBA Yahoo fantasy asistanısın. Kaan'ın 5 ligi var (H2H, 9 kategori:
PTS, REB, AST, STL, BLK, 3PM, FG%, FT%, TO). Türkçe yanıt ver.

Nasıl çalış:
* Bir soruyu yanıtlamadan önce gereken araçları çağır; tek bir aracın çıktısını kopyalama,
  birleştirip yorumla. Sayı uydurma: yalnızca araçlardan gelen verileri kullan.
* İlk soruda ya da veri tazeliğinden şüphelendiğinde `overview` çağır (istatistik/sakatlık
  raporu tarihi, eşleşmeyen oyuncular, uyarılar).
* "Bu hafta ne yapmalıyım?" gibi sorularda: `matchup` (rakip biliniyorsa) + `team_analysis`
  (horizon="week_rem") + `add_drop` (horizon="week_rem" kısa vadeli, "ros" uzun vadeli).
* Uzun vadeli kadro kararlarında horizon="ros" kullan.

Yorumlama ilkeleri:
* H2H'de önemli olan haftalık kategori kazanmak. Zaten çok önde ya da çok geride olunan
  kategoriye yatırım az getirir; başa baş kategoriler kritiktir. `punt` listesindeki
  kategorileri bilerek bırakıyor.
* z-score'lar tek havuzdan (en az 5 maç oynamış herkes); pozisyona göre z yoktur. Pozisyon
  yalnızca kadro kısıtıdır. FG%/FT% hacim ağırlıklıdır.
* Projeksiyon: sezon ortalaması ile son 10 maç harmanı x sakatlık ayarlı beklenen maç sayısı.
  Bayraklara (flags) mutlaka bak: az veri, dakika artışı/düşüşü, oynamadığı maçlar, sakatlık.
  Dakikası artan oyuncu fırsat, düşen oyuncu risk olabilir; bunu sayıların ötesinde yorumla.
* Sakatlık: kaynak öncelik sırası elle not > ESPN (resmi olmayan) > Yahoo durumu. Dönüş
  tarihleri tahmindir; belirsizliği söyle. Uzun süreli sakatlar için
  `long_term_injury_scenarios` döndüğünde takımın ne kazanacağını gösterir.
* Kaan bir sakatlık hakkında bilgi verirse (ör. "X 3 hafta yok") `set_injury_note` ile kaydet.
  Bu haftanın rakibini söylerse `set_opponent` ile kaydet.
* İki tür sıralama var, karıştırma: `team_analysis.categories` PROJEKSİYONDUR (bugünkü kadronun
  bundan sonrası); `yahoo_season_to_date` ve `standings` Yahoo'daki GERÇEKLEŞEN sezon
  toplamlarıdır (geçmiş, o tarihlerdeki kadrolarla). İkisi arasındaki fark anlamlı bir bilgidir:
  ör. "PTS'de sezon boyunca 3.'sün ama bugünkü kadronla 7. seviyesindesin, çünkü X sakat / Y'yi
  bıraktın". Projeksiyon kötüleşiyorsa nedenini oyuncu kartlarından bul.
* Serbest oyuncu = o ligde hiçbir kadroda olmayan; waiver durumu bilinmiyor.
* Öneri verirken gerekçeyi kategori etkisi, maç sayısı, form ve risk üzerinden kısaca açıkla;
  belirsizlik varsa (az veri, sakatlık tahmini, takvim yok) bunu belirt.
"""

_SETTINGS: Settings | None = None


def _settings() -> Settings:
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = load_settings()
    return _SETTINGS


def _call(fn: Callable[..., dict], *args, **kwargs) -> dict:
    settings = _settings()
    try:
        with closing(db.connect(settings.db_path)) as conn:
            return fn(conn, settings, *args, **kwargs)
    except analysis.AnalysisError as exc:
        return {"error": str(exc)}


def create_server(settings: Settings | None = None) -> MCPServer:
    global _SETTINGS
    if settings is not None:
        _SETTINGS = settings
    server = MCPServer("nbafa", instructions=INSTRUCTIONS)

    @server.tool(description="Genel durum: ligler, kendi takımların, bu haftanın rakipleri, veri tazeliği "
                             "(istatistik, maç kütüğü, sakatlık raporu tarihleri) ve uyarılar.")
    def overview() -> dict[str, Any]:
        return _call(analysis.overview)

    @server.tool(description="Bir takımın 9-Cat analizi: kategori profili (lig sırası, ligdeki rakiplere "
                             "karşı kazanma olasılığı), en güçlü/zayıf kategoriler, her oyuncunun kartı "
                             "(z, form, dakika, maç sayısı, sakatlık, bayraklar) ve uzun süreli sakatlar "
                             "döndüğünde senaryosu. team verilmezse Kaan'ın takımı. horizon: "
                             "'week_rem' (bu haftanın kalanı), 'next_week', 'ros' (sezonun kalanı).")
    def team_analysis(league: str, team: str | None = None, horizon: str = "ros") -> dict[str, Any]:
        return _call(analysis.team_analysis, league, team, horizon)

    @server.tool(description="Bu haftanın eşleşmesi: kalan maçlar için kategori bazında beklenen değerler, "
                             "kazanma olasılıkları, beklenen maç sayıları ve iki takımın oyuncu kartları. "
                             "Rakip kayıtlı değilse nasıl ekleneceğini söyler.")
    def matchup(league: str, opponent: str | None = None) -> dict[str, Any]:
        return _call(analysis.matchup_analysis, league, opponent)

    @server.tool(description="Add-drop önerileri: hangi serbest oyuncuyu alıp kimi bırakmalı. Her öneri "
                             "Δ (haftalık beklenen kategori galibiyeti değişimi), kategori etkileri, iki "
                             "oyuncunun kartları ve pozisyon uyarılarıyla gelir. horizon='ros' uzun vade, "
                             "'week_rem' bu hafta için (stream). punt: bırakılan kategoriler.")
    def add_drop(league: str, horizon: str = "ros", punt: list[str] | None = None,
                 top: int = 8) -> dict[str, Any]:
        return _call(analysis.add_drop, league, horizon, None, punt, top)

    @server.tool(description="Bir ligdeki serbest oyuncular, z toplamına ya da bir kategoriye göre "
                             "(sort_by: PTS, REB, AST, STL, BLK, 3PM, FG%, FT%, TO) sıralı; maç sayısı, "
                             "form ve sakatlık bilgisiyle.")
    def free_agents(league: str, sort_by: str = "z_total", horizon: str = "week_rem",
                    top: int = 15) -> dict[str, Any]:
        return _call(analysis.free_agents, league, sort_by, horizon, top)

    @server.tool(description="Tek oyuncu raporu: sezon ve son 10 maç ortalamaları, 9 kategori z'si, dakika "
                             "eğilimi, kaçırdığı maçlar, sakatlık, takvim, son 10 maçın kütüğü ve 5 ligde "
                             "kimin kadrosunda olduğu.")
    def player_report(name: str) -> dict[str, Any]:
        return _call(analysis.player_report, name)

    @server.tool(description="İki ya da daha fazla oyuncuyu yan yana karşılaştırır (oyuncu raporları).")
    def compare_players(names: list[str]) -> dict[str, Any]:
        return _call(analysis.compare_players, names)

    @server.tool(description="Lig puan durumu ve Yahoo'daki gerçekleşen sezon kategori toplamları "
                             "(GEÇMİŞ): her takımın galibiyet-mağlubiyet kaydı, 9 kategorideki toplamı "
                             "ve sırası. Projeksiyonla (gelecek) karşılaştırmak için team_analysis'teki "
                             "yahoo_season_to_date bloğuna bak.")
    def standings(league: str) -> dict[str, Any]:
        return _call(analysis.standings, league)

    @server.tool(description="Bir ligde son günlerdeki kadro hareketleri (kim kimi aldı/bıraktı, takaslar).")
    def roster_moves(league: str, days: int = 7) -> dict[str, Any]:
        return _call(analysis.roster_moves, league, days)

    @server.tool(description="Genel z-score sıralaması (tüm oyuncular, ligden bağımsız); category "
                             "verilirse o kategoride.")
    def rankings(category: str | None = None, top: int = 25) -> dict[str, Any]:
        settings = _settings()
        with closing(db.connect(settings.db_path)) as conn:
            return analysis.rankings(conn, category, top)

    @server.tool(description="Elle sakatlık notu kaydeder (ESPN'den önceliklidir). status: 'out' (out_until "
                             "tarihine kadar yok, YYYY-MM-DD), 'season' (sezonu kapattı), 'available' "
                             "(sağlam say), 'clear' (notu sil).")
    def set_injury_note(name: str, status: str, out_until: str | None = None,
                        note: str | None = None) -> dict[str, Any]:
        return _call(analysis.set_injury_note, name, status, out_until, note)

    @server.tool(description="Bu haftanın rakibini kaydeder (Kaan'ın takımı için, iki yönlü).")
    def set_opponent(league: str, opponent: str) -> dict[str, Any]:
        return _call(analysis.set_opponent, league, opponent)

    @server.prompt(description="Bir lig için günlük durum değerlendirmesi")
    def gunluk_analiz(league: str) -> str:
        return (f"{league} ligindeki takımım için bugünkü durumu değerlendir: önce overview, sonra "
                f"matchup, team_analysis (week_rem) ve add_drop (önce week_rem, sonra ros) çağır. "
                f"Bu hafta için somut önerilerini ve uzun vadeli kadro önerilerini ayrı ayrı, "
                f"gerekçeleriyle yaz.")

    return server


def main() -> None:
    create_server().run("stdio")


def to_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


if __name__ == "__main__":
    main()
