"""Belt ratings: "abundant" scores between high and rich."""
from rsweb import prospects as pr


def test_abundant_scores():
    def belt(level):
        return {"asteroid_belt": {"belts": [{"designation": "X-BELT-1", "density": "dense",
                                             "resources": {"rares": level, "carbon": "low"}}]}}
    hi = pr.score("X", belt("high"), {}, [], 10, True)
    ab = pr.score("X", belt("abundant"), {}, [], 10, True)
    rich = pr.score("X", belt("rich"), {}, [], 10, True)
    assert hi["parts"]["richness"] < ab["parts"]["richness"] < rich["parts"]["richness"]
    assert "rares" in ab["best"]
