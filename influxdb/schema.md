# Network Telemetry schema

Reference for the six tables in the `nt` database. Tables are created
explicitly by `init.sh` via the configure API at first boot — no
sentinel rows are written, so caches and triggers can reference the
tables immediately and there is no `__init` row to filter out.

## Tables

| Table | Tags | Fields | Source | Retention |
|-------|------|--------|--------|-----------|
| `interface_counters` | site, switch, interface | in_bytes, out_bytes, in_pkts, out_pkts, in_errors, in_discards (int64), optical_power_dbm, ecn_marked_pkts, pfc_pause_frames (float64) | simulator (1 Hz/interface) | none |
| `bgp_sessions` | site, switch, peer_switch | state (utf8), prefixes_received, uptime_s (int64) | simulator (1 Hz/session) | none |
| `flow_records` | site, src_ip, dst_ip, src_switch, dst_switch, vrf | bytes, packets (int64), duration_ms (float64) | simulator (~5 k/s sampled) | none |
| `latency_probes` | site, src_switch, dst_switch | rtt_us (float64) | simulator (1 Hz/pair) | none |
| `fabric_health` | site, layer | status (utf8), spines_up, leaves_up, bgp_up (int64), ingress_bps, egress_bps, p95_latency_us, ecn_pct (float64) | plugin (`schedule_fabric_health`) | **24 hours** |
| `anomalies` | site, severity, kind, switch, interface | reason (utf8), value, started_at_ns (float64) | plugin (`schedule_anomaly_detector`) | none |

## Caches

- **Last Value Cache** `bgp_session_last` on `bgp_sessions` keyed by
  (site, switch, peer_switch). Powers the BGP up-count in the fabric
  banner; read by `schedule_anomaly_detector` for fast "current session
  state" lookups.
- **Distinct Value Cache** `src_ip_distinct` on `flow_records.src_ip`.
  Powers the source-IP typeahead in the UI — direct SQL fetch from the
  browser uses `distinct_cache('flow_records', 'src_ip_distinct')` for
  sub-millisecond prefix lookup.
- **Distinct Value Cache** `dst_ip_distinct` on `flow_records.dst_ip`.
  Available for future drill-downs (not used by v1 UI).

## Retention

- `fabric_health`: 24 hours. Demonstrates per-table retention. The
  schedule plugin writes one row every 5 s (~17 k rows/day), retention
  drops anything older.
- All other tables: no retention in the demo. `ARCHITECTURE.md` discusses
  production retention guidance (raw counters 7–30 days; flow records
  30–90 days depending on regulatory needs; anomalies indefinite).
