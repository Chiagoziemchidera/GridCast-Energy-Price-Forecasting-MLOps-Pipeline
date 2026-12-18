from pathlib import Path

import numpy as np
import pandas as pd


project = Path(__file__).resolve().parent.parent

source = (
    project / "models" / "connected_forecast_backtest"
    / "connected_forecast_predictions.csv"
)

output = project / "models" / "connected_forecast_audit"
output.mkdir(parents=True, exist_ok=True)

print("Reading forecast predictions...")
df = pd.read_csv(source)

required = {
    "origin_utc", "timestamp_utc", "step_hours",
    "series_name", "actual", "model_prediction",
    "lag_168_baseline"
}

missing = required - set(df.columns)
if missing:
    raise ValueError(f"Missing columns: {sorted(missing)}")

for col in ["origin_utc", "timestamp_utc"]:
    df[col] = pd.to_datetime(df[col], utc=True, errors="raise")

for col in [
    "step_hours", "actual",
    "model_prediction", "lag_168_baseline"
]:
    df[col] = pd.to_numeric(df[col], errors="coerce")
    df[col] = df[col].replace([np.inf, -np.inf], np.nan)

keys = ["origin_utc", "series_name", "step_hours"]

if df.duplicated(keys).any():
    raise ValueError("Duplicate forecast steps found.")

if not df["step_hours"].between(1, 336).all():
    raise ValueError("Forecast steps must be between 1 and 336.")

if (df["step_hours"] % 1 != 0).any():
    raise ValueError("Forecast steps must be whole hours.")

df["step_hours"] = df["step_hours"].astype(int)
df["forecast_day"] = (df["step_hours"] - 1) // 24 + 1

# Check whether timestamps and step numbers agree.
df["implied_origin"] = (
    df["timestamp_utc"]
    - pd.to_timedelta(df["step_hours"], unit="h")
)

timing_mismatches = (
    df["implied_origin"] != df["origin_utc"]
).sum()

print(f"Timestamp convention mismatches: {timing_mismatches:,}")
print("A mismatch may indicate that step 1 starts at the origin itself.")

# Check for possible second-week baseline leakage.
# A safe weekly seasonal forecast repeats the last observed
# 168 hours throughout the entire 14-day horizon.
#
# This reconstruction uses the saved first-week baseline.
# Its validity still depends on how that baseline was generated.

first_week = df.loc[
    df["step_hours"].between(1, 168),
    keys + ["lag_168_baseline"]
].copy()

first_week = first_week.rename(columns={
    "step_hours": "reference_step",
    "lag_168_baseline": "repeated_week_baseline"
})

df["reference_step"] = (
    (df["step_hours"] - 1) % 168 + 1
)

df = df.merge(
    first_week,
    on=["origin_utc", "series_name", "reference_step"],
    how="left",
    validate="many_to_one"
)

second_week = df.loc[
    df["step_hours"] > 168
].copy()

comparable = second_week.dropna(
    subset=["lag_168_baseline", "repeated_week_baseline"]
)

different = ~np.isclose(
    comparable["lag_168_baseline"],
    comparable["repeated_week_baseline"],
    rtol=1e-7,
    atol=1e-7
)

print(f"Second-week baseline pairs checked: {len(comparable):,}")
print(f"Different from repeated first week: {different.sum():,}")
print("Differences require checking the original baseline code.")

# Score both baselines and the model on identical rows.
scored = df.dropna(subset=[
    "actual",
    "model_prediction",
    "lag_168_baseline",
    "repeated_week_baseline"
]).copy()

if scored.empty:
    raise ValueError("No complete rows available for comparison.")

scored["model_error"] = (
    scored["model_prediction"] - scored["actual"]
)

scored["model_abs_error"] = scored["model_error"].abs()

scored["original_baseline_error"] = (
    scored["lag_168_baseline"] - scored["actual"]
).abs()

scored["repeated_week_error"] = (
    scored["repeated_week_baseline"] - scored["actual"]
).abs()

scored["model_squared_error"] = scored["model_error"] ** 2

def summarize(frame, groups):
    result = frame.groupby(groups, as_index=False).agg(
        rows=("actual", "size"),
        actual_mean=("actual", "mean"),
        prediction_mean=("model_prediction", "mean"),
        prediction_min=("model_prediction", "min"),
        prediction_max=("model_prediction", "max"),
        model_mae=("model_abs_error", "mean"),
        original_baseline_mae=("original_baseline_error", "mean"),
        repeated_week_mae=("repeated_week_error", "mean"),
        bias=("model_error", "mean"),
        model_mse=("model_squared_error", "mean")
    )

    result["model_rmse"] = np.sqrt(result.pop("model_mse"))

    result["improvement_vs_repeated_week_pct"] = (
        100 * (
            result["repeated_week_mae"] - result["model_mae"]
        ) / result["repeated_week_mae"].replace(0, np.nan)
    )

    return result


overall = summarize(scored, ["series_name"])

by_origin = summarize(
    scored, ["origin_utc", "series_name"]
)

by_day = summarize(
    scored, ["series_name", "forecast_day"]
)

overall.to_csv(output / "audit_overall.csv", index=False)
by_origin.to_csv(output / "audit_by_origin.csv", index=False)
by_day.to_csv(output / "audit_by_day.csv", index=False)

primary = [
    "berlin_temperature_2m",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    "B16_mw",
    "B18_mw",
    "B19_mw"
]

results = overall.loc[
    overall["series_name"].isin(primary),
    [
        "series_name", "rows",
        "actual_mean", "prediction_mean",
        "model_mae", "original_baseline_mae",
        "repeated_week_mae", "bias",
        "improvement_vs_repeated_week_pct"
    ]
]

print("\nMAIN TARGETS")
print(results.round(2).to_string(index=False))

print(f"\nRows scored: {len(scored):,}")
print(f"Rows excluded: {len(df) - len(scored):,}")
print(f"Audit files saved to: {output}")