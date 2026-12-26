#!/usr/bin/env python3
"""Serverless, read-only BitTorrent Mainline DHT live player counter for PeerParty Public Sessions.

Computes PeerParty's exact public-session DHT info-hash for each game's exe stem
(matching crates/core/core/src/inet/code.rs: RoomCode::public().topic("exe:<stem>", hour_slot)),
queries BEP 5 get_peers in read-only mode (BEP 43 ro=1), and publishes live.json to a GitHub Gist.
Zero PeerParty servers, zero telemetry, zero client modifications required.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import random
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GAMES = ROOT / "data" / "games.json"
DEFAULT_CACHE = Path.home() / ".cache" / "peerparty-dht-nodes.json"
DEFAULT_GIST_ID = "b5e68af8fac1b669fa3217d225f7555e"

BOOTSTRAP_NODES = [
    ("router.bittorrent.com", 6881),
    ("dht.transmissionbt.com", 6881),
    ("dht.libtorrent.org", 6881),
    ("router.utorrent.com", 6881),
]


# --- Exact PeerParty RoomCode::public().topic() implementation ---
def _hkdf_sha256(salt: bytes, ikm: bytes, info: bytes, length: int = 32) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out = b""
    t = b""
    counter = 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([counter]), hashlib.sha256).digest()
        out += t
        counter += 1
    return out[:length]


_PUBLIC_SECRET = hashlib.sha256(b"peerparty public sessions v1").digest()[:15]
_PUBLIC_TOPIC_KEY = _hkdf_sha256(b"peerparty/inet/v1", _PUBLIC_SECRET, b"topic", 32)


def peerparty_public_topic(game_key: str, hour_slot: int) -> bytes:
    """Exact match to RoomCode::public().topic(game_key, hour_slot) in crates/core/core/src/inet/code.rs."""
    msg = (
        b"peerparty/1/room/"
        + _PUBLIC_TOPIC_KEY
        + b"\x00"
        + game_key.encode("utf-8")
        + b"\x00"
        + struct.pack(">Q", hour_slot)
    )
    return hashlib.sha1(msg).digest()


# --- Minimal BEP 5 Bencode encoder/decoder ---
def bencode(obj: Any) -> bytes:
    if isinstance(obj, int):
        return f"i{obj}e".encode("ascii")
    if isinstance(obj, bytes):
        return f"{len(obj)}:".encode("ascii") + obj
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        return f"{len(b)}:".encode("ascii") + b
    if isinstance(obj, list):
        return b"l" + b"".join(bencode(x) for x in obj) + b"e"
    if isinstance(obj, dict):
        items = sorted((k.encode("utf-8") if isinstance(k, str) else k, v) for k, v in obj.items())
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(f"Unsupported bencode type: {type(obj)}")


def _bdecode_at(buf: bytes, i: int) -> tuple[Any, int]:
    c = buf[i : i + 1]
    if c == b"i":
        end = buf.index(b"e", i + 1)
        return int(buf[i + 1 : end]), end + 1
    if c == b"l":
        i += 1
        out = []
        while buf[i : i + 1] != b"e":
            v, i = _bdecode_at(buf, i)
            out.append(v)
        return out, i + 1
    if c == b"d":
        i += 1
        out_d = {}
        while buf[i : i + 1] != b"e":
            k, i = _bdecode_at(buf, i)
            v, i = _bdecode_at(buf, i)
            out_d[k] = v
        return out_d, i + 1
    colon = buf.index(b":", i)
    length = int(buf[i:colon])
    start = colon + 1
    return buf[start : start + length], start + length


def bdecode(buf: bytes) -> Any:
    val, _ = _bdecode_at(buf, 0)
    return val


def parse_compact_nodes(raw: bytes) -> list[tuple[bytes, tuple[str, int]]]:
    nodes = []
    for i in range(0, len(raw) - (len(raw) % 26), 26):
        nid = raw[i : i + 20]
        ip = socket.inet_ntoa(raw[i + 20 : i + 24])
        port = struct.unpack("!H", raw[i + 24 : i + 26])[0]
        if port > 0:
            nodes.append((nid, (ip, port)))
    return nodes


def parse_compact_peers(values: list[bytes]) -> list[tuple[str, int]]:
    peers = []
    for v in values:
        if isinstance(v, bytes) and len(v) == 6:
            ip = socket.inet_ntoa(v[:4])
            port = struct.unpack("!H", v[4:6])[0]
            if port > 0:
                peers.append((ip, port))
    return peers


def xor_dist(a: bytes, b: bytes) -> int:
    return int.from_bytes(a, "big") ^ int.from_bytes(b, "big")


class ReadOnlyDht:
    """Lightweight read-only BEP 5 / BEP 43 DHT client for parallel get_peers lookups."""

    def __init__(self, cache_path: Path) -> None:
        self.node_id = os.urandom(20)
        self.cache_path = cache_path
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.bind(("0.0.0.0", 0))
        self.good_nodes: dict[tuple[str, int], bytes] = {}  # (ip, port) -> node_id
        self._tx = 0

    def close(self) -> None:
        self.sock.close()

    def _next_tx(self) -> bytes:
        self._tx = (self._tx + 1) & 0xFFFF
        return struct.pack("!H", self._tx)

    def _send(self, addr: tuple[str, int], msg: dict[bytes, Any]) -> None:
        try:
            self.sock.sendto(bencode(msg), addr)
        except OSError:
            pass

    def _load_cached_nodes(self) -> list[tuple[str, int]]:
        if not self.cache_path.exists():
            return []
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return [(n[0], int(n[1])) for n in data if len(n) == 2]
        except Exception:
            return []

    def _save_cached_nodes(self) -> None:
        if not self.good_nodes:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        sample = [[ip, port] for (ip, port) in list(self.good_nodes.keys())[:250]]
        self.cache_path.write_text(json.dumps(sample), encoding="utf-8")

    def bootstrap(self, timeout: float = 4.0) -> int:
        seeds: list[tuple[str, int]] = self._load_cached_nodes()[:80]
        for host, port in BOOTSTRAP_NODES:
            try:
                ip = socket.gethostbyname(host)
                seeds.append((ip, port))
            except OSError:
                pass

        for addr in seeds:
            tx = self._next_tx()
            self._send(
                addr,
                {
                    b"t": tx,
                    b"y": b"q",
                    b"q": b"find_node",
                    b"ro": 1,
                    b"a": {b"id": self.node_id, b"target": os.urandom(20)},
                },
            )

        deadline = time.monotonic() + timeout
        queried = set(seeds)
        while time.monotonic() < deadline and len(self.good_nodes) < 120:
            r, _, _ = select.select([self.sock], [], [], 0.15)
            if not r:
                continue
            while True:
                try:
                    data, addr = self.sock.recvfrom(4096)
                except BlockingIOError:
                    break
                except OSError:
                    break
                try:
                    msg = bdecode(data)
                except Exception:
                    continue
                if not isinstance(msg, dict) or msg.get(b"y") != b"r":
                    continue
                resp = msg.get(b"r")
                if not isinstance(resp, dict):
                    continue
                nid = resp.get(b"id")
                if isinstance(nid, bytes) and len(nid) == 20:
                    self.good_nodes[addr] = nid
                nodes_raw = resp.get(b"nodes")
                if isinstance(nodes_raw, bytes):
                    for cnid, caddr in parse_compact_nodes(nodes_raw):
                        if caddr not in queried and len(queried) < 160:
                            queried.add(caddr)
                            self._send(
                                caddr,
                                {
                                    b"t": self._next_tx(),
                                    b"y": b"q",
                                    b"q": b"find_node",
                                    b"ro": 1,
                                    b"a": {b"id": self.node_id, b"target": os.urandom(20)},
                                },
                            )
        self._save_cached_nodes()
        return len(self.good_nodes)

    def lookup_topics(self, topics: dict[str, bytes], rounds: int = 2, round_timeout: float = 1.6) -> dict[str, set[tuple[str, int]]]:
        """Query get_peers for many info-hashes in parallel."""
        results: dict[str, set[tuple[str, int]]] = {k: set() for k in topics}
        if not self.good_nodes:
            return results

        all_nodes = [(nid, addr) for addr, nid in self.good_nodes.items()]
        # Per-topic candidate tracking
        queried: dict[str, set[tuple[str, int]]] = {k: set() for k in topics}
        candidates: dict[str, dict[tuple[str, int], bytes]] = {}
        for key, ih in topics.items():
            closest = sorted(all_nodes, key=lambda x: xor_dist(x[0], ih))[:12]
            candidates[key] = {addr: nid for nid, addr in closest}

        tx_map: dict[bytes, str] = {}
        for rnd in range(rounds):
            tx_map.clear()
            for key, ih in topics.items():
                # Pick up to 8 closest unqueried nodes for this topic
                unqueried = [
                    (nid, addr) for addr, nid in candidates[key].items() if addr not in queried[key]
                ]
                unqueried.sort(key=lambda x: xor_dist(x[0], ih))
                for _nid, addr in unqueried[:8]:
                    queried[key].add(addr)
                    tx = self._next_tx()
                    tx_map[tx] = key
                    self._send(
                        addr,
                        {
                            b"t": tx,
                            b"y": b"q",
                            b"q": b"get_peers",
                            b"ro": 1,
                            b"a": {b"id": self.node_id, b"info_hash": ih},
                        },
                    )

            deadline = time.monotonic() + round_timeout
            while time.monotonic() < deadline:
                r, _, _ = select.select([self.sock], [], [], 0.1)
                if not r:
                    continue
                while True:
                    try:
                        data, addr = self.sock.recvfrom(4096)
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                    try:
                        msg = bdecode(data)
                    except Exception:
                        continue
                    if not isinstance(msg, dict) or msg.get(b"y") != b"r":
                        continue
                    tx = msg.get(b"t")
                    key = tx_map.get(tx) if isinstance(tx, bytes) else None
                    if not key:
                        continue
                    resp = msg.get(b"r")
                    if not isinstance(resp, dict):
                        continue
                    nid = resp.get(b"id")
                    if isinstance(nid, bytes) and len(nid) == 20:
                        self.good_nodes[addr] = nid
                    vals = resp.get(b"values")
                    if isinstance(vals, list):
                        for peer in parse_compact_peers(vals):
                            results[key].add(peer)
                    nodes_raw = resp.get(b"nodes")
                    if isinstance(nodes_raw, bytes):
                        for cnid, caddr in parse_compact_nodes(nodes_raw):
                            if caddr not in candidates[key] and len(candidates[key]) < 40:
                                candidates[key][caddr] = cnid
        return results


def publish_gist(gist_id: str, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, separators=(",", ":"))
    subprocess.run(
        ["gh", "gist", "edit", gist_id, "-f", "live.json", "-"],
        input=body,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=Path, default=DEFAULT_GAMES)
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--max-games", type=int, default=350, help="Top games with exe_stems to probe")
    ap.add_argument("--gist-id", type=str, default=DEFAULT_GIST_ID)
    ap.add_argument("--dry-run", action="store_true", help="Print results without updating Gist")
    args = ap.parse_args()

    catalog = json.loads(args.games.read_text(encoding="utf-8"))
    games = [
        g
        for g in catalog.get("games") or []
        if g.get("status") in ("verified", "tweaks", "likely") and g.get("exe_stems")
    ][: args.max_games]

    now = time.time()
    hour_slot = int(now) // 3600
    check_prev = (int(now) % 3600) < 900  # first 15 min of the hour, matching PeerParty's DHT rule

    # Map topic keys -> (appid, stem)
    topics: dict[str, bytes] = {}
    key_to_appid: dict[str, int] = {}
    for g in games:
        appid = int(g["appid"])
        for stem in g["exe_stems"][:2]:
            gkey = f"exe:{stem}"
            tk = f"{appid}:{stem}:cur"
            topics[tk] = peerparty_public_topic(gkey, hour_slot)
            key_to_appid[tk] = appid
            if check_prev:
                tkp = f"{appid}:{stem}:prev"
                topics[tkp] = peerparty_public_topic(gkey, hour_slot - 1)
                key_to_appid[tkp] = appid

    dht = ReadOnlyDht(args.cache)
    try:
        n_nodes = dht.bootstrap(timeout=4.0)
        print(f"Bootstrapped {n_nodes} DHT nodes; probing {len(topics)} topics across {len(games)} games...")
        # Query in chunks of 60 topics to avoid UDP socket buffer drops
        peers_by_appid: dict[int, set[tuple[str, int]]] = {}
        items = list(topics.items())
        for i in range(0, len(items), 60):
            chunk = dict(items[i : i + 60])
            res = dht.lookup_topics(chunk, rounds=2, round_timeout=1.5)
            for tk, peers in res.items():
                if peers:
                    appid = key_to_appid[tk]
                    peers_by_appid.setdefault(appid, set()).update(peers)
        dht._save_cached_nodes()
    finally:
        dht.close()

    active_games = {str(appid): len(peers) for appid, peers in sorted(peers_by_appid.items()) if peers}
    payload = {
        "updated_at": dt.datetime.now(tz=dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "hour_slot": hour_slot,
        "games_checked": len(games),
        "total_peers": sum(active_games.values()),
        "games": active_games,
    }
    print(f"Live result: {payload['total_peers']} peers across {len(active_games)} active games (checked {len(games)})")

    if args.dry_run:
        print(json.dumps(payload, indent=2))
    elif args.gist_id:
        publish_gist(args.gist_id, payload)
        print(f"Published live.json to Gist {args.gist_id}")


if __name__ == "__main__":
    main()
