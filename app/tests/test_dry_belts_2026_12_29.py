"""2.10.3 (Joe 2026-12-29: re-evaluate what makes a belt dry): twelve fleets left healthy belts as "dry" in two days
(Delta Miner 2 AELTHERAL → ALKALAROPS → AELTHERAL). Rigs clear a site in 10-40 min while every search takes a flat
133.3 min, so search ÷ site life was always past 2.5 and every belt read 'consider moving'."""
from rsweb import pathing as pa
from rsweb import viability as via


def _aeltheral(searches: list[float]) -> dict:
    sites = {f"AELTHERAL-BELT-1-SITE-{i}": {"index": i, "first": "2026-12-29T10:24:41+00:00",
                                             "closed": "2026-12-29T10:46:26+00:00"} for i in range(86, 91)}
    return {"belts": {"AELTHERAL-BELT-1": {"searches": [{"minutes": m} for m in searches], "sites": sites,
                                           "miners": 4, "mining": 0, "survey": 5}}}


def test_flat_searches_with_fast_rigs_are_not_dry():
    rows = via.report(_aeltheral([133.3] * 20))
    r = rows[0]
    assert r["ratio"] > via.MOVE and r["slow"] == 1.0 and r["verdict"] == "ok"
    assert pa.dry("AELTHERAL", [], rows, {}, set(), ["AELTHERAL-BELT-1"]) is None


def test_slowed_searches_are_dry():
    st = _aeltheral([133.3] * 3 + [300.0] * 4)
    st["belts"]["AELTHERAL-BELT-1"]["base_min"] = 133.3
    rows = via.report(st)
    assert rows[0]["verdict"] == "consider moving" and rows[0]["slow"] == 2.25
    assert "slowed down" in pa.dry("AELTHERAL", [], rows, {}, set(), ["AELTHERAL-BELT-1"])
    st["belts"]["AELTHERAL-BELT-1"]["searches"] = [{"minutes": 200.0}] * 4
    assert via.report(st)[0]["verdict"] == "watch"


def test_observe_counts_rigs_and_keeps_the_first_searches_as_baseline():
    st: dict = {}
    rigs = [{"device_code": f"R{i}", "device_type": "mining_rig", "location": "AELTHERAL-BELT-1", "status": "idle"} for i in range(4)]
    def search(i, start, end):
        return {"device_code": f"BS{i}", "device_type": "belt_surveyor", "location": "AELTHERAL-BELT-1", "status": "searching",
                "scan": {"target": "AELTHERAL-BELT-1", "started_at": start, "completes_at": end}}
    via.observe(st, rigs + [search(0, "2026-12-29T10:00:00+00:00", "2026-12-29T12:13:20+00:00")], {}, "2026-12-29T10:01:00+00:00")
    rec = st["belts"]["AELTHERAL-BELT-1"]
    assert rec["miners"] == 4 and rec["base_min"] == 133.3 and rec["base_n"] == 1
    for i in range(1, 4):   # only the first three set the baseline; later slow ones don't lower it
        via.observe(st, [search(i, f"2026-12-29T1{i}:00:00+00:00", f"2026-12-29T1{i + 4}:00:00+00:00")], {}, "2026-12-29T15:00:00+00:00")
    assert rec["base_n"] == 3 and rec["base_min"] == 133.3
    via.observe(st, [search(9, "2026-12-29T20:00:00+00:00", "2026-12-29T20:10:00+00:00")], {}, "2026-12-29T20:01:00+00:00")
    assert rec["base_min"] == 133.3


def test_old_fast_history_is_judged_against_todays_typical_search():
    """A belt last searched when searches took 67 min (Oct) isn't 'slowed' by today's 133 min everywhere."""
    from datetime import datetime, timezone
    now = datetime(2026, 12, 29, 14, tzinfo=timezone.utc)
    old = {"searches": [{"start": "2026-10-23T10:00:00+00:00", "minutes": 66.7}] * 3
                       + [{"start": "2026-12-29T10:00:00+00:00", "minutes": 133.3}] * 4, "miners": 4}
    fresh = {"searches": [{"start": "2026-12-29T09:00:00+00:00", "minutes": 133.3}] * 4, "miners": 4}
    rows = via.report({"belts": {"OLD-BELT-1": old, "NEW-BELT-1": fresh}}, now=now)
    assert {r["belt"]: r["verdict"] for r in rows} == {"OLD-BELT-1": "ok", "NEW-BELT-1": "ok"}
    # alone (nothing typical to compare with), its own history says it slowed
    assert via.report({"belts": {"OLD-BELT-1": {**old, "searches": old["searches"][:3] + [
        {"start": "2026-10-24T10:00:00+00:00", "minutes": 133.3}] * 4}}}, now=now)[0]["verdict"] == "consider moving"
