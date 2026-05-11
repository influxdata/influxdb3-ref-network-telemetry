#!/usr/bin/env bash
# One-shot end-to-end demo of the Network Telemetry reference architecture.
# Brings the stack up, opens a browser, fires a scenario, shows results.
#
# Usage:
#   ./scripts/demo.sh             # reuse existing license volume if present
#   ./scripts/demo.sh --fresh     # wipe first; forces re-validation email click
#   ./scripts/demo.sh --no-browser
#   ./scripts/demo.sh --no-pause  # skip the intro keypress (CI / scripted runs)
#   ./scripts/demo.sh --help

set -euo pipefail

cd "$(dirname "$0")/.."

# ── args ──────────────────────────────────────────────────────────────────
FRESH=0
OPEN_BROWSER=1
PAUSE=1
# auto-skip the pause if not on a TTY (e.g. piped/captured runs)
[[ -t 0 ]] || PAUSE=0
for arg in "$@"; do
    case "$arg" in
        --fresh) FRESH=1 ;;
        --no-browser) OPEN_BROWSER=0 ;;
        --no-pause) PAUSE=0 ;;
        -h|--help)
            sed -n '2,11p' "$0" | sed 's/^# //; s/^#//'
            exit 0
            ;;
        *) echo "unknown arg: $arg" >&2; exit 2 ;;
    esac
done

# ── colors ────────────────────────────────────────────────────────────────
if [[ -t 1 ]]; then
    BOLD=$'\033[1m'; DIM=$'\033[2m'; RESET=$'\033[0m'
    FG_BLUE=$'\033[38;5;75m'; FG_GREEN=$'\033[38;5;42m'; FG_YELLOW=$'\033[38;5;221m'
    FG_RED=$'\033[38;5;203m'; FG_CYAN=$'\033[38;5;80m'; FG_MAGENTA=$'\033[38;5;177m'
    FG_GREY=$'\033[38;5;244m'   # borders, structure
    FG_TEXT=$'\033[38;5;252m'   # narrative/prose, lighter for readability
else
    BOLD= DIM= RESET= FG_BLUE= FG_GREEN= FG_YELLOW= FG_RED= FG_CYAN= FG_MAGENTA= FG_GREY= FG_TEXT=
fi

STEP=0
step() {
    STEP=$((STEP + 1))
    echo
    echo "${BOLD}${FG_BLUE}┌─ Step ${STEP}: $1${RESET}"
}
info()  { echo "${FG_GREY}│${RESET}  $*"; }
ok()    { echo "${FG_GREEN}│  ✓${RESET} $*"; }
warn()  { echo "${FG_YELLOW}│  ⚠${RESET}  $*"; }
fail()  { echo "${FG_RED}│  ✗${RESET}  $*"; }
note()  { echo "${FG_CYAN}│  ◆${RESET}  $*"; }
cmd()   { echo "${FG_MAGENTA}│  \$${RESET} ${DIM}$*${RESET}"; }
close_step() { echo "${FG_BLUE}└───────${RESET}"; }

banner() {
    # printf "%-64s" pads by BYTES, not characters — so any multi-byte glyph
    # in the title (em-dash, accented letters, …) shifts the right border
    # left by the byte-vs-char delta. Count chars with `wc -m` instead.
    local title="$1"
    local cw
    cw=$(printf '%s' "$title" | wc -m | tr -d ' ')
    local pad=$((64 - cw))
    [[ $pad -lt 0 ]] && pad=0
    echo
    echo "${BOLD}${FG_CYAN}╔══════════════════════════════════════════════════════════════════╗${RESET}"
    printf "${BOLD}${FG_CYAN}║${RESET}  ${BOLD}%s${RESET}%*s${BOLD}${FG_CYAN}║${RESET}\n" "$title" "$pad" ""
    echo "${BOLD}${FG_CYAN}╚══════════════════════════════════════════════════════════════════╝${RESET}"
}

