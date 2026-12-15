from __future__ import annotations

import argparse
import logging
from pathlib import Path

import duckdb
import joblib
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.ensemble import IsolationForest
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import RobustScaler

from .config import OUTPUT_DIR

LOG = logging.getLogger("anomaly_detection")

DEFAULT_INPUT = OUTPUT_DIR / "position_observations.parquet"
DEFAULT_OUTPUT_DIR = OUTPUT_DIR / "anomalies"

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


def sql_string(value: str) -> str:
    """Escapuje apostrofy w literałach tekstowych SQL."""
    return "'" + value.replace("'", "''") + "'"


def build_game_features(
    input_path: Path,
    output_path: Path,
) -> pd.DataFrame:
    """
    Agreguje obserwacje pozycji do jednego rekordu na partię.

    Nie wykorzystuje kolejności pozycji, ponieważ obecny schemat
    SQLite jej nie przechowuje.
    """
    if not input_path.is_file():
        raise FileNotFoundError(input_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    input_sql = sql_string(str(input_path.resolve()))
    output_sql = sql_string(str(output_path.resolve()))

    query = f"""
        CREATE OR REPLACE TABLE game_features AS
        WITH aggregated AS (
            SELECT
                game_id,
                any_value(year) AS year,
                any_value(white_id) AS white_id,
                any_value(black_id) AS black_id,
                any_value(result) AS result,

                max(white_elo) AS white_elo,
                max(black_elo) AS black_elo,

                count(*) AS position_count,
                count(evaluation) AS eval_count,
                count(mate_in) AS mate_count,

                avg(evaluation) AS eval_mean,
                stddev_pop(evaluation) AS eval_std,
                min(evaluation) AS eval_min,
                max(evaluation) AS eval_max,

                quantile_cont(evaluation, 0.10) AS eval_q10,
                quantile_cont(evaluation, 0.50) AS eval_median,
                quantile_cont(evaluation, 0.90) AS eval_q90

            FROM read_parquet({input_sql})
            GROUP BY game_id
        )
        SELECT
            *,
            (white_elo + black_elo) / 2.0 AS avg_elo,
            abs(white_elo - black_elo) AS abs_elo_diff,

            eval_count::DOUBLE
                / NULLIF(position_count, 0) AS eval_coverage,

            mate_count::DOUBLE
                / NULLIF(position_count, 0) AS mate_fraction,

            eval_max - eval_min AS eval_range

        FROM aggregated
    """

    with duckdb.connect() as connection:
        connection.execute(query)

        game_count = connection.execute("SELECT count(*) FROM game_features").fetchone()

        if game_count is None or game_count[0] == 0:
            raise ValueError("Brak partii do analizy.")

        connection.execute(
            f"""
            COPY game_features
            TO {output_sql}
            (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )

        frame = connection.execute("SELECT * FROM game_features ORDER BY game_id").df()

    LOG.info("Liczba partii: %s", f"{len(frame):,}")
    LOG.info("Zapisano cechy: %s", output_path)

    return frame


def create_model(contamination: float) -> Pipeline:
    """
    Buduje pipeline:
    imputacja braków -> skalowanie odporne -> Isolation Forest.
    """
    return Pipeline(
        steps=[
            (
                "imputer",
                SimpleImputer(
                    strategy="median",
                    add_indicator=True,
                ),
            ),
            (
                "scaler",
                RobustScaler(),
            ),
            (
                "model",
                IsolationForest(
                    n_estimators=300,
                    max_samples="auto",
                    contamination=contamination,
                    random_state=42,
                    n_jobs=-1,
                ),
            ),
        ]
    )


def train_anomaly_model(
    frame: pd.DataFrame,
    output_dir: Path,
    contamination: float = 0.005,
) -> None:
    if not 0.0 < contamination <= 0.5:
        raise ValueError("contamination musi należeć do przedziału (0, 0.5].")

    if len(frame) < 20:
        raise ValueError(
            "Za mało partii do sensownego treningu. Wymagane jest co najmniej 20."
        )

    missing_columns = [
        column for column in FEATURE_COLUMNS if column not in frame.columns
    ]

    if missing_columns:
        raise ValueError(f"Brak wymaganych cech: {missing_columns}")

    output_dir.mkdir(parents=True, exist_ok=True)

    features = frame.loc[:, list(FEATURE_COLUMNS)]

    model = create_model(contamination)

    LOG.info("Rozpoczynam uczenie Isolation Forest.")

    model.fit(features)

    # Im wyższy wynik, tym bardziej nietypowa partia.
    anomaly_scores = -model.decision_function(features)

    # -1 oznacza anomalię, 1 oznacza obserwację normalną.
    predictions = model.predict(features)

    results = frame.copy()

    results["anomaly_score"] = anomaly_scores
    results["is_anomaly"] = predictions == -1

    # Percentyl pozycji w rankingu anomalii.
    results["anomaly_percentile"] = results["anomaly_score"].rank(pct=True) * 100.0

    results = results.sort_values(
        "anomaly_score",
        ascending=False,
    )

    all_results_path = output_dir / "game_anomaly_scores.parquet"
    suspicious_path = output_dir / "suspicious_games.parquet"
    model_path = output_dir / "isolation_forest.joblib"

    pq.write_table(
        pa.Table.from_pandas(results, preserve_index=False),
        all_results_path,
        compression="zstd",
    )

    suspicious = results.loc[results["is_anomaly"]].copy()

    pq.write_table(
        pa.Table.from_pandas(suspicious, preserve_index=False),
        suspicious_path,
        compression="zstd",
    )

    joblib.dump(model, model_path)

    LOG.info("Zakończono uczenie.")
    LOG.info("Wszystkie partie: %s", f"{len(results):,}")
    LOG.info("Oznaczone jako anomalie: %s", f"{len(suspicious):,}")
    LOG.info("Wyniki: %s", all_results_path)
    LOG.info("Podejrzane partie: %s", suspicious_path)
    LOG.info("Model: %s", model_path)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Wykrywanie anomalii w partiach szachowych."
    )

    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_INPUT,
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
    )

    parser.add_argument(
        "--contamination",
        type=float,
        default=0.005,
        help="Oczekiwany udział anomalii, domyślnie 0.005 (0,5%%).",
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    features_path = args.output_dir / "game_features.parquet"

    frame = build_game_features(
        args.input,
        features_path,
    )

    train_anomaly_model(
        frame,
        args.output_dir,
        args.contamination,
    )


if __name__ == "__main__":
    main()
