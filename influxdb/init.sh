#!/usr/bin/env bash
# Runs inside the influxdb3-init container after the cluster is up.
# Idempotent: safe to re-run.
#
# Creates the nt database, all six tables (with explicit schemas via the
# configure API so caches/triggers can reference them without a sentinel-
# row trick), the LVC and two DVCs, and (in Task 17) the four Processing
# Engine triggers. Targets the query node for all calls — the catalog is
# shared via the influxdb-data volume so every node sees the same state.

set -euo pipefail

INFLUX_HOST="${INFLUX_HOST:-http://nt-query:8181}"
INFLUX_DB="${INFLUX_DB:-nt}"
TOKEN_FILE="/var/lib/influxdb3/.nt-operator-token"
PLAIN_TOKEN_FILE="/var/lib/influxdb3/.nt-token-plain"

log() { echo "[init] $*"; }

wait_for_api() {
    local url="${INFLUX_HOST}/health"
    for _ in $(seq 1 120); do
        if curl -s --max-time 2 -o /dev/null "$url"; then return 0; fi
        sleep 1
    done
    echo "[init] FATAL: ${INFLUX_HOST} API did not become ready" >&2
    exit 1
}

read_token_json() {
    sed -n 's/.*"token"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$1" | head -n1
}

ensure_token() {
    if [[ ! -s "${TOKEN_FILE}" ]]; then
        echo "[init] FATAL: ${TOKEN_FILE} missing — token-bootstrap failed" >&2
        exit 1
    fi
    if [[ ! -s "${PLAIN_TOKEN_FILE}" ]]; then
        read_token_json "${TOKEN_FILE}" > "${PLAIN_TOKEN_FILE}"
        chmod 600 "${PLAIN_TOKEN_FILE}"
    fi
    log "admin token present"
}

cli() {
    local token
    token=$(read_token_json "${TOKEN_FILE}")
    influxdb3 "$@" --host "${INFLUX_HOST}" --token "${token}"
}

idempotent() {
    local label="$1"; shift
    local out
    if out=$(cli "$@" 2>&1); then
        log "created ${label}"
    elif echo "$out" | grep -qE "already exists|Conflict|409"; then
        log "${label} already exists"
    else
        echo "[init] FATAL while creating ${label}: $out" >&2
        exit 1
    fi
}

ensure_database() {
    idempotent "database ${INFLUX_DB}" create database "${INFLUX_DB}"
}

# Explicit table creation. No sentinel rows.
# Each `create table` gives the full tag set + field schema. The
# fabric_health table additionally gets a 24h retention period.
ensure_tables() {
    # interface_counters: per-interface telemetry (1 Hz × ~1024 interfaces)
    idempotent "table interface_counters" create table interface_counters \
        --database "${INFLUX_DB}" \
        --tags site,switch,interface \
        --fields "in_bytes:int64,out_bytes:int64,in_pkts:int64,out_pkts:int64,in_errors:int64,in_discards:int64,optical_power_dbm:float64,ecn_marked_pkts:float64,pfc_pause_frames:float64"

    # bgp_sessions: per-session state (1 Hz × 128 sessions)
    # NOTE (Phase 0 finding): CLI string field type is `utf8`, NOT `string`.
    idempotent "table bgp_sessions" create table bgp_sessions \
        --database "${INFLUX_DB}" \
        --tags site,switch,peer_switch \
        --fields "state:utf8,prefixes_received:int64,uptime_s:int64"

    # flow_records: sampled (sFlow-like) per-flow records (~5k/s)
    idempotent "table flow_records" create table flow_records \
        --database "${INFLUX_DB}" \
        --tags site,src_ip,dst_ip,src_switch,dst_switch,vrf \
        --fields "bytes:int64,packets:int64,duration_ms:float64"

    # latency_probes: switch-pair RTT probes (1 Hz × 64 pairs)
    idempotent "table latency_probes" create table latency_probes \
        --database "${INFLUX_DB}" \
        --tags site,src_switch,dst_switch \
        --fields "rtt_us:float64"

    # fabric_health: rollup written by schedule_fabric_health every 5s.
    # 24h retention demonstrates per-table retention.
    # NOTE (Phase 0 finding): CLI string field type is `utf8`, NOT `string`.
    idempotent "table fabric_health" create table fabric_health \
        --database "${INFLUX_DB}" \
        --tags site,layer \
        --fields "status:utf8,spines_up:int64,leaves_up:int64,bgp_up:int64,ingress_bps:float64,egress_bps:float64,p95_latency_us:float64,ecn_pct:float64" \
        --retention-period 24h

    # anomalies: rows written by schedule_anomaly_detector when problems
    # are detected. No retention — historical anomalies stick around.
    # NOTE (Phase 0 finding): CLI string field type is `utf8`, NOT `string`.
    idempotent "table anomalies" create table anomalies \
        --database "${INFLUX_DB}" \
        --tags site,severity,kind,switch,interface \
        --fields "reason:utf8,value:float64,started_at_ns:float64"
}

