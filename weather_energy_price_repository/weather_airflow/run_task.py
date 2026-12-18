"""Run project scripts with container credentials and bounded execution."""
import os
from pathlib import Path
import subprocess
import sys

root = Path(os.environ.get("WEATHER_PROJECT_DIR", "/opt/weather/project"))
secrets = Path("/run/weather-secrets")
commands = {
    "weather": ["src/capture_weather_forecast.py"],
    "entsoe": ["src/capture_day_ahead_snapshot.py"],
    "check": ["src/pipeline.py", "check"],
    "evaluate": ["src/pipeline.py", "evaluate"],
    "forecast": ["src/pipeline.py", "forecast", "--days", "14"],
}
if len(sys.argv) != 2 or sys.argv[1] not in commands:
    raise SystemExit("Choose weather, entsoe, check, evaluate or forecast.")
task = sys.argv[1]
env = os.environ.copy()
for name, filename in [("PGPASSWORD", "pgpassword")]:
    path = secrets / filename
    if not path.is_file() or not path.read_text(encoding="utf-8-sig").strip():
        raise SystemExit(f"Missing secret file {filename}")
    env[name] = path.read_text(encoding="utf-8-sig").rstrip("\r\n")
if task == "entsoe":
    path = secrets / "entsoe_token"
    if not path.is_file() or not path.read_text(encoding="utf-8-sig").strip():
        raise SystemExit("Missing ENTSO-E token file")
    env["ENTSOE_API_TOKEN"] = path.read_text(encoding="utf-8-sig").strip()
    env["WEATHER_DB_PASSWORD"] = env["PGPASSWORD"]
script = root / commands[task][0]
if not script.is_file():
    raise SystemExit(f"Missing project script: {script}")
try:
    result = subprocess.run([sys.executable, str(script), *commands[task][1:]],
                            cwd=root, env=env, stdin=subprocess.DEVNULL, timeout=7200)
except subprocess.TimeoutExpired:
    raise SystemExit("Task exceeded two hours")
raise SystemExit(result.returncode)
