import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import psycopg
from psycopg.types.json import Jsonb
from getpass import getpass
import os


project = Path(__file__).resolve().parent.parent

raw_folder = project / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

locations = {
    "Berlin": (52.52, 13.405),
    "Hamburg": (53.5511, 9.9937),
    "Cologne": (50.9375, 6.9603),
    "Frankfurt": (50.1109, 8.6821),
    "Leipzig": (51.3397, 12.3731),
    "Munich": (48.1351, 11.5820),
    "Stuttgart": (48.7758, 9.1829),
}

variables = [
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation",
    "wind_speed_10m",
    "wind_speed_100m",
    "cloud_cover",
    "shortwave_radiation",
]

fetched_at = datetime.now(timezone.utc)
stamp = fetched_at.strftime("%Y%m%dT%H%M%S%fZ")

settings = {
    "host": os.getenv("PGHOST", "localhost"),
    "port": int(os.getenv("PGPORT", "5434")),
    "dbname": os.getenv("PGDATABASE", "weather_energy_dev"),
    "user": os.getenv("PGUSER", "weather_admin"),
    "password": os.getenv("PGPASSWORD") or getpass("PostgreSQL password: "),
    "connect_timeout": 15,
}

responses = {}
forecast_rows = []

print("Fetching 14-day weather forecasts...", flush=True)

for city, (latitude, longitude) in locations.items():

    parameters = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": ",".join(variables),
        "forecast_days": 14,
        "timezone": "GMT",
    }

    url = (
        "https://api.open-meteo.com/v1/forecast?"
        + urlencode(parameters)
    )

    with urlopen(url, timeout=90) as response:
        payload = json.load(response)

    hourly = payload["hourly"]
    times = hourly["time"]

    responses[city] = payload

    for i, timestamp in enumerate(times):

        # Open-Meteo returns GMT timestamps without an offset.
        timestamp_utc = datetime.fromisoformat(
            timestamp
        ).replace(tzinfo=timezone.utc)

        forecast_rows.append(
            (
                city,
                timestamp_utc,
                *[
                    hourly[variable][i]
                    for variable in variables
                ],
            )
        )

    print(f"{city}: {len(times)} hourly forecasts", flush=True)


raw_file = raw_folder / f"weather_forecast_snapshot_{stamp}.json"

raw_file.write_text(
    json.dumps(
        {
            "fetched_at_utc": fetched_at.isoformat(),
            "locations": responses,
        },
        indent=2,
    ),
    encoding="utf-8",
)

print("\nSaving weather forecasts to PostgreSQL...", flush=True)

with psycopg.connect(**settings) as connection:
    with connection.cursor() as cursor:

        cursor.execute("""
            CREATE SCHEMA IF NOT EXISTS analytics;

            CREATE TABLE IF NOT EXISTS analytics.weather_forecast_runs (
                run_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                fetched_at_utc TIMESTAMPTZ NOT NULL,
                source_name TEXT NOT NULL,
                raw_file TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS analytics.weather_forecast_values (
                run_id BIGINT NOT NULL
                    REFERENCES analytics.weather_forecast_runs(run_id),
                location_name TEXT NOT NULL,
                timestamp_utc TIMESTAMPTZ NOT NULL,
                temperature_2m DOUBLE PRECISION,
                relative_humidity_2m DOUBLE PRECISION,
                precipitation DOUBLE PRECISION,
                wind_speed_10m DOUBLE PRECISION,
                wind_speed_100m DOUBLE PRECISION,
                cloud_cover DOUBLE PRECISION,
                shortwave_radiation DOUBLE PRECISION,
                PRIMARY KEY (run_id, location_name, timestamp_utc)
            );
        """)

        cursor.execute("""
            INSERT INTO analytics.weather_forecast_runs
                (fetched_at_utc, source_name, raw_file)
            VALUES (%s, %s, %s)
            RETURNING run_id
        """, (fetched_at, "Open-Meteo", str(raw_file)))

        run_id = cursor.fetchone()[0]

        cursor.executemany("""
            INSERT INTO analytics.weather_forecast_values (
                run_id,
                location_name,
                timestamp_utc,
                temperature_2m,
                relative_humidity_2m,
                precipitation,
                wind_speed_10m,
                wind_speed_100m,
                cloud_cover,
                shortwave_radiation
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s
            )
        """, [
            (run_id, *row)
            for row in forecast_rows
        ])

print("\nWeather forecast snapshot saved.")
print(f"Run ID: {run_id}")
print(f"Locations: {len(locations)}")
print(f"Hourly rows: {len(forecast_rows):,}")
print(f"Raw JSON: {raw_file}")