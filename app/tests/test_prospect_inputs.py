"""2.13.3: the page process works prospect inputs out once at a time and serves the last answer meanwhile."""
import asyncio

from rsweb import prospects as pr


class FakeDB:
    role = "web"

    def __init__(self):
        self.ver = 0

    async def kv_updated(self, key):
        return str(self.ver)

    async def systems_ver(self):
        return self.ver


def test_page_process_shares_one_refresh_and_serves_the_last_answer(monkeypatch):
    calls = []

    async def work(db, eng, devices, sig):
        calls.append(sig)
        await asyncio.sleep(0.05)
        out = {"n": len(calls)}
        pr._INPUTS[id(db)] = (0.0 if db.ver == 0 else 1e18, db, sig, out)
        return out

    monkeypatch.setattr(pr, "_work_inputs", work)

    async def run():
        db = FakeDB()
        a, b = await asyncio.gather(pr.rank_inputs(db, None, []), pr.rank_inputs(db, None, []))
        assert a == b == {"n": 1} and len(calls) == 1
        db.ver = 1   # something changed: the old answer at once, one refresh behind it
        assert await pr.rank_inputs(db, None, []) == {"n": 1}
        assert pr.inputs_pending(db) is False   # an answer is there, even while it refreshes
        await asyncio.sleep(0.1)
        assert len(calls) == 2 and await pr.rank_inputs(db, None, []) == {"n": 2}
        pr._INPUTS.pop(id(db), None)
    asyncio.run(run())
