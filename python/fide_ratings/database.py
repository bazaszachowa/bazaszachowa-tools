from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from .archive import expected_lists
from .config import DB_PATH, TEMPOS

Record = dict[str, object]


DDL = [
    """
    CREATE TABLE IF NOT EXISTS fide_players (
        fide_id INTEGER PRIMARY KEY,
        name TEXT,
        federation TEXT,
        sex TEXT,
        birth_year INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fide_ratings (
        fide_id INTEGER NOT NULL,
        rating_year INTEGER NOT NULL,
        rating_month INTEGER NOT NULL
            CHECK(rating_month BETWEEN 1 AND 12),
        standard_rating INTEGER,
        standard_games INTEGER,
        rapid_rating INTEGER,
        rapid_games INTEGER,
        blitz_rating INTEGER,
        blitz_games INTEGER,
        PRIMARY KEY(fide_id, rating_year, rating_month),
        FOREIGN KEY(fide_id)
            REFERENCES fide_players(fide_id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fide_rating_lists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tempo TEXT NOT NULL
            CHECK(tempo IN ('standard', 'rapid', 'blitz')),
        rating_year INTEGER NOT NULL,
        rating_month INTEGER NOT NULL
            CHECK(rating_month BETWEEN 1 AND 12),
        source_url TEXT NOT NULL,
        local_path TEXT,
        sha256 TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN (
                'pending', 'downloaded', 'importing',
                'imported', 'failed'
            )),
        regulations_version TEXT,
        records_count INTEGER,
        imported_count INTEGER,
        downloaded_at TEXT,
        imported_at TEXT,
        last_error TEXT,
        UNIQUE(tempo, rating_year, rating_month)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fide_historical_ratings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_list_id INTEGER NOT NULL,
        source_row_number INTEGER NOT NULL,
        player_name TEXT NOT NULL,
        normalized_name TEXT NOT NULL,
        rating_year INTEGER NOT NULL,
        rating_month INTEGER NOT NULL
            CHECK(rating_month BETWEEN 1 AND 12),
        standard_rating INTEGER NOT NULL,
        UNIQUE(source_list_id, source_row_number),
        FOREIGN KEY(source_list_id)
            REFERENCES fide_rating_lists(id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fide_regulation_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tempo TEXT NOT NULL
            CHECK(tempo IN ('standard', 'rapid', 'blitz')),
        version_name TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        valid_to TEXT,
        source_url TEXT NOT NULL,
        notes TEXT,
        UNIQUE(tempo, valid_from)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fide_players_name
    ON fide_players(name)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fide_players_federation
    ON fide_players(federation)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fide_ratings_date
    ON fide_ratings(rating_year, rating_month)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fide_ratings_standard
    ON fide_ratings(standard_rating)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fide_rating_lists_status
    ON fide_rating_lists(status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_fide_regulations_dates
    ON fide_regulation_versions(tempo, valid_from, valid_to)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_historical_ratings_date
    ON fide_historical_ratings(rating_year, rating_month)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_historical_ratings_name
    ON fide_historical_ratings(normalized_name)
    """,
]


def db_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")

    if isinstance(value, date):
        return value.isoformat()

    return value


