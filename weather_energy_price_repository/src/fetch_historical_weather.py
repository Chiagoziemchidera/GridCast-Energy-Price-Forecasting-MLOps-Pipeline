import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


start_date = "2019-12-31"
end_date = "2026-12-10"

locations = [
    {"name": "Berlin", "latitude": 52.5200, "longitude": 13.4050},
    {"name": "Hamburg", "latitude": 53.5511, "longitude": 9.9937},
    {"name": "Cologne", "latitude": 50.9375, "longitude": 6.9603},
    {"name": "Frankfurt", "latitude": 50.1109, "longitude": 8.6821},
    {"name": "Leipzig", "latitude": 51.3397, "longitude": 12.3731},
    {"name": "Munich", "latitude": 48.1351, "longitude": 11.5820},
    {"name": "Stuttgart", "latitude": 48.7758, "longitude": 9.1829},
]

parameters = {
    "latitude": ",".join(str(location["latitude"]) for location in locations),
    "longitude": ",".join(str(location["longitude"]) for location in locations),
    "start_date": start_date,
    "end_date": end_date,
    "hourly": (
        "temperature_2m,relative_humidity_2m,precipitation,"
        "wind_speed_10m,cloud_cover"
    ),
    "models": "era5",
    "timezone": "UTC",
    "timeformat": "unixtime",
}

url = (
    "https://archive-api.open-meteo.com/v1/archive?"
    + urlencode(parameters)
)

print("Requesting historical weather for seven locations...")
with urlopen(url, timeout=180) as response:
    api_responses = json.load(response)

if not isinstance(api_responses, list) or len(api_responses) != len(locations):
    raise ValueError(
        "The API did not return one response for each requested location."
    )

project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

weather_package = {
    "source": "Open-Meteo Historical Weather API",
    "model": "ERA5",
    "start_date": start_date,
    "end_date": end_date,
    "timezone": "UTC",
    "timeformat": "Unix timestamp",
    "locations": [],
}

for location, api_response in zip(locations, api_responses):
    hourly_times = api_response.get("hourly", {}).get("time", [])

    if not hourly_times:
        raise ValueError(
            f"No hourly data was returned for {location['name']}."
        )

    weather_package["locations"].append({
        "location_name": location["name"],
        "requested_latitude": location["latitude"],
        "requested_longitude": location["longitude"],
        "api_response": api_response,
    })

    first_time = datetime.fromtimestamp(
        hourly_times[0], tz=timezone.utc
    ).isoformat()
    last_time = datetime.fromtimestamp(
        hourly_times[-1], tz=timezone.utc
    ).isoformat()

    print(
        f"{location['name']}: {len(hourly_times):,} hourly records, "
        f"{first_time} to {last_time}"
    )

file_path = (
    raw_folder
    / f"historical_weather_germany_{start_date}_to_{end_date}.json"
)
file_path.write_text(
    json.dumps(weather_package, indent=2),
    encoding="utf-8",
)

print(f"Historical weather saved to: {file_path}")