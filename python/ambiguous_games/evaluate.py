from __future__ import annotations

import argparse
import contextlib
import multiprocessing as mp
import queue
import sqlite3
import threading
import time
from pathlib import Path

import chess
import chess.engine

# ---------------------------------------------------------------------
# Domyślne ustawienia
# ---------------------------------------------------------------------

DEFAULT_PROCESSES = 3
DEFAULT_THREADS_PER_PROCESS = 2
DEFAULT_HASH_MB = 512

DEFAULT_BATCH_SIZE = 1000
DEFAULT_TASK_QUEUE_SIZE = 2000
DEFAULT_RESULT_QUEUE_SIZE = 2000
DEFAULT_COMMIT_EVERY = 500


# ---------------------------------------------------------------------
# FEN
# ---------------------------------------------------------------------


def normalize_fen(fen: str) -> str:
    fields = fen.strip().split()

    if len(fields) < 4:
        raise ValueError(f"Nieprawidłowy FEN: {fen!r}")

    return " ".join(fields[:4])


def fen_for_stockfish(fen: str) -> str:
    normalized = normalize_fen(fen)

    if len(normalized.split()) == 4:
        normalized += " 0 1"

    return normalized


# ---------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------


def ensure_schema(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(positions)")}

    if "evaluation" not in columns:
        conn.execute("ALTER TABLE positions ADD COLUMN evaluation INTEGER DEFAULT NULL")

    if "mate_in" not in columns:
        conn.execute("ALTER TABLE positions ADD COLUMN mate_in INTEGER DEFAULT NULL")

    conn.commit()


def count_positions(
    conn: sqlite3.Connection,
) -> tuple[int, int, int, int]:
    total = int(conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0])

    with_fen = int(
        conn.execute(
            """
        SELECT COUNT(*)
        FROM positions
        WHERE fen IS NOT NULL AND fen <> ''
        """
        ).fetchone()[0]
    )

    rated = int(
        conn.execute(
            """
        SELECT COUNT(*)
        FROM positions
        WHERE evaluation IS NOT NULL OR mate_in IS NOT NULL
        """
        ).fetchone()[0]
    )

    unrated = int(
        conn.execute(
            """
        SELECT COUNT(*)
        FROM positions
        WHERE evaluation IS NULL
          AND mate_in IS NULL
          AND fen IS NOT NULL
          AND fen <> ''
        """
        ).fetchone()[0]
    )

    return total, with_fen, rated, unrated


def count_candidates(conn: sqlite3.Connection) -> int:
    result = conn.execute(
        """
        SELECT COUNT(*)
        FROM positions
        WHERE evaluation IS NULL
          AND mate_in IS NULL
          AND fen IS NOT NULL
          AND fen <> ''
        """
    ).fetchone()

    return int(result[0])


# ---------------------------------------------------------------------
# Formatowanie
# ---------------------------------------------------------------------


def format_number(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def format_time(seconds: float) -> str:
    seconds = max(0, int(seconds))

    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)

    if days:
        return f"{days}d {hours}h {minutes}m"

    if hours:
        return f"{hours}h {minutes}m {seconds}s"

    if minutes:
        return f"{minutes}m {seconds}s"

    return f"{seconds}s"


# ---------------------------------------------------------------------
# Proces Stockfish
# ---------------------------------------------------------------------


