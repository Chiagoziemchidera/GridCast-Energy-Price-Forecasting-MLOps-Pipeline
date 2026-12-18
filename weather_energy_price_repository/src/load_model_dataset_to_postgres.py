import csv
from getpass import getpass
from pathlib import Path

import psycopg


project_folder = Path(__file__).resolve().parent.parent
csv_file = (
    project_folder
    / "data"
    / "processed"
    / "weather_energy_hourly_2020-01-01_to_2026-12-10.csv"
)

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

columns = [
    "timestamp_utc",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
]

for city in cities:
    for variable in weather_variables:
        columns.append(f"{city}_{variable}")

columns = columns[:3] + sorted(columns[3:])
weather_columns = columns[3:]

column_definitions = [
    "timestamp_utc TIMESTAMPTZ PRIMARY KEY",
    "actual_load_mw DOUBLE PRECISION NOT NULL",
    "day_ahead_price_eur_mwh DOUBLE PRECISION NOT NULL",
]

column_definitions.extend(
    f"{column} DOUBLE PRECISION NOT NULL"
    for column in weather_columns
)

columns_sql = ", ".join(columns)
definitions_sql = ",\n    ".join(column_definitions)
update_sql = ", ".join(
    f"{column} = EXCLUDED.{column}"
    for column in columns
    if column != "timestamp_utc"
)

if not csv_file.exists():
    raise FileNotFoundError(f"Combined CSV not found: {csv_file}")

with csv_file.open("r", encoding="utf-8-sig", newline="") as file:
    reader = csv.DictReader(file)
    csv_columns = reader.fieldnames or []

if csv_columns != columns:
    raise ValueError(
        "The CSV columns do not match the expected dataset columns.\n"
        f"Expected: {columns}\n"
        f"Found: {csv_columns}"
    )

password = getpass("PostgreSQL password for weather_admin: ")

connection_settings = {
    "host": "localhost",
    "port": 5434,
    "dbname": "weather_energy_dev",
    "user": "weather_admin",
    "password": password,
}

create_table_sql = f"""
CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS analytics.hourly_energy_weather (
    {definitions_sql}
);
"""

copy_sql = f"""
COPY staging_hourly_energy_weather ({columns_sql})
FROM STDIN WITH (FORMAT CSV, HEADER TRUE);
"""

upsert_sql = f"""
INSERT INTO analytics.hourly_energy_weather ({columns_sql})
SELECT {columns_sql}
FROM staging_hourly_energy_weather
ON CONFLICT (timestamp_utc)
DO UPDATE SET {update_sql};
"""

with psycopg.connect(**connection_settings) as connection:
    with connection.cursor() as cursor:
        cursor.execute(create_table_sql)

        cursor.execute("""
            CREATE TEMP TABLE staging_hourly_energy_weather
            (LIKE analytics.hourly_energy_weather INCLUDING DEFAULTS)
            ON COMMIT DROP;
        """)

        with csv_file.open(
            "r", encoding="utf-8-sig", newline=""
        ) as source_file:
            with cursor.copy(copy_sql) as copy:
                for line in source_file:
                    copy.write(line)

        cursor.execute(upsert_sql)

        cursor.execute("""
            SELECT
                COUNT(*),
                MIN(timestamp_utc),
                MAX(timestamp_utc)
            FROM analytics.hourly_energy_weather;
        """)
        row_count, first_timestamp, last_timestamp = cursor.fetchone()

print(f"Rows in database table: {row_count:,}")
print(f"First timestamp: {first_timestamp}")
print(f"Last timestamp:  {last_timestamp}")
print("Table: analytics.hourly_energy_weather")