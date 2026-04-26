# Scenarios

Two scenarios. Each is a Python script under `simulator/scenarios/`.
Run with:

```
make scenario name=<scenario>
```

## congestion_hotspot

**One-line:** `leaf-07 / et-0/0/12` climbs to 94% utilization; anomaly detector fires; banner flips DEGRADED.

**Steps:**
1. Wait 10 s baseline at ~30% on the target interface.
2. Ramp utilization 30% → 94% over 10 s.
3. Hold at 94% for 30 s. The next `schedule_anomaly_detector` run within 5 s of crossing the 30-s sustain window writes a `kind=high_util` row.
4. Recovery: drop back to 30%. The detector writes a `severity=info, reason="cleared"` row on its next tick.

**Plugin exercised:** `schedule_anomaly_detector` (windowed-detection pattern).

**What to watch in the dashboard:**
- Banner flips RUNNING → DEGRADED.
- Active anomalies panel populates with the high_util row.
- Throughput chart shows leaf_uplink layer climbing.

**Verify with SQL:**

```sql
SELECT time, kind, severity, switch, interface, reason, value
FROM anomalies
WHERE switch='leaf-07' AND interface='et-0/0/12'
ORDER BY time DESC LIMIT 5;
```

## east_west_burst

**One-line:** 10× traffic burst from `10.4.7.91`; typeahead finds it sub-ms; detail panel shows the spike.

**Steps:**
1. Wait 10 s baseline.
2. Inject ~200 extra flow records per second from `src_ip=10.4.7.91` for 30 s.
3. **No fabric-level anomaly fires** — single-source bursts don't necessarily breach thresholds. Banner stays HEALTHY.
4. The DVC has now picked up `10.4.7.91`; the user discovers the burst proactively via the source-IP search box.

**Plugin exercised:** `request_src_ip_detail` (composite-payload pattern, called by the user via the detail panel).

**What to watch in the dashboard:**
- Type "10.4" in the source-IP search box. The DVC SQL latency badge shows sub-ms; `10.4.7.91` appears in results.
- Click it. The detail panel populates: sparkline shows the spike, top destinations are concentrated on a few `dst_ip`, leaf distribution narrows.

**Verify with SQL:**

```sql
SELECT src_ip FROM distinct_cache('flow_records','src_ip_distinct') WHERE src_ip LIKE '10.4%' LIMIT 20;
```

(should include `10.4.7.91`)
