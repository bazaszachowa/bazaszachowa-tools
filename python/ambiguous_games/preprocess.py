from __future__ import annotations

import argparse
import logging
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, TypedDict, cast

import mysql.connector
import pyarrow as pa
import pyarrow.parquet as pq
from mysql.connector.abstracts import MySQLCursorAbstract

from ..settings import SETTINGS
from .config import OUTPUT_DIR

SQLiteRow = tuple[
    int,
    int,
    int,
    int,
    int,
    int,
    str | None,
    int | None,
    int | None,
]


class Observation(TypedDict):
    game_id: int
    year: int
    white_id: int
    black_id: int
    result: int
    position_id: int
    fen: str | None
    evaluation: int | None
    mate_in: int | None
    side_to_move: str | None
    white_elo: int | None
    black_elo: int | None
    player_elo: int | None
    opponent_elo: int | None
    avg_elo: float | None
    elo_diff: int | None
    eval_for_player: int | None
    mate_for_player: int | None


class MySQLCursorProtocol(Protocol):
    def execute(
        self,
        operation: str,
        params: Sequence[int] | None = None,
    ) -> object: ...

    def fetchall(
        self,
    ) -> list[tuple[int, int | None, int | None]]: ...

    def close(self) -> None: ...


class MySQLConnectionProtocol(Protocol):
    def cursor(self) -> MySQLCursorProtocol: ...

    def close(self) -> None: ...


LOG = logging.getLogger("preprocess")

SQLITE_BATCH_SIZE = 20_000
PARQUET_ROW_GROUP_SIZE = 50_000


SCHEMA = pa.schema(
    [
        ("game_id", pa.int64()),
        ("year", pa.int16()),
        ("white_id", pa.int32()),
        ("black_id", pa.int32()),
        ("result", pa.int16()),
        ("position_id", pa.int64()),
        ("fen", pa.string()),
        ("evaluation", pa.int32()),
        ("mate_in", pa.int32()),
        ("side_to_move", pa.string()),
        ("white_elo", pa.int16()),
        ("black_elo", pa.int16()),
        ("player_elo", pa.int16()),
        ("opponent_elo", pa.int16()),
        ("avg_elo", pa.float32()),
        ("elo_diff", pa.int32()),
        ("eval_for_player", pa.int32()),
        ("mate_for_player", pa.int32()),
    ]
)


def fetch_ratings(
    mysql_cursor: MySQLCursorAbstract, game_ids: list[int], table: str
) -> dict[int, tuple[int | None, int | None]]:
    games_table = f"{table}_games"
    f"""
    Pobiera rankingi dla wskazanych ID partii.

    {games_table}.id odpowiada games.mysql_game_id.
    """

    if not game_ids:
        return {}

    placeholders = ",".join(["%s"] * len(game_ids))

    query = f"""
        SELECT id, WhiteElo, BlackElo
        FROM {games_table}
        WHERE id IN ({placeholders})
    """

    mysql_cursor.execute(query, game_ids)

    result = {}

    for game_id, white_elo, black_elo in mysql_cursor.fetchall():
        if (
            not isinstance(game_id, int)
            or (white_elo is not None and not isinstance(white_elo, int))
            or (black_elo is not None and not isinstance(black_elo, int))
        ):
            raise Exception("Incorrect game data")
        result[game_id] = (
            white_elo if white_elo is not None else None,
            black_elo if black_elo is not None else None,
        )

    return result


def side_to_move_from_fen(fen: str | None) -> str | None:
    if not fen:
        return None

    fields = fen.split()

    if len(fields) < 2:
        return None

    if fields[1] not in ("w", "b"):
        return None

    return fields[1]


