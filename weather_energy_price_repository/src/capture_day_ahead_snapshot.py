import csv
import getpass
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

from datetime import datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb


# ============================================================
# 1. PROJECT SETTINGS
# ============================================================

project_folder = Path(__file__).resolve().parent.parent

raw_folder = project_folder / "data" / "raw"
processed_folder = project_folder / "data" / "processed"

raw_folder.mkdir(parents=True, exist_ok=True)
processed_folder.mkdir(parents=True, exist_ok=True)

api_url = "https://web-api.tp.entsoe.eu/api"

area_code = "10Y1001A1001A82H"
area_name = "Germany-Luxembourg"

berlin_timezone = ZoneInfo("Europe/Berlin")
quarter_hour = timedelta(minutes=15)


# ============================================================
# 2. DETERMINE TOMORROW'S DELIVERY DATE
# ============================================================

now_utc = datetime.now(timezone.utc)

delivery_date = (
    now_utc.astimezone(berlin_timezone).date()
    + timedelta(days=1)
)

delivery_start_local = datetime.combine(
    delivery_date,
    datetime_time.min,
    tzinfo=berlin_timezone,
)

delivery_end_local = datetime.combine(
    delivery_date + timedelta(days=1),
    datetime_time.min,
    tzinfo=berlin_timezone,
)

delivery_start_utc = delivery_start_local.astimezone(
    timezone.utc
)

delivery_end_utc = delivery_end_local.astimezone(
    timezone.utc
)

request_start = delivery_start_utc.strftime("%Y%m%d%H%M")
request_end = delivery_end_utc.strftime("%Y%m%d%H%M")

run_stamp = now_utc.strftime("%Y%m%dT%H%M%S%fZ")


# ============================================================
# 3. ENTSO-E API TOKEN
# ============================================================

token = os.environ.get("ENTSOE_API_TOKEN")

if not token:
    token = getpass.getpass(
        "Paste your ENTSO-E API token: "
    ).strip()

if not token:
    raise RuntimeError(
        "No ENTSO-E API token was provided."
    )


# ============================================================
# 4. POSTGRESQL CONNECTION SETTINGS
# ============================================================

db_settings = {
    "host": os.environ.get("PGHOST", "localhost"),
    "port": int(os.environ.get("PGPORT", "5434")),
    "dbname": os.environ.get(
        "PGDATABASE",
        "weather_energy_dev",
    ),
    "user": os.environ.get(
        "PGUSER",
        "weather_admin",
    ),
    "connect_timeout": 15,
}

db_password = os.environ.get("PGPASSWORD")

if not db_password:
    db_password = getpass.getpass(
        "PostgreSQL password: "
    )

db_settings["password"] = db_password


# ============================================================
# 5. XML HELPER FUNCTIONS
# ============================================================

def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def child_text(element, wanted_name):
    for child in element.iter():
        if (
            local_name(child.tag) == wanted_name
            and child.text
        ):
            return child.text.strip()

    return None


def parse_timestamp(value):
    if not value:
        raise ValueError(
            "An XML timestamp was missing."
        )

    parsed = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


def parse_resolution(value):
    match = re.fullmatch(
        r"PT(?:(\d+)H)?(?:(\d+)M)?",
        value or "",
    )

    if not match:
        raise ValueError(
            f"Unsupported ENTSO-E resolution: {value}"
        )

    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)

    duration = timedelta(
        hours=hours,
        minutes=minutes,
    )

    if (
        duration <= timedelta(0)
        or duration.total_seconds() % 900 != 0
    ):
        raise ValueError(
            "Resolution must be a positive multiple "
            f"of 15 minutes: {value}"
        )

    return duration


# ============================================================
# 6. FETCH ENTSO-E XML
# ============================================================

