"""Run inside the existing weather Airflow container."""
import os
from pathlib import Path
import subprocess
import sys

root = Path("/opt/weather/project")
secrets = Path("/run/weather-secrets")
commands = {
    "refresh": ["src/refresh_history.py", "--days", "14", "--lag-days", "5"],
    "check": ["src/weather_model_pipeline.py", "check"],
    "evaluate": ["src/weather_model_pipeline.py", "evaluate"],
    "forecast": ["src/weather_model_pipeline.py", "forecast", "--days", "14"],
}
if len(sys.argv)!=2 or sys.argv[1] not in commands:
    raise SystemExit("Unknown task")
env = os.environ.copy()
for variable, filename in [("PGPASSWORD","pgpassword"),("ENTSOE_API_TOKEN","entsoe_token")]:
    file = secrets / filename
    if not file.is_file():
        raise SystemExit(f"Missing credential file: {filename}")
    value = file.read_text(encoding="utf-8-sig").strip()
    if not value:
        raise SystemExit(f"Empty credential file: {filename}")
    env[variable] = value
env.setdefault("PGHOST","host.docker.internal")
env.setdefault("PGPORT","5434")
env.setdefault("PGDATABASE","weather_energy_dev")
env.setdefault("PGUSER","weather_admin")
try:
    result = subprocess.run([sys.executable, *commands[sys.argv[1]]], cwd=root,
        env=env, stdin=subprocess.DEVNULL, timeout=7200)
except subprocess.TimeoutExpired:
    raise SystemExit("Task timed out")
raise SystemExit(result.returncode)