ensure_caches() {
    # LVC on bgp_sessions (one row per leaf↔spine session pair)
    idempotent "last_cache bgp_session_last" create last_cache bgp_session_last \
        --database "${INFLUX_DB}" --table bgp_sessions

    # DVCs on flow_records src/dst IPs (powers the typeahead)
    idempotent "distinct_cache src_ip_distinct" create distinct_cache src_ip_distinct \
        --database "${INFLUX_DB}" --table flow_records --columns src_ip
    idempotent "distinct_cache dst_ip_distinct" create distinct_cache dst_ip_distinct \
        --database "${INFLUX_DB}" --table flow_records --columns dst_ip
}

ensure_plugin_packages() {
    # The schedule plugins import httpx (via _writeback). The plugin venv
    # ships empty, so install httpx on every node that runs plugins.
    # nt-process: schedule plugins. nt-query: request plugins (no httpx
    # dependency today, but keep parity for future plugin work).
    local token
    token=$(read_token_json "${TOKEN_FILE}")
    for host in http://nt-process:8181 http://nt-query:8181; do
        log "installing plugin packages on ${host}"
        if out=$(influxdb3 install package httpx \
            --host "${host}" --token "${token}" 2>&1); then
            log "  → httpx installed on ${host}"
        elif echo "$out" | grep -qiE "already (installed|satisfied)"; then
            log "  → httpx already present on ${host}"
        else
            # Don't hard-fail — the package may already be present from
            # a prior run and the CLI returns non-zero anyway. Surface
            # the output so a real failure is visible in the init log.
            log "  → install package output: $out"
        fi
    done
}

ensure_triggers() {
    log "registering processing-engine triggers"

    # Drop any pre-existing triggers from prior runs that may have been
    # created without a node-spec (default "all"). On a fresh volume this
    # is a no-op; on a re-run it recreates triggers with the correct
    # node-spec so they only execute on the intended node.
    for t in fabric_health anomaly_detector top_talkers src_ip_detail; do
        cli delete trigger "${t}" --database "${INFLUX_DB}" --force 2>/dev/null || true
    done

    # Schedule triggers — pinned to nt-process so they only execute there.
    # Without --node-spec, every node with --plugin-dir tries to run the
    # trigger and the ones that don't have httpx in their venv crash.
    idempotent "trigger fabric_health" create trigger \
        --database "${INFLUX_DB}" \
        --trigger-spec "every:5s" \
        --path "schedule_fabric_health.py" \
        --node-spec "nodes:nt-process" \
        fabric_health

    idempotent "trigger anomaly_detector" create trigger \
        --database "${INFLUX_DB}" \
        --trigger-spec "every:5s" \
        --path "schedule_anomaly_detector.py" \
        --node-spec "nodes:nt-process" \
        anomaly_detector

    # Request triggers — pinned to nt-query (browser hits the query node's
    # /api/v3/engine/* endpoint directly).
    idempotent "trigger top_talkers" create trigger \
        --database "${INFLUX_DB}" \
        --trigger-spec "request:top_talkers" \
        --path "request_top_talkers.py" \
        --node-spec "nodes:nt-query" \
        top_talkers

    idempotent "trigger src_ip_detail" create trigger \
        --database "${INFLUX_DB}" \
        --trigger-spec "request:src_ip_detail" \
        --path "request_src_ip_detail.py" \
        --node-spec "nodes:nt-query" \
        src_ip_detail

    for t in fabric_health anomaly_detector top_talkers src_ip_detail; do
        cli enable trigger "${t}" --database "${INFLUX_DB}" 2>/dev/null || \
            log "trigger ${t} enable no-op"
    done
}

main() {
    wait_for_api
    ensure_token
    ensure_database
    ensure_tables
    ensure_caches
    ensure_plugin_packages
    ensure_triggers
    log "initialization complete"
}

main "$@"
