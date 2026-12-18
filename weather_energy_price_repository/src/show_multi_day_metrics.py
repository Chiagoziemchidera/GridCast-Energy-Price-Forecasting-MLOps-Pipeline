import csv
from pathlib import Path

metrics_file = (
    Path(__file__).resolve().parent.parent
    / "models"
    / "multi_horizon_backtest"
    / "multi_day_metrics.csv"
)

targets = {
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    "berlin_temperature_2m",
}

with metrics_file.open("r", encoding="utf-8-sig", newline="") as file:
    rows = csv.DictReader(file)

    for row in rows:
        if row["series_name"] in targets:
            print(
                f"{row['series_name']} | "
                f"{row['horizon_days']} days | "
                f"{row['method']} | "
                f"MAE={float(row['mae']):.4f} | "
                f"RMSE={float(row['rmse']):.4f}"
            )