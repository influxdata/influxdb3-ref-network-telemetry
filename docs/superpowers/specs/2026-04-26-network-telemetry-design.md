# `influxdb3-ref-network-telemetry` — Data Center Fabric Monitoring Design

**Date:** 2026-04-26
**Status:** Approved design. Implementation plan to follow in `influxdb3-reference-architectures/docs/superpowers/plans/`.
**Inherits from:** [`influxdb3-reference-architectures` portfolio design (2026-04-23, with amendments)](https://github.com/influxdata/influxdb3-reference-architectures/blob/main/docs/superpowers/specs/2026-04-23-reference-architectures-portfolio-design.md), [`CONVENTIONS.md`](https://github.com/influxdata/influxdb3-reference-architectures/blob/main/CONVENTIONS.md).
**Pattern reference:** [`influxdb3-ref-iiot`](https://github.com/influxdata/influxdb3-ref-iiot) for single-node UI/test/Makefile patterns; this repo introduces the **multi-node compose pattern** that the rest of the portfolio's clustered repos will inherit.

## 1. Goals

Ship a complete, runnable reference architecture that:

1. Boots end-to-end with `git clone && make up` in under three minutes (after one-time license validation), bringing up a **5-node InfluxDB 3 Enterprise cluster** behind a single docker-compose stack.
2. Demonstrates how InfluxDB 3 Enterprise — multi-node ingest/query/compact/process separation, Last Value Cache, Distinct Value Cache, Processing Engine schedule and request triggers, per-table retention, and the InfluxDB 3 query engine — solves a real data-center-fabric monitoring problem.
3. Tells a coherent fabric story (Clos topology with 8 spines × 16 leaves, BGP/ECMP, flow records, microbursts, ECN/PFC) at a scale (~10k pts/s) that genuinely earns the multi-node compose shape.
4. Establishes the **multi-node compose template** that the next clustered repos in the portfolio (Fleet, Data Center) inherit.

The repo serves both human developers evaluating clustered InfluxDB 3 Enterprise for fabric monitoring and AI coding agents grounding their work in a concrete clustered-deployment example.

## 2. Domain model

**Data center Clos fabric.** Two-layer leaf-spine topology, BGP-routed underlay, VXLAN/EVPN overlay (treated as opaque metadata in this demo).

| Level | Count | Tag |
|-------|-------|-----|
| Site (single fabric) | 1 (`dc-east-1`) | `site` |
| Spines | 8 (`spine-1`..`spine-8`) | `switch` |
| Leaves | 16 (`leaf-01`..`leaf-16`) | `switch` |
| Servers per rack (modeled as flow sources, not telemetry sources) | 48 per leaf = 768 total | n/a (only show up as flow `src_ip` / `dst_ip`) |
| Spine-leaf links (each leaf to every spine) | 128 | `interface` (each side has one) |
| Leaf-server downlinks | 768 | `interface` |
| Total fabric interfaces | **~1024** | — |
| BGP sessions (each leaf↔every spine) | 128 | tags: `switch`, `peer_switch` |
| Flow records (sampled, sFlow-like) | ~5,000/s | tags: `src_ip`, `dst_ip`, `src_switch`, `dst_switch`, `vrf` |
| Latency probes | continuous between spine pairs and leaf pairs | tags: `src_switch`, `dst_switch` |

Aggregate write rate at default config: **~10,000 points/sec.**

Vocabulary used throughout the demo, docs, and UI: **fabric, spine, leaf, ECMP, BGP session, flap, peer, prefix, flow record, sampled, top-N talkers, microburst, ECN-mark, PFC pause, oversubscription, hotspot.**

### 2.1 Per-switch signals

| Signal | Rate | Source class |
|--------|------|--------------|
| Interface counters per fabric interface (in/out bytes, packets, errors, discards, optical_power_dbm, ECN-marked, PFC pause frames) | 1 Hz per interface | `InterfaceCounters` |
| BGP session state + prefix count + uptime, per session | 1 Hz per session | `BGPSession` |
| Flow records (sampled, sFlow 1:4096) | event-driven, ~5 k/s aggregate | `FlowRecord` |
| Latency probe RTT between switch pairs | 1 Hz per pair (~64 pairs) | `LatencyProbe` |

### 2.2 Per-switch / per-flow config (in simulator)

Each switch has a small per-switch config block (interface count, port speeds, role). Flow synthesis uses a per-source-IP profile (sticky src_ip → dst_ip distributions, with a "noisy talker" generator that produces realistic top-talker distributions). The simulator round-robins each batch across the two ingest nodes.

### 2.3 Health and OEE-equivalent definitions

This domain doesn't have a clean OEE-style scalar. Instead, the dashboard rolls up to four buckets:

- **HEALTHY** — all spines and leaves up, all BGP sessions established, no interface > 90% utilization for ≥30 s, error rates within baseline.
- **DEGRADED** — at least one anomaly currently active that does not take traffic offline.
- **DOWN** — any spine offline, any leaf offline, fabric-wide BGP storm, or capacity below redundancy floor (≥ 50% of spines unreachable from any leaf).

The `schedule_fabric_health` plugin computes this status every 5 seconds and writes it to a `fabric_health` rollup table.

## 3. Schema

Four ingest tables, two plugin-written tables.

| Table | Tags | Fields | Source | Retention |
|-------|------|--------|--------|-----------|
| `interface_counters` | site, switch, interface | in_bytes, out_bytes, in_pkts, out_pkts, in_errors, in_discards (i64), optical_power_dbm, ecn_marked_pkts, pfc_pause_frames (f64) | simulator (1 Hz per interface) | none |
| `bgp_sessions` | site, switch, peer_switch | state (string), prefixes_received, uptime_s (i64) | simulator (1 Hz per session) | none |
| `flow_records` | site, src_ip, dst_ip, src_switch, dst_switch, vrf | bytes, packets (i64), duration_ms (f64) | simulator (event-driven, ~5 k/s) | none |
| `latency_probes` | site, src_switch, dst_switch | rtt_us (f64) | simulator (1 Hz per pair) | none |
| `fabric_health` | site, layer | status (string), spines_up, leaves_up, bgp_up (i64), ingress_bps, egress_bps, p95_latency_us, ecn_pct (f64) | plugin (`schedule_fabric_health`) | **24 hours** |
| `anomalies` | site, severity, kind, switch, interface | reason (string), value, started_at_ns (f64) | plugin (`schedule_anomaly_detector`) | none |

### 3.1 Table creation via the configure API (NEW PATTERN)

`init.sh` creates the database and **explicitly creates each table** via the `POST /api/v3/configure/table` HTTP API (or the equivalent `influxdb3 create table` CLI command — both surface the same configure endpoint internally), passing the full tag set, field types, and any per-table options (e.g., `retention_period_24h` for `fabric_health`).

This **replaces the sentinel-row pattern** that bess and iiot use (writing a `__init` row at timestamp 1ns to make the table exist so caches and triggers can reference it). The configure API is cleaner — no garbage rows leak into LVC/DVC reads, no `WHERE site <> '__init'` filter is needed in plugin or UI queries.

Caches and triggers are created **after** the tables exist, in this order:

1. `POST /api/v3/configure/database` — create database
2. `POST /api/v3/configure/table` × 6 — create the six tables with their schemas (and `fabric_health` with retention)
3. `POST /api/v3/configure/last_cache` — create LVC `bgp_session_last`
4. `POST /api/v3/configure/distinct_cache` × 2 — create DVCs `src_ip_distinct` and `dst_ip_distinct`
5. `POST /api/v3/configure/processing_engine_trigger` × 4 — register the four plugin triggers (or via `influxdb3 create trigger` CLI, equivalent)

This pattern becomes a CONVENTIONS amendment for the portfolio: **prefer explicit table creation via the configure API over sentinel writes** for any repo whose init script needs tables to exist before caches/triggers reference them.

### 3.2 Caches

- **Last Value Cache** `bgp_session_last` on `bgp_sessions` keyed by `(site, switch, peer_switch)` — 128-row in-memory cache. Powers the BGP up-count in the fabric banner and is read by anomaly detection for fast "current session state" lookups.
- **Distinct Value Cache** `src_ip_distinct` on `flow_records.src_ip` — powers the **typeahead** in the UI's source-IP search box. With ~5 k flow records/s, the underlying table grows fast; the DVC keeps prefix-search sub-millisecond regardless.
- **Distinct Value Cache** `dst_ip_distinct` on `flow_records.dst_ip` — same pattern, available for future drill-down on destinations (not used by v1 UI).

### 3.3 Retention

- **`fabric_health` — 24 hours.** This is the **exclusive teaching moment** for InfluxDB 3 Enterprise's per-table retention feature in this portfolio. Set at table-create time in `init.sh` (`influxdb3 update table fabric_health --retention-period 24h --database <db>` — or equivalent CLI). The schedule plugin writes one row every 5 s (~17 k rows/day), retention drops anything older. `ARCHITECTURE.md` calls this out and recommends typical production retention values for the other tables (raw counters 7–30 days; flow records 30–90 days depending on regulatory needs; anomalies indefinite).
- All other tables: no retention in the demo. `ARCHITECTURE.md` discusses production guidance.

## 4. Multi-node topology

**Five InfluxDB 3 Enterprise nodes plus the usual support services.** Each node runs in a single mode (or pair of modes for the process node), all share the same object store and catalog via the `influxdb-data` named volume.

### 4.1 Node roles

| Node | Mode | Container | Purpose |
|---|---|---|---|
| Ingest #1 | `ingest` | `nt-ingest-1` | Accepts writes from the simulator and the process node's plugin write-back. |
| Ingest #2 | `ingest` | `nt-ingest-2` | Same as #1. Simulator round-robins per batch; either node can serve all writes alone if the other is down. |
| Query | `query` | `nt-query` | Serves all read traffic — UI partials (FastAPI proxy), browser direct-fetches (typeahead SQL + request plugins), and external CLI. Hosts the two **request plugins**. |
| Compact | `compact` | `nt-compact` | Background compaction only. No HTTP traffic; not exposed in the compose port map. |
| Process | `process,query` | `nt-process` | Hosts the two **schedule plugins**. Reads via `influxdb3_local.query()` (local), writes back via httpx to ingest-1's `/api/v3/write_lp`. |

### 4.2 Why this exact split

- **Two ingest** (not one): production fabric-monitoring deployments rarely run a single ingest. Two is the minimum that lets the simulator demonstrate write distribution and provides a survival path if one ingest goes down.
- **One query** (not two): adding a second query node would muddy the teaching story without adding value at this scale. Repos that need multi-node *query* (e.g., Data Center monitoring) will demonstrate that pattern.
- **One compact**: not load-bearing, but spec-required as a separate role to show the four-mode shape.
- **One process** with `process,query`: schedule plugins need to read recent fabric data to compute rollups and detect anomalies. The cleanest read path is the node's own local query engine; an HTTP hop to the query node would add latency and a failure mode. The process node does NOT serve external query traffic — it just has the query engine available for plugin internals. This is the recommended mode combo for any process node in the portfolio.

### 4.3 Plugin write-back path

Schedule plugins running on the process node need to write rows back into `fabric_health` and `anomalies`. Three things make this work:

1. The shared `influxdb-data` named volume mounted at `/var/lib/influxdb3` on every node — this is where `token-bootstrap` writes the admin token JSON file. The process node mounts the volume read-only and reads the token at plugin-init time.
2. The schedule plugin uses **httpx** (a regular Python HTTP client, not the injected `influxdb3_local.write()`) to POST line protocol to `http://nt-ingest-1:8181/api/v3/write_lp?db=<db>&precision=nanosecond`, with `Authorization: Bearer <admin token>`. Documented in `ARCHITECTURE.md` and CONVENTIONS-as-amendment.
3. Failure handling: if ingest-1 is unreachable, the plugin retries against ingest-2. Implemented as a tiny round-robin client with one fallback hop. (Production would use a load balancer; the demo uses two static URLs to keep the compose simple.)

This is **a new convention** that the portfolio's existing CONVENTIONS.md does not cover — to be amended after this repo ships.

### 4.4 Compose stack (10 services)

```
token-bootstrap (one-shot)
    ↓ writes admin-token JSON to /var/lib/influxdb3/.<db>-operator-token
influxdb3-ingest-1 (ingest)
influxdb3-ingest-2 (ingest)
influxdb3-query (query)              — exposes 8181 to host
influxdb3-compact (compact)          — internal only
influxdb3-process (process,query)    — hosts schedule plugins
influxdb3-init (one-shot)            — creates DB, caches, retention, registers triggers
simulator                            — round-robins writes across ingest-1/ingest-2
ui                                   — FastAPI; browser direct-fetches go to influxdb3-query:8181
scenarios (profile-gated, one-shot)
```

All five InfluxDB nodes mount the same `influxdb-data` named volume at `/var/lib/influxdb3` (object store + catalog + token file). **Sharing the disk location is what guarantees catalog consistency across the cluster** — every node sees the same object store and the same catalog, so writes from one ingest node are visible to the query node, the process node, and the second ingest node without any explicit coordination. License validation happens once for the cluster — whichever node first validates marks the cluster licensed; the named volume preserves it across `make down`/`make up`.

Ports exposed to the host: `8181` (query node), `8182` (admin recovery on query node), `8080` (UI). Ingest, compact, and process nodes are reachable only from inside the compose network.

### 4.5 Healthchecks and dependencies

- Each InfluxDB node has its own `/health` healthcheck.
- `influxdb3-init` depends on all four server nodes being `service_started` (it waits for HTTP-readiness in its own loop).
- `simulator` depends on `influxdb3-ingest-1` healthy AND `influxdb3-ingest-2` healthy AND `influxdb3-init` completed.
- `ui` depends on `influxdb3-query` healthy AND `influxdb3-init` completed.
- `scenarios` depends on the same as `simulator`.
- `influxdb3-process` depends on `influxdb3-ingest-1` healthy (so plugin write-back has a target) AND `influxdb3-init` completed (so triggers are registered before plugins try to fire).

## 5. Processing Engine plugins

Four plugins. **No WAL plugins** — multi-node makes WAL ownership awkward, and schedule plugins on a dedicated process node tell a cleaner story for clustered ops.

| File | Type | Spec | Where it runs | Side effects |
|------|------|------|----------------|--------------|
| `schedule_fabric_health.py` | Schedule | `every:5s` | process node | Reads latest fabric counters/sessions/links via `influxdb3_local.query()`; writes one row per layer to `fabric_health` via httpx → ingest-1 |
| `schedule_anomaly_detector.py` | Schedule | `every:5s` | process node | Scans recent windows for anomalies (see § 5.2); writes detected anomalies to `anomalies` via httpx → ingest-1 |
| `request_top_talkers.py` | Request | `request:top_talkers` | query node | POST `{window_minutes, limit}` → JSON list of top src_ip aggregates |
| `request_src_ip_detail.py` | Request | `request:src_ip_detail` | query node | POST `{src_ip}` → composite payload (sparkline buckets + top destinations + leaf distribution + ECN %) |

### 5.1 Schedule format alternative

This repo demonstrates **the `every:` schedule format** as an alternative to the `cron:` format used in the other portfolio repos. Both are first-class Processing Engine schedule trigger specs:

- `cron:0 0 6,14,22 * * *` — 6-field cron, used in iiot's `schedule_shift_summary`.
- `every:5s` — interval-string, used here. Equivalent shorter forms: `every:1m`, `every:30s`, `every:1h`.

Use whichever fits the cadence: cron for shift boundaries / time-of-day rollups, `every:` for short, regular intervals (heartbeats, live rollups). This repo's CONVENTIONS amendment spells out when to pick which.

### 5.2 Anomaly detector specifics

`schedule_anomaly_detector` runs `every:5s` and checks four conditions on a sliding window:

| Condition | Window | Threshold | Anomaly `kind` |
|---|---|---|---|
| High utilization sustained | last 30 s | any interface > 90% utilization for the entire window | `high_util` |
| BGP session flapping | last 1 min | > 3 state changes per session | `bgp_flap` |
| Interface error rate | last 30 s vs prior 1 h | Z-score > 3 (above baseline) | `error_spike` |
| ECMP path imbalance | last 30 s | sibling spine-uplinks on the same leaf differ in load by > 30% | `ecmp_imbalance` |

Each detection writes a row to `anomalies` with the relevant tags (severity, kind, switch, interface) and fields (reason, value, started_at_ns). The detector keeps in-process state of "currently-firing anomalies" per (kind, switch, interface) so a sustained anomaly produces one row per minute (heartbeat) rather than one row per 5 s run. Cleared anomalies write a `severity=info` row with `reason="cleared"`.

### 5.3 Plugin pattern decisions

- **Two schedule plugins, intentionally** — one is a pure rollup (`fabric_health`), one runs detection logic with rolling windows + state (`anomaly_detector`). Same teaching pattern as iiot's two WAL plugins (instant transition-detect vs windowed/derivative): two patterns of plugin work, side-by-side.
- **Request plugins shape composite payloads.** The detail plugin runs four sub-queries internally and returns a single JSON payload. The browser does one fetch, gets the entire panel.
- **Plugin response shape:** return body dict directly (no `{status, body}` wrapper). Per CONVENTIONS.
- **`LineBuilder` is INJECTED, not imported.** The schedule plugins use httpx for the cross-node write — they don't use `LineBuilder`. The request plugins return JSON, also no `LineBuilder` use. So `LineBuilder` doesn't actually appear in this repo, but the gotcha still applies if anyone adds a WAL plugin later.
- **Process node admin token loading.** Plugin module-level code reads the token from `/var/lib/influxdb3/.<db>-operator-token` (mounted from the shared volume) once at import time. Documented as a portfolio-level convention amendment.

## 6. Scenarios

Two scenarios, mapping 1:1 to the two patterns the dashboard teaches.

### 6.1 `congestion_hotspot`

**One-line description (for `make scenario list`):** "leaf-07 / et-0/0/12 climbs to 94% utilization; anomaly detector fires; banner flips to DEGRADED."

**Steps:**
1. Wait 10 s for baseline.
2. Push `leaf-07 / et-0/0/12` interface_counters utilization from baseline ~30% to 94% over ~10 s (linear ramp). Hold at 94% for ~30 s.
3. The next `schedule_anomaly_detector` run within 5 s of the 30-s sustain window detects `high_util` and writes an `anomaly` row.
4. The next `schedule_fabric_health` run flips status to `degraded`.
5. Restore utilization to baseline. Within 5 s, anomaly detector writes a clear row; banner flips back to HEALTHY.

**Plugin exercised:** `schedule_anomaly_detector` (windowed-detection pattern). Total scenario runtime ~45 s.

### 6.2 `east_west_burst`

**One-line description:** "10× traffic burst from 10.4.7.91; typeahead finds it sub-ms; detail panel shows the spike."

**Steps:**
1. Wait 10 s for baseline.
2. Inject ~10× nominal flow_records volume from `src_ip=10.4.7.91` for 30 s (concentrated on one or two destinations).
3. **No fabric-level anomaly fires** — single-source bursts of east-west traffic don't (necessarily) breach fabric thresholds. The fabric stays HEALTHY in the banner.
4. Print step-by-step assertions for the demo runner: typeahead for `10.4` should return `10.4.7.91` in the top-N within 5 ms; the detail panel for that IP should show a vivid sparkline spike + the destination distribution.

**Plugin exercised:** `request_src_ip_detail` (composite-payload pattern). The user proactively explores via the typeahead — this is the scenario that justifies the typeahead UX.

### 6.3 Scenarios deliberately excluded from v1

- **`ingest_failover`** — kill `ingest-1`, simulator's writes continue to `ingest-2`, fabric_health doesn't blink. Compose shape supports it, but the kill mechanism is fiddly enough to brittle a CI test, and the dashboard story is "nothing changes" — visually unsatisfying. Document the topology supports it; ship it as a v2 scenario after the multi-node template is battle-tested.
- **`ecmp_imbalance`** — the anomaly detector handles this kind, but synthesizing it cleanly (must coordinate two interface counters' rates) is enough additional simulator work that v1 ships without it. The third anomaly type (`error_spike`) is fired naturally by `congestion_hotspot`'s side effects — when an interface saturates, error counts tick up.

## 7. UI

Same stack as iiot/bess: FastAPI + HTMX + Jinja2 + uPlot (vendored). Single-page dashboard.

### 7.1 Layout

```
┌──────────────────────────────────────────────────────────────────────────┐
│ FABRIC STATE: 🟢 HEALTHY · spines 8/8 · leaves 16/16 · BGP 128/128 up    │
├──────────────────────────────────────────────────────────────────────────┤
│ KPI ROW (5 tiles):                                                        │
│   Ingress Tbps · Egress Tbps · 95p latency · Flows/s · ECN-marked %       │
├──────────────────────────────────────────────────────────────────────────┤
│ FABRIC THROUGHPUT (last 10 min, 5-s buckets) — stacked area               │
│   spine layer · leaf uplinks · leaf downlinks                             │
├──────────────────────────────────────────────────────────────────────────┤
│ TOP-N TALKERS  ⚡ Processing Engine: 14 ms                                │
│   src_ip · bytes · packets · top dst · last 5 min                         │
├──────────────────────────────────────────────────────────────────────────┤
│ SOURCE IP SEARCH                                                          │
│   [ search by src_ip prefix... ]   ⚡ DVC SQL: 2 ms                       │
│   ↳ on selection: detail panel below                                      │
├──────────────────────────────────────────────────────────────────────────┤
│ SELECTED IP DETAIL  ⚡ Processing Engine: 47 ms                           │
│   10.4.7.91 · sparkline · top dests · leaf distribution · ECN %           │
│   (empty when nothing is selected)                                         │
├──────────────────────────────────────────────────────────────────────────┤
│ ACTIVE ANOMALIES                                                          │
│   leaf-07 / et-0/0/12  high_util  94% sustained 32 s                     │
│   leaf-12 ↔ spine-3    bgp_flap   4 events in last 1 min                 │
│   (empty when fabric is healthy)                                          │
└──────────────────────────────────────────────────────────────────────────┘
```

Aggregate-led: per-switch detail only surfaces in the anomalies panel (when there's a problem) or via the source-IP detail panel (when the user proactively searches).

### 7.2 Three teaching patterns side-by-side

This dashboard is the first in the portfolio to demonstrate **all three** ways of feeding data into a panel, each with its own latency badge:

| Pattern | Where the call goes | Used for |
|---|---|---|
| **Direct SQL via FastAPI** (Python proxy) | browser → `ui:8080/partials/...` → `influxdb3-query:8181/api/v3/query_sql` | Fabric banner, KPI row, throughput chart, anomalies table |
| **Direct SQL from browser** (DVC) | browser → `influxdb3-query:8181/api/v3/query_sql` directly | Source-IP typeahead. Sub-ms badge teaches DVC speed. |
| **Request plugin from browser** (Processing Engine) | browser → `influxdb3-query:8181/api/v3/engine/<name>` directly | Top-N talkers, source-IP detail. Shaped composite payloads. |

`README.md` and `ARCHITECTURE.md` § "UI data flow" walk through when to pick each, with the iiot-style callout box.

### 7.3 Panel-to-source mapping

| Panel | Source | Endpoint / query |
|-------|--------|-------------------|
| Fabric state banner | direct SQL via FastAPI | reads latest row from `fabric_health`; uses LVC on `bgp_sessions` for the BGP up-count |
| KPI row | direct SQL via FastAPI | aggregates over `flow_records` and `interface_counters` for the last minute |
| Throughput chart | direct SQL via FastAPI | per-layer 5-s buckets via `date_bin` over `interface_counters` last 10 min |
| **Top-N talkers** | **`request_top_talkers` plugin** | **POST `/api/v3/engine/top_talkers`** |
| **Source IP search** | **direct SQL from browser** | **`SELECT DISTINCT src_ip FROM distinct_cache('flow_records', 'src_ip_distinct') WHERE src_ip LIKE '<prefix>%' LIMIT 20`** |
| **Source IP detail** | **`request_src_ip_detail` plugin** | **POST `/api/v3/engine/src_ip_detail`** |
| Active anomalies | direct SQL via FastAPI | `SELECT … FROM anomalies WHERE time > now() - INTERVAL '5 minutes' ORDER BY time DESC LIMIT 20` |

### 7.4 Browser-facing URL split (recap from CONVENTIONS)

`INFLUX_URL=http://influxdb3-query:8181` is the in-compose URL used by the FastAPI backend.
`INFLUX_PUBLIC_URL=http://localhost:8181` is the URL passed to the browser for the three direct-fetch patterns.

### 7.5 Polling cadence

| Panel | Cadence |
|-------|---------|
| Fabric banner | 5 s (matches plugin cadence) |
| KPI row | 5 s |
| Throughput chart | 10 s (chart redraw is more expensive) |
| Top-N talkers | 5 s |
| Source IP search | on keypress (debounced 200 ms) |
| Source IP detail | on selection only (no polling — user-driven) |
| Active anomalies | 5 s |

All cadences configurable via env vars on the `ui` service.

### 7.6 Styling

One `app.css`, dark-friendly, no CSS framework. Adapts the iiot palette with a green/yellow/red banner accent. Same approach as iiot.

## 8. Compose, license, Makefile

Inherits the portfolio shared conventions but extends them for multi-node:

- **Compose stack:** ten services (§ 4.4).
- **Token bootstrap:** one shared admin token written to the `influxdb-data` named volume by the `token-bootstrap` service, read by every consumer (init script, simulator, UI, process node's plugin write-back code).
- **License flow:** unchanged — first node to start validates the cluster license; volume preserves it.
- **Makefile targets:** identical to iiot — `up`, `down`, `clean`, `scenario`, `cli`, `cli-example`, `test`, `test-unit`, `test-scenarios`, `test-smoke`, `lint`, `format`, `demo`, `demo-fresh`. The `cli` target shells into `influxdb3-query` (the natural place for ad-hoc queries).

### 8.1 Multi-node CLI gotcha

`make cli-example name=<foo>` and `make query` need to know which node to talk to. They default to the **query node** for SELECT-shaped commands and to **ingest-1** for any rare CLI command that writes (none in v1). Documented in `ARCHITECTURE.md`.

## 9. Testing

Three tiers, identical structure to bess/iiot.

### 9.1 Tier 1 — Plugin unit tests (`tests/test_plugins/`)

- `test_schedule_fabric_health.py` — fakes `influxdb3_local.query()` with canned counters/BGP rows; fakes the httpx write-back and asserts the line protocol payload. Verifies status-string logic, layer rollup math.
- `test_schedule_anomaly_detector.py` — fakes the four window queries, asserts each anomaly type fires under the right conditions and doesn't fire below threshold; asserts the once-per-minute heartbeat for sustained anomalies and the cleared-row on recovery.
- `test_request_top_talkers.py` — fakes flow_records + DVC enumeration; asserts the response shape and ordering.
- `test_request_src_ip_detail.py` — fakes the four sub-queries; asserts the composite payload shape.

Plus tier-1 tests for the simulator (signals, writer with round-robin), the FastAPI queries, and the round-robin httpx client used by the schedule plugins.

### 9.2 Tier 2 — Scenario tests (`tests/test_scenarios/`)

One file per scenario. Uses `testcontainers-python` to run the full **5-node compose** in a side-stack. Tests write synthetic data via either ingest node and assert the expected outcomes (anomaly row written, fabric_health status flips, src_ip detail returns expected shape).

Multi-node testcontainers is meaningfully harder than single-node — first time the portfolio attempts it. **`FOR_MAINTAINERS.md` and `ARCHITECTURE.md` both flag this as the trickiest test surface in the portfolio so far.** The plan includes an iteration phase for the testcontainers harness (similar to iiot's known limitation).

### 9.3 Tier 3 — Smoke test (`tests/test_smoke.py`)

Runs `make up`, waits for *all five* InfluxDB nodes to be healthy, lets the simulator run ~30 s, queries 5 key metrics, verifies plugin write-back is happening (anomalies table at least empty-but-queryable, fabric_health table populating at the 5-s cadence), hits UI partials, runs `make down`. Slower than iiot's smoke (~5 min) due to multi-node spin-up.

### 9.4 CI

Four workflows (per portfolio § 9.4): `unit.yml` (push), `scenarios.yml` (PR), `smoke.yml` (main + nightly, with the license-validated multi-node volume artifact), `lint.yml` (push). `FOR_MAINTAINERS.md` documents the volume-refresh process — multi-node-specific note: the validated volume needs all five nodes to have run at least once for the catalog to be consistent.

## 10. Documentation set

Same set as iiot (`README.md`, `ARCHITECTURE.md`, `SCENARIOS.md`, `CLI_EXAMPLES.md`, `FOR_MAINTAINERS.md`, `influxdb/schema.md`, `diagrams/architecture.png`), with the following multi-node-specific additions:

- **`README.md`** opens with the **5-node topology diagram** (mermaid) — the most distinctive thing about this repo.
- **`ARCHITECTURE.md` § "Multi-node compose" (NEW)** — details the role of each node, the plugin write-back path, the token-share pattern via the named volume, the simulator's round-robin, and a "how to scale this further" subsection (more ingest nodes, multiple query nodes, replication for HA).
- **`ARCHITECTURE.md` § "Per-table retention"** — explains the 24h retention on `fabric_health` and recommends production retention values for the other tables.
- **`ARCHITECTURE.md` § "Three patterns for feeding a UI panel"** — the SQL-via-backend / SQL-from-browser-DVC / Request-plugin-from-browser teaching trio.
- **`CLI_EXAMPLES.md`** includes commands that demonstrate the multi-node split: `show triggers` against query (returns request triggers) vs against process (returns schedule triggers); `show table` against any node returns the same catalog (catalog is shared via the volume).

## 11. Enterprise feature coverage

| Feature | Where it shows up |
|---------|-------------------|
| Multi-node ingest (×2) | `nt-ingest-1` + `nt-ingest-2`; simulator round-robins |
| Multi-node split (ingest / query / compact / process) | Five-node compose; each role on its own node (process pairs with query) |
| Last Value Cache | `bgp_session_last`; powers the BGP up-count and is read by `schedule_anomaly_detector` |
| Distinct Value Cache | `src_ip_distinct`; powers the typeahead, demonstrated explicitly with a latency badge |
| **Per-table retention** | `fabric_health` has 24h retention. **Exclusive** to this repo in the portfolio so far. |
| **Schedule trigger via `every:` syntax** | both schedule plugins use `every:5s`. **Exclusive** to this repo in the portfolio so far. |
| **Schedule plugin with cross-node write-back** | both schedule plugins use httpx → ingest node's `/api/v3/write_lp`. **New convention** introduced by this repo, codified in CONVENTIONS afterwards. |
| Request trigger | two request plugins (`top_talkers`, `src_ip_detail`) on the query node, called direct from the browser with latency badges |
| Custom UI | FastAPI + HTMX + uPlot dashboard with three teaching patterns (SQL via backend, SQL from browser, request plugin from browser) |

## 12. Non-goals (explicit)

- **No WAL plugins.** Multi-node WAL ownership is not part of the v1 story; schedule + request cover the demo's needs.
- **No replication / disaster recovery.** That's the O&G repo's job.
- **No K8s / Helm / Terraform manifests.** Same portfolio-wide deferral.
- **No production-grade auth.** Plugins use the admin token. README and `ARCHITECTURE.md` discuss scoped tokens for production.
- **No external load balancer.** The simulator round-robins; the UI talks to the query node directly. Production would add a real LB.
- **No live failover scenario in v1.** The compose shape supports it (kill an ingest, traffic continues), but ship it as v2 once the multi-node template settles.

## 13. Implementation sequencing

The implementation plan (in `influxdb3-reference-architectures/docs/superpowers/plans/`) follows the bess/iiot phase pattern, adapted:

1. Repo scaffolding
2. Simulator (signals, writer with round-robin, scenarios stub)
3. **Multi-node compose + init.sh + Makefile** (the biggest new chunk vs iiot)
4. Manual checkpoint #1: stack-up health, simulator writing, query-node SELECT works, retention applied
5. Scenarios
6. Plugins (4) — schedule with cross-node write-back is the new pattern; unit tests fake httpx
7. Manual checkpoint #2: full end-to-end with plugins firing
8. UI (with the new typeahead + detail panels)
9. Tier 2 + 3 tests + CI
10. Docs (with the multi-node topology diagram and the new ARCHITECTURE.md sections)
11. Ship to GitHub + meta-repo README + meta-repo CONVENTIONS amendments capturing the multi-node patterns

The plan's **final task** also amends the meta-repo's `CONVENTIONS.md` and the portfolio spec's amendment log with the new conventions this repo introduces (cross-node plugin write-back, `every:` schedule syntax preference rules, multi-node compose template).

## 14. Open questions (to resolve during implementation)

- **Exact `mode` flag values** — the spec assumes `ingest`, `query`, `compact`, and the combo `process,query` for the process node. The exact CLI flag spelling and any subtle flags (`--node-id` per node, `--cluster-id`) need verification against the current `influxdb:3-enterprise` image. Phase 0 of the implementation plan checks this first and amends the spec if reality differs.
- **`/api/v3/configure/*` endpoint shapes.** The spec describes the intent (explicit table creation with retention, then caches, then triggers, all via the configure API) but the exact request bodies and endpoint paths need verification. Phase 0 confirms with `curl -X POST .../api/v3/configure/database` and similar against a running container; the implementation plan codifies the actual JSON shapes used.
- **Schedule trigger `every:` format granularity.** Confirm `every:5s` is supported (vs minimum 1s, or 1m). If 5s isn't supported, fall back to the equivalent cron `*/5 * * * * *`. Document the actual minimum in the CONVENTIONS amendment.
- **`influxdb3_local.query()` on a `process,query` node.** Verify that plugin queries work without an explicit endpoint — assumed to be local. If they require a target node, plugins fall back to httpx for reads as well.

**Catalog consistency under two ingest nodes** is no longer an open question — sharing the `influxdb-data` named volume across all five nodes makes them see the same object store and catalog. Concurrent writes from `nt-ingest-1` and `nt-ingest-2` are immediately visible to `nt-query` and `nt-process`. This is documented in §4.4.

These remaining open questions are all "Phase 0" items in the implementation plan — checked first, with amendments captured before Phase 1 starts.
