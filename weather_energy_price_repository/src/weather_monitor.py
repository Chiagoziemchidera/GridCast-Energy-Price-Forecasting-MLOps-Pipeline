"""Read-only monitoring queries for the Weather Energy project."""
import os
import json
from datetime import datetime, timezone
from urllib.request import Request, urlopen
import psycopg
from psycopg.rows import dict_row

def connect():
    from pathlib import Path
    secret = Path("/run/weather-secrets/pgpassword")
    if not os.getenv("PGPASSWORD") and secret.is_file():
        os.environ["PGPASSWORD"] = secret.read_text(encoding="utf-8-sig").strip()
    return psycopg.connect(host=os.getenv("PGHOST","localhost"),
        port=int(os.getenv("PGPORT","5434")),
        dbname=os.getenv("PGDATABASE","weather_energy_dev"),
        user=os.getenv("PGUSER","weather_admin"), connect_timeout=15,
        row_factory=dict_row)

def performance(conn, run_id=None):
    return conn.execute("""
      SELECT * FROM analytics.live_forecast_performance
      WHERE (%s::bigint IS NULL OR run_id=%s)
      ORDER BY run_id DESC
    """,(run_id,run_id)).fetchall()

def status(conn):
    row=conn.execute("""SELECT
      (SELECT max(timestamp_utc) FROM analytics.hourly_energy_weather) AS aligned_latest,
      (SELECT max(timestamp_utc) FROM analytics.hourly_generation_by_type) AS generation_latest,
      (SELECT max(created_at_utc) FROM analytics.model_forecast_runs
       WHERE NOT coalesce((metadata->>'historical_test')::boolean,false)) AS latest_issue
    """).fetchone()
    now=datetime.now(timezone.utc)
    limits={"aligned_latest":int(os.getenv("WEATHER_MAX_DATA_AGE_HOURS","168")),
            "generation_latest":int(os.getenv("WEATHER_MAX_DATA_AGE_HOURS","168")),
            "latest_issue":int(os.getenv("WEATHER_MAX_ISSUE_AGE_HOURS","36"))}
    checks={}
    for key,limit in limits.items():
        value=row[key]
        age=(now-value).total_seconds()/3600 if value else None
        checks[key]={"timestamp":value,"age_hours":round(age,2) if age is not None else None,
                     "limit_hours":limit,"ok":age is not None and 0<=age<=limit}
    return {"status":"ok" if all(c["ok"] for c in checks.values()) else "alert",
            "checked_at":now,"checks":checks}

def notify(message):
    print(json.dumps(message,default=str),flush=True)
    # Optional local secret file mounted read-only in the Airflow container.
    path=os.getenv("WEATHER_ALERT_WEBHOOK_FILE","/run/weather-secrets/alert_webhook")
    from pathlib import Path
    p=Path(path)
    if p.is_file():
        url=p.read_text(encoding="utf-8-sig").strip()
        try:
            if not url.startswith("https://"):
                raise ValueError("Webhook must use HTTPS")
            req=Request(url,data=json.dumps(message,default=str).encode(),
                        headers={"Content-Type":"application/json"},method="POST")
            with urlopen(req,timeout=15) as response:
                response.read()
        except Exception:
            print("Alert webhook delivery failed; see secret configuration.", flush=True)

if __name__=="__main__":
    with connect() as conn:
        result=status(conn)
        scores=performance(conn)
    result["scored_series"]=len(scores)
    if result["status"]!="ok":
        notify({"type":"weather_freshness_alert",**result})
        raise SystemExit(1)
    print(json.dumps(result,default=str),flush=True)
