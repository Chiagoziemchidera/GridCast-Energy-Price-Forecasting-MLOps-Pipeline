import json
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import psycopg
from psycopg.types.json import Jsonb


project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

parameters = {
    "latitude": 52.52,
    "longitude": 13.405,
    "current": (
        "temperature_2m,relative_humidity_2m,precipitation,"
        "wind_speed_10m,cloud_cover"
    ),
    "hourly": (
        "temperature_2m,relative_humidity_2m,precipitation,"
        "wind_speed_10m,cloud_cover"
    ),
    "forecast_days": 7,
    "timezone": "Europe/Berlin",
    "timeformat": "iso8601",
}

url = "https://api.open-meteo.com/v1/forecast?" + urlencode(parameters)

with urlopen(url, timeout=30) as response:
    weather_data = json.load(response)

run_time = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
file_path = raw_folder / f"weather_berlin_{run_time}.json"
file_path.write_text(json.dumps(weather_data, indent=2), encoding="utf-8")

password = getpass("PostgreSQL password for weather_admin: ")

with psycopg.connect(
    host="localhost",
    port=5434,
    dbname="weather_energy_dev",
    user="weather_admin",
    password=password,
) as connection:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO raw.api_payloads
                (source_name, dataset_name, location_name, payload)
            VALUES (%s, %s, %s, %s)
            RETURNING payload_id;
            """,
            (
                "Open-Meteo",
                "current_and_hourly_forecast",
                "Berlin, Germany",
                Jsonb(weather_data),
            ),
        )
        payload_id = cursor.fetchone()[0]

print(f"Weather response saved to: {file_path}")
print(f"Hourly forecast records: {len(weather_data['hourly']['time'])}")
print(f"Saved to PostgreSQL as payload_id: {payload_id}")