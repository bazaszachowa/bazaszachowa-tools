from __future__ import annotations

import argparse
import logging
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .config import OUTPUT_DIR

LOG = logging.getLogger("anomaly_report")

DEFAULT_INPUT_DIR = OUTPUT_DIR / "anomalies"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "anomaly_report"

FEATURE_COLUMNS = (
    "avg_elo",
    "abs_elo_diff",
    "position_count",
    "eval_coverage",
    "eval_mean",
    "eval_std",
    "eval_min",
    "eval_max",
    "eval_q10",
    "eval_median",
    "eval_q90",
    "eval_range",
    "mate_fraction",
)

TOP_COLUMNS = (
    "game_id",
    "year",
    "white_id",
    "black_id",
    "result",
    "white_elo",
    "black_elo",
    "avg_elo",
    "abs_elo_diff",
    "position_count",
    "eval_coverage",
    "eval_mean",
    "eval_std",
    "eval_min",
    "eval_max",
    "eval_median",
    "mate_fraction",
    "anomaly_score",
    "anomaly_percentile",
    "is_anomaly",
)


def save_csv(frame: pd.DataFrame, path: Path) -> None:
    frame.to_csv(path, index=False, encoding="utf-8")


def save_parquet(frame: pd.DataFrame, path: Path) -> None:
    table = pa.Table.from_pandas(
        frame,
        preserve_index=False,
    )

    pq.write_table(
        table,
        path,
        compression="zstd",
    )


def load_results(input_dir: Path) -> pd.DataFrame:
    path = input_dir / "game_anomaly_scores.parquet"

    if not path.is_file():
        raise FileNotFoundError(path)

    frame = pd.read_parquet(path)

    required = {
        "game_id",
        "year",
        "white_elo",
        "black_elo",
        "avg_elo",
        "abs_elo_diff",
        "anomaly_score",
        "is_anomaly",
    }

    missing = sorted(required.difference(frame.columns))

    if missing:
        raise ValueError(f"Brak wymaganych kolumn: {missing}")

    frame["is_anomaly"] = frame["is_anomaly"].astype(bool)

    return frame


def validate_elo_ranges(
    white_elo_min: int | None,
    white_elo_max: int | None,
    black_elo_min: int | None,
    black_elo_max: int | None,
) -> None:
    ranges = (
        ("białych", white_elo_min, white_elo_max),
        ("czarnych", black_elo_min, black_elo_max),
    )

    for name, minimum, maximum in ranges:
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError(
                f"Minimalny ranking {name} nie może być większy od maksymalnego."
            )


def filter_by_elo(
    frame: pd.DataFrame,
    white_elo_min: int | None = None,
    white_elo_max: int | None = None,
    black_elo_min: int | None = None,
    black_elo_max: int | None = None,
) -> pd.DataFrame:
    validate_elo_ranges(
        white_elo_min,
        white_elo_max,
        black_elo_min,
        black_elo_max,
    )

    mask = pd.Series(True, index=frame.index)

    if white_elo_min is not None:
        mask &= frame["white_elo"] >= white_elo_min

    if white_elo_max is not None:
        mask &= frame["white_elo"] <= white_elo_max

    if black_elo_min is not None:
        mask &= frame["black_elo"] >= black_elo_min

    if black_elo_max is not None:
        mask &= frame["black_elo"] <= black_elo_max

    return frame.loc[mask].copy()


def create_summary(frame: pd.DataFrame) -> pd.DataFrame:
    total = len(frame)
    anomalies = int(frame["is_anomaly"].sum())
    normal = total - anomalies

    anomaly_share = anomalies / total if total else 0.0

    rows = [
        ("total_games", total),
        ("normal_games", normal),
        ("anomaly_games", anomalies),
        ("anomaly_share", anomaly_share),
        (
            "missing_white_elo",
            int(frame["white_elo"].isna().sum()),
        ),
        (
            "missing_black_elo",
            int(frame["black_elo"].isna().sum()),
        ),
        (
            "missing_avg_elo",
            int(frame["avg_elo"].isna().sum()),
        ),
        (
            "missing_anomaly_score",
            int(frame["anomaly_score"].isna().sum()),
        ),
        (
            "missing_year",
            int(frame["year"].isna().sum()),
        ),
    ]

    return pd.DataFrame(rows, columns=["metric", "value"])