# ── spinner ───────────────────────────────────────────────────────────────
spin_until() {
    # spin_until "label" "check-cmd" timeout_s
    #
    # The check-cmd may include pipes (e.g. `docker logs … | grep -q …`).
    # `grep -q` exits as soon as it finds a match, which sends SIGPIPE to
    # the upstream command. Under `set -o pipefail` (set globally above)
    # the pipeline's exit code becomes 141 (SIGPIPE) — and the if below
    # treats that as "no match", so the spinner loops forever even though
    # the grep DID find what we were looking for. Run the check in a
    # subshell with pipefail disabled so SIGPIPE on the upstream command
    # doesn't fail the pipeline.
    local label="$1" check="$2" timeout="${3:-60}"
    local spin=("⠋" "⠙" "⠹" "⠸" "⠼" "⠴" "⠦" "⠧" "⠇" "⠏")
    local start; start=$(date +%s); local i=0
    while true; do
        if (set +o pipefail; eval "$check") >/dev/null 2>&1; then
            printf "\r${FG_GREY}│${RESET}  ${FG_GREEN}✓${RESET} %s %s\n" "$label" "${DIM}($(( $(date +%s) - start ))s)${RESET}"
            return 0
        fi
        local elapsed=$(( $(date +%s) - start ))
        if (( elapsed >= timeout )); then
            printf "\r${FG_GREY}│${RESET}  ${FG_RED}✗${RESET} %s ${FG_RED}(timeout after %ds)${RESET}\n" "$label" "$timeout"
            return 1
        fi
        printf "\r${FG_GREY}│${RESET}  ${FG_YELLOW}%s${RESET} %s ${DIM}(%ds)${RESET}" "${spin[i % 10]}" "$label" "$elapsed"
        i=$((i + 1))
        sleep 0.2
    done
}

# ── helpers ───────────────────────────────────────────────────────────────
open_browser() {
    local url="$1"
    if [[ $OPEN_BROWSER -eq 0 ]]; then return; fi
    if command -v open >/dev/null 2>&1; then open "$url"
    elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$url"
    else info "open this URL manually: $url"; fi
}

token() {
    docker compose exec -T influxdb3-query cat /var/lib/influxdb3/.nt-token-plain 2>/dev/null | tr -d '\r\n'
}

query() {
    # query "<sql>"
    local sql="$1"
    docker compose exec -T -e "SQL=$sql" influxdb3-query bash -c \
        'TOKEN=$(cat /var/lib/influxdb3/.nt-token-plain); influxdb3 query --database nt --token "$TOKEN" "$SQL"' 2>&1 \
        | grep -v "deprecated" || true
}

# Hit /api/v3/query_sql directly via curl so we can capture honest end-to-end
# wall-clock latency (curl's %{time_total}). Pretty-print JSON rows as a
# table, then print "responded in X.XXX ms" at the bottom. Same network path
# an external app would use — not the docker-exec path of `query`.
timed_query_table() {
    local sql="$1"
    local tok body_file
    tok=$(token)
    body_file=$(mktemp)
    local time_total
    time_total=$(curl -s -w '%{time_total}' \
        -o "$body_file" \
        -H "Authorization: Bearer ${tok}" \
        -H "Content-Type: application/json" \
        -X POST "http://localhost:8181/api/v3/query_sql" \
        -d "$(python3 -c 'import json,sys; print(json.dumps({"db":"nt","q":sys.argv[1],"format":"json"}))' "$sql")")
    local ms
    ms=$(awk -v t="$time_total" 'BEGIN{printf "%.3f", t*1000}')
    python3 - "$body_file" <<'PY'
import json, sys
rows = json.load(open(sys.argv[1]))
if not rows:
    print("(0 rows)")
    raise SystemExit
cols = list(rows[0].keys())
def cell(v):
    return "" if v is None else str(v)
widths = [max(len(c), max(len(cell(r.get(c))) for r in rows)) for c in cols]
sep = "+".join("-" * (w + 2) for w in widths)
print("+" + sep + "+")
print("|" + "|".join(f" {c:<{w}} " for c, w in zip(cols, widths)) + "|")
print("+" + sep + "+")
for r in rows:
    print("|" + "|".join(f" {cell(r.get(c)):<{w}} " for c, w in zip(cols, widths)) + "|")
print("+" + sep + "+")
PY
    rm -f "$body_file"
    printf "${FG_TEXT}responded in ${BOLD}${FG_GREEN}%s ms${RESET}${FG_TEXT} via /api/v3/query_sql${RESET}\n" "$ms"
}

