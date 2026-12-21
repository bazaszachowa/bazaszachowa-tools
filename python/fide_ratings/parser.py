from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

TEMPOS = {"standard", "rapid", "blitz"}

Record = dict[str, object]


ALIASES: dict[str, set[str]] = {
    "fide_id": {
        "id",
        "fideid",
        "fidenumber",
        "idnumber",
    },
    "name": {
        "name",
        "playername",
    },
    "federation": {
        "fed",
        "federation",
        "country",
    },
    "sex": {
        "sex",
        "gender",
    },
    "birth_year": {
        "birthday",
        "bday",
        "born",
        "birthyear",
        "yearofbirth",
    },
    "rating": {
        "rating",
        "rtng",
        "std",
        "srtng",
        "rapid",
        "rrtng",
        "blz",
        "brtng",
    },
    "games": {
        "games",
        "gm",
        "sgm",
        "rgm",
        "bgm",
    },
}


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


NORMALIZED_ALIASES = {
    field: {norm(alias) for alias in aliases} for field, aliases in ALIASES.items()
}


def local_name(tag: str) -> str:
    return tag.split("}")[-1].lower()


def element_text(element: ET.Element | None) -> str | None:
    if element is None:
        return None

    value = (element.text or "").strip()
    return value or None


def to_int(value: object) -> int | None:
    if value is None:
        return None

    text_value = str(value).strip()

    if not text_value:
        return None

    try:
        return int(text_value)
    except ValueError:
        match = re.search(r"-?\d+", text_value)
        return int(match.group(0)) if match else None


def clean_text(value: object) -> str | None:
    if value is None:
        return None

    result = " ".join(str(value).split())
    return result or None


def extract_fields(player: ET.Element) -> dict[str, str | None]:
    found: dict[str, str | None] = {}

    for key, value in player.attrib.items():
        normalized = norm(key)

        for field, aliases in NORMALIZED_ALIASES.items():
            if normalized in aliases and field not in found:
                found[field] = value.strip() if value else None

    for child in player.iter():
        if child is player:
            continue

        normalized = norm(local_name(child.tag))
        child_value = element_text(child)

        if child_value is None:
            continue

        for field, aliases in NORMALIZED_ALIASES.items():
            if normalized in aliases and field not in found:
                found[field] = child_value

    return found


def parse_player(player: ET.Element, tempo: str) -> Record:
    if tempo not in TEMPOS:
        raise ValueError(f"Nieznane tempo: {tempo}")

    raw = extract_fields(player)

    return {
        "fide_id": to_int(raw.get("fide_id")),
        "name": clean_text(raw.get("name")),
        "federation": clean_text(raw.get("federation")),
        "sex": clean_text(raw.get("sex")),
        "birth_year": to_int(raw.get("birth_year")),
        f"{tempo}_rating": to_int(raw.get("rating")),
        f"{tempo}_games": to_int(raw.get("games")),
    }


def parse_xml(path: str | Path, tempo: str) -> list[Record]:
    if tempo not in TEMPOS:
        raise ValueError(f"Nieznane tempo: {tempo}")

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError(path)

    records: list[Record] = []

    for _event, element in ET.iterparse(path, events=("end",)):
        if local_name(element.tag) != "player":
            continue

        row = parse_player(element, tempo)
        rating = row[f"{tempo}_rating"]
        fide_id = row["fide_id"]

        if (
            isinstance(fide_id, int)
            and fide_id > 0
            and isinstance(rating, int)
            and rating > 0
        ):
            records.append(row)

        element.clear()

    if not records:
        raise ValueError(f"Nie znaleziono poprawnych rekordów w XML: {path}")

    return records


FIDE_TXT_RECORD = re.compile(
    r"^\s*(?P<fide_id>\d{1,9})\s+"
    r"(?P<name>.*?)\s{2,}"
    r"(?:(?P<title>[a-z]{1,3})\s+)?"
    r"(?P<federation>[A-Z]{3})\s+"
    r"(?P<rating>\d{3,4})\s+"
    r"(?P<games>\d+)(?:\s|$)"
)


def parse_fide_txt_record(line: str) -> Record | None:
    match = FIDE_TXT_RECORD.match(line.rstrip("\r\n"))

    if match is None:
        return None

    fide_id = int(match.group("fide_id"))
    name = match.group("name").strip()
    federation = match.group("federation")
    rating = int(match.group("rating"))
    games = int(match.group("games"))

    if fide_id <= 0 or not name or rating <= 0:
        return None

    return {
        "fide_id": fide_id,
        "name": name,
        "federation": federation,
        "standard_rating": rating,
        "standard_games": games,
    }


def parse_fide_txt(path: Path) -> list[Record]:
    """Parsuje historyczne listy rankingowe FIDE TXT."""

    records: list[Record] = []

    with path.open(
        "r",
        encoding="windows-1250",
        errors="ignore",
    ) as file:
        for line in file:
            if not line.strip():
                continue

            row = parse_fide_txt_record(line)

            if row is not None:
                records.append(row)

    if not records:
        raise ValueError(f"Nie znaleziono poprawnych rekordów FIDE TXT: {path}")

    return records


MARK_WEEKS_1971_RECORD = re.compile(
    r"^\s*(?:([mfw])\s+)?"
    r"(.+?)\s+"
    r"([A-Z]{3})\s+"
    r"(\d{3,4})(?:\s|$)",
    re.IGNORECASE,
)


