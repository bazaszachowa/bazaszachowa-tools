from __future__ import annotations

import argparse
import io
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import duckdb
import orjson
import pyarrow as pa
import zstandard as zstd

# ------------------------------------------------------------
# Konfiguracja
# ------------------------------------------------------------

BATCH_SIZE = 50_000
SQLITE_BATCH_SIZE = 20_000

DUCKDB_MEMORY = "5GB"
DUCKDB_THREADS = 4
DUCKDB_MAX_TEMP = "70GB"


# ------------------------------------------------------------
# Pomocnicze
# ------------------------------------------------------------


def format_number(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def format_time(seconds: float) -> str:
    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)

    if hours:
        return f"{hours}h {minutes}m {seconds}s"

    if minutes:
        return f"{minutes}m {seconds}s"

    return f"{seconds}s"


def normalize_fen(fen: str) -> str | None:
    """
    Normalizacja do czterech pierwszych pól FEN.
    """
    if not fen:
        return None

    parts = fen.split()

    if len(parts) < 4:
        return None

    return " ".join(parts[:4])


def choose_evaluation(
    record: dict[str, Any],
) -> tuple[int | None, int | None, int, int] | None:
    """
    Wybiera:
      1. największy depth,
      2. następnie największe knodes,
      3. przy remisie pierwszy wpis.

    Zwraca (cp, mate, depth, knodes).
    """

    evals = record.get("evals")

    if not isinstance(evals, list) or not evals:
        return None

    best = None
    best_key = None

    for index, item in enumerate(evals):
        if not isinstance(item, dict):
            continue

        pvs = item.get("pvs")

        if not isinstance(pvs, list) or not pvs:
            continue

        pv = pvs[0]

        if not isinstance(pv, dict):
            continue

        cp = pv.get("cp")
        mate = pv.get("mate")

        if cp is None and mate is None:
            continue

        try:
            depth = int(item.get("depth") or -1)
            knodes = int(item.get("knodes") or -1)

            if cp is not None:
                cp = int(cp)

            if mate is not None:
                mate = int(mate)

        except (TypeError, ValueError):
            continue

        key = (depth, knodes, -index)

        if best_key is None or key > best_key:
            best_key = key
            best = (cp, mate, depth, knodes)

    return best


def sql_string(value: str) -> str:
    """
    Bezpieczne umieszczenie ścieżki w SQL jako literału.
    """
    return "'" + value.replace("'", "''") + "'"