# Curl an arbitrary endpoint, time it, pretty-print JSON, report latency.
# Use this for the Request-trigger demo so we get true end-to-end timing.
# Optional second arg truncates output to N lines. Truncation happens via
# `head -n N <file>` rather than a pipe so the JSON formatter never sees
# SIGPIPE — important under `set -o pipefail`.
timed_get_json() {
    local url="$1"
    local max_lines="${2:-0}"
    local tok body_file pretty_file
    tok=$(token)
    body_file=$(mktemp)
    pretty_file=$(mktemp)
    local time_total
    time_total=$(curl -s -w '%{time_total}' \
        -o "$body_file" \
        -H "Authorization: Bearer ${tok}" \
        "$url")
    local ms
    ms=$(awk -v t="$time_total" 'BEGIN{printf "%.3f", t*1000}')
    if ! python3 -m json.tool < "$body_file" > "$pretty_file" 2>/dev/null; then
        cp "$body_file" "$pretty_file"
    fi
    if [[ "$max_lines" -gt 0 ]]; then
        head -n "$max_lines" "$pretty_file"
    else
        cat "$pretty_file"
    fi
    rm -f "$body_file" "$pretty_file"
    printf "${FG_TEXT}responded in ${BOLD}${FG_GREEN}%s ms${RESET}${FG_TEXT} ← same endpoint the browser's panel hits${RESET}\n" "$ms"
}

timed_post_json() {
    # timed_post_json url body [max_lines]
    # Mirrors timed_get_json's file-based truncation so a downstream
    # `| head` doesn't SIGPIPE the function before its timing prints.
    local url="$1" body="$2"
    local max_lines="${3:-0}"
    local tok body_file pretty_file
    tok=$(token)
    body_file=$(mktemp)
    pretty_file=$(mktemp)
    local time_total
    time_total=$(curl -s -w '%{time_total}' \
        -o "$body_file" \
        -H "Authorization: Bearer ${tok}" \
        -H "Content-Type: application/json" \
        -X POST "$url" -d "$body")
    local ms
    ms=$(awk -v t="$time_total" 'BEGIN{printf "%.3f", t*1000}')
    if ! python3 -m json.tool < "$body_file" > "$pretty_file" 2>/dev/null; then
        cp "$body_file" "$pretty_file"
    fi
    if [[ "$max_lines" -gt 0 ]]; then
        head -n "$max_lines" "$pretty_file"
    else
        cat "$pretty_file"
    fi
    rm -f "$body_file" "$pretty_file"
    printf "${FG_TEXT}responded in ${BOLD}${FG_GREEN}%s ms${RESET}${FG_TEXT} ← same endpoint the browser's top-talkers panel hits${RESET}\n" "$ms"
}

# ══════════════════════════════════════════════════════════════════════════
banner "Network Telemetry Reference Architecture — One-Shot Demo (5-node cluster)"
echo "${DIM}   InfluxDB 3 Enterprise · Python · FastAPI + HTMX · docker-compose${RESET}"
echo

