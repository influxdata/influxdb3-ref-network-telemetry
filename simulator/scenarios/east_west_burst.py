"""10x traffic burst from 10.4.7.91; typeahead finds it sub-ms; detail panel shows the spike.

Writes ~10x extra flow_records from src_ip=10.4.7.91 over 30 seconds.
No fabric-level anomaly fires (single-source bursts don't necessarily
breach thresholds); the scenario exists to populate the DVC for the
typeahead and give the detail panel something dramatic to render.

Run via: make scenario name=east_west_burst
"""

from __future__ import annotations

import random

from simulator.scenarios._base import announce, now_ns, open_writer, sleep

SITE = "dc-east-1"
HOT_SRC_IP = "10.4.7.91"
HOT_SRC_LEAF = "leaf-05"  # 10.4.x.x sourced from leaf-05
DURATION_S = 30
EXTRA_FLOWS_PER_SEC = 200  # on top of the simulator's nominal ~5000/s

# A small set of destination IPs across other leaves for variety.
DESTINATIONS = [
    ("10.0.1.5", "leaf-01"),
    ("10.1.4.13", "leaf-02"),
    ("10.7.2.91", "leaf-08"),
    ("10.12.0.42", "leaf-13"),
    ("10.3.9.7", "leaf-04"),
]


def _flow_line(
    dst_ip: str, dst_switch: str, bytes_: int, packets: int, duration_ms: float, t_ns: int
) -> str:
    return (
        f"flow_records,site={SITE},src_ip={HOT_SRC_IP},dst_ip={dst_ip},"
        f"src_switch={HOT_SRC_LEAF},dst_switch={dst_switch},vrf=default "
        f"bytes={bytes_}i,packets={packets}i,duration_ms={duration_ms:.3f} {t_ns}"
    )


def main() -> None:
    writer = open_writer()
    rng = random.Random(2026)
    try:
        announce(1, f"baseline: 10s with no extra traffic from {HOT_SRC_IP}")
        sleep(10)

        announce(2, f"injecting {EXTRA_FLOWS_PER_SEC}/s from {HOT_SRC_IP} for {DURATION_S}s")
        for sec in range(DURATION_S):
            for _ in range(EXTRA_FLOWS_PER_SEC):
                dst_ip, dst_switch = rng.choice(DESTINATIONS)
                bytes_ = rng.randint(1024, 1500) * rng.randint(50, 200)  # large bursts
                packets = max(1, bytes_ // 1024)
                duration_ms = rng.uniform(1.0, 30.0)
                writer.write(_flow_line(dst_ip, dst_switch, bytes_, packets, duration_ms, now_ns()))
            writer.flush()
            if sec % 5 == 0:
                announce(
                    3,
                    f"  t={sec}s — {EXTRA_FLOWS_PER_SEC * (sec + 1)} extra flows from {HOT_SRC_IP} so far",
                )
            sleep(1)

        announce(
            4, f"DONE — verify: typeahead '10.4' returns {HOT_SRC_IP}; detail panel shows the spike"
        )
    finally:
        writer.flush()


if __name__ == "__main__":
    main()
