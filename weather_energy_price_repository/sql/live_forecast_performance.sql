-- Run after the model_forecast tables have been created by the pipeline.
-- This view excludes historical tests and timestamps at or before issue time.
CREATE OR REPLACE VIEW analytics.live_forecast_performance AS
SELECT r.run_id, r.created_at_utc AS issued_at, s.series_name,
       count(*) AS scored_hours,
       avg(abs(v.prediction-s.actual)) AS model_mae,
       avg(abs(v.baseline-s.actual)) AS baseline_mae,
       avg(v.prediction-s.actual) AS bias,
       100.0 * (1 - avg(abs(v.prediction-s.actual)) /
           nullif(avg(abs(v.baseline-s.actual)),0)) AS improvement_pct
FROM analytics.model_forecast_scores s
JOIN analytics.model_forecast_values v USING (run_id,timestamp_utc,series_name)
JOIN analytics.model_forecast_runs r USING (run_id)
WHERE v.timestamp_utc > r.created_at_utc
  AND v.timestamp_utc < now()
  AND NOT coalesce((r.metadata->>'historical_test')::boolean,false)
GROUP BY r.run_id,r.created_at_utc,s.series_name;
