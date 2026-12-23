"""Terraforming (docs: /docs/api/locations/terraforming …): what the monitors report, the devices that change a world, and
the rocks you can drop on it. Pure helpers; the page is web_terraform.py.

A terraform monitor at a body emits `terraform.status` every tick: {body, attributes: {attr: {value, delta}},
projections: {attr: {"+6", "+12", "+24"}}, effects: {cascade, devices, equilibrium}, asteroids, anomaly, warnings}.
Devices take `configuration.settings` {strength 0–1, direction} through PATCH /devices/{code}. A vector charge at a
Kuiper object (found with detect_object) launches it at a planet or moon: {"command": "detonate", target, destination}.
"""
from __future__ import annotations

import json
from typing import Any

ATTRS = ["temperature", "pressure", "oxygen", "toxicity", "hydrosphere", "tectonic", "biosphere"]
UNITS = {"temperature": "K", "pressure": "atm", "oxygen": "%", "hydrosphere": "%"}
DEVICES = ["terraform_monitor", "orbital_mirror", "thermal_lance", "orbital_shade", "cryo_disperser", "atmo_processor",
           "gas_separator", "filtration_array", "aquifer_tap", "harmonic_dampener", "bio_seeder", "atmospheric_regulator"]
ROCK_TOOLS = ["vector_charge", "propulsor", "trajectory_deflector", "sensor_array"]
# which settings a device takes (docs: configuration; dropping rocks)
DIRECTIONS = {"atmo_processor": ["increase", "decrease"], "gas_separator": ["increase", "decrease"],
              "aquifer_tap": ["increase", "decrease"], "propulsor": ["diversion", "increase", "decrease"],
              "trajectory_deflector": ["steepen", "shallow"]}
EFFECTS = {   # docs' quick reference (per tick at full strength)
    "terraform_monitor": "tracking only (5 running at most per account)", "orbital_mirror": "temp +0.15",
    "thermal_lance": "temp +0.4; tectonic +0.1, pressure +0.02", "orbital_shade": "temp −0.15",
    "cryo_disperser": "temp −0.4; pressure +0.05", "atmo_processor": "pressure +0.08; temp +0.03 (reversible)",
    "gas_separator": "oxygen +0.5; toxicity −0.1 (reversible)", "filtration_array": "toxicity −0.8; oxygen +0.05, pressure −0.01",
    "aquifer_tap": "hydrosphere +0.6; pressure +0.02 (reversible)",
    "harmonic_dampener": "tectonic −0.5; pressure −0.02 (v4.2.0, harmonic blueprint)", "bio_seeder": "biosphere +0.3; oxygen +0.1",
    "atmospheric_regulator": "stabilization", "vector_charge": "launches a Kuiper object (single use)",
    "propulsor": "diversion / speed (increase, decrease) of a rock", "trajectory_deflector": "approach angle (steepen, shallow)",
    "sensor_array": "detect_object: finds Kuiper objects (24 h)"}
MONITOR_CAP = 5
# habitable ranges (docs' order of work): (low, high), None = open
TARGETS = {"temperature": (200, 350), "pressure": (0.3, 10), "oxygen": (10, 35), "toxicity": (None, 20),
           "hydrosphere": (10, None)}


SPECIES_KV = "species"   # {"at", "species": [...]}: GET /species, whose `environment` gives each species' ranges


def species_targets(sp: dict | None) -> dict[str, tuple]:
    """A species' habitable ranges ({attr: (lo, hi)}) from GET /species `environment` (live 2026-10-17: Humans
    temperature 270–300, pressure 0.8–1.2, oxygen 18–25, toxicity 0–5, hydrosphere 40–70, biosphere 30–70, tectonic
    5–30; gravity too, which no device changes, so it's left out)."""
    out = {}
    for a, r in ((sp or {}).get("environment") or {}).items():
        if a in ATTRS and isinstance(r, (list, tuple)) and len(r) == 2:
            out[a] = (r[0], r[1])
    return out


TICK_S = 30   # a terraform tick (live 2026-10-17: terraform.status every 30 s in the training)


