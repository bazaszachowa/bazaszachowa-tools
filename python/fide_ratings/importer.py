from __future__ import annotations

from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from .archive import archive_source, archive_url
from .config import DOWNLOAD_DIR, TEMPOS
from .database import Database, Record
from .downloader import download_and_prepare, sha256_file
from .parser import (
    parse_fide_txt,
    parse_mark_weeks_txt,
    parse_xml,
)


def get_period_value(
    item: dict[str, object],
    key: str,
) -> int:
    value = item.get(key)

    if not isinstance(value, int):
        raise ValueError(f"Nieprawidłowa wartość {key}: {value!r}")

    return value


def validate_period(
    tempo: str,
    year: int,
    month: int,
) -> None:
    if tempo not in TEMPOS:
        raise ValueError(f"Nieznane tempo: {tempo}")

    if year < 1900:
        raise ValueError("Nieprawidłowy rok.")

    if not 1 <= month <= 12:
        raise ValueError("Miesiąc musi być z zakresu 1-12.")


def identify_source(source_url: str) -> str:
    host = urlparse(source_url).hostname

    if host is None:
        raise ValueError(
            "Nie można rozpoznać źródła. Podaj adres URL FIDE albo Mark Weeks."
        )

    host = host.lower()

    if host == "ratings.fide.com" or host.endswith(".fide.com"):
        return "fide"

    if host == "mark-weeks.com" or host.endswith(".mark-weeks.com"):
        return "mark-weeks"

    raise ValueError(f"Nieobsługiwane źródło danych: {host}")


def parse_source_file(
    path: Path,
    tempo: str,
    source: str,
) -> list[Record]:
    suffix = path.suffix.lower()

    if source == "fide":
        if suffix == ".xml":
            return parse_xml(path, tempo)

        if suffix == ".txt":
            if tempo != "standard":
                raise ValueError("Parser FIDE TXT obsługuje listy standard.")

            return parse_fide_txt(path)

        raise ValueError(f"Nieobsługiwany format FIDE: {suffix}")

    if source == "mark-weeks":
        if suffix != ".txt":
            raise ValueError("Mark Weeks powinien dostarczać pliki TXT.")

        if tempo != "standard":
            raise ValueError("Mark Weeks obsługuje tylko standard.")

        return parse_mark_weeks_txt(path)

    raise ValueError(f"Nieznane źródło: {source}")


def import_file(
    database: Database,
    tempo: str,
    year: int,
    month: int,
    path: str | Path,
    source_url: str,
    force: bool = False,
    digest: str | None = None,
) -> dict[str, object]:
    validate_period(tempo, year, month)

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError(path)

    source = identify_source(source_url)

    existing = database.get_list(tempo, year, month)

    if existing is not None and existing["status"] == "imported" and not force:
        return {
            "skipped": True,
            "reason": "Lista jest już zaimportowana.",
        }

    list_id = database.register_list(
        tempo,
        year,
        month,
        source_url,
    )

    try:
        database.set_status(list_id, "importing")

        records = parse_source_file(
            path=path,
            tempo=tempo,
            source=source,
        )

        if source == "fide":
            imported = database.upsert_ratings(
                list_id,
                tempo,
                records,
            )
            historical = 0

        else:
            imported = database.insert_historical_ratings(
                list_id,
                records,
            )
            historical = imported

        if digest is None:
            digest = sha256_file(path)

        regulations_version = database.regulation_for(
            tempo,
            year,
            month,
        )

        database.update_list(
            list_id,
            local_path=str(path),
            sha256=digest,
        )

        database.mark_imported(
            list_id=list_id,
            regulations_version=regulations_version,
            imported_count=imported,
            records_count=len(records),
        )

        return {
            "skipped": False,
            "source": source,
            "tempo": tempo,
            "period": f"{year:04d}-{month:02d}",
            "records": len(records),
            "imported": imported,
            "historical": historical,
            "sha256": digest,
        }

    except Exception as exc:
        database.set_status(
            list_id,
            "failed",
            last_error=str(exc)[:60000],
        )
        raise


