"""Weather Energy API. Run with uvicorn weather_api:app --app-dir src."""
from fastapi import FastAPI, HTTPException, Query
import psycopg
from weather_monitor import connect, performance, status

app=FastAPI(title="Weather Energy API",version="1.1")

@app.get("/health")
def health():
    try:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status":"ok"}
    except psycopg.Error:
        raise HTTPException(503,"Database unavailable") from None

@app.get("/monitoring/freshness")
def freshness():
    try:
        with connect() as conn:
            return status(conn)
    except psycopg.Error:
        raise HTTPException(503,"Database unavailable") from None

@app.get("/performance/live")
def live_performance(run_id: int | None = Query(None,ge=1)):
    try:
        with connect() as conn:
            return {"results":performance(conn,run_id)}
    except psycopg.Error:
        raise HTTPException(503,"Performance data unavailable") from None

@app.get("/history")
def history(limit: int=Query(24,ge=1,le=1000)):
    try:
        with connect() as conn:
            rows=conn.execute("""SELECT timestamp_utc,actual_load_mw,day_ahead_price_eur_mwh,
              berlin_temperature_2m FROM analytics.hourly_energy_weather
              ORDER BY timestamp_utc DESC LIMIT %s""",(limit,)).fetchall()
            return rows
    except psycopg.Error:
        raise HTTPException(503,"History unavailable") from None

@app.get("/forecasts/latest")
def latest(days: int=Query(7,ge=1,le=14)):
    try:
        with connect() as conn:
            run=conn.execute("""SELECT run_id,origin_utc,created_at_utc,horizon_hours
              FROM analytics.model_forecast_runs
              WHERE horizon_hours >= %s AND NOT coalesce((metadata->>'historical_test')::boolean,false)
              ORDER BY created_at_utc DESC LIMIT 1""",(days*24,)).fetchone()
            if not run:
                raise HTTPException(404,"No live forecast available")
            rows=conn.execute("""SELECT timestamp_utc,series_name,prediction
              FROM analytics.model_forecast_values WHERE run_id=%s
              AND timestamp_utc > %s AND timestamp_utc <= %s + %s * interval '1 hour'
              ORDER BY timestamp_utc,series_name""",
              (run["run_id"],run["created_at_utc"],run["created_at_utc"],days*24)).fetchall()
            return {**run,"values":rows}
    except psycopg.Error:
        raise HTTPException(503,"Forecast data unavailable") from None