def parse_mark_weeks_txt(path: Path) -> list[Record]:
    """Parsuje archiwalne listy Mark Weeks, wykrywając format z nagłówka."""

    with path.open(
        "r",
        encoding="windows-1250",
        errors="ignore",
    ) as file:
        lines = [line.rstrip("\r\n") for line in file]

    content = [line for line in lines if line.strip()]

    if not content:
        raise ValueError(f"Pusty plik Mark Weeks TXT: {path}")

    header = next(
        (
            line.upper()
            for line in content
            if ("PLAYER" in line.upper() and "COUNTRY" in line.upper())
            or ("NAME" in line.upper() and "FED" in line.upper())
        ),
        "",
    )

    records: list[Record] = []

    # ---------------------------------------------------------
    # Format 1999:
    # Player | Country | ID Number | s | t | gam | ELO
    # ---------------------------------------------------------
    if (
        "PLAYER" in header
        and "COUNTRY" in header
        and "NUMBER" in header
        and "ELO" in header
    ):
        for line in content:
            if line.upper().startswith("PLAYER"):
                continue

            if line.upper().startswith("1ST JANUARY"):
                continue

            if len(line) < 59:
                continue

            name = line[0:29].strip()
            federation = line[31:34].strip()
            fide_id_text = line[39:46].strip()
            games_text = line[51:55].strip()
            rating_text = line[55:59].strip()

            try:
                fide_id = int(fide_id_text)
                games = int(games_text)
                rating = int(rating_text)
            except ValueError:
                continue

            if (
                not name
                or not re.fullmatch(r"[A-Z]{3}", federation)
                or fide_id <= 0
                or rating <= 0
            ):
                continue

            records.append(
                {
                    "name": name,
                    "federation": federation,
                    "standard_rating": rating,
                    "standard_games": games,
                }
            )

    # ---------------------------------------------------------
    # Format 2000:
    # ID Number | Name | Title | Fed | Rtng | Games | Flag
    # ---------------------------------------------------------
    elif (
        "NUMBER" in header
        and "TITLE" in header
        and "RTNG" in header
        and "GAMES" in header
    ):
        for line in content:
            if line.upper().startswith("ID NUMBER"):
                continue

            if line.upper().startswith("1ST JANUARY"):
                continue

            if len(line) < 56:
                continue

            fide_id_text = line[0:9].strip()
            name = line[10:41].strip()
            federation = line[47:50].strip()
            rating_text = line[52:56].strip()
            games_text = line[57:61].strip()

            try:
                fide_id = int(fide_id_text)
                rating = int(rating_text)
                games = int(games_text)
            except ValueError:
                continue

            if (
                not name
                or not re.fullmatch(r"[A-Z]{3}", federation)
                or fide_id <= 0
                or rating <= 0
            ):
                continue

            records.append(
                {
                    "name": name,
                    "federation": federation,
                    "standard_rating": rating,
                    "standard_games": games,
                }
            )

    # ---------------------------------------------------------
    # Format 1971:
    # optional sex | Name | Fed | Rtng | birth date
    # ---------------------------------------------------------
    # 1971–1973
    elif path.stem in {"1971", "1972", "1973"}:
        pattern = re.compile(
            r"^\s*(?:([mfw])\s+)?"
            r"(.+?)\s{2,}"
            r"([A-Z]{3})\s+"
            r"(\d{3,4})(?:\s|$)",
            re.IGNORECASE,
        )

        for line in content:
            match = pattern.match(line)
            if match is None:
                continue

            name = match.group(2).strip()
            federation = match.group(3).upper()
            rating = int(match.group(4))

            if name and rating > 0:
                records.append(
                    {
                        "name": name,
                        "federation": federation,
                        "standard_rating": rating,
                    }
                )

    # 1974
    elif path.stem == "1974":
        pattern = re.compile(
            r"^\s*(?:[mfwg]{1,2}\s+)?"
            r"(.+?)\s{2,}"
            r"([A-Z]{3})\s+"
            r"(\d{3,4})(?:\s|$)",
            re.IGNORECASE,
        )

        for line in content:
            match = pattern.match(line)
            if match is None:
                continue

            name = match.group(1).strip()
            federation = match.group(2).upper()
            rating = int(match.group(3))

            if name and rating > 0:
                records.append(
                    {
                        "name": name,
                        "federation": federation,
                        "standard_rating": rating,
                    }
                )

    # ---------------------------------------------------------
    # Format 1975–1998:
    # Name [0:37] | Fed [37:40] | Rtng [42:46]
    # ---------------------------------------------------------
    else:
        for line in content:
            if line.upper().startswith("NAME"):
                continue

            if line.upper().startswith("1ST JANUARY"):
                continue

            if len(line) < 46:
                continue

            name = line[0:37].strip()
            federation = line[37:40].strip()
            rating_text = line[42:46].strip()

            try:
                rating = int(rating_text)
            except ValueError:
                continue

            if name and re.fullmatch(r"[A-Z]{3}", federation) and rating > 0:
                records.append(
                    {
                        "name": name,
                        "federation": federation,
                        "standard_rating": rating,
                    }
                )

    if not records:
        raise ValueError(f"Nie znaleziono poprawnych rekordów Mark Weeks TXT: {path}")

    return records
