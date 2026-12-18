import getpass
import re
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error


PROJECT = Path(__file__).resolve().parent.parent
OUTPUT = PROJECT / "models" / "connected_forecast_backtest"
OUTPUT.mkdir(parents=True, exist_ok=True)

LAGS = (1, 24, 168)
HORIZON_HOURS = 14 * 24
ORIGIN_STEP_DAYS = 14
NUMBER_OF_ORIGINS = 3
MIN_TRAIN_ROWS = 1_000
BERLIN = "Europe/Berlin"

DB_PASSWORD = getpass.getpass("PostgreSQL password for weather_admin: ")
DB_SETTINGS = {
    "host": "localhost",
    "port": 5434,
    "dbname": "weather_energy_dev",
    "user": "weather_admin",
    "password": DB_PASSWORD,
    "connect_timeout": 15,
}

print("Reading the joined historical data from PostgreSQL...")
with psycopg.connect(**DB_SETTINGS) as connection:
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT *
            FROM analytics.hourly_weather_energy_supply
            ORDER BY timestamp_utc
        """)
        columns = [column.name for column in cursor.description]
        rows = cursor.fetchall()

data = pd.DataFrame(rows, columns=columns)
data["timestamp_utc"] = pd.to_datetime(data["timestamp_utc"], utc=True)
data = data.set_index("timestamp_utc").sort_index()
data = data.apply(pd.to_numeric, errors="coerce")

if data.index.has_duplicates:
    raise ValueError("The joined view contains duplicate timestamps.")

required = {"actual_load_mw", "day_ahead_price_eur_mwh"}
if not required.issubset(data.columns):
    raise ValueError(f"Missing required columns: {required - set(data.columns)}")

generation_columns = sorted(
    column for column in data.columns
    if re.fullmatch(r"B\d{2}_mw", column)
)
weather_columns = sorted(
    column for column in data.columns
    if column not in required and column not in generation_columns
)

if not weather_columns or not generation_columns:
    raise ValueError("The joined view is missing weather or generation columns.")

print(f"Rows loaded: {len(data):,}")
print(f"Weather series: {len(weather_columns)}")
print(f"Generation series: {len(generation_columns)}")
print(f"Data ends at: {data.index.max().tz_convert(BERLIN)}")


def calendar_features(index):
    local = index.tz_convert(BERLIN)
    hour = local.hour + local.minute / 60
    day_of_week = local.day_of_week
    day_of_year = local.day_of_year

    return pd.DataFrame({
        "hour_sin": np.sin(2 * np.pi * hour / 24),
        "hour_cos": np.cos(2 * np.pi * hour / 24),
        "weekday_sin": np.sin(2 * np.pi * day_of_week / 7),
        "weekday_cos": np.cos(2 * np.pi * day_of_week / 7),
        "year_day_sin": np.sin(2 * np.pi * day_of_year / 365.25),
        "year_day_cos": np.cos(2 * np.pi * day_of_year / 365.25),
    }, index=index)


def role_for(target):
    if target in weather_columns:
        return "weather"
    if target == "actual_load_mw":
        return "load"
    if target in generation_columns:
        return "generation"
    if target == "day_ahead_price_eur_mwh":
        return "price"
    raise ValueError(f"Unknown target series: {target}")


def exogenous_columns(role):
    if role in ("load", "generation"):
        return weather_columns
    if role == "price":
        return weather_columns + ["actual_load_mw"] + generation_columns
    return []


def training_features(target, role, cutoff):
    index = data.index
    features = calendar_features(index)

    for lag in LAGS:
        features[f"lag_{lag}"] = data[target].shift(lag)

    extra_columns = exogenous_columns(role)
    if extra_columns:
        features = pd.concat(
            [features, data[extra_columns]],
            axis=1,
        )

    target_values = data[target]
    mask = (index <= cutoff) & target_values.notna()

    return features.loc[mask], target_values.loc[mask]


def historical_value(state, target, timestamp):
    if timestamp not in state.index:
        return np.nan
    value = state.at[timestamp, target]
    return np.nan if pd.isna(value) else float(value)


def future_features(target, role, timestamp, state):
    row = calendar_features(pd.DatetimeIndex([timestamp])).iloc[0].to_dict()

    for lag in LAGS:
        prior_timestamp = timestamp - pd.Timedelta(hours=lag)
        row[f"lag_{lag}"] = historical_value(
            state, target, prior_timestamp
        )

    for column in exogenous_columns(role):
        row[column] = historical_value(state, column, timestamp)

    return row


def constrain_prediction(target, value):
    if target == "actual_load_mw" or re.fullmatch(r"B\d{2}_mw", target):
        return max(0.0, value)

    if "relative_humidity" in target or "cloud_cover" in target:
        return float(np.clip(value, 0.0, 100.0))

    if "precipitation" in target or "wind_speed" in target:
        return max(0.0, value)

    return value


def fit_models(cutoff, targets):
    models = {}

    for target in targets:
        role = role_for(target)
        x_train, y_train = training_features(target, role, cutoff)

        if len(y_train) < MIN_TRAIN_ROWS:
            print(f"  Skipping {target}: only {len(y_train):,} training rows.")
            continue

        model = HistGradientBoostingRegressor(
            learning_rate=0.08,
            max_iter=60,
            max_leaf_nodes=15,
            min_samples_leaf=30,
            l2_regularization=1.0,
            early_stopping=False,
            random_state=42,
        )
        model.fit(x_train, y_train)
        models[target] = (model, list(x_train.columns), role)

    return models


targets = (
    weather_columns
    + ["actual_load_mw"]
    + generation_columns
    + ["day_ahead_price_eur_mwh"]
)

last_timestamp = data.index.max()
origins = [
    last_timestamp - pd.Timedelta(days=ORIGIN_STEP_DAYS * offset)
    for offset in range(NUMBER_OF_ORIGINS, 0, -1)
]

all_predictions = []

for origin_number, origin in enumerate(origins, start=1):
    if origin not in data.index:
        raise ValueError(f"Forecast origin is not an hourly row: {origin}")

    forecast_index = pd.date_range(
        start=origin + pd.Timedelta(hours=1),
        periods=HORIZON_HOURS,
        freq="h",
    )

    if forecast_index[-1] > last_timestamp:
        raise ValueError("A forecast window extends beyond available actual data.")

    print(
        f"\nOrigin {origin_number}/{len(origins)}: "
        f"{origin.tz_convert(BERLIN)}"
    )
    print("Training the component models...")

    models = fit_models(origin, targets)
    state = data.loc[data.index <= origin].copy()

    for step, timestamp in enumerate(forecast_index, start=1):
        state.loc[timestamp] = np.nan

        # 1. Forecast weather independently.
        for target in weather_columns:
            if target not in models:
                continue
            model, feature_names, role = models[target]
            row = future_features(target, role, timestamp, state)
            x_next = pd.DataFrame([row], columns=feature_names)
            prediction = float(model.predict(x_next)[0])
            state.at[timestamp, target] = constrain_prediction(
                target, prediction
            )

        # 2. Forecast load using predicted weather.
        target = "actual_load_mw"
        if target in models:
            model, feature_names, role = models[target]
            row = future_features(target, role, timestamp, state)
            x_next = pd.DataFrame([row], columns=feature_names)
            state.at[timestamp, target] = constrain_prediction(
                target, float(model.predict(x_next)[0])
            )

        # 3. Forecast generation by type using predicted weather.
        for target in generation_columns:
            if target not in models:
                continue
            model, feature_names, role = models[target]
            row = future_features(target, role, timestamp, state)
            x_next = pd.DataFrame([row], columns=feature_names)
            state.at[timestamp, target] = constrain_prediction(
                target, float(model.predict(x_next)[0])
            )

        # 4. Forecast price using predicted load, generation, and weather.
        target = "day_ahead_price_eur_mwh"
        if target in models:
            model, feature_names, role = models[target]
            row = future_features(target, role, timestamp, state)
            x_next = pd.DataFrame([row], columns=feature_names)
            state.at[timestamp, target] = float(model.predict(x_next)[0])

        # Weekly seasonal baseline: repeat the last observed week.
        source_offset = ((step - 1) % 168) + 1 - 168
        baseline_timestamp = origin + pd.Timedelta(hours=source_offset)

        for target in targets:
            prediction = state.at[timestamp, target]
            actual = (
                data.at[timestamp, target]
                if timestamp in data.index else np.nan
            )
            baseline = historical_value(
                data, target, baseline_timestamp
            )

            all_predictions.append({
                "origin_utc": origin.isoformat(),
                "timestamp_utc": timestamp.isoformat(),
                "step_hours": step,
                "series_name": target,
                "actual": actual,
                "model_prediction": prediction,
                "lag_168_baseline": baseline,
            })

        if step % 168 == 0:
            print(f"  Forecasted {step // 24} days.")

predictions = pd.DataFrame(all_predictions)
prediction_file = OUTPUT / "connected_forecast_predictions.csv"
predictions.to_csv(prediction_file, index=False)

metric_rows = []

for horizon_days in (7, 14):
    horizon = horizon_days * 24
    horizon_data = predictions[predictions["step_hours"] <= horizon]

    for series_name, group in horizon_data.groupby("series_name"):
        actual = group["actual"]
        model_prediction = group["model_prediction"]
        baseline = group["lag_168_baseline"]

        model_valid = actual.notna() & model_prediction.notna()
        baseline_valid = actual.notna() & baseline.notna()

        if model_valid.sum() == 0:
            continue

        y = actual[model_valid].to_numpy()
        yhat = model_prediction[model_valid].to_numpy()

        row = {
            "horizon_days": horizon_days,
            "series_name": series_name,
            "test_rows": len(y),
            "model_mae": mean_absolute_error(y, yhat),
            "model_rmse": np.sqrt(mean_squared_error(y, yhat)),
        }

        if baseline_valid.sum() > 0:
            y_base = actual[baseline_valid].to_numpy()
            baseline_values = baseline[baseline_valid].to_numpy()
            row["lag_168_mae"] = mean_absolute_error(y_base, baseline_values)
            row["lag_168_rmse"] = np.sqrt(
                mean_squared_error(y_base, baseline_values)
            )
        else:
            row["lag_168_mae"] = np.nan
            row["lag_168_rmse"] = np.nan

        metric_rows.append(row)

metrics = pd.DataFrame(metric_rows)
metrics_file = OUTPUT / "connected_forecast_metrics.csv"
metrics.to_csv(metrics_file, index=False)

print(f"\nPredictions saved to: {prediction_file}")
print(f"Metrics saved to: {metrics_file}")

primary_series = [
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    "berlin_temperature_2m",
    "B01_mw",
    "B18_mw",
    "B19_mw",
]

print("\nPrimary series results:")
for _, row in metrics[
    metrics["series_name"].isin(primary_series)
].sort_values(["series_name", "horizon_days"]).iterrows():
    print(
        f"{row['series_name']} | {int(row['horizon_days'])} days | "
        f"MAE={row['model_mae']:.4f} | "
        f"Lag168 MAE={row['lag_168_mae']:.4f} | "
        f"rows={int(row['test_rows']):,}"
    )