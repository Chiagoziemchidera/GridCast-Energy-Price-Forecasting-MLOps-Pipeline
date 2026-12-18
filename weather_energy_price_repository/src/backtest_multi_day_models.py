import csv
from getpass import getpass
from pathlib import Path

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
output_folder = project_folder / "models" / "multi_horizon_backtest"
output_folder.mkdir(parents=True, exist_ok=True)

password = getpass("PostgreSQL password for weather_admin: ")

connection_settings = {
    "host": "localhost",
    "port": 5434,
    "dbname": "weather_energy_dev",
    "user": "weather_admin",
    "password": password,
}

print("Reading hourly data from PostgreSQL...", flush=True)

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
        n_jobs=1,
        random_state=42,
    ),
    "ExtraTrees": lambda: ExtraTreesRegressor(
        n_estimators=100,
        min_samples_leaf=3,
        n_jobs=1,
        random_state=42,
    ),
    "Ridge": lambda: make_pipeline(
        StandardScaler(),
        Ridge(alpha=10.0),
    ),
}

baseline_names = ["Lag1", "Lag24", "Lag168"]
horizons_days = [7, 14]
max_horizon = max(horizons_days) * 24

# Use forecast origins roughly 90 days apart to reduce the runtime.
origin_step = 90 * 24

summary_rows = []
total_series = len(data.columns)

for series_number, series_name in enumerate(data.columns, start=1):
    print(
        f"\nPreparing series {series_number}/{total_series}: {series_name}",
        flush=True,
    )

    values = pd.to_numeric(data[series_name], errors="coerce")

    # Features for one-hour-ahead training.
    features = pd.DataFrame(index=data.index)
    features["lag_1"] = values.shift(1)
    features["lag_24"] = values.shift(24)
    features["lag_168"] = values.shift(168)
    features["mean_previous_24h"] = values.shift(1).rolling(24).mean()
    features["mean_previous_168h"] = values.shift(1).rolling(168).mean()

    hour = data.index.hour
    weekday = data.index.day_of_week
    year_day = data.index.day_of_year

    features["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    features["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    features["weekday_sin"] = np.sin(2 * np.pi * weekday / 7)
    features["weekday_cos"] = np.cos(2 * np.pi * weekday / 7)
    features["year_day_sin"] = np.sin(2 * np.pi * year_day / 365.25)
    features["year_day_cos"] = np.cos(2 * np.pi * year_day / 365.25)

    supervised = features.copy()
    supervised["target"] = values
    supervised = supervised.dropna()

    split_at = int(len(supervised) * 0.8)
    train = supervised.iloc[:split_at]
    first_test_timestamp = supervised.index[split_at]
    first_test_index = data.index.get_loc(first_test_timestamp)

    feature_names = list(features.columns)
    x_train = train[feature_names]
    y_train = train["target"]

    fitted_models = {}

    for method_name, build_model in model_builders.items():
        print(f"  Fitting {method_name}...", flush=True)
        model = build_model()
        model.fit(x_train, y_train)
        fitted_models[method_name] = model

    origin_indices = list(
        range(
            first_test_index,
            len(data) - max_horizon + 1,
            origin_step,
        )
    )

    if not origin_indices:
        raise ValueError(
            f"No complete 14-day test window found for {series_name}."
        )

    print(
        f"  Forecasting from {len(origin_indices)} origins...",
        flush=True,
    )

    methods = list(model_builders) + baseline_names

    actual_by_lead = {
        lead: [] for lead in range(1, max_horizon + 1)
    }
    predictions_by_method = {
        method: {
            lead: [] for lead in range(1, max_horizon + 1)
        }
        for method in methods
    }

    for origin_number, origin_index in enumerate(origin_indices, start=1):
        print(
            f"    Forecast origin {origin_number}/{len(origin_indices)}",
            flush=True,
        )

        actual_path = values.iloc[
            origin_index : origin_index + max_horizon
        ].to_numpy()

        # Start each forecast from the actual values available at its origin.
        histories = {
            method: values.iloc[:origin_index].astype(float).tolist()
            for method in methods
        }

        for step in range(max_horizon):
            forecast_timestamp = data.index[origin_index + step]
            lead = step + 1

            hour_value = forecast_timestamp.hour
            weekday_value = forecast_timestamp.day_of_week
            year_day_value = forecast_timestamp.day_of_year

            for method in methods:
                history = histories[method]

                if method == "Lag1":
                    prediction = history[-1]
                elif method == "Lag24":
                    prediction = history[-24]
                elif method == "Lag168":
                    prediction = history[-168]
                else:
                    feature_row = {
                        "lag_1": history[-1],
                        "lag_24": history[-24],
                        "lag_168": history[-168],
                        "mean_previous_24h": float(
                            np.mean(history[-24:])
                        ),
                        "mean_previous_168h": float(
                            np.mean(history[-168:])
                        ),
                        "hour_sin": np.sin(
                            2 * np.pi * hour_value / 24
                        ),
                        "hour_cos": np.cos(
                            2 * np.pi * hour_value / 24
                        ),
                        "weekday_sin": np.sin(
                            2 * np.pi * weekday_value / 7
                        ),
                        "weekday_cos": np.cos(
                            2 * np.pi * weekday_value / 7
                        ),
                        "year_day_sin": np.sin(
                            2 * np.pi * year_day_value / 365.25
                        ),
                        "year_day_cos": np.cos(
                            2 * np.pi * year_day_value / 365.25
                        ),
                    }

                    model_input = pd.DataFrame(
                        [feature_row],
                        columns=feature_names,
                    )
                    prediction = fitted_models[method].predict(
                        model_input
                    )[0]

                prediction = float(prediction)
                history.append(prediction)
                predictions_by_method[method][lead].append(prediction)

            actual_by_lead[lead].append(float(actual_path[step]))

    # Score the first 7 days and first 14 days of each forecast.
    for horizon_days in horizons_days:
        horizon_hours = horizon_days * 24

        actual_values = np.array(
            [
                actual
                for lead in range(1, horizon_hours + 1)
                for actual in actual_by_lead[lead]
            ]
        )

        for method in methods:
            predicted_values = np.array(
                [
                    prediction
                    for lead in range(1, horizon_hours + 1)
                    for prediction in predictions_by_method[method][lead]
                ]
            )

            summary_rows.append(
                {
                    "series_name": series_name,
                    "method": method,
                    "horizon_days": horizon_days,
                    "forecast_origins": len(origin_indices),
                    "scored_hours": len(actual_values),
                    "mae": mean_absolute_error(
                        actual_values,
                        predicted_values,
                    ),
                    "rmse": np.sqrt(
                        mean_squared_error(
                            actual_values,
                            predicted_values,
                        )
                    ),
                }
            )

summary_file = output_folder / "multi_day_metrics.csv"

with summary_file.open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(
        file,
        fieldnames=summary_rows[0].keys(),
    )
    writer.writeheader()
    writer.writerows(summary_rows)

print(f"\nSeries evaluated: {total_series}")
print(f"Results saved to: {summary_file}")