def stockfish_worker(
    worker_id: int,
    task_queue: mp.Queue[tuple[int, str] | None],
    result_queue: mp.Queue[tuple[str, int, int | None, int | None, str | None]],
    stockfish_path: str,
    time_limit: float,
    threads: int,
    hash_mb: int,
) -> None:
    """
    Jeden proces = jeden niezależny Stockfish.

    Każdy proces posiada własną tablicę Hash.
    """

    engine = None

    try:
        engine = chess.engine.SimpleEngine.popen_uci(stockfish_path)

        engine.configure(
            {
                "Threads": threads,
                "Hash": hash_mb,
            }
        )

        print(
            f"[Worker {worker_id}] Uruchomiono Stockfish "
            f"(Threads={threads}, Hash={hash_mb} MB)",
            flush=True,
        )

        while True:
            task = task_queue.get()

            if task is None:
                break

            position_id, fen = task

            try:
                board = chess.Board(fen_for_stockfish(fen))

                info = engine.analyse(
                    board,
                    chess.engine.Limit(time=time_limit),
                )

                score = info["score"].pov(chess.WHITE)

                if score.is_mate():
                    cp = None
                    mate = score.mate()
                else:
                    cp = score.score()

                    if cp is None:
                        raise RuntimeError("Stockfish nie zwrócił oceny")

                    mate = None

                result_queue.put(("result", position_id, cp, mate, None))

            except ValueError as exc:
                result_queue.put(("result", position_id, None, None, str(exc)))

            except Exception as exc:
                result_queue.put(("fatal", position_id, None, None, repr(exc)))
                break

    except Exception as exc:
        result_queue.put(("worker_error", worker_id, None, None, repr(exc)))

    finally:
        if engine is not None:
            with contextlib.suppress(Exception):
                engine.quit()

        result_queue.put(("done", worker_id, None, None, None))

        print(
            f"[Worker {worker_id}] Zakończono",
            flush=True,
        )


# ---------------------------------------------------------------------
# Czytnik SQLite
# ---------------------------------------------------------------------


def database_reader(
    database: str,
    task_queue: mp.Queue[tuple[int, str] | None],
    stop_event: threading.Event,
    batch_size: int,
    max_positions: int,
    worker_count: int,
) -> None:
    """
    Osobny wątek pobierający pozycje z SQLite
    i przekazujący je do kolejki zadań.
    """

    conn = sqlite3.connect(
        database,
        timeout=120,
    )

    last_id = 0
    sent = 0

    try:
        while not stop_event.is_set():
            batch = conn.execute(
                """
                SELECT position_id, fen
                FROM positions
                WHERE position_id > ?
                  AND evaluation IS NULL
                  AND mate_in IS NULL
                  AND fen IS NOT NULL
                  AND fen <> ''
                ORDER BY position_id
                LIMIT ?
                """,
                (last_id, batch_size),
            ).fetchall()

            if not batch:
                break

            for position_id, fen in batch:
                if stop_event.is_set():
                    break

                if max_positions and sent >= max_positions:
                    break

                while not stop_event.is_set():
                    try:
                        task_queue.put(
                            (position_id, fen),
                            timeout=1,
                        )
                        sent += 1
                        last_id = position_id
                        break

                    except queue.Full:
                        continue

            if max_positions and sent >= max_positions:
                break

    finally:
        conn.close()

        # Każdy proces otrzymuje sygnał zakończenia.
        for _ in range(worker_count):
            while True:
                try:
                    task_queue.put(None, timeout=1)
                    break
                except queue.Full:
                    continue

        print(
            f"[Reader] Przekazano {format_number(sent)} pozycji",
            flush=True,
        )


# ---------------------------------------------------------------------
# Zapisujący wątek SQLite
# ---------------------------------------------------------------------


