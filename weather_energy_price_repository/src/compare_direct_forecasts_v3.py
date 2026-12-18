from pathlib import Path
from getpass import getpass
import os

import numpy as np
import pandas as pd
import psycopg

from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits


project = Path(__file__).resolve().parent.parent
output = project / "models" / "direct_forecast_v3"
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

energy = ["actual_load_mw", "day_ahead_price_eur_mwh"]
generation = ["B16_mw", "B18_mw", "B19_mw"]

targets = ["berlin_temperature_2m"] + energy + generation
names = list(dict.fromkeys(weather + energy + generation))

print("Reading historical data...", flush=True)

query = """
SELECT e.timestamp_utc,
       e.actual_load_mw, e.day_ahead_price_eur_mwh,
       e.berlin_temperature_2m, e.berlin_relative_humidity_2m,
       e.berlin_precipitation, e.berlin_wind_speed_10m,
       e.berlin_cloud_cover, e.hamburg_wind_speed_10m,
       e.munich_temperature_2m,
       g."B16_mw", g."B18_mw", g."B19_mw"
FROM analytics.hourly_energy_weather e
LEFT JOIN analytics.hourly_generation_by_type g
    ON e.timestamp_utc = g.timestamp_utc
ORDER BY e.timestamp_utc
"""

with psycopg.connect(**settings) as conn:
    with conn.cursor() as cur:
        cur.execute(query)
        columns = [col.name for col in cur.description]
        data = pd.DataFrame(cur.fetchall(), columns=columns)

data["timestamp_utc"] = pd.to_datetime(data["timestamp_utc"], utc=True)
data = data.set_index("timestamp_utc").sort_index()

if data.index.has_duplicates:
    raise ValueError("Duplicate timestamps in joined database data.")

data = data.apply(pd.to_numeric, errors="coerce")
data = data.replace([np.inf, -np.inf], np.nan).asfreq("h")

index = data.index
values = {name: data[name].to_numpy(dtype=float) for name in names}

delay = 48
horizon = 336
lags = [0, 24, 48, 168]
rng = np.random.default_rng(42)

# Separate validation and final test windows.
# Shift origins across weekdays and hours.
last_origin = len(data) - 1 - horizon

evaluation_origins = np.array([
    last_origin - 672 * i - ((i * 29) % 168)
    for i in reversed(range(12))
])

if evaluation_origins[0] < 24 * 365:
    raise ValueError("Insufficient historical data.")

validation_origins = evaluation_origins[:8]
holdout_origins = evaluation_origins[8:]

# All training labels must precede validation, including the delay.
cutoff = validation_origins[0] - delay

# Sample origins across the hourly grid.
training_origins = np.sort(rng.choice(
    np.arange(delay + max(lags), cutoff - horizon),
    size=min(1200, cutoff - horizon - delay - max(lags)),
    replace=False,
))

def make_training_rows(origins):
    # Sample one lead from each 12-hour block per origin.
    starts = np.arange(0, horizon, 12)
    leads = (
        starts[None, :]
        + rng.integers(1, 13, size=(len(origins), len(starts)))
    )

    # Include important exact lead times.
    leads = np.column_stack([
        leads,
        np.tile([1, 24, 72, 168, 336], (len(origins), 1)),
    ])

    pos = np.repeat(origins, leads.shape[1])
    lead = leads.ravel()

    pairs = pd.DataFrame({"origin": pos, "lead": lead})
    pairs = pairs.drop_duplicates()
    return pairs["origin"].to_numpy(), pairs["lead"].to_numpy()

train_pos, train_lead = make_training_rows(training_origins)

keep = train_pos + train_lead < cutoff
train_pos = train_pos[keep]
train_lead = train_lead[keep]

def make_evaluation_rows(origins):
    return (
        np.repeat(origins, horizon),
        np.tile(np.arange(1, horizon + 1), len(origins)),
    )

val_pos, val_lead = make_evaluation_rows(validation_origins)
test_pos, test_lead = make_evaluation_rows(holdout_origins)

def weekly_reference(target, pos, lead):
    reference = pos + lead

    while np.any(reference > pos - delay):
        mask = reference > pos - delay
        reference[mask] -= 168

    result = np.full(len(pos), np.nan)
    valid = reference >= 0
    result[valid] = values[target][reference[valid]]
    return result

def features(target, pos, lead, extra):
    target_time = pos + lead
    local = index[target_time].tz_convert("Europe/Berlin")
    hour = local.hour.to_numpy()
    day = local.day_of_year.to_numpy()

    result = {
        "lead_hours": lead,
        "hour_sin": np.sin(2 * np.pi * hour / 24),
        "hour_cos": np.cos(2 * np.pi * hour / 24),
        "weekday": local.day_of_week.to_numpy(),
        "year_sin": np.sin(2 * np.pi * day / 365.25),
        "year_cos": np.cos(2 * np.pi * day / 365.25),
        "weekly_reference": weekly_reference(target, pos, lead),
    }

    for name in dict.fromkeys([target] + extra):
        for lag in lags:
            result[f"{name}_lag{lag}"] = values[name][pos - delay - lag]

    return pd.DataFrame(result)

