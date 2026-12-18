from getpass import getpass
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error


project_folder = Path(__file__).resolve().parent.parent
output_folder = project_folder / "models" / "weather_demand_analysis"
output_folder.mkdir(parents=True, exist_ok=True)

password = getpass("PostgreSQL password for weather_admin: ")

connection_settings = {
    "host": "localhost",
    "port": 5434,
    "dbname": "weather_energy_dev",
    "user": "weather_admin",
    "password": password,
}

print("Reading aligned weather and load data from PostgreSQL...")

with psycopg.connect(**connection_settings) as connection:
    with connection.cursor() as cursor:
        cursor.execute("SET TIME ZONE 'UTC';")
        cursor.execute("""
            SELECT *
            FROM analytics.hourly_energy_weather
            ORDER BY timestamp_utc
        """)
        rows = cursor.fetchall()
        column_names = [column.name for column in cursor.description]

data = pd.DataFrame(rows, columns=column_names)
data["timestamp_utc"] = pd.to_datetime(data["timestamp_utc"], utc=True)
data = data.set_index("timestamp_utc").sort_index()

# Build city-level groups from the seven locations.
cities = [
    "berlin",
    "hamburg",
    "cologne",
    "frankfurt",
    "leipzig",
    "munich",
    "stuttgart",
]

temperature_columns = [f"{city}_temperature_2m" for city in cities]
humidity_columns = [f"{city}_relative_humidity_2m" for city in cities]
precipitation_columns = [f"{city}_precipitation" for city in cities]
wind_columns = [f"{city}_wind_speed_10m" for city in cities]
cloud_columns = [f"{city}_cloud_cover" for city in cities]

required_weather_columns = (
    temperature_columns
    + humidity_columns
    + precipitation_columns
    + wind_columns
    + cloud_columns
)

missing_columns = sorted(set(required_weather_columns) - set(data.columns))
if missing_columns:
    raise ValueError(f"Weather columns missing from the table: {missing_columns}")

# Summarize the seven cities into Germany-wide weather indicators.
weather = pd.DataFrame(index=data.index)
weather["temperature_mean_c"] = data[temperature_columns].mean(axis=1)
weather["temperature_min_c"] = data[temperature_columns].min(axis=1)
weather["temperature_max_c"] = data[temperature_columns].max(axis=1)
weather["humidity_mean_pct"] = data[humidity_columns].mean(axis=1)
weather["precipitation_mean_mm"] = data[precipitation_columns].mean(axis=1)
weather["wind_speed_mean_kmh"] = data[wind_columns].mean(axis=1)
weather["cloud_cover_mean_pct"] = data[cloud_columns].mean(axis=1)

# These are starting heating/cooling indicators. We can test other thresholds later.
weather["heating_degree_c"] = (18 - weather["temperature_mean_c"]).clip(lower=0)
weather["cooling_degree_c"] = (weather["temperature_mean_c"] - 22).clip(lower=0)

# Calendar patterns use German local time.
local_times = data.index.tz_convert("Europe/Berlin")
hour = local_times.hour
weekday = local_times.day_of_week
day_of_year = local_times.day_of_year

calendar = pd.DataFrame(
    {
        "hour_sin": np.sin(2 * np.pi * hour / 24),
        "hour_cos": np.cos(2 * np.pi * hour / 24),
        "weekday_sin": np.sin(2 * np.pi * weekday / 7),
        "weekday_cos": np.cos(2 * np.pi * weekday / 7),
        "year_day_sin": np.sin(2 * np.pi * day_of_year / 365.25),
        "year_day_cos": np.cos(2 * np.pi * day_of_year / 365.25),
        "is_weekend": (weekday >= 5).astype(int),
    },
    index=data.index,
)

load = pd.to_numeric(data["actual_load_mw"], errors="coerce")

# Past load features; each feature uses information from before the target hour.
load_history = pd.DataFrame(index=data.index)
load_history["load_lag_1h"] = load.shift(1)
load_history["load_lag_24h"] = load.shift(24)
load_history["load_lag_168h"] = load.shift(168)
load_history["load_mean_previous_24h"] = load.shift(1).rolling(24).mean()
load_history["load_mean_previous_168h"] = load.shift(1).rolling(168).mean()

baseline_features = load_history.join(calendar)
weather_features = baseline_features.join(weather)

