"""``short-report`` -- the short report for people (Story 5.1, phase 1).

**A prototype, and it breaks one rule on purpose.** ``render`` computes
nothing and reads ``report.json`` only; this stage reads the team's
``report.json`` for the maps, their dates and the team's name, and then
reads the parsed tables again for what ``report.json`` does not hold: the
picture's positions (both teams), and the route and the utility of every
force, eco and default round, not only the pistol's. Phase 2 moves that
computation into ``aggregate`` (``report.json`` carrying the short rounds)
so that ``render`` keeps its rule; see the design document.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from pappascout.archive.atomic_write import atomic_write_text
from pappascout.archive.paths import ArchivePaths, report_json
from pappascout.domain.models import Settings, load_callouts
from pappascout.domain.schemas import CLASSIFIED, DEATHS, EVENTS, TICKS
from pappascout.domain.short_report import short_rounds_for
from pappascout.render.short import render_short_report
from pappascout.stages import aggregate as aggregate_stage
from pappascout.stages import render as render_stage

__all__ = ["run"]


def run(settings: Settings, archive: ArchivePaths, team: str | None, out: Path) -> Path:
    """Write the team's short report as one HTML file at ``out``."""
    team_key = render_stage.resolve_team(archive, team)
    report = render_stage.read_report(archive.resolve(report_json(team_key)), team_key)
    sources = aggregate_stage.collect_team(archive, team_key, settings.thresholds)
    callouts = load_callouts(settings.league.map_pool)
    lineup_of = {demo: lineup for lineup, demo in sources.demos}

    blocks: dict[str, Any] = {}
    for map_report in report.maps:
        demos = [p.map_demo_id for p in map_report.played_maps]
        tables = {
            name: pl.concat(
                [
                    aggregate_stage._read_parsed(archive, demo, name, schema)
                    for demo in demos
                ]
            ).to_dicts()
            for name, schema in (
                ("ticks", TICKS),
                ("events", EVENTS),
                ("deaths", DEATHS),
            )
        }
        rows = pl.concat(
            [
                aggregate_stage._read_classified(archive, lineup_of[demo], demo)
                for demo in demos
            ]
        ).select(list(CLASSIFIED)).to_dicts()
        blocks[map_report.map_name] = short_rounds_for(
            rows,
            tables["ticks"],
            tables["events"],
            tables["deaths"],
            sources.lineup_keys,
            {demo: place for place, demo in enumerate(demos)},
            callouts.get(map_report.map_name),
        )

    html = render_short_report(
        report, blocks, callouts, archive.resolve(Path("callouts"))
    )
    atomic_write_text(out, html)
    return out
