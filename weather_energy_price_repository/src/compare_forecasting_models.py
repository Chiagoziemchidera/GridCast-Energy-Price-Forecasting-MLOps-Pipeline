import csv
from getpass import getpass
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import psycopg
from sklearn.ensemble import (
    ExtraTreesRegressor,
    HistGradientBoostingRegressor,
    RandomForestRegressor,
)
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


project_folder = Path(__file__).resolve().parent.parent
output_folder = project_folder / "models" / "model_comparison"
best_model_folder = output_folder / "best_one_hour_ahead"
best_model_folder.mkdir(parents=True, exist_ok=True)

password = getpass("PostgreSQL password for weather_admin: ")

connection_settings = {
    "host": "localhost",
    "port": 5434,
    "dbname": "weather_energy_dev",
    "user": "weather_admin",
    "password": password,
}

# Read the database table without passing a raw psycopg connection
# to pandas' read_sql.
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

series_names = list(data.columns)

hour = data.index.hour
day_of_week = data.index.day_of_week
day_of_year = data.index.day_of_year

calendar_features = pd.DataFrame(
    {
        "hour_sin": np.sin(2 * np.pi * hour / 24),
        "hour_cos": np.cos(2 * np.pi * hour / 24),
        "weekday_sin": np.sin(2 * np.pi * day_of_week / 7),
        "weekday_cos": np.cos(2 * np.pi * day_of_week / 7),
        "year_day_sin": np.sin(2 * np.pi * day_of_year / 365.25),
        "year_day_cos": np.cos(2 * np.pi * day_of_year / 365.25),
    },
    index=data.index,
)

model_builders = {
    "HistGradientBoosting": lambda: HistGradientBoostingRegressor(
        max_iter=100,
        learning_rate=0.08,
        max_leaf_nodes=31,
        l2_regularization=1.0,
        random_state=42,
    ),
    "RandomForest": lambda: RandomForestRegressor(
        n_estimators=100,
        min_samples_leaf=3,
        n_jobs=-1,
        random_state=42,
    ),
    "ExtraTrees": lambda: ExtraTreesRegressor(
        n_estimators=100,
        min_samples_leaf=3,
        n_jobs=-1,
        random_state=42,
    ),
    "Ridge": lambda: make_pipeline(
        StandardScaler(),
        Ridge(alpha=10.0),
    ),
}

metric_rows = []
summary_rows = []

for series_name in series_names:
    values = pd.to_numeric(data[series_name], errors="coerce")

    features = pd.DataFrame(index=data.index)
    features["lag_1"] = values.shift(1)
    features["lag_24"] = values.shift(24)
    features["lag_168"] = values.shift(168)
    features["mean_previous_24h"] = values.shift(1).rolling(24).mean()
    features["mean_previous_168h"] = values.shift(1).rolling(168).mean()
    features = features.join(calendar_features)

    model_data = features.copy()
    model_data["target"] = values
    model_data = model_data.dropna()

    split_at = int(len(model_data) * 0.8)
    train = model_data.iloc[:split_at]
    test = model_data.iloc[split_at:]

    feature_names = list(features.columns)
    x_train = train[feature_names]
    y_train = train["target"]
    x_test = test[feature_names]
    y_test = test["target"]

    def save_metrics(method_name, predictions):
        return {
            "series_name": series_name,
            "method": method_name,
            "test_rows": len(test),
            "mae": mean_absolute_error(y_test, predictions),
            "rmse": np.sqrt(mean_squared_error(y_test, predictions)),
            "test_start": test.index[0].isoformat(),
            "test_end": test.index[-1].isoformat(),
        }

    metric_rows.append(save_metrics("Lag1", test["lag_1"]))
    metric_rows.append(save_metrics("Lag24", test["lag_24"]))
    metric_rows.append(save_metrics("Lag168", test["lag_168"]))

    best_method = None
    best_mae = float("inf")
    best_model = None

    for method_name, build_model in model_builders.items():
        model = build_model()
        model.fit(x_train, y_train)
        predictions = model.predict(x_test)

        result = save_metrics(method_name, predictions)
        metric_rows.append(result)

        if result["mae"] < best_mae:
            best_mae = result["mae"]
            best_method = method_name
            best_model = model

    joblib.dump(
        {
            "model": best_model,
            "feature_names": feature_names,
            "series_name": series_name,
            "method": best_method,
        },
        best_model_folder / f"{series_name}.joblib",
    )

    lag24_mae = mean_absolute_error(y_test, test["lag_24"])
    lag168_mae = mean_absolute_error(y_test, test["lag_168"])

    summary_rows.append(
        {
            "series_name": series_name,
            "best_ml_method": best_method,
            "best_ml_mae": best_mae,
            "lag24_mae": lag24_mae,
            "lag168_mae": lag168_mae,
            "test_rows": len(test),
        }
    )

    print(
        f"{series_name}: best ML={best_method} "
        f"(MAE {best_mae:.4f}); "
        f"Lag24 MAE={lag24_mae:.4f}; "
        f"Lag168 MAE={lag168_mae:.4f}"
    )

metrics_file = output_folder / "all_model_metrics.csv"
summary_file = output_folder / "best_model_by_series.csv"

with metrics_file.open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=metric_rows[0].keys())
    writer.writeheader()
    writer.writerows(metric_rows)

with summary_file.open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=summary_rows[0].keys())
    writer.writeheader()
    writer.writerows(summary_rows)

print(f"\nSeries compared: {len(series_names)}")
print(f"All comparison scores saved to: {metrics_file}")
print(f"Best method per series saved to: {summary_file}")
print(f"Best one-hour models saved in: {best_model_folder}")