import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import mysql.connector
import pandas as pd
from mysql.connector.abstracts import MySQLConnectionAbstract, MySQLCursorAbstract
from mysql.connector.pooling import PooledMySQLConnection

from ..settings import SETTINGS

THREADS = 6
CSV_PATH = "./rejestr_czlonkow.csv"
CSV_ENCODING = "ISO-8859-2"

thread_local = threading.local()
connections: list[
    tuple[PooledMySQLConnection | MySQLConnectionAbstract, MySQLCursorAbstract]
] = []
connections_lock = threading.Lock()


def normalize_csv_name(raw_name: str) -> str:
    raw_name = str(raw_name).strip()

    parts = raw_name.split()
    if len(parts) < 2:
        from unidecode import unidecode

        return unidecode(raw_name.title())

    lastname = parts[0].capitalize()
    firstname = " ".join(p.capitalize() for p in parts[1:])

    from unidecode import unidecode

    return unidecode(f"{lastname}, {firstname}")


def get_connection() -> tuple[
    PooledMySQLConnection | MySQLConnectionAbstract, MySQLCursorAbstract
]:
    if not hasattr(thread_local, "conn"):
        conn = mysql.connector.connect(**SETTINGS["mysql"])
        cur = conn.cursor()

        thread_local.conn = conn
        thread_local.cur = cur

        with connections_lock:
            connections.append((conn, cur))

    return thread_local.conn, thread_local.cur


def load_members_without_fide() -> list[str]:
    df = pd.read_csv(CSV_PATH, encoding=CSV_ENCODING, dtype={"ID_FIDE": str})

    df["ID_FIDE"] = pd.to_numeric(df["ID_FIDE"], errors="coerce").fillna(0)

    df["NORMALIZED_NAME"] = df["NAZWISKO_IMIE"].apply(normalize_csv_name)

    max_fide = df.groupby("NORMALIZED_NAME")["ID_FIDE"].transform("max")

    wynik = df[(df["ID_FIDE"] == 0) & (max_fide == 0)].copy()

    names = wynik["NORMALIZED_NAME"].drop_duplicates().tolist()

    print(f"Found {len(names)} players without FIDE ID.")

    return names


UPDATE_QUERIES = [
    """
    UPDATE poland_games AS g
    JOIN players AS p 
        ON g.WhiteID = p.id
    LEFT JOIN fide_players as fp
        ON fp.name = p.fullname
    SET g.WhiteElo = NULL
    WHERE p.fullname = %s
        AND fp.fideid IS NULL
    """,
    """
    UPDATE poland_games AS g
    JOIN players AS p 
        ON g.BlackID = p.id
    LEFT JOIN fide_players as fp
        ON fp.name = p.fullname
    SET g.BlackElo = NULL
    WHERE p.fullname = %s
        AND fp.fideid IS NULL
    """,
    """
    UPDATE all_games AS g
    JOIN players AS p
        ON g.WhiteID = p.id
    LEFT JOIN fide_players as fp
        ON fp.name = p.fullname
    SET g.WhiteElo = NULL
    WHERE p.fullname = %s
        AND fp.fideid IS NULL
    """,
    """
    UPDATE all_games AS g
    JOIN players AS p
        ON g.BlackID = p.id
    LEFT JOIN fide_players as fp
        ON fp.name = p.fullname
    SET g.BlackElo = NULL
    WHERE p.fullname = %s
        AND fp.fideid IS NULL
    """,
]


def process_fullname(fullname: str) -> None:
    try:
        conn, cur = get_connection()

        total_updated = 0

        for query in UPDATE_QUERIES:
            cur.execute(query, (fullname,))
            total_updated += cur.rowcount

        conn.commit()

        if total_updated:
            print(f"|{fullname}| -> {total_updated} ELO values cleared")

    except Exception as e:
        if hasattr(thread_local, "conn"):
            thread_local.conn.rollback()

        print(f"[ERROR] {fullname}: {e}")


def close_connections() -> None:
    for conn, cur in connections:
        try:
            cur.close()
            conn.close()
        except Exception as e:
            print(f"[ERROR] Closing connection: {e}")


if __name__ == "__main__":
    fullnames = load_members_without_fide()

    print(f"Processing {len(fullnames)} players...")

    try:
        with ThreadPoolExecutor(max_workers=THREADS) as executor:
            futures = [executor.submit(process_fullname, name) for name in fullnames]

            for future in as_completed(futures):
                future.result()

    finally:
        close_connections()

    print("Done.")
