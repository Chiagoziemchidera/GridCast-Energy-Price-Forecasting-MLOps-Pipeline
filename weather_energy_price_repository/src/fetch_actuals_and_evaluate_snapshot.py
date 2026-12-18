import argparse
import getpass
import math
import os
import sys
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb


# ============================================================
# SETTINGS
# ============================================================

PROJECT = Path(__file__).resolve().parent.parent
RAW = PROJECT / "data" / "raw"

BERLIN = ZoneInfo("Europe/Berlin")
UTC = timezone.utc

AREA = "10Y1001A1001A82H"
STEP = timedelta(minutes=15)

FORECAST_COLUMNS = [
    "day_ahead_load_forecast_mw",
    "day_ahead_total_generation_forecast_mw",
    "solar_generation_forecast_mw",
    "wind_offshore_forecast_mw",
    "wind_onshore_forecast_mw",
]

ACTUAL_COLUMNS = [
    "actual_load_mw",
    "actual_total_generation_mw",
    "actual_solar_generation_mw",
    "actual_wind_offshore_mw",
    "actual_wind_onshore_mw",
]

# Total generation is excluded until its definition is verified.
COMPARISONS = {
    "day_ahead_load_forecast_mw": "actual_load_mw",
    "solar_generation_forecast_mw": "actual_solar_generation_mw",
    "wind_offshore_forecast_mw": "actual_wind_offshore_mw",
    "wind_onshore_forecast_mw": "actual_wind_onshore_mw",
}


# ============================================================
# XML HELPERS
# ============================================================

def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def direct_text(element, name):
    for child in element:
        if local_name(child.tag) == name:
            return (child.text or "").strip() or None
    return None


def field_text(element, name):
    # Domain and production-type fields can be nested.
    for child in element.iter():
        if local_name(child.tag) == name:
            return (child.text or "").strip() or None
    return None


def parse_timestamp(value):
    if not value:
        raise ValueError("Missing XML timestamp.")

    result = datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )

    if result.tzinfo is None:
        raise ValueError("XML timestamp has no timezone.")

    return result.astimezone(UTC)


def parse_resolution(value):
    import re

    match = re.fullmatch(
        r"PT(?:(\d+)H)?(?:(\d+)M)?",
        value or "",
    )

    if not match:
        raise ValueError(f"Unsupported resolution: {value}")

    resolution = timedelta(
        hours=int(match.group(1) or 0),
        minutes=int(match.group(2) or 0),
    )

    if (
        resolution <= timedelta(0)
        or resolution.total_seconds() % 900 != 0
    ):
        raise ValueError(f"Invalid resolution: {value}")

    return resolution


# ============================================================
# EXPAND SOURCE PERIODS TO 15-MINUTE INTERVALS
# ============================================================

def expand_period(period, curve_type, start, end):
    interval = next(
        (
            child for child in period
            if local_name(child.tag) == "timeInterval"
        ),
        None,
    )

    if interval is None:
        raise ValueError("Missing period time interval.")

    period_start = parse_timestamp(
        direct_text(interval, "start")
    )

    period_end = parse_timestamp(
        direct_text(interval, "end")
    )

    resolution = parse_resolution(
        direct_text(period, "resolution")
    )

    duration = period_end - period_start

    if (
        duration <= timedelta(0)
        or duration.total_seconds()
        % resolution.total_seconds() != 0
    ):
        raise ValueError("Invalid source period boundaries.")

    slots = int(
        duration.total_seconds()
        / resolution.total_seconds()
    )

    points = []

    for point in period:
        if local_name(point.tag) != "Point":
            continue

        position = direct_text(point, "position")
        quantity = direct_text(point, "quantity")

        if position is None or quantity is None:
            continue

        position = int(position)
        quantity = float(quantity)

        if not 1 <= position <= slots:
            raise ValueError(
                f"Point position outside period: {position}"
            )

        if not math.isfinite(quantity):
            continue

        points.append((position, quantity))

    points.sort()

    if len({p for p, _ in points}) != len(points):
        raise ValueError("Duplicate positions in source period.")

    if curve_type not in {"A01", "A03"}:
        raise ValueError(
            f"Unsupported curve type: {curve_type}"
        )

    values = {}

    for i, (position, quantity) in enumerate(points):
        block_start = (
            period_start + (position - 1) * resolution
        )

        if curve_type == "A01":
            block_end = block_start + resolution

        elif i + 1 < len(points):
            next_position = points[i + 1][0]
            block_end = (
                period_start
                + (next_position - 1) * resolution
            )

        else:
            block_end = period_end

        timestamp = max(block_start, start)
        limit = min(block_end, end, period_end)

        while timestamp < limit:
            values[timestamp] = quantity
            timestamp += STEP

    return values


