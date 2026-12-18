# German Energy Price Forecasting

An end-to-end data engineering and machine learning project for forecasting German day-ahead electricity prices in EUR/MWh. The platform combines hourly weather, electricity demand and generation by technology to investigate price drivers and produce 7-day and 14-day forecasts. It stores observations, forecast versions and evaluation scores in PostgreSQL and exposes results through FastAPI.

## Scope

| Data domain | Coverage and role |
|---|---|
| Price | ENTSO-E day-ahead market prices, including negative prices. Primary forecast target. |
| Demand | German actual total load in MW. Historical demand and calendar patterns help test price prediction. |
| Generation | Actual generation by production type in MW. Solar (B16), offshore wind (B18) and onshore wind (B19) are selected forecast targets. Other types remain available for analysis. |
| Weather | Open-Meteo hourly temperature, relative humidity, precipitation, wind speed and cloud cover for Berlin, Hamburg, Cologne, Frankfurt, Leipzig, Munich and Stuttgart. These 35 features support demand and renewable generation analysis. |

Historical data begins in January 2020. The reported aligned extract contained 60,841 hourly rows and 38 columns, including timestamp, load, price and 35 weather features. Generation is stored separately and joined by UTC timestamp. Coverage changes as sources publish revisions.

## Architecture

```mermaid
flowchart LR
    A[Open-Meteo] --> C[Python ingestion]
    B[ENTSO-E] --> C
    C --> D[(PostgreSQL)]
    D --> E[Alignment and features]
    E --> F[Model selection and forecasts]
    F --> G[(Forecasts and scores)]
    D --> H[Actuals evaluation]
    H --> G
    G --> I[FastAPI]
    D --> I
    I --> J[Dashboard clients]
    K[Airflow] -. schedules .-> C
    K -. orchestrates .-> F
    K -. monitors .-> L[Freshness and failure alerts]
```

## Data engineering

- Request ENTSO-E XML and Open-Meteo JSON through Python. ENTSO-E requires an account and API security token, requested through its Transparency Platform access process.
- Parse ENTSO-E series by document type, production code and domain. Expand supported time resolutions and aggregate quarter-hour observations to hourly means. Price preparation handles overlapping series and sequence priority.
- Align weather, load and price on timezone-aware hourly timestamps. Use Europe/Berlin for delivery-day boundaries and UTC for joins, including daylight-saving transitions.
- Preserve missing generation readings as NULL. Incremental upserts retain previously published generation values when a newer response lacks them.
- Refresh a rolling 14-day window with a default five-day publication lag. Repeated windows accommodate revisions. Historical backfills and gaps outside the window require separate handling.
- Store external forecast snapshots separately with fetch times and document metadata. These snapshots support later vintage-aware evaluation.

## Forecasting methodology

The price model uses historical price, load, selected generation and weather measurements at the forecast origin, with lagged features at 0, 24 and 168 hours and calendar features such as hour, weekday and annual seasonality. Weather and generation are candidate predictors whose incremental value is tested. The current scheduled model does not yet use future weather or generation forecast snapshots as inputs.

The pipeline samples origin/lead pairs for direct multi-horizon prediction. HistGradientBoostingRegressor is compared with a weekly seasonal baseline that repeats the last available week. Chronological validation selects the lower-MAE method per target, followed by refitting on eligible history. A 336-hour run supports both 14-day and 7-day outputs. Stale history triggers a freshness guard.

Research scripts also compare ExtraTrees, RandomForest and Ridge, and test feature groups using rolling origins and a held-out final test. Forecast values, baseline values, run metadata and scored observations are stored in PostgreSQL. Scores are updated as actual observations arrive.

### Reported model comparisons

Historical price relationship experiment:

| Inputs | MAE (EUR/MWh) | RMSE (EUR/MWh) |
|---|---:|---:|
| Price history and calendar | 10.10 | 19.11 |
| Plus actual load | 10.03 | 18.89 |
| Plus load and generation | 9.75 | 18.11 |
| Plus load, generation and weather | 9.99 | 18.28 |

