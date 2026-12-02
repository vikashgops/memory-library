"""UI regression: drives the real rendered page with Playwright.

Skipped when playwright or its browser is not installed (it is an
optional dev dependency, not in requirements.txt). Spins up the real
FastAPI app on an ephemeral port with an isolated database and upload
dir, then exercises the import -> explicit acceptance -> main flow and
the natural-language chat.
"""

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed (optional)")

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    port = _free_port()
    env = dict(os.environ,
               MEMORY_DB=str(tmp_path / "ui.db"),
               MEMORY_UPLOADS=str(tmp_path / "uploads"))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.main:app",
         "--port", str(port)],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            urllib.request.urlopen(base + "/branches", timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    else:
        proc.kill()
        raise RuntimeError("demo server did not start")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


def test_import_review_flow_in_the_real_page(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(server + "/")
        page.wait_for_selector("#importform")

        # upload -> candidates are staged, nothing on main yet
        page.set_input_files("#importfile", str(FIXTURES / "sample.pdf"))
        page.click("#importform button")
        page.wait_for_selector("#importreview .candidate")
        candidates = page.query_selector_all("#importreview .candidate")
        assert len(candidates) == 3

        # review starts genuinely unaccepted: every box unchecked and the
        # confirm button disabled until an explicit selection
        boxes = page.query_selector_all(
            "#importreview .candidate input[type=checkbox]")
        assert all(not b.is_checked() for b in boxes)
        assert page.query_selector("#importreview button").is_disabled()

        # accept exactly one candidate and confirm: only it reaches main
        boxes[0].check()
        assert not page.query_selector("#importreview button").is_disabled()
        page.click("#importreview button")
        page.wait_for_function(
            "document.querySelector('#log .a:last-child')"
            "?.textContent.includes('Accepted')")
        assert "Accepted 1 fact(s) onto main" in page.text_content("#log")
        on_main = page.evaluate(
            "fetch('/facts').then(r => r.json())"
            ".then(fs => fs.length)")
        assert on_main == 1

        # re-uploading the same file proposes only the not-yet-accepted
        # pages; accepting them completes main
        page.set_input_files("#importfile", str(FIXTURES / "sample.pdf"))
        page.click("#importform button")
        page.wait_for_selector("#importreview .candidate")
        rest = page.query_selector_all(
            "#importreview .candidate input[type=checkbox]")
        assert len(rest) == 2
        for b in rest:
            b.check()
        page.click("#importreview button")
        page.wait_for_function(
            "document.querySelector('#log .a:last-child')"
            "?.textContent.includes('Accepted 2')")

        # an edited file under a NEW filename continues the document only
        # when the reviewer names the document explicitly
        page.fill("#importentity", "Payment Rollout Notes")
        page.set_input_files("#importfile", str(FIXTURES / "sample_v2.pdf"))
        page.click("#importform button")
        page.wait_for_selector("#importreview .candidate")
        # the identity choice is visible in the page, not hidden
        note = page.text_content("#importreview .identitynote")
        assert "continuing" in note and "Payment Rollout Notes" in note
        assert len(page.query_selector_all(
            "#importreview .candidate")) == 1
        assert "changes current value" in page.text_content("#importreview")
        browser.close()


def test_source_inspector_and_failure_feedback(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(server + "/")
        page.wait_for_selector("#importform")

        # a refused file type produces visible feedback, not silence
        page.set_input_files("#importfile", {
            "name": "notes.txt", "mimeType": "text/plain",
            "buffer": b"plain text"})
        page.click("#importform button")
        page.wait_for_function(
            "document.querySelector('#log .a:last-child')"
            "?.textContent.includes('Import refused')")

        # the source inspector shows the raw captured page text
        page.set_input_files("#importfile", str(FIXTURES / "sample.pdf"))
        page.click("#importform button")
        page.wait_for_selector("#importreview .candidate a")
        page.click("#importreview .candidate a")
        page.wait_for_function(
            "document.querySelector('#log .a:last-child')"
            "?.textContent.startsWith('Source:')")
        assert "sample.pdf page" in page.text_content("#log .a:last-child")
        browser.close()


def test_natural_chat_and_clean_header(server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(server + "/")
        page.wait_for_selector("#f")
        # header is the title only - no taglines, no hint lines
        assert page.text_content("header h1") == "Memory Library"
        assert page.query_selector(".tagline") is None
        # a free-form question gets a real answer shape, not a crash
        page.fill("#q", "current version payment api")
        page.click("#f button")
        page.wait_for_function(
            "document.querySelector('#log .a:last-child')"
            "?.textContent !== '...'")
        answer = page.text_content("#log .a:last-child")
        assert "don't know" in answer or "answer questions like" in answer
        browser.close()


def test_confirm_identity_note_is_visible(server):
    """When a confirm re-homes the document to a disambiguated entity,
    the identity note must render in the page - not be dropped. The
    server contract itself is covered by the API regressions; here the
    confirm response is stubbed so the rendering is what is tested."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.route("**/import/*/confirm", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"asserted": ["f-1"], "absorbed": [], "conflicts": [],'
                 ' "identity_notes": ["\\u0027Shared\\u0027 on main is a'
                 ' different document; this confirmation uses'
                 ' \\u0027Shared (y.docx)\\u0027 so the two documents stay'
                 ' distinct."]}'))
        page.goto(server + "/")
        page.wait_for_selector("#importform")
        page.set_input_files("#importfile", str(FIXTURES / "sample.pdf"))
        page.click("#importform button")
        page.wait_for_selector("#importreview .candidate")
        page.query_selector(
            "#importreview .candidate input[type=checkbox]").check()
        page.click("#importreview button")
        page.wait_for_function(
            "document.querySelector('#log')?.textContent"
            ".includes('Document identity:')")
        assert "Shared (y.docx)" in page.text_content("#log")
        browser.close()


def test_layout_geometry_no_clipping_at_laptop_width(server, tmp_path):
    """Visual geometry, not just DOM text: at 1280px and 480px the page
    must not scroll sideways, every panel must contain its content, the
    branch selector must show a branch name, and checkboxes must have a
    clickable size."""
    from playwright.sync_api import sync_playwright
    import docx

    for width in (1280, 480):
        for name, body in ((f"a{width}.docx", "First document body text."),
                           (f"b{width}.docx", "Second document, same title.")):
            d = docx.Document()
            d.core_properties.title = f"Shared{width}"
            d.add_heading("Intro", level=1)
            d.add_paragraph(body)
            d.save(str(tmp_path / name))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (1280, 480):
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.goto(server + "/")
            page.wait_for_selector("#importform")
            # the branch selector is never blank after load
            assert page.eval_on_selector(
                "#branch", "s => s.value") == "main"
            page.set_input_files("#importfile", str(tmp_path / f"a{width}.docx"))
            page.click("#importform button")
            page.wait_for_selector("#importreview .candidate")
            box = page.query_selector(
                "#importreview .candidate input[type=checkbox]")
            bb = box.bounding_box()
            assert bb["width"] >= 8 and bb["height"] >= 8, bb
            box.check()
            page.click("#importreview button")
            page.wait_for_function(
                "document.querySelector('#log')?.textContent"
                ".includes('Accepted')")
            # the colliding second document: identity note visible
            page.set_input_files("#importfile", str(tmp_path / f"b{width}.docx"))
            page.click("#importform button")
            page.wait_for_selector("#importreview .identitynote")
            # no sideways scroll anywhere
            assert page.evaluate(
                "document.documentElement.scrollWidth") <= width + 1
            for panel in page.query_selector_all(".panel"):
                assert panel.evaluate("e => e.scrollWidth") <= \
                    panel.evaluate("e => e.clientWidth") + 2, \
                    panel.evaluate("e => e.className + ':' + e.scrollWidth"
                                   " + '/' + e.clientWidth")
            page.close()
        browser.close()


def test_stats_strip_tracks_live_actions(server):
    """The stats strip must reflect the store as actions happen: zero at
    the start, then counting the accepted import and any open conflict."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(server + "/")
        page.wait_for_selector("#statsbar")
        assert page.text_content("#st-facts") == "0"
        assert page.text_content("#st-conflicts") == "0"
        assert "hot" not in (page.get_attribute(
            "#st-conflicts-card", "class") or "")

        page.set_input_files("#importfile", str(FIXTURES / "sample.pdf"))
        page.click("#importform button")
        page.wait_for_selector("#importreview .candidate")
        boxes = page.query_selector_all(
            "#importreview .candidate input[type=checkbox]")
        for b in boxes:
            b.check()
        page.click("#importreview button")
        page.wait_for_function(
            "document.querySelector('#log .a:last-child')"
            "?.textContent.includes('Accepted')")
        page.wait_for_function(
            "document.querySelector('#st-facts')?.textContent === '3'")
        assert page.text_content("#st-sources") == "3"  # one source per PDF page
        browser.close()


def _api(base, method, path, body=None):
    import json
    import urllib.request
    req = urllib.request.Request(
        base + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())


def test_what_if_panel_and_integrity_badge(server):
    from playwright.sync_api import sync_playwright

    src = _api(server, "POST", "/sources",
               {"title": "Budget sheet", "content": "Alpha 40, Beta 30"})["id"]
    for ent, amt in (("Team Alpha", 40), ("Team Beta", 30)):
        _api(server, "POST", "/facts", {
            "entity": ent, "predicate": "budget", "value": amt,
            "valid_from": "2026-03-01", "source_id": src,
            "excerpt": f"{ent.split()[-1]} {amt}"})
    _api(server, "POST", "/derive", {
        "rule": "sum_values",
        "params": {"entities": ["Team Alpha", "Team Beta"],
                   "predicate": "budget"}})

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(server + "/")
        page.wait_for_selector("#wi-source option", state="attached")
        page.wait_for_function(
            "document.getElementById('st-integrity').textContent === 'ok'")
        assert "good" in page.get_attribute("#st-integrity-card", "class")
        page.click("#whatifform button")
        page.wait_for_selector("#wi-result .wi-bad")
        text = page.text_content("#wi-result")
        assert "2 fact(s) retracted" in text and "1 conclusion(s)" in text
        assert "Nothing was changed" in text
        # the preview really changed nothing
        assert _api(server, "GET", "/stats")["facts"] == 2
        assert _api(server, "GET", "/conclusions")[0]["status"] == "valid"
        browser.close()
