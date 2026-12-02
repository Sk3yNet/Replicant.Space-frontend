"""Broken devices: the game answered "Device non-operational (capacity 20%). Requires repair." (idea 1, Joe 2026-12-02).

Live 2026-12-02: Miner_6's controller D3421F90 (20 %) failed the same trip back to AXOLOTOL-BELT-1 six times in three
hours, a new job every half hour, while its repair patrol waited in tier 7 behind 146 other requests. Now the job
runner remembers such a device here (kv `broken`), starts no automated job that commands it until its capacity rises
(a repair), raises one notice, and logistics sends a repair patrol to its system before other work (priority 0).
"""
from __future__ import annotations

import re
from datetime import datetime

from .upkeep import cap

KV = "broken"                # {code: {cap, since, at, type, err}}
RE = re.compile(r"non-operational|requires repair", re.I)
CAP_RE = re.compile(r"capacity\s+(\d+(?:\.\d+)?)", re.I)
REPAIRED_BY = 0.5            # capacity this far above the refusal's: repaired (it never rises on its own)


def is_broken_error(err: str | None) -> bool:
    return bool(RE.search(str(err or "")))


def learn(old: dict, code: str, err: str, device: dict | None, now: datetime) -> dict:
    """old plus `code`, with the capacity the refusal named (or the device list's)."""
    m = CAP_RE.search(str(err or ""))
    c = float(m.group(1)) if m else cap((device or {}).get("operational_capacity"))
    prev = old.get(code) or {}
    return {**old, code: {"cap": round(c if c is not None else 0.0, 1),
                          "since": prev.get("since") or now.isoformat(timespec="minutes"),
                          "at": str((device or {}).get("location") or prev.get("at") or ""),
                          "type": str((device or {}).get("device_type") or prev.get("type") or "")}}


def prune(old: dict, devices: list[dict]) -> dict:
    """Forget devices that are gone or repaired (capacity up by REPAIRED_BY); refresh where the rest are."""
    by = {d.get("device_code"): d for d in devices or []}
    out = {}
    for code, v in (old or {}).items():
        d = by.get(code)
        if d is None:
            continue
        c = cap(d.get("operational_capacity"))
        if c is not None and c > float(v.get("cap") or 0) + REPAIRED_BY:
            continue
        out[code] = {**v, "at": str(d.get("location") or v.get("at") or "")}
    return out


def notice(code: str, v: dict) -> str:
    what = f"{code} ({v['type'].replace('_', ' ')})" if v.get("type") else code
    return (f"{what} at {v.get('at') or '?'} is non-operational ({v.get('cap', 0):g} % capacity): the game refuses its "
            f"commands until it's repaired. No automated job commands it meanwhile; logistics sends a repair patrol to "
            f"its system first.")
