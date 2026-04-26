// Network-telemetry dashboard JS
//   - Throughput chart (FastAPI /partials/throughput JSON, uPlot)
//   - Top-N talkers panel (request plugin direct fetch + latency badge)
//   - Source-IP search (DVC SQL direct from browser, latency badge)
//   - Selected source detail (request plugin direct fetch, composite payload)
//   - Cluster strip (5-node /health pings, plugin heartbeat staleness)
//   - Fabric topology SVG (per-switch utilization heatmap, 8 spines × 16 leaves)

(function () {
  'use strict';

  function el(tag, attrs, children) {
    var e = document.createElement(tag);
    if (attrs) for (var k in attrs) {
      if (k === 'class') e.className = attrs[k];
      else if (k === 'text') e.textContent = attrs[k];
      else e.setAttribute(k, attrs[k]);
    }
    if (children) children.forEach(function (c) { e.appendChild(c); });
    return e;
  }

  function svgEl(tag, attrs) {
    var e = document.createElementNS('http://www.w3.org/2000/svg', tag);
    if (attrs) for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }

  // Bucket parsing: handles ns/ms/s integer strings + ISO datetimes.
  function bucketToSeconds(bucket) {
    if (bucket == null) return NaN;
    if (typeof bucket === 'number') return bucket / 1000;
    var s = String(bucket);
    if (/^\d{16,}$/.test(s)) return Number(s) / 1e9;
    if (/^\d{13}$/.test(s)) return Number(s) / 1e3;
    if (/^\d{10}$/.test(s)) return Number(s);
    var t = Date.parse(s);
    return isFinite(t) ? t / 1000 : NaN;
  }

  function formatBps(v) {
    if (!isFinite(v) || v === 0) return '0 bps';
    if (v >= 1e12) return (v / 1e12).toFixed(2) + ' Tbps';
    if (v >= 1e9)  return (v / 1e9).toFixed(1) + ' Gbps';
    if (v >= 1e6)  return (v / 1e6).toFixed(1) + ' Mbps';
    if (v >= 1e3)  return (v / 1e3).toFixed(1) + ' kbps';
    return v.toFixed(0) + ' bps';
  }

  function formatBytes(b) {
    if (b == null || !isFinite(b)) return '–';
    if (b >= 1e12) return (b / 1e12).toFixed(2) + ' TB';
    if (b >= 1e9) return (b / 1e9).toFixed(2) + ' GB';
    if (b >= 1e6) return (b / 1e6).toFixed(2) + ' MB';
    if (b >= 1e3) return (b / 1e3).toFixed(2) + ' kB';
    return b + ' B';
  }

  function timeAgo(tsNs) {
    // tsNs may be ns int (string), ms int, ISO string, or null
    if (tsNs == null) return null;
    var s = String(tsNs);
    var ms;
    if (/^\d{16,}$/.test(s)) ms = Number(s) / 1e6;
    else if (/^\d{13}$/.test(s)) ms = Number(s);
    else if (/^\d{10}$/.test(s)) ms = Number(s) * 1000;
    else { var t = Date.parse(s); if (!isFinite(t)) return null; ms = t; }
    return Math.max(0, Date.now() - ms);
  }

  function fmtAgo(ms) {
    if (ms == null) return 'never';
    if (ms < 1500) return 'just now';
    if (ms < 60_000)    return Math.round(ms / 1000) + ' s ago';
    if (ms < 3_600_000) return Math.round(ms / 60_000) + ' m ago';
    return Math.round(ms / 3_600_000) + ' h ago';
  }

  // ──────────────────────────────────────────────────────────────────
  // Throughput chart (FastAPI partial)
  // ──────────────────────────────────────────────────────────────────

  function buildThroughputChart() {
    var container = document.getElementById('throughput-chart');
    if (!container) return null;
    return new uPlot({
      width: container.clientWidth || 800,
      height: 220,
      legend: {show: false},
      cursor: { drag: { x: false, y: false } },
      padding: [6, 12, 0, 0],
      series: [
        {},
        {label: 'spine', stroke: '#5ec1ff', width: 2, points: { show: false }},
        {label: 'leaf uplinks', stroke: '#a3e635', width: 2, dash: [6, 4], points: { show: false }},
        {label: 'leaf downlinks', stroke: '#fbbf24', width: 2, dash: [2, 3], points: { show: false }},
      ],
      axes: [
        {
          scale: 'x',
          stroke: '#6c7da3',
          grid: {stroke: 'rgba(255,255,255,0.04)', width: 1},
          ticks: {stroke: 'rgba(255,255,255,0.06)'},
          size: 38,
        },
        {
          scale: 'y',
          stroke: '#6c7da3',
          grid: {stroke: 'rgba(255,255,255,0.04)', width: 1},
          ticks: {stroke: 'rgba(255,255,255,0.06)'},
          // 78px gives "12.34 Tbps" room. Default 50 cuts off the leading digit.
          size: 78,
          values: function (_, ticks) {
            return ticks.map(function (v) { return formatBps(v); });
          },
        },
      ],
    }, [[], [], [], []], container);
  }

  function pollThroughput() {
    var panel = document.getElementById('throughput-panel');
    if (!panel) return;
    var pollMs = parseInt(panel.dataset.throughputPollMs, 10) || 10000;
    var chart = buildThroughputChart();

    function fetchOnce() {
      fetch('/partials/throughput').then(function (r) { return r.json(); })
        .then(function (payload) {
          if (!chart) return;
          // Build a unified time axis (union of all layer buckets) so
          // the three series line up. Without this uPlot autoranges
          // strangely when layers have different timestamps and the
          // Y axis can collapse to 0.
          var byLayer = {spine: {}, leaf_uplink: {}, leaf_downlink: {}};
          var allTs = {};
          (payload.rows || []).forEach(function (r) {
            var layer = r.layer;
            if (!byLayer[layer]) return;
            var ts = bucketToSeconds(r.bucket);
            if (!isFinite(ts)) return;
            byLayer[layer][ts] = Number(r.bps) || 0;
            allTs[ts] = true;
          });
          var xs = Object.keys(allTs).map(Number).sort(function (a, b) { return a - b; });
          if (xs.length === 0) {
            chart.setData([[], [], [], []]);
            return;
          }
          var spineY = xs.map(function (t) { return t in byLayer.spine ? byLayer.spine[t] : null; });
          var upY    = xs.map(function (t) { return t in byLayer.leaf_uplink ? byLayer.leaf_uplink[t] : null; });
          var downY  = xs.map(function (t) { return t in byLayer.leaf_downlink ? byLayer.leaf_downlink[t] : null; });
          chart.setData([xs, spineY, upY, downY]);
        })
        .catch(function (e) { console.error('throughput fetch failed', e); });
    }
    fetchOnce();
    setInterval(fetchOnce, pollMs);

    // Resize chart on viewport changes
    window.addEventListener('resize', function () {
      var c = document.getElementById('throughput-chart');
      if (chart && c) chart.setSize({ width: c.clientWidth, height: 240 });
    });
  }

  // ──────────────────────────────────────────────────────────────────
  // Top-N talkers (request plugin, direct fetch + latency badge)
  // ──────────────────────────────────────────────────────────────────

  function pollTopTalkers() {
    var panel = document.getElementById('top-talkers-panel');
    if (!panel) return;
    var url = panel.dataset.influxUrl + '/api/v3/engine/top_talkers';
    var token = panel.dataset.influxToken;
    var pollMs = parseInt(panel.dataset.pollMs, 10) || 5000;

    function fetchOnce() {
      var t0 = performance.now();
      fetch(url, {
        method: 'POST',
        headers: {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
        body: JSON.stringify({window_minutes: 5, limit: 10}),
      })
        .then(function (r) { return r.json(); })
        .then(function (raw) {
          var ms = Math.round(performance.now() - t0);
          var label = document.getElementById('talkers-latency');
          if (label) label.textContent = ms;
          var data = (raw && raw.body && raw.body.talkers) ? raw.body : raw;
          renderTopTalkers(data.talkers || []);
        })
        .catch(function (e) {
          var label = document.getElementById('talkers-latency');
          if (label) label.textContent = 'err';
          console.error('top_talkers fetch failed', e);
        });
    }
    fetchOnce();
    setInterval(fetchOnce, pollMs);
  }

  function renderTopTalkers(talkers) {
    var c = document.getElementById('top-talkers-content');
    if (!c) return;
    if (talkers.length === 0) {
      c.innerHTML = '<div class="empty">no flow records in window</div>';
      return;
    }
    var t = el('table', {class: 'data talkers'});
    t.appendChild(el('thead', null, [el('tr', null, [
      el('th', {text: 'src_ip'}),
      el('th', {class: 'num', text: 'bytes'}),
      el('th', {class: 'num', text: 'packets'}),
      el('th', {text: 'top dst'}),
    ])]));
    var tb = el('tbody');
    talkers.forEach(function (row) {
      tb.appendChild(el('tr', null, [
        el('td', {class: 'ip', text: row.src_ip}),
        el('td', {class: 'num', text: formatBytes(row.bytes)}),
        el('td', {class: 'num', text: row.packets.toLocaleString()}),
        el('td', {class: 'ip', text: row.top_dst}),
      ]));
    });
    t.appendChild(tb);
    c.innerHTML = '';
    c.appendChild(t);
  }

  // ──────────────────────────────────────────────────────────────────
  // Source IP search — direct SQL to query node (DVC TVF), latency badge
  // ──────────────────────────────────────────────────────────────────

  function setupSearch() {
    var panel = document.getElementById('detail-panel');
    var input = document.getElementById('src-ip-search');
    var dropdown = document.getElementById('search-dropdown');
    if (!panel || !input || !dropdown) return;
    var url = panel.dataset.influxUrl + '/api/v3/query_sql';
    var db = panel.dataset.influxDb;
    var token = panel.dataset.influxToken;
    var debounceTimer = null;
    var activeIdx = -1;
    var currentRows = [];

    function openDropdown() { dropdown.hidden = false; }
    function closeDropdown() { dropdown.hidden = true; activeIdx = -1; }

    input.addEventListener('input', function () {
      var prefix = input.value.trim();
      if (debounceTimer) clearTimeout(debounceTimer);
      if (prefix.length < 1) {
        currentRows = [];
        renderDropdown([]);
        closeDropdown();
        var lbl = document.getElementById('search-latency');
        if (lbl) lbl.textContent = '–';
        return;
      }
      debounceTimer = setTimeout(function () { runSearch(prefix); }, 180);
    });

    input.addEventListener('focus', function () {
      if (currentRows.length > 0) openDropdown();
    });

    input.addEventListener('keydown', function (ev) {
      if (dropdown.hidden) return;
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        activeIdx = Math.min(activeIdx + 1, currentRows.length - 1);
        highlightActive();
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        activeIdx = Math.max(activeIdx - 1, 0);
        highlightActive();
      } else if (ev.key === 'Enter') {
        ev.preventDefault();
        var pick = currentRows[activeIdx >= 0 ? activeIdx : 0];
        if (pick) selectRow(pick);
      } else if (ev.key === 'Escape') {
        closeDropdown();
      }
    });

    document.addEventListener('click', function (ev) {
      if (!panel.contains(ev.target)) closeDropdown();
    });

    function runSearch(prefix) {
      var safe = prefix.replace(/[^0-9.a-fA-F:]/g, '');
      if (!safe) return;
      var sql = "SELECT src_ip FROM distinct_cache('flow_records', 'src_ip_distinct') " +
                "WHERE src_ip LIKE '" + safe + "%' LIMIT 20";
      var t0 = performance.now();
      fetch(url, {
        method: 'POST',
        headers: {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
        body: JSON.stringify({db: db, q: sql, format: 'json'}),
      })
        .then(function (r) { return r.json(); })
        .then(function (rows) {
          var ms = Math.round(performance.now() - t0);
          var label = document.getElementById('search-latency');
          if (label) label.textContent = ms;
          currentRows = rows || [];
          renderDropdown(currentRows);
          openDropdown();
        })
        .catch(function (e) {
          console.error('search failed', e);
          var label = document.getElementById('search-latency');
          if (label) label.textContent = 'err';
        });
    }

    function renderDropdown(rows) {
      dropdown.innerHTML = '';
      if (!rows || rows.length === 0) {
        var empty = el('div', {class: 'search-empty', text: 'no matches'});
        dropdown.appendChild(empty);
        return;
      }
      rows.forEach(function (row, i) {
        var r = el('div', {class: 'search-row', 'data-idx': i});
        r.appendChild(el('span', {class: 'src-ip-text', text: row.src_ip}));
        r.appendChild(el('span', {class: 'hint', text: 'enter to drill in'}));
        r.addEventListener('mousedown', function (ev) { ev.preventDefault(); selectRow(row); });
        dropdown.appendChild(r);
      });
    }

    function highlightActive() {
      var rows = dropdown.querySelectorAll('.search-row');
      rows.forEach(function (r, i) {
        r.classList.toggle('active', i === activeIdx);
        if (i === activeIdx) r.scrollIntoView({block: 'nearest'});
      });
    }

    function selectRow(row) {
      input.value = row.src_ip;
      closeDropdown();
      loadDetail(row.src_ip);
    }
  }

  // ──────────────────────────────────────────────────────────────────
  // Selected IP detail — direct fetch to src_ip_detail plugin
  // ──────────────────────────────────────────────────────────────────

  function loadDetail(srcIp) {
    var panel = document.getElementById('detail-panel');
    var content = document.getElementById('detail-content');
    if (!panel || !content) return;
    content.classList.remove('detail-empty');
    var url = panel.dataset.influxUrl + '/api/v3/engine/src_ip_detail';
    var token = panel.dataset.influxToken;
    content.innerHTML = '<div class="empty">loading detail for ' + srcIp + '…</div>';
    var t0 = performance.now();
    fetch(url, {
      method: 'POST',
      headers: {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
      body: JSON.stringify({src_ip: srcIp}),
    })
      .then(function (r) { return r.json(); })
      .then(function (raw) {
        var ms = Math.round(performance.now() - t0);
        var label = document.getElementById('detail-latency');
        if (label) label.textContent = ms;
        var data = (raw && raw.body && raw.body.src_ip) ? raw.body : raw;
        renderDetail(data);
      })
      .catch(function (e) {
        content.textContent = 'error: ' + e.message;
      });
  }

  function renderDetail(data) {
    var c = document.getElementById('detail-content');
    if (!c) return;
    c.innerHTML = '';

    c.appendChild(el('div', {class: 'detail-header'}, [
      el('div', null, [
        el('span', {class: 'ip-prefix', text: 'SRC'}),
        el('strong', {text: data.src_ip || '–'}),
      ]),
      el('span', {class: 'detail-ecn',
                  text: 'ECN-marked: ' + ((data.ecn_pct || 0) * 100).toFixed(3) + '%'}),
    ]));

    var sparkDiv = el('div', {class: 'detail-sparkline'});
    c.appendChild(sparkDiv);
    var xs = [], ys = [];
    (data.sparkline || []).forEach(function (s) {
      var ts = bucketToSeconds(s.bucket);
      if (!isFinite(ts)) return;
      xs.push(ts);
      ys.push(Number(s.bytes) || 0);
    });
    if (xs.length > 0) {
      new uPlot({
        width: sparkDiv.clientWidth || 600,
        height: 90,
        legend: {show: false},
        cursor: { drag: { x: false, y: false } },
        series: [
          {},
          {label: 'bytes', stroke: '#ff6ec4', width: 2, fill: 'rgba(255,110,196,0.10)'},
        ],
        axes: [
          {scale: 'x', stroke: '#6c7da3', grid: {stroke: 'rgba(255,255,255,0.04)'}},
          {scale: 'y', stroke: '#6c7da3', grid: {stroke: 'rgba(255,255,255,0.04)'},
           values: function (_, ticks) { return ticks.map(formatBytes); }},
        ],
      }, [xs, ys], sparkDiv);
    } else {
      sparkDiv.innerHTML = '<div class="empty">no sparkline data</div>';
    }

    var grid = el('div', {class: 'detail-grid'});

    var dstWrap = el('div');
    dstWrap.appendChild(el('h4', {text: 'Top destinations'}));
    var dstTable = el('table', {class: 'data'});
    dstTable.appendChild(el('thead', null, [el('tr', null, [
      el('th', {text: 'dst_ip'}), el('th', {class: 'num', text: 'bytes'})])]));
    var dtb = el('tbody');
    (data.top_destinations || []).forEach(function (d) {
      dtb.appendChild(el('tr', null, [
        el('td', {class: 'ip', text: d.dst_ip}),
        el('td', {class: 'num', text: formatBytes(d.bytes)}),
      ]));
    });
    dstTable.appendChild(dtb);
    dstWrap.appendChild(dstTable);
    grid.appendChild(dstWrap);

    var leafWrap = el('div');
    leafWrap.appendChild(el('h4', {text: 'Leaf distribution'}));
    var leafTable = el('table', {class: 'data'});
    leafTable.appendChild(el('thead', null, [el('tr', null, [
      el('th', {text: 'dst leaf'}), el('th', {class: 'num', text: 'bytes'})])]));
    var ltb = el('tbody');
    (data.leaf_distribution || []).forEach(function (l) {
      ltb.appendChild(el('tr', null, [
        el('td', {class: 'ip', text: l.dst_switch}),
        el('td', {class: 'num', text: formatBytes(l.bytes)}),
      ]));
    });
    leafTable.appendChild(ltb);
    leafWrap.appendChild(leafTable);
    grid.appendChild(leafWrap);

    c.appendChild(grid);
  }

  // ──────────────────────────────────────────────────────────────────
  // Cluster strip — 5-node /health pings + plugin heartbeat
  // ──────────────────────────────────────────────────────────────────

  // Track previous fabric_health timestamp to fire a "tick" pulse
  // animation on the process node tile when a new schedule run lands.
  var lastFabricHealthMs = null;
  var lastIngestMs = null;

  function pollCluster() {
    var strip = document.getElementById('cluster-strip');
    if (!strip) return;
    var pollMs = parseInt(strip.dataset.pollMs, 10) || 3000;

    function fetchOnce() {
      fetch('/partials/cluster')
        .then(function (r) { return r.json(); })
        .then(function (data) {
          (data.nodes || []).forEach(function (n) {
            var tile = strip.querySelector('[data-node="' + n.id + '"]');
            if (!tile) return;
            var dot = tile.querySelector('.dot');
            var rtt = tile.querySelector('.rtt');
            tile.classList.toggle('is-down', !n.alive);
            if (dot) {
              dot.classList.toggle('dot-down', !n.alive);
              dot.classList.toggle('dot-stale', false);
            }
            if (rtt) rtt.textContent = n.alive ? (n.rtt_ms != null ? n.rtt_ms + ' ms' : 'ok') : 'down';
          });

          // Heartbeat strip
          updateHeartbeat('hb-fabric-health', data.last_fabric_health, 10_000, 30_000);
          updateHeartbeat('hb-anomaly',       data.last_anomaly,       10_000, 30_000);
          updateHeartbeat('hb-ingest',        data.last_interface,      5_000,  15_000);

          // Pulse process tile when fabric_health rolled over
          var fhMs = timeAgo(data.last_fabric_health);
          if (fhMs != null) {
            var fhAbs = Date.now() - fhMs;
            if (lastFabricHealthMs == null) lastFabricHealthMs = fhAbs;
            else if (fhAbs > lastFabricHealthMs) {
              lastFabricHealthMs = fhAbs;
              pulseTile('nt-process');
            }
          }
          // Pulse ingest tiles when fresh interface_counters land
          var inMs = timeAgo(data.last_interface);
          if (inMs != null) {
            var inAbs = Date.now() - inMs;
            if (lastIngestMs == null) lastIngestMs = inAbs;
            else if (inAbs > lastIngestMs) {
              lastIngestMs = inAbs;
              pulseTile('nt-ingest-1');
              pulseTile('nt-ingest-2');
            }
          }
        })
        .catch(function (e) { console.warn('cluster poll failed', e); });
    }
    fetchOnce();
    setInterval(fetchOnce, pollMs);
  }

  function pulseTile(nodeId) {
    var tile = document.querySelector('[data-node="' + nodeId + '"]');
    if (!tile) return;
    tile.classList.remove('is-pulse');
    // force reflow so animation re-fires
    void tile.offsetWidth;
    tile.classList.add('is-pulse');
    setTimeout(function () { tile.classList.remove('is-pulse'); }, 1500);
  }

  function updateHeartbeat(elId, tsValue, freshMs, staleMs) {
    var lbl = document.getElementById(elId);
    if (!lbl) return;
    var ago = timeAgo(tsValue);
    if (ago == null) {
      lbl.innerHTML = '<span class="down">never</span>';
      return;
    }
    var cls = 'fresh';
    if (ago > staleMs) cls = 'down';
    else if (ago > freshMs) cls = 'stale';
    lbl.innerHTML = '<span class="' + cls + '">' + fmtAgo(ago) + '</span>';
  }

  // ──────────────────────────────────────────────────────────────────
  // Fabric topology SVG — 8 spines × 16 leaves
  // ──────────────────────────────────────────────────────────────────

  function pollTopology() {
    var panel = document.getElementById('topology-panel');
    var stage = document.getElementById('topology-stage');
    if (!panel || !stage) return;
    var pollMs = parseInt(panel.dataset.pollMs, 10) || 5000;
    var nSpines = parseInt(panel.dataset.spines, 10) || 8;
    var nLeaves = parseInt(panel.dataset.leaves, 10) || 16;

    var W = 400, H = 300;
    var svg = svgEl('svg', {viewBox: '0 0 ' + W + ' ' + H, preserveAspectRatio: 'xMidYMid meet'});
    stage.innerHTML = '';
    stage.appendChild(svg);

    // Layout
    var spineY = 50, leafY = 220;
    var spineW = 30, spineH = 18;
    var leafW = 18, leafH = 28;
    var marginX = 20;
    var spineXs = layoutXs(nSpines, marginX, W - marginX);
    var leafXs  = layoutXs(nLeaves, marginX, W - marginX);

    // Rail labels
    svg.appendChild(svgEl('text', {x: 8, y: spineY - 24, class: 'topo-rail-label'})).textContent = 'SPINE TIER';
    svg.appendChild(svgEl('text', {x: 8, y: leafY  - 14, class: 'topo-rail-label'})).textContent = 'LEAF TIER';

    // Links: every spine to every leaf (8 × 16 = 128). Drawn faintly,
    // recolored when either endpoint is hot.
    var links = [];
    for (var i = 0; i < nSpines; i++) {
      for (var j = 0; j < nLeaves; j++) {
        var x1 = spineXs[i] + spineW / 2;
        var y1 = spineY + spineH;
        var x2 = leafXs[j] + leafW / 2;
        var y2 = leafY;
        var ln = svgEl('line', {x1: x1, y1: y1, x2: x2, y2: y2, class: 'topo-link'});
        svg.appendChild(ln);
        links.push({line: ln, spineIdx: i, leafIdx: j});
      }
    }

    // Spine nodes
    var spineRects = [];
    var spineFills = [];
    for (var s = 0; s < nSpines; s++) {
      var sx = spineXs[s], sy = spineY;
      var r = svgEl('rect', {x: sx, y: sy, width: spineW, height: spineH, rx: 2, class: 'topo-node'});
      svg.appendChild(r);
      // Vertical fill — anchored to bottom, grows upward by util %
      var fill = svgEl('rect', {x: sx + 1, y: sy + spineH - 1, width: spineW - 2, height: 0, rx: 1, class: 'topo-fill'});
      svg.appendChild(fill);
      var lbl = svgEl('text', {x: sx + spineW / 2, y: sy + spineH / 2 + 2.5, class: 'topo-label'});
      lbl.textContent = 's' + (s + 1);
      svg.appendChild(lbl);
      spineRects.push(r);
      spineFills.push(fill);
    }

    // Leaf nodes
    var leafRects = [];
    var leafFills = [];
    for (var l = 0; l < nLeaves; l++) {
      var lx = leafXs[l], ly = leafY;
      var lr = svgEl('rect', {x: lx, y: ly, width: leafW, height: leafH, rx: 2, class: 'topo-node'});
      svg.appendChild(lr);
      var lf = svgEl('rect', {x: lx + 1, y: ly + leafH - 1, width: leafW - 2, height: 0, rx: 1, class: 'topo-fill'});
      svg.appendChild(lf);
      var ll = svgEl('text', {x: lx + leafW / 2, y: ly + leafH / 2 + 2.5, class: 'topo-label'});
      ll.textContent = String(l + 1).padStart(2, '0');
      svg.appendChild(ll);
      leafRects.push(lr);
      leafFills.push(lf);
    }

    function utilClass(u) {
      if (u >= 0.9) return 'crit';
      if (u >= 0.7) return 'warn';
      return null;
    }

    function applyState(rect, fill, nodeX, nodeY, nodeW, nodeH, util) {
      rect.classList.remove('is-warn', 'is-crit');
      fill.classList.remove('warn', 'crit');
      var cls = utilClass(util);
      if (cls === 'warn') { rect.classList.add('is-warn'); fill.classList.add('warn'); }
      else if (cls === 'crit') { rect.classList.add('is-crit'); fill.classList.add('crit'); }
      // Vertical fill: clamped util, minimum 1 px so even idle nodes
      // show a faint baseline indicator.
      var u = Math.max(0.02, Math.min(1, util));
      var innerH = nodeH - 2;
      var h = innerH * u;
      fill.setAttribute('y', (nodeY + nodeH - 1 - h));
      fill.setAttribute('height', h);
    }

    function fetchOnce() {
      fetch('/partials/topology')
        .then(function (r) { return r.json(); })
        .then(function (data) {
          // Build util maps keyed by index
          var spineUtil = new Array(nSpines).fill(0);
          var leafUtil  = new Array(nLeaves).fill(0);
          var spineBps  = new Array(nSpines).fill(0);
          var leafBps   = new Array(nLeaves).fill(0);

          (data.spines || []).forEach(function (s) {
            // name: "spine-N"
            var m = /^spine-(\d+)$/.exec(s.name);
            if (!m) return;
            var idx = Number(m[1]) - 1;
            if (idx < 0 || idx >= nSpines) return;
            spineUtil[idx] = s.util || 0;
            spineBps[idx]  = s.bps  || 0;
          });
          (data.leaves || []).forEach(function (l) {
            var m = /^leaf-0*(\d+)$/.exec(l.name);
            if (!m) return;
            var idx = Number(m[1]) - 1;
            if (idx < 0 || idx >= nLeaves) return;
            leafUtil[idx] = l.util || 0;
            leafBps[idx]  = l.bps  || 0;
          });

          for (var i = 0; i < nSpines; i++) {
            applyState(spineRects[i], spineFills[i], spineXs[i], spineY, spineW, spineH, spineUtil[i]);
          }
          for (var j = 0; j < nLeaves; j++) {
            applyState(leafRects[j], leafFills[j], leafXs[j], leafY, leafW, leafH, leafUtil[j]);
          }

          // Link colors: hot if either endpoint > 0.7, crit if > 0.9
          links.forEach(function (lk) {
            lk.line.classList.remove('hot', 'crit');
            var u = Math.max(spineUtil[lk.spineIdx] || 0, leafUtil[lk.leafIdx] || 0);
            if (u >= 0.9) lk.line.classList.add('crit');
            else if (u >= 0.7) lk.line.classList.add('hot');
          });

          // Meta line
          var bgpEl = document.getElementById('topo-bgp');
          if (bgpEl) bgpEl.textContent = (data.bgp_up != null ? data.bgp_up : '–') + '/' + (data.bgp_total || '–');

          var peakSwitch = '–', peakUtil = 0;
          (data.spines || []).concat(data.leaves || []).forEach(function (n) {
            if ((n.util || 0) > peakUtil) { peakUtil = n.util; peakSwitch = n.name; }
          });
          var peakEl = document.getElementById('topo-peak');
          if (peakEl) peakEl.textContent = peakSwitch + ' · ' + (peakUtil * 100).toFixed(0) + '%';

          var totalBps = spineBps.reduce(function (a, b) { return a + b; }, 0);
          var loadEl = document.getElementById('topo-load');
          if (loadEl) loadEl.textContent = formatBps(totalBps);
        })
        .catch(function (e) { console.warn('topology fetch failed', e); });
    }
    fetchOnce();
    setInterval(fetchOnce, pollMs);
  }

  function layoutXs(n, x0, x1) {
    var xs = [];
    if (n <= 1) return [(x0 + x1) / 2];
    var step = (x1 - x0) / n;
    for (var i = 0; i < n; i++) xs.push(x0 + step * i + (step / 2) - 9);
    return xs;
  }

  // ──────────────────────────────────────────────────────────────────

  document.addEventListener('DOMContentLoaded', function () {
    pollThroughput();
    pollTopTalkers();
    setupSearch();
    pollCluster();
    pollTopology();
  });
})();
