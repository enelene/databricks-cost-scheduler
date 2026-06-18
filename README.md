# Databricks Cost Scheduler

A small [Databricks Asset Bundle (DAB)](https://docs.databricks.com/en/dev-tools/bundles/index.html)
that automatically **starts and stops Databricks Apps and Model Serving endpoints on a schedule**
to cut idle compute cost — turning resources off outside business hours and back on when they're
needed.

Everything ships as a self-contained bundle: deploy and run it with two CLI commands. **No CI/CD
pipeline is required.**

```bash
databricks bundle deploy -t dev
databricks bundle run schedule_apps   -t dev
databricks bundle run schedule_serving -t dev
```

---

## Why

Databricks Apps and always-on Model Serving endpoints keep billing while they're up, even when
nobody is using them (nights, weekends, idle dev resources). This bundle deploys two lightweight
jobs that periodically reconcile the *desired* uptime window against the *actual* state of each
resource and start/stop accordingly.

- **Apps job** — lists every App in the workspace and stops any that are running outside their
  allowed window (and starts the ones that should be up).
- **Serving job** — lists every Model Serving endpoint and scales it to zero / wakes it up based on
  its window. External and Foundation Model API endpoints are detected and skipped.

Resources can be **tracked** (given an explicit window) or **untracked** (covered by a safe default
"business hours" guardrail).

---

## How it works

```
                       cron trigger (per target timezone)
                                   │
          ┌────────────────────────┴────────────────────────┐
          ▼                                                  ▼
  schedule_apps job                                 schedule_serving job
  (src/schedule_apps.py)                            (src/schedule_serving.py)
          │                                                  │
   WorkspaceClient().apps.list()              WorkspaceClient().serving_endpoints.list()
          │                                                  │
   for each App:                                     for each endpoint:
     tracked?  → enforce its window                   external/foundation? → skip
     untracked? → business-hours guardrail            tracked?   → enforce its window
     start() / stop()                                 untracked? → business-hours guardrail
                                                       start (wake) / stop (scale to zero)
```

Decision logic per resource:

| Resource is...        | Inside its window                | Outside its window                 |
|-----------------------|----------------------------------|------------------------------------|
| **Tracked** (has rule)| Start if stopped                 | Stop / scale to zero if running    |
| **Untracked** (default)| Leave running (don't force-start)| Stop if it was left running        |

The untracked path is intentionally conservative: it **never force-starts** a resource it doesn't
know about — it only shuts down things left running outside business hours.

---

## Repository layout

```
.
├── databricks.yml                  # Bundle definition: variables + dev/prod targets
├── resources/
│   ├── compute.yml                 # Single-node job cluster definitions
│   ├── schedule_apps.job.yml       # Apps scheduler job + cron
│   └── schedule_serving.job.yml    # Serving scheduler job + cron
├── src/
│   ├── schedule_apps.py            # Apps reconciliation logic (Databricks notebook)
│   └── schedule_serving.py         # Serving reconciliation logic (Databricks notebook)
├── configs/
│   └── example.json                # Schema reference for schedule overrides
├── .gitignore
└── LICENSE
```

---

## Prerequisites

- [Databricks CLI](https://docs.databricks.com/en/dev-tools/cli/install.html) v0.218+ (the one that
  supports asset bundles).
- A Databricks workspace where you can create jobs and have permission to start/stop Apps and
  serving endpoints.
- Authentication configured via either:
  - a CLI profile — `databricks configure` (or an entry in `~/.databrickscfg`), then add
    `-p <profile>` to the commands; **or**
  - environment variables:
    ```bash
    export DATABRICKS_HOST=https://<your-workspace>.cloud.databricks.com
    export DATABRICKS_TOKEN=<your-personal-access-token>
    ```

> The example cluster config in `resources/compute.yml` uses Azure node types
> (`Standard_DS3_v2`). If you're on AWS or GCP, change `node_type_id` (and remove `azure_attributes`)
> to a valid node type for your cloud.

---

## Quickstart

```bash
# 1. Validate the bundle
databricks bundle validate -t dev

# 2. Deploy the jobs to your workspace
databricks bundle deploy -t dev

# 3. Trigger a run on demand (works even while the schedule is paused)
databricks bundle run schedule_apps    -t dev
databricks bundle run schedule_serving -t dev
```

That's it. The jobs are now in your workspace and will appear under **Workflows**.

### dev vs prod

| Target | Mode          | Behaviour                                                                                  |
|--------|---------------|--------------------------------------------------------------------------------------------|
| `dev`  | `development` | Resources are prefixed with your username and **schedules are auto-paused** — a deploy never starts touching resources by itself. Trigger runs manually with `databricks bundle run`. Great for testing. |
| `prod` | `production`  | Schedules run automatically on their cron expression.                                      |

`dev` is the default target, so `-t dev` is optional. Deploy to production with `-t prod`.

---

## Configuration

All behaviour is driven by bundle **variables** with safe defaults, so the bundle deploys and runs
without any edits. Out of the box both exception lists are empty (`[]`), meaning only the untracked
business-hours guardrail applies.

| Variable               | Default | Description                                                            |
|------------------------|---------|------------------------------------------------------------------------|
| `apps_exceptions`      | `[]`    | JSON array of per-App schedule rules.                                  |
| `endpoints_exceptions` | `[]`    | JSON array of per-endpoint schedule rules.                             |
| `timezone`             | `UTC`   | IANA timezone for the cron triggers **and** the in-job time checks.    |
| `business_start_hour`  | `10`    | Default window start hour (0–23) for untracked resources.              |
| `business_end_hour`    | `19`    | Default window end hour (0–23) for untracked resources.                |

### Schedule rule schema

Each entry in `apps_exceptions` / `endpoints_exceptions` looks like this (see
[`configs/example.json`](configs/example.json)):

```json
{ "name": "my-model-endpoint", "start": "10", "end": "19", "weekend": "False" }
```

- `name` — exact App or endpoint name as it appears in the workspace.
- `start` / `end` — uptime window in 24-hour format (e.g. up from 10:00 to 19:00).
- `weekend` — `"True"` to also keep it up on Saturday/Sunday, `"False"` otherwise.

### Three ways to set values

**1. CLI override (no file edits) — good for a one-off:**

```bash
databricks bundle run schedule_serving -t dev \
  --var='timezone=Europe/Berlin' \
  --var='endpoints_exceptions=[{"name":"my-model-endpoint","start":"10","end":"19","weekend":"False"}]'
```

**2. Edit the defaults** in [`databricks.yml`](databricks.yml) under `variables:` if you want them
baked into the bundle.

**3. Per-target override** in `databricks.yml` (uncomment the `variables:` block under
`targets.prod`) to give prod its own values while keeping dev empty.

---

## Schedules

| Job                | Default cron (Quartz)   | Meaning                              |
|--------------------|-------------------------|--------------------------------------|
| `schedule_apps`    | `0 0 * ? * MON-FRI`     | Top of every hour, Monday–Friday.    |
| `schedule_serving` | `15 0 * * * ?`          | At HH:00:15 every hour, every day.   |

Both run in the `timezone` you configure. Edit the `quartz_cron_expression` in
`resources/*.job.yml` to change cadence.

---

## Notes & safety

- The jobs act on **every** App / endpoint in the workspace they're deployed to. Start in the `dev`
  target (schedules paused) and trigger manual runs to confirm the behaviour and read the log output
  before enabling it in production.
- The serving job skips external models and Foundation Model API routes automatically.
- Update the `Copyright (c) 2026 Enele` line in [`LICENSE`](LICENSE) with your own name before
  publishing.

## License

[MIT](LICENSE) — provided as-is, with no warranty. Use at your own risk.
