"""Optional Rich terminal UI helpers with pure-stdlib fallback."""

from __future__ import annotations

import os
import sys
from typing import Any


def rich_available() -> bool:
    """Return True if optional `rich` is installed and plain CLI mode is not forced."""
    if os.environ.get("OPENFLOW_PLAIN_CLI", "").strip().lower() in ("1", "true", "yes"):
        return False
    try:
        import rich  # noqa: F401

        return True
    except Exception:
        return False


class RichProgressReporter:
    """Live Rich progress bar for level generation when running on a TTY."""

    def __init__(self, target: int, description: str = "Generating", console: Any | None = None) -> None:
        from rich.console import Console
        from rich.progress import (
            BarColumn,
            MofNCompleteColumn,
            Progress,
            SpinnerColumn,
            TaskProgressColumn,
            TextColumn,
            TimeElapsedColumn,
            TimeRemainingColumn,
        )

        self._console = console if console is not None else Console(stderr=True)
        self._progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold cyan]{task.description}"),
            BarColumn(bar_width=24),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TextColumn("[dim]{task.fields[stats]}"),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            console=self._console,
            transient=False,
        )
        self._task_id = self._progress.add_task(description, total=max(1, target), stats="")
        self._started = False

    def start(self) -> None:
        if not self._started:
            self._progress.start()
            self._started = True

    def update(
        self,
        *,
        accepted: int,
        rate: float,
        total_rolls: int,
        cache_hits: int,
        cache_streak: int,
        part_fail: int,
        rejected: int,
        orbit_dup: int,
    ) -> None:
        if not self._started:
            self.start()
        stats = (
            f"{rate:4.1f}/s | rolls={total_rolls:,} hits={cache_hits:,} "
            f"streak={cache_streak} fail={part_fail} rej={rejected} dup={orbit_dup}"
        )
        self._progress.update(self._task_id, completed=accepted, stats=stats)

    def close(self) -> None:
        if self._started:
            self._progress.stop()
            self._started = False


def render_audit_report(res: dict[str, Any], console: Any | None = None) -> bool:
    """Render an audit_levels() summary using Rich if available and interactive.

    Returns True if rendered with Rich, or False when caller should print plain text.
    """
    if not rich_available():
        return False
    if console is None and not sys.stdout.isatty():
        return False

    from rich.console import Console
    from rich.table import Table

    con = console if console is not None else Console()
    table = Table(title="OpenFlow Pack Audit", show_header=True, header_style="bold cyan")
    table.add_column("Metric", style="bold")
    table.add_column("Value")

    table.add_row("Total audited", f"{res['total']} (by size: {res['by_size']})")
    if res.get("by_colors"):
        table.add_row("By color count", str(res["by_colors"]))
    table.add_row("Unique exact", f"{res['unique_exact']} (dups: {res['dup_exact']})")
    table.add_row("Unique color-relabeled", f"{res['unique_color']} (extra dups: {res['dup_color']})")
    table.add_row("Unique D4 + color orbits", f"{res['unique_d4']} (extra dups: {res['dup_d4']})")
    table.add_row(
        "Rules",
        f"fill_all={res['fill_all_count']}/{res['total']} | no_self_touch={res['forbid_self_touch_count']}/{res['total']}",
    )
    feats: list[str] = []
    if res.get("wall_levels"):
        feats.append(f"walls={res['wall_levels']} (avg {res['wall_avg']:.1f})")
    if res.get("warp_levels"):
        feats.append(f"warps={res['warp_levels']} (avg {res['warp_avg']:.1f})")
    if res.get("link_levels"):
        feats.append(f"links={res['link_levels']} (avg {res['link_avg']:.1f})")
    if res.get("bridge_levels"):
        feats.append(f"bridges={res['bridge_levels']} (avg {res['bridge_avg']:.1f})")
    if feats:
        table.add_row("Features", " | ".join(feats))
    if res.get("sol_present"):
        table.add_row(
            "Solutions",
            f"unique={res['unique_sol']} multi={res['multi_sol']} | avg_empty={res['avg_empty']:.2f}",
        )
    if res.get("avg_turns") is not None or res.get("avg_solver_nodes") is not None:
        m_parts: list[str] = []
        if res.get("avg_turns") is not None:
            m_parts.append(f"avg_turns={res['avg_turns']:.1f}")
        if res.get("avg_solver_nodes") is not None:
            m_parts.append(f"avg_solver_nodes={res['avg_solver_nodes']:.0f}")
        table.add_row("Metrics", " | ".join(m_parts))
    if res.get("total"):
        table.add_row("Avg fun score", f"{res['avg_fun_score']:.2f}")

    con.print(table)
    return True