# ── intro / talk-track ────────────────────────────────────────────────────
echo "${BOLD}What this demo shows${RESET}"
echo
echo "  ${FG_TEXT}A complete reference architecture for using InfluxDB 3 Enterprise"
echo "  in a clustered deployment to monitor a data-center Clos fabric: 8 spines,"
echo "  16 leaves, ~1000 fabric interfaces, ~128 BGP sessions, ~5000 sampled flow"
echo "  records/sec — total ~10,000 telemetry points/sec — across a 5-node InfluxDB"
echo "  3 Enterprise cluster (2 ingest + 1 query + 1 compact + 1 process,query)."
echo "  Two schedule plugins on the process node detect anomalies and roll up"
echo "  fabric health every 5 seconds. Two request plugins on the query node"
echo "  serve top-N talkers and source-IP drill-downs to the browser directly.${RESET}"
echo
echo "${BOLD}${FG_YELLOW}>>${RESET}  ${BOLD}Headline Enterprise features on the stage${RESET}  ${BOLD}${FG_YELLOW}<<${RESET}"
echo
echo "    ${BOLD}${FG_YELLOW}◆${RESET}  ${BOLD}Multi-node split (5 nodes, each role on its own service)${RESET}"
echo "       ${FG_TEXT}2 ingest + 1 query + 1 compact + 1 process,query — all sharing the${RESET}"
echo "       ${FG_TEXT}${BOLD}influxdb-data${RESET}${FG_TEXT} named volume so the cluster has consistent catalog${RESET}"
echo "       ${FG_TEXT}and object store across every node without explicit coordination.${RESET}"
echo
echo "    ${BOLD}${FG_YELLOW}◆${RESET}  ${BOLD}Schedule plugins with cross-node write-back${RESET}"
echo "       ${FG_TEXT}Both schedule plugins use the ${BOLD}every:5s${RESET}${FG_TEXT} format and write back via httpx${RESET}"
echo "       ${FG_TEXT}round-robin to the ingest tier — see ${BOLD}plugins/_writeback.py${RESET}${FG_TEXT}. Process-only${RESET}"
echo "       ${FG_TEXT}nodes don't accept local writes, so this is a new convention for the${RESET}"
echo "       ${FG_TEXT}portfolio (now codified in the meta-repo's CONVENTIONS.md).${RESET}"
echo
echo "    ${BOLD}${FG_YELLOW}◆${RESET}  ${BOLD}Per-table retention on ${BOLD}fabric_health${RESET}${BOLD} (24h)${RESET}"
echo "       ${FG_TEXT}Set at table-create time via the configure API. The schedule plugin${RESET}"
echo "       ${FG_TEXT}writes ~17k rows/day at the 5s cadence; retention drops anything older.${RESET}"
echo "       ${FG_TEXT}Exclusive demo of per-table retention in the portfolio.${RESET}"
echo
echo "    ${BOLD}${FG_YELLOW}◆${RESET}  ${BOLD}Three teaching patterns for feeding a UI panel${RESET}"
echo "       ${FG_TEXT}Side-by-side, each with its own latency badge:${RESET}"
echo "       ${FG_TEXT}  · ${BOLD}SQL via FastAPI${RESET}${FG_TEXT}        — banner, KPIs, throughput, anomalies (HTMX)${RESET}"
echo "       ${FG_TEXT}  · ${BOLD}SQL from browser via DVC${RESET}${FG_TEXT}— source-IP typeahead, sub-ms badge${RESET}"
echo "       ${FG_TEXT}  · ${BOLD}Request plugin from browser${RESET}${FG_TEXT} — top-talkers, src-ip drill-down${RESET}"
echo
echo "${BOLD}Who's doing what${RESET}"
echo
echo "  ${FG_YELLOW}[ingest]${RESET}    ${FG_TEXT}nt-ingest-1, nt-ingest-2 containers — accept writes from simulator${RESET}"
echo "  ${FG_YELLOW}[query]${RESET}     ${FG_TEXT}nt-query container — request plugins + UI partials${RESET}"
echo "  ${FG_YELLOW}[process]${RESET}   ${FG_TEXT}nt-process container — schedule plugins, httpx write-back${RESET}"
echo "  ${FG_BLUE}[ui]${RESET}        ${FG_TEXT}browser at localhost:8080 — HTMX + direct-fetch panels${RESET}"
echo "  ${FG_MAGENTA}[sim]${RESET}       ${FG_TEXT}nt-simulator container — round-robins writes across both ingest nodes${RESET}"
echo "  ${FG_GREEN}[script]${RESET}    ${FG_TEXT}this terminal — orchestrates docker compose, runs CLI/curl${RESET}"
echo
echo "${BOLD}What's about to happen${RESET}"
echo
echo "  ${FG_CYAN}1.${RESET} ${FG_GREEN}[script]${RESET} ${BOLD}Bring up the 10-service stack:${RESET}"
echo "       ${FG_TEXT}token-bootstrap + 5 InfluxDB nodes (ingest-1, ingest-2, query, compact,"
echo "       process) + init (db/tables/caches/triggers) + simulator + ui + scenarios"
echo "       (on-demand). Demo script issues 'docker compose up -d' and waits for"
echo "       every node to be healthy.${RESET}"
echo
echo "  ${FG_CYAN}2.${RESET} ${FG_GREEN}[script]${RESET} ${BOLD}Wait for all five InfluxDB nodes healthy${RESET}"
echo "       ${FG_TEXT}Each node has its own healthcheck — the loop waits on every one before${RESET}"
echo "       ${FG_TEXT}continuing. The shared volume means catalog state propagates immediately${RESET}"
echo "       ${FG_TEXT}across nodes once init completes.${RESET}"
echo
echo "  ${FG_CYAN}3.${RESET} ${FG_GREEN}[script]${RESET} -> ${FG_BLUE}[ui]${RESET} ${BOLD}Open the dashboard${RESET} in your browser."
echo "       ${FG_TEXT}HTMX panels poll FastAPI on nt-ui (banner, KPIs, throughput, anomalies)."
echo "       ${FG_TEXT}The ${BOLD}source-IP search box${RESET}${FG_TEXT} runs SQL ${BOLD}directly from the browser${RESET}${FG_TEXT} against${RESET}"
echo "       ${FG_TEXT}the DVC TVF — sub-ms badge. The ${BOLD}top-talkers panel${RESET}${FG_TEXT} hits the request${RESET}"
echo "       ${FG_TEXT}plugin directly. Three patterns visible side-by-side, each with its own${RESET}"
echo "       ${FG_TEXT}latency badge.${RESET}"
echo
echo "  ${FG_CYAN}4.${RESET} ${FG_GREEN}[script]${RESET} -> ${FG_MAGENTA}[sim]${RESET} -> ${FG_YELLOW}[ingest]${RESET} ${BOLD}Inject the congestion_hotspot scenario${RESET}"
echo "       ${FG_TEXT}Script runs a one-shot scenario container that pushes leaf-07 / et-0/0/12${RESET}"
echo "       ${FG_TEXT}utilization to 94% and holds 30s. The schedule plugin running every 5s on${RESET}"
echo "       ${FG_TEXT}the ${BOLD}process node${RESET}${FG_TEXT} (schedule_anomaly_detector.py) sees sustained high${RESET}"
echo "       ${FG_TEXT}util and writes a ${BOLD}high_util${RESET}${FG_TEXT} anomaly row within 5s of crossing the${RESET}"
echo "       ${FG_TEXT}30s sustain window. UI banner flips to DEGRADED on the next poll.${RESET}"
echo
echo "  ${FG_CYAN}5.${RESET} ${FG_GREEN}[script]${RESET} -> ${FG_YELLOW}[query]${RESET} ${BOLD}Query the anomalies table${RESET} (script-side, via /api/v3/query_sql)."
echo "       ${FG_TEXT}Pulls the most recent anomalies for leaf-07. These rows did NOT come from${RESET}"
echo "       ${FG_TEXT}the simulator — the schedule plugin wrote them via httpx round-robin to${RESET}"
echo "       ${FG_TEXT}the ingest tier. Proof the plugin ran.${RESET}"
echo
echo "  ${FG_CYAN}6.${RESET} ${FG_GREEN}[script]${RESET} -> ${FG_YELLOW}[query]${RESET} ${BOLD}Call the top_talkers request plugin${RESET} (curl with timing)."
echo "       ${FG_TEXT}'POST /api/v3/engine/top_talkers' is served by request_top_talkers.py${RESET}"
echo "       ${FG_TEXT}running on the query node. ${BOLD}This is the same call the browser's${RESET}"
echo "       ${FG_TEXT}${BOLD}top-talkers panel makes${RESET}${FG_TEXT} — measured here so you can see the latency.${RESET}"
echo
echo "  ${FG_CYAN}7.${RESET} ${FG_GREEN}[script]${RESET} -> ${FG_YELLOW}[query]${RESET} ${BOLD}Read the Last Value Cache${RESET} (script SQL)."
echo "       ${FG_TEXT}'SELECT COUNT(*) FROM last_cache(\"bgp_sessions\",\"bgp_session_last\")'${RESET}"
echo "       ${FG_TEXT}returns instantly from memory. 128 rows (one per BGP session), sub-ms —${RESET}"
echo "       ${FG_TEXT}same cache the banner's BGP up-count reads.${RESET}"
echo
if [[ $PAUSE -eq 1 ]]; then
    echo "${BOLD}${FG_YELLOW}Press [Enter] to begin${RESET}  ${FG_TEXT}(Ctrl-C to abort)${RESET}"
    read -r _
