"""leaf-07 / et-0/0/12 climbs to 94% utilization; anomaly detector fires; banner flips DEGRADED.

Writes interface_counters rows for L=leaf-07/I=et-0/0/12 with
artificially high in_bytes and out_bytes deltas, simulating saturation.
After ~30 seconds at >90%, schedule_anomaly_detector should fire a
high_util anomaly. Then the scenario backs off and the anomaly
detector emits a cleared row.

Run via: make scenario name=congestion_hotspot
"""

from __future__ import annotations

import time

from simulator.scenarios._base import announce, now_ns, open_writer, sleep

SITE = "dc-east-1"
SWITCH = "leaf-07"
INTERFACE = "et-0/0/12"
CAPACITY_BPS = 100_000_000_000  # 100 Gbps
TICK_HZ = 1.0
RAMP_S = 10
HOLD_S = 30
RECOVERY_S = 5


def _interface_line(
    in_bytes: int,
    out_bytes: int,
    in_pkts: int,
    out_pkts: int,
    ecn_marked: float,
    pfc_pause: float,
    t_ns: int,
) -> str:
    return (
        f"interface_counters,site={SITE},switch={SWITCH},interface={INTERFACE} "
        f"in_bytes={in_bytes}i,out_bytes={out_bytes}i,"
        f"in_pkts={in_pkts}i,out_pkts={out_pkts}i,"
        f"in_errors=0i,in_discards=0i,"
        f"optical_power_dbm=-2.0,"
        f"ecn_marked_pkts={ecn_marked:.1f},"
        f"pfc_pause_frames={pfc_pause:.1f} {t_ns}"
    )


def _emit_at_util(
    writer,
    in_bytes: int,
    out_bytes: int,
    in_pkts: int,
    out_pkts: int,
    ecn_marked: float,
    pfc_pause: float,
    util: float,
    dt: float,
) -> tuple[int, int, int, int, float, float]:
    """Advance counters by ``util * CAPACITY_BPS * dt`` and write one row.

    Returns the updated counter tuple.
    """
    bytes_added = int(CAPACITY_BPS * util * dt / 8)
    pkts_added = bytes_added // 1024
    in_bytes += bytes_added
    out_bytes += bytes_added
    in_pkts += pkts_added
    out_pkts += pkts_added
    if util > 0.70:
        ecn_marked += pkts_added * (util - 0.70) * 0.5
    if util > 0.90:
        pfc_pause += pkts_added * (util - 0.90) * 0.2
    writer.write(
        _interface_line(in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause, now_ns())
    )
    writer.flush()
    return in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause


def main() -> None:
    writer = open_writer()
    in_bytes = 0
    out_bytes = 0
    in_pkts = 0
    out_pkts = 0
    ecn_marked = 0.0
    pfc_pause = 0.0
    last_t = time.monotonic()
    try:
        # Utilization is the per-direction load (what the detector compares
        # against capacity_bps). So at 94% util, both in_bytes and out_bytes
        # advance by 94% of capacity per second — and we scale by the actual
        # wall-clock dt so the bps the detector observes lines up with util.
        announce(1, "baseline: 10s of nominal traffic on leaf-07/et-0/0/12 (~30%)")
        for _ in range(10):
            sleep(1)
            now_t = time.monotonic()
            dt = now_t - last_t
            last_t = now_t
            in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause = _emit_at_util(
                writer,
                in_bytes,
                out_bytes,
                in_pkts,
                out_pkts,
                ecn_marked,
                pfc_pause,
                0.30,
                dt,
            )

        announce(2, f"ramp utilization 30% → 94% over {RAMP_S}s")
        for i in range(RAMP_S):
            sleep(1)
            now_t = time.monotonic()
            dt = now_t - last_t
            last_t = now_t
            util = 0.30 + (0.94 - 0.30) * (i + 1) / RAMP_S
            in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause = _emit_at_util(
                writer,
                in_bytes,
                out_bytes,
                in_pkts,
                out_pkts,
                ecn_marked,
                pfc_pause,
                util,
                dt,
            )

        announce(
            3,
            f"hold at 94% for {HOLD_S}s — anomaly detector should fire within 5s once 30s sustained",
        )
        for _ in range(HOLD_S):
            sleep(1)
            now_t = time.monotonic()
            dt = now_t - last_t
            last_t = now_t
            in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause = _emit_at_util(
                writer,
                in_bytes,
                out_bytes,
                in_pkts,
                out_pkts,
                ecn_marked,
                pfc_pause,
                0.94,
                dt,
            )

        announce(4, "recovery: drop back to baseline; anomaly should clear within 5s")
        for _ in range(RECOVERY_S):
            sleep(1)
            now_t = time.monotonic()
            dt = now_t - last_t
            last_t = now_t
            in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause = _emit_at_util(
                writer,
                in_bytes,
                out_bytes,
                in_pkts,
                out_pkts,
                ecn_marked,
                pfc_pause,
                0.30,
                dt,
            )

        announce(
            5,
            "DONE — verify: SELECT * FROM anomalies WHERE switch='leaf-07' AND interface='et-0/0/12' ORDER BY time DESC LIMIT 5",
        )
    finally:
        writer.flush()


if __name__ == "__main__":
    main()
