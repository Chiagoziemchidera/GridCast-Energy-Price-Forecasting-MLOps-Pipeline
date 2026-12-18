from pathlib import Path

import numpy as np
import pandas as pd


# Project folders
project_folder = Path(__file__).resolve().parent.parent

input_file = (
    project_folder
    / "models"
    / "connected_forecast_backtest"
    / "connected_forecast_predictions.csv"
)

output_folder = (
    project_folder
    / "models"
    / "forecast_daily_evaluation"
)

output_folder.mkdir(parents=True, exist_ok=True)

if not input_file.exists():
    raise FileNotFoundError(f"Predictions file not found: {input_file}")


# Read existing predictions
print("Reading connected forecast predictions...")

data = pd.read_csv(input_file)

required_columns = {
    "origin_utc",
    "timestamp_utc",
    "step_hours",
    "series_name",
    "actual",
    "model_prediction",
    "lag_168_baseline",
}

missing_columns = required_columns - set(data.columns)

if missing_columns:
    raise ValueError(f"Missing columns: {sorted(missing_columns)}")


# Convert timestamps and numeric values
data["origin_utc"] = pd.to_datetime(data["origin_utc"], utc=True)
data["timestamp_utc"] = pd.to_datetime(data["timestamp_utc"], utc=True)

numeric_columns = [
    "step_hours",
    "actual",
    "model_prediction",
    "lag_168_baseline",
]

for column in numeric_columns:
    data[column] = pd.to_numeric(data[column], errors="coerce")

data[numeric_columns] = data[numeric_columns].replace(
    [np.inf, -np.inf], np.nan
)


# Check forecast horizons
data = data.loc[data["step_hours"].between(1, 336)].copy()

if data.empty:
    raise ValueError("No forecast rows found within hours 1 to 336.")

if (data["step_hours"] % 1 != 0).any():
    raise ValueError("Forecast steps must be whole hours.")

data["forecast_day"] = (
    (data["step_hours"] - 1) // 24 + 1
).astype(int)

duplicate_count = data.duplicated(
    ["origin_utc", "timestamp_utc", "series_name"]
).sum()

if duplicate_count:
    raise ValueError(
        f"Found {duplicate_count:,} duplicate forecast rows. "
        "Review them before scoring."
    )


# Track missing observations and predictions
data["valid_pair"] = data[
    ["actual", "model_prediction", "lag_168_baseline"]
].notna().all(axis=1)

coverage = (
    data.groupby(["series_name", "forecast_day"], as_index=False)
    .agg(
        total_rows=("valid_pair", "size"),
        paired_rows=("valid_pair", "sum"),
        forecast_origins=("origin_utc", "nunique"),
    )
)

coverage["paired_coverage_pct"] = (
    100 * coverage["paired_rows"] / coverage["total_rows"]
).round(2)

coverage_file = output_folder / "forecast_daily_coverage.csv"
coverage.to_csv(coverage_file, index=False)


# Compare model and baseline on identical observations
scored = data.loc[data["valid_pair"]].copy()

if scored.empty:
    raise ValueError("No complete model/baseline pairs available.")

scored["model_absolute_error"] = (
    scored["actual"] - scored["model_prediction"]
).abs()

scored["baseline_absolute_error"] = (
    scored["actual"] - scored["lag_168_baseline"]
).abs()

scored["model_squared_error"] = (
    scored["actual"] - scored["model_prediction"]
) ** 2

scored["baseline_squared_error"] = (
    scored["actual"] - scored["lag_168_baseline"]
) ** 2


def calculate_metrics(frame, group_columns):
    result = (
        frame.groupby(group_columns, as_index=False)
        .agg(
            test_rows=("actual", "size"),
            forecast_origins=("origin_utc", "nunique"),
            model_mae=("model_absolute_error", "mean"),
            baseline_mae=("baseline_absolute_error", "mean"),
            model_mse=("model_squared_error", "mean"),
            baseline_mse=("baseline_squared_error", "mean"),
        )
    )

    result["model_rmse"] = np.sqrt(result.pop("model_mse"))
    result["baseline_rmse"] = np.sqrt(result.pop("baseline_mse"))

    result["mae_improvement_pct"] = (
        100
        * (result["baseline_mae"] - result["model_mae"])
        / result["baseline_mae"].replace(0, np.nan)
    )

    return result


print("Calculating accuracy by forecast day...")

daily = calculate_metrics(
    scored, ["series_name", "forecast_day"]
)

daily_file = output_folder / "forecast_accuracy_by_day.csv"
daily.to_csv(daily_file, index=False)


# Keep each backtest origin separate for inspection
by_origin = calculate_metrics(
    scored, ["origin_utc", "series_name", "forecast_day"]
)

origin_file = output_folder / "forecast_accuracy_by_origin.csv"
by_origin.to_csv(origin_file, index=False)


# Overall scores across available forecast hours
overall = calculate_metrics(scored, ["series_name"])

overall_file = output_folder / "forecast_accuracy_overall.csv"
overall.to_csv(overall_file, index=False)


# Print the main project targets
primary_series = [
    "berlin_temperature_2m",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    "B16_mw",
    "B18_mw",
    "B19_mw",
]

print("\nMAIN TARGETS BY FORECAST DAY\n")

for series in primary_series:
    subset = daily.loc[daily["series_name"] == series]
    subset = subset.sort_values("forecast_day")

    if subset.empty:
        print(f"{series}: no paired observations")
        continue

    print(f"\n{series}")

    print(
        subset[
            [
                "forecast_day",
                "test_rows",
                "model_mae",
                "baseline_mae",
                "mae_improvement_pct",
            ]
        ].round(3).to_string(index=False)
    )

print("\nEvaluation completed.")
print(f"Prediction rows read: {len(data):,}")
print(f"Rows scored: {len(scored):,}")
print(f"Rows excluded from paired scoring: {len(data) - len(scored):,}")
print(f"Daily accuracy saved to: {daily_file}")
print(f"Origin accuracy saved to: {origin_file}")
print(f"Overall accuracy saved to: {overall_file}")
print(f"Coverage saved to: {coverage_file}")