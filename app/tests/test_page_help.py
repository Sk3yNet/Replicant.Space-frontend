from test_ops import H, client  # noqa: F401  (fixture)

from rsweb import pagehelp
from rsweb.web_core import NAV


def test_every_menu_page_has_an_explainer():
    keys = [k for _g, _h, subs in NAV for k, _u, _l in subs]
    assert [k for k in keys if k not in pagehelp.PAGES] == []
    for key, (_t, _w, _p, terms) in pagehelp.PAGES.items():
        assert [t for t in terms if t not in pagehelp.GLOSSARY] == [], key
    # pages that share a page key still get their own text
    assert pagehelp.page_help("/devices/ABCD1234", "fleet")["key"] == "device"
    assert pagehelp.page_help("/systems/SOL", "systems")["key"] == "system"
    assert pagehelp.page_help("/systems/prospects", "prospects")["key"] == "prospects"
    assert pagehelp.page_help("/fleet", "fleet")["key"] == "fleet"
    assert pagehelp.page_help("/nowhere", None) is None


def test_help_button_and_help_page(client):
    html = client.get("/fleets", headers=H).text
    assert 'class="page-help"' in html and "status against its loadout" in html and 'href="/help#fleets"' in html
    html = client.get("/help", headers=H).text
    assert 'id="glossary"' in html and 'id="logistics"' in html and 'class="page-help"' not in html
    assert 'href="/help"' in html          # the header's Help link
    win = client.get("/automations", headers={**H, "X-Window": "1"}).text     # a window of the command screen or desk
    assert win.lstrip().startswith("<main") and 'class="page-help"' in win


def test_tip_and_term_escape():
    assert 'data-tip="a &lt;b&gt; &amp; c"' in str(pagehelp.tip("a <b> & c"))
    assert "dotted" not in str(pagehelp.term("nonsense")) and 'data-tip=' in str(pagehelp.term("relay"))
