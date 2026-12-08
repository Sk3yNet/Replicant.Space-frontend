"""Compare the game's live OpenAPI spec with the repo copy (step 1 of a game update, CLAUDE.md):
`python3 -I tools/spec_diff.py [old.json] [new.json]`. With no new file it fetches the live spec
(https://api.replicant.space/swagger/openapi.json) and saves it beside the old one as openapi.live.json, so that
`mv openapi.live.json openapi.json` takes it once the diff is written up in API_REFERENCE.md.

Prints only what changed: endpoints and methods added or removed, schemas added or removed, and per schema the
properties, required fields and enum values added or removed (a reordered enum shows as "order only"). Then every
removed name that the app still mentions, with a grep hint, since removals are what break things."""
from __future__ import annotations

import json
import os
import subprocess
import sys

LIVE = "https://api.replicant.space/swagger/openapi.json"
METHODS = ("get", "post", "put", "patch", "delete")


def load(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def fetch(dest: str) -> dict:
    out = subprocess.run(["curl", "-sS", "-m", "60", LIVE], capture_output=True, text=True, check=True).stdout
    spec = json.loads(out)
    with open(dest, "w") as f:
        json.dump(spec, f, indent=2)
    return spec


def ops(spec: dict) -> set[str]:
    return {f"{m.upper()} {p}" for p, item in (spec.get("paths") or {}).items() for m in METHODS if m in (item or {})}


def schemas(spec: dict) -> dict:
    return (spec.get("components") or {}).get("schemas") or {}


def walk(s: dict, at: str = ""):
    """(path, schema) for a schema and its nested properties and items."""
    if not isinstance(s, dict):
        return
    yield at, s
    for k, v in (s.get("properties") or {}).items():
        yield from walk(v, f"{at}.{k}" if at else k)
    if isinstance(s.get("items"), dict):
        yield from walk(s["items"], f"{at}[]")


def schema_changes(name: str, a: dict, b: dict) -> list[str]:
    out = []
    old, new = dict(walk(a)), dict(walk(b))
    for p in sorted(set(new) - set(old)):
        out.append(f"  + {name}.{p}")
    for p in sorted(set(old) - set(new)):
        out.append(f"  - {name}.{p}")
    for p in sorted(set(old) & set(new)):
        x, y = old[p], new[p]
        if x.get("type") != y.get("type") and (x.get("type") or y.get("type")):
            out.append(f"  ~ {name}.{p} type {x.get('type')} -> {y.get('type')}")
        ra, rb = set(x.get("required") or []), set(y.get("required") or [])
        if ra != rb:
            out.append(f"  ~ {name}.{p} required +{sorted(rb - ra)} -{sorted(ra - rb)}")
        ea, eb = x.get("enum"), y.get("enum")
        if ea != eb and (ea or eb):
            sa, sb = set(map(str, ea or [])), set(map(str, eb or []))
            out.append(f"  ~ {name}.{p} enum " + ("order only" if sa == sb else f"+{sorted(sb - sa)} -{sorted(sa - sb)}"))
    return out


def app_mentions(word: str, root: str) -> int:
    r = subprocess.run(["grep", "-rlw", "--include=*.py", "--include=*.html", "--include=*.js", word, root],
                       capture_output=True, text=True)
    return len([x for x in r.stdout.splitlines() if x])


def main() -> None:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    old_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "openapi.json")
    a = load(old_path)
    b = load(sys.argv[2]) if len(sys.argv) > 2 else fetch(os.path.join(os.path.dirname(old_path), "openapi.live.json"))
    print(f"info.version {a.get('info', {}).get('version')} -> {b.get('info', {}).get('version')}")
    oa, ob = ops(a), ops(b)
    for o in sorted(ob - oa):
        print(f"+ {o}")
    for o in sorted(oa - ob):
        print(f"- {o}")
    sa, sb = schemas(a), schemas(b)
    for n in sorted(set(sb) - set(sa)):
        print(f"+ schema {n}")
    for n in sorted(set(sa) - set(sb)):
        print(f"- schema {n}")
    removed: set[str] = set()
    for n in sorted(set(sa) & set(sb)):
        lines = schema_changes(n, sa[n], sb[n])
        if lines:
            print(f"~ schema {n}")
            print("\n".join(lines))
        removed |= {p.rsplit(".", 1)[-1].rstrip("[]") for p in set(dict(walk(sa[n]))) - set(dict(walk(sb[n]))) if p}
        for p, x in walk(sa[n]):
            y = dict(walk(sb[n])).get(p)
            if y is not None and x.get("enum") and y.get("enum") is not None:
                removed |= set(map(str, x["enum"])) - set(map(str, y["enum"]))
    removed |= {o.split(" ", 1)[1] for o in oa - ob}
    app = os.path.join(here, "app", "rsweb")
    hits = [(w, app_mentions(w.strip("/").split("/")[-1] or w, app)) for w in sorted(removed) if w]
    hits = [(w, n) for w, n in hits if n]
    if hits:
        print("\nRemoved names the app still mentions (grep -rnw <name> app/rsweb):")
        for w, n in hits:
            print(f"  {w}: {n} file(s)")
    if not (ob ^ oa or set(sa) ^ set(sb) or any(schema_changes(n, sa[n], sb[n]) for n in set(sa) & set(sb))):
        print("no changes")


if __name__ == "__main__":
    main()
