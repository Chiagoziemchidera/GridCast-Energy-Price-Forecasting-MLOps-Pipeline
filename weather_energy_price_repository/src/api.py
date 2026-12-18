from fastapi import FastAPI, HTTPException, Query
from pipeline import connect

app = FastAPI(title="Weather Energy Forecast API")

@app.get("/health")
def health():
    with connect() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"status": "ok"}

@app.get("/forecasts/latest")
def latest(days: int = Query(7, ge=1, le=14)):
    with connect() as conn:
        run = conn.execute("""SELECT run_id,origin_utc,created_at_utc,horizon_hours
          FROM analytics.model_forecast_runs
          WHERE horizon_hours >= %s AND NOT
          COALESCE((metadata->>'historical_test')::boolean,false)
          ORDER BY created_at_utc DESC LIMIT 1""", (days*24,)).fetchone()
        if not run:
            raise HTTPException(404, "No live forecast run available")
        rows = conn.execute("""SELECT timestamp_utc,series_name,prediction
          FROM analytics.model_forecast_values WHERE run_id=%s
          AND timestamp_utc < (SELECT min(timestamp_utc) + %s * interval '1 hour'
           FROM analytics.model_forecast_values WHERE run_id=%s)
          ORDER BY timestamp_utc,series_name""", (run[0],days*24,run[0])).fetchall()
    return {"run_id":run[0],"data_origin_utc":run[1],"created_at_utc":run[2],
            "values":[{"timestamp_utc":t,"series_name":s,"prediction":p} for t,s,p in rows]}

@app.get("/history")
def history(limit: int = Query(24, ge=1, le=1000)):
    with connect() as conn:
        rows = conn.execute("""SELECT timestamp_utc,actual_load_mw,day_ahead_price_eur_mwh,
          berlin_temperature_2m FROM analytics.hourly_energy_weather
          ORDER BY timestamp_utc DESC LIMIT %s""", (limit,)).fetchall()
    return [{"timestamp_utc":t,"actual_load_mw":l,"day_ahead_price_eur_mwh":p,
             "berlin_temperature_2m":w} for t,l,p,w in rows]