def table_exists(
    con: duckdb.DuckDBPyConnection,
    table_name: str,
) -> bool:
    result = con.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.tables
        WHERE table_name = ?
        """,
        [table_name],
    ).fetchone()

    if result is None or len(result) != 1:
        raise RuntimeError(f"Nie można sprawdzić istnienia tabeli {table_name}.")

    return bool(result[0])


# ------------------------------------------------------------
# Inicjalizacja DuckDB
# ------------------------------------------------------------


def open_duckdb(
    work_db: Path,
    temp_dir: Path,
) -> duckdb.DuckDBPyConnection:
    temp_dir.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(str(work_db))

    con.execute(f"SET memory_limit = '{DUCKDB_MEMORY}'")
    con.execute(f"SET threads = {DUCKDB_THREADS}")
    con.execute("SET temp_directory = " + sql_string(str(temp_dir.resolve())))
    con.execute(f"SET max_temp_directory_size = '{DUCKDB_MAX_TEMP}'")

    con.execute("INSTALL sqlite")
    con.execute("LOAD sqlite")

    con.execute("""
        CREATE TABLE IF NOT EXISTS import_meta (
            name VARCHAR PRIMARY KEY,
            value VARCHAR
        )
    """)

    return con


# ------------------------------------------------------------
# Etap A: import JSONL -> DuckDB
# ------------------------------------------------------------


def import_json_dump(
    con: duckdb.DuckDBPyConnection,
    dump_path: Path,
    limit_records: int | None,
) -> None:
    if table_exists(con, "eval_raw"):
        state = con.execute("""
            SELECT value
            FROM import_meta
            WHERE name = 'import_complete'
        """).fetchone()

        if state and state[0] == "1":
            print("Dane JSON są już zaimportowane do DuckDB.")
            return

        raise RuntimeError(
            "W DuckDB istnieje niekompletny import.\n"
            "Usuń plik roboczy DuckDB i katalog tymczasowy,\n"
            "a następnie rozpocznij import ponownie."
        )

    con.execute("""
        CREATE TABLE eval_raw (
            seq BIGINT,
            fen VARCHAR,
            cp INTEGER,
            mate INTEGER,
            depth INTEGER,
            knodes BIGINT
        )
    """)

    con.execute("""
        INSERT OR REPLACE INTO import_meta
        VALUES ('import_complete', '0')
    """)

    print()
    print("=" * 65)
    print("ETAP A: IMPORT DUMP LICHESS DO DUCKDB")
    print("=" * 65)
    print(f"Plik: {dump_path}")
    print(f"Partia: {BATCH_SIZE:,} rekordów")
    print(f"Limit rekordów: {limit_records or 'brak'}")

    start = time.monotonic()

    seq = 0
    accepted = 0
    skipped = 0

    fens: list[str] = []
    cps: list[int | None] = []
    mates: list[int | None] = []
    depths: list[int] = []
    knodes_list: list[int] = []
    seqs: list[int] = []

    last_report = start

    def flush_batch() -> None:
        nonlocal fens, cps, mates, depths, knodes_list, seqs

        if not fens:
            return

        arrow_table = pa.table(
            {
                "seq": pa.array(seqs, type=pa.int64()),
                "fen": pa.array(fens, type=pa.string()),
                "cp": pa.array(cps, type=pa.int32()),
                "mate": pa.array(mates, type=pa.int32()),
                "depth": pa.array(depths, type=pa.int32()),
                "knodes": pa.array(knodes_list, type=pa.int64()),
            }
        )

        con.register("incoming_batch", arrow_table)

        try:
            con.execute("""
                INSERT INTO eval_raw
                SELECT *
                FROM incoming_batch
            """)
        finally:
            con.unregister("incoming_batch")

        fens = []
        cps = []
        mates = []
        depths = []
        knodes_list = []
        seqs = []

    dctx = zstd.ZstdDecompressor()

    with dump_path.open("rb") as compressed, dctx.stream_reader(compressed) as reader:
        buffered = io.BufferedReader(reader)

        for line in buffered:
            if not line.strip():
                continue

            seq += 1

            if limit_records and seq > limit_records:
                break

            try:
                record = orjson.loads(line)

                if not isinstance(record, dict):
                    skipped += 1
                    continue

                fen = normalize_fen(record.get("fen", ""))

                if fen is None:
                    skipped += 1
                    continue

                evaluation = choose_evaluation(record)

                if evaluation is None:
                    skipped += 1
                    continue

                cp, mate, depth, knodes = evaluation

                fens.append(fen)
                cps.append(cp)
                mates.append(mate)
                depths.append(depth)
                knodes_list.append(knodes)
                seqs.append(seq)

                accepted += 1

                if len(fens) >= BATCH_SIZE:
                    flush_batch()

            except Exception as exc:
                skipped += 1

                if skipped <= 10:
                    print(
                        f"Ostrzeżenie: rekord {seq}: {exc}",
                        file=sys.stderr,
                    )

            now = time.monotonic()

            if now - last_report >= 10:
                elapsed = now - start
                speed = seq / elapsed if elapsed else 0

                print(
                    f"\rRekordy: {format_number(seq)}"
                    f" | Przyjęte: {format_number(accepted)}"
                    f" | Pominięte: {format_number(skipped)}"
                    f" | Tempo: {speed:,.0f}/s"
                    f" | Czas: {format_time(elapsed)}",
                    end="",
                    flush=True,
                )

                last_report = now

    flush_batch()

    elapsed = time.monotonic() - start

    con.execute(
        """
        INSERT OR REPLACE INTO import_meta
        VALUES ('import_complete', ?)
    """,
        ["1" if limit_records is None else "0"],
    )

    con.execute(
        """
        INSERT OR REPLACE INTO import_meta
        VALUES ('source_records', ?)
    """,
        [str(seq)],
    )

    con.execute(
        """
        INSERT OR REPLACE INTO import_meta
        VALUES ('accepted_records', ?)
    """,
        [str(accepted)],
    )

    con.execute("CHECKPOINT")

    print()
    print()
    print("Import JSON zakończony.")
    print(f"Rekordy odczytane: {format_number(seq)}")
    print(f"Rekordy przyjęte: {format_number(accepted)}")
    print(f"Rekordy pominięte: {format_number(skipped)}")
    print(f"Czas: {format_time(elapsed)}")

    if limit_records:
        print()
        print("UWAGA: wykonano import testowy z limitem rekordów.")
        print("Nie jest to pełny dump Lichess.")


# ------------------------------------------------------------
# Etap B1: wybór najlepszej oceny dla FEN
# ------------------------------------------------------------


def build_best_table(
    con: duckdb.DuckDBPyConnection,
) -> None:
    print()
    print("=" * 65)
    print("ETAP B1: AGREGACJA OCEN W DUCKDB")
    print("=" * 65)

    if not table_exists(con, "eval_raw"):
        raise RuntimeError("Brak tabeli eval_raw.")

    if not table_exists(con, "best_eval"):
        start = time.monotonic()

        con.execute("""
            CREATE TABLE best_eval AS
            SELECT
                fen,
                best.cp AS cp,
                best.mate AS mate
            FROM (
                SELECT
                    fen,
                    arg_max(
                        struct_pack(
                            cp := cp,
                            mate := mate
                        ),
                        struct_pack(
                            depth := depth,
                            knodes := knodes,
                            first_record := -seq
                        )
                    ) AS best
                FROM eval_raw
                GROUP BY fen
            )
        """)

        con.execute("CHECKPOINT")

        print(
            "Agregacja zakończona w:",
            format_time(time.monotonic() - start),
        )

    row = con.execute("""
        SELECT COUNT(*)
        FROM best_eval
    """).fetchone()

    if row is None or len(row) != 1:
        raise RuntimeError("Nie można policzyć unikalnych FEN w tabeli best_eval.")

    result = row[0]

    print("Unikalne FEN w dumpie:", format_number(result))


# ------------------------------------------------------------
# Etap B2: JOIN z SQLite
# ------------------------------------------------------------


def build_matched_table(
    con: duckdb.DuckDBPyConnection,
    sqlite_path: Path,
) -> None:
    print()
    print("=" * 65)
    print("ETAP B2: JOIN Z BAZĄ SQLITE")
    print("=" * 65)

    if table_exists(con, "matched"):
        row = con.execute("SELECT COUNT(*) FROM matched").fetchone()
        if row is None or len(row) != 1:
            raise RuntimeError("Nie można policzyć dopasowań w tabeli matched.")

        count = row[0]

        print("Tabela matched już istnieje.")
        print("Dopasowania:", format_number(count))
        return

    path = str(sqlite_path.resolve())

    print("Baza SQLite:", path)
    print("Odczyt tabeli positions i dopasowanie po FEN...")

    start = time.monotonic()

    con.execute(f"""
        CREATE TABLE matched AS
        SELECT
            p.position_id,
            b.cp,
            b.mate
        FROM sqlite_scan(
            {sql_string(path)},
            'positions'
        ) AS p
        INNER JOIN best_eval AS b
            ON p.fen = b.fen
        WHERE
            p.fen IS NOT NULL
            AND p.fen <> ''
            AND p.evaluation IS NULL
            AND p.mate_in IS NULL
    """)

    con.execute("CHECKPOINT")

    row = con.execute("SELECT COUNT(*) FROM matched").fetchone()
    if row is None or len(row) != 1:
        raise RuntimeError("Nie można policzyć dopasowań w tabeli matched.")

    count = row[0]

    print("Dopasowane pozycje:", format_number(count))
    print("Czas JOIN:", format_time(time.monotonic() - start))


# ------------------------------------------------------------
# Etap B3: zapis do SQLite
# ------------------------------------------------------------


def write_to_sqlite(
    con: duckdb.DuckDBPyConnection,
    sqlite_path: Path,
) -> None:
    print()
    print("=" * 65)
    print("ETAP B3: ZAPIS OCEN DO SQLITE")
    print("=" * 65)

    db = sqlite3.connect(str(sqlite_path), timeout=120)

    db.execute("PRAGMA busy_timeout = 120000")
    db.execute("PRAGMA synchronous = NORMAL")

    row = con.execute("SELECT COUNT(*) FROM matched").fetchone()
    if row is None or len(row) != 1:
        raise RuntimeError("Nie można policzyć dopasowań w tabeli matched.")

    total = row[0]

    cursor = con.execute("""
        SELECT position_id, cp, mate
        FROM matched
        ORDER BY position_id
    """)

    update_sql = """
        UPDATE positions
        SET evaluation = ?, mate_in = ?
        WHERE
            position_id = ?
            AND evaluation IS NULL
            AND mate_in IS NULL
    """
    updated = 0
    processed = 0
    start = time.monotonic()
    last_report = start

    try:
        while True:
            rows = cursor.fetchmany(SQLITE_BATCH_SIZE)

            if not rows:
                break

            updates = [(cp, mate, position_id) for position_id, cp, mate in rows]

            before = db.total_changes

            db.executemany(update_sql, updates)
            db.commit()

            updated += db.total_changes - before
            processed += len(rows)
            updated += db.total_changes - before

            now = time.monotonic()

            if now - last_report >= 5:
                elapsed = now - start
                speed = processed / elapsed if elapsed else 0
                remaining = max(total - processed, 0)

                eta = remaining / speed if speed else 0

                print(
                    f"\rPrzetworzone: {format_number(processed)}"
                    f" / {format_number(total)}"
                    f" | Tempo: {speed:,.0f}/s"
                    f" | Pozostało: {format_time(eta)}",
                    end="",
                    flush=True,
                )

                last_report = now

        db.commit()

    except KeyboardInterrupt:
        db.commit()
        print()
        print("Przerwano. Zatwierdzono dotychczasowe partie.")
        print("Możesz uruchomić skrypt ponownie.")
        raise

    finally:
        db.close()

    elapsed = time.monotonic() - start

    print()
    print("Zapis zakończony.")
    print("Przetworzone:", format_number(processed))
    print("Czas:", format_time(elapsed))


# ------------------------------------------------------------
# Main
# ------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import ocen Lichess przez DuckDB do SQLite."
    )

    parser.add_argument("database", type=Path)
    parser.add_argument("dump", type=Path)

    parser.add_argument(
        "--work-db",
        type=Path,
        default=Path("lichess_import.duckdb"),
    )

    parser.add_argument(
        "--temp-dir",
        type=Path,
        default=Path("lichess_duckdb_tmp"),
    )

    parser.add_argument(
        "--limit-records",
        type=int,
        default=None,
        help="Limit rekordów JSON do testów.",
    )

    parser.add_argument(
        "--process-existing",
        action="store_true",
        help="Przetwórz istniejącą tabelę eval_raw bez ponownego importu.",
    )

    args = parser.parse_args()

    database = args.database.resolve()
    dump = args.dump.resolve()
    work_db = args.work_db.resolve()
    temp_dir = args.temp_dir.resolve()

    if not database.exists():
        raise FileNotFoundError(database)

    if not dump.exists():
        raise FileNotFoundError(dump)

    if args.limit_records is None:
        print()
        print("UWAGA: pełny import 418 mln rekordów.")
        print("Sprawdź wolne miejsce na dysku przed rozpoczęciem.")

    con = open_duckdb(work_db, temp_dir)

    try:
        # A. JSON -> DuckDB
        if args.process_existing:
            if not table_exists(con, "eval_raw"):
                raise RuntimeError("Brak tabeli eval_raw w bazie DuckDB.")

            print("Używam istniejącej tabeli eval_raw.")
        else:
            import_json_dump(
                con,
                dump,
                args.limit_records,
            )

        # Testowy import nie może być pomylony z pełnym.
        state = con.execute("""
            SELECT value
            FROM import_meta
            WHERE name = 'import_complete'
        """).fetchone()

        if (not state or state[0] != "1") and not args.process_existing:
            print()
            print("Import nie jest pełny.")
            print("Kończę po etapie testowym.")
            return

        # B1. Najlepsza ocena dla każdego FEN
        build_best_table(con)

        # B2. JOIN z bazą docelową
        build_matched_table(con, database)

        # B3. Zapis do SQLite
        write_to_sqlite(con, database)

    finally:
        con.close()

    print()
    print("=" * 65)
    print("IMPORT ZAKOŃCZONY")
    print("=" * 65)


if __name__ == "__main__":
    main()