def range_eta(attr: str, value: Any, delta: Any, targets: dict | None = None) -> dict | None:
    """Where an attribute is heading at its current delta: {"enter": ticks} until it's habitable, {"leave": ticks}
    until it drifts out, {"ok": True} when it stays in, {"away": True} when it moves away from the range (or stands
    still outside it); None without a range or a value."""
    lo, hi = (targets or TARGETS).get(attr, (None, None))
    try:
        v, dv = float(value), float(delta or 0)
    except (TypeError, ValueError):
        return None
    if lo is None and hi is None:
        return None
    if in_range(attr, v, targets):
        if (dv < 0 and lo is not None and lo <= 0) or (dv > 0 and hi is not None and hi >= 100 and attr != "temperature"):
            return {"ok": True}   # the range runs to the attribute's own floor (0) or ceiling (100): it can't leave that way
        if dv > 0 and hi is not None:
            return {"leave": int((hi - v) / dv) + 1}
        if dv < 0 and lo is not None:
            return {"leave": int((v - lo) / -dv) + 1}
        return {"ok": True}
    if lo is not None and v < lo:
        return {"enter": int((lo - v) / dv) + 1} if dv > 0 else {"away": True}
    return {"enter": int((v - hi) / -dv) + 1} if dv < 0 else {"away": True}


def out_of_range(status: dict, targets: dict | None = None) -> list[str] | None:
    """The habitable-range attributes a report has outside their range ([] = ready to lock in; None = no report)."""
    attrs = (status or {}).get("attributes") or {}
    if not attrs:
        return None
    return [a for a in ATTRS if a in (targets or TARGETS) and in_range(a, (attrs.get(a) or {}).get("value"), targets) is False]


# what each terraform device pushes (docs' quick reference): (attribute, +1 / -1, 0 = either way by its setting); main first
PUSHES = {"orbital_mirror": [("temperature", 1)], "thermal_lance": [("temperature", 1), ("tectonic", 1), ("pressure", 1)],
          "orbital_shade": [("temperature", -1)], "cryo_disperser": [("temperature", -1), ("pressure", 1)],
          "atmo_processor": [("pressure", 0), ("temperature", 1)], "gas_separator": [("oxygen", 0), ("toxicity", -1)],
          "filtration_array": [("toxicity", -1), ("oxygen", 1), ("pressure", -1)],
          "aquifer_tap": [("hydrosphere", 0), ("pressure", 1)], "harmonic_dampener": [("tectonic", -1), ("pressure", -1)],
          "bio_seeder": [("biosphere", 1), ("oxygen", 1)]}
CONTROL = ("terraform_monitor", "atmospheric_regulator")   # one switch each: shown together in one Control card


def needs(status: dict, targets: dict | None = None) -> dict[str, int]:
    """Which way each out-of-range attribute has to go: +1 (below its range) or -1 (above)."""
    out = {}
    for a in out_of_range(status, targets) or []:
        lo, _ = (targets or TARGETS).get(a, (None, None))
        v = value(status, a)
        out[a] = 1 if lo is not None and v is not None and v < lo else -1
    return out


# the console's fixed order, by what each kind primarily does (the habitable attributes in ATTRS order): it never moves
ORDER = ["orbital_mirror", "orbital_shade", "thermal_lance", "cryo_disperser", "atmo_processor", "gas_separator",
         "filtration_array", "aquifer_tap", "harmonic_dampener", "bio_seeder"]


def priority(device_type: str) -> tuple[int, int]:
    """Sort key for a world's device groups: the Control card first, then ORDER (temperature: gentle warm / cool, then
    strong; pressure; oxygen; toxicity; hydrosphere; biosphere), anything else last."""
    if device_type in CONTROL:
        return (0, 0)
    return (1, ORDER.index(device_type) if device_type in ORDER else 99)


def in_range(attr: str, value: Any, targets: dict | None = None) -> bool | None:
    """Whether a value is inside the habitable range (None: no range, or no value)."""
    lo, hi = (targets or TARGETS).get(attr, (None, None))
    if (lo is None and hi is None) or value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return (lo is None or v >= lo) and (hi is None or v <= hi)
# coupling rules (docs: disasters): (name, attribute, ">" or "<", threshold, effect, causal)
COUPLING = [("Greenhouse runaway", "pressure", ">", 10, "temp +1.0", True),
            ("Evaporation", "temperature", ">", 373, "hydro −1.5, pressure +0.05", False),
            ("Freezing", "temperature", "<", 200, "hydro −0.8, pressure −0.03", False),
            ("CO₂ condensation", "temperature", "<", 150, "pressure −0.1", False),
            ("Volcanic outgassing", "tectonic", ">", 60, "toxicity +1.5, temp +0.3", True),
            ("Geological violence", "tectonic", ">", 80, "biosphere −3.0", False),
            ("Toxic suppression", "toxicity", ">", 30, "biosphere −0.8", False),
            ("Hyperoxic fire", "oxygen", ">", 35, "biosphere −1.2", False),
            ("Ocean dampening", "hydrosphere", ">", 90, "pressure +0.03, tectonic −0.5", False),
            ("Biological scrubbing", "biosphere", ">", 50, "oxygen +0.5, toxicity −0.8 (good)", False)]