Generation improved MAE by 3.44% against the price-history baseline in this experiment. Adding weather did not improve MAE further. This is a historical relationship check and does not establish achievable 14-day accuracy.

Selected V3 held-out multi-horizon results:

| Target | Model MAE | Weekly baseline MAE | Improvement |
|---|---:|---:|---:|
| Price (EUR/MWh) | 80.52 | 83.40 | 3.46% |
| Load (MW) | 2,323.29 | 3,506.07 | 33.74% |
| Berlin temperature (°C) | 2.81 | 3.81 | 26.25% |
| Solar (MW) | 4,308.84 | 5,225.22 | 17.54% |
| Offshore wind (MW) | 2,006.91 | 2,552.23 | 21.37% |
| Onshore wind (MW) | 8,896.59 | 13,394.46 | 33.58% |

The selected V3 price method used target history. Results vary by period, lead and available observations. These reported experiments do not establish production performance.

## Scheduling and serving

Airflow runs `weather_energy_full_refresh` daily at 08:00 UTC. Tasks refresh history, check coverage, evaluate available actuals and train/publish forecasts. `weather_energy_monitor` checks freshness every six hours. Failure callbacks log alerts, with an optional HTTPS webhook configured through `weather_airflow/secrets/alert_webhook`.

| FastAPI endpoint | Output |
|---|---|
| `/health` | Database connectivity |
| `/history?limit=24` | Recent load, price and Berlin temperature |
| `/forecasts/latest?days=7` | Latest nonhistorical forecast; supports 7 or 14 days |
| `/performance/live` | Scored live forecasts from the PostgreSQL view |
| `/monitoring/freshness` | Latest timestamps and freshness checks |

For local API use, set PostgreSQL connection variables securely and run:

```powershell
python -m uvicorn weather_api:app --app-dir src --host 127.0.0.1 --port 8000
```

API documentation is available at http://127.0.0.1:8000/docs.

## Repository

```text
weather-energy-forecasting/
├── README.md
├── requirements.txt
├── .gitignore
├── src/
│   ├── refresh_history.py
│   ├── weather_model_pipeline.py
│   ├── weather_api.py
│   ├── weather_monitor.py
│   ├── capture_weather_forecast.py
│   ├── capture_day_ahead_snapshot.py
│   ├── fetch_entsoe_history.py
│   ├── fetch_historical_weather.py
│   ├── fetch_prepare_entsoe_generation.py
│   ├── prepare_*.py
│   ├── load_*.py
│   ├── analyze_*.py
│   ├── compare_*.py
│   └── audit_*.py and other research utilities
├── weather_airflow/
│   ├── Dockerfile
│   ├── compose.yaml
│   ├── run_refresh_task.py
│   ├── weather_failure_alert.py
│   └── dags/
│       ├── weather_energy_full_refresh.py
│       └── weather_energy_monitor.py
├── sql/
│   └── live_forecast_performance.sql
├── data/
│   ├── raw/
│   └── processed/
└── models/
```

The repository bundle includes additional pilot, inspection and backtesting scripts. The scheduled workflow uses `refresh_history.py` and `weather_model_pipeline.py`. Database schemas and source tables must exist before running the pipeline. The SQL file defines the live performance view after forecast tables exist.

## Limitations and future work

- Prices also depend on fuel costs, outages, imports, exports and market conditions. Add these data sources and test their incremental value.
- Historical measurements may not have been available at the forecast issue time. Use archived forecast vintages and publication timestamps to evaluate weather, demand and generation inputs without look-ahead.
- Expand rolling-origin tests across seasons and compare with published ENTSO-E day-ahead information available at issue time.
- Track missingness and source delays alongside freshness. Add prediction intervals and calibration checks.
- Local Airflow and FastAPI are development deployments. Use managed secrets, authentication, TLS and a production Airflow metadata database for deployment.

## Tools

Python, PostgreSQL, SQL, pandas, NumPy, scikit-learn, psycopg, Apache Airflow, Docker, FastAPI, Uvicorn, ENTSO-E Transparency Platform and Open-Meteo.

Keep credentials, API tokens, raw payloads, local logs and model artifacts out of Git.
