from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

from .database import Database
from .importer import download_and_import, import_all_missing, import_xml
from .regulations import seed_regulations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m fide_ratings",
        description="Import historycznych list rankingowych FIDE",
    )

    sub = parser.add_subparsers(
        dest="command",
        required=True,
    )

    sub.add_parser(
        "init-db",
        help="Utwórz tabele w bazie",
    )

    sub.add_parser(
        "seed-regulations",
        help="Dodaj wersje przepisów FIDE",
    )

    all_command = sub.add_parser(
        "import-all",
        help="Importuj wszystkie brakujące listy FIDE",
    )
    all_command.add_argument(
        "--force",
        action="store_true",
        help="Pobierz ponownie wszystkie listy, również zaimportowane",
    )

    local = sub.add_parser(
        "import-xml",
        help="Importuj lokalny plik XML",
    )
    local.add_argument(
        "--tempo",
        choices=["standard", "rapid", "blitz"],
        required=True,
    )
    local.add_argument("--year", type=int, required=True)
    local.add_argument("--month", type=int, required=True)
    local.add_argument("--file", required=True)
    local.add_argument("--url", default="local-file")
    local.add_argument("--force", action="store_true")

    remote = sub.add_parser(
        "download",
        help="Pobierz i importuj jedną listę",
    )
    remote.add_argument(
        "--tempo",
        choices=["standard", "rapid", "blitz"],
        required=True,
    )
    remote.add_argument("--year", type=int, required=True)
    remote.add_argument("--month", type=int, required=True)
    remote.add_argument(
        "--url",
        required=True,
        help="Adres ZIP z listą FIDE",
    )
    remote.add_argument("--force", action="store_true")

    status = sub.add_parser(
        "status",
        help="Pokaż rejestr list",
    )
    status.add_argument(
        "--tempo",
        choices=["standard", "rapid", "blitz"],
    )

    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    database = Database()

    if args.command == "init-db":
        database.init_schema()
        print("Tabele zostały utworzone.")
        return

    if args.command == "seed-regulations":
        seed_regulations(database)
        print("Wersje przepisów zostały zapisane.")
        return

    if args.command == "import-xml":
        result = import_xml(
            database=database,
            tempo=args.tempo,
            year=args.year,
            month=args.month,
            xml_path=args.file,
            source_url=args.url,
            force=args.force,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "download":
        result = download_and_import(
            database=database,
            tempo=args.tempo,
            year=args.year,
            month=args.month,
            url=args.url,
            force=args.force,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if args.command == "status":
        for row in database.list_status(args.tempo):
            print(
                f"{row['tempo']:8} "
                f"{row['rating_year']}-{row['rating_month']:02d} "
                f"{row['status']:10} "
                f"{row['imported_count'] or 0:>8} "
                f"{row['source_url']}"
            )

    if args.command == "import-all":
        import_all_missing(
            database=database,
            force=args.force,
        )
        return