analysis_data = pd.DataFrame({"target_load_mw": load})
analysis_data = analysis_data.join(baseline_features.add_prefix("base_"))
analysis_data = analysis_data.join(weather_features.add_prefix("weather_model_"))
analysis_data = analysis_data.join(weather)

analysis_data = analysis_data.dropna()

# Chronological split: train on the first 80%, evaluate on the final 20%.
split_at = int(len(analysis_data) * 0.8)
train = analysis_data.iloc[:split_at]
test = analysis_data.iloc[split_at:]

baseline_columns = [
    column for column in analysis_data.columns
    if column.startswith("base_")
]
weather_model_columns = [
    column for column in analysis_data.columns
    if column.startswith("weather_model_")
]

baseline_model = HistGradientBoostingRegressor(
    max_iter=100,
    learning_rate=0.08,
    max_leaf_nodes=31,
    l2_regularization=1.0,
    random_state=42,
)

weather_model = HistGradientBoostingRegressor(
    max_iter=100,
    learning_rate=0.08,
    max_leaf_nodes=31,
    l2_regularization=1.0,
    random_state=42,
)

print("Training the load-only baseline...")
baseline_model.fit(
    train[baseline_columns],
    train["target_load_mw"],
)
baseline_predictions = baseline_model.predict(test[baseline_columns])

print("Training the load-plus-weather model...")
weather_model.fit(
    train[weather_model_columns],
    train["target_load_mw"],
)
weather_predictions = weather_model.predict(test[weather_model_columns])

baseline_mae = mean_absolute_error(
    test["target_load_mw"],
    baseline_predictions,
)
weather_mae = mean_absolute_error(
    test["target_load_mw"],
    weather_predictions,
)
baseline_rmse = np.sqrt(
    mean_squared_error(test["target_load_mw"], baseline_predictions)
)
weather_rmse = np.sqrt(
    mean_squared_error(test["target_load_mw"], weather_predictions)
)

improvement_pct = (baseline_mae - weather_mae) / baseline_mae * 100

print("\nOne-hour-ahead historical relationship check")
print(f"Training rows: {len(train):,}")
print(f"Test rows: {len(test):,}")
print(f"Test period: {test.index[0]} to {test.index[-1]}")
print(f"Load-only MAE: {baseline_mae:.2f} MW")
print(f"Load-plus-weather MAE: {weather_mae:.2f} MW")
print(f"Load-only RMSE: {baseline_rmse:.2f} MW")
print(f"Load-plus-weather RMSE: {weather_rmse:.2f} MW")
print(f"MAE change after adding weather: {improvement_pct:.2f}%")

# Descriptive view of load at different recorded temperatures.
temperature_bands = [-100, 0, 5, 10, 15, 20, 25, 100]
band_labels = [
    "below 0°C",
    "0–5°C",
    "5–10°C",
    "10–15°C",
    "15–20°C",
    "20–25°C",
    "25°C and above",
]

band_data = pd.DataFrame(
    {
        "temperature_mean_c": weather.loc[analysis_data.index, "temperature_mean_c"],
        "actual_load_mw": load.loc[analysis_data.index],
    }
)
band_data["temperature_band"] = pd.cut(
    band_data["temperature_mean_c"],
    bins=temperature_bands,
    labels=band_labels,
    right=False,
)

band_summary = (
    band_data.groupby("temperature_band", observed=True)
    .agg(
        hourly_records=("actual_load_mw", "size"),
        average_load_mw=("actual_load_mw", "mean"),
    )
    .reset_index()
)

comparison_file = output_folder / "load_weather_model_comparison.csv"
temperature_file = output_folder / "load_by_temperature_band.csv"

pd.DataFrame(
    [
        {
            "model": "load_only",
            "test_start": test.index[0].isoformat(),
            "test_end": test.index[-1].isoformat(),
            "test_rows": len(test),
            "mae_mw": baseline_mae,
            "rmse_mw": baseline_rmse,
        },
        {
            "model": "load_plus_recorded_weather",
            "test_start": test.index[0].isoformat(),
            "test_end": test.index[-1].isoformat(),
            "test_rows": len(test),
            "mae_mw": weather_mae,
            "rmse_mw": weather_rmse,
        },
    ]
).to_csv(comparison_file, index=False)

band_summary.to_csv(temperature_file, index=False)

print(f"\nModel comparison saved to: {comparison_file}")
print(f"Temperature-band summary saved to: {temperature_file}")