# per tick at full strength (EFFECTS in numbers): what a device adds to each attribute it touches; a report's
# effects.devices says which way each one went (a reversible device, or a temperature side effect that flips with it)
RATES = {"orbital_mirror": {"temperature": 0.15}, "thermal_lance": {"temperature": 0.4, "tectonic": 0.1, "pressure": 0.02},
         "orbital_shade": {"temperature": 0.15}, "cryo_disperser": {"temperature": 0.4, "pressure": 0.05},
         "atmo_processor": {"pressure": 0.08, "temperature": 0.03}, "gas_separator": {"oxygen": 0.5, "toxicity": 0.1},
         "filtration_array": {"toxicity": 0.8, "oxygen": 0.05, "pressure": 0.01},
         "aquifer_tap": {"hydrosphere": 0.6, "pressure": 0.02},
         "harmonic_dampener": {"tectonic": 0.5, "pressure": 0.02}, "bio_seeder": {"biosphere": 0.3, "oxygen": 0.1}}
# what an active coupling rule adds per tick (COUPLING's effect text in numbers), for the cascade a report lists
CASCADE = {"Greenhouse runaway": {"temperature": 1.0}, "Evaporation": {"hydrosphere": -1.5, "pressure": 0.05},
           "Freezing": {"hydrosphere": -0.8, "pressure": -0.03}, "CO₂ condensation": {"pressure": -0.1},
           "Volcanic outgassing": {"toxicity": 1.5, "temperature": 0.3}, "Geological violence": {"biosphere": -3.0},
           "Toxic suppression": {"biosphere": -0.8}, "Hyperoxic fire": {"biosphere": -1.2},
           "Ocean dampening": {"pressure": 0.03, "tectonic": -0.5}, "Biological scrubbing": {"oxygen": 0.5, "toxicity": -0.8}}
FLOORED = {"pressure": (0.0, None), "oxygen": (0.0, 100.0), "toxicity": (0.0, 100.0), "hydrosphere": (0.0, 100.0),
           "biosphere": (0.0, 100.0), "tectonic": (0.0, 100.0)}


def pull(st: dict, devices: list[dict] | None = None) -> dict[str, float]:
    """The planet's own pull per tick on each attribute the report lists under effects.equilibrium (the game gives only a
    direction and a word; Joe 2026-11-16: "add a number"): the attribute's delta minus what the devices add (RATES at
    their strength setting, in the direction the report gives) minus the active couplings' cascade. An estimate: an
    attribute pinned at its floor or ceiling, or held by the atmospheric regulator, gives none."""
    attrs = (st or {}).get("attributes") or {}
    eff = (st or {}).get("effects") or {}
    by = {d.get("device_code"): d for d in devices or []}
    out: dict[str, float] = {}
    rules = {c["rule"] for c in coupling(st) if c["active"]}
    for e in eff.get("equilibrium") or []:
        a = e.get("attribute")
        x = attrs.get(a) if isinstance(attrs.get(a), dict) else None
        if not x or x.get("delta") is None or x.get("value") is None:
            continue
        v, dv = float(x["value"]), float(x["delta"])
        lo, hi = FLOORED.get(a, (None, None))
        if (lo is not None and v <= lo + 1e-6) or (hi is not None and v >= hi - 1e-6):
            continue
        dev = 0.0
        for code, info in (eff.get("devices") or {}).items():
            t = (info or {}).get("device_type") or (by.get(code) or {}).get("device_type")
            if t == "atmospheric_regulator":
                dev = None
                break
            for fx in (info or {}).get("effects") or []:
                if fx.get("attribute") == a and a in RATES.get(t, {}):
                    try:
                        k = float(settings_of(by.get(code) or {}).get("strength") or 1.0)
                    except (TypeError, ValueError):
                        k = 1.0
                    dev += RATES[t][a] * k * (1 if fx.get("direction") == "increase" else -1)
        if dev is None:
            continue
        cas = sum(CASCADE.get(r, {}).get(a, 0.0) for r in rules)
        out[a] = round(dv - dev - cas, 3)
    return out


def pull_avg(reports: list[dict], devices: list[dict] | None = None, n: int = 10) -> dict[str, float]:
    """pull() averaged over the newest `n` reports (newest first), each attribute over the reports that give it."""
    acc: dict[str, list[float]] = {}
    for st in reports[:n]:
        for a, x in pull(st, devices).items():
            acc.setdefault(a, []).append(x)
    return {a: round(sum(xs) / len(xs), 3) for a, xs in acc.items()}


# bio seeders only work when all hold (docs: strategy, step 5)
BIO_PRE = [("temperature", 200, 350), ("pressure", 0.3, None), ("oxygen", 10, None), ("toxicity", None, 20),
           ("hydrosphere", 10, None)]


