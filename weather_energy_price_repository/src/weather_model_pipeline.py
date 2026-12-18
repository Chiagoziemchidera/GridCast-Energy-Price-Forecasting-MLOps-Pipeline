"""Forecast and evaluate from the existing weather_energy_dev tables."""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import psycopg
from psycopg.types.json import Jsonb
from sklearn.ensemble import HistGradientBoostingRegressor

TARGETS = {
    "actual_load_mw": 'e.actual_load_mw',
    "day_ahead_price_eur_mwh": 'e.day_ahead_price_eur_mwh',
    "berlin_temperature_2m": 'e.berlin_temperature_2m',
    "B16_mw": 'g."B16_mw"',
    "B18_mw": 'g."B18_mw"',
    "B19_mw": 'g."B19_mw"',
}
WEATHER = [f"{city}_{metric}" for city in
           ("berlin", "hamburg", "cologne", "frankfurt", "leipzig", "munich", "stuttgart")
           for metric in ("temperature_2m", "relative_humidity_2m", "precipitation",
                          "wind_speed_10m", "cloud_cover")]
GEN = ["B16_mw", "B18_mw", "B19_mw"]
SQL = ("SELECT e.timestamp_utc, " +
       ", ".join(f'{expr} AS "{name}"' for name, expr in TARGETS.items()) +
       ", " + ", ".join("e." + c for c in WEATHER if c not in TARGETS) +
       ' FROM analytics.hourly_energy_weather e LEFT JOIN analytics.hourly_generation_by_type g'
       ' ON e.timestamp_utc = g.timestamp_utc ORDER BY e.timestamp_utc')
SCHEMA = """
CREATE TABLE IF NOT EXISTS analytics.model_forecast_runs (
 run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 created_at_utc timestamptz NOT NULL DEFAULT now(),
 origin_utc timestamptz NOT NULL,
 horizon_hours integer NOT NULL,
 model_version text NOT NULL,
 metadata jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS analytics.model_forecast_values (
 run_id bigint NOT NULL REFERENCES analytics.model_forecast_runs(run_id),
 timestamp_utc timestamptz NOT NULL,
 series_name text NOT NULL,
 prediction double precision NOT NULL,
 baseline double precision NOT NULL,
 PRIMARY KEY (run_id,timestamp_utc,series_name)
);
CREATE TABLE IF NOT EXISTS analytics.model_forecast_scores (
 run_id bigint NOT NULL,
 timestamp_utc timestamptz NOT NULL,
 series_name text NOT NULL,
 actual double precision NOT NULL,
 scored_at_utc timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (run_id,timestamp_utc,series_name),
 FOREIGN KEY (run_id,timestamp_utc,series_name)
 REFERENCES analytics.model_forecast_values(run_id,timestamp_utc,series_name)
);
"""

def connect():
    # Password comes from PGPASSWORD or PostgreSQL's standard pgpass file.
    return psycopg.connect(host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5434")),
        dbname=os.getenv("PGDATABASE", "weather_energy_dev"),
        user=os.getenv("PGUSER", "weather_admin"), connect_timeout=15)

def load_data(conn):
    with conn.cursor() as cur:
        cur.execute(SQL)
        names = [d.name for d in cur.description]
        rows = cur.fetchall()
    if not rows:
        raise RuntimeError("Historical table is empty.")
    df = pd.DataFrame(rows, columns=names)
    df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True)
    df = df.set_index("timestamp_utc").sort_index().apply(pd.to_numeric, errors="coerce")
    if df.index.has_duplicates:
        raise ValueError("Duplicate historical timestamps; repair the source first.")
    grid = pd.date_range(df.index.min(), df.index.max(), freq="h")
    if not df.index.isin(grid).all():
        raise ValueError("Historical timestamps are not on a consistent hourly grid.")
    return df.reindex(grid)

