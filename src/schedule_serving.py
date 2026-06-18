#schedule_serving.py
# Databricks notebook source
import json
import datetime
import pytz
from databricks.sdk import WorkspaceClient

dbutils.widgets.text("endpoints_exceptions", "[]", "JSON string containing serving overrides")
dbutils.widgets.text("timezone", "UTC", "IANA timezone for schedule evaluation")
dbutils.widgets.text("default_start", "10", "Default start hour for untracked endpoints")
dbutils.widgets.text("default_end", "19", "Default end hour for untracked endpoints")

EXCEPTIONS_RAW = dbutils.widgets.get("endpoints_exceptions")

try:
    exceptions_list = json.loads(EXCEPTIONS_RAW)
    exceptions = {item["name"]: item for item in exceptions_list}
except Exception as e:
    print(f"Failed to parse exceptions json: {e}. Defaulting to empty registry.")
    exceptions = {}

# System Guardrail Defaults for Untracked Endpoints (configurable via job parameters)
DEFAULT_START = int(dbutils.widgets.get("default_start") or 10)
DEFAULT_END = int(dbutils.widgets.get("default_end") or 19)
DEFAULT_TIMEZONE = dbutils.widgets.get("timezone") or "UTC"
DEFAULT_WEEKEND = False

w = WorkspaceClient()


def manage_endpoint_state(endpoint_name, action):
    path = f"/api/2.0/serving-endpoints/{endpoint_name}/config:{action}"
    try:
        w.api_client.do("POST", path)
        print(f"    -> Success: Transition request '{action}' issued for '{endpoint_name}'.")
    except Exception as e:
        print(f"    -> Error posting endpoint transition: {str(e)}")


print("Scanning workspace for active serving infrastructure endpoints...")
all_endpoints = list(w.serving_endpoints.list())
print(f"Discovered {len(all_endpoints)} serving model endpoint(s) total.\n")

tz = pytz.timezone(DEFAULT_TIMEZONE)
now = datetime.datetime.now(tz)
current_hour = now.hour
current_weekday = now.weekday()

print(f"Current System Time: {now.strftime('%Y-%m-%d %H:%M:%S')} (Hour: {current_hour})")
print("-" * 60)

for endpoint in all_endpoints:
    name = endpoint.name

    # Identify and skip External Models & Foundation APIs
    is_static_api = False

    if hasattr(endpoint, 'endpoint_type') and str(endpoint.endpoint_type) in ["EXTERNAL_MODEL", "FOUNDATION_MODEL_API"]:
        is_static_api = True
    elif hasattr(endpoint, 'config') and endpoint.config:
        if getattr(endpoint.config, 'external_model', None) is not None or getattr(endpoint.config, 'foundation_model',
                                                                                   None) is not None:
            is_static_api = True
        elif getattr(endpoint.config, 'served_entities', None):
            for entity in endpoint.config.served_entities:
                if getattr(entity, 'external_model', None) is not None or getattr(entity, 'foundation_model',
                                                                                  None) is not None:
                    is_static_api = True
                    break

    if is_static_api:
        print(f"[-] Endpoint '{name}': Detected as an EXTERNAL/FOUNDATION model route. Skipping.")
        continue

    # Get live deployment state
    current_state = endpoint.state.ready.value if (endpoint.state and endpoint.state.ready) else "UNKNOWN"

    if name not in exceptions and current_state != "READY": #todo add scale to zero
        print(
            f"[-] Endpoint '{name}' is currently {current_state} (Scaled to Zero or Stopped). Skipping.")
        continue

    # The Endpoint is tracked in Git Config (Active Schedule Enforcement)
    if name in exceptions:
        rule = exceptions[name]
        start_h = int(rule.get("start", DEFAULT_START))
        end_h = int(rule.get("end", DEFAULT_END))
        work_on_weekend = rule.get("weekend", "False") == "True"

        is_allowed_hours = start_h <= current_hour < end_h
        is_inside_allowed_window = is_allowed_hours if not (current_weekday >= 5 and not work_on_weekend) else False

        print(f"[!] Tracked Endpoint '{name}': Custom Window ({start_h}:00-{end_h}:00). State: {current_state}")

        if is_inside_allowed_window:
            if current_state == "READY":
                print("    -> Action: Endpoint is active as scheduled. Keeping it running.")
            else:
                print(
                    f"    -> Action: Endpoint is scaled down or sleeping during scheduled uptime. Waking endpoint '{name}' up...")
                manage_endpoint_state(name, "start")
        else:
            if current_state == "READY":
                print(
                    f"    -> Action: Endpoint is active outside its window. Scaling endpoint '{name}' down to zero...")
                manage_endpoint_state(name, "stop")
            else:
                print("    -> Action: Endpoint is already safely scaled down outside its window.")

    # If the Endpoint is untracked
    else:
        print(f"[.] Untracked Endpoint '{name}': Active resource discovered. State: {current_state}")

        is_business_hours = DEFAULT_START <= current_hour < DEFAULT_END
        is_inside_allowed_window = is_business_hours if not (current_weekday >= 5 and not DEFAULT_WEEKEND) else False

        if not is_inside_allowed_window:
            print(
                f"    -> Action: Endpoint left running outside business hours ({DEFAULT_START:02d}:00-{DEFAULT_END:02d}:00). Stopping '{name}'")
            manage_endpoint_state(name, "stop")
        else:
            print("    -> Action: Endpoint is running inside business hours.")