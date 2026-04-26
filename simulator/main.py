"""Simulator entry point. Ticks the fabric and writes line protocol via
the round-robin writer to two ingest nodes."""

from __future__ import annotations

import logging
import time

from simulator.config import load
from simulator.signals import build_fabric
from simulator.writer import InfluxDB3Writer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("simulator")


def main() -> None:
    cfg = load()
    log.info("starting simulator: %s", cfg)
    writer = InfluxDB3Writer(
        urls=cfg.ingest_urls,
        database=cfg.database,
        token=cfg.token,
        batch_size=2000,
    )
    fabric = build_fabric(
        site=cfg.site,
        spines=cfg.spines,
        leaves=cfg.leaves,
        servers_per_leaf=cfg.servers_per_leaf,
        seed=cfg.seed,
    )
    period = 1.0 / cfg.rate_hz
    flows_per_tick = max(1, int(cfg.flow_records_per_sec * period))
    t0 = time.time()
    tick = 0
    try:
        while True:
            now = time.time()
            t_seconds = now - t0
            if cfg.duration_s is not None and t_seconds >= cfg.duration_s:
                break
            t_ns = int(now * 1_000_000_000)
            for line in fabric.tick(t_seconds, t_ns, flow_count=flows_per_tick):
                writer.write(line)
            tick += 1
            if tick % 10 == 0:
                writer.flush()
                log.info("tick=%d t=%.1fs flows/tick=%d", tick, t_seconds, flows_per_tick)
            sleep_for = period - (time.time() - now)
            if sleep_for > 0:
                time.sleep(sleep_for)
    finally:
        writer.flush()
        log.info("simulator exiting after %d ticks", tick)


if __name__ == "__main__":
    main()
