import getpass
import os
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
from psycopg import sql
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error


# Database columns preserve the uppercase production-type codes.
generation_column_map = {
    "B01_mw": "b01_mw",
    "B02_mw": "b02_mw",
    "B04_mw": "b04_mw",
    "B05_mw": "b05_mw",
    "B10_mw": "b10_mw",
    "B11_mw": "b11_mw",
    "B12_mw": "b12_mw",
    "B15_mw": "b15_mw",
    "B16_mw": "b16_mw",
    "B17_mw": "b17_mw",
    "B18_mw": "b18_mw",
    "B19_mw": "b19_mw",
}

generation_features = list(generation_column_map.values())

cities = [
    "berlin",
    "hamburg",
    "cologne",
    "frankfurt",
    "leipzig",
    "munich",
    "stuttgart",
]

weather_variables = [
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation",
    "wind_speed_10m",
    "cloud_cover",
]

weather_columns = [
    f"{city}_{variable}"
    for city in cities
    for variable in weather_variables
]

# Quote the mixed-case generation column names, then give them lowercase aliases.
select_items = [
    sql.SQL("e.timestamp_utc"),
    sql.SQL("e.day_ahead_price_eur_mwh"),
    sql.SQL("e.actual_load_mw"),
]

for database_column, feature_name in generation_column_map.items():
    select_items.append(
        sql.SQL("g.{} AS {}").format(
            sql.Identifier(database_column),
            sql.Identifier(feature_name),
        )
    )

for column in weather_columns:
    select_items.append(
        sql.SQL("e.{}").format(sql.Identifier(column))
    )

query = sql.SQL(
    """
    SELECT {}
    FROM analytics.hourly_energy_weather AS e
    LEFT JOIN analytics.hourly_generation_by_type AS g
        ON e.timestamp_utc = g.timestamp_utc
    ORDER BY e.timestamp_utc
    """
).format(sql.SQL(", ").join(select_items))


project_folder = Path(__file__).resolve().parent.parent
output_folder = (
    project_folder
    / "models"
    / "weather_energy_price_analysis"
)
output_folder.mkdir(parents=True, exist_ok=True)

output_file = (
    output_folder
    / "price_supply_weather_relationship_comparison.csv"
)

db_password = os.getenv("WEATHER_DB_PASSWORD")
if not db_password:
    db_password = getpass.getpass(
        "PostgreSQL password for weather_admin: "
    )

connection_settings = {
    "host": os.getenv("WEATHER_DB_HOST", "localhost"),
    "port": int(os.getenv("WEATHER_DB_PORT", "5434")),
    "dbname": os.getenv("WEATHER_DB_NAME", "weather_energy_dev"),
    "user": os.getenv("WEATHER_DB_USER", "weather_admin"),
    "password": db_password,
    "connect_timeout": 15,
}

print("Reading aligned price, load, generation, and weather data...")

with psycopg.connect(**connection_settings) as connection:
    with connection.cursor() as cursor:
        cursor.execute(query)
        rows = cursor.fetchall()
        column_names = [
            description.name
            for description in cursor.description
        ]

data = pd.DataFrame(rows, columns=column_names)

if data.empty:
    raise RuntimeError("The database query returned no rows.")

data["timestamp_utc"] = pd.to_datetime(
    data["timestamp_utc"],
    utc=True,
)
data = data.sort_values("timestamp_utc").reset_index(drop=True)

# Price history features.
data["price_lag_1"] = data["day_ahead_price_eur_mwh"].shift(1)
data["price_lag_24"] = data["day_ahead_price_eur_mwh"].shift(24)
data["price_lag_168"] = data["day_ahead_price_eur_mwh"].shift(168)

# Calendar features based on Germany local time.
local_time = data["timestamp_utc"].dt.tz_convert("Europe/Berlin")
hour = local_time.dt.hour
day_of_week = local_time.dt.day_of_week
day_of_year = local_time.dt.day_of_year

data["hour_sin"] = np.sin(2 * np.pi * hour / 24)
data["hour_cos"] = np.cos(2 * np.pi * hour / 24)
data["day_of_week_sin"] = np.sin(2 * np.pi * day_of_week / 7)
data["day_of_week_cos"] = np.cos(2 * np.pi * day_of_week / 7)
data["day_of_year_sin"] = np.sin(2 * np.pi * day_of_year / 365.25)
data["day_of_year_cos"] = np.cos(2 * np.pi * day_of_year / 365.25)
data["is_weekend"] = (day_of_week >= 5).astype(int)