def create_feature_comparison(frame: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []

    for column in FEATURE_COLUMNS:
        if column not in frame.columns:
            continue

        normal = pd.to_numeric(
            frame.loc[~frame["is_anomaly"], column],
            errors="coerce",
        ).dropna()

        anomalies = pd.to_numeric(
            frame.loc[frame["is_anomaly"], column],
            errors="coerce",
        ).dropna()

        rows.append(
            {
                "feature": column,
                "normal_count": len(normal),
                "anomaly_count": len(anomalies),
                "normal_mean": normal.mean(),
                "anomaly_mean": anomalies.mean(),
                "normal_median": normal.median(),
                "anomaly_median": anomalies.median(),
                "normal_std": normal.std(),
                "anomaly_std": anomalies.std(),
                "normal_q05": normal.quantile(0.05),
                "normal_q95": normal.quantile(0.95),
                "anomaly_q05": anomalies.quantile(0.05),
                "anomaly_q95": anomalies.quantile(0.95),
            }
        )

    return pd.DataFrame(rows)


def create_year_report(frame: pd.DataFrame) -> pd.DataFrame:
    data = frame.dropna(subset=["year"]).copy()

    data["year"] = data["year"].astype(int)

    report = (
        data.groupby("year", observed=True)
        .agg(
            games=("game_id", "size"),
            anomalies=("is_anomaly", "sum"),
            avg_elo=("avg_elo", "mean"),
            median_elo=("avg_elo", "median"),
            mean_score=("anomaly_score", "mean"),
        )
        .reset_index()
    )

    report["anomaly_share"] = report["anomalies"] / report["games"]

    return report.sort_values("year")


def create_elo_report(frame: pd.DataFrame) -> pd.DataFrame:
    data = frame.dropna(subset=["avg_elo"]).copy()

    data["elo_band_start"] = ((data["avg_elo"] // 100) * 100).astype(int)

    data["elo_band"] = data["elo_band_start"].map(lambda value: f"{value}-{value + 99}")

    report = (
        data.groupby(
            ["elo_band_start", "elo_band"],
            observed=True,
        )
        .agg(
            games=("game_id", "size"),
            anomalies=("is_anomaly", "sum"),
            mean_score=("anomaly_score", "mean"),
            median_score=("anomaly_score", "median"),
            mean_elo_diff=("abs_elo_diff", "mean"),
        )
        .reset_index()
    )

    report["anomaly_share"] = report["anomalies"] / report["games"]

    return report.sort_values("elo_band_start")


def create_top_games(
    frame: pd.DataFrame,
    limit: int,
) -> pd.DataFrame:
    columns = [column for column in TOP_COLUMNS if column in frame.columns]

    return (
        frame.sort_values(
            "anomaly_score",
            ascending=False,
        )
        .loc[:, columns]
        .head(limit)
        .reset_index(drop=True)
    )


def create_anomaly_only_report(
    frame: pd.DataFrame,
) -> pd.DataFrame:
    return (
        frame.loc[frame["is_anomaly"]]
        .sort_values(
            "anomaly_score",
            ascending=False,
        )
        .reset_index(drop=True)
    )


def generate_report(
    input_dir: Path,
    output_dir: Path,
    top_limit: int,
    white_elo_min: int | None = None,
    white_elo_max: int | None = None,
    black_elo_min: int | None = None,
    black_elo_max: int | None = None,
) -> None:
    if top_limit <= 0:
        raise ValueError("top-limit musi być większy od zera.")

    validate_elo_ranges(
        white_elo_min,
        white_elo_max,
        black_elo_min,
        black_elo_max,
    )

    output_dir.mkdir(parents=True, exist_ok=True)

    LOG.info("Wczytywanie wyników modelu.")
    original_frame = load_results(input_dir)

    LOG.info(
        "Liczba wszystkich partii przed filtrowaniem: %s",
        f"{len(original_frame):,}",
    )

    frame = filter_by_elo(
        original_frame,
        white_elo_min=white_elo_min,
        white_elo_max=white_elo_max,
        black_elo_min=black_elo_min,
        black_elo_max=black_elo_max,
    )

    LOG.info(
        "Liczba partii po filtrowaniu: %s",
        f"{len(frame):,}",
    )

    if frame.empty:
        raise ValueError("Brak partii spełniających podane kryteria Elo.")

    LOG.info(
        "Liczba anomalii w przefiltrowanym zbiorze: %s",
        f"{int(frame['is_anomaly'].sum()):,}",
    )

    reports = {
        "summary.csv": create_summary(frame),
        "feature_comparison.csv": create_feature_comparison(frame),
        "by_year.csv": create_year_report(frame),
        "by_elo_band.csv": create_elo_report(frame),
    }

    for filename, report in reports.items():
        path = output_dir / filename
        save_csv(report, path)
        LOG.info("Zapisano: %s", path)

    top_games = create_top_games(frame, top_limit)

    top_path = output_dir / "top_anomalies.parquet"
    save_parquet(top_games, top_path)
    save_csv(top_games, output_dir / "top_anomalies.csv")

    LOG.info("Zapisano: %s", top_path)

    anomalies = create_anomaly_only_report(frame)

    anomaly_parquet_path = output_dir / "all_anomalies.parquet"
    anomaly_csv_path = output_dir / "all_anomalies.csv"

    save_parquet(anomalies, anomaly_parquet_path)
    save_csv(anomalies, anomaly_csv_path)

    LOG.info(
        "Wszystkie podejrzane partie: %s",
        f"{len(anomalies):,}",
    )
    LOG.info("Zapisano: %s", anomaly_parquet_path)
    LOG.info("Zapisano: %s", anomaly_csv_path)

    summary = create_summary(frame)

    LOG.info("Podsumowanie:")
    for row in summary.itertuples(index=False):
        LOG.info("%s: %s", row.metric, row.value)

    LOG.info("Raport zakończony: %s", output_dir)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Raport diagnostyczny Isolation Forest."
    )

    parser.add_argument(
        "--input-dir",
        type=Path,
        default=DEFAULT_INPUT_DIR,
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
    )

    parser.add_argument(
        "--top",
        type=int,
        default=100,
        help="Liczba najlepszych anomalii do wyeksportowania.",
    )

    parser.add_argument(
        "--white-elo-min",
        type=int,
        default=None,
        help="Minimalny ranking białych.",
    )

    parser.add_argument(
        "--white-elo-max",
        type=int,
        default=None,
        help="Maksymalny ranking białych.",
    )

    parser.add_argument(
        "--black-elo-min",
        type=int,
        default=None,
        help="Minimalny ranking czarnych.",
    )

    parser.add_argument(
        "--black-elo-max",
        type=int,
        default=None,
        help="Maksymalny ranking czarnych.",
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    generate_report(
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        top_limit=args.top,
        white_elo_min=args.white_elo_min,
        white_elo_max=args.white_elo_max,
        black_elo_min=args.black_elo_min,
        black_elo_max=args.black_elo_max,
    )


if __name__ == "__main__":
    main()
