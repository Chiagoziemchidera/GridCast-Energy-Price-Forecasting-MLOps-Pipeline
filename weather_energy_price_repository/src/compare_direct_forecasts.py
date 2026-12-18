from pathlib import Path
from getpass import getpass
import os

import numpy as np
import pandas as pd
import psycopg

from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits


project = Path(__file__).resolve().parent.parent
output = project / "models" / "direct_forecast_comparison"
output.mkdir(parents=True, exist_ok=True)

# Database connection
settings = {
    "host": os.getenv("PGHOST", "localhost"),
    "port": int(os.getenv("PGPORT", "5434")),
    "dbname": os.getenv("PGDATABASE", "weather_energy_dev"),
    "user": os.getenv("PGUSER", "weather_admin"),
    "connect_timeout": 15,
}

password = os.getenv("PGPASSWORD")
if not password:
    password = getpass("PostgreSQL password: ")

settings["password"] = password

weather = [
    "berlin_temperature_2m",
    "berlin_relative_humidity_2m",
    "berlin_precipitation",
    "berlin_wind_speed_10m",
    "berlin_cloud_cover",
    "hamburg_wind_speed_10m",
    "munich_temperature_2m",
]

energy = [
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
]

generation = [
    "B16_mw",
    "B18_mw",
    "B19_mw",
]

targets = [
    "berlin_temperature_2m",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    "B16_mw",
    "B18_mw",
    "B19_mw",
]

print("Reading historical data from PostgreSQL...")

query = """
SELECT
    e.timestamp_utc,
    e.actual_load_mw,
    e.day_ahead_price_eur_mwh,
    e.berlin_temperature_2m,
    e.berlin_relative_humidity_2m,
    e.berlin_precipitation,
    e.berlin_wind_speed_10m,
    e.berlin_cloud_cover,
    e.hamburg_wind_speed_10m,
    e.munich_temperature_2m,
    g."B16_mw",
    g."B18_mw",
    g."B19_mw"
FROM analytics.hourly_energy_weather AS e
LEFT JOIN analytics.hourly_generation_by_type AS g
    ON e.timestamp_utc = g.timestamp_utc
ORDER BY e.timestamp_utc
"""

with psycopg.connect(**settings) as connection:
    with connection.cursor() as cursor:
        cursor.execute(query)
        columns = [item.name for item in cursor.description]
        data = pd.DataFrame(cursor.fetchall(), columns=columns)

data["timestamp_utc"] = pd.to_datetime(
    data["timestamp_utc"], utc=True
)

data = data.set_index("timestamp_utc").sort_index()

if data.index.has_duplicates:
    raise ValueError("Duplicate timestamps found. Check database joins.")

# Explicit hourly grid prevents missing hours from shifting lags.
data = data.asfreq("h")

for column in data.columns:
    data[column] = pd.to_numeric(data[column], errors="coerce")

data = data.replace([np.inf, -np.inf], np.nan)

print(f"Hourly grid: {len(data):,}")
print(f"First timestamp: {data.index.min()}")
print(f"Last timestamp:  {data.index.max()}")

# Evaluate representative lead times.
# Each model predicts directly at the requested lead.
leads = [1, 24, 72, 168, 336]

# Three non-overlapping 14-day test windows.
last_time = data.index.max()
origins = [
    last_time - pd.Timedelta(hours=336 * i)
    for i in [3, 2, 1]
]

print("\nTest forecast origins")
for origin in origins:
    print(origin)

# Train only on labels before the first test origin.
train_cutoff = origins[0]


def build_examples(target):
    frames = []

    # Daily historical issuance times limit training size.
    training_origins = pd.date_range(
        data.index.min() + pd.Timedelta(hours=168),
        train_cutoff,
        freq="24h",
    )

    all_origins = list(training_origins) + origins

    for origin in all_origins:
        is_test = origin in origins

        if origin not in data.index:
            continue

        for lead in leads:
            target_time = origin + pd.Timedelta(hours=lead)

            if target_time not in data.index:
                continue

            # Training labels must precede the test period.
            if not is_test and target_time >= train_cutoff:
                continue

            actual = data.at[target_time, target]

            if pd.isna(actual):
                continue

            row = {
                "origin": origin,
                "target_time": target_time,
                "lead_hours": lead,
                "is_test": is_test,
                "actual": actual,
            }

            # All feature timestamps are at or before issuance.
            for lag in [0, 1, 24, 48, 168]:
                feature_time = origin - pd.Timedelta(hours=lag)

                for column in energy + weather + generation:
                    row[f"{column}_lag{lag}"] = (
                        data.at[feature_time, column]
                        if feature_time in data.index
                        else np.nan
                    )

            # Calendar information is known in advance.
            local = target_time.tz_convert("Europe/Berlin")

            row["hour_sin"] = np.sin(2 * np.pi * local.hour / 24)
            row["hour_cos"] = np.cos(2 * np.pi * local.hour / 24)
            row["weekday"] = local.dayofweek
            row["month_sin"] = np.sin(
                2 * np.pi * local.dayofyear / 365.25
            )
            row["month_cos"] = np.cos(
                2 * np.pi * local.dayofyear / 365.25
            )

            # Repeat the last observed week without future actuals.
            reference_time = target_time
            while reference_time > origin:
                reference_time -= pd.Timedelta(hours=168)

            row["weekly_baseline"] = (
                data.at[reference_time, target]
                if reference_time in data.index
                else np.nan
            )

            frames.append(row)

    return pd.DataFrame(frames)


