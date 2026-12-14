"""Elle içe aktarma kaynağı: imports/<lig-slug>/ klasörüne bırakılan dosyalar.

Desteklenen biçimler
--------------------
1) CSV (.csv) — başlık satırı zorunlu. Sütunlar (Türkçe karşılıkları da olur):
     team|takim, player|oyuncu, nba_team|nba_takim (ops.), positions|pozisyon (ops.),
     slot (ops.), status|durum (ops.), opponent|rakip (ops., o haftaki rakip takım)

2) Kopyalanmış metin (.txt) — Yahoo sayfasından kopyala-yapıştır. Kurallar:
     * "## Takım Adı", "Team: Takım Adı" ya da "Takım: Takım Adı" satırı yeni takım başlatır.
     * Oyuncu satırı:  [Slot] Ad Soyad  TAKIM - POZ[,POZ]  [Durum]
         örn.  "PG Stephen Curry GS - PG,SG"
               "Jaren Jackson Jr. Mem - PF,C  INJ"
               "BN  Luka Dončić Dal - PG,SG"
     * Bu kalıba uymayan satırlar (istatistik sütunları, "Add/Drop" yazıları vs.)
       yok sayılır.

Tarih: dosya adında tarih varsa (2026-12-14, 14-12-2026, 14.12.2026) o gün,
yoksa içe aktarma günü.
Aynı içerik (sha256) iki kez işlenmez. Dosyalar silinmez/taşınmaz.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path

from ..config import League
from ..matching import normalize_team
from ..models import RosterBatch, RosterEntry
from .base import ROSTERS, DataSource, SourceError

# Dosya adındaki tarih: 2026-12-14, 14-12-2026, 14.12.2026, 14_12_2026
DATE_RES = (
    (re.compile(r"(?<!\d)(\d{4})[-_.](\d{1,2})[-_.](\d{1,2})(?!\d)"), ("y", "m", "d")),
    (re.compile(r"(?<!\d)(\d{1,2})[-_.](\d{1,2})[-_.](\d{4})(?!\d)"), ("d", "m", "y")),
)


def date_from_name(stem: str) -> date | None:
    for rx, order in DATE_RES:
        m = rx.search(stem)
        if m:
            parts = dict(zip(order, (int(g) for g in m.groups())))
            try:
                return date(parts["y"], parts["m"], parts["d"])
            except ValueError:
                return None
    return None
TEAM_HEADER_RE = re.compile(r"^\s*(?:#{1,3}\s*|(?:team|takım|takim)\s*:\s*)(?P<name>\S.*?)\s*$", re.I)
SLOTS = r"PG|SG|G|SF|PF|F|C|UTIL|Util|BN|IL\+?|IR\+?|NA"
PLAYER_RE = re.compile(
    rf"""^\s*
        (?:(?P<slot>{SLOTS})\s+)?
        (?P<name>[^\d\t][^\t]*?)\s+
        (?P<team>[A-Za-z]{{2,4}})\s+-\s+
        (?P<pos>(?:PG|SG|G|SF|PF|F|C)(?:\s*,\s*(?:PG|SG|G|SF|PF|F|C))*)
        (?:\s+(?P<status>INJ|O|GTD|DTD|OUT|SUSP|NA|IL|DD))?
        \b""",
    re.X,
)

CSV_ALIASES = {
    "team": "team", "takim": "team", "takım": "team", "fantasy_team": "team",
    "player": "player", "oyuncu": "player", "name": "player", "ad": "player",
    "nba_team": "nba_team", "nba_takim": "nba_team", "nba_takım": "nba_team",
    "positions": "positions", "pozisyon": "positions", "pos": "positions",
    "slot": "slot", "status": "status", "durum": "status",
    "opponent": "opponent", "rakip": "opponent", "matchup": "opponent", "vs": "opponent",
}


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1254", "latin-1"):  # Windows Türkçe kod sayfası yedeği
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SourceError(f"{path}: metin kodlaması çözülemedi")


def parse_csv(text: str) -> list[RosterEntry]:
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        return []
    fields = {f: CSV_ALIASES.get(f.strip().lower()) for f in reader.fieldnames}
    if "team" not in fields.values() or "player" not in fields.values():
        raise SourceError("CSV başlığında 'team' ve 'player' (ya da takim/oyuncu) sütunları gerekli")
    entries = []
    for row in reader:
        rec = {fields[k]: (v or "").strip() for k, v in row.items() if k in fields and fields[k]}
        if not rec.get("team") or not rec.get("player"):
            continue
        entries.append(
            RosterEntry(
                team_name=rec["team"],
                player_name=rec["player"],
                nba_team=normalize_team(rec.get("nba_team")) or None,
                positions=_clean_pos(rec.get("positions")),
                slot=rec.get("slot") or None,
                status=rec.get("status") or None,
                opponent=rec.get("opponent") or None,
            )
        )
    return entries


def parse_text(text: str) -> list[RosterEntry]:
    entries: list[RosterEntry] = []
    team: str | None = None
    for line in text.splitlines():
        line = line.replace(" ", " ").rstrip()
        if not line.strip():
            continue
        m_team = TEAM_HEADER_RE.match(line)
        if m_team:
            team = m_team.group("name")
            continue
        m = PLAYER_RE.match(line)
        if not m:
            continue
        if team is None:
            raise SourceError(f"takım başlığından önce oyuncu satırı: {line.strip()!r}")
        entries.append(
            RosterEntry(
                team_name=team,
                player_name=re.sub(r"\s+", " ", m.group("name")).strip(),
                nba_team=normalize_team(m.group("team")),
                positions=_clean_pos(m.group("pos")),
                slot=(m.group("slot") or None),
                status=m.group("status"),
            )
        )
    return entries


def _clean_pos(pos: str | None) -> str | None:
    if not pos:
        return None
    return ",".join(p.strip().upper() for p in re.split(r"[,/ ]+", pos) if p.strip())


def parse_file(path: Path) -> list[RosterEntry]:
    text = read_text(path)
    if path.suffix.lower() == ".csv":
        return parse_csv(text)
    return parse_text(text)


SEASON_DIR = "sezon"   # imports/<lig>/sezon/: Yahoo sezon kategori toplamları


@dataclass(frozen=True)
class SeasonTotalsBatch:
    league_slug: str
    snapshot_date: date
    rows: tuple
    origin: str
    fingerprint: str


class ManualImportSource(DataSource):
    name = "manual_import"
    capabilities = frozenset({ROSTERS})
    patterns = ("*.csv", "*.txt")

    def __init__(self, imports_dir: Path, *, today: Callable[[], date] = date.today):
        self.imports_dir = Path(imports_dir)
        self.today = today
        self.errors: list[str] = []

    def files_for(self, league: League) -> list[Path]:
        folder = self.imports_dir / league.slug
        if not folder.is_dir():
            return []
        files = {p for pat in self.patterns for p in folder.glob(pat)}
        # Tarihe göre sırala; tarihsizler en sona (en güncel kabul edilir).
        return sorted(files, key=lambda p: (self._date_of(p) or date.max, p.name))

    def _date_of(self, path: Path) -> date | None:
        return date_from_name(path.stem)

    def fetch_rosters(self, leagues: Iterable[League]) -> list[RosterBatch]:
        batches = []
        self.errors = []
        for league in leagues:
            for path in self.files_for(league):
                try:
                    entries = parse_file(path)
                except (SourceError, ValueError) as exc:
                    self.errors.append(f"{path}: {exc}")
                    continue
                if not entries:
                    self.errors.append(f"{path}: oyuncu satırı bulunamadı")
                    continue
                batches.append(
                    RosterBatch(
                        league_slug=league.slug,
                        snapshot_date=self._date_of(path) or self.today(),
                        entries=tuple(entries),
                        origin=str(path),
                        fingerprint=hashlib.sha256(path.read_bytes()).hexdigest(),
                    )
                )
        return batches

    def fetch_season_totals(self, leagues: Iterable[League]) -> list[SeasonTotalsBatch]:
        """imports/<lig>/sezon/*.csv -> Yahoo sezon kategori toplamları."""
        from ..season_totals import SeasonTotalsError, parse_csv as parse_totals

        out = []
        for league in leagues:
            folder = self.imports_dir / league.slug / SEASON_DIR
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.csv"), key=lambda p: (self._date_of(p) or date.max, p.name)):
                try:
                    rows = parse_totals(read_text(path))
                except (SeasonTotalsError, SourceError) as exc:
                    self.errors.append(f"{path}: {exc}")
                    continue
                if not rows:
                    self.errors.append(f"{path}: takım satırı bulunamadı")
                    continue
                out.append(SeasonTotalsBatch(league.slug, self._date_of(path) or self.today(), tuple(rows),
                                             str(path), hashlib.sha256(path.read_bytes()).hexdigest()))
        return out