def features(df, target, origins, leads):
    """All measured features are at or before origin. Weekly baseline repeats
    the last observed week for leads beyond a week."""
    n = len(df)
    origins = np.asarray(origins, dtype=int)
    leads = np.asarray(leads, dtype=int)
    if np.any(origins < 336) or np.any(origins + leads >= n):
        raise ValueError("Feature positions outside historical grid.")
    target_pos = origins + leads
    times = df.index[target_pos].tz_convert("Europe/Berlin")
    f = {"lead": leads, "hour_sin": np.sin(2*np.pi*times.hour/24),
         "hour_cos": np.cos(2*np.pi*times.hour/24),
         "weekday": times.day_of_week, "month": times.month,
         "year_sin": np.sin(2*np.pi*times.day_of_year/365.25),
         "year_cos": np.cos(2*np.pi*times.day_of_year/365.25)}
    cols = list(dict.fromkeys([target, "actual_load_mw",
        "day_ahead_price_eur_mwh", *GEN,
        *[c for c in WEATHER if c.endswith("temperature_2m") or c.endswith("wind_speed_10m")]]))
    for col in cols:
        a = df[col].to_numpy(dtype=float)
        for lag in (0, 24, 168):
            f[f"{col}_lag{lag}"] = a[origins-lag]
    a = df[target].to_numpy(dtype=float)
    weekly_pos = target_pos - ((leads + 167)//168)*168
    baseline = a[weekly_pos]
    f["weekly_same_hour"] = baseline
    return pd.DataFrame(f).astype(float), baseline

def make_model():
    return HistGradientBoostingRegressor(max_iter=100, max_leaf_nodes=15,
        learning_rate=0.08, l2_regularization=2, random_state=42)

def samples(end, horizon, count=12000):
    # Labels must all precede the cutoff. Fixed random sampling limits runtime.
    rng = np.random.default_rng(42)
    if end <= 336 + horizon + 100:
        raise ValueError("Insufficient history.")
    origins = rng.integers(336, end-horizon, size=count)
    leads = rng.integers(1, horizon+1, size=count)
    return origins, leads

def forecast(args):
    with connect() as conn:
        df = load_data(conn)
    # Restrict to data actually observed, excluding any future timestamps.
    now = pd.Timestamp.now(tz="UTC")
    df = df.loc[df.index <= now.floor("h")]
    if len(df) < 24*180:
        raise ValueError("At least 180 days of history required.")
    # The forecast starts one hour after the latest aligned load/price observation.
    usable = df[["actual_load_mw","day_ahead_price_eur_mwh"]].notna().all(axis=1)
    if not usable.any():
        raise ValueError("No aligned load and price observations.")
    df = df.loc[:usable[usable].index[-1]]
    origin = df.index[-1]
    age = (now-origin).total_seconds()/3600
    print(f"Data origin: {origin}; age {age:.1f} hours", flush=True)
    if age > args.max_age_hours and not args.allow_stale:
        raise ValueError("History is stale. Refresh aligned data or explicitly use --allow-stale for a historical test.")
    horizon = args.days*24
    gap = 0 if args.allow_stale else max(0, int((now.floor("h")-origin).total_seconds()/3600))
    train_horizon = horizon + gap
    out = []
    reports = {}
    model_dir = Path(__file__).resolve().parents[1] / "models" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    model_dir.mkdir(parents=True, exist_ok=False)
    # Separate validation origins and labels from training labels.
    split = len(df)-3*train_horizon
    if split <= 336+horizon+100:
        raise ValueError("Insufficient history for validation.")
    for target in TARGETS:
        print(f"Training {target}...", flush=True)
        tr_o, tr_h = samples(split, train_horizon)
        x, base = features(df, target, tr_o, tr_h)
        y = df[target].to_numpy()[tr_o+tr_h]
        mask = np.isfinite(y)
        if mask.sum() < 200:
            print(f"Skipping {target}: insufficient labels", flush=True)
            continue
        model = make_model().fit(x[mask], y[mask])
        # Rolling validation, strictly before the final forecast origin.
        vo = np.arange(split, len(df)-train_horizon, 24)
        if len(vo) == 0:
            vo = np.array([split-1])
            # Ensure training labels precede validation origin.
            # split-1 is still beyond every sampled training label.
        vo = np.repeat(vo, train_horizon)
        vh = np.tile(np.arange(1,train_horizon+1), len(vo)//train_horizon)
        vx, vb = features(df, target, vo, vh)
        vy = df[target].to_numpy()[vo+vh]
        ok = np.isfinite(vy) & np.isfinite(vb)
        model_mae = baseline_mae = None
        choice = "weekly_baseline"
        if ok.sum() >= 24:
            vp = model.predict(vx[ok])
            model_mae = float(np.mean(np.abs(vp-vy[ok])))
            baseline_mae = float(np.mean(np.abs(vb[ok]-vy[ok])))
            if model_mae < baseline_mae:
                choice = "hist_gradient_boosting"
        # Refit on all eligible historical labels after selection.
        oo, hh = samples(len(df), train_horizon)
        xx, _ = features(df, target, oo, hh)
        yy = df[target].to_numpy()[oo+hh]
        valid = np.isfinite(yy)
        model = make_model().fit(xx[valid], yy[valid])
        joblib.dump(model, model_dir / f"{target}.joblib")
        # Build a temporary grid with future timestamps only. Future measurements
        # remain NaN and are never read as features.
        future = pd.date_range(origin+pd.Timedelta(hours=1), periods=train_horizon, freq="h")
        extended = df.reindex(df.index.append(future))
        fo = np.full(horizon, len(df)-1)
        fh = np.arange(gap+1, gap+horizon+1)
        future = future[gap:]
        fx, fb = features(extended, target, fo, fh)
        pred = model.predict(fx) if choice == "hist_gradient_boosting" else fb
        if not np.isfinite(fb).all() or not np.isfinite(pred).all():
            print(f"Skipping {target}: missing weekly reference values", flush=True)
            continue
        reports[target] = {"selected": choice, "validation_model_mae": model_mae,
                           "validation_baseline_mae": baseline_mae}
        out.extend((t.to_pydatetime(), target, float(p), float(b))
                   for t,p,b in zip(future,pred,fb))
    if not out:
        raise ValueError("No forecasts produced.")
    metadata = {"targets": reports, "artifact_directory": str(model_dir),
                "data_age_hours": age, "historical_test": bool(args.allow_stale)}
    with connect() as conn:
        conn.execute(SCHEMA)
        run_id = conn.execute("""INSERT INTO analytics.model_forecast_runs
          (origin_utc,horizon_hours,model_version,metadata) VALUES (%s,%s,%s,%s)
          RETURNING run_id""", (origin.to_pydatetime(), horizon, "hgb_weekly_v1", Jsonb(metadata))).fetchone()[0]
        with conn.cursor() as cur:
            cur.executemany("""INSERT INTO analytics.model_forecast_values
              (run_id,timestamp_utc,series_name,prediction,baseline) VALUES (%s,%s,%s,%s,%s)""",
              [(run_id,*row) for row in out])
    print(f"Saved run {run_id}, {len(out)} forecast values. Models: {model_dir}")

def evaluate(_):
    with connect() as conn:
        conn.execute(SCHEMA)
        # Score only observations present in the historical tables. Revisions
        # update actuals on subsequent runs.
        union = " UNION ALL ".join(
            f'SELECT e.timestamp_utc, \'{name}\'::text AS series_name, {expr}::double precision AS actual FROM analytics.hourly_energy_weather e LEFT JOIN analytics.hourly_generation_by_type g ON e.timestamp_utc=g.timestamp_utc'
            for name, expr in TARGETS.items())
        result = conn.execute(f"""
          INSERT INTO analytics.model_forecast_scores(run_id,timestamp_utc,series_name,actual)
          SELECT v.run_id,v.timestamp_utc,v.series_name,a.actual
          FROM analytics.model_forecast_values v JOIN ({union}) a
          ON a.timestamp_utc=v.timestamp_utc AND a.series_name=v.series_name
          WHERE a.actual IS NOT NULL AND v.timestamp_utc < now()
          ON CONFLICT (run_id,timestamp_utc,series_name)
          DO UPDATE SET actual=EXCLUDED.actual, scored_at_utc=now()
        """)
        print(f"Scored or refreshed {result.rowcount} observations.")
        rows = conn.execute("""SELECT v.run_id,v.series_name, count(*),
          avg(abs(v.prediction-s.actual)),avg(abs(v.baseline-s.actual))
          FROM analytics.model_forecast_scores s
          JOIN analytics.model_forecast_values v USING(run_id,timestamp_utc,series_name)
          GROUP BY v.run_id,v.series_name ORDER BY v.run_id,v.series_name""").fetchall()
        for run, series, n, mae, baseline in rows:
            print(f"Run {run} {series}: n={n}, MAE={mae:.2f}, baseline={baseline:.2f}")

def check(_):
    with connect() as conn:
        df = load_data(conn)
        print(f"Hourly grid: {len(df):,}; {df.index.min()} to {df.index.max()}")
        print("Missing target counts:", df[list(TARGETS)].isna().sum().to_dict())

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("evaluate")
    p = sub.add_parser("forecast")
    p.add_argument("--days", type=int, choices=(7,14), default=14)
    p.add_argument("--max-age-hours", type=int, default=120)
    p.add_argument("--allow-stale", action="store_true")
    args = parser.parse_args()
    {"check": check, "forecast": forecast, "evaluate": evaluate}[args.command](args)
