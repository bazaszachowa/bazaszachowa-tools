from __future__ import annotations

import hashlib
import os
import urllib.request
import zipfile
from pathlib import Path


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()

    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def download_file(
    url: str,
    destination: str | Path,
    timeout: int = 60,
) -> Path:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    temporary = destination.with_suffix(destination.suffix + ".part")

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "FIDE-Rating-Importer/0.1"},
    )

    try:
        with (
            urllib.request.urlopen(request, timeout=timeout) as response,
            open(temporary, "wb") as output,
        ):
            while True:
                chunk = response.read(1024 * 1024)

                if not chunk:
                    break

                output.write(chunk)

        if not temporary.exists() or temporary.stat().st_size == 0:
            raise RuntimeError("Pobrany plik jest pusty.")

        os.replace(temporary, destination)

    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    return destination


def safe_extract_zip(
    zip_path: str | Path,
    destination: str | Path,
) -> list[Path]:
    zip_path = Path(zip_path)
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)

    extracted: list[Path] = []

    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            target = (destination / member.filename).resolve()

            if target != destination and destination not in target.parents:
                raise ValueError(f"Niebezpieczna ścieżka w ZIP: {member.filename}")

            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            target.parent.mkdir(parents=True, exist_ok=True)

            with (
                archive.open(member) as source,
                open(target, "wb") as output,
            ):
                while True:
                    chunk = source.read(1024 * 1024)

                    if not chunk:
                        break

                    output.write(chunk)

            extracted.append(target)

    return extracted


def download_and_prepare(
    url: str,
    tempo: str,
    year: int,
    month: int,
    download_dir: str | Path,
) -> tuple[Path, str]:
    if tempo not in {"standard", "rapid", "blitz"}:
        raise ValueError(f"Nieznane tempo: {tempo}")

    if not 1 <= month <= 12:
        raise ValueError("Miesiąc musi być z zakresu 1-12.")

    download_dir = Path(download_dir)
    download_dir.mkdir(parents=True, exist_ok=True)

    filename = f"ratings_{tempo}_{year:04d}_{month:02d}"
    zip_path = download_dir / f"{filename}.zip"

    download_file(url, zip_path)
    digest = sha256_file(zip_path)

    extract_dir = download_dir / filename
    extracted = safe_extract_zip(zip_path, extract_dir)

    supported = [path for path in extracted if path.suffix.lower() in {".xml", ".txt"}]

    if not supported:
        raise RuntimeError("Archiwum ZIP nie zawiera XML ani TXT.")

    if len(supported) > 1:
        raise RuntimeError(
            "Archiwum zawiera kilka plików XML/TXT: "
            + ", ".join(str(path) for path in supported)
        )

    return supported[0], digest
