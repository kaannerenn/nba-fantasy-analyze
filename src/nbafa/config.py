"""Ayarlar: config.toml + .env + varsayılanlar.

Hiçbir gizli bilgi kodda tutulmaz; .env ve config.toml .gitignore'dadır.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# Depo kökü: src/nbafa/config.py -> ../../
PROJECT_ROOT = Path(__file__).resolve().parents[2]

PASSTHROUGH_ENV = ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "NBAFA_SYSTEM_CERTS")

CATEGORIES = ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO")


@dataclass(frozen=True)
class League:
    slug: str
    name: str
    yahoo_league_key: str | None = None
    my_team: str | None = None           # bu ligdeki kendi takımının adı
    punt: tuple[str, ...] = ()           # bilerek bırakılan kategoriler (ör. FT%, TO)


CATEGORY_ALIASES = {
    "PTS": "PTS", "REB": "REB", "AST": "AST", "STL": "STL", "BLK": "BLK",
    "3PM": "3PM", "3PTM": "3PM", "3P": "3PM", "FG3M": "3PM",
    "FG%": "FG%", "FG": "FG%", "FT%": "FT%", "FT": "FT%", "TO": "TO", "TOV": "TO",
}


def normalize_categories(values) -> tuple[str, ...]:
    out = []
    for v in values or ():
        cat = CATEGORY_ALIASES.get(str(v).strip().upper())
        if cat is None:
            raise ValueError(f"bilinmeyen kategori: {v!r} (geçerli: {', '.join(CATEGORIES)})")
        if cat not in out:
            out.append(cat)
    return tuple(out)


@dataclass
class Settings:
    root: Path
    db_path: Path
    imports_dir: Path
    reports_dir: Path
    timezone: str = "Europe/Istanbul"
    leagues: list[League] = field(default_factory=list)
    nba_request_delay: float = 1.0
    nba_timeout: int = 30
    nba_retries: int = 3
    min_games: int = 5
    stale_after_days: int = 2

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def today(self) -> date:
        return datetime.now(self.tz).date()

    def now_iso(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")


def load_dotenv(path: Path) -> dict[str, str]:
    """Basit .env okuyucu (KEY=VALUE, # yorum). Ortamdaki değerler önceliklidir."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_settings(root: Path | None = None) -> Settings:
    root = Path(root) if root else PROJECT_ROOT
    dotenv = load_dotenv(root / ".env")
    env = {**dotenv, **os.environ}
    # Kütüphanelerin doğrudan ortamdan okuduğu ayarlar: .env'de varsa ortama aktar
    # (ortamda zaten tanımlıysa ona dokunma).
    for key in PASSTHROUGH_ENV:
        if dotenv.get(key) and key not in os.environ:
            os.environ[key] = dotenv[key]

    def _path(key: str, default: str) -> Path:
        p = Path(env.get(key) or default)
        return p if p.is_absolute() else root / p

    config_path = _path("NBAFA_CONFIG", "config.toml")
    if not config_path.is_file():
        config_path = root / "config.example.toml"
    cfg: dict = {}
    if config_path.is_file():
        with config_path.open("rb") as fh:
            cfg = tomllib.load(fh)

    leagues = [
        League(
            slug=item["slug"],
            name=item.get("name", item["slug"]),
            yahoo_league_key=item.get("yahoo_league_key"),
            my_team=item.get("my_team") or None,
            punt=normalize_categories(item.get("punt", [])),
        )
        for item in cfg.get("leagues", [])
    ]
    nba = cfg.get("nba", {})
    return Settings(
        root=root,
        db_path=_path("NBAFA_DB", "data/nbafa.sqlite3"),
        imports_dir=_path("NBAFA_IMPORTS", "imports"),
        reports_dir=_path("NBAFA_REPORTS", "reports"),
        timezone=cfg.get("timezone", "Europe/Istanbul"),
        leagues=leagues,
        nba_request_delay=float(nba.get("request_delay_seconds", 1.0)),
        nba_timeout=int(nba.get("timeout_seconds", 30)),
        nba_retries=int(nba.get("retries", 3)),
        min_games=int(cfg.get("zscore", {}).get("min_games", 5)),
        stale_after_days=int(cfg.get("health", {}).get("stale_after_days", 2)),
    )


def season_for(day: date) -> str:
    """NBA sezon etiketi: 2026-12-11 -> '2026-27'. Sezon Ekim'de başlar."""
    start = day.year if day.month >= 10 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"
