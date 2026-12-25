import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "app" / "static"


def test_mobile_triage_grid_and_no_unguarded_wide_inline_dimensions():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    # Triage 3.0 mobile stack must use minmax(0, 1fr) so long query previews never blow out viewport width
    assert "grid-template-columns: minmax(0, 1fr);" in html
    assert "/static/style.css?v=25.0" in html
    assert "/static/app.js?v=63.0" in html
    assert "mobile-only-triage-copy-bar" in html
    assert "pageTriageAutopilotBanner" in html
    assert "pageTriageCompanionFilters" in html
    assert "triageExamFocusGroup" in html
    assert "tab-semester-page" in html
    assert "forceReloadAppNow()" in html

    # No unguarded inline minmax(3xx/4xx, 1fr) or min-width >= 200px that overflow 375px phones
    bad_html = re.findall(r"minmax\([3-9]\d\dpx|min-width:\s*[2-9]\d\dpx", html)
    assert not bad_html, f"Found unguarded wide inline styles in index.html: {bad_html}"


def test_mobile_css_safe_areas_and_triage_rules():
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

    assert css.count("{") == css.count("}"), "Unbalanced braces in style.css"
    assert "overflow-x: clip !important;" in css
    assert "position: fixed !important;" in css
    assert "env(safe-area-inset-top" in css
    assert "env(safe-area-inset-bottom" in css
    assert ".mobile-only-triage-copy-bar" in css
    assert ".triage-checklist-row" in css
    assert ".triage-action-buttons" in css
    assert ".forecast-bars-track" in css
    assert ".app-page-container" in css
    assert ".rhythm-card-top-row" in css
    assert ".roadmap-day-row" in css


def test_mobile_triage_deck_helper_and_reliable_clipboard():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    required_ids = [
        "triageDeckHelperModal",
        "triageHelperQueryTextarea",
        "btnModalCopyTriageQuery",
        "triageHelperLimitVal",
        "triageHelperSubdeckVal",
        "triageHelperModalChunks",
    ]
    assert 'id="btnOpenTriageDeckHelper"' in html
    assert 'onclick="openTriageDeckHelperModal()"' in html
    for elem_id in required_ids:
        assert f'id="{elem_id}"' in html, f"Missing HTML id={elem_id}"
        assert elem_id in js, f"Missing JS reference to {elem_id}"

    required_fns = [
        "copyTextToClipboardReliable",
        "execCommandCopyFallback",
        "openTriageDeckHelperModal",
        "closeTriageDeckHelperModal",
        "copyTriageModalQuery",
        "selectAllTriageModalQuery",
        "copyPageTriageQuery",
        "copyPageTriageQueryChunk",
        "copyAnkiQuery",
        "copyDeckQueryToClipboard",
        "setTriageExamFocus",
        "copyCompanionTriageFilter",
        "openCompanionFilterInModal",
        "loadSemesterProfileUI",
        "saveSemesterProfileFromPage",
    ]
    for fn in required_fns:
        assert f"function {fn}(" in js, f"Missing JS function {fn}"

    # Ensure unguarded wide minmax in JS templates was replaced with min(..., 100%)
    assert "minmax(360px, 1fr)" not in js
    assert "minmax(280px, 1fr)" not in js
    assert "minmax(min(360px, 100%), 1fr)" in js
    assert "minmax(min(280px, 100%), 1fr)" in js
    assert "function forceReloadAppNow()" in js
    assert "pageshow" in js


def test_login_page_and_static_assets_served():
    client = TestClient(app)

    r_login = client.get("/login")
    assert r_login.status_code == 200
    assert "viewport-fit=cover" in r_login.text

    r_css = client.get("/static/style.css")
    assert r_css.status_code == 200
    assert ".triage-checklist-row" in r_css.text

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "copyTextToClipboardReliable" in r_js.text
