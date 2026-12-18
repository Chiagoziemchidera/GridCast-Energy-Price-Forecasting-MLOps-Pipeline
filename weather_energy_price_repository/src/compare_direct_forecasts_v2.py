from pathlib import Path
from getpass import getpass
import os

import numpy as np
import pandas as pd
import psycopg

from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits


project = Path(__file__).resolve().parent.parent
output = project / "models" / "direct_forecast_v2"
output.mkdir(parents=True, exist_ok=True)

settings = {
    "host": os.getenv("PGHOST", "localhost"),
    "port": int(os.getenv("PGPORT", "5434")),
    "dbname": os.getenv("PGDATABASE", "weather_energy_dev"),
    "user": os.getenv("PGUSER", "weather_admin"),
    "password": os.getenv("PGPASSWORD") or getpass("PostgreSQL password: "),
    "connect_timeout": 15,
}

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

generation = ["B16_mw", "B18_mw", "B19_mw"]
targets = weather[:1] + energy + generation

print("Reading PostgreSQL data...", flush=True)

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
FROM analytics.hourly_energy_weather e
LEFT JOIN analytics.hourly_generation_by_type g
    ON e.timestamp_utc = g.timestamp_utc
ORDER BY e.timestamp_utc
"""

with psycopg.connect(**settings) as connection:
    with connection.cursor() as cursor:
        cursor.execute(query)
        columns = [column.name for column in cursor.description]
        data = pd.DataFrame(cursor.fetchall(), columns=columns)

data["timestamp_utc"] = pd.to_datetime(data["timestamp_utc"], utc=True)
data = data.set_index("timestamp_utc").sort_index()

if data.index.has_duplicates:
    raise ValueError("Duplicate timestamps found in database.")

data = data.apply(pd.to_numeric, errors="coerce")
data = data.replace([np.inf, -np.inf], np.nan).asfreq("h")

print(f"Hourly records: {len(data):,}")
print(f"Last observation: {data.index.max()}")

# Conservative assumed observation delay for this experiment.
# Production must use actual publication/availability timestamps.
delay = 48
horizon = 336
lags = [0, 24, 168]
index = data.index

# Twelve distinct, non-overlapping test windows.
last_origin = len(data) - 1 - horizon
test_origins = sorted(
    last_origin - 24 * 28 * i
    for i in range(12)
)

if test_origins[0] < 24 * 365:
    raise ValueError("Insufficient history for this test design.")

# All training labels must be available before the first test origin.
cutoff = test_origins[0] - delay

# Weekly training origins keep computation manageable.
train_origins = np.arange(168 + delay, cutoff - horizon, 168)

print(f"Training origins: {len(train_origins)}")
print(f"Test origins: {len(test_origins)}")

for origin in test_origins:
    print(f"  {index[origin]}")

# Training uses sampled lead hours. Testing covers all 336 hours.
train_leads = np.unique(
    np.r_[np.arange(1, 337, 6), 24, 48, 72, 168, 336]
)


def make_indices(origins, leads):
    origin_positions = np.repeat(origins, len(leads))
    lead_hours = np.tile(leads, len(origins))
    target_positions = origin_positions + lead_hours
    return origin_positions, lead_hours, target_positions


train_pos, train_lead, train_target = make_indices(
    train_origins, train_leads
)

test_pos, test_lead, test_target = make_indices(
    test_origins, np.arange(1, horizon + 1)
)

# Remove any training labels beyond the permitted cutoff.
keep = train_target < cutoff
train_pos = train_pos[keep]
train_lead = train_lead[keep]
train_target = train_target[keep]


def build_features(origin_positions, leads, target_positions, names):
    local = index[target_positions].tz_convert("Europe/Berlin")
    hour = local.hour.to_numpy()
    day = local.day_of_year.to_numpy()

    features = {
        "lead_hours": leads,
        "hour_sin": np.sin(2 * np.pi * hour / 24),
        "hour_cos": np.cos(2 * np.pi * hour / 24),
        "weekday": local.day_of_week.to_numpy(),
        "year_sin": np.sin(2 * np.pi * day / 365.25),
        "year_cos": np.cos(2 * np.pi * day / 365.25),
    }

    available_positions = origin_positions - delay

    for name in dict.fromkeys(names):
        values = data[name].to_numpy(dtype=float)

        for lag in lags:
            features[f"{name}_lag{lag}"] = values[
                available_positions - lag
            ]

    return pd.DataFrame(features)


def weekly_baseline(values, origins, targets_at):
    # Move back whole weeks until the value is available.
    reference = targets_at.copy()
    unavailable = reference > origins - delay

    while unavailable.any():
        reference[unavailable] -= 168
        unavailable = reference > origins - delay

    result = np.full(len(reference), np.nan)
    valid = reference >= 0
    result[valid] = values[reference[valid]]
    return result


metric_parts = []
prediction_parts = []

with threadpool_limits(limits=1):
    for target in targets:
        print(f"\nProcessing {target}...", flush=True)

        values = data[target].to_numpy(dtype=float)
        y_train = values[train_target]
        actual = values[test_target]

        baseline = weekly_baseline(values, test_pos, test_target)

        train_valid = np.isfinite(y_train)
        test_valid = np.isfinite(actual) & np.isfinite(baseline)

        print(f"  Training labels: {train_valid.sum():,}")
        print(f"  Test pairs: {test_valid.sum():,}")

        if train_valid.sum() < 100 or test_valid.sum() == 0:
            print("  Skipped due to insufficient observations.")
            continue

        variants = {
            "target_history": [target],
            "plus_energy_history": [target] + energy,
        }

        if target != "berlin_temperature_2m":
            variants["plus_weather_history"] = [target] + energy + weather
            variants["plus_generation_history"] = (
                [target] + energy + weather + generation
            )

        for method, feature_names in variants.items():
            print(f"  Training {method}...", flush=True)

            x_train = build_features(
                train_pos, train_lead, train_target, feature_names
            )

            x_test = build_features(
                test_pos, test_lead, test_target, feature_names
            )

            model = HistGradientBoostingRegressor(
                max_iter=120,
                max_leaf_nodes=15,
                learning_rate=0.06,
                l2_regularization=2,
                early_stopping=False,
                random_state=42,
            )

            model.fit(
                x_train.loc[train_valid],
                y_train[train_valid],
            )

            predicted = model.predict(x_test.loc[test_valid])

            result = pd.DataFrame({
                "origin_utc": index[test_pos[test_valid]],
                "timestamp_utc": index[test_target[test_valid]],
                "lead_hours": test_lead[test_valid],
                "series_name": target,
                "method": method,
                "actual": actual[test_valid],
                "prediction": predicted,
                "weekly_baseline": baseline[test_valid],
            })

            result["forecast_day"] = (
                (result["lead_hours"] - 1) // 24 + 1
            )

            result["model_error"] = (
                result["prediction"] - result["actual"]
            ).abs()

            result["baseline_error"] = (
                result["weekly_baseline"] - result["actual"]
            ).abs()

            result["bias"] = result["prediction"] - result["actual"]

            summary = result.groupby(
                ["series_name", "method", "forecast_day"],
                as_index=False,
            ).agg(
                test_rows=("actual", "size"),
                origins=("origin_utc", "nunique"),
                model_mae=("model_error", "mean"),
                baseline_mae=("baseline_error", "mean"),
                model_bias=("bias", "mean"),
            )

            summary["improvement_pct"] = (
                100
                * (summary["baseline_mae"] - summary["model_mae"])
                / summary["baseline_mae"].replace(0, np.nan)
            )

            metric_parts.append(summary)
            prediction_parts.append(result)

if not metric_parts:
    raise RuntimeError("No models were evaluated.")

metrics = pd.concat(metric_parts, ignore_index=True)
predictions = pd.concat(prediction_parts, ignore_index=True)

metrics.to_csv(output / "daily_metrics.csv", index=False)
predictions.to_csv(output / "predictions.csv", index=False)

print("\nBEST METHODS BY FORECAST DAY\n")

best = (
    metrics.sort_values("model_mae")
    .drop_duplicates(["series_name", "forecast_day"])
    .sort_values(["series_name", "forecast_day"])
)

best.to_csv(output / "best_methods_by_day.csv", index=False)

print(
    best.loc[
        best["forecast_day"].isin([1, 3, 7, 14]),
        [
            "series_name",
            "forecast_day",
            "method",
            "test_rows",
            "origins",
            "model_mae",
            "baseline_mae",
            "improvement_pct",
        ],
    ].round(2).to_string(index=False)
)

print(f"\nResults saved to: {output}")