"""Story 5.2 phase 1 PROTOTYPE: the short report with a replay per round.

Not part of the pipeline, and removed in phase 2. It stands in for what
phase 2 puts in ``parse`` (the dense read) and ``aggregate`` (the round's
replay in ``report.json``), so that one sample can be looked at first.

    uv run python prototype/replay_sample.py <team> <per_second> <out.html>

Reads the archive named by PAPPASCOUT_ARCHIVE_ROOT: the team's
``report.json`` (schema 22, with the short rounds), the parsed tables of
the shown rounds' demos, and the demos themselves. Prints the measurements
as JSON lines.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path

import polars as pl

from pappascout.adapters.demo_parser import Demoparser2Adapter
from pappascout.archive.paths import parsed_table, report_json
from pappascout.domain.models import load_settings
from pappascout.render.short import render_short_report
from pappascout.stages import archive_paths
from pappascout.stages.parse import resolve_demo
from pappascout.stages.render import read_guide_images, read_report, resolve_team


def _finite(*values: float | None) -> bool:
    return all(v is not None and math.isfinite(v) for v in values)


def _replays(archive, report, per_second: int, tracks_out: Path) -> dict:
    own = set(report.team.lineup_keys)
    shown: dict[str, set[int]] = {}
    for m in report.maps:
        for s in m.short_rounds or []:
            shown.setdefault(s.map_demo_id, set()).add(s.round_no)
    adapter = Demoparser2Adapter()
    replays: dict[tuple[str, int], dict] = {}
    for demo, round_nos in sorted(shown.items()):
        table = lambda name: pl.read_parquet(  # noqa: E731
            archive.resolve(parsed_table(demo, name))
        )
        rounds = (
            table("rounds")
            .filter(pl.col("round_no").is_in(sorted(round_nos)))
            .unique("round_no")
        )
        tick_rate = float(rounds["tick_rate"][0])
        step = int(tick_rate // per_second)
        freeze = dict(zip(rounds["freeze_end_tick"], rounds["round_no"]))
        _, path = resolve_demo(archive, demo)
        started = time.perf_counter()
        tracks, utility = adapter.read_tracks(path, sorted(freeze), step)
        seconds = time.perf_counter() - started
        tracks = tracks.with_columns(
            pl.col("freeze_end_tick").replace_strict(freeze).alias("round_no")
        )
        stored = tracks_out / f"{demo}-{per_second}.parquet"
        tracks.select(
            pl.col("round_no").cast(pl.Int16),
            ((pl.col("tick") - pl.col("freeze_end_tick")) // step)
            .cast(pl.Int16)
            .alias("frame"),
            "player_id",
            pl.col("x").cast(pl.Float32),
            pl.col("y").cast(pl.Float32),
            pl.col("z").cast(pl.Float32),
            "alive",
        ).write_parquet(stored)
        print(
            json.dumps(
                {
                    "demo": demo,
                    "rounds": len(freeze),
                    "read_seconds": round(seconds, 2),
                    "track_rows": tracks.height,
                    "tracks_parquet_bytes": stored.stat().st_size,
                    "utility_rows": utility.height,
                }
            ),
            flush=True,
        )
        identity = {
            (r["round_no"], r["player_id"]): (r["side"], r["lineup_key"] in own)
            for r in table("ticks").iter_rows(named=True)
        }
        deaths = table("deaths")
        for start, round_no in freeze.items():
            rows = tracks.filter(pl.col("freeze_end_tick") == start)
            end_tick = rows["tick"].max()
            end = (end_tick - start) / tick_rate
            frames = (end_tick - start) // step + 1
            players = []
            for (player,), track in rows.sort("tick").group_by(
                "player_id", maintain_order=True
            ):
                who = identity.get((round_no, player))
                if who is None:
                    continue
                positions: list = [None] * frames
                for r in track.iter_rows(named=True):
                    if r["alive"] and _finite(r["x"], r["y"], r["z"]):
                        positions[(r["tick"] - start) // step] = (r["x"], r["y"], r["z"])
                players.append((who[0], who[1], positions))
            grenades = []
            for g in utility.filter(
                pl.col("start_tick").is_between(start, end_tick)
            ).iter_rows(named=True):
                who = identity.get((round_no, g["player_id"]))
                if who is None or not _finite(g["x"], g["y"], g["z"]):
                    continue
                until = (
                    end
                    if g["end_tick"] is None
                    else min(end, (g["end_tick"] - start) / tick_rate)
                )
                grenades.append(
                    (
                        who[0],
                        g["kind"],
                        g["x"],
                        g["y"],
                        g["z"],
                        (g["start_tick"] - start) / tick_rate,
                        until,
                    )
                )
            replays[(demo, round_no)] = {
                "step": 1 / per_second,
                "end": round(end, 2),
                "players": players,
                "deaths": [
                    (
                        d["victim_side"],
                        d["victim_lineup_key"] in own,
                        d["victim_x"],
                        d["victim_y"],
                        d["victim_z"],
                        d["t_s"],
                    )
                    for d in deaths.filter(pl.col("round_no") == round_no).iter_rows(
                        named=True
                    )
                    if d["t_s"] is not None
                    and 0 <= d["t_s"] <= end
                    and d["victim_side"] in ("T", "CT")
                    and _finite(d["victim_x"], d["victim_y"], d["victim_z"])
                ],
                "grenades": grenades,
            }
    return replays


def main(team: str, per_second: int, out: Path) -> None:
    settings = load_settings()
    archive = archive_paths(settings.project)
    team_key = resolve_team(archive, team)
    report = read_report(archive.resolve(report_json(team_key)), team_key)
    images, _, problems = read_guide_images(archive, report)
    assert not problems, problems
    replays = _replays(archive, report, per_second, out.parent)
    page = render_short_report(report, images, replays, per_second)
    assert page is not None
    out.write_text(page, encoding="utf-8")
    blob = json.loads(
        re.search(r"id='replay-data'>(.*?)</script>", page, re.S).group(1)
    )
    sizes = [len(json.dumps(r, separators=(",", ":"))) for r in blob["rounds"]]
    print(
        json.dumps(
            {
                "html_bytes": out.stat().st_size,
                "rounds": len(sizes),
                "replay_json_bytes": sum(sizes),
                "map_images_bytes": sum(len(m) for m in blob["maps"]),
                "per_round_min_median_max": [
                    min(sizes),
                    sorted(sizes)[len(sizes) // 2],
                    max(sizes),
                ],
                "round_seconds": [r["e"] for r in blob["rounds"]],
            }
        )
    )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]))
