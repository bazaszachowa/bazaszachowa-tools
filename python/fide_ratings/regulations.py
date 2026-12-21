from __future__ import annotations

from .database import Database

REGULATIONS = [
    (
        "standard",
        "Regulations 2014",
        "2014-06-01",
        "2017-06-01",
        "https://handbook.fide.com/chapter/B022014",
        None,
    ),
    (
        "standard",
        "Regulations 2017",
        "2017-06-01",
        "2022-01-01",
        "https://handbook.fide.com/chapter/B022017",
        "Poprawki od 2021-02-01",
    ),
    (
        "standard",
        "Regulations 2022",
        "2023-01-01",
        "2024-03-01",
        "https://handbook.fide.com/chapter/B022022",
        None,
    ),
    (
        "standard",
        "Regulations 2024",
        "2024-03-01",
        None,
        "https://handbook.fide.com/chapter/B022024",
        None,
    ),
    (
        "rapid",
        "Rapid Regulations 2018",
        "2018-01-01",
        "2022-01-01",
        "https://handbook.fide.com/chapter/B02RBRegulations2018",
        None,
    ),
    (
        "rapid",
        "Rapid Regulations 2022-01",
        "2022-01-01",
        "2022-10-01",
        "https://handbook.fide.com/chapter/B02RBRegulations2022",
        None,
    ),
    (
        "rapid",
        "Rapid Regulations 2022-10",
        "2022-10-01",
        "2024-03-01",
        "https://handbook.fide.com/chapter/B02RBRegulations202210",
        None,
    ),
    (
        "rapid",
        "Rapid Regulations 2024",
        "2024-03-01",
        None,
        "https://handbook.fide.com/chapter/B02RBRegulations2024",
        None,
    ),
    (
        "blitz",
        "Blitz Regulations 2018",
        "2018-01-01",
        "2022-01-01",
        "https://handbook.fide.com/chapter/B02RBRegulations2018",
        None,
    ),
    (
        "blitz",
        "Blitz Regulations 2022-01",
        "2022-01-01",
        "2022-10-01",
        "https://handbook.fide.com/chapter/B02RBRegulations2022",
        None,
    ),
    (
        "blitz",
        "Blitz Regulations 2022-10",
        "2022-10-01",
        "2024-03-01",
        "https://handbook.fide.com/chapter/B02RBRegulations202210",
        None,
    ),
    (
        "blitz",
        "Blitz Regulations 2024",
        "2024-03-01",
        None,
        "https://handbook.fide.com/chapter/B02RBRegulations2024",
        None,
    ),
]


def seed_regulations(database: Database) -> None:
    with database.transaction() as (_, cursor):
        for (
            tempo,
            name,
            valid_from,
            valid_to,
            url,
            notes,
        ) in REGULATIONS:
            cursor.execute(
                """
                INSERT INTO fide_regulation_versions (
                    tempo,
                    version_name,
                    valid_from,
                    valid_to,
                    source_url,
                    notes
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(tempo, valid_from)
                DO UPDATE SET
                    version_name = excluded.version_name,
                    valid_to = excluded.valid_to,
                    source_url = excluded.source_url,
                    notes = excluded.notes
                """,
                (
                    tempo,
                    name,
                    valid_from,
                    valid_to,
                    url,
                    notes,
                ),
            )