# ============================================================
# READ ACTUAL LOAD OR GENERATION
# ============================================================

def read_actuals(path, kind, start, end):
    root = ET.parse(path).getroot()
    result = {}

    selected = 0
    skipped = 0
    conflicts = set()

    for series in root.iter():
        if local_name(series.tag) != "TimeSeries":
            continue

        psr = field_text(series, "psrType")
        business = field_text(series, "businessType")

        in_zone = field_text(
            series, "inBiddingZone_Domain.mRID"
        )
        out_zone = field_text(
            series, "outBiddingZone_Domain.mRID"
        )
        in_domain = field_text(series, "in_Domain.mRID")
        out_domain = field_text(series, "out_Domain.mRID")

        if kind == "load":
            zone = out_zone or out_domain

            if business != "A04" or zone != AREA:
                skipped += 1
                continue

            key = "load"

        else:
            # Select generation entering Germany-Luxembourg.
            # Exclude output-domain consumption series.
            zone = in_zone or in_domain

            if not psr or zone != AREA:
                skipped += 1
                continue

            key = psr

        curve = field_text(series, "curveType")
        series_values = {}

        for period in series:
            if local_name(period.tag) != "Period":
                continue

            period_values = expand_period(
                period, curve, start, end
            )

            for timestamp, value in period_values.items():
                previous = series_values.get(timestamp)

                if previous is not None and previous != value:
                    conflicts.add((key, timestamp))

                series_values[timestamp] = value

        if not series_values:
            continue

        selected += 1
        result.setdefault(key, {})

        for timestamp, value in series_values.items():
            previous = result[key].get(timestamp)

            if previous is not None and previous != value:
                conflicts.add((key, timestamp))
            else:
                result[key][timestamp] = value

    # Ambiguous values must not enter the evaluation.
    for key, timestamp in conflicts:
        result.get(key, {}).pop(timestamp, None)

    print(f"\n{kind.upper()} XML")
    print(f"  Selected series: {selected}")
    print(f"  Skipped series: {skipped}")
    print(f"  Conflicting intervals excluded: {len(conflicts)}")
    print(f"  Types found: {sorted(result)}")

    return result


# ============================================================
# FIND EXISTING XML
# ============================================================

