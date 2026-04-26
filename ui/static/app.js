// Network-telemetry dashboard JS:
//   - Throughput chart (FastAPI /partials/throughput JSON, uPlot)
//   - Top-N talkers panel — direct fetch to request_top_talkers plugin
//   - Source IP search — direct SQL fetch to query node, DVC-backed
//   - Selected IP detail — direct fetch to request_src_ip_detail on selection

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
      series: [
        {},
        {label: 'Spine', stroke: '#5ec1ff', width: 2},
        {label: 'Leaf uplinks', stroke: '#a3e635', width: 2, dash: [6, 4]},
        {label: 'Leaf downlinks', stroke: '#fbbf24', width: 2, dash: [2, 3]},
      ],
      axes: [
        {scale: 'x'},
        {scale: 'y', values: function (_, t) {
          return t.map(function (v) {
            if (v >= 1e12) return (v / 1e12).toFixed(1) + ' Tbps';
            if (v >= 1e9)  return (v / 1e9).toFixed(0) + ' Gbps';
            if (v >= 1e6)  return (v / 1e6).toFixed(0) + ' Mbps';
            return v.toFixed(0) + ' bps';
          });
        }},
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
          var byLayer = {spine: {x: [], y: []}, leaf_uplink: {x: [], y: []}, leaf_downlink: {x: [], y: []}};
          (payload.rows || []).forEach(function (r) {
            var layer = r.layer;
            if (!byLayer[layer]) return;
            var ts = bucketToSeconds(r.bucket);
            if (!isFinite(ts)) return;
            byLayer[layer].x.push(ts);
            byLayer[layer].y.push(Number(r.bps) || 0);
          });
          // Use spine x-axis as authoritative
          var xs = byLayer.spine.x;
          chart.setData([xs, byLayer.spine.y, byLayer.leaf_uplink.y, byLayer.leaf_downlink.y]);
        })
        .catch(function (e) { console.error('throughput fetch failed', e); });
    }
    fetchOnce();
    setInterval(fetchOnce, pollMs);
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
          if (label) label.textContent = 'error';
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
    var t = el('table', {class: 'talkers'});
    t.appendChild(el('thead', null, [el('tr', null, [
      el('th', {text: 'src_ip'}), el('th', {text: 'bytes'}),
      el('th', {text: 'packets'}), el('th', {text: 'top dst'}),
    ])]));
    var tb = el('tbody');
    talkers.forEach(function (row) {
      tb.appendChild(el('tr', null, [
        el('td', {text: row.src_ip}),
        el('td', {text: formatBytes(row.bytes)}),
        el('td', {text: row.packets.toLocaleString()}),
        el('td', {text: row.top_dst}),
      ]));
    });
    t.appendChild(tb);
    c.innerHTML = '';
    c.appendChild(t);
  }

  function formatBytes(b) {
    if (b >= 1e12) return (b / 1e12).toFixed(2) + ' TB';
    if (b >= 1e9) return (b / 1e9).toFixed(2) + ' GB';
    if (b >= 1e6) return (b / 1e6).toFixed(2) + ' MB';
    if (b >= 1e3) return (b / 1e3).toFixed(2) + ' kB';
    return b + ' B';
  }

  // ──────────────────────────────────────────────────────────────────
  // Source IP search — direct SQL to query node (DVC TVF), latency badge
  // ──────────────────────────────────────────────────────────────────

  function setupSearch() {
    var panel = document.getElementById('search-panel');
    var input = document.getElementById('src-ip-search');
    var results = document.getElementById('search-results');
    if (!panel || !input || !results) return;
    var url = panel.dataset.influxUrl + '/api/v3/query_sql';
    var db = panel.dataset.influxDb;
    var token = panel.dataset.influxToken;
    var debounceTimer = null;

    input.addEventListener('input', function () {
      var prefix = input.value.trim();
      if (debounceTimer) clearTimeout(debounceTimer);
      if (prefix.length < 1) {
        results.innerHTML = '';
        return;
      }
      debounceTimer = setTimeout(function () { runSearch(prefix); }, 200);
    });

    function runSearch(prefix) {
      // Escape: only allow digits, dots, colons, hex (for IPv6 prefixes if ever)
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
          renderSearchResults(rows || []);
        })
        .catch(function (e) {
          console.error('search failed', e);
        });
    }

    function renderSearchResults(rows) {
      results.innerHTML = '';
      if (!rows || rows.length === 0) {
        results.innerHTML = '<div class="empty">no matches</div>';
        return;
      }
      rows.forEach(function (row) {
        var b = el('button', {class: 'search-result', text: row.src_ip});
        b.addEventListener('click', function () {
          loadDetail(row.src_ip);
        });
        results.appendChild(b);
      });
    }
  }

  // ──────────────────────────────────────────────────────────────────
  // Selected IP detail — direct fetch to src_ip_detail plugin
  // ──────────────────────────────────────────────────────────────────

  function loadDetail(srcIp) {
    var panel = document.getElementById('detail-panel');
    var content = document.getElementById('detail-content');
    if (!panel || !content) return;
    var url = panel.dataset.influxUrl + '/api/v3/engine/src_ip_detail';
    var token = panel.dataset.influxToken;
    content.textContent = 'loading…';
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
      el('strong', {text: data.src_ip}),
      el('span', {class: 'detail-ecn',
                  text: 'ECN-marked: ' + (data.ecn_pct * 100).toFixed(3) + '%'}),
    ]));

    // Sparkline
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
        height: 80,
        legend: {show: false},
        series: [{}, {label: 'bytes/min', stroke: '#5ec1ff', width: 2}],
        axes: [{scale: 'x'}, {scale: 'y',
          values: function (_, t) { return t.map(function (v) { return formatBytes(v); }); }}],
      }, [xs, ys], sparkDiv);
    }

    // Top destinations
    var dstTable = el('table', {class: 'detail-table'});
    dstTable.appendChild(el('thead', null, [el('tr', null, [
      el('th', {text: 'top dst'}), el('th', {text: 'bytes'})])]));
    var dtb = el('tbody');
    (data.top_destinations || []).forEach(function (d) {
      dtb.appendChild(el('tr', null, [
        el('td', {text: d.dst_ip}), el('td', {text: formatBytes(d.bytes)}),
      ]));
    });
    dstTable.appendChild(dtb);
    c.appendChild(dstTable);

    // Leaf distribution
    var leafTable = el('table', {class: 'detail-table'});
    leafTable.appendChild(el('thead', null, [el('tr', null, [
      el('th', {text: 'dst leaf'}), el('th', {text: 'bytes'})])]));
    var ltb = el('tbody');
    (data.leaf_distribution || []).forEach(function (l) {
      ltb.appendChild(el('tr', null, [
        el('td', {text: l.dst_switch}), el('td', {text: formatBytes(l.bytes)}),
      ]));
    });
    leafTable.appendChild(ltb);
    c.appendChild(leafTable);
  }

  document.addEventListener('DOMContentLoaded', function () {
    pollThroughput();
    pollTopTalkers();
    setupSearch();
  });
})();