def database_writer(
    database: str,
    result_queue: mp.Queue[tuple[str, int, int | None, int | None, str | None]],
    worker_count: int,
    commit_every: int,
    stats: dict[str, int],
    stats_lock: threading.Lock,
    started: float,
    total: int,
    worker_processes: list[mp.Process],
    writer_errors: list[str],
) -> None:
    """
    Tylko ten wątek zapisuje wyniki do SQLite.
    """

    conn = sqlite3.connect(
        database,
        timeout=120,
    )

    conn.execute("PRAGMA busy_timeout=120000")
    conn.execute("PRAGMA synchronous=NORMAL")

    update_sql = """
        UPDATE positions
        SET evaluation = ?,
            mate_in = ?
        WHERE position_id = ?
          AND evaluation IS NULL
          AND mate_in IS NULL
    """

    updates: list[tuple[int | None, int | None, int]] = []
    completed_workers: set[int] = set()
    last_report = time.monotonic()
    fatal_errors = []

    def commit_updates() -> None:
        if not updates:
            return

        before = conn.total_changes

        conn.executemany(
            update_sql,
            updates,
        )

        conn.commit()

        changed = conn.total_changes - before

        with stats_lock:
            stats["updated"] += changed

        updates.clear()

    try:
        while len(completed_workers) < worker_count:
            try:
                message = result_queue.get(timeout=2)

            except queue.Empty:
                # Kontrola, czy któryś proces nie zakończył się
                # nieoczekiwanie bez wysłania komunikatu done.
                for process in worker_processes:
                    if (
                        process.exitcode is not None
                        and process.pid not in completed_workers
                    ):
                        # Nie oznaczamy procesu jako zakończonego,
                        # dopóki nie sprawdzimy jego komunikatów.
                        pass

                continue

            kind, position_id, cp, mate, error = message

            if kind == "done":
                completed_workers.add(position_id)
                continue

            if kind == "worker_error":
                fatal_errors.append(f"Worker {position_id}: {error}")
                continue

            if kind == "fatal":
                fatal_errors.append(f"Stockfish, position_id={position_id}: {error}")

            if kind in ("result", "fatal"):
                with stats_lock:
                    stats["processed"] += 1

                    if error is not None:
                        stats["fen_errors"] += 1

                if error is None and kind == "result":
                    updates.append((cp, mate, position_id))

                if len(updates) >= commit_every:
                    commit_updates()

            now = time.monotonic()

            if now - last_report >= 5:
                with stats_lock:
                    processed = stats["processed"]
                    updated = stats["updated"]
                    errors = stats["fen_errors"]

                elapsed = now - started
                rate = processed / elapsed if elapsed else 0
                remaining = max(total - processed, 0)
                eta = remaining / rate if rate else 0

                print(
                    f"\rStockfish: {format_number(processed)}"
                    f" | Zapisano: {format_number(updated)}"
                    f" | Błędy FEN: {format_number(errors)}"
                    f" | Tempo: {rate:.2f}/s"
                    f" | Czas: {format_time(elapsed)}"
                    f" | Pozostało: {format_time(eta)}",
                    end="",
                    flush=True,
                )

                last_report = now

        commit_updates()

    except Exception as exc:
        writer_errors.append(repr(exc))

    finally:
        try:
            commit_updates()
        except Exception as exc:
            writer_errors.append(repr(exc))

        conn.close()

    if fatal_errors:
        writer_errors.extend(fatal_errors)


# ---------------------------------------------------------------------
# Główna analiza wieloprocesowa
# ---------------------------------------------------------------------