def latest_xml(pattern):
    matches = sorted(
        RAW.glob(pattern),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    if not matches:
        print(f"No saved XML matching: {pattern}")
        return None

    return matches[0]


# ============================================================
# METRICS
# ============================================================

def calculate_metrics(pairs):
    errors = [
        forecast - actual
        for forecast, actual in pairs
    ]

    count = len(errors)

    if count == 0:
        return None

    return {
        "interval_count": count,
        "mae": sum(abs(e) for e in errors) / count,
        "rmse": math.sqrt(
            sum(e * e for e in errors) / count
        ),
        "bias": sum(errors) / count,
    }


# ============================================================
# DATABASE TABLES
# ============================================================

CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS
analytics.entsoe_forecast_snapshot_actuals (
    snapshot_id BIGINT NOT NULL REFERENCES
        analytics.entsoe_forecast_snapshot_runs(snapshot_id)
        ON DELETE CASCADE,
    timestamp_utc TIMESTAMPTZ NOT NULL,
    actual_load_mw DOUBLE PRECISION,
    actual_total_generation_mw DOUBLE PRECISION,
    actual_solar_generation_mw DOUBLE PRECISION,
    actual_wind_offshore_mw DOUBLE PRECISION,
    actual_wind_onshore_mw DOUBLE PRECISION,
    actual_generation_by_type JSONB NOT NULL,
    PRIMARY KEY (snapshot_id, timestamp_utc)
);

CREATE TABLE IF NOT EXISTS
analytics.entsoe_forecast_snapshot_metrics (
    snapshot_id BIGINT NOT NULL REFERENCES
        analytics.entsoe_forecast_snapshot_runs(snapshot_id)
        ON DELETE CASCADE,
    series_name TEXT NOT NULL,
    interval_count INTEGER NOT NULL,
    mae DOUBLE PRECISION,
    rmse DOUBLE PRECISION,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (snapshot_id, series_name)
);

ALTER TABLE analytics.entsoe_forecast_snapshot_metrics
ADD COLUMN IF NOT EXISTS bias DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS
analytics.entsoe_actual_snapshot_metadata (
    snapshot_id BIGINT PRIMARY KEY REFERENCES
        analytics.entsoe_forecast_snapshot_runs(snapshot_id)
        ON DELETE CASCADE,
    fetched_at_utc TIMESTAMPTZ NOT NULL,
    document_metadata JSONB NOT NULL,
    raw_payload_paths JSONB NOT NULL
);
"""


# ============================================================
# MAIN
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Evaluate saved ENTSO-E forecasts."
    )

    parser.add_argument(
        "--date",
        required=True,
        help="German delivery date, YYYY-MM-DD",
    )

    args = parser.parse_args()

    delivery_date = datetime.strptime(
        args.date, "%Y-%m-%d"
    ).date()

    start = datetime.combine(
        delivery_date,
        datetime.min.time(),
        tzinfo=BERLIN,
    ).astimezone(UTC)

    end = datetime.combine(
        delivery_date + timedelta(days=1),
        datetime.min.time(),
        tzinfo=BERLIN,
    ).astimezone(UTC)

    if end > datetime.now(UTC):
        raise ValueError(
            "The delivery day has not finished."
        )

    load_file = latest_xml(
        f"entsoe_actual_load_{args.date}_*.xml"
    )

    generation_file = latest_xml(
        f"entsoe_actual_generation_by_type_{args.date}_*.xml"
    )

    load = {}
    generation = {}

    if load_file:
        print(f"Reading load: {load_file.name}")
        load = read_actuals(
            load_file, "load", start, end
        ).get("load", {})

    if generation_file:
        print(f"Reading generation: {generation_file.name}")
        generation = read_actuals(
            generation_file, "generation", start, end
        )

    if not load and not generation:
        raise RuntimeError(
            "No usable actual values found in saved XML. "
            "Database was not changed."
        )

    solar = generation.get("B16", {})
    offshore = generation.get("B18", {})
    onshore = generation.get("B19", {})

    expected = []
    timestamp = start

    while timestamp < end:
        expected.append(timestamp)
        timestamp += STEP

    print(f"\nDelivery date: {delivery_date}")
    print(f"Expected intervals: {len(expected)}")
    print(f"Actual load: {len(load)}/{len(expected)}")
    print(f"Actual solar: {len(solar)}/{len(expected)}")
    print(f"Actual offshore: {len(offshore)}/{len(expected)}")
    print(f"Actual onshore: {len(onshore)}/{len(expected)}")

    settings = {
        "host": os.getenv("PGHOST", "localhost"),
        "port": int(os.getenv("PGPORT", "5434")),
        "dbname": os.getenv(
            "PGDATABASE", "weather_energy_dev"
        ),
        "user": os.getenv("PGUSER", "weather_admin"),
        "password": (
            os.getenv("PGPASSWORD")
            or getpass.getpass("PostgreSQL password: ")
        ),
        "connect_timeout": 15,
    }

    actual_maps = {
        "actual_load_mw": load,
        "actual_solar_generation_mw": solar,
        "actual_wind_offshore_mw": offshore,
        "actual_wind_onshore_mw": onshore,
    }

    evaluated_at = datetime.now(UTC)

    metadata = {
        "delivery_date": args.date,
        "area_code": AREA,
        "generation_selection": "input bidding zone",
        "total_generation_scored": False,
    }

    paths = {
        "load_xml": str(load_file) if load_file else None,
        "generation_xml": (
            str(generation_file)
            if generation_file else None
        ),
    }

    print("\nConnecting to PostgreSQL...")

    with psycopg.connect(**settings) as connection:
        with connection.cursor() as cursor:
            cursor.execute(CREATE_TABLES)

            cursor.execute(
                """
                SELECT snapshot_id, fetched_at_utc
                FROM analytics.entsoe_forecast_snapshot_runs
                WHERE delivery_date_local = %s
                  AND area_code = %s
                ORDER BY fetched_at_utc
                """,
                (delivery_date, AREA),
            )

            snapshots = cursor.fetchall()

            if not snapshots:
                raise RuntimeError(
                    f"No saved snapshot for {delivery_date}."
                )

            for snapshot_id, fetched_at in snapshots:
                print(f"\nEvaluating snapshot {snapshot_id}")

                cursor.execute(
                    """
                    SELECT timestamp_utc,
                           day_ahead_load_forecast_mw,
                           day_ahead_total_generation_forecast_mw,
                           solar_generation_forecast_mw,
                           wind_offshore_forecast_mw,
                           wind_onshore_forecast_mw
                    FROM analytics.entsoe_forecast_snapshot_values
                    WHERE snapshot_id = %s
                    ORDER BY timestamp_utc
                    """,
                    (snapshot_id,),
                )

                forecast_rows = cursor.fetchall()

                if not forecast_rows:
                    print("  No forecast intervals. Skipping.")
                    continue

                if fetched_at >= start:
                    print(
                        "  Note: snapshot was captured after "
                        "delivery began. Check issuance timing."
                    )

                actual_rows = []

                for timestamp in expected:
                    by_type = {
                        psr: values[timestamp]
                        for psr, values in generation.items()
                        if timestamp in values
                    }

                    actual_rows.append(
                        (
                            snapshot_id,
                            timestamp,
                            load.get(timestamp),
                            None,
                            solar.get(timestamp),
                            offshore.get(timestamp),
                            onshore.get(timestamp),
                            Jsonb(by_type),
                        )
                    )

                cursor.executemany(
                    """
                    INSERT INTO
                    analytics.entsoe_forecast_snapshot_actuals (
                        snapshot_id,
                        timestamp_utc,
                        actual_load_mw,
                        actual_total_generation_mw,
                        actual_solar_generation_mw,
                        actual_wind_offshore_mw,
                        actual_wind_onshore_mw,
                        actual_generation_by_type
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (snapshot_id, timestamp_utc)
                    DO UPDATE SET
                        actual_load_mw = COALESCE(
                            EXCLUDED.actual_load_mw,
                            entsoe_forecast_snapshot_actuals.actual_load_mw
                        ),
                        actual_solar_generation_mw = COALESCE(
                            EXCLUDED.actual_solar_generation_mw,
                            entsoe_forecast_snapshot_actuals.actual_solar_generation_mw
                        ),
                        actual_wind_offshore_mw = COALESCE(
                            EXCLUDED.actual_wind_offshore_mw,
                            entsoe_forecast_snapshot_actuals.actual_wind_offshore_mw
                        ),
                        actual_wind_onshore_mw = COALESCE(
                            EXCLUDED.actual_wind_onshore_mw,
                            entsoe_forecast_snapshot_actuals.actual_wind_onshore_mw
                        ),
                        actual_generation_by_type =
                            entsoe_forecast_snapshot_actuals.actual_generation_by_type
                            || EXCLUDED.actual_generation_by_type
                    """,
                    actual_rows,
                )

                # Score against the stored actual observations.
                cursor.execute(
                    """
                    SELECT
                        f.timestamp_utc,
                        f.day_ahead_load_forecast_mw,
                        f.day_ahead_total_generation_forecast_mw,
                        f.solar_generation_forecast_mw,
                        f.wind_offshore_forecast_mw,
                        f.wind_onshore_forecast_mw,
                        a.actual_load_mw,
                        a.actual_total_generation_mw,
                        a.actual_solar_generation_mw,
                        a.actual_wind_offshore_mw,
                        a.actual_wind_onshore_mw
                    FROM analytics.entsoe_forecast_snapshot_values f
                    JOIN analytics.entsoe_forecast_snapshot_actuals a
                      ON a.snapshot_id = f.snapshot_id
                     AND a.timestamp_utc = f.timestamp_utc
                    WHERE f.snapshot_id = %s
                    """,
                    (snapshot_id,),
                )

                joined = cursor.fetchall()
                pairs = {
                    name: [] for name in COMPARISONS
                }

                for row in joined:
                    forecasts = dict(
                        zip(FORECAST_COLUMNS, row[1:6])
                    )
                    actuals = dict(
                        zip(ACTUAL_COLUMNS, row[6:11])
                    )

                    for name, actual_name in COMPARISONS.items():
                        forecast = forecasts[name]
                        actual = actuals[actual_name]

                        if (
                            forecast is not None
                            and actual is not None
                            and math.isfinite(forecast)
                            and math.isfinite(actual)
                        ):
                            pairs[name].append(
                                (forecast, actual)
                            )

                for name, values in pairs.items():
                    metrics = calculate_metrics(values)

                    if metrics is None:
                        print(f"  {name}: no matched values")
                        continue

                    cursor.execute(
                        """
                        INSERT INTO
                        analytics.entsoe_forecast_snapshot_metrics (
                            snapshot_id,
                            series_name,
                            interval_count,
                            mae,
                            rmse,
                            bias,
                            evaluated_at
                        )
                        VALUES (%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (snapshot_id, series_name)
                        DO UPDATE SET
                            interval_count = EXCLUDED.interval_count,
                            mae = EXCLUDED.mae,
                            rmse = EXCLUDED.rmse,
                            bias = EXCLUDED.bias,
                            evaluated_at = EXCLUDED.evaluated_at
                        """,
                        (
                            snapshot_id,
                            name,
                            metrics["interval_count"],
                            metrics["mae"],
                            metrics["rmse"],
                            metrics["bias"],
                            evaluated_at,
                        ),
                    )

                    print(
                        f"  {name}: "
                        f"n={metrics['interval_count']}, "
                        f"MAE={metrics['mae']:.2f} MW, "
                        f"RMSE={metrics['rmse']:.2f} MW"
                    )

                cursor.execute(
                    """
                    INSERT INTO
                    analytics.entsoe_actual_snapshot_metadata (
                        snapshot_id,
                        fetched_at_utc,
                        document_metadata,
                        raw_payload_paths
                    )
                    VALUES (%s,%s,%s,%s)
                    ON CONFLICT (snapshot_id)
                    DO UPDATE SET
                        fetched_at_utc = EXCLUDED.fetched_at_utc,
                        document_metadata = EXCLUDED.document_metadata,
                        raw_payload_paths = EXCLUDED.raw_payload_paths
                    """,
                    (
                        snapshot_id,
                        evaluated_at,
                        Jsonb(metadata),
                        Jsonb(paths),
                    ),
                )

    print("\nPostgreSQL transaction committed.")
    print("Actuals evaluation completed.")
    print("Total generation was not scored.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"\nStopped: {error}")
        sys.exit(1)