def fetch_xml(dataset_name, parameters):
    query = {
        **parameters,
        "securityToken": token,
        "periodStart": request_start,
        "periodEnd": request_end,
    }

    request = Request(
        api_url + "?" + urlencode(query),
        headers={
            "User-Agent": (
                "weather-energy-forecasting/1.0"
            )
        },
    )

    xml_text = None

    # Retry temporary network and server failures.
    for attempt in range(1, 4):

        try:
            with urlopen(
                request,
                timeout=120,
            ) as response:

                xml_text = response.read().decode(
                    "utf-8",
                    errors="replace",
                )

            break

        except HTTPError as error:

            if error.code in {
                429, 500, 502, 503, 504, 599
            } and attempt < 3:

                wait_seconds = attempt * 10

                print(
                    f"HTTP {error.code} for "
                    f"{dataset_name}. Retrying in "
                    f"{wait_seconds} seconds...",
                    flush=True,
                )

                time.sleep(wait_seconds)
                continue

            raise RuntimeError(
                f"ENTSO-E HTTP {error.code} "
                f"for {dataset_name}."
            ) from None

        except (URLError, TimeoutError, OSError):

            if attempt < 3:

                wait_seconds = attempt * 10

                print(
                    f"Network error for {dataset_name}. "
                    f"Retrying in {wait_seconds} seconds...",
                    flush=True,
                )

                time.sleep(wait_seconds)
                continue

            raise RuntimeError(
                f"Could not reach ENTSO-E "
                f"for {dataset_name}."
            ) from None

    if xml_text is None:
        raise RuntimeError(
            f"No response received for {dataset_name}."
        )

    # Preserve every response, including acknowledgements.
    file_path = raw_folder / (
        f"entsoe_{dataset_name}_"
        f"{delivery_date}_{run_stamp}.xml"
    )

    file_path.write_text(
        xml_text,
        encoding="utf-8",
    )

    try:
        root = ET.fromstring(xml_text)

    except ET.ParseError:
        raise RuntimeError(
            f"Invalid XML for {dataset_name}. "
            f"Response saved to {file_path}"
        ) from None

    print(
        f"Saved raw {dataset_name} response: "
        f"{file_path}"
    )

    # ENTSO-E may return an acknowledgement instead
    # of a forecast document when data is unavailable.
    if "Acknowledgement" in local_name(root.tag):

        reason = (
            child_text(root, "text")
            or child_text(root, "code")
            or "Unknown acknowledgement"
        )

        if "No matching data found" in reason:
            return None, xml_text, file_path, reason

        raise RuntimeError(
            f"ENTSO-E rejected {dataset_name}: "
            f"{reason}"
        )

    return root, xml_text, file_path, None


# ============================================================
# 7. EXPAND ENTSO-E PERIODS
# ============================================================

def expand_period(period, curve_type):

    interval = next(
        (
            child
            for child in period
            if local_name(child.tag) == "timeInterval"
        ),
        None,
    )

    if interval is None:
        raise ValueError(
            "A Period was missing its timeInterval."
        )

    period_start = parse_timestamp(
        child_text(interval, "start")
    )

    period_end = parse_timestamp(
        child_text(interval, "end")
    )

    resolution = parse_resolution(
        child_text(period, "resolution")
    )

    if period_end <= period_start:
        raise ValueError(
            "Invalid ENTSO-E period boundaries."
        )

    points = []

    for point in period:

        if local_name(point.tag) != "Point":
            continue

        position = child_text(point, "position")
        quantity = child_text(point, "quantity")

        if position is not None and quantity is not None:

            points.append(
                (
                    int(position),
                    float(quantity),
                )
            )

    points.sort(key=lambda item: item[0])

    positions = [position for position, _ in points]

    if len(positions) != len(set(positions)):
        raise ValueError(
            "Duplicate positions found in ENTSO-E period."
        )

    total_positions = int(
        (period_end - period_start).total_seconds()
        / resolution.total_seconds()
    )

    expanded = {}

    for index, (position, value) in enumerate(points):

        if position < 1 or position > total_positions:
            raise ValueError(
                f"Invalid point position: {position}"
            )

        block_start = (
            period_start
            + (position - 1) * resolution
        )

        if curve_type == "A01":

            block_end = block_start + resolution

        elif curve_type == "A03":

            if index + 1 < len(points):

                next_position = points[index + 1][0]

                block_end = (
                    period_start
                    + (next_position - 1) * resolution
                )

            else:
                block_end = period_end

        else:
            raise ValueError(
                f"Unsupported curve type: {curve_type}"
            )

        timestamp = block_start

        while (
            timestamp < block_end
            and timestamp < period_end
        ):

            if (
                delivery_start_utc
                <= timestamp
                < delivery_end_utc
            ):
                expanded[timestamp] = value

            timestamp += quarter_hour

    return expanded


# ============================================================
# 8. EXTRACT FORECAST SERIES
# ============================================================