def kind(d: dict) -> str | None:
    t = d.get("device_type") or ""
    return t if t in DEVICES or t in ROCK_TOOLS else None


def value(st: dict, attr: str) -> float | None:
    a = (st.get("attributes") or {}).get(attr)
    try:
        return float(a.get("value") if isinstance(a, dict) else a)
    except (TypeError, ValueError):
        return None


def coupling(st: dict, near: float = 0.1) -> list[dict]:
    """Each coupling rule: active (threshold crossed) or near (within `near` of it, heading that way)."""
    out = []
    for name, attr, op, thr, eff, causal in COUPLING:
        v = value(st, attr)
        if v is None:
            continue
        a = (st.get("attributes") or {}).get(attr) or {}
        delta = a.get("delta") if isinstance(a, dict) else None
        on = v > thr if op == ">" else v < thr
        gap = abs(v - thr) / (abs(thr) or 1)
        toward = delta is None or (delta > 0 if op == ">" else delta < 0)
        if on or (gap <= near and toward):
            out.append({"rule": name, "attr": attr, "op": op, "threshold": thr, "effect": eff, "causal": causal,
                        "active": on, "value": v})
    return out


def bio_ready(st: dict) -> list[dict]:
    """Bio seeder preconditions, each met or not."""
    out = []
    for attr, lo, hi in BIO_PRE:
        v = value(st, attr)
        ok = v is not None and (lo is None or v > lo) and (hi is None or v < hi)
        want = f"{lo}–{hi}" if lo is not None and hi is not None else f"> {lo}" if lo is not None else f"< {hi}"
        out.append({"attr": attr, "value": v, "want": want, "ok": ok})
    return out


def latest_by_body(rows: list[dict]) -> dict[str, dict]:
    """{body: latest terraform.status payload (+ at)} from event rows (newest first)."""
    out: dict[str, dict] = {}
    for r in rows:
        try:
            p = json.loads(r["payload"] or "{}") or {}
        except ValueError:
            continue
        body = p.get("body") or r.get("location")
        if body and body not in out:
            out[body] = {**p, "at": r.get("created_at")}
    return out


def settings_of(d: dict) -> dict:
    """A device's strength and direction: the device list reports them as `settings` (live 2026-10-17), older answers
    under configuration.settings."""
    s = d.get("settings") if isinstance(d.get("settings"), dict) else None
    if s is None:
        s = ((d.get("configuration") or {}).get("settings") or {}) if isinstance(d.get("configuration"), dict) else {}
    return {"strength": s.get("strength", 1.0), "direction": s.get("direction")}


ON = ("terraforming", "regulating", "monitoring", "active", "running")


def is_on(d: dict) -> bool:
    """Switched on: live statuses terraforming (devices), regulating (the regulator), monitoring (the monitor)."""
    return str(d.get("status") or "").lower().startswith(ON)


HISTORY = 120   # status reports kept for each world's graphs (an hour at 30 s ticks)


def history(rows: list[dict]) -> dict[str, list[float]]:
    """{attr: [values, oldest first]} from terraform.status rows (oldest first)."""
    out: dict[str, list[float]] = {a: [] for a in ATTRS}
    for r in rows:
        try:
            attrs = (json.loads(r["payload"] or "{}") or {}).get("attributes") or {}
        except ValueError:
            continue
        for a in ATTRS:
            v = (attrs.get(a) or {}).get("value")
            if isinstance(v, (int, float)):
                out[a].append(float(v))
    return out


def spark(values: list[float], rng: tuple | None, w: int = 180, h: int = 38) -> dict | None:
    """An SVG sparkline: {"w", "h", "pts", "band": (y_top, y_bottom) of the target range, "x", "y" of the last point}."""
    if not values:
        return None
    lo_r, hi_r = rng or (None, None)
    vals = list(values) + [x for x in (lo_r, hi_r) if x is not None]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1.0
    lo, hi = lo - pad, hi + pad

    def y(v: float) -> float:
        return round(h - (v - lo) / (hi - lo) * h, 1)
    n = len(values)
    pts = [(round(i * (w - 4) / max(1, n - 1) + 2, 1), y(v)) for i, v in enumerate(values)]
    band = None
    if rng and (lo_r is not None or hi_r is not None):
        band = (y(hi_r if hi_r is not None else hi), y(lo_r if lo_r is not None else lo))
    return {"w": w, "h": h, "pts": " ".join(f"{a},{b}" for a, b in pts), "band": band, "x": pts[-1][0], "y": pts[-1][1]}


def clamp_strength(v: Any) -> float | None:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return None