else
    echo "${FG_TEXT}--no-pause set; starting immediately.${RESET}"
fi
echo

# ── prereqs ───────────────────────────────────────────────────────────────
step "Prereqs"
if ! command -v docker >/dev/null; then fail "docker not on PATH"; exit 1; fi
if ! docker info >/dev/null 2>&1; then fail "docker daemon not running"; exit 1; fi
ok "Docker is running"
close_step

# ── fresh wipe (optional) ─────────────────────────────────────────────────
if [[ $FRESH -eq 1 ]]; then
    step "Wiping previous state (--fresh)"
    info "dropping .env and all volumes — you'll need to click a new validation email"
    cmd "make clean && rm -f .env"
    make clean >/dev/null 2>&1 || true
    rm -f .env
    ok "Clean slate"
    close_step
fi

# ── email / .env ──────────────────────────────────────────────────────────
step "Enterprise trial license — email"
if [[ -f .env ]] && grep -q '^INFLUXDB3_ENTERPRISE_EMAIL=.\+' .env; then
    EMAIL=$(grep '^INFLUXDB3_ENTERPRISE_EMAIL=' .env | cut -d= -f2-)
    ok "Reusing .env: trial registered to ${BOLD}$EMAIL${RESET}"
    NEEDS_VALIDATION=0
    if ! docker volume inspect influxdb3-ref-network-telemetry_influxdb-data >/dev/null 2>&1; then
        warn "No license-validated volume found — a new validation email will be sent"
        NEEDS_VALIDATION=1
    else
        info "License-validated volume present — no email click needed this run"
    fi