def extract_forecast(root, dataset_name, matcher):

    metadata = {
        "document_type": local_name(root.tag),
        "document_mrid": child_text(root, "mRID"),
        "revision_number": child_text(
            root,
            "revisionNumber",
        ),
        "document_created_at": child_text(
            root,
            "createdDateTime",
        ),
        "process_type": child_text(
            root,
            "process.processType",
        ),
        "matched_series": [],
    }

    values = {}

    for series in root.iter():

        if local_name(series.tag) != "TimeSeries":
            continue

        series_metadata = {
            "business_type": child_text(
                series,
                "businessType",
            ),
            "psr_type": child_text(
                series,
                "psrType",
            ),
            "curve_type": child_text(
                series,
                "curveType",
            ),
            "series_mrid": child_text(
                series,
                "mRID",
            ),
            "in_domain": child_text(
                series,
                "in_Domain.mRID",
            ),
            "out_domain": child_text(
                series,
                "out_Domain.mRID",
            ),
            "quantity_unit": child_text(
                series,
                "quantity_Measure_Unit.name",
            ),
        }

        if not matcher(series_metadata):
            continue

        metadata["matched_series"].append(
            series_metadata
        )

        for period in series:

            if local_name(period.tag) != "Period":
                continue

            period_values = expand_period(
                period,
                series_metadata["curve_type"],
            )

            for timestamp, value in period_values.items():

                previous = values.get(timestamp)

                if (
                    previous is not None
                    and previous != value
                ):
                    raise ValueError(
                        f"Conflicting {dataset_name} "
                        f"values at {timestamp}."
                    )

                values[timestamp] = value

    return values, metadata


# ============================================================
# 9. FORECAST REQUEST DEFINITIONS
# ============================================================

requests = {

    "load": {
        "dataset_name": "day_ahead_load_forecast",

        "parameters": {
            "documentType": "A65",
            "processType": "A01",
            "outBiddingZone_Domain": area_code,
        },
    },

    "wind_solar": {
        "dataset_name": "day_ahead_wind_solar_forecast",

        "parameters": {
            "documentType": "A69",
            "processType": "A01",
            "in_Domain": area_code,
        },
    },

    "aggregated_generation": {
        "dataset_name": (
            "day_ahead_aggregated_generation_forecast"
        ),

        "parameters": {
            "documentType": "A71",
            "processType": "A01",
            "in_Domain": area_code,
        },
    },
}


forecast_values = {

    "day_ahead_load_forecast_mw": {},

    "day_ahead_total_generation_forecast_mw": {},

    "solar_generation_forecast_mw": {},

    "wind_offshore_forecast_mw": {},

    "wind_onshore_forecast_mw": {},
}

document_metadata = {}
raw_documents = {}


# ============================================================
# 10. FETCH AVAILABLE FORECASTS
# ============================================================

print(f"Delivery date in Germany: {delivery_date}")

print(
    f"Delivery period UTC: "
    f"{delivery_start_utc} to {delivery_end_utc}"
)

print(
    "Fetching three day-ahead forecast documents...",
    flush=True,
)


for key, config in requests.items():

    dataset_name = config["dataset_name"]

    root, xml_text, file_path, unavailable_reason = (
        fetch_xml(
            dataset_name,
            config["parameters"],
        )
    )

    # Keep the raw response even if no forecast
    # has been published for the requested date.
    raw_documents[key] = {
        "dataset_name": dataset_name,
        "xml_text": xml_text,
        "file_path": str(file_path),
    }

    # IMPORTANT
    # Continue collecting the other datasets if this
    # particular forecast is temporarily unavailable.
    if root is None:

        document_metadata[dataset_name] = {
            "status": "unavailable",
            "reason": unavailable_reason,
        }

        print(
            f"Not yet available: {dataset_name}. "
            "Continuing with available forecasts.",
            flush=True,
        )

        time.sleep(1)
        continue

    # --------------------------------------------------------
    # WIND AND SOLAR FORECASTS
    # --------------------------------------------------------

    if key == "wind_solar":

        mappings = {
            "B16": "solar_generation_forecast_mw",

            "B18": "wind_offshore_forecast_mw",

            "B19": "wind_onshore_forecast_mw",
        }

        for psr_type, column in mappings.items():

            values, metadata = extract_forecast(
                root,
                column,
                lambda m, wanted=psr_type: (
                    m["psr_type"] == wanted
                ),
            )

            forecast_values[column] = values

            metadata["status"] = (
                "available"
                if values
                else "unavailable"
            )

            document_metadata[column] = metadata

            print(
                f"  {column}: "
                f"{len(values)} quarter-hour intervals; "
                f"revision="
                f"{metadata['revision_number']}; "
                f"document_created="
                f"{metadata['document_created_at']}"
            )

    # --------------------------------------------------------
    # LOAD FORECAST
    # --------------------------------------------------------

    elif key == "load":

        values, metadata = extract_forecast(
            root,
            dataset_name,
            lambda m: m["business_type"] == "A04",
        )

        column = "day_ahead_load_forecast_mw"

        forecast_values[column] = values

        metadata["status"] = (
            "available"
            if values
            else "unavailable"
        )

        document_metadata[column] = metadata

        print(
            f"  {column}: "
            f"{len(values)} quarter-hour intervals; "
            f"revision={metadata['revision_number']}; "
            f"document_created="
            f"{metadata['document_created_at']}"
        )

    # --------------------------------------------------------
    # TOTAL GENERATION FORECAST
    # --------------------------------------------------------

    elif key == "aggregated_generation":

        values, metadata = extract_forecast(
            root,
            dataset_name,
            lambda m: m["business_type"] == "A01",
        )

        column = (
            "day_ahead_total_generation_forecast_mw"
        )

        forecast_values[column] = values

        metadata["status"] = (
            "available"
            if values
            else "unavailable"
        )

        document_metadata[column] = metadata

        print(
            f"  {column}: "
            f"{len(values)} quarter-hour intervals; "
            f"revision={metadata['revision_number']}; "
            f"document_created="
            f"{metadata['document_created_at']}"
        )

    time.sleep(1)


