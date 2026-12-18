"""Airflow task failure callback. Webhook delivery is optional."""
def task_failure(context):
    import os
    import sys
    sys.path.insert(0,"/opt/weather/project/src")
    # Airflow invokes callbacks in its process, without the task wrapper.
    from weather_monitor import notify
    ti=context.get("task_instance")
    notify({"type":"weather_task_failure","dag_id":ti.dag_id if ti else None,
            "task_id":ti.task_id if ti else None,
            "run_id":context.get("run_id")})
