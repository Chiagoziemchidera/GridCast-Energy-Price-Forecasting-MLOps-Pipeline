"""Local development DAG for the existing forecast snapshot collectors."""
from datetime import datetime, timedelta, timezone
from airflow.sdk import DAG
from airflow.providers.standard.operators.bash import BashOperator

ROOT = "/opt/weather/project/weather_airflow/run_task.py"

with DAG(
    dag_id="weather_energy_snapshot_ingestion",
    start_date=datetime(2025, 1, 1, tzinfo=timezone.utc),
    schedule="0 19 * * *",
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=15)},
    tags=["weather-energy"],
) as dag:
    weather = BashOperator(task_id="capture_weather",
        bash_command=f"python {ROOT} weather")
    entsoe = BashOperator(task_id="capture_entsoe",
        bash_command=f"python {ROOT} entsoe")
    # Independent tasks preserve successful snapshots if one source is delayed.