# ============================================================
# 11. BUILD EXPECTED TIMESTAMPS
# ============================================================

expected_timestamps = []

timestamp = delivery_start_utc

while timestamp < delivery_end_utc:

    expected_timestamps.append(timestamp)

    timestamp += quarter_hour


available_count = sum(
    len(values)
    for values in forecast_values.values()
)

if available_count == 0:

    raise RuntimeError(
        "No forecast values were available. "
        "Raw responses were saved. Retry later."
    )


# ============================================================
# 12. SAVE CSV
# ============================================================

csv_columns = [
    "snapshot_fetched_at_utc",
    "delivery_date_local",
    "timestamp_utc",
    *forecast_values.keys(),
]

csv_path = processed_folder / (
    f"day_ahead_forecasts_{delivery_date}"
    f"_fetched_{run_stamp}.csv"
)

with csv_path.open(
    "w",
    newline="",
    encoding="utf-8",
) as file:

    writer = csv.DictWriter(
        file,
        fieldnames=csv_columns,
    )

    writer.writeheader()

    for timestamp in expected_timestamps:

        row = {
            "snapshot_fetched_at_utc": (
                now_utc.isoformat()
            ),

            "delivery_date_local": (
                delivery_date.isoformat()
            ),

            "timestamp_utc": (
                timestamp.isoformat()
            ),
        }

        for column, values in forecast_values.items():

            # Blank means the source did not provide
            # a value for this interval.
            row[column] = values.get(
                timestamp,
                "",
            )

        writer.writerow(row)


print(f"\nCSV saved to: {csv_path}")


# ============================================================
# 13. CREATE POSTGRESQL TABLES IF NEEDED
# ============================================================

create_tables_sql = """

CREATE SCHEMA IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS
analytics.entsoe_forecast_snapshot_runs (

    snapshot_id BIGINT
        GENERATED ALWAYS AS IDENTITY
        PRIMARY KEY,

    fetched_at_utc TIMESTAMPTZ NOT NULL,

    delivery_date_local DATE NOT NULL,

    area_code TEXT NOT NULL,

    period_start_utc TIMESTAMPTZ NOT NULL,

    period_end_utc TIMESTAMPTZ NOT NULL,

    document_metadata JSONB NOT NULL,

    raw_payload_ids JSONB NOT NULL

);


CREATE TABLE IF NOT EXISTS
analytics.entsoe_forecast_snapshot_values (

    snapshot_id BIGINT NOT NULL

        REFERENCES
        analytics.entsoe_forecast_snapshot_runs(
            snapshot_id
        )

        ON DELETE CASCADE,

    timestamp_utc TIMESTAMPTZ NOT NULL,

    day_ahead_load_forecast_mw
        DOUBLE PRECISION,

    day_ahead_total_generation_forecast_mw
        DOUBLE PRECISION,

    solar_generation_forecast_mw
        DOUBLE PRECISION,

    wind_offshore_forecast_mw
        DOUBLE PRECISION,

    wind_onshore_forecast_mw
        DOUBLE PRECISION,

    PRIMARY KEY (
        snapshot_id,
        timestamp_utc
    )

);

"""


# ============================================================
# 14. SAVE RAW XML AND FORECAST SNAPSHOT
# ============================================================

