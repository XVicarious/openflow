"""Headless Chromium end-to-end tests for flow_player.html and admin.html.

Skipped by default in normal test runs (`addopts = "-m 'not bench and not e2e'"`).
Run with:
    uv run pytest -m e2e -v
"""

from __future__ import annotations

import functools
import gzip
import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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


def _solve_via_solution(page: Any) -> None:
    """Apply reconstructed solution paths directly in JS (hints are step-only)."""
    page.evaluate(
        """() => {
            const lvl = currentLevel();
            if (!lvl) throw new Error('No active level');
            for (const cKey of Object.keys(lvl.endpoints)) {
                const c = Number(cKey);
                const sp = reconstructSolutionPath(lvl, c);
                if (!sp) throw new Error(`Missing solution path for color ${c}`);
                paths[c] = sp;
                moves++;
                strokes = isOneStrokeActive(lvl) ? 1 : strokes + 1;
            }
            activeStepHint = null;
            renderBoard();
            updateStats();
            if (checkSolved()) handleLevelSolved();
        }"""
    )
    assert page.evaluate("() => !document.getElementById('solvedBanner').classList.contains('hidden')")


@pytest.mark.e2e
def test_e2e_player_loads_and_hint_solves_kids_4x4(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        # Hint must stay step-only, avoid repeating the same color back-to-back, and never auto-solve.
        page.click("#btnHint")
        c1 = page.evaluate("() => activeStepHint?.color ?? -1")
        page.click("#btnHint")
        c2 = page.evaluate("() => activeStepHint?.color ?? -1")
        assert c1 >= 0 and c2 >= 0 and c1 != c2
        assert page.evaluate("() => document.getElementById('solvedBanner').classList.contains('hidden')")
        assert page.evaluate("() => Object.keys(paths).filter((k) => paths[k] && paths[k].length >= 2).length === 0")
        _solve_via_solution(page)
        assert page.evaluate("() => hintsUsed >= 2 && document.getElementById('solvedBadges').textContent.indexOf('Perfect') === -1")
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
def test_e2e_player_move_deferred_backtrack_and_undo(browser: Any, static_server_url: str) -> None:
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

        # Drag out and backtrack to start without lifting -> 0 moves, no history entry
        page.mouse.move(pts[0][0], pts[0][1])
        page.mouse.down()
        assert page.evaluate("() => moves") == 0
        for x, y in pts[1:]:
            page.mouse.move(x, y, steps=3)
        assert page.evaluate("() => moves") == 0
        for x, y in reversed(pts[:-1]):
            page.mouse.move(x, y, steps=3)
        page.mouse.up()
        assert page.evaluate("() => ({ moves, hist: history.length, keys: Object.keys(paths).length })") == {
            "moves": 0,
            "hist": 0,
            "keys": 0,
        }

        # Draw and release -> counts 1 move only once set
        page.mouse.move(pts[0][0], pts[0][1])
        page.mouse.down()
        for x, y in pts[1:]:
            page.mouse.move(x, y, steps=3)
        assert page.evaluate("() => moves") == 0
        page.mouse.up()
        assert page.evaluate("() => ({ moves, hist: history.length })") == {"moves": 1, "hist": 1}

        # Undo removes the move and decrements total moves back to 0
        page.click("#btnUndo")
        assert page.evaluate("() => ({ moves, hist: history.length, keys: Object.keys(paths).length })") == {
            "moves": 0,
            "hist": 0,
            "keys": 0,
        }
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_hex_graph_hint_solves(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=shapes-hex-r3.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon').length >= 37", timeout=10000)
        _solve_via_solution(page)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_pack_search_and_category_filters(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html", wait_until="domcontentloaded")
        page.wait_for_function("() => manifestPacks.length >= 20", timeout=10000)
        page.click("#btnOpenPacks")

        # 3D and Modes tabs classify newer packs properly
        page.click("#packFilterTabs button[data-cat='3d']")
        assert page.locator("#packsList button", has_text="3D Cube").count() >= 1
        assert page.locator("#packsList button", has_text="Mirror Symmetry").count() == 0

        page.click("#packFilterTabs button[data-cat='modes']")
        assert page.locator("#packsList button", has_text="Mirror Symmetry").count() == 1
        assert page.locator("#packsList button", has_text="One-Way Arrows").count() == 1

        page.click("#packFilterTabs button[data-cat='samples']")
        assert page.locator("#packsList button").count() >= 10
        assert page.locator("#packsList button", has_text="3D Torus Donut").count() == 1
        assert page.locator("#packsList button", has_text="Mirror Symmetry").count() == 0

        # Text search + empty state + Clear filters
        page.fill("#packSearchInput", "nonexistent-pack-xyz")
        assert page.locator("#packsList", has_text="No packs match your filters.").count() == 1
        page.locator("#packsList button", has_text="Clear filters").click()
        assert page.evaluate("() => packCategory === 'all' && packSearchQuery === ''")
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
        page.goto(
            f"{static_server_url}/flow_player.html?pack=./tests/fixtures/mega-5x5.flp.gz",
            wait_until="domcontentloaded",
        )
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
def test_e2e_player_mega_pack_worker_fallback_on_error(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.add_init_script(
            """
            window.Worker = class FailingWorker {
                postMessage() {
                    setTimeout(() => {
                        if (typeof this.onerror === 'function') this.onerror(new Event('error'));
                    }, 0);
                }
                terminate() {}
            };
            """
        )
        page.goto(
            f"{static_server_url}/flow_player.html?pack=./tests/fixtures/mega-5x5.flp.gz",
            wait_until="domcontentloaded",
        )
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=15000)
        info = page.evaluate("() => ({ levels: pack.levels.length, disabled: packWorkerDisabled, workerDecodes: workerDecodeCount })")
        assert info["levels"] >= 20000
        assert info["disabled"] is True
        assert info["workerDecodes"] == 0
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

        # Solve level 1 and flush IndexedDB write queue.
        _solve_via_solution(page)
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


def _hint_solve(page: Any, max_clicks: int = 40) -> None:
    _solve_via_solution(page)


@pytest.mark.e2e
def test_e2e_player_mobius3d_orbit_and_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=mobius3d-sample.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon').length >= 30", timeout=10000)
        assert page.evaluate("() => Boolean(currentLevel()?.graph?.mesh3d?.doubleSided)")
        before = page.inner_html("#boardSvg")
        box = page.locator("#boardSvg").bounding_box()
        assert box is not None
        cx, cy = box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5
        page.mouse.move(box["x"] + 20, box["y"] + 20)
        page.mouse.down()
        page.mouse.move(cx + 160, cy + 80, steps=10)
        page.mouse.up()
        page.wait_for_timeout(60)
        assert page.inner_html("#boardSvg") != before
        _hint_solve(page, max_clicks=30)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_celtic_knots_bridges_and_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=celtic-knots.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon').length >= 32", timeout=10000)
        assert page.evaluate("() => Object.keys(currentLevel()?.graphBridges || {}).length >= 4")
        assert page.locator("#boardSvg polygon[stroke-dasharray='7 4']").count() >= 4
        _hint_solve(page, max_clicks=30)

        # Infinity Crossing level integrates diagonal waist straps and circular lobe arcs
        has_fig8 = page.evaluate(
            """() => {
                const idx = pack.levels.findIndex((lv) => lv.graph?.shape?.startsWith('figure8-crossing'));
                if (idx < 0) return false;
                loadLevel(idx);
                const lvl = currentLevel();
                for (const ck of Object.keys(lvl.endpoints)) {
                    const sp = reconstructSolutionPath(lvl, Number(ck));
                    if (sp) paths[Number(ck)] = sp;
                }
                renderBoard();
                return true;
            }"""
        )
        assert has_fig8 is True
        assert page.locator("#boardSvg path.infinity-waist-strap").count() >= 4
        arc_paths = page.evaluate(
            "() => Array.from(document.querySelectorAll('#layerDyn path')).filter((p) => /\\bA\\s/.test(p.getAttribute('d') || '')).length"
        )
        assert arc_paths >= 4
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_overpass_weave_and_3d_hidden_dot_glow(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        # 1. Overpass weave renders narrowed viaduct bridge deck & parallel guardrails
        page.goto(f"{static_server_url}/flow_player.html?pack=weave-overpass-sample.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon.overpass-bridge-deck').length >= 1", timeout=10000)
        assert page.locator("#boardSvg line.overpass-bridge-rail").count() >= 4
        _hint_solve(page, max_clicks=25)

        # 2. Rotatable 3D solid renders soft glow on hidden back-face dots at rest, and pulse + rim beacon when dragging
        page.goto(f"{static_server_url}/flow_player.html?pack=cube3d-sample.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle.mesh3d-hidden-glow').length >= 1", timeout=10000)
        assert page.locator("#boardSvg g.mesh3d-hidden-rim-beacon").count() == 0

        activated = page.evaluate(
            """() => {
                const lvl = currentLevel();
                const g = lvl.graph;
                for (const [ck, pair] of Object.entries(lvl.endpoints)) {
                    const c = Number(ck);
                    const vis0 = g._visMask[pair[0]], vis1 = g._visMask[pair[1]];
                    if (vis0 !== vis1) {
                        const frontEp = vis0 ? pair[0] : pair[1];
                        paths[c] = [frontEp];
                        draggingColor = c;
                        renderBoard();
                        return true;
                    }
                }
                // Fallback: any color with at least one hidden endpoint
                for (const [ck, pair] of Object.entries(lvl.endpoints)) {
                    const c = Number(ck);
                    if (!g._visMask[pair[0]] || !g._visMask[pair[1]]) {
                        paths[c] = [pair[0]];
                        draggingColor = c;
                        renderBoard();
                        return true;
                    }
                }
                return false;
            }"""
        )
        assert activated is True
        assert page.locator("#boardSvg g.flow-hidden-ep-pulse").count() >= 1
        assert page.locator("#boardSvg g.mesh3d-hidden-rim-beacon").count() >= 1
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_partial_fill_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=partial-6x6.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        assert page.evaluate("() => levelFillAll(currentLevel()) === false")
        meta_txt = page.locator("#packMeta").text_content() or ""
        assert "Partial fill" in meta_txt and "_" not in meta_txt
        assert "(partial)" in (page.locator("#statPipe").text_content() or "")
        _hint_solve(page, max_clicks=30)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_directed_arrows_and_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=directed-6x6.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        assert page.evaluate("() => (currentLevel()?.directedPairs || []).length >= 1")
        assert page.locator("#boardSvg path[d='M -6 -9 L 7 0 L -6 9']").count() >= 2
        _hint_solve(page, max_clicks=30)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_numbered_endpoints_and_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=numbered-6x6.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg text').length >= 4", timeout=10000)
        hints = page.evaluate("() => Object.values(currentLevel()?.lengthHints || {}).map(String)")
        assert len(hints) >= 2
        rendered_texts = page.locator("#boardSvg text").all_text_contents()
        for h in hints:
            assert h in rendered_texts

        # Toggling Labels: On must render letter labels even on numbered endpoints
        page.click("#btnLabels")
        assert page.locator("#boardSvg g.ep-label-badge").count() >= len(hints) * 2
        badge_letters = page.locator("#boardSvg g.ep-label-badge text").all_text_contents()
        assert len(badge_letters) >= 4
        assert all(ch.isalpha() and len(ch) == 1 for ch in badge_letters)
        page.click("#btnLabels")

        _hint_solve(page, max_clicks=30)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_3d_cubes_occlusion_and_pipe_shading(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=cubes-sample.flp.gz&level=10", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon.iso-face-tile').length >= 20", timeout=10000)

        # Verify level 10/12 (cubic-amoeba): foreground Orange node 12 strictly occludes tucked Blue node 2
        check = page.evaluate(
            """() => {
                const lvl = currentLevel();
                const g = lvl.graph;
                const dyn = document.getElementById('layerDyn');
                const nodes = Array.from(dyn.querySelectorAll('.iso-face-tile, .graph-ep-dot, .iso-occluded-ep-ghost'));
                const blueDotIdx = nodes.findIndex((el) => el.classList.contains('graph-ep-dot') && el.dataset.epNode === '2');
                const orangeTileIdx = nodes.findIndex((el) => el.classList.contains('iso-face-tile') && el.dataset.faceIdx === '12');
                const ghostIdx = nodes.findIndex((el) => el.classList.contains('iso-occluded-ep-ghost'));
                const orangeDotIdx = nodes.findIndex((el) => el.classList.contains('graph-ep-dot') && el.dataset.epNode === '12');

                // Populate solution path across a top-to-side fold seam to verify per-face shadow treatment on pipes
                for (const ck of Object.keys(lvl.endpoints)) {
                    const sp = reconstructSolutionPath(lvl, Number(ck));
                    if (sp) paths[Number(ck)] = sp;
                }
                renderBoard();
                const pipeColorsByFaceOrient = {};
                for (const ln of document.querySelectorAll('#boardSvg line.iso-shaded-pipe')) {
                    const fi = Number(ln.dataset.faceIdx);
                    const orient = g.faceIds[fi];
                    const c = lvl.sol[fi];
                    if (!pipeColorsByFaceOrient[c]) pipeColorsByFaceOrient[c] = {};
                    pipeColorsByFaceOrient[c][orient] = ln.getAttribute('stroke');
                }
                let hasCrossFaceShading = false;
                for (const m of Object.values(pipeColorsByFaceOrient)) {
                    if (Object.keys(m).length >= 2 && new Set(Object.values(m)).size >= 2) {
                        hasCrossFaceShading = true;
                        break;
                    }
                }
                return {
                    depth2: g._faceDepth[2],
                    depth12: g._faceDepth[12],
                    blueDotIdx,
                    orangeTileIdx,
                    ghostIdx,
                    orangeDotIdx,
                    hasCrossFaceShading,
                };
            }"""
        )
        assert check["depth12"] > check["depth2"]
        assert 0 <= check["blueDotIdx"] < check["orangeTileIdx"] < check["orangeDotIdx"]
        assert check["ghostIdx"] >= 0 and check["ghostIdx"] < check["orangeDotIdx"]
        assert check["hasCrossFaceShading"] is True
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_mirror_symmetry_and_twin_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=mirror-6x6.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        assert page.evaluate("() => [1, 2, 3].includes(currentLevel()?.mirrorAxis)")
        assert page.locator("#boardSvg line[stroke='#a78bfa']").count() >= 1
        _solve_via_solution(page)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_prism_crystal_and_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=prism-6x6.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg polygon').length >= 3", timeout=10000)
        assert page.evaluate("() => Object.keys(currentLevel()?.prismNodes || {}).length >= 1")
        _hint_solve(page, max_clicks=30)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_voxel3d_layers_and_hint_solve(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=voxel3d-sample.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg text').length >= 3", timeout=10000)
        assert page.evaluate("() => isVoxelGrid(currentLevel())")
        headers = page.locator("#boardSvg text").all_text_contents()
        assert "Layer 1" in headers
        assert "Layer 2" in headers
        assert "Layer 3" in headers

        # Clicking an endpoint on Layer 1 persists the adjacent-layer target preview after pointerup,
        # and clicking that shown target emits the pipe directly onto Layer 2.
        voxel_pts = page.evaluate(
            """() => {
                const lvl = currentLevel();
                const vl = getVoxelLayout(lvl);
                const svg = document.getElementById('boardSvg');
                const rect = svg.getBoundingClientRect();
                const scale = Math.min(rect.width / vl.vbW, rect.height / vl.vbH);
                const offX = (rect.width - vl.vbW * scale) * 0.5;
                const offY = (rect.height - vl.vbH * scale) * 0.5;
                const toClient = (vx, vy) => [rect.left + offX + vx * scale, rect.top + offY + vy * scale];
                for (const [ck, pair] of Object.entries(lvl.endpoints)) {
                    const c = Number(ck);
                    for (const ep of pair) {
                        const [z, r, col] = voxelCoords(lvl, ep);
                        const dz = z === 0 ? 1 : -1;
                        const nz = z + dz;
                        if (nz < 0 || nz >= vl.L) continue;
                        const ni = (nz * vl.H + r) * vl.W + col;
                        const epC = isEndpoint(lvl, ni);
                        if (epC >= 0 && epC !== c) continue;
                        if (isWallBetween(lvl, ep, ni)) continue;
                        const sx = vl.pad + z * (vl.layerW + vl.gap) + col * vl.cell + 50;
                        const sy = vl.pad + vl.headerH + r * vl.cell + 50;
                        const tx = vl.pad + nz * (vl.layerW + vl.gap) + col * vl.cell + 50;
                        const ty = vl.pad + vl.headerH + r * vl.cell + 50;
                        return { color: c, ep, target: ni, startPt: toClient(sx, sy), targetPt: toClient(tx, ty) };
                    }
                }
                return null;
            }"""
        )
        assert voxel_pts is not None
        page.mouse.click(voxel_pts["startPt"][0], voxel_pts["startPt"][1])
        assert page.locator("#boardSvg rect.voxel-portal-target").count() >= 1
        page.mouse.click(voxel_pts["targetPt"][0], voxel_pts["targetPt"][1])
        emitted_path = page.evaluate(f"() => paths[{voxel_pts['color']}] || []")
        assert emitted_path == [voxel_pts["ep"], voxel_pts["target"]]

        page.click("#btnReset")
        _hint_solve(page, max_clicks=30)
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_warp_portal_auto_emit(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=warps-h-5x5.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        assert page.evaluate("() => gridBoardPad(currentLevel()) === 44")
        # Dragging a path into the left warp portal chute emits it out of the right portal cell without crossing the board
        drag_plan = page.evaluate(
            """() => {
                const lvl = currentLevel();
                const pad = gridBoardPad(lvl);
                const cell = 100;
                const vbW = lvl.cols * cell + pad * 2;
                const vbH = lvl.rows * cell + pad * 2;
                const svg = document.getElementById('boardSvg');
                const rect = svg.getBoundingClientRect();
                const scale = Math.min(rect.width / vbW, rect.height / vbH);
                const offX = (rect.width - vbW * scale) * 0.5;
                const offY = (rect.height - vbH * scale) * 0.5;
                const toClient = (vx, vy) => [rect.left + offX + vx * scale, rect.top + offY + vy * scale];
                for (let li = 0; li < pack.levels.length; li++) {
                    const cand = pack.levels[li];
                    for (const [ck, pair] of Object.entries(cand.endpoints)) {
                        const c = Number(ck);
                        for (const ep of pair) {
                            const r = Math.floor(ep / cand.cols), col = ep % cand.cols;
                            if (col === 0) {
                                const partner = r * cand.cols + (cand.cols - 1);
                                const pEp = isEndpoint(cand, partner);
                                if (pEp >= 0 && pEp !== c) continue;
                                return {
                                    levelIdx: li,
                                    color: c,
                                    ep,
                                    partner,
                                    startPt: toClient(pad + 50, pad + r * cell + 50),
                                    chutePt: toClient(pad - 20, pad + r * cell + 50),
                                };
                            }
                        }
                    }
                }
                return null;
            }"""
        )
        assert drag_plan is not None
        page.evaluate(f"() => loadLevel({drag_plan['levelIdx']})")
        page.mouse.move(drag_plan["startPt"][0], drag_plan["startPt"][1])
        page.mouse.down()
        page.mouse.move(drag_plan["chutePt"][0], drag_plan["chutePt"][1], steps=6)
        page.mouse.up()
        warped_path = page.evaluate(f"() => paths[{drag_plan['color']}] || []")
        assert warped_path == [drag_plan["ep"], drag_plan["partner"]]
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_one_stroke_and_editor_silhouette_mask(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=one-stroke-6x6.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
        assert page.evaluate("() => isOneStrokeActive(currentLevel())")
        meta_txt = page.locator("#packMeta").text_content() or ""
        assert "One-stroke" in meta_txt and "_" not in meta_txt
        _hint_solve(page, max_clicks=30)
        assert page.evaluate("() => strokes <= 1")

        # Open Custom Level Editor modal and apply ASCII + SVG silhouette masks.
        page.click("#btnSettings")
        page.click("#btnOpenEditor")
        page.wait_for_function("() => !document.getElementById('editorModal').classList.contains('hidden')", timeout=5000)

        ascii_mask = "\n".join([
            ".####.",
            "######",
            "##..##",
            "##..##",
            "######",
            ".####.",
        ])
        page.fill("#editorMaskInput", ascii_mask)
        page.click("#btnEditorApplyMask")
        ascii_stats = page.evaluate(
            "() => ({ size: editorSize, active: editorCells.filter((v) => v === -1).length, voids: editorCells.filter((v) => v === -2).length })"
        )
        assert ascii_stats == {"size": 6, "active": 28, "voids": 8}

        svg_mask = '<svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="38"/></svg>'
        page.fill("#editorMaskInput", svg_mask)
        page.click("#btnEditorApplyMask")
        svg_stats = page.evaluate(
            "() => ({ size: editorSize, active: editorCells.filter((v) => v === -1).length, voids: editorCells.filter((v) => v === -2).length })"
        )
        assert svg_stats["size"] == 6
        assert svg_stats["active"] > 0
        assert svg_stats["voids"] > 0
        assert svg_stats["active"] + svg_stats["voids"] == 36
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_player_copy_level_link(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.add_init_script(
            """
            window.__copiedUrl = null;
            Object.defineProperty(navigator, 'clipboard', {
                value: { writeText: async (text) => { window.__copiedUrl = text; } },
                configurable: true,
            });
            """
        )
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz&level=2", wait_until="domcontentloaded")
        page.wait_for_function("() => currentPackId === 'kids-4x4' && levelIdx === 1", timeout=10000)
        page.click("#btnCopyLink")
        page.wait_for_function("() => window.__copiedUrl !== null", timeout=5000)
        copied = page.evaluate("() => window.__copiedUrl")
        assert copied == f"{static_server_url}/flow_player.html?pack=kids-4x4&level=2"
        assert "Level link copied!" in (page.locator("#toast").text_content() or "")
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_mobile_header_plain_rules_and_blocked_pipe_pattern(browser: Any, static_server_url: str) -> None:
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=rainbow-progression.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)

        # Mobile header wraps pack title & plain-English rules onto a spacious full-width row (zero snake_case)
        trigger_box = page.locator("#headerPackTrigger").bounding_box()
        assert trigger_box is not None and trigger_box["width"] >= 320
        meta_txt = page.locator("#packMeta").text_content() or ""
        assert "Fill all cells" in meta_txt
        assert "No self-touch" in meta_txt
        assert "_" not in meta_txt

        # Blocked cut feedback uses a striped pattern overlay instead of turning pipes reddish (#fda4af)
        res = page.evaluate(
            """() => {
                const lvl = currentLevel();
                const c0 = Number(Object.keys(lvl.endpoints)[0]);
                const sp = reconstructSolutionPath(lvl, c0);
                paths[c0] = sp;
                blockedColor = c0;
                renderBoard();
                const patCount = document.querySelectorAll('#boardSvg .flow-blocked-pattern').length;
                const inner = document.getElementById('layerDyn').innerHTML;
                const trueHex = colorHex(c0);
                return { patCount, hasReddish: inner.includes('#fda4af'), keepsTrueColor: inner.includes(trueHex) };
            }"""
        )
        assert res["patCount"] >= 1
        assert res["hasReddish"] is False
        assert res["keepsTrueColor"] is True
        assert errors == []
    finally:
        ctx.close()


@pytest.mark.e2e
def test_e2e_subpath_strict_csp_transparent_gunzip_and_file_protocol(browser: Any) -> None:
    strict_csp = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; worker-src 'none'"
    seen_api_paths: list[str] = []
    admin_mocks = {
        "/openflow/api/admin/overview": {
            "players": 1,
            "live_packs": 67,
            "staging_packs": 1,
            "running_jobs": 0,
            "metrics": {"totals": {}, "days": []},
        },
        "/openflow/api/admin/packs": {
            "live": [],
            "staging": [{"id": "s1", "file": "s1.flp.gz", "title": "Staging Pack", "levels": 3, "bytes": 100, "sha256": "abc"}],
        },
        "/openflow/api/admin/jobs": {"jobs": []},
        "/openflow/api/admin/timetrials": {"runs": []},
        "/openflow/api/admin/players": {"allow_registration": True, "players": []},
    }

    class _SubpathCspHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Security-Policy", strict_csp)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if "/api/" in path:
                seen_api_paths.append(path)
                if path in admin_mocks:
                    self._send(200, json.dumps(admin_mocks[path]).encode("utf-8"), "application/json")
                    return
                self._send(404, b'{"detail":"not found"}', "application/json")
                return

            if path in ("/openflow/", "/openflow/flow_player.html"):
                self._send(200, (ROOT / "flow_player.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/openflow/admin":
                self._send(
                    200,
                    (ROOT / "openflow_server" / "static" / "admin.html").read_bytes(),
                    "text/html; charset=utf-8",
                )
                return
            if path == "/openflow/version.json":
                self._send(200, b'{"commit":"abc1234","app_commit":"abc1234","tag":"v1.0.0"}\n', "application/json")
                return
            if (
                path.startswith("/openflow/packs/") or path.startswith("/openflow/tests/fixtures/")
            ) and path.endswith(".flp.gz"):
                # Serve transparently gunzipped raw FLPK bytes under a .flp.gz URL (no Content-Encoding).
                rel = path.removeprefix("/openflow/")
                fp = (ROOT / rel).resolve()
                if str(fp).startswith(str(ROOT.resolve())) and fp.is_file():
                    raw = gzip.decompress(fp.read_bytes())
                    self._send(200, raw, "application/octet-stream")
                    return
            if path.startswith("/openflow/"):
                rel = path.removeprefix("/openflow/")
                fp = (ROOT / rel).resolve()
                if str(fp).startswith(str(ROOT.resolve())) and fp.is_file():
                    ctype = "application/octet-stream"
                    if rel.endswith(".json"):
                        ctype = "application/json"
                    elif rel.endswith(".webmanifest"):
                        ctype = "application/manifest+json"
                    elif rel.endswith(".woff2"):
                        ctype = "font/woff2"
                    elif rel.endswith(".png"):
                        ctype = "image/png"
                    elif rel.endswith(".js"):
                        ctype = "application/javascript"
                    self._send(200, fp.read_bytes(), ctype)
                    return
            self._send(404, b"not found", "text/plain")

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SubpathCspHandler)
    port = httpd.server_address[1]
    origin = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Subpath + strict CSP (worker-src 'none') + transparent gunzip on large >=16KB pack & kids-4x4
        page, errors = _new_page(browser, origin)
        try:
            page.goto(
                f"{origin}/openflow/?pack=./tests/fixtures/mega-5x5.flp.gz",
                wait_until="domcontentloaded",
            )
            page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=15000)
            info = page.evaluate(
                "() => ({ levels: pack.levels.length, disabled: packWorkerDisabled, workerDecodes: workerDecodeCount, apiBase: defaultApiBase() })"
            )
            assert info["levels"] >= 20000
            assert info["disabled"] is True
            assert info["workerDecodes"] == 0
            assert info["apiBase"] == "/openflow"
            assert errors == []

            page.goto(f"{origin}/openflow/?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
            page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
            _solve_via_solution(page)
            assert errors == []

            # 2. Admin panel under /openflow/admin + strict CSP routes all API & player links under /openflow
            page.goto(f"{origin}/openflow/admin", wait_until="domcontentloaded")
            page.wait_for_function("() => document.getElementById('adminBody').style.display === 'grid'", timeout=10000)
            assert "/openflow/api/admin/overview" in seen_api_paths
            assert not any(p.startswith("/api/admin/") for p in seen_api_paths)
            open_href = page.evaluate("() => document.getElementById('lnkOpenPlayer').href")
            review_href = page.evaluate("() => document.querySelector('#stagingBody a.btn').href")
            assert open_href == f"{origin}/openflow/"
            assert review_href == f"{origin}/openflow/?pack=staging%2Fs1.flp.gz"
            assert errors == []
        finally:
            page.context.close()

        # 3. Direct file:// load produces zero uncaught errors and zero console errors/warnings
        file_ctx = browser.new_context(viewport={"width": 900, "height": 900})
        file_page = file_ctx.new_page()
        file_errors: list[str] = []
        file_console: list[str] = []
        file_page.on("pageerror", lambda err: file_errors.append(str(err)))
        file_page.on(
            "console",
            lambda msg: file_console.append(f"{msg.type}: {msg.text}") if msg.type in ("error", "warning") else None,
        )
        try:
            file_page.goto((ROOT / "flow_player.html").as_uri(), wait_until="load")
            file_page.wait_for_function("() => document.querySelectorAll('#boardSvg circle').length >= 4", timeout=10000)
            assert file_errors == []
            assert file_console == []
        finally:
            file_ctx.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.e2e
def test_e2e_achievements_modal_toast_and_6tier_filter(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz", wait_until="domcontentloaded")
        page.wait_for_function("() => pack && currentPackId === 'kids-4x4'", timeout=10000)

        assert (page.locator("#headerAchievementsCount").text_content() or "").strip() == "0/30"

        # 6-tier difficulty filter shows Very Easy -> kids-4x4 and Master -> 16x16 packs
        page.click("#btnOpenPacks")
        page.select_option("#packDifficultyFilter", "Very Easy")
        very_easy_text = page.locator("#packsList").text_content() or ""
        assert "Kids Pack (4x4)" in very_easy_text
        page.select_option("#packDifficultyFilter", "Master")
        master_text = page.locator("#packsList").text_content() or ""
        assert "16x16" in master_text
        page.select_option("#packDifficultyFilter", "all")
        page.click("#btnClosePacks")

        # Solve level 0 cleanly -> unlocks First Flow + Clean Sweep with live toast
        _solve_via_solution(page)
        assert (page.locator("#headerAchievementsCount").text_content() or "").strip() == "2/30"
        toast_text = page.locator("#toast").text_content() or ""
        assert "🏆" in toast_text and "First Flow" in toast_text

        # Open #achievementsModal and test Unlocked / Locked filter tabs
        page.click("#btnAchievements")
        assert page.locator("#achievementsModal").is_visible()
        assert page.locator('#achievementsBody [data-ach-code]').count() == 30

        page.click('#achievementsFilterTabs button[data-ach-filter="unlocked"]')
        assert page.locator('#achievementsBody [data-ach-code]').count() == 2
        page.click('#achievementsFilterTabs button[data-ach-filter="in_progress"]')
        in_prog_codes = page.evaluate(
            "() => Array.from(document.querySelectorAll('#achievementsBody [data-ach-code]')).map((el) => el.dataset.achCode)"
        )
        assert "solved_10" in in_prog_codes
        assert "perfect_10" in in_prog_codes
        assert "explorer_5" in in_prog_codes
        assert "first_flow" not in in_prog_codes
        assert "sprinter_5" not in in_prog_codes
        page.click('#achievementsFilterTabs button[data-ach-filter="locked"]')
        assert page.locator('#achievementsBody [data-ach-code]').count() == 28
        page.click("#btnCloseAchievements")
        assert not page.locator("#achievementsModal").is_visible()
        assert errors == []
    finally:
        page.context.close()


@pytest.mark.e2e
def test_e2e_distinct_time_trial_mode(browser: Any, static_server_url: str) -> None:
    page, errors = _new_page(browser, static_server_url)
    try:
        page.goto(f"{static_server_url}/flow_player.html?pack=kids-4x4.flp.gz&level=2", wait_until="domcontentloaded")
        page.wait_for_function("() => pack && currentPackId === 'kids-4x4' && levelIdx === 1", timeout=10000)

        # Legacy bottom toggle is removed; Time Trial launches from dedicated header button & modal
        assert page.locator("#btnTimeTrial").count() == 0
        assert not page.locator("#timeTrialBanner").is_visible()

        page.click("#btnOpenTimeTrial")
        assert page.locator("#timeTrialModal").is_visible()
        page.click('#trialDurationTabs button[data-trial-dur="60"]')
        assert "Start 60s Time Trial" in (page.locator("#btnStartTimeTrial").text_content() or "")
        page.select_option("#trialPoolSelect", "standard-5x5")
        page.click("#btnStartTimeTrial")

        page.wait_for_function("() => timeTrialActive && currentPackId === 'standard-5x5'", timeout=10000)
        assert page.locator("#timeTrialBanner").is_visible()
        assert (page.locator("#trialBannerScore").text_content() or "").strip() == "0"

        # Hints are blocked during Time Trial mode
        page.click("#btnHint")
        assert page.evaluate("() => activeStepHint === null")

        # Solving a sprint puzzle increments trial score without blocking the board with #solvedBanner
        page.evaluate(
            """() => {
                const lvl = currentLevel();
                for (const ck of Object.keys(lvl.endpoints)) {
                    paths[Number(ck)] = reconstructSolutionPath(lvl, Number(ck));
                }
                moves = Object.keys(lvl.endpoints).length;
                strokes = moves;
                handleLevelSolved();
            }"""
        )
        assert (page.locator("#trialBannerScore").text_content() or "").strip() == "1"
        assert not page.locator("#solvedBanner").is_visible()
        assert page.evaluate("() => getTimeTrialBest(60) === 1")

        # Exiting Time Trial mode hides the banner and restores the pre-trial pack & level
        page.click("#btnExitTimeTrial")
        page.wait_for_function("() => !timeTrialActive && currentPackId === 'kids-4x4' && levelIdx === 1", timeout=5000)
        assert not page.locator("#timeTrialBanner").is_visible()
        assert errors == []
    finally:
        page.context.close()

