import argparse
from datetime import date

import mysql.connector
from dateutil.relativedelta import relativedelta

from ..settings import SETTINGS
from .config import DB_PATH
from .database import Database

TEMP_TABLE = "tmp_fide_rating_history"
CREATE_TEMP_TABLE = f"""
CREATE TEMPORARY TABLE  IF NOT EXISTS {TEMP_TABLE} (
    fideid INTEGER PRIMARY KEY,

    current_std INTEGER,
    current_rapid INTEGER,
    current_blitz INTEGER,

    previous_std INTEGER,
    previous_rapid INTEGER,
    previous_blitz INTEGER,

    previous2_std INTEGER,
    previous2_rapid INTEGER,
    previous2_blitz INTEGER
)
"""

INCORRECT_ELO_TEMPLATE = """
UPDATE {table}_games AS g
JOIN {table}_players AS p
    ON g.{color}ID = p.id
JOIN (
    SELECT
        fp.name,

        MAX(
            COALESCE(
                tmp.current_std,
                tmp.current_blitz,
                tmp.current_rapid
            )
        ) AS current_max,

        MIN(
            LEAST(
                COALESCE(tmp.current_std, 2147483647),
                COALESCE(tmp.current_rapid, 2147483647),
                COALESCE(tmp.current_blitz, 2147483647),

                COALESCE(tmp.previous_std, 2147483647),
                COALESCE(tmp.previous_rapid, 2147483647),
                COALESCE(tmp.previous_blitz, 2147483647),

                COALESCE(tmp.previous2_std, 2147483647),
                COALESCE(tmp.previous2_rapid, 2147483647),
                COALESCE(tmp.previous2_blitz, 2147483647)
            )
        ) AS rating_min,

        MAX(
            GREATEST(
                COALESCE(tmp.current_std, 0),
                COALESCE(tmp.current_rapid, 0),
                COALESCE(tmp.current_blitz, 0),

                COALESCE(tmp.previous_std, 0),
                COALESCE(tmp.previous_rapid, 0),
                COALESCE(tmp.previous_blitz, 0),

                COALESCE(tmp.previous2_std, 0),
                COALESCE(tmp.previous2_rapid, 0),
                COALESCE(tmp.previous2_blitz, 0)
            )
        ) AS rating_max

    FROM fide_players AS fp
    JOIN {tmp_table} AS tmp
        ON tmp.fideid = fp.fideid
    GROUP BY fp.name
) AS ratings
    ON ratings.name = p.fullname
SET
    g.{color}Elo = ratings.current_max
WHERE
    g.Year = %s
    AND g.Month = %s
    AND ratings.current_max IS NOT NULL
    AND ratings.rating_min <= ratings.rating_max
    AND (
        g.{color}Elo IS NULL
        OR g.{color}Elo NOT BETWEEN ratings.rating_min AND ratings.rating_max
    )
"""

REMOVE_INCORRECT_POLAND_WHITE = INCORRECT_ELO_TEMPLATE.format(
    color="White", tmp_table=TEMP_TABLE, table="poland"
)
REMOVE_INCORRECT_POLAND_BLACK = INCORRECT_ELO_TEMPLATE.format(
    color="Black", tmp_table=TEMP_TABLE, table="poland"
)
REMOVE_INCORRECT_ALL_WHITE = INCORRECT_ELO_TEMPLATE.format(
    color="White", tmp_table=TEMP_TABLE, table="all"
)
REMOVE_INCORRECT_ALL_BLACK = INCORRECT_ELO_TEMPLATE.format(
    color="Black", tmp_table=TEMP_TABLE, table="all"
)


