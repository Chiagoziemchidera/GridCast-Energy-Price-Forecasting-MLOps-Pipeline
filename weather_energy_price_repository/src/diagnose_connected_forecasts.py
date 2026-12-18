from pathlib import Path

import numpy as np
import pandas as pd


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
    / "connected_forecast_diagnostics"
)

output_folder.mkdir(parents=True, exist_ok=True)

if not input_file.exists():
    raise FileNotFoundError(input_file)


print("Reading connected forecast predictions...")

data = pd.read_csv(input_file)

required = {
    "origin_utc",
    "timestamp_utc",
    "step_hours",
    "series_name",
    "actual",
    "model_prediction",
    "lag_168_baseline",
}

missing = required - set(data.columns)

if missing:
    raise ValueError(f"Missing columns: {sorted(missing)}")


for column in ["origin_utc", "timestamp_utc"]:
    data[column] = pd.to_datetime(
        data[column], utc=True, errors="raise"
    )

for column in [
    "step_hours",
    "actual",
    "model_prediction",
    "lag_168_baseline",
]:
    data[column] = pd.to_numeric(
        data[column], errors="coerce"
    ).replace([np.inf, -np.inf], np.nan)

data = data.loc[
    data["step_hours"].between(1, 336)
].copy()

duplicates = data.duplicated(
    ["origin_utc", "timestamp_utc", "series_name"]
).sum()

if duplicates:
    raise ValueError(f"Duplicate forecast rows: {duplicates}")

data["forecast_day"] = (
    (data["step_hours"] - 1) // 24 + 1
).astype(int)


print("Checking paired observations...")

scored = data.dropna(
    subset=["actual", "model_prediction", "lag_168_baseline"]
).copy()

if scored.empty:
    raise ValueError("No complete forecast pairs to evaluate.")


# Positive bias means the model predicts too high.
# Negative bias means the model predicts too low.

scored["model_error"] = (
    scored["model_prediction"] - scored["actual"]
)

scored["baseline_error"] = (
    scored["lag_168_baseline"] - scored["actual"]
)

scored["model_abs_error"] = scored["model_error"].abs()
scored["baseline_abs_error"] = scored["baseline_error"].abs()

scored["model_squared_error"] = scored["model_error"] ** 2
scored["baseline_squared_error"] = scored["baseline_error"] ** 2

scored["model_overprediction"] = scored["model_error"] > 0


def summarize(frame, group_columns):
    result = (
        frame.groupby(group_columns, as_index=False)
        .agg(
            test_rows=("actual", "size"),
            actual_mean=("actual", "mean"),
            predicted_mean=("model_prediction", "mean"),
            model_mae=("model_abs_error", "mean"),
            baseline_mae=("baseline_abs_error", "mean"),
            model_mse=("model_squared_error", "mean"),
            baseline_mse=("baseline_squared_error", "mean"),
            model_bias=("model_error", "mean"),
            overprediction_rate=("model_overprediction", "mean"),
        )
    )

    result["model_rmse"] = np.sqrt(result.pop("model_mse"))
    result["baseline_rmse"] = np.sqrt(result.pop("baseline_mse"))

    result["improvement_pct"] = (
        100 * (result["baseline_mae"] - result["model_mae"])
        / result["baseline_mae"].replace(0, np.nan)
    )

    result["overprediction_pct"] = (
        100 * result.pop("overprediction_rate")
    )

    return result


print("Calculating diagnostics by forecast origin...")

by_origin = summarize(
    scored,
    ["origin_utc", "series_name"]
)

by_day = summarize(
    scored,
    ["series_name", "forecast_day"]
)

by_origin_day = summarize(
    scored,
    ["origin_utc", "series_name", "forecast_day"]
)

overall = summarize(
    scored,
    ["series_name"]
)


by_origin.to_csv(
    output_folder / "diagnostics_by_origin.csv",
    index=False
)

by_day.to_csv(
    output_folder / "diagnostics_by_day.csv",
    index=False
)

by_origin_day.to_csv(
    output_folder / "diagnostics_by_origin_and_day.csv",
    index=False
)

overall.to_csv(
    output_folder / "diagnostics_overall.csv",
    index=False
)


primary_series = [
    "berlin_temperature_2m",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    "B16_mw",
    "B18_mw",
    "B19_mw",
]

selected = by_origin.loc[
    by_origin["series_name"].isin(primary_series)
].copy()

display_columns = [
    "origin_utc",
    "series_name",
    "test_rows",
    "model_mae",
    "baseline_mae",
    "improvement_pct",
    "model_bias",
    "overprediction_pct",
]

print("\nMAIN TARGETS BY FORECAST ORIGIN\n")

for series in primary_series:
    subset = selected.loc[
        selected["series_name"] == series,
        display_columns
    ]

    print(f"\n{series}")

    if subset.empty:
        print("No paired observations.")
    else:
        print(subset.round(2).to_string(index=False))


print("\nDiagnostics completed.")
print(f"Forecast origins: {scored['origin_utc'].nunique()}")
print(f"Rows scored: {len(scored):,}")
print(f"Rows excluded: {len(data) - len(scored):,}")
print(f"Results saved to: {output_folder}")