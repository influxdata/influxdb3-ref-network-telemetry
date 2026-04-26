# CLI Examples

Curated `influxdb3` commands and `curl` snippets for the `nt` cluster. Run via:

```
make cli-example name=<example>
```

(or copy the SQL into `make query sql='...'`)

## list-databases

```bash
influxdb3 show database --token "$TOKEN"
```

## list-tables

```bash
influxdb3 query --database nt --token "$TOKEN" "SHOW TABLES"
```

## show-triggers

```bash
influxdb3 show trigger --database nt --token "$TOKEN"
```

## fabric-state

Latest fabric_health rollup row:

```bash
influxdb3 query --database nt --token "$TOKEN" "SELECT * FROM fabric_health WHERE layer='plant' ORDER BY time DESC LIMIT 1"
```

## bgp-up-count

LVC-served BGP up-count:

```bash
influxdb3 query --database nt --token "$TOKEN" "SELECT COUNT(*) AS bgp_up FROM last_cache('bgp_sessions','bgp_session_last') WHERE state='established'"
```

## distinct-src-ips-prefix

DVC-served typeahead — prefix search on src_ip:

```bash
influxdb3 query --database nt --token "$TOKEN" "SELECT src_ip FROM distinct_cache('flow_records','src_ip_distinct') WHERE src_ip LIKE '10.4%' LIMIT 20"
```

## top-talkers-via-plugin

Direct call to the request plugin running on the query node:

```bash
curl -s -H "Authorization: Bearer $TOKEN" -X POST http://localhost:8181/api/v3/engine/top_talkers \
     -H "Content-Type: application/json" \
     -d '{"window_minutes":5,"limit":10}' | python3 -m json.tool | head -30
```

## src-ip-detail-via-plugin

```bash
curl -s -H "Authorization: Bearer $TOKEN" -X POST http://localhost:8181/api/v3/engine/src_ip_detail \
     -H "Content-Type: application/json" \
     -d '{"src_ip":"10.4.7.91"}' | python3 -m json.tool | head -40
```

## active-anomalies

```bash
influxdb3 query --database nt --token "$TOKEN" "SELECT time, kind, severity, switch, interface, reason, value FROM anomalies WHERE time > now() - INTERVAL '5 minutes' AND severity != 'info' ORDER BY time DESC LIMIT 20"
```

## retention-on-fabric-health

Confirm the 24h retention is set on `fabric_health` (not on other tables):

```bash
influxdb3 show table fabric_health --database nt --token "$TOKEN"
```
