from __future__ import annotations

from calendar import month_abbr
from collections.abc import Generator
from datetime import date, datetime
from pathlib import Path
from typing import Any

from dateutil.relativedelta import relativedelta

PACKAGE_DIR = Path(__file__).resolve().parent

DATA_DIR = PACKAGE_DIR / "data"
DOWNLOAD_DIR = DATA_DIR / "downloads"
ARCHIVE_DIR = DATA_DIR / "archive"

DB_PATH = DATA_DIR / "fide_ratings.sqlite3"

TEMPOS = ("standard", "rapid", "blitz")

HISTORY_START = "2012-08"

FIDE_DOWNLOAD_URL = "https://ratings.fide.com/download/{tempo}_{month}{year}frl_xml.zip"


def list_url(
    tempo: str,
    year: int,
    month: int,
) -> str:
    if tempo not in TEMPOS:
        raise ValueError(f"Nieznane tempo: {tempo}")

    if not 1 <= month <= 12:
        raise ValueError(f"Nieprawidłowy miesiąc: {month}")

    if not 2000 <= year <= 2099:
        raise ValueError(f"Nieprawidłowy rok: {year}")

    return FIDE_DOWNLOAD_URL.format(
        tempo=tempo,
        month=month_abbr[month].lower(),
        year=f"{year % 100:02d}",
    )


def iter_months(
    start: date | None = None,
    end: date | None = None,
) -> Generator[Any, Any, Any]:
    if start is None:
        start = datetime.strptime(f"{HISTORY_START}-01", "%Y-%m-%d").date()
    if end is None:
        end = date.today()

    while start <= end:
        yield start.year, start.month

        start += relativedelta(months=+1)


for directory in (DATA_DIR, DOWNLOAD_DIR, ARCHIVE_DIR):
    directory.mkdir(parents=True, exist_ok=True)
