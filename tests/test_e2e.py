"""Headless Chromium end-to-end tests for flow_player.html and admin.html.

Skipped by default in normal test runs (`addopts = "-m 'not bench and not e2e'"`).
Run with:
    uv run pytest -m e2e -v
"""

from __future__ import annotations

import functools
import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


@pytest.fixture(scope="module")
def static_server_url() -> Iterator[str]:
    handler = functools.partial(_QuietHandler, directory=str(ROOT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    sync_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover - missing browser binary
            pytest.skip(f"Chromium unavailable: {exc}")
        yield b
        b.close()


def _new_page(browser: Any, origin: str) -> tuple[Any, list[str]]:
    ctx = browser.new_context(viewport={"width": 900, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
    # Block external CDN requests (e.g., Tailwind CDN) so E2E tests run fast and offline.
    page.route(
        "**/*",
        lambda route: route.continue_()
        if route.request.url.startswith(origin) or route.request.url.startswith("data:")
        else route.abort(),
    )
    return page, errors


@pytest.mark.e2e
def test_e2e_player_loads_and_hint_solves_kids_4x4(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        for _ in range(20):
            if page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')"):
                break
            page.click("#btnHint")
            page.wait_for_timeout(40)
        assert page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')")
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_pointer_drag_draws_pipe(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        pts = page.evaluate(
            """() => {
                const lvl = currentLevel();
                const c0 = Number(Object.keys(lvl.endpoints)[0]);
                const sp = reconstructSolutionPath(lvl, c0);
                const svg = document.getElementById('boardSvg');
                const rect = svg.getBoundingClientRect();
                const vb = svg.viewBox.baseVal;
                const cell = vb.width / lvl.cols;
                return sp.map((idx) => {
                    const r = Math.floor(idx / lvl.cols), c = idx % lvl.cols;
                    const x = rect.left + ((c + 0.5) * cell / vb.width) * rect.width;
                    const y = rect.top + ((r + 0.5) * cell / vb.height) * rect.height;
                    return [x, y];
                });
            }"""
        )
        assert len(pts) >= 2
        page.mouse.move(pts[0][0], pts[0][1])
        page.mouse.down()
        for x, y in pts[1:]:
            page.mouse.move(x, y, steps=4)
        page.mouse.up()
        drawn_len = page.evaluate("() => { const k = Object.keys(paths)[0]; return k !== undefined ? paths[k].length : 0; }")
        assert drawn_len == len(pts)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_hex_graph_hint_solves(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=shapes-hex-r3.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon').length >= 37", timeout=10000)
        for _ in range(30):
            if page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')"):
                break
            page.click("#btnHint")
            page.wait_for_timeout(40)
        assert page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')")
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
@pytest.mark.parametrize("pack_name", ["cube3d-sample.flp.gz", "torus3d-sample.flp.gz"])
def test_e2e_player_3d_orbit_renders(browser: Any, static_server_url: str, pack_name: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack={pack_name}", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon').length >= 12", timeout=10000)
        before = page.inner_html("#boardSvg")
        box = page.locator("#boardSvg").bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5
        # Orbit drag (shift/right-click drag or background empty space near corner)
        sx, sy = box["x"] + 20, box["y"] + 20
        page.mouse.move(sx, sy)
        page.mouse.down()
        page.mouse.move(cx + 180, cy + 90, steps=10)
        page.mouse.up()
        page.wait_for_timeout(60)
        after = page.inner_html("#boardSvg")
        assert after != before
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_daily_and_weekly_buttons(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html", wait_until="domcontentloaded")
        page.wait_for_function("() => manifestPacks.length >= 67", timeout=10000)
        page.click("#btnDaily")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 2", timeout=10000)
        page.click("#btnWeekly")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 2", timeout=10000)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_admin_renders_and_blocks_xss(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    xss = '<img src=x onerror="window.__xss=1">'
    mocks = {
        "/api/admin/overview": {
            "players": 1,
            "live_packs": 67,
            "staging_packs": 1,
            "running_jobs": 0,
            "metrics": {
                "totals": {"guest_visits": 5, "guest_solves": 2, "user_solves": 3, "guest_trials": 1},
                "days": [{"day": xss, "guest_visits": 5, "user_visits": 1, "guest_solves": 2, "user_solves": 3, "guest_trials": 1, "user_trials": 0}],
            },
        },
        "/api/admin/packs": {
            "live": [],
            "staging": [{"id": "s1", "file": "s1.flp.gz", "title": xss, "levels": 3, "bytes": 100, "sha256": "abc"}],
        },
        "/api/admin/jobs": {
            "jobs": [{"id": "job-1", "status": "done", "cmd": xss, "target": 5, "found": 5, "elapsed_s": 1.2, "log": xss}],
        },
        "/api/admin/timetrials": {
            "runs": [{"id": 1, "username": "u1", "display_name": xss, "pack_id": xss, "score": 7, "played_at": "2026-12-27"}],
        },
        "/api/admin/players": {
            "allow_registration": True,
            "players": [{"id": 1, "username": "admin", "display_name": xss, "is_admin": True, "solved_count": 10}],
        },
    }

    def handle(route: Any) -> None:
        url = route.request.url
        for path, body in mocks.items():
            if path in url:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
                return
        if url.startswith(static_server_url) or url.startswith("data:"):
            route.continue_()
        else:
            route.abort()

    page.route("**/*", handle)
    try:
        page.goto(f"{static_server_url}/openflow_server/static/admin.html", wait_until="domcontentloaded")
        page.wait_for_function("() => document.getElementById('adminBody').style.display === 'grid'", timeout=10000)
        assert page.evaluate("() => window.__xss === undefined")
        assert page.locator("#stagingBody img").count() == 0
        assert page.locator("#playersBody img").count() == 0
        assert page.locator("#gSolver option[value='backtrack']").count() == 1
        assert page.locator("fieldset").count() >= 4
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_mega_pack_worker_and_pagination(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=mega-5x5.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=15000)
        info = page.evaluate(
            """() => ({
                levels: pack.levels.length,
                workerDecodes: workerDecodeCount,
            })"""
        )
        assert info["levels"] >= 20000
        assert info["workerDecodes"] >= 1
        page.click("#btnToggleLevels")
        page.wait_for_function("() => document.querySelectorAll('#levelsGrid button').length === 200", timeout=5000)
        assert page.evaluate("() => !document.getElementById('levelsPager').classList.contains('hidden')")
        page1_info = page.locator("#levelsPageInfo").text_content() or ""
        assert page1_info.startswith("1–200 /")
        page.click("#btnLevelsNextPage")
        page2_info = page.locator("#levelsPageInfo").text_content() or ""
        assert page2_info.startswith("201–400 /")
        page.locator("#levelsGrid button").first.click()
        assert page.evaluate("() => levelIdx") == 200
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_indexeddb_persistence_and_migration(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        # Seed legacy localStorage progress before first boot so IndexedDB migrates it.
        page.goto(f"{static_server_url}/flow_player.html", wait_until="domcontentloaded")
        page.evaluate(
            """async () => {
                await new Promise((res) => {
                    const req = indexedDB.deleteDatabase('openflow_player_v1');
                    req.onsuccess = req.onerror = req.onblocked = () => res();
                });
                localStorage.clear();
                localStorage.setItem(
                    'flow_player_progress_v1::id:kids-4x4',
                    JSON.stringify({ 0: { solved: true, moves: 3, strokes: 3 } })
                );
            }"""
        )
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => kvReady && pack && currentPackId === 'kids-4x4'", timeout=10000)
        # Migrated level 0 solved -> player auto-advances to level 1 (first unsolved).
        assert page.evaluate("() => Boolean(progress[0]?.solved) && levelIdx === 1")

        # Solve level 1 via Hint and flush IndexedDB write queue.
        for _ in range(20):
            if page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')"):
                break
            page.click("#btnHint")
            page.wait_for_timeout(40)
        assert page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')")
        page.evaluate("async () => { await flushStorage(); localStorage.clear(); }")

        # Reload with empty localStorage: both solved levels must reload from IndexedDB.
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => kvReady && pack && currentPackId === 'kids-4x4'", timeout=10000)
        assert page.evaluate("() => Boolean(progress[0]?.solved) && Boolean(progress[1]?.solved)")
        page.click("#btnSettings")
        stats_text = page.locator("#settingsStatsSummary").text_content() or ""
        assert "Solved: 2" in stats_text
        assert errors == []
    finally:
        page.context.close()