def build_rating_history(database: Database) -> dict[str, int]:
    sqlite_conn = database.connect()
    mysql_conn = mysql.connector.connect(**SETTINGS["mysql"])

    sqlite_curs = sqlite_conn.cursor()
    mysql_curs = mysql_conn.cursor()
    all_updated = 0
    poland_updated = 0

    try:
        mysql_curs.execute(CREATE_TEMP_TABLE)
        mysql_curs.execute(f"DELETE FROM {TEMP_TABLE}")

        periods = sqlite_curs.execute("""
            SELECT DISTINCT rating_year, rating_month
            FROM fide_ratings
            ORDER BY rating_year ASC, rating_month ASC
        """).fetchall()
        rating_dates = [
            date(int(row["rating_year"]), int(row["rating_month"]), 1)
            for row in periods
        ]

        for i, start_date in enumerate(rating_dates):
            next_date = (
                rating_dates[i + 1]
                if i + 1 < len(rating_dates)
                else date.today().replace(day=1) + relativedelta(months=+1)
            )

            print(f"{start_date} <= game_date < {next_date}")

            mysql_curs.execute(f"""
                UPDATE {TEMP_TABLE}
                SET
                    previous2_std = previous_std,
                    previous2_rapid = previous_rapid,
                    previous2_blitz = previous_blitz,

                    previous_std = current_std,
                    previous_rapid = current_rapid,
                    previous_blitz = current_blitz,

                    current_std = NULL,
                    current_rapid = NULL,
                    current_blitz = NULL
            """)

            sqlite_curs.execute(
                """
                SELECT
                    fide_id,
                    standard_rating,
                    rapid_rating,
                    blitz_rating
                FROM fide_ratings
                WHERE rating_year = ?
                  AND rating_month = ?
            """,
                (start_date.year, start_date.month),
            )

            period_data = sqlite_curs.fetchall()

            if period_data:
                mysql_curs.executemany(
                    f"""
                    INSERT INTO {TEMP_TABLE} (
                        fideid,
                        current_std,
                        current_rapid,
                        current_blitz
                    )
                    VALUES (%s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        current_std = VALUES(current_std),
                        current_rapid = VALUES(current_rapid),
                        current_blitz = VALUES(current_blitz)
                """,
                    [
                        (
                            row["fide_id"],
                            row["standard_rating"],
                            row["rapid_rating"],
                            row["blitz_rating"],
                        )
                        for row in period_data
                    ],
                )

                current_date = start_date
                while current_date < next_date:
                    mysql_curs.execute(
                        REMOVE_INCORRECT_POLAND_WHITE,
                        (current_date.year, current_date.month),
                    )
                    poland_updated += mysql_curs.rowcount
                    mysql_curs.execute(
                        REMOVE_INCORRECT_POLAND_BLACK,
                        (current_date.year, current_date.month),
                    )
                    poland_updated += mysql_curs.rowcount

                    mysql_curs.execute(
                        REMOVE_INCORRECT_ALL_WHITE,
                        (current_date.year, current_date.month),
                    )
                    all_updated += mysql_curs.rowcount
                    mysql_curs.execute(
                        REMOVE_INCORRECT_ALL_BLACK,
                        (current_date.year, current_date.month),
                    )
                    all_updated += mysql_curs.rowcount

                    current_date += relativedelta(months=+1)

                mysql_conn.commit()

        mysql_curs.execute(f"SELECT COUNT(*) FROM {TEMP_TABLE}")
        count_row = mysql_curs.fetchone()
        if not count_row or len(count_row) != 1:
            raise Exception("Incorrect count length")

        player_count = count_row[0]
        if not isinstance(player_count, int):
            raise Exception("Incorrect count type")

        mysql_curs.execute(f"DROP TEMPORARY TABLE IF EXISTS {TEMP_TABLE}")
        mysql_conn.commit()

        return {
            "periods_processed": len(periods),
            "players": player_count,
            "all_updated": all_updated,
            "poland_updated": poland_updated,
        }

    except Exception:
        mysql_conn.rollback()
        raise

    finally:
        sqlite_curs.close()
        mysql_curs.close()
        sqlite_conn.close()
        mysql_conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Buduje trzyokresową historię rankingów FIDE."
    )
    parser.add_argument(
        "--database",
        default=str(DB_PATH),
        help="Ścieżka do bazy SQLite (domyślnie DB_PATH z konfiguracji).",
    )
    args = parser.parse_args()

    database = Database(args.database)
    summary = build_rating_history(database)

    print("\n========== HISTORIA RANKINGÓW ==========")
    print(f"Przetworzone okresy: {summary['periods_processed']}")
    print(f"Liczba zawodników:   {summary['players']}")
    print(f"Zaktualiowanych all:   {summary['all_updated']}")
    print(f"Zaktualiowanych poland:   {summary['poland_updated']}")
    print(
        f"\nTabela {TEMP_TABLE} jest tabelą TEMP MySQL "
        "i znika po zamknięciu połączenia."
    )


if __name__ == "__main__":
    main()
