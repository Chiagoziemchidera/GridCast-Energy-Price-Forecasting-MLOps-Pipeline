from datetime import datetime, timedelta, timezone
import importlib.util
from airflow.sdk import DAG
from airflow.providers.standard.operators.bash import BashOperator

spec=importlib.util.spec_from_file_location("weather_failure_alert",
    "/opt/weather/project/weather_airflow/weather_failure_alert.py")
alerts=importlib.util.module_from_spec(spec)
spec.loader.exec_module(alerts)
runner="/opt/weather/project/weather_airflow/run_refresh_task.py"
with DAG(dag_id="weather_energy_full_refresh",
         start_date=datetime(2025,1,1,tzinfo=timezone.utc),
         schedule="0 8 * * *",catchup=False,max_active_runs=1,
         default_args={"retries":2,"retry_delay":timedelta(minutes=15),
                       "on_failure_callback":alerts.task_failure},
         tags=["weather-energy"]) as dag:
    refresh=BashOperator(task_id="refresh_history",bash_command=f"python {runner} refresh")
    check=BashOperator(task_id="check_history",bash_command=f"python {runner} check")
    evaluate=BashOperator(task_id="evaluate_previous",bash_command=f"python {runner} evaluate")
    forecast=BashOperator(task_id="train_forecast",bash_command=f"python {runner} forecast")
    refresh >> check >> evaluate >> forecast