def score(actual, prediction, baseline):
    return {
        "rows": len(actual),
        "model_mae": np.mean(np.abs(prediction - actual)),
        "baseline_mae": np.mean(np.abs(baseline - actual)),
        "model_bias": np.mean(prediction - actual),
    }

print(f"Hourly grid: {len(data):,}")
print(f"Training origins: {len(training_origins):,}")
print(f"Training examples: {len(train_pos):,}")
print(f"Validation origins: {len(validation_origins)}")
print(f"Final test origins: {len(holdout_origins)}")

validation_results = []
test_results = []
daily_results = []
prediction_results = []

with threadpool_limits(limits=1):
    for target in targets:
        print(f"\nProcessing {target}...", flush=True)

        y_train = values[target][train_pos + train_lead]
        train_valid = np.isfinite(y_train)

        val_actual = values[target][val_pos + val_lead]
        val_base = weekly_reference(target, val_pos, val_lead)
        val_valid = np.isfinite(val_actual) & np.isfinite(val_base)

        if train_valid.sum() < 100 or not val_valid.any():
            print("Insufficient observations.")
            continue

        variants = {
            "target_history": [],
            "plus_energy_history": energy,
            "plus_weather_history": energy + weather,
            "plus_generation_history": energy + weather + generation,
        }

        trained = {}
        target_scores = []

        for method, extra in variants.items():
            print(f"  Training {method}...", flush=True)

            x_train = features(target, train_pos, train_lead, extra)
            x_val = features(target, val_pos, val_lead, extra)

            model = HistGradientBoostingRegressor(
                max_iter=120,
                max_leaf_nodes=15,
                learning_rate=0.06,
                l2_regularization=2,
                early_stopping=False,
                random_state=42,
            )

            model.fit(x_train.loc[train_valid], y_train[train_valid])
            prediction = model.predict(x_val.loc[val_valid])

            metrics = score(
                val_actual[val_valid], prediction, val_base[val_valid]
            )

            metrics.update(series_name=target, method=method)
            validation_results.append(metrics)
            target_scores.append(metrics)
            trained[method] = (model, extra)

        # Select using validation data only.
        winner = min(target_scores, key=lambda row: row["model_mae"])
        method = winner["method"]
        model, extra = trained[method]

        print(f"  Selected on validation: {method}", flush=True)

        # Score the untouched final test period.
        actual = values[target][test_pos + test_lead]
        baseline = weekly_reference(target, test_pos, test_lead)
        valid = np.isfinite(actual) & np.isfinite(baseline)

        if not valid.any():
            print("No paired final test observations.")
            continue

        x_test = features(
    target,
    test_pos[valid],
    test_lead[valid],
    variants[method],
)
        prediction = model.predict(x_test)

        metrics = score(actual[valid], prediction, baseline[valid])
        metrics.update(series_name=target, method=method)
        test_results.append(metrics)

        result = pd.DataFrame({
            "origin_utc": index[test_pos[valid]],
            "timestamp_utc": index[(test_pos + test_lead)[valid]],
            "lead_hours": test_lead[valid],
            "series_name": target,
            "method": method,
            "actual": actual[valid],
            "prediction": prediction,
            "baseline": baseline[valid],
        })

        result["forecast_day"] = (result["lead_hours"] - 1) // 24 + 1
        result["model_error"] = abs(result["prediction"] - result["actual"])
        result["baseline_error"] = abs(result["baseline"] - result["actual"])

        daily = result.groupby(
            ["series_name", "forecast_day"], as_index=False
        ).agg(
            rows=("actual", "size"),
            model_mae=("model_error", "mean"),
            baseline_mae=("baseline_error", "mean"),
        )

        daily_results.append(daily)
        prediction_results.append(result)

if not test_results:
    raise RuntimeError("No final test results were produced.")

validation = pd.DataFrame(validation_results)
test = pd.DataFrame(test_results)

test["improvement_pct"] = (
    100 * (test["baseline_mae"] - test["model_mae"])
    / test["baseline_mae"].replace(0, np.nan)
)

validation.to_csv(output / "validation_metrics.csv", index=False)
test.to_csv(output / "final_test_metrics.csv", index=False)

pd.concat(daily_results, ignore_index=True).to_csv(
    output / "final_daily_metrics.csv", index=False
)

pd.concat(prediction_results, ignore_index=True).to_csv(
    output / "final_predictions.csv", index=False
)

print("\nFINAL TEST RESULTS")
print(test.round(2).to_string(index=False))
print(f"\nSaved to: {output}")