class Database:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=60)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 60000")
        return connection

    @contextmanager
    def transaction(
        self,
    ) -> Iterator[tuple[sqlite3.Connection, sqlite3.Cursor]]:
        connection = self.connect()

        try:
            connection.execute("BEGIN")
            cursor = connection.cursor()
            yield connection, cursor
            connection.commit()

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()

    def init_schema(self) -> None:
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")

            for statement in DDL:
                connection.execute(statement)

    def get_list(
        self,
        tempo: str,
        year: int,
        month: int,
    ) -> dict[str, object] | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM fide_rating_lists
                WHERE tempo = ?
                  AND rating_year = ?
                  AND rating_month = ?
                """,
                (tempo, year, month),
            ).fetchone()

        return dict(row) if row is not None else None

    def register_list(
        self,
        tempo: str,
        year: int,
        month: int,
        url: str,
    ) -> int:
        self._validate_period(tempo, year, month)

        with self.transaction() as (_, cursor):
            cursor.execute(
                """
                INSERT INTO fide_rating_lists (
                    tempo,
                    rating_year,
                    rating_month,
                    source_url,
                    status
                )
                VALUES (?, ?, ?, ?, 'pending')
                ON CONFLICT(tempo, rating_year, rating_month)
                DO UPDATE SET source_url = excluded.source_url
                """,
                (tempo, year, month, url),
            )

            row = cursor.execute(
                """
                SELECT id
                FROM fide_rating_lists
                WHERE tempo = ?
                  AND rating_year = ?
                  AND rating_month = ?
                """,
                (tempo, year, month),
            ).fetchone()

        if row is None:
            raise RuntimeError("Nie udało się zarejestrować listy.")

        return int(row["id"])

    def update_list(self, list_id: int, **values: object) -> None:
        allowed = {
            "local_path",
            "sha256",
            "status",
            "regulations_version",
            "records_count",
            "imported_count",
            "downloaded_at",
            "imported_at",
            "last_error",
        }

        fields = [
            (key, db_value(value)) for key, value in values.items() if key in allowed
        ]

        if not fields:
            return

        assignments = ", ".join(f"{key} = ?" for key, _ in fields)

        params = [value for _, value in fields]
        params.append(list_id)

        with self.transaction() as (_, cursor):
            cursor.execute(
                f"""
                UPDATE fide_rating_lists
                SET {assignments}
                WHERE id = ?
                """,
                params,
            )

    def set_status(
        self,
        list_id: int,
        status: str,
        last_error: str | None = None,
    ) -> None:
        self.update_list(
            list_id,
            status=status,
            last_error=last_error,
        )

    def mark_imported(
        self,
        list_id: int,
        regulations_version: str | None,
        imported_count: int,
        records_count: int,
    ) -> None:
        self.update_list(
            list_id,
            status="imported",
            regulations_version=regulations_version,
            imported_count=imported_count,
            records_count=records_count,
            imported_at=datetime.now().isoformat(sep=" "),
            last_error=None,
        )

    def upsert_ratings(
        self,
        list_id: int,
        tempo: str,
        records: list[Record],
    ) -> int:
        if tempo not in TEMPOS:
            raise ValueError(f"Nieznane tempo: {tempo}")

        rating_field = f"{tempo}_rating"
        games_field = f"{tempo}_games"

        imported = 0

        player_sql = """
            INSERT INTO fide_players (
                fide_id, name, federation, sex, birth_year
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(fide_id)
            DO UPDATE SET
                name = COALESCE(excluded.name, fide_players.name),
                federation = COALESCE(
                    excluded.federation, fide_players.federation
                ),
                sex = COALESCE(excluded.sex, fide_players.sex),
                birth_year = COALESCE(
                    excluded.birth_year, fide_players.birth_year
                )
        """

        rating_sql = f"""
            INSERT INTO fide_ratings (
                fide_id,
                rating_year,
                rating_month,
                {rating_field},
                {games_field}
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(fide_id, rating_year, rating_month)
            DO UPDATE SET
                {rating_field} = excluded.{rating_field},
                {games_field} = excluded.{games_field}
        """

        with self.transaction() as (_, cursor):
            list_row = cursor.execute(
                """
                SELECT rating_year, rating_month
                FROM fide_rating_lists
                WHERE id = ?
                """,
                (list_id,),
            ).fetchone()

            if list_row is None:
                raise ValueError(f"Nie znaleziono list_id={list_id}")

            year = int(list_row["rating_year"])
            month = int(list_row["rating_month"])

            for row in records:
                raw_id = row.get("fide_id")

                if not isinstance(raw_id, int) or raw_id <= 0:
                    continue

                cursor.execute(
                    player_sql,
                    (
                        raw_id,
                        row.get("name"),
                        row.get("federation"),
                        row.get("sex"),
                        row.get("birth_year"),
                    ),
                )

                cursor.execute(
                    rating_sql,
                    (
                        raw_id,
                        year,
                        month,
                        row.get(rating_field),
                        row.get(games_field),
                    ),
                )

                imported += 1

        return imported

    def insert_historical_ratings(
        self,
        list_id: int,
        records: list[Record],
    ) -> int:
        with self.transaction() as (_, cursor):
            list_row = cursor.execute(
                """
                SELECT rating_year, rating_month
                FROM fide_rating_lists
                WHERE id = ?
                """,
                (list_id,),
            ).fetchone()

            if list_row is None:
                raise ValueError(f"Nie znaleziono list_id={list_id}")

            year = int(list_row["rating_year"])
            month = int(list_row["rating_month"])

            cursor.execute(
                """
                DELETE FROM fide_historical_ratings
                WHERE source_list_id = ?
                """,
                (list_id,),
            )

            rows_to_insert: list[tuple[object, ...]] = []

            for index, row in enumerate(records, start=1):
                name = row.get("name")
                rating = row.get("standard_rating")

                if not isinstance(name, str) or not name.strip():
                    continue

                if not isinstance(rating, int) or rating <= 0:
                    continue

                normalized = " ".join(name.casefold().split())

                rows_to_insert.append(
                    (
                        list_id,
                        index,
                        name.strip(),
                        normalized,
                        year,
                        month,
                        rating,
                    )
                )

            cursor.executemany(
                """
                INSERT INTO fide_historical_ratings (
                    source_list_id,
                    source_row_number,
                    player_name,
                    normalized_name,
                    rating_year,
                    rating_month,
                    standard_rating
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )

        return len(rows_to_insert)

    def regulation_for(
        self,
        tempo: str,
        year: int,
        month: int,
    ) -> str | None:
        reference_date = f"{year:04d}-{month:02d}-01"

        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT version_name
                FROM fide_regulation_versions
                WHERE tempo = ?
                  AND valid_from <= ?
                  AND (valid_to IS NULL OR ? < valid_to)
                ORDER BY valid_from DESC
                LIMIT 1
                """,
                (tempo, reference_date, reference_date),
            ).fetchone()

        return str(row["version_name"]) if row else None

    def list_status(
        self,
        tempo: str | None = None,
    ) -> list[dict[str, object]]:
        sql = "SELECT * FROM fide_rating_lists"
        params: tuple[object, ...] = ()

        if tempo is not None:
            if tempo not in TEMPOS:
                raise ValueError(f"Nieznane tempo: {tempo}")

            sql += " WHERE tempo = ?"
            params = (tempo,)

        sql += """
            ORDER BY rating_year DESC, rating_month DESC, tempo
        """

        with self.connect() as connection:
            rows = connection.execute(sql, params).fetchall()

        return [dict(row) for row in rows]

    @staticmethod
    def _validate_period(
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

    def missing_lists(
        self,
        end: tuple[int, int] | None = None,
    ) -> list[dict[str, object]]:
        expected = expected_lists(end)

        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT tempo, rating_year, rating_month, status
                FROM fide_rating_lists
                """
            ).fetchall()

        existing = {
            (
                str(row["tempo"]),
                int(row["rating_year"]),
                int(row["rating_month"]),
            ): str(row["status"])
            for row in rows
        }

        missing: list[dict[str, object]] = []

        for tempo, year, month in expected:
            status = existing.get((tempo, year, month))

            if status != "imported":
                missing.append(
                    {
                        "tempo": tempo,
                        "year": year,
                        "month": month,
                        "previous_status": status,
                    }
                )

        return missing

    def count_imported_lists(self) -> int:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM fide_rating_lists
                WHERE status = 'imported'
                """
            ).fetchone()

        return int(row["count"])

    def count_rating_lists(self) -> int:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM fide_rating_lists"
            ).fetchone()

        return int(row["count"])
