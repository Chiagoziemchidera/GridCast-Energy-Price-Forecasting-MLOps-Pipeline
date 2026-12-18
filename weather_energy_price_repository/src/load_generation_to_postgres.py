import csv
import getpass
import os
import re
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg import sql


project_folder = Path(__file__).resolve().parent.parent
csv_file = (
    project_folder
    / "data"
    / "processed"
    / "actual_generation_by_type_hourly_2020-01-01_to_2026-12-10.csv"
)

table_name = "hourly_generation_by_type"

if not csv_file.exists():
    raise FileNotFoundError(f"Could not find the CSV file: {csv_file}")

# Use an environment variable if one is already set. Otherwise, ask for the
# password without displaying it as you type.
db_password = os.getenv("WEATHER_DB_PASSWORD")
if not db_password:
    db_password = getpass.getpass("PostgreSQL password for weather_admin: ")

connection_settings = {
    "host": os.getenv("WEATHER_DB_HOST", "localhost"),
    "port": int(os.getenv("WEATHER_DB_PORT", "5434")),
    "dbname": os.getenv("WEATHER_DB_NAME", "weather_energy_dev"),
    "user": os.getenv("WEATHER_DB_USER", "weather_admin"),
    "password": db_password,
    "connect_timeout": 15,
}

with csv_file.open("r", newline="", encoding="utf-8-sig") as file:
    reader = csv.DictReader(file)
    columns = reader.fieldnames

    if not columns or "timestamp_utc" not in columns:
        raise ValueError("The CSV must contain a timestamp_utc column.")

    generation_columns = [
        column for column in columns
        if column != "timestamp_utc"
    ]

    invalid_columns = [
        column for column in generation_columns
        if not re.fullmatch(r"B\d{2}_mw", column)
    ]

    if invalid_columns:
        raise ValueError(
            f"Unexpected generation columns in the CSV: {invalid_columns}"
        )

    if not generation_columns:
        raise ValueError("No generation columns were found in the CSV.")

    column_definitions = sql.SQL(", ").join(
        sql.SQL("{} DOUBLE PRECISION").format(sql.Identifier(column))
        for column in generation_columns
    )

    create_table_sql = sql.SQL(
        """
        CREATE TABLE IF NOT EXISTS analytics.{} (
            timestamp_utc TIMESTAMPTZ PRIMARY KEY,
            {}
        )
        """
    ).format(
        sql.Identifier(table_name),
        column_definitions,
    )

    copy_columns = sql.SQL(", ").join(
        sql.Identifier(column)
        for column in columns
    )

    copy_sql = sql.SQL(
        "COPY analytics.{} ({}) FROM STDIN"
    ).format(
        sql.Identifier(table_name),
        copy_columns,
    )

    row_count = 0

    with psycopg.connect(**connection_settings) as connection:
        with connection.cursor() as cursor:
            cursor.execute(create_table_sql)

            # Replace this table's contents with the current CSV.
            cursor.execute(
                sql.SQL("TRUNCATE TABLE analytics.{}").format(
                    sql.Identifier(table_name)
                )
            )

            with cursor.copy(copy_sql) as copy:
                for row in reader:
                    timestamp = datetime.fromisoformat(row["timestamp_utc"])

                    generation_values = [
                        None if row[column] == "" else float(row[column])
                        for column in generation_columns
                    ]

                    copy.write_row((timestamp, *generation_values))
                    row_count += 1

            null_counts_sql = sql.SQL(
                "SELECT {} FROM analytics.{}"
            ).format(
                sql.SQL(", ").join(
                    sql.SQL("COUNT(*) FILTER (WHERE {} IS NULL)").format(
                        sql.Identifier(column)
                    )
                    for column in generation_columns
                ),
                sql.Identifier(table_name),
            )

            cursor.execute(
                sql.SQL(
                    """
                    SELECT
                        COUNT(*),
                        to_char(
                            MIN(timestamp_utc) AT TIME ZONE 'UTC',
                            'YYYY-MM-DD"T"HH24:MI:SS'
                        ),
                        to_char(
                            MAX(timestamp_utc) AT TIME ZONE 'UTC',
                            'YYYY-MM-DD"T"HH24:MI:SS'
                        )
                    FROM analytics.{}
                    """
                ).format(sql.Identifier(table_name))
            )
            database_count, first_timestamp, last_timestamp = cursor.fetchone()

            cursor.execute(null_counts_sql)
            null_counts = cursor.fetchone()

print(f"CSV rows loaded: {row_count:,}")
print(f"Database rows: {database_count:,}")
print(f"First timestamp UTC: {first_timestamp}+00:00")
print(f"Last timestamp UTC:  {last_timestamp}+00:00")
print(f"Table: analytics.{table_name}")

print("\nBlank values retained as database NULLs:")
for column, null_count in zip(generation_columns, null_counts):
    print(f"  {column}: {null_count:,}")