try:

    print(
        "\nConnecting to PostgreSQL...",
        flush=True,
    )

    with psycopg.connect(
        **db_settings
    ) as connection:

        with connection.cursor() as cursor:

            cursor.execute(
                create_tables_sql
            )

            raw_payload_ids = {}

            # Save raw ENTSO-E responses.
            for key, document in raw_documents.items():

                cursor.execute(
                    """
                    INSERT INTO raw.api_payloads (

                        source_name,

                        dataset_name,

                        location_name,

                        request_start,

                        request_end,

                        fetched_at,

                        payload

                    )

                    VALUES (
                        %s, %s, %s,
                        %s, %s, %s, %s
                    )

                    RETURNING payload_id
                    """,

                    (
                        "ENTSO-E",

                        document["dataset_name"],

                        area_name,

                        delivery_date,

                        delivery_date,

                        now_utc,

                        Jsonb({
                            "format": "xml",

                            "file_path": (
                                document["file_path"]
                            ),

                            "xml": (
                                document["xml_text"]
                            ),
                        }),
                    ),
                )

                raw_payload_ids[key] = (
                    cursor.fetchone()[0]
                )

            # Save snapshot run metadata.
            cursor.execute(
                """
                INSERT INTO
                analytics.entsoe_forecast_snapshot_runs (

                    fetched_at_utc,

                    delivery_date_local,

                    area_code,

                    period_start_utc,

                    period_end_utc,

                    document_metadata,

                    raw_payload_ids

                )

                VALUES (
                    %s, %s, %s,
                    %s, %s, %s, %s
                )

                RETURNING snapshot_id
                """,

                (
                    now_utc,

                    delivery_date,

                    area_code,

                    delivery_start_utc,

                    delivery_end_utc,

                    Jsonb(document_metadata),

                    Jsonb(raw_payload_ids),
                ),
            )

            snapshot_id = cursor.fetchone()[0]

            interval_rows = []

            for timestamp in expected_timestamps:

                interval_rows.append(

                    (
                        snapshot_id,

                        timestamp,

                        forecast_values[
                            "day_ahead_load_forecast_mw"
                        ].get(timestamp),

                        forecast_values[
                            "day_ahead_total_generation_forecast_mw"
                        ].get(timestamp),

                        forecast_values[
                            "solar_generation_forecast_mw"
                        ].get(timestamp),

                        forecast_values[
                            "wind_offshore_forecast_mw"
                        ].get(timestamp),

                        forecast_values[
                            "wind_onshore_forecast_mw"
                        ].get(timestamp),
                    )

                )

            # Save every expected interval.
            # Missing forecasts become PostgreSQL NULL.
            cursor.executemany(
                """
                INSERT INTO
                analytics.entsoe_forecast_snapshot_values (

                    snapshot_id,

                    timestamp_utc,

                    day_ahead_load_forecast_mw,

                    day_ahead_total_generation_forecast_mw,

                    solar_generation_forecast_mw,

                    wind_offshore_forecast_mw,

                    wind_onshore_forecast_mw

                )

                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s
                )
                """,

                interval_rows,
            )

    print(
        "\nPostgreSQL transaction committed."
    )

except psycopg.Error as error:

    print(
        "\nPostgreSQL save failed."
    )

    print(
        "The raw XML and CSV files were "
        "still saved locally."
    )

    print(
        f"Database error: {error}"
    )

    sys.exit(1)


# ============================================================
# 15. FINAL COLLECTION SUMMARY
# ============================================================

print("\n" + "=" * 60)

print("ENTSO-E FORECAST SNAPSHOT COLLECTION COMPLETE")

print("=" * 60)

print(f"Snapshot ID: {snapshot_id}")

print(f"Delivery date: {delivery_date}")

print(f"Fetched at UTC: {now_utc}")

print(
    f"Expected intervals: "
    f"{len(expected_timestamps)}"
)

print("\nForecast availability:")

for column, values in forecast_values.items():

    count = len(values)

    expected = len(expected_timestamps)

    if count == 0:

        status = "UNAVAILABLE"

    elif count < expected:

        status = "PARTIAL"

    else:

        status = "COMPLETE"

    print(
        f"  {column}: "
        f"{count}/{expected} [{status}]"
    )

print(f"\nCSV saved to: {csv_path}")

print(
    "\nDatabase tables:\n"
    "  analytics.entsoe_forecast_snapshot_runs\n"
    "  analytics.entsoe_forecast_snapshot_values\n"
    "  raw.api_payloads"
)

print(
    "\nExisting snapshots have been preserved."
)

print(
    "Missing forecast values are stored as NULL."
)