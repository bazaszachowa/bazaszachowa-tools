from __future__ import annotations

from calendar import month_abbr
from datetime import date

from .config import TEMPOS, list_url

FIDE_LEGACY_URL = "https://ratings.fide.com/download/{month}{year}frl.zip"

MARK_WEEKS_BASE_URL = "https://mark-weeks.com/chess/ratings"


def expected_periods(
    end: tuple[int, int] | None = None,
) -> list[tuple[int, int]]:
    if end is None:
        today = date.today()
        end = (today.year, today.month)

    end_year, end_month = end
    periods: list[tuple[int, int]] = []

    for year in range(1971, end_year + 1):
        if year <= 2000:
            months = [1]
        elif year <= 2008:
            months = [1, 4, 7, 10]
        elif year == 2009:
            months = [1, 4, 7, 9, 11]
        elif year <= 2011:
            months = [1, 5, 9]
        elif year == 2012:
            months = [1, 5] + list(range(8, 13))
        else:
            months = list(range(1, 13))

        for month in months:
            if (year, month) <= (end_year, end_month):
                periods.append((year, month))

    return periods


def expected_tempos(year: int, month: int) -> tuple[str, ...]:
    if (year, month) < (2012, 8):
        return ("standard",)

    return TEMPOS


def expected_lists(
    end: tuple[int, int] | None = None,
) -> list[tuple[str, int, int]]:
    result: list[tuple[str, int, int]] = []

    for year, month in expected_periods(end):
        for tempo in expected_tempos(year, month):
            result.append((tempo, year, month))

    return result


def archive_source(year: int, month: int) -> str:
    if year <= 2000:
        return "mark-weeks"

    return "fide"


def archive_url(tempo: str, year: int, month: int) -> str:
    if tempo not in TEMPOS:
        raise ValueError(f"Nieznane tempo: {tempo}")

    if not 1 <= month <= 12:
        raise ValueError("Miesiąc musi być z zakresu 1-12.")

    if year <= 2000:
        if tempo != "standard":
            raise ValueError("Archiwum Mark Weeks zawiera tylko listy standard.")

        filename = f"{year}.zip" if year <= 1974 else f"{year}-01.zip"

        return f"{MARK_WEEKS_BASE_URL}/{filename}"

    if year < 2012 or (year == 2012 and month < 8):
        if tempo != "standard":
            raise ValueError(
                "Historyczne listy FIDE przed sierpniem 2012 "
                "są obsługiwane tylko dla standard."
            )

        return FIDE_LEGACY_URL.format(
            month=month_abbr[month].lower(),
            year=f"{year % 100:02d}",
        )

    return list_url(tempo, year, month)
