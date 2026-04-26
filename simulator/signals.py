"""Network-telemetry domain signal generators.

Each class produces line protocol when ticked. The Fabric aggregate
composes the topology (8 spines + 16 leaves with 48 servers each by
default) and ticks every interface, BGP session, and latency probe in
lockstep, plus emits a configurable number of sampled flow records per
tick.

Signals support runtime overrides (e.g., `InterfaceCounters.set_utilization`,
`BGPSession.set_state`, `FlowRecord.set_hot_source`) so scenarios can
inject specific patterns without modifying the simulator main loop.
"""

from __future__ import annotations

import ipaddress
import random
from dataclasses import dataclass, field
from typing import Literal

from simulator.signals_base import jitter

Role = Literal["spine", "leaf"]
BGPState = Literal["established", "idle", "active", "connect", "openconfirm"]


def _esc(s: str) -> str:
    return s.replace(",", r"\,").replace(" ", r"\ ").replace("=", r"\=")


def _tag_block(tags: dict[str, str]) -> str:
    return ",".join(f"{_esc(k)}={_esc(v)}" for k, v in tags.items())


# ---------------------------------------------------------------------------
# Interface counters (1 Hz per interface)
# ---------------------------------------------------------------------------


@dataclass
class InterfaceCounters:
    site: str
    switch: str
    interface: str
    capacity_bps: int  # e.g., 100Gbps = 100_000_000_000
    seed: int
    _utilization: float = field(init=False, default=0.30)
    _in_bytes: int = field(init=False, default=0)
    _out_bytes: int = field(init=False, default=0)
    _in_pkts: int = field(init=False, default=0)
    _out_pkts: int = field(init=False, default=0)
    _in_errors: int = field(init=False, default=0)
    _in_discards: int = field(init=False, default=0)
    _ecn_marked: int = field(init=False, default=0)
    _pfc_pause: int = field(init=False, default=0)
    _noise: object = field(init=False)
    _last_t: float = field(init=False, default=0.0)
    _error_rate: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        self._noise = jitter(seed=self.seed, std=0.03)

    def set_utilization(self, fraction: float) -> None:
        """0.0..1.0 — what fraction of capacity_bps to drive."""
        self._utilization = max(0.0, min(1.0, fraction))

    def set_error_rate(self, fraction: float) -> None:
        """0.0..1.0 — fraction of packets that increment in_errors."""
        self._error_rate = max(0.0, min(1.0, fraction))

    def tick(self, t_seconds: float, t_ns: int) -> list[str]:
        dt = max(0.0, t_seconds - self._last_t) if self._last_t else 1.0
        self._last_t = t_seconds
        util = max(0.0, min(1.0, self._utilization + self._noise(t_seconds)))
        bps = util * self.capacity_bps
        bytes_this_tick = int(bps * dt / 8)
        # Each direction sees the full utilization-driven byte count
        # (real interfaces have independent in/out counters).
        self._in_bytes += bytes_this_tick
        self._out_bytes += bytes_this_tick
        # Average packet size 1024B
        pkts_this_tick = bytes_this_tick // 1024
        self._in_pkts += pkts_this_tick
        self._out_pkts += pkts_this_tick
        self._in_errors += int(pkts_this_tick * self._error_rate)
        # ECN: increases sharply above 70% util
        if util > 0.70:
            self._ecn_marked += int(pkts_this_tick * (util - 0.70) * 0.5)
        # PFC pause: increases above 90%
        if util > 0.90:
            self._pfc_pause += int(pkts_this_tick * (util - 0.90) * 0.2)

        tags = _tag_block(
            {
                "site": self.site,
                "switch": self.switch,
                "interface": self.interface,
            }
        )
        fields = (
            f"in_bytes={self._in_bytes}i,out_bytes={self._out_bytes}i,"
            f"in_pkts={self._in_pkts}i,out_pkts={self._out_pkts}i,"
            f"in_errors={self._in_errors}i,in_discards={self._in_discards}i,"
            f"optical_power_dbm={-2.0 + self._noise(t_seconds + 0.5):.3f},"
            f"ecn_marked_pkts={self._ecn_marked:.1f},"
            f"pfc_pause_frames={self._pfc_pause:.1f}"
        )
        return [f"interface_counters,{tags} {fields} {t_ns}"]


# ---------------------------------------------------------------------------
# BGP sessions (1 Hz per session)
# ---------------------------------------------------------------------------


