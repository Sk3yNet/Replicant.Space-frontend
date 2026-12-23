from test_ops import H, HX, client  # noqa: F401  (fixture)


def test_bookmarks_add_rename_move_remove(client):
    assert client.get("/api/bookmarks.json", headers=H).json()["items"] == []
    assert client.post("/api/bookmarks", json={"add": {"kind": "system", "ref": "sol"}}, headers=H).status_code == 403
    post = lambda body: client.post("/api/bookmarks", json=body, headers=HX).json()
    r = post({"add": {"kind": "system", "ref": "sol", "label": "SOL (home)"}})
    assert r["items"][0]["ref"] == "SOL" and r["items"][0]["label"] == "SOL (home)" and r["msg"] == "added"
    assert post({"add": {"kind": "system", "ref": "SOL"}})["msg"] == "already bookmarked"
    for bad in ({"kind": "system", "ref": "<script>"}, {"kind": "page", "ref": "https://evil.example/"},
                {"kind": "page", "ref": "//evil.example"}, {"kind": "page", "ref": "/api/map.json"},
                {"kind": "page", "ref": "/map"}, {"kind": "other", "ref": "/fleets"}):
        assert post({"add": bad})["msg"] == "nothing to add"
    post({"add": {"kind": "page", "ref": "/fleets?role=mining#top", "label": "  Fleets  "}})
    r = post({"add": {"kind": "system", "ref": "FALQUORYX"}})
    assert [(b["kind"], b["ref"], b["label"]) for b in r["items"]] == [
        ("system", "SOL", "SOL (home)"), ("page", "/fleets?role=mining", "Fleets"), ("system", "FALQUORYX", "FALQUORYX")]
    r = post({"move": {"kind": "system", "ref": "FALQUORYX"}, "by": -1})     # moves past the other system, not the page
    assert [b["ref"] for b in r["items"] if b["kind"] == "system"] == ["FALQUORYX", "SOL"]
    assert post({"move": {"kind": "system", "ref": "FALQUORYX"}, "by": -1})["msg"] == "not moved"
    r = post({"rename": {"kind": "page", "ref": "/fleets?role=mining", "label": "Miners"}})
    assert [b["label"] for b in r["items"] if b["kind"] == "page"] == ["Miners"]
    r = post({"remove": {"kind": "system", "ref": "sol"}})
    assert [b["ref"] for b in client.get("/api/bookmarks.json", headers=H).json()["items"]] == ["FALQUORYX", "/fleets?role=mining"]


def test_map_panel_and_page_stars(client):
    html = client.get("/map", headers=H).text
    assert 'id="map-bookmarks" data-bookmarks' in html and "<summary>bookmarks</summary>" in html
    assert "data-bm-page" in client.get("/fleets", headers=H).text      # the classic header's page bookmark