calendar = [
    "lead_hours",
    "hour_sin",
    "hour_cos",
    "weekday",
    "month_sin",
    "month_cos",
]


def lag_columns(names):
    return [
        f"{name}_lag{lag}"
        for name in names
        for lag in [0, 1, 24, 48, 168]
    ]


all_predictions = []

with threadpool_limits(limits=1):
    for target in targets:
        print(f"\nPreparing {target}...", flush=True)

        examples = build_examples(target)

        if examples.empty:
            print("No examples available.")
            continue

        train = examples.loc[~examples["is_test"]].copy()
        test = examples.loc[examples["is_test"]].copy()

        if train.empty or test.empty:
            print("Insufficient training or test observations.")
            continue

        print(f"Training rows: {len(train):,}")
        print(f"Test rows: {len(test):,}")

        target_history = lag_columns([target])

        variants = {
            "target_history": calendar + target_history,
            "plus_energy_history": (
                calendar + target_history + lag_columns(energy)
            ),
        }

        if target != "berlin_temperature_2m":
            variants["plus_weather_history"] = (
                calendar
                + target_history
                + lag_columns(energy)
                + lag_columns(weather)
            )

            variants["plus_generation_history"] = (
                calendar
                + target_history
                + lag_columns(energy)
                + lag_columns(weather)
                + lag_columns(generation)
            )

        for method, feature_columns in variants.items():
            feature_columns = list(dict.fromkeys(feature_columns))

            print(f"Training {method}...", flush=True)

            model = HistGradientBoostingRegressor(
                max_iter=120,
                max_leaf_nodes=15,
                learning_rate=0.06,
                l2_regularization=2.0,
                early_stopping=False,
                random_state=42,
            )

            model.fit(
                train[feature_columns],
                train["actual"],
            )

            predictions = model.predict(test[feature_columns])

            result = test[
                [
                    "origin",
                    "target_time",
                    "lead_hours",
                    "actual",
                    "weekly_baseline",
                ]
            ].copy()

            result["series_name"] = target
            result["method"] = method
            result["prediction"] = predictions

            all_predictions.append(result)

if not all_predictions:
    raise RuntimeError("No models could be evaluated.")

predictions = pd.concat(all_predictions, ignore_index=True)

# Use identical rows for model and baseline comparisons.
scored = predictions.dropna(
    subset=["actual", "prediction", "weekly_baseline"]
).copy()

if scored.empty:
    raise RuntimeError("No complete forecast and baseline pairs.")

scored["absolute_error"] = (
    scored["prediction"] - scored["actual"]
).abs()

scored["squared_error"] = (
    scored["prediction"] - scored["actual"]
) ** 2

scored["baseline_error"] = (
    scored["weekly_baseline"] - scored["actual"]
).abs()

scored["bias"] = scored["prediction"] - scored["actual"]

metrics = (
    scored.groupby(
        ["series_name", "method", "lead_hours"],
        as_index=False,
    )
    .agg(
        test_rows=("actual", "size"),
        origins=("origin", "nunique"),
        model_mae=("absolute_error", "mean"),
        model_mse=("squared_error", "mean"),
        baseline_mae=("baseline_error", "mean"),
        model_bias=("bias", "mean"),
    )
)

metrics["model_rmse"] = np.sqrt(metrics.pop("model_mse"))

metrics["improvement_pct"] = (
    100
    * (metrics["baseline_mae"] - metrics["model_mae"])
    / metrics["baseline_mae"].replace(0, np.nan)
)

predictions.to_csv(output / "direct_predictions.csv", index=False)
metrics.to_csv(output / "direct_model_metrics.csv", index=False)

best = (
    metrics.sort_values("model_mae")
    .drop_duplicates(["series_name", "lead_hours"])
    .sort_values(["series_name", "lead_hours"])
)

best.to_csv(output / "best_methods_by_lead.csv", index=False)

print("\nBEST METHODS BY FORECAST LEAD\n")

print(
    best[
        [
            "series_name",
            "lead_hours",
            "method",
            "test_rows",
            "model_mae",
            "baseline_mae",
            "improvement_pct",
        ]
    ].round(2).to_string(index=False)
)

print(f"\nResults saved to: {output}")