price_calendar_features = [
    "price_lag_1",
    "price_lag_24",
    "price_lag_168",
    "hour_sin",
    "hour_cos",
    "day_of_week_sin",
    "day_of_week_cos",
    "day_of_year_sin",
    "day_of_year_cos",
    "is_weekend",
]

# Summarise weather observations across the seven cities.
for variable in weather_variables:
    city_columns = [
        f"{city}_{variable}"
        for city in cities
    ]
    data[f"weather_{variable}_mean"] = data[city_columns].mean(axis=1)

temperature_columns = [
    f"{city}_temperature_2m"
    for city in cities
]
data["weather_temperature_min"] = data[temperature_columns].min(axis=1)
data["weather_temperature_max"] = data[temperature_columns].max(axis=1)

weather_features = [
    "weather_temperature_2m_mean",
    "weather_temperature_min",
    "weather_temperature_max",
    "weather_relative_humidity_2m_mean",
    "weather_precipitation_mean",
    "weather_wind_speed_10m_mean",
    "weather_cloud_cover_mean",
]

data["target_price"] = data["day_ahead_price_eur_mwh"]

# Keep the same rows and test period for every model version.
# HistGradientBoostingRegressor can handle NULL generation features.
model_data = data.dropna(
    subset=["target_price"] + price_calendar_features
).copy()

if len(model_data) < 1000:
    raise RuntimeError(
        f"Only {len(model_data):,} usable rows remain. "
        "Check the database data and timestamps."
    )

split_index = int(len(model_data) * 0.80)
train_data = model_data.iloc[:split_index]
test_data = model_data.iloc[split_index:]

if train_data.empty or test_data.empty:
    raise RuntimeError("The chronological train/test split failed.")

model_versions = {
    "price_history_calendar": price_calendar_features,
    "plus_actual_load": price_calendar_features + [
        "actual_load_mw",
    ],
    "plus_load_and_generation": (
        price_calendar_features
        + ["actual_load_mw"]
        + generation_features
    ),
    "plus_load_generation_weather": (
        price_calendar_features
        + ["actual_load_mw"]
        + generation_features
        + weather_features
    ),
}

results = []
baseline_mae = None
previous_mae = None

for model_name, features in model_versions.items():
    print(f"Training {model_name}...")

    model = HistGradientBoostingRegressor(
        max_iter=150,
        learning_rate=0.08,
        max_leaf_nodes=31,
        l2_regularization=1.0,
        random_state=42,
    )

    model.fit(
        train_data[features],
        train_data["target_price"],
    )

    predictions = model.predict(test_data[features])
    actual = test_data["target_price"]

    mae = mean_absolute_error(actual, predictions)
    rmse = np.sqrt(mean_squared_error(actual, predictions))

    if baseline_mae is None:
        baseline_mae = mae

    improvement_vs_baseline = (
        (baseline_mae - mae) / baseline_mae * 100
    )

    if previous_mae is None:
        improvement_vs_previous = 0.0
    else:
        improvement_vs_previous = (
            (previous_mae - mae) / previous_mae * 100
        )

    results.append(
        {
            "model": model_name,
            "feature_count": len(features),
            "train_rows": len(train_data),
            "test_rows": len(test_data),
            "mae_eur_mwh": mae,
            "rmse_eur_mwh": rmse,
            "mae_improvement_vs_baseline_pct": improvement_vs_baseline,
            "mae_improvement_vs_previous_pct": improvement_vs_previous,
            "test_start_utc": test_data["timestamp_utc"].iloc[0].isoformat(),
            "test_end_utc": test_data["timestamp_utc"].iloc[-1].isoformat(),
        }
    )

    print(
        f"  MAE={mae:.4f} EUR/MWh; "
        f"RMSE={rmse:.4f} EUR/MWh; "
        f"change vs baseline={improvement_vs_baseline:.2f}%"
    )

    previous_mae = mae

results_frame = pd.DataFrame(results)
results_frame.to_csv(
    output_file,
    index=False,
    encoding="utf-8-sig",
)

print(f"\nTraining rows: {len(train_data):,}")
print(f"Test rows: {len(test_data):,}")
print(
    "Test period: "
    f"{test_data['timestamp_utc'].iloc[0].isoformat()} to "
    f"{test_data['timestamp_utc'].iloc[-1].isoformat()}"
)
print(f"Results saved to: {output_file}")