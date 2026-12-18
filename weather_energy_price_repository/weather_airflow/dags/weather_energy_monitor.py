from datetime import datetime, timedelta, timezone
import importlib.util
from airflow.sdk import DAG
from airflow.providers.standard.operators.bash import BashOperator

spec=importlib.util.spec_from_file_location("weather_failure_alert",
    "/opt/weather/project/weather_airflow/weather_failure_alert.py")
alerts=importlib.util.module_from_spec(spec)
spec.loader.exec_module(alerts)

with DAG(dag_id="weather_energy_monitor",start_date=datetime(2025,1,1,tzinfo=timezone.utc),
         schedule="30 */6 * * *",catchup=False,max_active_runs=1,
         default_args={"retries":1,"retry_delay":timedelta(minutes=5),"on_failure_callback":alerts.task_failure},
         tags=["weather-energy","monitoring"]) as dag:
    check=BashOperator(task_id="check_freshness",
        bash_command="python /opt/weather/project/src/weather_monitor.py")