def run_stockfish(
    database: Path,
    stockfish_path: str,
    time_limit: float,
    processes: int,
    threads_per_process: int,
    hash_mb: int,
    batch_size: int,
    task_queue_size: int,
    result_queue_size: int,
    commit_every: int,
    max_positions: int,
) -> dict[str, int]:
    count_conn = sqlite3.connect(str(database))

    total = count_candidates(count_conn)
    count_conn.close()

    if max_positions:
        total = min(total, max_positions)

    stats = {
        "processed": 0,
        "updated": 0,
        "fen_errors": 0,
    }

    stats_lock = threading.Lock()
    writer_errors: list[str] = []

    print()
    print("=" * 70)
    print("STOCKFISH — ANALIZA WIELOPROCESOWA")
    print("=" * 70)

    print(f"Pozycje oczekujące:       {format_number(total)}")
    print(f"Procesy Stockfish:        {processes}")
    print(f"Wątki na proces:          {threads_per_process}")
    print(f"Łączne wątki silnika:     {processes * threads_per_process}")
    print(f"Hash na proces:           {hash_mb} MB")
    print(f"Łączny Hash:              {format_number(processes * hash_mb)} MB")
    print(f"Limit czasu:              {time_limit:.3f} s")
    print(f"Kolejka zadań:            {task_queue_size}")
    print(f"Kolejka wyników:          {result_queue_size}")
    print(f"Zapis co:                 {commit_every}")
    print()

    if total == 0:
        print("Brak pozycji do analizy.")
        return stats

    ctx = mp.get_context("spawn")

    task_queue = ctx.Queue(maxsize=task_queue_size)

    result_queue = ctx.Queue(maxsize=result_queue_size)

    stop_event = threading.Event()

    worker_processes = []

    for worker_id in range(processes):
        process = ctx.Process(
            target=stockfish_worker,
            args=(
                worker_id,
                task_queue,
                result_queue,
                stockfish_path,
                time_limit,
                threads_per_process,
                hash_mb,
            ),
            name=f"Stockfish-{worker_id}",
        )

        process.start()
        worker_processes.append(process)

    started = time.monotonic()

    writer_thread = threading.Thread(
        target=database_writer,
        args=(
            str(database),
            result_queue,
            processes,
            commit_every,
            stats,
            stats_lock,
            started,
            total,
            worker_processes,
            writer_errors,
        ),
        name="SQLite-Writer",
        daemon=True,
    )

    reader_thread = threading.Thread(
        target=database_reader,
        args=(
            str(database),
            task_queue,
            stop_event,
            batch_size,
            max_positions,
            processes,
        ),
        name="SQLite-Reader",
        daemon=True,
    )

    writer_thread.start()
    reader_thread.start()

    interrupted = False

    try:
        reader_thread.join()

        for process in worker_processes:
            process.join()

        writer_thread.join()

    except KeyboardInterrupt:
        interrupted = True

        print("\n\nPrzerwano. Zatrzymuję pobieranie nowych pozycji...")

        stop_event.set()

        reader_thread.join()

        for process in worker_processes:
            process.join()

        writer_thread.join()

    finally:
        for q in (task_queue, result_queue):
            try:
                q.close()
                q.join_thread()
            except Exception:
                pass

    elapsed = time.monotonic() - started

    print()
    print()
    print("=" * 70)
    print("WYNIK ANALIZY")
    print("=" * 70)

    print(f"Przetworzone: {format_number(stats['processed'])}")
    print(f"Zapisane:     {format_number(stats['updated'])}")
    print(f"Błędy FEN:    {format_number(stats['fen_errors'])}")

    print(f"Czas:         {format_time(elapsed)}")

    if elapsed:
        print(f"Tempo:        {stats['processed'] / elapsed:.2f} pozycji/s")

    if interrupted:
        print("Analiza przerwana przez użytkownika.")

    if writer_errors:
        print("\nBłędy:")
        for error in writer_errors:
            print(error)

    if writer_errors:
        raise RuntimeError("Wystąpiły błędy w procesach lub wątku zapisującym.")

    return stats


# ---------------------------------------------------------------------
# Raport
# ---------------------------------------------------------------------


def print_final_report(
    database: Path,
    stats: dict[str, int],
) -> None:
    conn = sqlite3.connect(str(database))

    total, with_fen, rated, unrated = count_positions(conn)

    conn.close()

    print()
    print("=" * 70)
    print("RAPORT BAZY")
    print("=" * 70)

    print(f"Pozycje ogółem:          {format_number(total)}")
    print(f"Pozycje z FEN:           {format_number(with_fen)}")
    print(f"Pozycje ocenione:        {format_number(rated)}")
    print(f"Pozycje bez oceny:       {format_number(unrated)}")

    if with_fen:
        print(f"Pokrycie ocenami:        {rated * 100 / with_fen:.2f}%")

    print(f"Przetworzone w tej sesji: {format_number(stats['processed'])}")
    print(f"Zapisane w tej sesji:     {format_number(stats['updated'])}")
    print(f"Błędy FEN w tej sesji:    {format_number(stats['fen_errors'])}")


# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Wieloprocesowa analiza pozycji Stockfishem."
    )

    parser.add_argument(
        "database",
        type=Path,
        help="Plik SQLite",
    )

    parser.add_argument(
        "--stockfish",
        default="stockfish",
    )

    parser.add_argument(
        "--time",
        type=float,
        default=0.1,
    )

    parser.add_argument(
        "--processes",
        type=int,
        default=DEFAULT_PROCESSES,
        help="Liczba niezależnych procesów Stockfish",
    )

    parser.add_argument(
        "--threads-per-process",
        type=int,
        default=DEFAULT_THREADS_PER_PROCESS,
        help="Liczba wątków Stockfisha w każdym procesie",
    )

    parser.add_argument(
        "--hash",
        type=int,
        default=DEFAULT_HASH_MB,
        help="Hash w MB na jeden proces",
    )

    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
    )

    parser.add_argument(
        "--task-queue-size",
        type=int,
        default=DEFAULT_TASK_QUEUE_SIZE,
    )

    parser.add_argument(
        "--result-queue-size",
        type=int,
        default=DEFAULT_RESULT_QUEUE_SIZE,
    )

    parser.add_argument(
        "--commit-every",
        type=int,
        default=DEFAULT_COMMIT_EVERY,
    )

    parser.add_argument(
        "--limit-stockfish",
        type=int,
        default=0,
    )

    parser.add_argument(
        "--skip-stockfish",
        action="store_true",
    )

    args = parser.parse_args()

    database = args.database.resolve()

    if not database.exists():
        raise SystemExit(f"Nie znaleziono bazy: {database}")

    if args.time <= 0:
        raise SystemExit("--time musi być dodatnie")

    if args.processes <= 0:
        raise SystemExit("--processes musi być dodatnie")

    if args.threads_per_process <= 0:
        raise SystemExit("--threads-per-process musi być dodatnie")

    if args.hash <= 0:
        raise SystemExit("--hash musi być dodatni")

    if args.limit_stockfish < 0:
        raise SystemExit("--limit-stockfish nie może być ujemny")

    if (
        min(
            args.batch_size,
            args.task_queue_size,
            args.result_queue_size,
            args.commit_every,
        )
        <= 0
    ):
        raise SystemExit("Parametry kolejek i zapisu muszą być dodatnie")

    conn = sqlite3.connect(
        str(database),
        timeout=120,
    )

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=120000")
        conn.execute("PRAGMA cache_size=-262144")

        ensure_schema(conn)

        total, with_fen, rated, unrated = count_positions(conn)

        print()
        print("=" * 70)
        print("STAN BAZY")
        print("=" * 70)

        print(f"Pozycje ogółem:          {format_number(total)}")
        print(f"Pozycje z FEN:           {format_number(with_fen)}")
        print(f"Pozycje ocenione:        {format_number(rated)}")
        print(f"Pozycje bez oceny:       {format_number(unrated)}")

    finally:
        conn.close()

    if not args.skip_stockfish:
        stats = run_stockfish(
            database=database,
            stockfish_path=args.stockfish,
            time_limit=args.time,
            processes=args.processes,
            threads_per_process=args.threads_per_process,
            hash_mb=args.hash,
            batch_size=args.batch_size,
            task_queue_size=args.task_queue_size,
            result_queue_size=args.result_queue_size,
            commit_every=args.commit_every,
            max_positions=args.limit_stockfish,
        )
    else:
        stats = {
            "processed": 0,
            "updated": 0,
            "fen_errors": 0,
        }

    print_final_report(database, stats)


if __name__ == "__main__":
    main()