else
    info "${BOLD}InfluxDB 3 Enterprise requires a trial license tied to an email address.${RESET}"
    info "A validation link will be sent to the address you provide. You'll need to"
    info "click it on first run (~1 minute). The resulting license is cached in a Docker"
    info "volume; future runs skip this step unless you --fresh."
    echo "${FG_GREY}│${RESET}"
    printf "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}Enter email for the Enterprise trial license: ${RESET}"
    read -r EMAIL
    if [[ -z "$EMAIL" ]]; then fail "empty email, aborting"; exit 1; fi
    if [[ "$EMAIL" != *@* ]]; then fail "that doesn't look like an email address"; exit 1; fi
    [[ -f .env ]] || cp .env.example .env
    if grep -q '^INFLUXDB3_ENTERPRISE_EMAIL=' .env; then
        python3 - "$EMAIL" <<'PY'
import pathlib, re, sys
email = sys.argv[1]
p = pathlib.Path(".env")
p.write_text(re.sub(r'^INFLUXDB3_ENTERPRISE_EMAIL=.*$',
                    f'INFLUXDB3_ENTERPRISE_EMAIL={email}',
                    p.read_text(), flags=re.M))
PY
    else
        echo "INFLUXDB3_ENTERPRISE_EMAIL=${EMAIL}" >> .env
    fi
    ok "Registered ${BOLD}$EMAIL${RESET} — written to .env"
    NEEDS_VALIDATION=1
fi
close_step

# ── bring up ──────────────────────────────────────────────────────────────
step "Bringing up the stack"
cmd "docker compose up -d"
docker compose up -d 2>&1 | sed "s|^|${FG_GREY}│${RESET}  ${DIM}|" | sed "s|$|${RESET}|"
ok "Compose up issued"
close_step