@dataclass
class BGPSession:
    site: str
    switch: str
    peer_switch: str
    seed: int
    _state: BGPState = field(init=False, default="established")
    _uptime_s: int = field(init=False, default=0)
    _prefixes: int = field(init=False, default=0)
    _rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)
        # Realistic per-session prefix count: 100-2000
        self._prefixes = 100 + self._rng.randint(0, 1900)

    def set_state(self, state: BGPState) -> None:
        if state == "established" and self._state != "established":
            self._uptime_s = 0
        self._state = state

    def state(self) -> BGPState:
        return self._state

    def tick(self, t_seconds: float, t_ns: int) -> list[str]:
        if self._state == "established":
            self._uptime_s += 1
        else:
            self._uptime_s = 0
        tags = _tag_block(
            {
                "site": self.site,
                "switch": self.switch,
                "peer_switch": self.peer_switch,
            }
        )
        fields = (
            f'state="{self._state}",prefixes_received={self._prefixes}i,uptime_s={self._uptime_s}i'
        )
        return [f"bgp_sessions,{tags} {fields} {t_ns}"]


# ---------------------------------------------------------------------------
# Flow records (event-driven; sampled like sFlow 1:4096)
# ---------------------------------------------------------------------------


@dataclass
class FlowRecord:
    site: str
    seed: int
    _rng: random.Random = field(init=False)
    _hot_src: str | None = field(init=False, default=None)
    _hot_weight: float = field(init=False, default=1.0)
    # IP pools: 10.0.0.0/8 with /16 per leaf (16 leaves × /16)
    _leaf_ips: list[list[str]] = field(init=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)
        # Pre-generate ~100 IPs per leaf for reproducibility
        self._leaf_ips = []
        for li in range(16):
            base = ipaddress.ip_network(f"10.{li}.0.0/16")
            ips = [str(base.network_address + 1 + self._rng.randint(0, 65000)) for _ in range(100)]
            self._leaf_ips.append(ips)

    def set_hot_source(self, src_ip: str, weight: float = 10.0) -> None:
        self._hot_src = src_ip
        self._hot_weight = max(1.0, weight)

    def emit_one(self, t_ns: int) -> list[str]:
        # Pick source: hot src wins with probability weight/(weight+n_leaves).
        # With 16 leaves and weight=10, that's ~38% — a "very large minority"
        # the way scenarios expect for a hot-talker case.
        if self._hot_src and self._rng.random() < self._hot_weight / (self._hot_weight + 16):
            src_ip = self._hot_src
            src_leaf_idx = 4 if self._hot_src.startswith("10.4.") else 0
        else:
            src_leaf_idx = self._rng.randint(0, 15)
            src_ip = self._rng.choice(self._leaf_ips[src_leaf_idx])
        # Destination on a different leaf for east-west traffic
        dst_leaf_idx = (src_leaf_idx + self._rng.randint(1, 15)) % 16
        dst_ip = self._rng.choice(self._leaf_ips[dst_leaf_idx])
        bytes_ = self._rng.randint(64, 1500) * self._rng.randint(1, 100)
        packets = max(1, bytes_ // 1024)
        duration_ms = self._rng.uniform(0.1, 50.0)
        tags = _tag_block(
            {
                "site": self.site,
                "src_ip": src_ip,
                "dst_ip": dst_ip,
                "src_switch": f"leaf-{src_leaf_idx + 1:02d}",
                "dst_switch": f"leaf-{dst_leaf_idx + 1:02d}",
                "vrf": "default",
            }
        )
        fields = f"bytes={bytes_}i,packets={packets}i,duration_ms={duration_ms:.3f}"
        return [f"flow_records,{tags} {fields} {t_ns}"]


# ---------------------------------------------------------------------------
# Latency probes (1 Hz per pair)
# ---------------------------------------------------------------------------


@dataclass
class LatencyProbe:
    site: str
    src_switch: str
    dst_switch: str
    seed: int
    _baseline_us: float = field(init=False, default=0.0)
    _noise: object = field(init=False)

    def __post_init__(self) -> None:
        rng = random.Random(self.seed)
        # Spine-leaf: 5-15 us; leaf-leaf via spine: 10-30 us
        self._baseline_us = rng.uniform(5.0, 30.0)
        self._noise = jitter(seed=self.seed + 1000, std=2.0)

    def tick(self, t_seconds: float, t_ns: int) -> list[str]:
        rtt = max(1.0, self._baseline_us + self._noise(t_seconds))
        tags = _tag_block(
            {
                "site": self.site,
                "src_switch": self.src_switch,
                "dst_switch": self.dst_switch,
            }
        )
        return [f"latency_probes,{tags} rtt_us={rtt:.3f} {t_ns}"]


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------


@dataclass
class Switch:
    role: Role
    name: str  # "spine-1", "leaf-07"


@dataclass
class Fabric:
    site: str
    switches: list[Switch]
    interfaces: list[InterfaceCounters]
    bgp_sessions: list[BGPSession]
    latency_probes: list[LatencyProbe]
    flow_record_emitter: FlowRecord

    def tick(self, t_seconds: float, t_ns: int, flow_count: int) -> list[str]:
        out: list[str] = []
        for ic in self.interfaces:
            out.extend(ic.tick(t_seconds, t_ns))
        for s in self.bgp_sessions:
            out.extend(s.tick(t_seconds, t_ns))
        for lp in self.latency_probes:
            out.extend(lp.tick(t_seconds, t_ns))
        for _ in range(flow_count):
            out.extend(self.flow_record_emitter.emit_one(t_ns))
        return out

    def find_interface(self, switch: str, interface: str) -> InterfaceCounters:
        for ic in self.interfaces:
            if ic.switch == switch and ic.interface == interface:
                return ic
        raise KeyError(f"{switch}/{interface}")

    def find_bgp_session(self, switch: str, peer_switch: str) -> BGPSession:
        for s in self.bgp_sessions:
            if s.switch == switch and s.peer_switch == peer_switch:
                return s
        raise KeyError(f"{switch}↔{peer_switch}")


def build_fabric(
    site: str,
    spines: int,
    leaves: int,
    servers_per_leaf: int,
    seed: int,
) -> Fabric:
    switches: list[Switch] = []
    interfaces: list[InterfaceCounters] = []
    bgp_sessions: list[BGPSession] = []
    latency_probes: list[LatencyProbe] = []

    for i in range(1, spines + 1):
        switches.append(Switch(role="spine", name=f"spine-{i}"))
    for j in range(1, leaves + 1):
        switches.append(Switch(role="leaf", name=f"leaf-{j:02d}"))

    # Spine-side interfaces (one per leaf)
    for spine in [s for s in switches if s.role == "spine"]:
        for j in range(1, leaves + 1):
            iface = f"et-0/0/{j}"
            interfaces.append(
                InterfaceCounters(
                    site=site,
                    switch=spine.name,
                    interface=iface,
                    capacity_bps=100_000_000_000,
                    seed=seed + hash((spine.name, iface)) % 100_000,
                )
            )

    # Leaf-side spine uplinks + server downlinks
    for leaf in [s for s in switches if s.role == "leaf"]:
        for i in range(1, spines + 1):
            iface = f"et-0/0/{i}"  # uplink to spine-i
            interfaces.append(
                InterfaceCounters(
                    site=site,
                    switch=leaf.name,
                    interface=iface,
                    capacity_bps=100_000_000_000,
                    seed=seed + hash((leaf.name, iface)) % 100_000,
                )
            )
        for k in range(1, servers_per_leaf + 1):
            iface = f"et-0/1/{k}"  # server downlink
            interfaces.append(
                InterfaceCounters(
                    site=site,
                    switch=leaf.name,
                    interface=iface,
                    capacity_bps=25_000_000_000,
                    seed=seed + hash((leaf.name, iface)) % 100_000,
                )
            )

    # Full-mesh BGP: each leaf to every spine
    for leaf in [s for s in switches if s.role == "leaf"]:
        for spine in [s for s in switches if s.role == "spine"]:
            bgp_sessions.append(
                BGPSession(
                    site=site,
                    switch=leaf.name,
                    peer_switch=spine.name,
                    seed=seed + hash((leaf.name, spine.name)) % 100_000,
                )
            )

    # Latency probes: spine pairs (28) + leaf pairs sampled (36) = 64
    spine_names = [s.name for s in switches if s.role == "spine"]
    leaf_names = [s.name for s in switches if s.role == "leaf"]
    pair_count = 0
    for i, a in enumerate(spine_names):
        for b in spine_names[i + 1 :]:
            latency_probes.append(
                LatencyProbe(
                    site=site,
                    src_switch=a,
                    dst_switch=b,
                    seed=seed + hash((a, b)) % 100_000,
                )
            )
            pair_count += 1
    leaf_rng = random.Random(seed + 999)
    leaf_pairs_seen: set[tuple[str, str]] = set()
    while pair_count < 64:
        a = leaf_rng.choice(leaf_names)
        b = leaf_rng.choice(leaf_names)
        if a >= b or (a, b) in leaf_pairs_seen:
            continue
        leaf_pairs_seen.add((a, b))
        latency_probes.append(
            LatencyProbe(
                site=site,
                src_switch=a,
                dst_switch=b,
                seed=seed + hash((a, b)) % 100_000,
            )
        )
        pair_count += 1

    flow_record_emitter = FlowRecord(site=site, seed=seed + 7777)

    return Fabric(
        site=site,
        switches=switches,
        interfaces=interfaces,
        bgp_sessions=bgp_sessions,
        latency_probes=latency_probes,
        flow_record_emitter=flow_record_emitter,
    )
