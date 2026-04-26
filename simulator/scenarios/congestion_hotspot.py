"""leaf-07 / et-0/0/12 climbs to 94% utilization; anomaly detector fires; banner flips DEGRADED.

Writes interface_counters rows for L=leaf-07/I=et-0/0/12 with
artificially high in_bytes and out_bytes deltas, simulating saturation.
After ~30 seconds at >90%, schedule_anomaly_detector should fire a
high_util anomaly. Then the scenario backs off and the anomaly
detector emits a cleared row.

Run via: make scenario name=congestion_hotspot
"""

from __future__ import annotations

import math

from simulator.scenarios._base import announce, now_ns, open_writer, sleep

SITE = "dc-east-1"
SWITCH = "leaf-07"
INTERFACE = "et-0/0/12"
CAPACITY_BPS = 100_000_000_000  # 100 Gbps
TICK_HZ = 1.0
RAMP_S = 10
HOLD_S = 30
RECOVERY_S = 5


def _interface_line(in_bytes: int, out_bytes: int, in_pkts: int, out_pkts: int,
                    ecn_marked: float, pfc_pause: float, t_ns: int) -> str:
    return (
        f"interface_counters,site={SITE},switch={SWITCH},interface={INTERFACE} "
        f"in_bytes={in_bytes}i,out_bytes={out_bytes}i,"
        f"in_pkts={in_pkts}i,out_pkts={out_pkts}i,"
        f"in_errors=0i,in_discards=0i,"
        f"optical_power_dbm=-2.0,"
        f"ecn_marked_pkts={ecn_marked:.1f},"
        f"pfc_pause_frames={pfc_pause:.1f} {t_ns}"
    )


def main() -> None:
    writer = open_writer()
    in_bytes = 0
    out_bytes = 0
    in_pkts = 0
    out_pkts = 0
    ecn_marked = 0.0
    pfc_pause = 0.0
    try:
        announce(1, "baseline: 10s of nominal traffic on leaf-07/et-0/0/12 (~30%)")
        for _ in range(10):
            bytes_per_sec = int(CAPACITY_BPS * 0.30 / 8)
            in_bytes += bytes_per_sec // 2
            out_bytes += bytes_per_sec // 2
            in_pkts += (bytes_per_sec // 2) // 1024
            out_pkts += (bytes_per_sec // 2) // 1024
            writer.write(_interface_line(
                in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause, now_ns()
            ))
            writer.flush()
            sleep(1)

        announce(2, f"ramp utilization 30% → 94% over {RAMP_S}s")
        for i in range(RAMP_S):
            util = 0.30 + (0.94 - 0.30) * (i + 1) / RAMP_S
            bytes_per_sec = int(CAPACITY_BPS * util / 8)
            pkts_per_sec = bytes_per_sec // 1024
            in_bytes += bytes_per_sec // 2
            out_bytes += bytes_per_sec // 2
            in_pkts += pkts_per_sec // 2
            out_pkts += pkts_per_sec // 2
            if util > 0.70:
                ecn_marked += pkts_per_sec * (util - 0.70) * 0.5
            writer.write(_interface_line(
                in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause, now_ns()
            ))
            writer.flush()
            sleep(1)

        announce(3, f"hold at 94% for {HOLD_S}s — anomaly detector should fire within 5s once 30s sustained")
        for _ in range(HOLD_S):
            util = 0.94
            bytes_per_sec = int(CAPACITY_BPS * util / 8)
            pkts_per_sec = bytes_per_sec // 1024
            in_bytes += bytes_per_sec // 2
            out_bytes += bytes_per_sec // 2
            in_pkts += pkts_per_sec // 2
            out_pkts += pkts_per_sec // 2
            ecn_marked += pkts_per_sec * (util - 0.70) * 0.5
            pfc_pause += pkts_per_sec * (util - 0.90) * 0.2
            writer.write(_interface_line(
                in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause, now_ns()
            ))
            writer.flush()
            sleep(1)

        announce(4, f"recovery: drop back to baseline; anomaly should clear within 5s")
        for _ in range(RECOVERY_S):
            util = 0.30
            bytes_per_sec = int(CAPACITY_BPS * util / 8)
            in_bytes += bytes_per_sec // 2
            out_bytes += bytes_per_sec // 2
            in_pkts += (bytes_per_sec // 2) // 1024
            out_pkts += (bytes_per_sec // 2) // 1024
            writer.write(_interface_line(
                in_bytes, out_bytes, in_pkts, out_pkts, ecn_marked, pfc_pause, now_ns()
            ))
            writer.flush()
            sleep(1)

        announce(5, "DONE — verify: SELECT * FROM anomalies WHERE switch='leaf-07' AND interface='et-0/0/12' ORDER BY time DESC LIMIT 5")
    finally:
        writer.flush()


if __name__ == "__main__":
    main()