def calculate_observation(
    row: SQLiteRow,
    ratings: dict[int, tuple[int | None, int | None]],
) -> Observation:
    (
        game_id,
        year,
        white_id,
        black_id,
        result,
        position_id,
        fen,
        evaluation,
        mate_in,
    ) = row

    white_elo, black_elo = ratings.get(
        int(game_id),
        (None, None),
    )

    side = side_to_move_from_fen(fen)

    player_elo = None
    opponent_elo = None
    eval_for_player = None
    mate_for_player = None

    if side == "w":
        player_elo = white_elo
        opponent_elo = black_elo

        if evaluation is not None:
            eval_for_player = int(evaluation)

        if mate_in is not None:
            mate_for_player = int(mate_in)

    elif side == "b":
        player_elo = black_elo
        opponent_elo = white_elo

        if evaluation is not None:
            eval_for_player = -int(evaluation)

        if mate_in is not None:
            mate_for_player = -int(mate_in)

    avg_elo = None
    elo_diff = None

    if white_elo is not None and black_elo is not None:
        avg_elo = (white_elo + black_elo) / 2.0
        elo_diff = white_elo - black_elo

    return {
        "game_id": int(game_id),
        "year": int(year),
        "white_id": int(white_id),
        "black_id": int(black_id),
        "result": int(result),
        "position_id": int(position_id),
        "fen": fen,
        "evaluation": (int(evaluation) if evaluation is not None else None),
        "mate_in": (int(mate_in) if mate_in is not None else None),
        "side_to_move": side,
        "white_elo": white_elo,
        "black_elo": black_elo,
        "player_elo": player_elo,
        "opponent_elo": opponent_elo,
        "avg_elo": avg_elo,
        "elo_diff": elo_diff,
        "eval_for_player": eval_for_player,
        "mate_for_player": mate_for_player,
    }


def export_observations(
    sqlite_path: Path,
    output_path: Path,
    games_table: str,
    batch_size: int = SQLITE_BATCH_SIZE,
) -> None:
    if not sqlite_path.exists():
        raise FileNotFoundError(sqlite_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_conn.execute("PRAGMA query_only = ON")

    mysql_conn = mysql.connector.connect(
        **SETTINGS["mysql"],
        connection_timeout=30,
        autocommit=True,
    )
    mysql_cursor: MySQLCursorAbstract = mysql_conn.cursor()

    query = """
        SELECT
            g.mysql_game_id,
            g.year,
            g.white_id,
            g.black_id,
            g.result,
            gp.position_id,
            p.fen,
            p.evaluation,
            p.mate_in
        FROM games AS g
        JOIN game_positions AS gp
            ON gp.game_id = g.mysql_game_id
        JOIN positions AS p
            ON p.position_id = gp.position_id
        ORDER BY g.mysql_game_id, gp.position_id
    """

    sqlite_cursor = sqlite_conn.execute(query)

    writer = None

    total_rows = 0
    missing_ratings = 0
    missing_fen_side = 0
    missing_evaluations = 0
    missing_mates = 0

    try:
        while True:
            batch = cast(
                list[SQLiteRow],
                sqlite_cursor.fetchmany(batch_size),
            )

            if not batch:
                break

            game_ids = sorted({int(row[0]) for row in batch})

            ratings = fetch_ratings(mysql_cursor, game_ids, games_table)

            observations: list[Observation] = []

            for row in batch:
                observation = calculate_observation(row, ratings)
                observations.append(observation)

                if observation["white_elo"] is None or observation["black_elo"] is None:
                    missing_ratings += 1

                if observation["side_to_move"] is None:
                    missing_fen_side += 1

                if observation["evaluation"] is None:
                    missing_evaluations += 1

                if observation["mate_in"] is None:
                    missing_mates += 1

            table = pa.Table.from_pylist(
                observations,
                schema=SCHEMA,
            )

            if writer is None:
                writer = pq.ParquetWriter(
                    output_path,
                    SCHEMA,
                    compression="zstd",
                )

            writer.write_table(
                table,
                row_group_size=PARQUET_ROW_GROUP_SIZE,
            )

            total_rows += len(observations)

            LOG.info(
                "Przetworzono %s obserwacji",
                f"{total_rows:,}",
            )

        if writer is None:
            LOG.warning("Brak obserwacji do zapisania.")
        else:
            writer.close()
            writer = None

    finally:
        if writer is not None:
            writer.close()

        sqlite_cursor.close()
        sqlite_conn.close()

        mysql_cursor.close()
        mysql_conn.close()

    LOG.info("Zakończono preprocessing.")
    LOG.info("Obserwacje: %s", f"{total_rows:,}")
    LOG.info("Brak pełnych rankingów: %s", f"{missing_ratings:,}")
    LOG.info("Nieprawidłowy lub brakujący FEN: %s", f"{missing_fen_side:,}")
    LOG.info("Brak evaluation: %s", f"{missing_evaluations:,}")
    LOG.info("Brak mate_in: %s", f"{missing_mates:,}")
    LOG.info("Plik: %s", output_path)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Eksport obserwacji szachowych do Parquet."
    )

    parser.add_argument("sqlite", type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_DIR / "position_observations.parquet",
    )
    parser.add_argument(
        "--table",
        default="all",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=SQLITE_BATCH_SIZE,
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    export_observations(
        args.sqlite,
        args.output,
        args.table,
        args.batch_size,
    )


if __name__ == "__main__":
    main()
