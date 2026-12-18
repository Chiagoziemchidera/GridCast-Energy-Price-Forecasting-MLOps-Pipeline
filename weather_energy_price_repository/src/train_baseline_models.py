import json
from getpass import getpass
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import psycopg
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error


project_folder = Path(__file__).resolve().parent.parent
model_folder = project_folder / "models" / "one_hour_ahead"
model_folder.mkdir(parents=True, exist_ok=True)

password = getpass("PostgreSQL password for weather_admin: ")

connection_settings = {
    "host": "localhost",
    "port": 5434,
    "dbname": "weather_energy_dev",
    "user": "weather_admin",
    "password": password,
}

# Read the historical data from PostgreSQL.
with psycopg.connect(**connection_settings) as connection:
    with connection.cursor() as cursor:
        cursor.execute("SET TIME ZONE 'UTC';")

    data = pd.read_sql(
        """
        SELECT *
        FROM analytics.hourly_energy_weather
        ORDER BY timestamp_utc
        """,
        connection,
    )

data["timestamp_utc"] = pd.to_datetime(data["timestamp_utc"], utc=True)
data = data.set_index("timestamp_utc").sort_index()

series_names = list(data.columns)

# Keep only information available before the hour being predicted.
hour = data.index.hour
day_of_week = data.index.dayofweek
day_of_year = data.index.dayofyear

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

metrics = {}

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

    model = HistGradientBoostingRegressor(
        max_iter=100,
        learning_rate=0.08,
        max_leaf_nodes=31,
        l2_regularization=1.0,
        random_state=42,
    )
    model.fit(x_train, y_train)

    predictions = model.predict(x_test)

    metrics[series_name] = {
        "test_rows": int(len(test)),
        "model_mae": float(mean_absolute_error(y_test, predictions)),
        "model_rmse": float(
            np.sqrt(mean_squared_error(y_test, predictions))
        ),
        "lag_24_mae": float(
            mean_absolute_error(y_test, test["lag_24"])
        ),
        "lag_168_mae": float(
            mean_absolute_error(y_test, test["lag_168"])
        ),
        "test_start": test.index[0].isoformat(),
        "test_end": test.index[-1].isoformat(),
    }

    joblib.dump(
        {
            "model": model,
            "feature_names": feature_names,
            "series_name": series_name,
        },
        model_folder / f"{series_name}.joblib",
    )

    print(
        f"{series_name}: "
        f"model MAE={metrics[series_name]['model_mae']:.4f}, "
        f"24-hour lag MAE={metrics[series_name]['lag_24_mae']:.4f}, "
        f"168-hour lag MAE={metrics[series_name]['lag_168_mae']:.4f}"
    )

metrics_file = model_folder / "evaluation_metrics.json"
metrics_file.write_text(
    json.dumps(metrics, indent=2),
    encoding="utf-8",
)

print(f"\nSeries trained: {len(series_names)}")
print(f"Models saved in: {model_folder}")
print(f"Evaluation metrics saved to: {metrics_file}")