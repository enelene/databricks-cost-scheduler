#schedule_apps.py
# Databricks notebook source
import json
import pytz
from datetime import datetime
from databricks.sdk import WorkspaceClient

dbutils.widgets.text("apps_exceptions", "[]", "JSON string containing scheduling overrides")
dbutils.widgets.text("timezone", "UTC", "IANA timezone for schedule evaluation")
dbutils.widgets.text("default_start", "10", "Default start hour for untracked apps")
dbutils.widgets.text("default_end", "19", "Default end hour for untracked apps")

EXCEPTIONS_RAW = dbutils.widgets.get("apps_exceptions")

try:
    exceptions_list = json.loads(EXCEPTIONS_RAW)
    exceptions = {item["name"]: item for item in exceptions_list}
except Exception as e:
    print(f"Failed to parse exceptions json: {e}. Defaulting to empty registry.")
    exceptions = {}

# System Guardrail Defaults for Untracked Apps (configurable via job parameters)
DEFAULT_START = int(dbutils.widgets.get("default_start") or 10)
DEFAULT_END = int(dbutils.widgets.get("default_end") or 19)
DEFAULT_TIMEZONE = dbutils.widgets.get("timezone") or "UTC"
DEFAULT_WEEKEND = False

w = WorkspaceClient()

print("Scanning workspace for all live application deployments...")
all_apps = list(w.apps.list())
print(f"Discovered {len(all_apps)} application deployment(s) in total.\n")

tz = pytz.timezone(DEFAULT_TIMEZONE)
now = datetime.now(tz)
current_hour = now.hour
current_weekday = now.weekday()  # 5 = Saturday, 6 = Sunday

print(f"Current System Time: {now.strftime('%Y-%m-%d %H:%M:%S')} (Hour: {current_hour})")
print("-" * 60)

for app in all_apps:
    app_name = app.name
    app_status = app.compute_status.state.value if (app.compute_status and app.compute_status.state) else "UNKNOWN"

    # CONDITION A: The App is tracked in Git Config (Active Schedule Enforcement)
    if app_name in exceptions:
        rule = exceptions[app_name]
        start_h = int(rule.get("start", DEFAULT_START))
        end_h = int(rule.get("end", DEFAULT_END))
        work_on_weekend = rule.get("weekend", "False") == "True"

        is_allowed_hours = start_h <= current_hour < end_h
        is_allowed_runtime = is_allowed_hours if not (current_weekday >= 5 and not work_on_weekend) else False

        print(f"[!] Tracked App '{app_name}': Custom Uptime Window ({start_h}:00-{end_h}:00). State: {app_status}")

        if is_allowed_runtime:
            if app_status == "ACTIVE":
                print("    -> Action: App is running as scheduled. No action needed.")
            else:
                print(f"    -> Action: App is scheduled to be active. Force-starting app '{app_name}'...")
                try:
                    w.apps.start(app_name)
                except Exception as err:
                    print(f"    -> Error starting app: {err}")
        else:
            if app_status == "ACTIVE":
                print(f"    -> Action: App is running outside its scheduled window. Stopping app '{app_name}'...")
                try:
                    w.apps.stop(app_name)
                except Exception as err:
                    print(f"    -> Error stopping app: {err}")
            else:
                print("    -> Action: App is stopped outside its scheduled window. Leaving it off.")

    # CONDITION B: The App is untracked / new (Passive Guardrail Logic)
    else:
        print(f"[.] Untracked App '{app_name}': Evaluating passive cleanup rules. State: {app_status}")

        # Rule 1: If it's already off -> Leave it off completely (will never force-start)
        if app_status != "ACTIVE":
            print("    -> Action: App is stopped. Leaving it off.")
            continue

        # Rule 2 & 3: It is active. Check if it's currently running outside business hours
        is_business_hours = DEFAULT_START <= current_hour < DEFAULT_END
        is_allowed_runtime = is_business_hours if not (current_weekday >= 5 and not DEFAULT_WEEKEND) else False

        if not is_allowed_runtime:
            print(
                f"    -> Action: App left running outside business hours ({DEFAULT_START:02d}:00-{DEFAULT_END:02d}:00). Shutting down '{app_name}'...")
            try:
                w.apps.stop(app_name)
            except Exception as err:
                print(f"    -> Error stopping app: {err}")
        else:
            print("    -> Action: App is running inside business hours. Allowing developer to continue testing.")