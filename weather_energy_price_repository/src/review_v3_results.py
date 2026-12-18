from pathlib import Path
import pandas as pd

project = Path(__file__).resolve().parent.parent
folder = project / "models" / "direct_forecast_v3"

df = pd.read_csv(folder / "final_predictions.csv")

df["error"] = df["prediction"] - df["actual"]
df["model_abs_error"] = df["error"].abs()
df["baseline_abs_error"] = (df["baseline"] - df["actual"]).abs()

report = df.groupby(
    ["origin_utc", "series_name"], as_index=False
).agg(
    rows=("actual", "size"),
    model_mae=("model_abs_error", "mean"),
    baseline_mae=("baseline_abs_error", "mean"),
    bias=("error", "mean"),
)

report["improvement_pct"] = (
    100 * (report["baseline_mae"] - report["model_mae"])
    / report["baseline_mae"].replace(0, float("nan"))
)

report.to_csv(folder / "results_by_origin.csv", index=False)

print(
    report.loc[
        report["series_name"].isin([
            "actual_load_mw",
            "day_ahead_price_eur_mwh",
        ])
    ].round(2).to_string(index=False)
)