# ── license validation (if fresh) ─────────────────────────────────────────
if [[ $NEEDS_VALIDATION -eq 1 ]]; then
    step "License validation — action required"
    echo "${FG_GREY}│${RESET}"
    echo "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}┌──────────────────────────────────────────────────────────┐${RESET}"
    echo "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}│${RESET}  ${BOLD}CHECK YOUR EMAIL: ${EMAIL}${RESET}"
    echo "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}│${RESET}  ${BOLD}Click the validation link.${RESET}"
    echo "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}│${RESET}  The demo continues automatically once the license"
    echo "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}│${RESET}  is verified (up to 10 minutes)."
    echo "${FG_GREY}│${RESET}  ${BOLD}${FG_YELLOW}└──────────────────────────────────────────────────────────┘${RESET}"
    echo "${FG_GREY}│${RESET}"
    # `docker compose logs` writes to STDERR for non-TTY containers — `2>&1`
    # is required or the grep sees nothing. Read the FULL log here (not
    # --tail N): once the server is licensed it stays licensed, but the
    # success message gets buried under hundreds of /health 401 lines as
    # time passes, so a small tail can scroll past the line we're looking
    # for. This step only runs on first boot anyway.
    if ! spin_until "Waiting for license verification" \
        "docker logs nt-ingest-1 2>&1 | grep -q 'Trial Enterprise license verified\\|valid license found'" 600; then
        fail "License verification timed out after 10 minutes."
        fail "Check your inbox (including spam) and re-run: ./scripts/demo.sh"
        exit 1
    fi
    ok "License verified — continuing"
    close_step
fi

# ── wait for init to finish ───────────────────────────────────────────────
step "Stack initialization"
for n in nt-ingest-1 nt-ingest-2 nt-query nt-compact nt-process; do
    # docker compose ps filters by service name (influxdb3-ingest-1) but
    # we use container names (nt-ingest-1) everywhere else. docker inspect
    # accepts container names and exposes the health field directly.
    spin_until "${n} healthy" \
        "docker inspect --format '{{.State.Health.Status}}' $n 2>/dev/null | grep -q '^healthy$'" 180 \
        || { fail "${n} never became healthy"; docker logs --tail 30 ${n} 2>&1; exit 1; }
done
spin_until "influxdb3-init complete" \
    "docker logs --tail 50 nt-influxdb3-init 2>&1 | grep -q 'initialization complete'" 60 \
    || { fail "init did not complete"; docker logs nt-influxdb3-init 2>&1; exit 1; }
spin_until "simulator writing line protocol" \
    "docker logs --tail 20 nt-simulator 2>&1 | grep -qE 'starting simulator|tick=[0-9]+'" 60 \
    || { fail "simulator not writing"; docker logs --tail 30 nt-simulator 2>&1; exit 1; }
spin_until "UI serving on :8080" \
    "curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/ | grep -q 200" 60 \
    || { fail "UI not responding"; docker logs --tail 30 nt-ui 2>&1; exit 1; }
close_step

# ── open browser ──────────────────────────────────────────────────────────
step "Opening UI"
info "UI at: ${BOLD}${FG_CYAN}http://localhost:8080${RESET}"
open_browser "http://localhost:8080"
ok "Browser opened (or URL printed above)"
info "Give the dashboard 5-10 seconds to populate the banner, KPIs, throughput chart,"
info "anomalies panel, top-talkers, and source-IP search box."
info "Look for the three latency badges — SQL via FastAPI, DVC SQL from browser, and"
info "request plugin from browser — all visible side-by-side."
close_step

# ── scenario: congestion hotspot ─────────────────────────────────────────
step "Firing scenario: congestion_hotspot"
note "Pushes leaf-07 / et-0/0/12 utilization to 94%, holds 30s, then recovers."
note "schedule_anomaly_detector (every:5s) detects sustained high util and writes an anomaly row."
note "Watch the UI — banner flips to DEGRADED 🟡; anomalies panel populates; throughput chart shows the leaf_uplink layer climbing."
info "Running the scenario (~70s — 10s baseline + 10s ramp + 30s hold + 5s recovery + buffer)."
cmd "make scenario name=congestion_hotspot"
docker compose --profile scenarios run --rm \
    -e SCENARIO=congestion_hotspot scenarios 2>&1 \
    | grep --line-buffered -E "scenario step|DONE" \
    | sed -u "s|^|${FG_GREY}│${RESET}  ${DIM}|; s|\$|${RESET}|" \
    || true