def import_xml(
    database: Database,
    tempo: str,
    year: int,
    month: int,
    xml_path: str | Path,
    source_url: str = "https://ratings.fide.com/",
    force: bool = False,
) -> dict[str, object]:
    return import_file(
        database=database,
        tempo=tempo,
        year=year,
        month=month,
        path=xml_path,
        source_url=source_url,
        force=force,
    )


def download_and_import(
    database: Database,
    tempo: str,
    year: int,
    month: int,
    url: str | None = None,
    force: bool = False,
) -> dict[str, object]:
    validate_period(tempo, year, month)

    if url is None:
        url = archive_url(tempo, year, month)

    existing = database.get_list(tempo, year, month)

    if existing is not None and existing["status"] == "imported" and not force:
        return {
            "skipped": True,
            "reason": "Lista jest już zaimportowana.",
        }

    list_id = database.register_list(
        tempo,
        year,
        month,
        url,
    )

    try:
        path, digest = download_and_prepare(
            url=url,
            tempo=tempo,
            year=year,
            month=month,
            download_dir=DOWNLOAD_DIR,
        )

        database.update_list(
            list_id,
            status="downloaded",
            local_path=str(path),
            sha256=digest,
            downloaded_at=datetime.now().isoformat(sep=" "),
            last_error=None,
        )

        return import_file(
            database=database,
            tempo=tempo,
            year=year,
            month=month,
            path=path,
            source_url=url,
            force=True,
            digest=digest,
        )

    except Exception as exc:
        database.set_status(
            list_id,
            "failed",
            last_error=str(exc)[:60000],
        )
        raise


def import_all_missing(
    database: Database,
    force: bool = False,
) -> dict[str, object]:
    missing = database.missing_lists()

    if force:
        from .archive import expected_lists

        missing = [
            {
                "tempo": tempo,
                "year": year,
                "month": month,
                "previous_status": "force",
            }
            for tempo, year, month in expected_lists()
        ]

    total = len(missing)
    successful = 0
    failed = 0
    skipped = 0

    errors: list[dict[str, object]] = []

    print(f"Liczba list do importu: {total}")

    for index, item in enumerate(missing, start=1):
        raw_tempo = item.get("tempo")

        if not isinstance(raw_tempo, str):
            raise ValueError(f"Nieprawidłowe tempo: {raw_tempo!r}")

        tempo = raw_tempo
        year = get_period_value(item, "year")
        month = get_period_value(item, "month")

        url = archive_url(tempo, year, month)
        source = archive_source(year, month)

        print(
            f"[{index}/{total}] "
            f"{tempo.upper()} {year}-{month:02d} "
            f"({source}, status: {item['previous_status']})"
        )

        try:
            result = download_and_import(
                database=database,
                tempo=tempo,
                year=year,
                month=month,
                url=url,
                force=True,
            )

            if result.get("skipped"):
                skipped += 1
                print("  Pominięto.")

            else:
                successful += 1

                print(
                    f"  Źródło: {result.get('source')}, "
                    f"rekordy: {result.get('records', 0)}, "
                    f"zapisane: {result.get('imported', 0)}."
                )

        except Exception as exc:
            failed += 1

            errors.append(
                {
                    "tempo": tempo,
                    "year": year,
                    "month": month,
                    "error": str(exc),
                }
            )

            print(f"  BŁĄD: {exc}")

    summary: dict[str, object] = {
        "total": total,
        "successful": successful,
        "failed": failed,
        "skipped": skipped,
        "errors": errors,
    }

    print("\n========== PODSUMOWANIE ==========")
    print(f"Listy do importu: {total}")
    print(f"Zaimportowane:    {successful}")
    print(f"Pominięte:        {skipped}")
    print(f"Błędy:            {failed}")

    return summary
