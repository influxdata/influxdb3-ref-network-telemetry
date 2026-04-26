# For maintainers

## Refreshing the license-validated volume artifact

Tier 2 (scenarios) and Tier 3 (smoke) both require a license-validated
`influxdb-data` volume so CI doesn't have to click a validation email
on every run. **Multi-node twist:** the validated volume must contain
the catalog state from a cluster where all five InfluxDB nodes have
booted at least once (so the catalog is fully populated and consistent).

1. Locally:
   ```
   make clean && INFLUXDB3_ENTERPRISE_EMAIL=ci+nt@example.com make up
   ```
2. Click the validation link in the email.
3. Wait until `make ps` shows all five InfluxDB nodes (`nt-ingest-1`,
   `nt-ingest-2`, `nt-query`, `nt-compact`, `nt-process`) as `healthy`.
4. Wait additional 60 s so the schedule plugins have had time to write
   `fabric_health` rows (proves the plugin writeback path works).
5. `make down` (preserves the volume).
6. Export:
   ```
   docker run --rm -v influxdb3-ref-network-telemetry_influxdb-data:/data -v "$PWD":/out busybox \
     sh -c "tar czf /out/influxdb-data.tar.gz -C /data ."
   ```
7. Upload `influxdb-data.tar.gz` as a GitHub Actions artifact named
   `influxdb-data-validated-nt`.

Refresh cadence: monthly, or when license terms change.

## Common gotchas

- 6-field cron OR `every:5s` schedule format — CONVENTIONS in the meta
  repo lists when to use which.
- LVC reads via `last_cache(table, cache_name)` TVF.
- DVC reads via `distinct_cache(table, cache_name)` TVF.
- Plugin write-back via httpx through ingest nodes (NOT
  `LineBuilder` / `influxdb3_local.write()`).
- Tables created via `/api/v3/configure/table` (or CLI), not sentinel
  rows. No `__init` filter needed in queries.