ok "Scenario complete"
sleep 8  # allow next anomaly_detector tick to fire
close_step

# ── show anomalies ────────────────────────────────────────────────────────
step "Anomalies written by schedule_anomaly_detector"
note "These rows were written by the schedule plugin, NOT by the simulator."
note "Latency below is the wall-clock /api/v3/query_sql round-trip from this host."
cmd "SELECT time, kind, severity, switch, interface, reason, value FROM anomalies WHERE switch='leaf-07' ORDER BY time DESC LIMIT 5"
timed_query_table "SELECT time, kind, severity, switch, interface, reason, value FROM anomalies WHERE switch='leaf-07' ORDER BY time DESC LIMIT 5" \
    | sed "s|^|${FG_GREY}│${RESET}  |"
close_step

# ── request trigger ──────────────────────────────────────────────────────
step "Calling the Request trigger (top_talkers — Python plugin on query node)"
note "POST /api/v3/engine/top_talkers — same call the browser's top-talkers panel makes."
cmd "curl -X POST http://localhost:8181/api/v3/engine/top_talkers -d '{\"window_minutes\":5,\"limit\":10}'"
timed_post_json "http://localhost:8181/api/v3/engine/top_talkers" \
    '{"window_minutes":5,"limit":10}' 40 \
    | sed "s|^|${FG_GREY}│${RESET}  |"
close_step

# ── DVC typeahead ─────────────────────────────────────────────────────────
step "Source-IP typeahead — direct SQL against the DVC"
note "SELECT src_ip FROM distinct_cache('flow_records','src_ip_distinct') WHERE src_ip LIKE '10.4%' LIMIT 20"
note "Same query the browser's search box runs — DVC makes it sub-ms regardless of flow_records size."
timed_query_table "SELECT src_ip FROM distinct_cache('flow_records','src_ip_distinct') WHERE src_ip LIKE '10.4%' LIMIT 20" \
    | sed "s|^|${FG_GREY}│${RESET}  |"
close_step

# ── LVC ──────────────────────────────────────────────────────────────────
step "Last Value Cache — 128 BGP sessions, sub-millisecond"
note "Read via the table-valued function last_cache('bgp_sessions','bgp_session_last')."
cmd "SELECT COUNT(*) AS sessions_in_cache FROM last_cache('bgp_sessions','bgp_session_last')"
timed_query_table "SELECT COUNT(*) AS sessions_in_cache FROM last_cache('bgp_sessions','bgp_session_last')" \
    | sed "s|^|${FG_GREY}│${RESET}  |"
close_step

# ── summary ───────────────────────────────────────────────────────────────
echo
echo "${BOLD}${FG_GREEN}╔══════════════════════════════════════════════════════════════════╗${RESET}"
echo "${BOLD}${FG_GREEN}║${RESET}  ${BOLD}Demo complete.${RESET}                                                  ${BOLD}${FG_GREEN}║${RESET}"
echo "${BOLD}${FG_GREEN}╚══════════════════════════════════════════════════════════════════╝${RESET}"
echo
echo "  Next things to try:"
echo "    ${FG_MAGENTA}make scenario name=east_west_burst${RESET}      # 10x burst from 10.4.7.91 — try the typeahead"
echo "    ${FG_MAGENTA}make cli${RESET}                                 # shell into the QUERY node with TOKEN + iql"
echo "    ${FG_MAGENTA}make cli-example name=top-talkers-via-plugin${RESET}  # call top_talkers via curl"
echo "    ${FG_MAGENTA}make cli-example name=distinct-src-ips-prefix${RESET} # DVC typeahead from the CLI"
echo "    ${FG_MAGENTA}./.venv/bin/pytest tests/test_plugins -v${RESET}      # all plugin unit tests"
echo
echo "  ${FG_GREY}UI: ${FG_CYAN}http://localhost:8080${RESET}    ${FG_GREY}API: ${FG_CYAN}http://localhost:8181${RESET}"
echo "  ${FG_GREY}Stop with:${RESET}  ${FG_MAGENTA}make down${RESET}  (preserves data)  ${FG_GREY}or${RESET}  ${FG_MAGENTA}make clean${RESET}  (wipes everything)"
echo
