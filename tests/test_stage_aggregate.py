"""``stages.aggregate`` -- the stage's tests.

The stage does not read the demo, so its whole logic -- collecting the team,
reading the tables, the atomic write, the manifest and the skip -- is tested
with hand-built tables in a temporary archive. The only tests that need a demo
are the regressions at the end, and they skip themselves cleanly.
"""

from __future__ import annotations

import json
import re
from datetime import date
from collections.abc import Sequence
from pathlib import Path
from time import sleep

import polars as pl
import pytest

from conftest import (
    LEAGUE_DEMOS,
    REAL_SETTINGS,
    SITE_CLOUD,
    has_temp_leftovers,
    require_demo,
)
from pappascout.archive.manifest import Manifest, ManifestInput
from pappascout.archive.paths import ArchivePaths
from pappascout.cli import _render_aggregate
from pappascout.domain.models import load_callouts, load_settings
from pappascout.domain.report import Report
from pappascout.domain.schemas import ARMORED_COLUMN, BURSTS, TRACKS

SRC = Path(__file__).resolve().parents[1] / "src" / "pappascout"

#: The fields the stage reads from its settings sections. Read from the
#: source, so that the hashed list cannot go stale silently.
THRESHOLD_READ = r"\bthresholds\.([a-z_]+)"
LEAGUE_READ = r"\bleague\.([a-z_]+)"
from pappascout.errors import AggregateError, PappascoutError, SchemaError
from pappascout.stages import aggregate as aggregate_stage
from pappascout.stages.aggregate import TeamSources, collect_team
from test_aggregate import (
    OPPONENT,
    OPPONENT_CLAN,
    TEAM,
    TEAM_CLAN,
    aggregate_settings,
    callouts_frame,
    classified_frame,
    classified_row,
    death_row,
    deaths_frame,
    event_rows,
    events_frame,
    lineup_row,
    lineups_frame,
    match_frame,
    report_for,
    round_row,
    rounds_frame,
    tick_row,
    ticks_frame,
    thresholds,
)


# --- Building the archive -------------------------------------------------------


def build_archive(
    tmp_path: Path,
    demos: dict[str, str],
    *,
    rounds: int = 2,
    players: int = 5,
    write_parsed: bool = True,
    write_manifest: bool = True,
    opponent_players: int = 5,
    clan: str | None = TEAM_CLAN,
    clan_by_demo: dict[str, str | None] | None = None,
    player_names: bool = True,
    bench_player: str | None = None,
    map_names: dict[str, str | None] | None = None,
    callouts: dict[str, Sequence[tuple[str, int, int, int]]] | None = None,
    is_league: dict[str, bool | None] | None = None,
    roster_class: dict[str, str | None] | None = None,
) -> ArchivePaths:
    """Build an archive that holds the given demos under the given lineups.

    Args:
        demos: ``map_demo_id -> lineup_key``.
        rounds: Rounds per demo.
        players: The number of the subject team's players in the sample point
            table.
        write_parsed: Whether the ``parsed/`` tables are written. ``False``
            produces a missing demo.
        write_manifest: Whether the classification's manifest is written.
        opponent_players: The number of the opponent's players; their rows must
            not end up in the report.
        clan: The subject team's clan name in the lineups table. ``None`` = the
            name was not observed, and the report then has to speak of the id.
        clan_by_demo: A per-demo exception to ``clan`` -- for building a name
            conflict.
        player_names: Whether names are written for the players. ``False``
            leaves them empty, and the roster then holds the SteamID alone.
        bench_player: A player who is **only in the lineups table** and on not
            one sample point. Exactly such a player would disappear if the
            lineups were read from the ``ticks`` table -- and that is the whole
            reason they are read from the ``lineups`` table.
        map_names: ``map_demo_id -> the map's name in the header``. The default
            is that there is no name in the header (``None``), and the name is
            then inferred from the id as it was before Story 2.11 -- so the old
            tests still measure the inference and the new ones the observation.
        callouts: ``map_demo_id -> the point cloud's cells``. The default is an
            **empty cloud**, so no site groups are obtained and the stack rule
            stays silent -- so the old tests still measure what they measured
            before Story 2.14. A cell is ``(area, cell_x, cell_y, cell_z)``.
        is_league: ``map_demo_id -> is_league``. The default is ``None``, that
            is, **the state of a hand-imported demo**, so the sample is in the
            ``unknown`` bucket as it was before Story 3.8 -- so the old tests
            still measure what they measured. The value is per demo, because it
            describes the match and not the round.
        roster_class: ``map_demo_id -> roster_class``. Same contract as
            ``is_league`` and for the same reason: the default ``None`` is the
            state of the archive, and the value describes the map rather than
            the round, so it is written onto every round of the demo.
    """
    archive = ArchivePaths(root=tmp_path / "arkisto")
    for demo, lineup in demos.items():
        classified = classified_frame(
            [
                classified_row(
                    demo,
                    n,
                    round_type="pistol" if n == 1 else "full",
                    is_league=(is_league or {}).get(demo),
                    roster_class=(roster_class or {}).get(demo),
                )
                for n in range(1, rounds + 1)
            ]
        )
        path = archive.classified(lineup, demo)
        path.parent.mkdir(parents=True, exist_ok=True)
        classified.write_parquet(path)

        if write_manifest:
            Manifest.new(
                result_id=f"classified/{lineup}/{demo}",
                stage="classify",
                params_hash="hash",
                inputs=[ManifestInput(result_id=f"parsed/{demo}", sha256="x")],
                outputs=(f"classified/{lineup}/{demo}.parquet",),
            ).write(archive.classified_manifest(lineup, demo))

        if not write_parsed:
            continue
        ticks = ticks_frame(
            [
                tick_row(demo, n, f"{lineup}-p{i}", "BombsiteA", lineup=lineup)
                for n in range(1, rounds + 1)
                for i in range(players)
            ]
            + [
                tick_row(
                    demo,
                    n,
                    f"{OPPONENT}-p{i}",
                    "BombsiteB",
                    lineup=OPPONENT,
                    side="CT",
                )
                for n in range(1, rounds + 1)
                for i in range(opponent_players)
            ]
        )
        events = events_frame(
            event_rows(demo, 1, 0, "smoke", lineup=lineup)
            + event_rows(demo, 1, 1, "he", lineup=OPPONENT, side="CT")
        )
        # Two deaths on round 1: one for our own player (an own death) and one
        # for the opponent (an own kill). Both are needed, because the stage
        # filters over two different columns -- with one row the other filter
        # would be left unverified.
        deaths = deaths_frame(
            [
                death_row(
                    demo,
                    1,
                    victim=f"{lineup}-p0",
                    victim_lineup=lineup,
                    attacker=f"{OPPONENT}-p0",
                    attacker_lineup=OPPONENT,
                ),
                death_row(
                    demo,
                    1,
                    victim=f"{OPPONENT}-p1",
                    victim_lineup=OPPONENT,
                    victim_side="CT",
                    victim_area="BombsiteB",
                    attacker=f"{lineup}-p1",
                    attacker_lineup=lineup,
                    attacker_side="T",
                    attacker_area="Middle",
                    t_s=30.0,
                ),
            ]
        )
        # The rounds table: two rows per round, one for each team -- as parse
        # writes it. Only the armour counter is read from here, but both rows
        # are present so that the lineup filter is really under test.
        rounds_table = rounds_frame(
            [
                round_row(demo, n, lineup=lineup, side="T", armored=5)
                for n in range(1, rounds + 1)
            ]
            + [
                round_row(demo, n, lineup=OPPONENT, side="CT", armored=0)
                for n in range(1, rounds + 1)
            ]
        )
        demo_clan = (clan_by_demo or {}).get(demo, clan)
        lineups = lineups_frame(
            [
                lineup_row(
                    demo,
                    f"{lineup}-p{i}",
                    lineup=lineup,
                    player_name=f"nimi{i}" if player_names else None,
                    clan_name=demo_clan,
                )
                for i in range(players)
            ]
            + (
                [
                    lineup_row(
                        demo,
                        bench_player,
                        lineup=lineup,
                        player_name="penkki" if player_names else None,
                        clan_name=demo_clan,
                    )
                ]
                if bench_player
                else []
            )
            + [
                lineup_row(
                    demo,
                    f"{OPPONENT}-p{i}",
                    lineup=OPPONENT,
                    player_name=f"vastus{i}" if player_names else None,
                    clan_name=OPPONENT_CLAN,
                )
                for i in range(opponent_players)
            ]
        )
        ticks_path = archive.parsed_table(demo, "ticks")
        ticks_path.parent.mkdir(parents=True, exist_ok=True)
        ticks.write_parquet(ticks_path)
        events.write_parquet(archive.parsed_table(demo, "events"))
        lineups.write_parquet(archive.parsed_table(demo, "lineups"))
        deaths.write_parquet(archive.parsed_table(demo, "deaths"))
        rounds_table.write_parquet(archive.parsed_table(demo, "rounds"))
        match_frame(demo, (map_names or {}).get(demo)).write_parquet(
            archive.parsed_table(demo, "match")
        )
        callouts_frame(demo, (callouts or {}).get(demo, ())).write_parquet(
            archive.parsed_table(demo, "callouts")
        )
        # Story 5.2: two steps of the replay's track for every player of the
        # tick rows above, and no burst.
        pl.DataFrame(
            [
                {
                    **{k: row[k] for k in ("map_demo_id", "round_raw", "round_no")},
                    **{k: row[k] for k in ("player_id", "lineup_key", "side")},
                    "t_s": t_s,
                    "x": row["x"],
                    "y": row["y"],
                    "z": row["z"],
                    "is_alive": True,
                }
                for row in ticks.unique(["round_no", "player_id"]).iter_rows(
                    named=True
                )
                for t_s in (0.0, 0.25)
            ],
            schema=TRACKS,
            orient="row",
        ).write_parquet(archive.parsed_table(demo, "tracks"))
        pl.DataFrame(schema=BURSTS).write_parquet(
            archive.parsed_table(demo, "bursts")
        )
    return archive


def run(archive: ArchivePaths, team: str | None = TEAM, **kwargs):
    kwargs.setdefault("aggregate_settings", aggregate_settings())
    return aggregate_stage.run(thresholds(), _league(), archive, team, **kwargs)


def _league():
    """The ``[league]`` section from the real settings file, with no archive."""
    from conftest import REAL_SETTINGS

    return load_settings(REAL_SETTINGS, env_files=()).league


def read_report(archive: ArchivePaths, team: str = TEAM) -> Report:
    return Report.model_validate_json(
        archive.report_json(team).read_text(encoding="utf-8")
    )


# --- A basic run ----------------------------------------------------------------


def test_one_demo_produces_a_report_that_validates(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    result = run(archive)

    assert result.stage == "aggregate"
    assert result.unit == TEAM
    assert result.status == "ok"
    assert not result.skipped
    assert [str(p) for p in result.outputs] == [f"aggregates/{TEAM}/report.json"]

    report = read_report(archive)
    assert report.team.key == TEAM
    assert report.sample.demos == 1
    assert [m.map_name for m in report.maps] == ["de_nuke"]


def test_four_demos_of_the_same_team_become_one_report(tmp_path: Path) -> None:
    archive = build_archive(
        tmp_path,
        {
            "Ancient_vs_a": TEAM,
            "Anubis_vs_b": TEAM,
            "inferno_vs_c": TEAM,
            "Nuke_vs_d": TEAM,
        },
    )
    run(archive)
    report = read_report(archive)
    assert report.sample.demos == 4
    assert sorted(m.map_name for m in report.maps) == [
        "de_ancient",
        "de_anubis",
        "de_inferno",
        "de_nuke",
    ]
    assert report.sample.rounds == sum(m.sample.rounds for m in report.maps)


def shipped_callout(map_name: str, area: str) -> str:
    """The shipped table's name for a game area -- what the stage counts a
    statistic under since Story 4.15 -- read from ``callouts.toml`` rather
    than copied, so these tests about filtering do not pin a name."""
    table = load_callouts(
        load_settings(REAL_SETTINGS, env_files=()).league.map_pool
    )
    callout = table[map_name][area].callout
    assert callout is not None, f"{map_name}.{area} has no callout"
    return callout


def test_the_opponents_rows_are_filtered_out(tmp_path: Path) -> None:
    """The opponent's sample points and grenades do not belong in this report."""
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM}, players=3, opponent_players=5
    )
    run(archive)
    report = read_report(archive)
    position = report.maps[0].sides[0].round_types[0].positions[0]
    assert {a.area for a in position.areas} == {
        shipped_callout("de_nuke", "BombsiteA")
    }
    types = {
        c.grenade_type
        for rt in report.maps[0].sides[0].round_types
        for c in rt.utility_counts
    }
    assert types == {"smoke"}


def test_lineups_of_the_same_team_are_joined(tmp_path: Path) -> None:
    """One substitution produces a new lineup key; the demo must not vanish."""
    other = "cccccccccccccccc"
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    # A second lineup that shares three players with the first.
    extra = build_archive(tmp_path / "toinen", {"Anubis_vs_b": other})
    for src in (extra.root / "classified").rglob("*"):
        if src.is_file():
            dst = archive.root / src.relative_to(extra.root)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
    for src in (extra.root / "parsed").rglob("*.parquet"):
        dst = archive.root / src.relative_to(extra.root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    # Write the second demo's sample points so that three players are the same.
    shared = ticks_frame(
        [
            tick_row("Anubis_vs_b", n, f"{TEAM}-p{i}", "BombsiteA", lineup=other)
            for n in range(1, 3)
            for i in range(3)
        ]
        + [
            tick_row("Anubis_vs_b", n, f"{other}-p{i}", "BombsiteA", lineup=other)
            for n in range(1, 3)
            for i in range(3, 5)
        ]
    )
    shared.write_parquet(archive.parsed_table("Anubis_vs_b", "ticks"))
    # Team identity is read from the lineups table (Story 2.6), so the shared
    # players have to be written there -- not into the sample points alone.
    lineups_frame(
        [
            lineup_row(
                "Anubis_vs_b",
                f"{TEAM}-p{i}",
                lineup=other,
                player_name=f"nimi{i}",
            )
            for i in range(3)
        ]
        + [
            lineup_row(
                "Anubis_vs_b",
                f"{other}-p{i}",
                lineup=other,
                player_name=f"nimi{i}",
            )
            for i in range(3, 5)
        ]
    ).write_parquet(archive.parsed_table("Anubis_vs_b", "lineups"))

    run(archive)
    report = read_report(archive)
    assert sorted(report.team.lineup_keys) == sorted([TEAM, other])
    assert report.sample.demos == 2
    assert len(report.maps) == 2


def test_a_demo_without_parsed_tables_is_reported_missing(tmp_path: Path) -> None:
    """A missing demo does not stop the run and does not vanish silently."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    broken = build_archive(
        tmp_path / "rikki", {"Anubis_vs_b": TEAM}, write_parsed=False
    )
    for src in (broken.root / "classified").rglob("*"):
        if src.is_file():
            dst = archive.root / src.relative_to(broken.root)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    result = run(archive)
    assert result.status == "ok"
    report = read_report(archive)
    assert [m.match for m in report.missing_demos] == ["Anubis_vs_b"]
    # ``_demo_unusable`` returns the **first** missing table, and the order of
    # the list is part of the contract the user sees. The claim names the table
    # and does not settle for some absence being mentioned: a general claim
    # would pass even if a table disappeared from the list.
    assert "rounds.parquet" in report.missing_demos[0].reason
    assert report.sample.demos == 1


@pytest.mark.parametrize(
    "table",
    [
        "rounds",
        "ticks",
        "events",
        "lineups",
        "deaths",
        "match",
        "callouts",
    ],
)
def test_each_required_parsed_table_is_guarded_on_its_own(
    tmp_path: Path, table: str
) -> None:
    """Each of the seven required tables is named when it is absent. The
    replay's two are not required (the next test).

    One shared test that removes a single table leaves the rest unguarded:
    ``_demo_unusable`` returns the first absence, so a table near the head of
    the list hides every one after it. Verified by removing ``"ticks"`` from
    the list -- the whole suite passed.

    **The list has to hold every name the guard holds.** It fell one short
    from Story 2.14 until 2026-09-10: ``callouts`` was added to
    ``_demo_unusable`` and not here, and being last in the guard's tuple it
    was the member every other absence hid. It was not unguarded --
    :func:`test_a_demo_without_the_callouts_table_is_reported_missing` makes
    the same absence its subject -- but the list is what a reader compares
    against the guard by eye, and a list that is a member short reads as a
    guard that is a member short.
    """
    archive = build_archive(
        tmp_path, {"Ancient_vs_a": TEAM, "Nuke_vs_b": TEAM}
    )
    archive.parsed_table("Nuke_vs_b", table).unlink()

    run(archive)
    report = read_report(archive)
    assert [m.match for m in report.missing_demos] == ["Nuke_vs_b"]
    assert f"{table}.parquet" in report.missing_demos[0].reason
    assert [m.map_name for m in report.maps] == ["de_ancient"]


@pytest.mark.parametrize("table", ["tracks", "bursts"])
def test_a_demo_parsed_before_the_replay_loses_only_its_replays(
    tmp_path: Path, table: str
) -> None:
    """Story 5.2: a demo with no ``tracks`` or no ``bursts`` (parsed before
    them) stays in the sample with every other number; its shown rounds have
    no replay -- not one with its grenades missing -- and the run names it.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM, "Nuke_vs_b": TEAM})
    archive.parsed_table("Nuke_vs_b", table).unlink()

    result = run(archive)
    report = read_report(archive)
    assert report.missing_demos == []
    assert report.sample.demos == 2
    shown = {
        r.map_demo_id: r.replay
        for m in report.maps
        for r in m.short_rounds or []
    }
    assert shown["Nuke_vs_b"] is None and shown["Ancient_vs_a"] is not None
    # The archive holds no demo to parse again: the line names both causes
    # and gives no command.
    assert result.stats["demos_without_replay"] == [
        {"map_demo_id": "Nuke_vs_b", "cause": "no_tables", "command": None}
    ]
    text = _render_aggregate(result)
    assert "No replay" in text and "Nuke_vs_b" in text
    assert "parsed before the replay's tables" in text
    assert "no track was parsed" not in text
    assert "cannot be parsed again" in text and "pappascout parse" not in text
    # With its demo in the archive, the command -- and no --force: the parse
    # hash already parses it again.
    demo = archive.import_dir() / "Nuke_vs_b.dem"
    demo.parent.mkdir(parents=True, exist_ok=True)
    demo.write_bytes(b"demo")
    text = _render_aggregate(run(archive))
    assert "Parse it again: uv run pappascout parse Nuke_vs_b" in text
    assert "--force" not in text


def test_a_round_with_no_track_says_so_and_offers_no_command(tmp_path: Path) -> None:
    """The replay's tables are there but hold no track for the shown rounds:
    parsing again would not mend it, so the line gives no command, even
    with the demo in the archive."""
    archive = build_archive(tmp_path, {"Nuke_vs_b": TEAM})
    empty = pl.DataFrame(schema=TRACKS)
    empty.write_parquet(archive.parsed_table("Nuke_vs_b", "tracks"))
    demo = archive.import_dir() / "Nuke_vs_b.dem"
    demo.parent.mkdir(parents=True, exist_ok=True)
    demo.write_bytes(b"demo")

    result = run(archive)
    assert result.stats["demos_without_replay"] == [
        {"map_demo_id": "Nuke_vs_b", "cause": "no_track", "command": None}
    ]
    text = _render_aggregate(result)
    assert "no track was parsed for those rounds" in text
    assert "pappascout parse" not in text and "parsed before" not in text


def test_no_usable_demo_is_an_error_that_names_the_reason(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, write_parsed=False)
    # The sample point table is still needed to read the lineup, so collecting
    # already fails on it.
    with pytest.raises(PappascoutError, match="could not be read: the lineups"):
        run(archive)


def test_missing_classify_manifest_moves_the_demo_to_missing(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    extra = build_archive(
        tmp_path / "ilman", {"Anubis_vs_b": TEAM}, write_manifest=False
    )
    for sub in ("classified", "parsed"):
        for src in (extra.root / sub).rglob("*"):
            if src.is_file():
                dst = archive.root / src.relative_to(extra.root)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())

    run(archive)
    report = read_report(archive)
    assert [m.match for m in report.missing_demos] == ["Anubis_vs_b"]
    assert "manifest" in report.missing_demos[0].reason.lower()


# --- Choosing the team ----------------------------------------------------------


def test_a_prefix_is_enough_to_name_the_team(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    assert aggregate_stage.resolve_team(archive, TEAM[:6]) == TEAM


def test_missing_team_lists_the_alternatives(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    with pytest.raises(PappascoutError, match="archive's classified teams"):
        run(archive, team=None)


def test_an_unknown_team_is_named_in_the_error(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    with pytest.raises(PappascoutError, match="matches no team at all"):
        run(archive, team="zzzz")


def test_an_empty_archive_says_what_to_run_first(tmp_path: Path) -> None:
    archive = ArchivePaths(root=tmp_path / "tyhja")
    with pytest.raises(PappascoutError, match="classify"):
        run(archive)


def test_team_keys_lists_only_directories_with_results(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    (archive.root / "classified" / "tyhja").mkdir(parents=True)
    assert aggregate_stage.team_keys(archive) == [TEAM]


# --- The manifest and the skip --------------------------------------------------


def test_a_second_run_is_skipped_and_reports_the_same_numbers(
    tmp_path: Path,
) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    first = run(archive)
    second = run(archive)
    assert not first.skipped
    assert second.skipped
    assert second.stats["rounds"] == first.stats["rounds"]
    assert second.stats["maps"] == first.stats["maps"]


def test_force_runs_again_even_when_the_manifest_matches(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    assert not run(archive, force=True).skipped


def test_a_changed_classify_result_invalidates_the_report(tmp_path: Path) -> None:
    """The input's id is from the manifest's content, not from a file hash."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    Manifest.new(
        result_id=f"classified/{TEAM}/Nuke_vs_a",
        stage="classify",
        params_hash="toinen-hash",
        inputs=[ManifestInput(result_id="parsed/Nuke_vs_a", sha256="x")],
        outputs=(f"classified/{TEAM}/Nuke_vs_a.parquet",),
    ).write(archive.classified_manifest(TEAM, "Nuke_vs_a"))
    assert not run(archive).skipped


def test_a_deleted_report_is_written_again(tmp_path: Path) -> None:
    """A synchronised folder: the small manifest syncs before the result."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    archive.report_json(TEAM).unlink()
    assert not run(archive).skipped
    assert archive.report_json(TEAM).is_file()


def test_a_report_from_an_older_schema_is_written_again(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    archive.report_json(TEAM).write_text('{"vanha": true}', encoding="utf-8")
    assert not run(archive).skipped
    assert read_report(archive).sample.demos == 1


def test_the_manifest_records_every_demo_as_an_input(tmp_path: Path) -> None:
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM, "Anubis_vs_b": TEAM}
    )
    run(archive)
    manifest = Manifest.read(archive.report_manifest(TEAM))
    assert manifest.stage == "aggregate"
    assert sorted(i.result_id for i in manifest.inputs) == [
        f"classified/{TEAM}/Anubis_vs_b",
        f"classified/{TEAM}/Nuke_vs_a",
        # The match index reading is an input too (Story 4.9, widened in 4.10
        # to each own match's date and opponent). It is outside the
        # ``classified/`` namespace on purpose, so the two kinds cannot be
        # confused when a manifest is read back.
        aggregate_stage.match_index_input_id(),
    ]
    assert manifest.tool_versions == {}


def test_thresholds_change_the_params_hash(tmp_path: Path) -> None:
    """Adjusting the thresholds re-runs the aggregation but not the parsing."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    before = Manifest.read(archive.report_manifest(TEAM)).params_hash
    aggregate_stage.run(
        thresholds(small_sample_rounds=9),
        _league(),
        archive,
        TEAM,
        aggregate_settings=aggregate_settings(),
    )
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash != before


# --- The write ------------------------------------------------------------------


def test_the_write_leaves_no_temporary_files(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    assert not has_temp_leftovers(archive.root)


def test_the_report_is_valid_utf8_json(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    # A literal and not the constant: comparing against the constant would be
    # a tautology -- the code wrote the value from that very constant. When the
    # version rises, this line MUST fail, so that the rise is deliberate.
    assert data["schema_version"] == "25.0.0"
    assert data["team"]["roster_source"] == "lineups"


def test_the_written_report_carries_every_groups_record(tmp_path: Path) -> None:
    """The record reaches ``report.json`` and not only the model (Story 4.8).

    The stage's own file is the contract between ``aggregate`` and ``render``,
    and it is the one place a field can be lost between them: the model is
    built in memory, dumped, and read back by a different process. Asserted on
    the JSON rather than on the returned object for that reason.

    The numbers are checked against the file's **own** sample and not against
    a copied table -- the fixture's rounds are synthetic, and a hand-written
    pair here would say nothing about the archive.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    groups = [
        round_type
        for map_report in data["maps"]
        for side in map_report["sides"]
        for round_type in side["round_types"]
    ]
    assert groups
    for group in groups:
        record = group["record"]
        assert set(record) == {"wins", "losses", "unknown"}
        total = record["wins"] + record["losses"] + record["unknown"]
        assert total == group["sample"]["rounds"], group["round_type"]


def test_a_corrupt_classified_table_is_named(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    pl.DataFrame({"vaara": [1]}).write_parquet(
        archive.classified(TEAM, "Nuke_vs_a")
    )
    with pytest.raises(SchemaError, match="classify"):
        run(archive)


# --- The review's findings ------------------------------------------------------


def test_a_report_that_no_longer_passes_the_sample_check_is_written_again(
    tmp_path: Path,
) -> None:
    """A sum error is an AggregateError and not a ValueError.

    An old ``report.json`` that no longer passes the sum validators must not
    break the skip branch for ever -- the stage writes a new one in its place.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    broken = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    broken["sample"]["rounds"] = 999
    broken["sample"]["unknown"]["rounds"] = 999
    archive.report_json(TEAM).write_text(
        json.dumps(broken, ensure_ascii=False), encoding="utf-8"
    )
    with pytest.raises(AggregateError):
        Report.model_validate(broken)

    result = run(archive)
    assert not result.skipped
    assert read_report(archive).sample.rounds == 2


def test_a_report_from_a_foreign_schema_version_is_written_again(
    tmp_path: Path,
) -> None:
    """The schema version has to be compared, as ``Manifest`` does.

    An old file can validate field by field and still mean something else;
    without the comparison the skip would return its figures as this run's
    result.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    stale = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    stale["schema_version"] = "0.1.0"
    stale["unclassified_rounds"] = 999
    archive.report_json(TEAM).write_text(
        json.dumps(stale, ensure_ascii=False), encoding="utf-8"
    )

    result = run(archive)
    assert not result.skipped
    assert result.stats["unclassified"] == 0
    assert read_report(archive).schema_version == "25.0.0"


def test_the_real_stats_render_without_a_key_error(tmp_path: Path) -> None:
    """No other test watches over the contract between the stage and the output.

    Every CLI test builds the stats by hand and every stage test compares the
    producer against itself, so renaming a key would pass with a green suite
    and fail only on a real run.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM, "Anubis_vs_b": TEAM})
    text = _render_aggregate(run(archive))
    assert "Sample" in text
    assert "de_nuke" in text and "de_anubis" in text
    assert _render_aggregate(run(archive)).startswith("Skipped:")


def test_the_summary_reports_the_roster_size(tmp_path: Path) -> None:
    """The roster line was in the output without a test."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, players=5)
    assert "5 players observed" in _render_aggregate(run(archive))


def test_a_lineup_that_cannot_be_read_at_all_is_still_reported(
    tmp_path: Path,
) -> None:
    """A lineup that cannot be joined must not vanish without trace."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    orphan = build_archive(
        tmp_path / "orpo", {"Anubis_vs_b": "cccccccccccccccc"}, write_parsed=False
    )
    for src in (orphan.root / "classified").rglob("*"):
        if src.is_file():
            dst = archive.root / src.relative_to(orphan.root)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    run(archive)
    report = read_report(archive)
    assert [m.match for m in report.missing_demos] == ["Anubis_vs_b"]
    assert "not known whether the demo belongs to this team" in (
        report.missing_demos[0].reason
    )


def test_many_teams_in_the_archive_do_not_confuse_the_identity(
    tmp_path: Path,
) -> None:
    """Identity is settled against every lineup.

    The archive holds four teams, of which no other shares players with the
    subject -- so the join must not drag them along.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    for index, name in enumerate(("Anubis_vs_b", "inferno_vs_c", "Ancient_vs_d")):
        other = chr(ord("c") + index) * 16
        extra = build_archive(tmp_path / ("muu" + str(index)), {name: other})
        for sub in ("classified", "parsed"):
            for src in (extra.root / sub).rglob("*"):
                if src.is_file():
                    dst = archive.root / src.relative_to(extra.root)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(src.read_bytes())

    assert len(aggregate_stage.team_keys(archive)) == 4
    run(archive)
    report = read_report(archive)
    assert report.team.lineup_keys == [TEAM]
    assert report.sample.demos == 1
    assert report.missing_demos == []


def test_the_report_names_the_thresholds_the_rounds_were_classified_with(
    tmp_path: Path,
) -> None:
    """The classification's thresholds are read from the table, not the settings."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    report = read_report(archive)
    assert report.classify_thresholds["full_equip_min"] == 4000
    assert report.thresholds_used["aggregate"]["utility_seconds_buckets"] == [
        5.0,
        10.0,
        20.0,
    ]


def test_an_unrelated_threshold_does_not_invalidate_the_report(
    tmp_path: Path,
) -> None:
    """A parameter hash only of what changes this stage's result."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    before = Manifest.read(archive.report_manifest(TEAM)).params_hash
    aggregate_stage.run(
        thresholds(full_equip_min=4500),
        _league(),
        archive,
        TEAM,
        aggregate_settings=aggregate_settings(),
    )
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash == before


def test_the_time_windows_do_change_the_params_hash(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    before = Manifest.read(archive.report_manifest(TEAM)).params_hash
    aggregate_stage.run(
        thresholds(),
        _league(),
        archive,
        TEAM,
        aggregate_settings=aggregate_settings(utility_seconds_buckets=[7.0]),
    )
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash != before


def test_every_setting_the_stage_reads_is_in_the_params_hash() -> None:
    """A named list must not go stale silently.

    Which ``thresholds.`` and ``league.`` fields the stage and its domain
    functions read is taken from the source and compared against the hashed
    list. If somebody adds a new field that is read but not to the hash, the
    report would stay stale without anything saying so.
    """
    source = "".join(
        (SRC / name).read_text(encoding="utf-8")
        for name in ("stages/aggregate.py", "domain/aggregate.py")
    )
    ignore = {"model_dump"}
    read = set(re.findall(THRESHOLD_READ, source)) - ignore
    # Equality, not a subset. A hashed-but-unread key would re-aggregate every
    # report for a value the stage never looks at -- "the same work done
    # twice", which HASHED_THRESHOLD_KEYS's own docstring names as the cost --
    # and the completeness guard would then force a runtime case for it that
    # passes vacuously, blessing the stale key. Measured 2026-09-12: the two
    # sets are equal, 11 and 11.
    assert read == set(aggregate_stage.HASHED_THRESHOLD_KEYS), read
    league_read = set(re.findall(LEAGUE_READ, source)) - ignore
    assert league_read <= set(aggregate_stage.HASHED_LEAGUE_KEYS), league_read


def test_the_manifest_fingerprint_ignores_only_the_timestamp() -> None:
    """The contract "the moment of creation is left out" was only tested indirectly."""

    def make(params_hash: str = "h") -> Manifest:
        return Manifest.new(
            result_id="classified/x/y",
            stage="classify",
            params_hash=params_hash,
            inputs=[ManifestInput(result_id="parsed/y", sha256="s")],
            outputs=("classified/x/y.parquet",),
        )

    first = make()
    sleep(0.002)
    second = make()
    assert first.created_at != second.created_at
    assert first.fingerprint() == second.fingerprint()
    assert make("toinen").fingerprint() != first.fingerprint()


def test_a_table_written_with_a_different_column_order_still_reads(
    tmp_path: Path,
) -> None:
    """Column order is not part of the contract, but ``pl.concat`` cares.

    ``validate`` accepts any order -- the contract is about names and types --
    so an archive written with two different versions can hold the same table
    in a different order. Without the ordering ``pl.concat`` would fail with a
    raw ``ShapeError`` that tells the user nothing.
    """
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM, "Anubis_vs_b": TEAM}
    )
    for demo in ("Anubis_vs_b",):
        for table in ("ticks", "events"):
            path = archive.parsed_table(demo, table)
            df = pl.read_parquet(path)
            df.select(reversed(df.columns)).write_parquet(path)
        path = archive.classified(TEAM, demo)
        df = pl.read_parquet(path)
        df.select(reversed(df.columns)).write_parquet(path)

    run(archive)
    assert read_report(archive).sample.demos == 2


# --- The sample's three buckets (Story 3.8) -------------------------------------
#
# ``classify`` fills the ``is_league`` column from the selection file, so the
# bucketing finally gets a value. These tests measure that the value goes **the
# whole way**: from the table into a bucket, and from the bucket into the
# report's total.


def test_a_league_demo_lands_in_the_league_bucket(tmp_path: Path) -> None:
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM}, is_league={"Nuke_vs_a": True}
    )
    run(archive)

    sample = read_report(archive).sample
    assert (sample.league.demos, sample.league.rounds) == (1, sample.rounds)
    assert sample.other.demos == 0
    assert sample.unknown.demos == 0


def test_league_and_other_demos_fill_their_own_buckets(tmp_path: Path) -> None:
    """Three demos, three buckets: the whole sample is no longer ``unknown``.

    Before Story 3.8 this very line read *"liiga 0 / 0, muut 0 / 0, tuntematon
    4 / 85"*. The claim is per bucket **and** a total: every demo belongs to
    exactly one bucket, so the total has to be the sum of the buckets.
    """
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM, "Anubis_vs_c": TEAM},
        rounds=2,
        is_league={"Nuke_vs_a": True, "Ancient_vs_b": False},
    )
    run(archive)

    sample = read_report(archive).sample
    assert sample.demos == 3
    assert sample.league.demos == 1
    assert sample.other.demos == 1
    assert sample.unknown.demos == 1, "a hand-imported demo stays unknown"
    assert sample.rounds == (
        sample.league.rounds + sample.other.rounds + sample.unknown.rounds
    )
    assert sample.league.rounds == 2
    assert sample.other.rounds == 2


def test_the_bucket_row_names_the_counts_in_the_summary(tmp_path: Path) -> None:
    """The command's summary says the buckets, not only the sample's size."""
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM},
        is_league={"Nuke_vs_a": True, "Ancient_vs_b": False},
    )
    result = run(archive)

    text = _render_aggregate(result)
    # The bucket names stay Finnish (``SAMPLE_BUCKET_FI``, AD-11); the
    # surrounding console text was translated in T15.
    assert "liiga 1 demos / 2 rounds" in text
    assert "muut 1 demos / 2 rounds" in text
    assert "tuntematon 0 demos / 0 rounds" in text


# --- Roster class split (Story 3.9) ---------------------------------------------
#
# Story 3.8 carried ``roster_class`` all the way into the ``CLASSIFIED`` table,
# but nothing read it. These tests measure that the value now goes **the whole
# way**: from the table into a bucket, and from the bucket into the report.


def test_both_roster_classes_land_in_their_own_buckets(tmp_path: Path) -> None:
    """AC: one ``5/5`` and one ``4/5`` -- the report reports both."""
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM},
        rounds=2,
        roster_class={"Nuke_vs_a": "5/5", "Ancient_vs_b": "4/5"},
    )
    run(archive)

    roster = read_report(archive).roster_sample
    assert (roster.full.demos, roster.full.rounds) == (1, 2)
    assert (roster.partial.demos, roster.partial.rounds) == (1, 2)
    assert roster.unknown.demos == 0


def test_the_two_breakdowns_of_the_summary_agree_on_the_totals(
    tmp_path: Path,
) -> None:
    """Equal totals, different buckets.

    The two breakdowns describe the same demos along two dimensions: a league
    match can be played with a stand-in. The model would reject a report whose
    totals differed, so this test proves ``aggregate`` builds one that passes.
    """
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM, "Anubis_vs_c": TEAM},
        rounds=2,
        is_league={"Nuke_vs_a": True, "Ancient_vs_b": False},
        roster_class={"Nuke_vs_a": "4/5", "Ancient_vs_b": "5/5"},
    )
    run(archive)

    entry = read_report(archive)
    assert (entry.sample.demos, entry.sample.rounds) == (
        entry.roster_sample.demos,
        entry.roster_sample.rounds,
    )
    assert entry.sample.league.demos == 1
    assert entry.roster_sample.partial.demos == 1
    assert entry.roster_sample.unknown.demos == 1


def test_an_unclassified_roster_leaves_the_whole_sample_unknown(
    tmp_path: Path,
) -> None:
    """The archive's state for as long as ``select`` has not been run over it.

    A condition rather than a date: a date in a comment is a fact about a
    moment that nobody comes back to update -- which is exactly what this
    story had to fix at ``aggregate.py:166``.
    """
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM}, rounds=2
    )
    run(archive)

    roster = read_report(archive).roster_sample
    assert (roster.unknown.demos, roster.unknown.rounds) == (2, 4)
    assert roster.full.demos == 0 and roster.partial.demos == 0


def test_a_demo_whose_rounds_disagree_on_the_roster_class_stops_the_run(
    tmp_path: Path,
) -> None:
    """AC: a hand-edited table stops the run and names the demo.

    Averaging the rounds would be worse than stopping: the demo would belong
    to two buckets, and the sample total would stop being the sum of the
    buckets -- the very check the whole structure rests on.
    """
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM}, rounds=2, roster_class={"Nuke_vs_a": "5/5"}
    )
    path = archive.classified(TEAM, "Nuke_vs_a")
    df = pl.read_parquet(path)
    df.with_columns(
        roster_class=pl.when(pl.col("round_no") == 1)
        .then(pl.lit("5/5"))
        .otherwise(pl.lit("4/5"))
        .cast(df.schema["roster_class"])
    ).write_parquet(path)

    with pytest.raises(PappascoutError, match="two roster buckets") as err:
        run(archive)
    assert "Nuke_vs_a" in str(err.value)


def test_the_raw_json_keys_of_the_roster_breakdown_are_locked(
    tmp_path: Path,
) -> None:
    """The names in the file, read **without** the model (Story 3.9).

    Every other test reads ``report.json`` through ``Report``, which resolves
    aliases -- so a renamed field or an added alias would break nothing here
    while breaking every reader outside this repo. ``report.json`` is the
    contract ``aggregate`` and ``render`` share, and the literals are the
    only place that contract is written down as text.
    """
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM},
        rounds=2,
        roster_class={"Nuke_vs_a": "5/5", "Ancient_vs_b": "4/5"},
    )
    run(archive)

    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    roster = data["roster_sample"]
    assert set(roster) == {"demos", "rounds", "full", "partial", "unknown"}
    assert roster["full"] == {"demos": 1, "rounds": 2}
    assert roster["partial"] == {"demos": 1, "rounds": 2}
    assert roster["unknown"] == {"demos": 0, "rounds": 0}
    assert (roster["demos"], roster["rounds"]) == (2, 4)
    # Siblings, not nested: the roster breakdown is a second breakdown of the
    # summary sample, not a field inside the league one.
    assert "roster_sample" not in data["sample"]


def test_a_report_without_the_roster_breakdown_is_written_again(
    tmp_path: Path,
) -> None:
    """An old ``report.json`` does not read as current -- it is rebuilt.

    The field is required, so a file written during Story 3.8 fails to
    validate. The skip branch must treat that like a wrong version number:
    compute the numbers again rather than return the old file's numbers as
    this run's result.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    stale = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    del stale["roster_sample"]
    stale["unclassified_rounds"] = 999
    archive.report_json(TEAM).write_text(
        json.dumps(stale, ensure_ascii=False), encoding="utf-8"
    )

    result = run(archive)
    assert not result.skipped
    assert result.stats["unclassified"] == 0
    assert read_report(archive).roster_sample.demos == 1


# --- Regressions on real demos --------------------------------------------------


@pytest.mark.demo
def test_the_league_demos_aggregate_into_one_team(tmp_path: Path) -> None:
    """Four MatureMayhem demos, one report, the sample ``unknown``.

    The test runs the whole pipeline (parse -> classify -> aggregate) into a
    temporary archive, so it does not rest on whatever happens to be in the
    developer's own archive. It is also the only place where joining lineups is
    verified on real material: across these four demos MatureMayhem is under
    two different lineup keys.
    """
    from pappascout.stages import classify as classify_stage
    from pappascout.stages import parse as parse_stage

    demos = [require_demo(name) for name, _ in LEAGUE_DEMOS]
    settings = load_settings(_real_settings_at(tmp_path), env_files=())
    archive = ArchivePaths.from_settings(settings.project.archive_root)

    members: dict[str, dict[str, set[str]]] = {}
    for demo in demos:
        map_demo_id = demo.stem
        parse_stage.run(
            settings.parse,
            archive,
            map_demo_id,
            parse_stage.default_parser(settings.parse),
            demo_path=demo,
        )
        members[map_demo_id] = _lineup_members(archive, map_demo_id)

    subject = _common_lineups(members, settings.thresholds.team_identity_min_common)
    assert len(subject) == len(demos), (
        "Every demo should hold the same team; found " f"{subject}"
    )

    for map_demo_id, lineup in subject.items():
        classify_stage.run(
            settings.thresholds,
            settings.league,
            archive,
            map_demo_id,
            lineup,
            economy=settings.economy,
        )

    result = aggregate_stage.run(
        settings.thresholds,
        settings.league,
        archive,
        next(iter(subject.values())),
        aggregate_settings=settings.aggregate,
    )
    report = Report.model_validate_json(
        archive.report_json(result.unit).read_text(encoding="utf-8")
    )
    assert report.sample.demos == 4
    assert report.sample.unknown.demos == 4
    assert report.sample.league.demos == 0
    assert report.sample.other.demos == 0
    assert {m.map_name for m in report.maps} == {
        "de_ancient",
        "de_anubis",
        "de_inferno",
        "de_nuke",
    }
    for entry in report.maps:
        for side in entry.sides:
            for round_type in side.round_types:
                for position in round_type.positions:
                    for area in position.areas:
                        assert sum(p.n for p in area.players_dist) == area.m


def _real_settings_at(tmp_path: Path) -> Path:
    from conftest import settings_text

    target = tmp_path / "settings.toml"
    target.write_text(settings_text(tmp_path / "arkisto"), encoding="utf-8")
    return target


def _lineup_members(
    archive: ArchivePaths, map_demo_id: str
) -> dict[str, set[str]]:
    df = pl.read_parquet(
        archive.parsed_table(map_demo_id, "ticks"),
        columns=["lineup_key", "player_id"],
    ).unique()
    found: dict[str, set[str]] = {}
    for row in df.iter_rows(named=True):
        found.setdefault(row["lineup_key"], set()).add(row["player_id"])
    return found


def _common_lineups(
    members: dict[str, dict[str, set[str]]], min_common: int
) -> dict[str, str]:
    """Demo -> the lineup that appears in every demo.

    A lineup key changes if the team substitutes a player, so the comparison
    has to be made with sets of players and not with keys.
    """
    first = next(iter(members))
    for candidate, players in members[first].items():
        picked = {first: candidate}
        for demo, lineups in members.items():
            if demo == first:
                continue
            match = [
                key
                for key, others in lineups.items()
                if len(players & others) >= min_common
            ]
            if len(match) == 1:
                picked[demo] = match[0]
        if len(picked) == len(members):
            return picked
    return {}


# --- The team's and the players' names (Story 2.6) ------------------------------


def test_the_team_name_comes_from_the_lineups_table(tmp_path: Path) -> None:
    """The name is an observation from the demo, not derived from the id."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)

    report = read_report(archive)
    assert report.team.display_name == TEAM_CLAN
    assert report.team.display_name_source == "clan_name"
    assert report.team.display_name_alternatives == []
    # The file name's slug follows the name, so that the report's name says
    # the team and not a hash.
    assert report.team.slug == "maturemayhem"
    # The key does not change: it is the directory structure.
    assert report.team.key == TEAM


def test_the_opponents_clan_name_does_not_become_the_title(tmp_path: Path) -> None:
    """The same demo holds both teams' rows."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    report = read_report(archive)
    assert OPPONENT_CLAN not in [
        report.team.display_name,
        *report.team.display_name_alternatives,
    ]


def test_a_team_without_a_clan_name_keeps_the_key_and_says_so(tmp_path: Path) -> None:
    """Without an observation the name is the id, and the source says so."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, clan=None)
    run(archive)

    report = read_report(archive)
    assert report.team.display_name == TEAM
    assert report.team.display_name_source == "team_key"
    assert report.team.slug == TEAM


def test_a_clan_name_without_ascii_still_names_its_own_file(tmp_path: Path) -> None:
    """A Cyrillic clan: the name into the title, the slug from the id.

    Not one character is left of the slug, but the name was observed all the
    same. If the fallback were a shared constant, every such team would get the
    file name ``<timestamp>-team.md`` -- so the reports would collide with
    each other and the name would disappear from the file name entirely.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, clan="Кибер")
    run(archive)

    team = read_report(archive).team
    assert team.display_name == "Кибер"
    assert team.display_name_source == "clan_name"
    assert team.slug == TEAM
    assert team.slug != "team"


def test_conflicting_clan_names_are_resolved_and_the_rest_listed(
    tmp_path: Path,
) -> None:
    """Three demos with one name, one with another: the majority wins."""
    archive = build_archive(
        tmp_path,
        {
            "Ancient_vs_a": TEAM,
            "Anubis_vs_b": TEAM,
            "inferno_vs_c": TEAM,
            "Nuke_vs_d": TEAM,
        },
        clan_by_demo={"Nuke_vs_d": "MM Academy"},
    )
    run(archive)

    report = read_report(archive)
    assert report.team.display_name == TEAM_CLAN
    assert report.team.display_name_alternatives == ["MM Academy"]


def test_the_roster_carries_both_the_name_and_the_steamid(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)

    roster = read_report(archive).team.roster
    assert len(roster) == 5
    assert all(entry.player_id.startswith(f"{TEAM}-p") for entry in roster)
    assert sorted(e.display_name for e in roster) == [f"nimi{i}" for i in range(5)]


def test_a_player_without_a_name_is_still_in_the_roster(tmp_path: Path) -> None:
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, player_names=False)
    run(archive)

    roster = read_report(archive).team.roster
    assert len(roster) == 5
    assert all(entry.display_name is None for entry in roster)


def test_a_demo_without_the_lineups_table_is_reported_missing(
    tmp_path: Path,
) -> None:
    """A missing lineups table does not stop the run but does not vanish either."""
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM, "Ancient_vs_b": TEAM}
    )
    archive.parsed_table("Ancient_vs_b", "lineups").unlink()
    run(archive)

    report = read_report(archive)
    reasons = {m.match: m.reason for m in report.missing_demos}
    assert "Ancient_vs_b" in reasons
    assert "lineups.parquet" in reasons["Ancient_vs_b"]
    assert report.sample.demos == 1


def test_a_player_seen_only_in_the_lineups_table_is_in_the_roster(
    tmp_path: Path,
) -> None:
    """Lineups are read from the ``lineups`` table and not from ``ticks``.

    The sample point table is missing a player who did not make it to a single
    sample point -- and ``lineup_key`` was computed with him in all the same.
    If the lineups were read from the sample points, the key and its set of
    players would disagree, and the roster would be missing a player who played
    the map.
    """
    bench = f"{TEAM}-penkki"
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, bench_player=bench)
    run(archive)

    roster = read_report(archive).team.roster
    ids = [entry.player_id for entry in roster]
    assert bench in ids
    assert len(roster) == 6

    # And he really is absent from the sample point table -- otherwise the
    # test would prove nothing about the change of source.
    ticks = pl.read_parquet(archive.parsed_table("Nuke_vs_a", "ticks"))
    assert bench not in set(ticks["player_id"])


def test_the_lineup_join_can_rest_on_a_player_who_has_no_sample_points(
    tmp_path: Path,
) -> None:
    """The join between teams is made with the lineups table's set of players.

    Three players in common are enough for the join. Here two of them are
    players who are not in the sample point table at all, so the old source
    would not find enough players in common and would not join the lineups.
    """
    other = "cccccccccccccccc"
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    extra = build_archive(tmp_path / "toinen", {"Anubis_vs_b": other})
    for src in (extra.root / "classified").rglob("*"):
        if src.is_file():
            dst = archive.root / src.relative_to(extra.root)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
    for src in (extra.root / "parsed").rglob("*.parquet"):
        dst = archive.root / src.relative_to(extra.root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())

    # In the sample points the second lineup has ONLY its own players: not one
    # of the shared ones shows. The three shared players are in the lineups
    # table alone.
    ticks_frame(
        [
            tick_row("Anubis_vs_b", n, f"{other}-p{i}", "BombsiteA", lineup=other)
            for n in range(1, 3)
            for i in range(3, 5)
        ]
    ).write_parquet(archive.parsed_table("Anubis_vs_b", "ticks"))
    lineups_frame(
        [
            lineup_row("Anubis_vs_b", f"{TEAM}-p{i}", lineup=other)
            for i in range(3)
        ]
        + [
            lineup_row("Anubis_vs_b", f"{other}-p{i}", lineup=other)
            for i in range(3, 5)
        ]
    ).write_parquet(archive.parsed_table("Anubis_vs_b", "lineups"))

    run(archive)
    report = read_report(archive)
    assert sorted(report.team.lineup_keys) == sorted([TEAM, other])


# --- The deaths table (Story 2.7) ----------------------------------------------


def test_own_deaths_and_own_kills_both_reach_the_report(tmp_path: Path) -> None:
    """The filter is over two columns, and both halves have to survive.

    ``victim_lineup_key`` alone would drop our own kills and
    ``attacker_lineup_key`` alone our own deaths -- and either mistake would
    look in the report as though the team had not done what it did.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    run(archive)
    entry = read_report(archive).maps[0].sides[0].round_types[0]

    assert entry.deaths.m == 1
    # Cave is no area of the shipped de_ancient table, so it keeps the
    # game's name; Middle is counted under its callout (Story 4.15).
    assert [(a.area, a.n) for a in entry.deaths.first_death_areas] == [("Cave", 1)]
    assert entry.deaths.kills_total == 1
    assert [(k.area, k.n) for k in entry.deaths.kills] == [
        (shipped_callout("de_ancient", "Middle"), 1)
    ]


def test_the_opponents_own_deaths_do_not_become_ours(tmp_path: Path) -> None:
    """A death between two opponents does not belong in this report."""
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    extra = deaths_frame(
        [
            death_row(
                "Ancient_vs_a",
                1,
                victim=f"{OPPONENT}-p3",
                victim_lineup=OPPONENT,
                victim_side="CT",
                attacker=f"{OPPONENT}-p4",
                attacker_lineup=OPPONENT,
                attacker_side="CT",
                attacker_area="Ramp",
            )
        ]
    )
    path = archive.parsed_table("Ancient_vs_a", "deaths")
    pl.concat([pl.read_parquet(path), extra]).write_parquet(path)

    run(archive, force=True)
    entry = read_report(archive).maps[0].sides[0].round_types[0]
    assert entry.deaths.m == 1
    assert entry.deaths.kills_total == 1
    assert "Ramp" not in [k.area for k in entry.deaths.kills]


def test_a_demo_without_the_deaths_table_is_reported_missing(
    tmp_path: Path,
) -> None:
    """A missing table does not stop the run but does not vanish silently."""
    archive = build_archive(
        tmp_path, {"Ancient_vs_a": TEAM, "Nuke_vs_b": TEAM}
    )
    archive.parsed_table("Nuke_vs_b", "deaths").unlink()

    run(archive)
    report = read_report(archive)
    assert [m.match for m in report.missing_demos] == ["Nuke_vs_b"]
    assert "deaths.parquet" in report.missing_demos[0].reason
    assert [m.map_name for m in report.maps] == ["de_ancient"]


def test_an_outdated_deaths_table_tells_the_user_to_reparse(
    tmp_path: Path,
) -> None:
    """A table written with an old version does not pass silently."""
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    path = archive.parsed_table("Ancient_vs_a", "deaths")
    pl.read_parquet(path).drop("attacker_area").write_parquet(path)

    with pytest.raises(SchemaError) as exc:
        run(archive)
    assert "attacker_area" in str(exc.value)
    assert "uv run pappascout parse Ancient_vs_a --force" in str(exc.value)


def test_an_attackerless_own_death_survives_the_lineup_filter(
    tmp_path: Path,
) -> None:
    """Our own player killed by the bomb must not drop out in the filter.

    ``attacker_lineup_key`` is then ``null``, and in Polars ``is_in`` gives
    null for null. Without ``fill_null(False)`` the condition would rest on
    ``true | null`` being true -- right today, but a silent dependency on a
    detail of three-valued logic.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    only_bomb = deaths_frame(
        [
            death_row(
                "Ancient_vs_a",
                1,
                victim=f"{TEAM}-p0",
                victim_lineup=TEAM,
                victim_area="BombsiteB",
                attacker=None,
                t_s=95.0,
            )
        ]
    )
    only_bomb.write_parquet(archive.parsed_table("Ancient_vs_a", "deaths"))

    run(archive, force=True)
    entry = read_report(archive).maps[0].sides[0].round_types[0]
    assert entry.deaths.m == 1
    assert [(a.area, a.n) for a in entry.deaths.first_death_areas] == [
        (shipped_callout("de_ancient", "BombsiteB"), 1)
    ]
    assert entry.deaths.kills_total == 0


def test_a_deaths_table_that_names_no_known_lineup_is_refused(
    tmp_path: Path,
) -> None:
    """A deaths frame filtered empty is the state parse forbids.

    Without the guard every round type would report "no own deaths" -- that
    is, as an observation that there is no observation.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    strangers = deaths_frame(
        [
            death_row(
                "Ancient_vs_a",
                1,
                victim="x1",
                victim_lineup="tuntematonkokoonp",
                attacker="x2",
                attacker_lineup="tuntematonkokoonp",
            )
        ]
    )
    strangers.write_parquet(archive.parsed_table("Ancient_vs_a", "deaths"))

    with pytest.raises(PappascoutError) as exc:
        run(archive, force=True)
    assert "Not one death was found" in str(exc.value)
    assert "--force" in str(exc.value)


# --- The rounds table and the armour counter (Story 2.8) ------------------------


def test_an_outdated_rounds_table_tells_the_user_to_reparse(
    tmp_path: Path,
) -> None:
    """An old rounds table without the armour column does not pass silently.

    The I/O matrix's row "an old archive" from the aggregation's side: the
    schema error names both the missing column and the command.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    path = archive.parsed_table("Ancient_vs_a", "rounds")
    pl.read_parquet(path).drop(ARMORED_COLUMN).write_parquet(path)

    with pytest.raises(SchemaError) as exc:
        run(archive)
    assert ARMORED_COLUMN in str(exc.value)
    assert "uv run pappascout parse Ancient_vs_a --force" in str(exc.value)


def test_an_extra_column_in_the_rounds_table_is_refused_too(
    tmp_path: Path,
) -> None:
    """The contract is strict in both directions, on the rounds table too.

    An extra column means a table some other version wrote; a check for missing
    columns alone would let it through.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    path = archive.parsed_table("Ancient_vs_a", "rounds")
    df = pl.read_parquet(path)
    df.with_columns(pl.lit(1).alias("ylimaarainen")).write_parquet(path)

    with pytest.raises(SchemaError) as exc:
        run(archive)
    assert "ylimaarainen" in str(exc.value)


def test_the_armored_count_reaches_the_report_from_the_rounds_table(
    tmp_path: Path,
) -> None:
    """The connection from disk to the report: the counter is not in the classified table.

    ``build_archive`` writes five kevlars for our own team and zero for the
    opponent. Without this test the read of the ``rounds`` table could be
    missing from the stage entirely and the distribution would be silently
    empty.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})

    run(archive)
    entry = read_report(archive).maps[0].sides[0].round_types[0]
    assert [(c.armored, c.n) for c in entry.players_armored.counts] == [(5, 1)]
    assert entry.players_armored.rounds_unknown == 0


def test_only_our_own_rounds_row_reaches_the_distribution(tmp_path: Path) -> None:
    """The rounds table has two rows per round -- only our own reaches the distribution.

    The opponent has zero kevlars on the same round. Two obstacles together:
    the lineup filter drops his row before the lookup map, and the key's third
    part (the side) would pick our own row even if the filter were absent. The
    test verifies the outcome both of them guarantee.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})

    run(archive)
    for map_report in read_report(archive).maps:
        for side_report in map_report.sides:
            for entry in side_report.round_types:
                assert [c.armored for c in entry.players_armored.counts] == [5]


def test_rounds_that_name_no_known_lineup_are_refused(tmp_path: Path) -> None:
    """A rounds table filtered empty is an error, not a silent absence.

    The same guard as on the deaths table and for the same reason: without it
    every round type would report its armour distribution as nothing but "the
    observation is missing" -- that is, as an observation that there is no
    observation. Avoiding precisely that outcome is why this column exists.
    """
    archive = build_archive(tmp_path, {"Ancient_vs_a": TEAM})
    strangers = rounds_frame(
        [
            round_row("Ancient_vs_a", n, lineup="tuntematonkokoonp", side="T")
            for n in (1, 2)
        ]
        + [
            round_row("Ancient_vs_a", n, lineup=OPPONENT, side="CT")
            for n in (1, 2)
        ]
    )
    strangers.write_parquet(archive.parsed_table("Ancient_vs_a", "rounds"))

    with pytest.raises(PappascoutError) as exc:
        run(archive, force=True)
    assert "Not one round row was found" in str(exc.value)
    assert "--force" in str(exc.value)


# --- The map's name from the header (Story 2.11) ------------------------------


def test_the_map_name_comes_from_the_match_table(tmp_path: Path) -> None:
    """The observation beats the inference through the stage as well.

    The id says ``Nuke``, the header says ``de_ancient``. The report holds the
    header's name and the source ``demo_header``: without the connection from
    the table to the report this test would look exactly as it did before the
    change.
    """
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM},
        map_names={"Nuke_vs_a": "de_ancient"},
    )

    run(archive)
    report = read_report(archive)

    assert [(m.map_name, m.map_name_source) for m in report.maps] == [
        ("de_ancient", "demo_header")
    ]


def test_two_faceit_demos_of_the_same_map_are_one_branch(tmp_path: Path) -> None:
    """The RCAVE case: two ids, one map, one branch.

    Neither id holds the map's name, so without the header these would be two
    branches -- and every row would carry the note "(1/1 kierroksesta)".
    """
    archive = build_archive(
        tmp_path,
        {"1-a52ebff2-1-1": TEAM, "1-79f71e00-1-1": TEAM},
        map_names={
            "1-a52ebff2-1-1": "de_ancient",
            "1-79f71e00-1-1": "de_ancient",
        },
    )

    run(archive)
    report = read_report(archive)

    assert len(report.maps) == 1
    entry = report.maps[0]
    assert entry.map_name == "de_ancient"
    assert sorted(entry.map_demo_ids) == ["1-79f71e00-1-1", "1-a52ebff2-1-1"]
    assert entry.sample.demos == 2


def test_a_demo_without_a_header_name_falls_back_to_the_identifier(
    tmp_path: Path,
) -> None:
    """A nameless header does not stop the run: inference from the pool stands."""
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "1-a52ebff2-1-1": TEAM},
        map_names={"Nuke_vs_a": None, "1-a52ebff2-1-1": None},
    )

    result = run(archive)
    assert result.status == "ok"

    report = read_report(archive)
    branches = {m.map_name: m.map_name_source for m in report.maps}
    assert branches == {"de_nuke": "map_demo_id", "1-a52ebff2-1-1": "unknown"}


def test_a_match_table_written_with_a_different_column_order_still_reads(
    tmp_path: Path,
) -> None:
    """Column order is not part of the contract, but ``pl.concat`` cares."""
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Anubis_vs_b": TEAM},
        map_names={"Nuke_vs_a": "de_nuke", "Anubis_vs_b": "de_anubis"},
    )
    path = archive.parsed_table("Anubis_vs_b", "match")
    df = pl.read_parquet(path)
    df.select(reversed(df.columns)).write_parquet(path)

    run(archive)
    report = read_report(archive)
    assert sorted(m.map_name for m in report.maps) == ["de_anubis", "de_nuke"]


def test_an_observed_and_an_inferred_demo_of_one_map_are_one_branch(
    tmp_path: Path,
) -> None:
    """The same map from two different sources is one branch, through the stage too.

    ``Ancient_vs_a``'s header holds the map, ``Ancient_vs_b``'s does not. Both
    are named ``de_ancient``, so they are one branch -- and its source is the
    weaker one, ``map_demo_id``, because one member was inferred.
    """
    archive = build_archive(
        tmp_path,
        {"Ancient_vs_a": TEAM, "Ancient_vs_b": TEAM},
        map_names={"Ancient_vs_a": "de_ancient", "Ancient_vs_b": None},
    )

    run(archive)
    report = read_report(archive)

    assert len(report.maps) == 1
    entry = report.maps[0]
    assert entry.map_name == "de_ancient"
    assert entry.map_name_source == "map_demo_id"
    assert entry.sample.demos == 2
    assert sorted(entry.map_demo_ids) == ["Ancient_vs_a", "Ancient_vs_b"]


def test_the_map_name_follows_the_demo_the_table_was_read_for(
    tmp_path: Path,
) -> None:
    """The name is joined to the **demo that was read**, not to the table's own column.

    A stale ``match.parquet``, or one that ended up in the wrong directory,
    carries a wrong ``map_demo_id`` value; schema validation does not see it,
    because the column's type is right. If the map were built from the column,
    the name would be recorded against the wrong demo and the right demo would
    fall back silently to inference -- and two identical ids would drop one of
    them entirely.

    Here the table of both demos claims to belong to the same third demo. With
    the loop's key the names still end up on the right demos.
    """
    archive = build_archive(
        tmp_path,
        {"Nuke_vs_a": TEAM, "Anubis_vs_b": TEAM},
        map_names={"Nuke_vs_a": "de_nuke", "Anubis_vs_b": "de_anubis"},
    )
    for demo in ("Nuke_vs_a", "Anubis_vs_b"):
        path = archive.parsed_table(demo, "match")
        pl.read_parquet(path).with_columns(
            pl.lit("Vieras_vs_x").alias("map_demo_id")
        ).write_parquet(path)

    run(archive)
    report = read_report(archive)

    assert sorted(m.map_name for m in report.maps) == ["de_anubis", "de_nuke"]
    assert all(m.map_name_source == "demo_header" for m in report.maps)


@pytest.mark.parametrize("rows", [0, 2])
def test_a_match_table_without_exactly_one_row_is_refused(
    tmp_path: Path, rows: int
) -> None:
    """The row count is checked on reading too, not only on writing.

    The contract is enforced by the stage that writes -- but the file that was
    read may have been written by an older version of the program, and a reader
    must not rest on the writer having been this version. Zero rows would look
    the same as the observation ``null``, and out of two rows the name would be
    picked by row order.
    """
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM}, map_names={"Nuke_vs_a": "de_nuke"}
    )
    path = archive.parsed_table("Nuke_vs_a", "match")
    df = pl.read_parquet(path)
    pl.concat([df] * rows if rows else [df.head(0)]).write_parquet(path)

    with pytest.raises(PappascoutError, match="match table of demo"):
        run(archive)


# --- The anomalies' orientation (Story 2.5) -------------------------------------
#
# The stage's own part of the anomaly rules is the **areas' side orientation**,
# and it is computed before the lineup filter. The tests prove it from two
# directions: what the orientation counts, and what disappears if the filter is
# moved ahead of it.

#: An area the opponent holds throughout the demo -- Nuke's lobby.
LOBBY = "Lobby"


def lobby_ticks(demo: str) -> list[dict[str, object]]:
    """Sample points on which the subject pushes into the opponent's area.

    The opponent (T) is in ``Lobby`` at every sample point on every round: 45
    observations. The subject's CT players are on their own side, and **only on
    round 1** two of them move there from two different source directions -- 2
    observations.

    The figures are chosen so that the same area is on **different sides** of
    the threshold depending on which table the orientation is computed from:
    from the whole table the T share is 45/47 = 0.96, but from the subject's
    rows 0/2. That difference is exactly what the calibration measured on real
    demos.
    """
    rows: list[dict[str, object]] = []
    for round_no in (1, 2, 3):
        for seconds in (6.0, 15.0, 30.0):
            rows += [
                tick_row(
                    demo,
                    round_no,
                    f"{OPPONENT}-p{i}",
                    LOBBY,
                    lineup=OPPONENT,
                    side="T",
                    sample_t_s=seconds,
                )
                for i in range(5)
            ]
        rows += [
            tick_row(
                demo, round_no, f"{TEAM}-p{i}", "Outside", side="CT", sample_t_s=6.0
            )
            for i in range(5)
        ]
        # Two different source areas on round 1, so that crunch is possible.
        rows += [
            tick_row(
                demo, round_no, f"{TEAM}-p0", "Ramp", side="CT", sample_t_s=15.0
            ),
            tick_row(
                demo, round_no, f"{TEAM}-p1", "Squeaky", side="CT", sample_t_s=15.0
            ),
        ]
        rows += [
            tick_row(
                demo, round_no, f"{TEAM}-p{i}", "Outside", side="CT", sample_t_s=15.0
            )
            for i in range(2, 5)
        ]
        rows += [
            tick_row(
                demo,
                round_no,
                f"{TEAM}-p{i}",
                LOBBY if round_no == 1 and i < 2 else "Outside",
                side="CT",
                sample_t_s=30.0,
            )
            for i in range(5)
        ]
    return rows


def eco_ct_rounds(demo: str, count: int = 3) -> list[dict[str, object]]:
    """Classified rounds: the subject as CT on saving rounds."""
    return [
        classified_row(demo, n, side="CT", round_type="eco")
        for n in range(1, count + 1)
    ]


def test_the_orientation_counts_t_rows_against_all_rows() -> None:
    """The share is the demo's own observation: T observations per all."""
    demo = "Nuke_vs_a"
    found = aggregate_stage._area_orientation(ticks_frame(lobby_ticks(demo)))
    assert found[LOBBY].t == 45
    assert found[LOBBY].total == 47
    assert found[LOBBY].t_share == pytest.approx(45 / 47)


def test_the_orientation_ignores_first_contact_dead_and_unnamed_rows() -> None:
    """Four restrictions, each a definition and not tidying."""
    demo = "Nuke_vs_a"
    rows = [
        tick_row(demo, 1, "p1", "Ramp", side="T"),
        tick_row(demo, 1, "p2", "Ramp", side="T", sample_kind="first_contact"),
        tick_row(demo, 1, "p3", "Ramp", side="T", is_alive=False),
        tick_row(demo, 1, "p4", None, side="T"),
        tick_row(demo, 1, "p5", "Ramp", side="T"),
    ]
    rows[-1]["side"] = None
    found = aggregate_stage._area_orientation(ticks_frame(rows))
    assert set(found) == {"Ramp"}
    assert found["Ramp"].total == 1


def test_an_unknown_side_is_left_out_of_the_denominator_too() -> None:
    """**A restriction on the denominator, not on the numerator.**

    Without the ``side`` filter ``pl.len()`` would count in a row of unknown
    side but ``side == "T"`` could not count it as T -- the share would press
    down and could drop a T area below the threshold. That share is precisely
    what both rules rest on, so the guard is here and not in the rule.
    """
    demo = "Nuke_vs_a"
    rows = [tick_row(demo, 1, f"t{i}", "Lobby", side="T") for i in range(9)]
    rows.append(tick_row(demo, 1, "x", "Lobby", side="CT"))
    clean = aggregate_stage._area_orientation(ticks_frame(rows))
    assert clean["Lobby"].t_share == pytest.approx(0.9)

    with_null = [dict(row) for row in rows]
    for _ in range(4):
        extra = dict(rows[0])
        extra["player_id"] = f"tuntematon{_}"
        extra["side"] = None
        with_null.append(extra)
    dirty = aggregate_stage._area_orientation(ticks_frame(with_null))
    # The rows of unknown side are in neither figure, so the share is the same
    # as it is without them.
    assert dirty["Lobby"].t_share == pytest.approx(0.9)
    assert dirty["Lobby"].total == clean["Lobby"].total


def test_the_orientation_normalises_the_area_name() -> None:
    """The same normalisation as on the presence row; otherwise the rules fall silent.

    ``" Lobby "`` and ``"Lobby"`` are one area, and their observations **are
    added together**: dropping one would compute the share from a subset and
    could turn the threshold.
    """
    demo = "Nuke_vs_a"
    rows = [
        tick_row(demo, 1, "t1", "Lobby", side="T"),
        tick_row(demo, 1, "t2", " Lobby ", side="T"),
        tick_row(demo, 1, "c1", "Lobby\t", side="CT"),
        tick_row(demo, 1, "c2", "   ", side="CT"),
    ]
    found = aggregate_stage._area_orientation(ticks_frame(rows))
    assert set(found) == {"Lobby"}
    assert found["Lobby"].t == 2
    assert found["Lobby"].total == 3


def test_a_demo_without_named_areas_gets_an_empty_orientation() -> None:
    """An empty map is the right answer and not an error: the side is not guessed."""
    demo = "Nuke_vs_a"
    rows = [tick_row(demo, 1, "p1", None, side="T")]
    assert aggregate_stage._area_orientation(ticks_frame(rows)) == {}


def test_the_orientation_must_come_from_the_unfiltered_table() -> None:
    """**The filter moved ahead of the orientation eats the hit entirely.**

    This is Story 2.5's measured condition as a machine guard. The same table,
    the same rule, the same threshold -- the only difference is whether the
    orientation is computed from the whole table or from the subject's rows.
    Without this test ``_aggregate``'s loop could be moved after the filter,
    and every true positive would disappear without one test failing.
    """
    demo = "Nuke_vs_a"
    ticks = ticks_frame(lobby_ticks(demo))
    classified = eco_ct_rounds(demo)
    subject = ticks.filter(pl.col("lineup_key") == TEAM)

    from_all = aggregate_stage._area_orientation(ticks)
    from_subject = aggregate_stage._area_orientation(subject)
    assert from_all[LOBBY].t_share > 0.80
    assert from_subject[LOBBY].t_share == 0.0

    # ``build_report`` sees only the subject's rows in either case; only the
    # orientation's source changes.
    subject_rows = subject.to_dicts()
    found = report_for(
        classified, subject_rows, area_orientation={demo: from_all}
    )
    lost = report_for(
        classified, subject_rows, area_orientation={demo: from_subject}
    )
    assert [a.rule for a in found.anomalies] == ["ct_advance", "crunch"]
    assert lost.anomalies == []


def test_the_stage_reads_the_orientation_before_it_filters(
    tmp_path: Path,
) -> None:
    """The whole stage end to end: the anomaly is in ``report.json``."""
    demo = "Nuke_vs_a"
    archive = build_archive(tmp_path, {demo: TEAM}, rounds=3)
    classified_frame(eco_ct_rounds(demo)).write_parquet(
        archive.classified(TEAM, demo)
    )
    ticks_frame(lobby_ticks(demo)).write_parquet(
        archive.parsed_table(demo, "ticks")
    )
    run(archive)
    report = read_report(archive)
    assert [a.rule for a in report.anomalies] == ["ct_advance", "crunch"]
    advance = report.anomalies[0]
    assert advance.map_name == "de_nuke"
    assert advance.map_name_source == "map_demo_id"
    assert advance.side == "CT"
    assert advance.round_types == ["eco"]
    assert advance.area == LOBBY
    assert (advance.n, advance.m) == (1, 3)
    assert advance.players_max == 2
    assert advance.rounds[0].round_no == 1
    assert advance.orientation[0].observations == 47
    crunch = report.anomalies[1]
    assert crunch.rounds[0].sources == ["Ramp", "Squeaky"]
    assert report.anomaly_scan.rounds_scanned == 3
    assert report.anomaly_scan.crunch_rounds == 3
    assert report.anomaly_scan.advance_rounds == 3
    assert report.anomaly_scan.demos_without_orientation == []


def test_the_run_output_names_the_anomalies_and_the_coverage(
    tmp_path: Path,
) -> None:
    """The run's output says the anomalies: otherwise an adjustment shows only in the report."""
    demo = "Nuke_vs_a"
    archive = build_archive(tmp_path, {demo: TEAM}, rounds=3)
    classified_frame(eco_ct_rounds(demo)).write_parquet(
        archive.classified(TEAM, demo)
    )
    ticks_frame(lobby_ticks(demo)).write_parquet(
        archive.parsed_table(demo, "ticks")
    )
    text = _render_aggregate(run(archive))
    assert "Anomalies" in text
    # ``2 pelaajaa`` is ``render.players_text``: report vocabulary passing
    # through the console (AD-11), so it stays Finnish.
    assert "ct_advance de_nuke CT eco: Lobby 2 pelaajaa (1/3)" in text
    assert (
        "the rules ct_advance, crunch, stack were run over 3 rounds -- "
        "crunch can hit 3, the advance 3 and stack 0"
    ) in text
    # There are no deferred rules any more, so the sentence does not belong in
    # the output. The stack rule's zero is not "not run" but a silenced demo,
    # and that is said as a figure of its own -- otherwise the user would go
    # looking for an implementation that is not missing.
    assert "not run:" not in text
    assert "without site groups, 1 of the demos: Nuke_vs_a" in text


def test_the_run_output_says_when_a_demo_has_no_orientation(
    tmp_path: Path,
) -> None:
    """A blind spot shows in the run's output too, not only in the report.

    ``players=2`` and not the default five: the orientation's gate is a count
    **per sample point** (Story 4.6) and this archive has one point, so five
    players on two rounds would be ten observations at that point -- thick
    evidence and no blind spot at all. Two players give four, which is below
    the bound, and the blind spot is the thing this test is about.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, players=2)
    text = _render_aggregate(run(archive))
    assert "without area orientation, 1 of the demos" in text


def test_a_demo_without_anomalies_writes_an_empty_list(tmp_path: Path) -> None:
    """An empty anomaly list is a valid result and not a missing field.

    The coverage is written all the same: this archive's sample points hold
    two areas whose observations do not cross the observation threshold --
    that is, the empty figure is a **blind spot** and not a measured negative,
    and saying exactly that difference is the coverage's job.

    ``players=2`` for the reason given in
    :func:`test_the_run_output_says_when_a_demo_has_no_orientation`: the gate
    is per sample point and this archive has one point.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM}, players=2)
    run(archive)
    report = read_report(archive)
    assert report.anomalies == []
    assert report.anomaly_scan.rules == ["ct_advance", "crunch", "stack"]
    assert report.anomaly_scan.rules_deferred == []
    assert report.anomaly_scan.demos_without_orientation == ["Nuke_vs_a"]
    # Two blind spots, two different reasons: no orientation was obtained (two
    # areas, three observations) and no site groups either (the default cloud
    # is empty). Neither is a measured negative.
    assert report.anomaly_scan.demos_without_site_groups == ["Nuke_vs_a"]
    assert report.anomaly_scan.stack_rounds == 0


def stack_ticks(demo: str, round_no: int) -> list[dict[str, object]]:
    """Four CT players on two areas of B's group, the fifth on A.

    Two areas and not four (Story 4.4): the rule is a concentration, so the
    fixture has to be one -- four players spread over the group's four areas
    are the ordinary defence the rewrite stopped reporting.
    """
    areas = ("BombsiteB", "BombsiteB", "SideEntrance", "SideEntrance", "BombsiteA")
    return [
        tick_row(demo, round_no, f"{TEAM}-p{i}", area, side="CT", sample_t_s=15.0)
        for i, area in enumerate(areas)
    ]


def test_the_stage_reads_the_point_cloud_and_finds_the_stack(
    tmp_path: Path,
) -> None:
    """The whole chain from the stage to the report: callouts.parquet -> site groups -> row.

    This is the only hermetic test that proves **the table is read**: the
    domain's tests give the cloud directly, and the calibration tests skip
    themselves on a machine that has no archive.
    """
    demo = "Ancient_vs_a"
    archive = build_archive(
        tmp_path, {demo: TEAM}, rounds=2, callouts={demo: SITE_CLOUD}
    )
    classified_frame(eco_ct_rounds(demo)).write_parquet(
        archive.classified(TEAM, demo)
    )
    ticks_frame(stack_ticks(demo, 1)).write_parquet(
        archive.parsed_table(demo, "ticks")
    )
    result = run(archive)
    report = read_report(archive)
    stacks = [a for a in report.anomalies if a.rule == "stack"]
    assert len(stacks) == 1
    assert (stacks[0].area, stacks[0].site) == ("BombsiteB", "B")
    assert stacks[0].rounds[0].players_max == 4
    assert stacks[0].rounds[0].points[0].alive == 5
    # The crowd's own areas travel the whole chain into report.json.
    assert stacks[0].rounds[0].areas == ["BombsiteB", "SideEntrance"]
    assert report.anomaly_scan.demos_without_site_groups == []
    assert report.anomaly_scan.stack_rounds == report.anomaly_scan.crunch_rounds
    # The run's output says the same as a fraction: "4 players" on its own
    # would be exactly the figure whose meaninglessness is the rule's whole
    # claim.
    assert (
        "stack de_ancient CT eco: BombsiteB 4/5 players (1/3)"
        in _render_aggregate(result)
    )


def test_a_demo_without_the_callouts_table_is_reported_missing(
    tmp_path: Path,
) -> None:
    """A missing table is an absence, not a silenced map.

    The difference is the whole value of the coverage: a silenced demo is an
    observation about the map, a missing table is a demo parsed with an old
    version. Silent, the latter would read in the coverage as the former.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM, "Anubis_vs_b": TEAM})
    archive.parsed_table("Anubis_vs_b", "callouts").unlink()
    result = run(archive)
    report = read_report(archive)
    assert [m.match for m in report.missing_demos] == ["Anubis_vs_b"]
    assert "callouts.parquet" in report.missing_demos[0].reason
    assert result.status == "ok"


#: For every anomaly threshold, a **valid** change from the default.
#:
#: A dictionary and not a single key, because ``crunch_min_sources`` cannot
#: move on its own: its lower bound is 2 (crunch is by definition several
#: source directions) and the validator forbids more source directions than
#: players, so its only way up raises ``crunch_min_players`` as well. That is
#: said out loud here, so that a missing key does not look like an oversight.
HASHED_THRESHOLD_CHANGES: tuple[tuple[str, dict[str, object]], ...] = (
    ("advance_t_share", {"advance_t_share": 0.9}),
    (
        "advance_area_min_observations_per_point",
        {"advance_area_min_observations_per_point": 10},
    ),
    ("advance_max_sample_s", {"advance_max_sample_s": 15.0}),
    ("advance_min_players", {"advance_min_players": 2}),
    ("crunch_min_players", {"crunch_min_players": 3}),
    (
        "crunch_min_sources",
        {"crunch_min_players": 3, "crunch_min_sources": 3},
    ),
    # The crunch's look-back (Story 4.6). 6.0 and not something larger,
    # because the value has to stay inside the grid's own reach: the guard in
    # Settings._check_sections_agree refuses a look-back longer than the span
    # from the earliest sample point to the latest one the rule may target.
    ("crunch_lookback_s", {"crunch_lookback_s": 6.0}),
    # The stack rule's three (Story 2.14). The latter two change not the rule
    # but its INPUT -- the site groups from the demo's point cloud -- and that
    # is exactly why they would be the easiest to forget from the hash.
    ("stack_min_players", {"stack_min_players": 5}),
    # The stack's definition itself (Story 4.4). Both change which rounds the
    # rule fires on: 2 -> 3 areas takes the archive from 5 rounds to 13, and
    # 15 s -> 30 s reads the reaction to the round instead of the setup.
    ("stack_max_areas", {"stack_max_areas": 3}),
    ("stack_sample_s", {"stack_sample_s": 30.0}),
    ("stack_group_margin", {"stack_group_margin": 1.5}),
    ("stack_site_separation_min", {"stack_site_separation_min": 3.0}),
    # The stacked-map branch (Story 4.3).
    # 0.40 -> 1.0 is inside the ceiling of 2.0 and is the value that switches
    # the stacked branch off on every map in the archive, so it changes the
    # division rather than merely the hash.
    ("site_floor_gap_ratio", {"site_floor_gap_ratio": 1.0}),
    # 0.05 -> 0.02 is the plateau's lower edge: the same answer on this
    # fixture, a different one on Nuke, and a different hash either way.
    ("site_floor_band_trim", {"site_floor_band_trim": 0.02}),
    ("site_floor_z_weight", {"site_floor_z_weight": 2.0}),
    ("site_bridge_void_share", {"site_bridge_void_share": 0.25}),
    # The two that are not anomaly rules. They were exempt from the
    # completeness guard below until 2026-09-12 -- **because of how they are
    # named** -- and that is why this table is keyed on what is hashed rather
    # than on what is an anomaly. Both reach the report: ``small_sample_rounds``
    # marks every anomaly line and prunes rows in ``pattern_only`` mode, and
    # ``team_identity_min_common`` decides which matches count as the same
    # roster at all.
    ("small_sample_rounds", {"small_sample_rounds": 5}),
    ("team_identity_min_common", {"team_identity_min_common": 4}),
)


@pytest.mark.parametrize(
    "key,overrides",
    HASHED_THRESHOLD_CHANGES,
    ids=[name for name, _ in HASHED_THRESHOLD_CHANGES],
)
def test_every_hashed_threshold_changes_the_params_hash(
    tmp_path: Path, key: str, overrides: dict[str, object]
) -> None:
    """Without this, adjusting a threshold would not re-run the aggregation.

    The same defect as in Story 1.8: the report would keep the old anomalies,
    and the user would see the effect of the adjustment only with ``--force``.

    **This is a runtime guard**, unlike
    :func:`test_every_setting_the_stage_reads_is_in_the_params_hash`, which
    reads the fields that are read from the source text with a regex and does
    not run the hash at all.

    **What it proves is the hash, not the report.** The chain it exercises is
    ``run`` -> ``_params_hash`` -> the manifest, and a case passes as soon as
    the key is in :data:`~pappascout.stages.aggregate.HASHED_THRESHOLD_KEYS`
    and the value differs. Whether the threshold changes what the report
    *says* is a separate question, proved elsewhere per threshold -- and that
    delegation is not uniformly honoured. As of 2026-09-12 it holds for
    ``small_sample_rounds`` (``test_aggregate.py::test_the_small_sample_
    threshold_decides_the_mark_both_ways``, which reads the shipped default),
    and it does **not** hold for ``team_identity_min_common``: the name does
    not appear in ``test_aggregate.py`` at all, and the three tests of its
    rule pass the literal ``3`` by hand, so **no test of the rule** reads the
    shipped value. (``tests/test_stage_discover.py`` builds its fixture from
    the defaults, so the value is exercised somewhere -- but not by anything
    asserting on what the threshold decides.) That gap is recorded in ``deferred-work.md``; it is not closed
    by this guard and this guard does not claim to close it.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    before = Manifest.read(archive.report_manifest(TEAM)).params_hash
    aggregate_stage.run(
        thresholds(**overrides),
        _league(),
        archive,
        TEAM,
        aggregate_settings=aggregate_settings(),
    )
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash != before


def test_every_hashed_threshold_has_a_runtime_case() -> None:
    """The list must not go stale silently.

    The hashed keys and this file's runtime cases have to cover **the same
    set**. Without this a new threshold could end up in the hash with not one
    run proving that it has an effect -- that is, exactly the state the review
    found ``crunch_min_sources`` in.

    **The denominator is every hashed key, and it used to be a name prefix.**
    Until 2026-09-12 it read
    ``if key.startswith(("advance_", "crunch_", "stack_"))``, which exempted
    ``small_sample_rounds`` and ``team_identity_min_common`` from the rule by
    spelling: eleven keys were hashed and nine were checked. The guard read as
    complete and was not -- the vice the spine names on the layer table, where
    an incomplete list is worse than none because it looks finished.
    ``small_sample_rounds`` is the one that was invisible **because of** the
    prefix; the two stack thresholds fixed in ``0e627e2`` and ``14cc738`` were
    inside it all along and had runtime cases -- their blind spot was
    behavioural coverage, which is a different guard.
    """
    hashed = set(aggregate_stage.HASHED_THRESHOLD_KEYS)
    covered = {name for name, _ in HASHED_THRESHOLD_CHANGES}
    assert hashed == covered, (
        "Every hashed threshold needs a runtime case. Missing: "
        f"{sorted(hashed - covered)}; extra: {sorted(covered - hashed)}."
    )


def test_no_runtime_case_uses_the_shipped_value_as_its_probe() -> None:
    """An override equal to the default proves nothing and fails confusingly.

    Each case above changes a threshold and asserts the params hash moves. If
    an override ever equals the shipped default, the hash cannot move and the
    test goes red with a message about hashing -- pointing at the stage rather
    than at the stale probe. Measured 2026-09-11: setting the shipped
    ``stack_group_margin`` to 1.5 did exactly that, because the table's probe
    for it is the literal 1.5.

    So the table's numbers are not free: they must stay away from the shipped
    defaults. It compares against the **model** defaults, which
    ``test_settings.py::test_threshold_defaults_match_the_settings_file`` pins
    to ``settings.toml`` -- that lock is what makes this a statement about the
    shipped configuration rather than about the model alone.

    **The unit is the case's own key, not the override dict.** Two rules were
    tried and measured against the one two-key case, ``crunch_min_sources``,
    whose override carries a companion only to satisfy the validator:

    * key-by-key flags ``crunch_min_sources`` whenever its *companion*
      collides, sending the reader to change a number that is not the problem;
    * every-key (``all``) misses the real collision, because the companion
      differing hides it. Measured with defaults ``crunch_min_players=4,
      crunch_min_sources=3`` (valid), the case probes with the shipped 3 and
      nothing goes red.

    Checking ``overrides[name]`` alone gets both right, and it is the honest
    statement: the case claims to probe **that** threshold, so that is the
    value which must differ. A ``KeyError`` here means a case whose override
    does not contain its own key, which is a broken case.
    """
    shipped = thresholds()
    collisions = sorted(
        name
        for name, overrides in HASHED_THRESHOLD_CHANGES
        if getattr(shipped, name) == overrides[name]
    )
    assert collisions == [], (
        "These runtime cases probe with values the model already ships, so "
        f"their params hash cannot move: {collisions}. Pick a different "
        "probe."
    )

# --- The matches' order (Story 4.9) ---------------------------------------------


def _write_matches_index(archive: ArchivePaths, matches: list[dict]) -> None:
    """Write a match index with the given rows, as ``discover`` would."""
    path = archive.matches_index()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-09-24T00:00:00+00:00",
                "competition_ids": [],
                "matches": matches,
            }
        ),
        encoding="utf-8",
    )


def test_the_match_order_is_newest_first(tmp_path: Path) -> None:
    """The stage reads the times and hands the domain a place.

    A place and not a time, because ``domain`` reads no file and must not own
    a clock: it has one thing to look up and one thing to say when the lookup
    fails.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    _write_matches_index(
        archive,
        [
            {"match_id": "1-old", "finished_at": "2026-08-30T18:25:59+00:00"},
            {"match_id": "1-new", "finished_at": "2026-09-20T18:39:44+00:00"},
            {"match_id": "1-mid", "finished_at": "2026-09-06T18:12:00+00:00"},
        ],
    )
    assert aggregate_stage.match_order(archive) == ["1-new", "1-mid", "1-old"]


def test_a_match_without_a_finish_time_is_left_out_of_the_order(
    tmp_path: Path,
) -> None:
    """Left out and not sorted last.

    Put last it would claim to be the oldest and first the newest, and either
    silences or flips the mark on every group it touches. Left out, the order
    is merely incomplete, which is a state ``newest_match`` already answers
    ``null`` to. Measured 2026-09-24: 35 of the developer archive's 66 indexed
    matches carry no ``finished_at``.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    _write_matches_index(
        archive,
        [
            {"match_id": "1-dated", "finished_at": "2026-09-20T18:39:44+00:00"},
            {"match_id": "1-undated", "finished_at": None},
            {"match_id": "1-missing"},
        ],
    )
    assert aggregate_stage.match_order(archive) == ["1-dated"]


def test_without_a_match_index_the_order_is_empty_and_not_an_error(
    tmp_path: Path,
) -> None:
    """``aggregate`` has never needed an index and must not start now.

    Two of the three teams in the developer's archive are entirely
    hand-imported demos, and an archive built that way has no ``discover`` run
    behind it at all. What the absence costs is stated rather than hidden:
    a group of more than one match then carries no recency mark.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    assert not archive.matches_index().exists()
    assert aggregate_stage.match_order(archive) == []
    # And the whole stage still runs.
    assert not run(archive).skipped


def test_the_written_report_carries_every_levels_match_count(
    tmp_path: Path,
) -> None:
    """The count reaches ``report.json`` and not only the model.

    The stage's file is the contract between ``aggregate`` and ``render``, and
    it is the one place a field can be lost between them -- the same reason
    the win-loss record has a test here.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    assert data["sample"]["matches"] == 1
    for entry in data["maps"]:
        assert entry["sample"]["matches"] == 1
        for side_entry in entry["sides"]:
            assert side_entry["sample"]["matches"] == 1
            for group in side_entry["round_types"]:
                assert group["sample"]["matches"] == 1
                for point in group["positions"]:
                    assert point["matches_m"] == 1
                    for spot in point["areas"]:
                        assert spot["matches_m"] == 1
                        for bar in spot["players_dist"]:
                            assert bar["matches"] == 1
                            # One demo is one match, so its own match is the
                            # newest -- no index needed for that.
                            assert bar["newest"] is True


# --- The match order is a declared input (Story 4.9) ----------------------------


def _write_index(archive: ArchivePaths, matches: list[dict]) -> None:
    path = archive.matches_index()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-09-24T00:00:00+00:00",
                "competition_ids": [],
                "matches": matches,
            }
        ),
        encoding="utf-8",
    )


#: Two maps of two different FACEIT matches, named as ``select`` names them.
_M1 = "1-4c98a93e-19da-4baa-8633-f0f8d2e9a809"
_M2 = "1-59f69cad-5d14-47d5-85c5-805ecf208076"


def _marks(archive: ArchivePaths) -> set[object]:
    """Every recency mark in the written report."""
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    return {
        bar["newest"]
        for entry in data["maps"]
        for side in entry["sides"]
        for group in side["round_types"]
        for point in group["positions"]
        for spot in point["areas"]
        for bar in spot["players_dist"]
    }


def test_a_finish_time_arriving_later_re_runs_the_aggregate(
    tmp_path: Path,
) -> None:
    """The defect this input was declared for, end to end.

    ``discover`` writes a match with no ``finished_at`` -- 35 of the 66 in the
    developer's archive are like that -- so the first report has no recency
    mark. ``discover`` runs again and the times arrive. Before the match order
    was a declared input the second aggregate **skipped**, and the report kept
    saying nothing about recency while the manifest said it was up to date.
    """
    archive = build_archive(
        tmp_path, {f"{_M1}-0": TEAM, f"{_M2}-0": TEAM}, map_names={
            f"{_M1}-0": "de_nuke", f"{_M2}-0": "de_nuke"
        }
    )
    _write_index(
        archive,
        [{"match_id": _M1}, {"match_id": _M2}],
    )
    run(archive)
    assert _marks(archive) == {None}

    _write_index(
        archive,
        [
            {"match_id": _M1, "finished_at": "2026-09-13T18:04:44+00:00"},
            {"match_id": _M2, "finished_at": "2026-09-20T18:39:44+00:00"},
        ],
    )
    assert not run(archive).skipped
    assert _marks(archive) != {None}


def test_another_matchs_finish_time_does_not_re_run_the_aggregate(
    tmp_path: Path,
) -> None:
    """The reason the digest is narrow, and the cost of getting it wrong.

    ``discover`` rewrites ``matches.json`` on every run and fills in finish
    times for matches all over the competition. A digest of the file -- or of
    each own match's **global** rank -- would re-aggregate every team every
    time, and cascade into ``render``. What this stage reads is the order
    among **its own** matches, and a stranger gaining a time changes none of
    it.
    """
    archive = build_archive(
        tmp_path, {f"{_M1}-0": TEAM, f"{_M2}-0": TEAM}, map_names={
            f"{_M1}-0": "de_nuke", f"{_M2}-0": "de_nuke"
        }
    )
    dated = [
        {"match_id": _M1, "finished_at": "2026-09-13T18:04:44+00:00"},
        {"match_id": _M2, "finished_at": "2026-09-20T18:39:44+00:00"},
    ]
    _write_index(archive, dated)
    run(archive)
    # A match this team never played, newer than both, and the index's own
    # timestamp with it.
    _write_index(
        archive,
        [
            *dated,
            {
                "match_id": "1-63d01f95-4728-45d3-8f5a-d95ae1f58a79",
                "finished_at": "2026-09-27T18:00:00+00:00",
            },
        ],
    )
    assert run(archive).skipped


def test_the_two_own_matches_swapping_places_re_runs_the_aggregate(
    tmp_path: Path,
) -> None:
    """A corrected finish time is a changed answer, not a changed file.

    The digest keeps the **relative** order of the report's own matches, so a
    correction that puts them the other way round moves it -- which is exactly
    when the map's newest match changes and every mark in the chapter flips.
    """
    archive = build_archive(
        tmp_path, {f"{_M1}-0": TEAM, f"{_M2}-0": TEAM}, map_names={
            f"{_M1}-0": "de_nuke", f"{_M2}-0": "de_nuke"
        }
    )
    _write_index(
        archive,
        [
            {"match_id": _M1, "finished_at": "2026-09-13T18:04:44+00:00"},
            {"match_id": _M2, "finished_at": "2026-09-20T18:39:44+00:00"},
        ],
    )
    run(archive)
    _write_index(
        archive,
        [
            {"match_id": _M1, "finished_at": "2026-09-27T18:04:44+00:00"},
            {"match_id": _M2, "finished_at": "2026-09-20T18:39:44+00:00"},
        ],
    )
    assert not run(archive).skipped


def test_a_malformed_match_list_is_the_users_fault_and_says_so(
    tmp_path: Path,
) -> None:
    """Not a program fault: at the baseline this archive aggregated normally.

    ``read_matches_index`` validates that the file is JSON, that it is an
    object and that its ``schema_version`` is known, and nothing about
    ``matches`` -- so before this check ``null`` raised ``TypeError`` and a
    list of strings raised ``AttributeError``, both reported to the user as a
    fault in the program.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    archive.matches_index().parent.mkdir(parents=True, exist_ok=True)
    for broken in (None, ["1-abc"], {"a": 1}):
        archive.matches_index().write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "generated_at": "2026-09-24T00:00:00+00:00",
                    "matches": broken,
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(PappascoutError, match="no readable match list"):
            aggregate_stage.match_order(archive)


def test_a_match_with_no_finish_time_is_still_only_skipped(
    tmp_path: Path,
) -> None:
    """The line between malformed and valid-but-unusable, in one test."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    _write_index(
        archive,
        [
            {"match_id": "1-dated", "finished_at": "2026-09-20T18:39:44+00:00"},
            {"match_id": "1-undated", "finished_at": None},
            {"match_id": "1-no-key-at-all"},
        ],
    )
    assert aggregate_stage.match_order(archive) == ["1-dated"]


# --- Who and when: the opponent and the date (Story 4.10) -----------------------


#: The two team names the fixtures below use. **Invented and not the
#: archive's**: the repository is public, the denylist that guards it is
#: machine-local (AD-12), and nothing in the lookup depends on what the
#: string is -- it depends on the player ids beside it.
_OURS = "Kotijoukkue"
_THEIRS = "Vastarannan kiiski"
#: A second invented opponent, for the rows that must not share a name.
_THEIRS_LATER = "Lumihanki"

#: The subject team's players as ``build_archive`` writes them into the
#: tables, and therefore as they reach ``TeamSources.roster``.
_OUR_PLAYERS = [f"{TEAM}-p{i}" for i in range(5)]

#: Five ids that are on no subject roster in these fixtures.
_THEIR_PLAYERS = [f"{OPPONENT}-p{i}" for i in range(5)]


def _entry(
    match_id: str,
    *,
    ours: list[str] | None = None,
    theirs: list[str] | None = None,
    finished_at: str | None = "2026-09-20T18:39:44+00:00",
    substitutes: list[str] | None = None,
) -> dict:
    """One match index row with two named teams, as ``discover`` writes it."""
    row: dict = {
        "match_id": match_id,
        "teams": [
            {
                "name": _OURS,
                "roster": _OUR_PLAYERS if ours is None else ours,
                "substitutes": substitutes or [],
            },
            {
                "name": _THEIRS,
                "roster": _THEIR_PLAYERS if theirs is None else theirs,
                "substitutes": [],
            },
        ],
    }
    if finished_at is not None:
        row["finished_at"] = finished_at
    return row


def _facts(archive: ArchivePaths) -> dict:
    """The facts the stage reads for the subject team."""
    sources = collect_team(archive, TEAM, thresholds())
    return dict(
        aggregate_stage.read_match_index(
            archive, aggregate_stage._match_rosters(sources)
        ).facts
    )


def test_the_opponent_is_the_side_that_shares_no_player(tmp_path: Path) -> None:
    """Whose match this is, is not written in the index entry.

    A row names two teams and nothing in it says which of them the report is
    about. The subject is recognised by the players the demos were observed
    to hold, which is the only observation this stage has: it does not read
    the team index (see the module docstring), and a name comparison would
    rest on a string that changes between matches.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1)])
    assert _facts(archive)[_M1].opponent == _THEIRS


def test_the_side_is_recognised_from_the_substitutes_too(tmp_path: Path) -> None:
    """A stand-in is on our side and not on theirs.

    The index keeps a squad's substitutes in a field of their own, and a map
    played by one of them would otherwise make our own side look like a
    stranger -- and with both sides then strangers, the row would lose its
    name. Measured 2026-09-24: every one of the archive's own matches lists
    three substitutes beside the five regulars.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1, ours=[], substitutes=_OUR_PLAYERS)])
    assert _facts(archive)[_M1].opponent == _THEIRS


def test_no_opponent_is_named_when_both_sides_are_strangers(
    tmp_path: Path,
) -> None:
    """Two candidates is not a choice, so the row says the name is missing.

    The report would otherwise pick one of them, and a wrong opponent is
    worse than no opponent because it reads exactly like a right one.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1, ours=["nobody-1"])])
    fact = _facts(archive)[_M1]
    assert fact.opponent is None
    # The date still comes through: the two absences are independent.
    assert fact.played_on == date(2026, 9, 20)


def test_no_opponent_is_named_when_a_player_is_on_both_sides(
    tmp_path: Path,
) -> None:
    """No candidate either, and for the opposite reason. Same answer.

    A player listed in both squads -- a transfer the index has not caught up
    with -- makes both sides ours. There is then nothing to name, and naming
    the side that happens to come second would be a coin toss.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(
        archive, [_entry(_M1, theirs=[*_THEIR_PLAYERS, _OUR_PLAYERS[0]])]
    )
    assert _facts(archive)[_M1].opponent is None


def test_an_entry_that_names_no_opponent_still_places_the_match(
    tmp_path: Path,
) -> None:
    """A malformed ``teams`` costs the name and nothing else.

    The match is still in the index, so the report says the opponent is not
    known and not that the match is outside the index -- two different things
    to tell a reader who is deciding whether to go looking.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(
        archive,
        [{"match_id": _M1, "finished_at": "2026-09-20T18:39:44+00:00"}],
    )
    fact = _facts(archive)[_M1]
    assert fact.opponent is None
    assert fact.played_on == date(2026, 9, 20)


def test_a_match_with_no_finish_time_is_still_named(tmp_path: Path) -> None:
    """The order leaves it out; the facts keep it.

    This is the state in which the file's two readings disagree, and the
    reason they are two fields: 35 of the archive's 66 indexed matches carry
    no ``finished_at`` and every one of them names two teams. Dropping the
    name along with the date would throw away the half the index does hold.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1, finished_at=None)])
    reading = aggregate_stage.read_match_index(archive, {_M1: frozenset(_OUR_PLAYERS)})
    assert reading.order == ()
    assert reading.facts[_M1].played_on is None
    assert reading.facts[_M1].opponent == _THEIRS


def test_the_date_is_the_day_the_match_finished(tmp_path: Path) -> None:
    """A day and not a moment, and read rather than sliced off the string.

    An unparseable value costs the date and nothing else: the row then says
    the day is missing, which is true, where a slice of the first ten
    characters would print whatever they happened to be.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM, f"{_M2}-0": TEAM})
    _write_index(
        archive,
        [
            _entry(_M1, finished_at="2026-08-30T18:25:59+00:00"),
            _entry(_M2, finished_at="eilen illalla"),
        ],
    )
    facts = _facts(archive)
    assert facts[_M1].played_on == date(2026, 8, 30)
    assert facts[_M2].played_on is None
    assert facts[_M2].opponent == _THEIRS


def test_without_an_index_there_are_no_facts_and_that_is_not_an_error(
    tmp_path: Path,
) -> None:
    """The state two of the three archive teams are in.

    An empty mapping is the honest answer and it is what makes every row say
    the match is not in the index -- which is a claim about the archive and
    true of it.
    """
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    assert not archive.matches_index().exists()
    reading = aggregate_stage.read_match_index(archive, {_M1: frozenset(_OUR_PLAYERS)})
    assert reading.order == ()
    assert reading.facts == {}


def test_the_written_report_carries_the_date_and_the_opponent(
    tmp_path: Path,
) -> None:
    """End to end: the values reach ``report.json`` and not only the reader.

    Two demos of the same map from two different matches, so the list is
    ordered and both rows have to be right -- one demo would pass with a
    lookup that ignored the match key entirely.
    """
    archive = build_archive(
        tmp_path,
        {f"{_M1}-0": TEAM, f"{_M2}-0": TEAM},
        map_names={f"{_M1}-0": "de_nuke", f"{_M2}-0": "de_nuke"},
    )
    newer = _entry(_M2, finished_at="2026-09-20T18:39:44+00:00")
    # A second name, so that the binding of opponent to match is checked by
    # the name and not only by the date beside it: with one name shared by
    # both rows, a lookup that returned the wrong match's opponent would be
    # invisible here.
    newer["teams"][1]["name"] = _THEIRS_LATER
    _write_index(
        archive,
        [_entry(_M1, finished_at="2026-09-13T18:04:44+00:00"), newer],
    )
    run(archive)
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    rows = data["maps"][0]["played_maps"]
    assert [row["map_demo_id"] for row in rows] == [f"{_M2}-0", f"{_M1}-0"]
    assert [row["played_on"] for row in rows] == ["2026-09-20", "2026-09-13"]
    assert [row["opponent"] for row in rows] == [_THEIRS_LATER, _THEIRS]
    assert [row["indexed"] for row in rows] == [True, True]


def test_a_demo_the_index_does_not_hold_is_written_as_unindexed(
    tmp_path: Path,
) -> None:
    """The common case, end to end: a hand-imported demo beside a league one."""
    archive = build_archive(
        tmp_path,
        {f"{_M1}-0": TEAM, "Nuke_vs_hand": TEAM},
        map_names={f"{_M1}-0": "de_nuke", "Nuke_vs_hand": "de_nuke"},
    )
    _write_index(archive, [_entry(_M1)])
    run(archive)
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    rows = {row["map_demo_id"]: row for row in data["maps"][0]["played_maps"]}
    assert rows["Nuke_vs_hand"] == {
        "map_demo_id": "Nuke_vs_hand",
        "indexed": False,
        "played_on": None,
        "opponent": None,
    }
    assert rows[f"{_M1}-0"]["opponent"] == _THEIRS


def test_a_finish_day_moving_re_runs_the_aggregate(tmp_path: Path) -> None:
    """The half Story 4.9's digest could not see.

    The two matches keep their order relative to each other, so ``placed`` is
    unchanged and so was the whole digest before Story 4.10 widened it. The
    printed date moves by a week. Without the facts in the digest the second
    run **skips** and the report goes on stating the old day.
    """
    archive = build_archive(
        tmp_path,
        {f"{_M1}-0": TEAM, f"{_M2}-0": TEAM},
        map_names={f"{_M1}-0": "de_nuke", f"{_M2}-0": "de_nuke"},
    )
    _write_index(
        archive,
        [
            _entry(_M1, finished_at="2026-09-13T18:04:44+00:00"),
            _entry(_M2, finished_at="2026-09-20T18:39:44+00:00"),
        ],
    )
    run(archive)
    assert run(archive).skipped, "precondition: nothing else has changed"

    _write_index(
        archive,
        [
            _entry(_M1, finished_at="2026-09-06T18:04:44+00:00"),
            _entry(_M2, finished_at="2026-09-20T18:39:44+00:00"),
        ],
    )
    assert not run(archive).skipped
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    days = {row["played_on"] for row in data["maps"][0]["played_maps"]}
    assert days == {"2026-09-20", "2026-09-06"}


def test_an_opponent_renaming_itself_re_runs_the_aggregate(
    tmp_path: Path,
) -> None:
    """The other half, and the one nothing about the order can reach.

    A team that changes its name on FACEIT changes a **printed word** and not
    a single number, so every other input is identical. Left out of the
    digest, the report would go on naming a team that no longer exists under
    that name, and only ``--force`` would recover it.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1)])
    run(archive)
    assert run(archive).skipped, "precondition: nothing else has changed"

    renamed = _entry(_M1)
    renamed["teams"][1]["name"] = "Uusi nimi"
    _write_index(archive, [renamed])
    assert not run(archive).skipped
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    assert data["maps"][0]["played_maps"][0]["opponent"] == "Uusi nimi"


def test_a_stranger_renaming_itself_does_not_re_run_the_aggregate(
    tmp_path: Path,
) -> None:
    """The digest stayed narrow when it was widened.

    ``discover`` rewrites the whole competition's matches on every run, so a
    digest that covered every row's name would re-aggregate every team after
    every ``discover`` and cascade into ``render`` -- exactly what Story 4.9
    kept the global rank out of the digest to avoid.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    other = _entry("1-63d01f95-4728-45d3-8f5a-d95ae1f58a79")
    _write_index(archive, [_entry(_M1), other])
    run(archive)

    other["teams"][1]["name"] = "Jonkun muun uusi nimi"
    _write_index(archive, [_entry(_M1), other])
    assert run(archive).skipped


def test_the_match_index_is_read_once_per_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digest and the report come out of the **same** reading.

    ``run`` states this as its own guarantee, and it did not hold: Story 4.9
    made the reading in ``run`` and then made it again inside ``_aggregate``,
    whose argument ``run`` never passed. A ``discover`` landing between the
    two would write a manifest describing a report that was never built --
    and the next run would skip, so the mismatch would persist.

    Counting the reads is the only way to see it: both readings are of the
    same file and give the same answer whenever nothing changes in between,
    which is every test but this one.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1)])
    reads = 0
    original = aggregate_stage.read_match_index

    def counted(*args, **kwargs):
        nonlocal reads
        reads += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(aggregate_stage, "read_match_index", counted)
    run(archive)
    assert reads == 1, reads


# --- Who and when: the cases the rule's docstring enumerates (Story 4.10) ------
#
# One test per case, which is the rule this review round produced: when a
# docstring enumerates cases, every case gets a test. ``_opponent_name``'s
# list was three rows long and two of them shipped unguarded.


def test_a_row_naming_one_side_names_no_opponent(tmp_path: Path) -> None:
    """The arity case, and the code's own text already promised it.

    The shipped rule said the opponent is the side sharing no player with us,
    and its docstring listed "the row names one team" among the states that
    answer ``None`` -- while the code returned that one team's name. Measured
    before the fix: a single entry disjoint from us came back as the
    opponent.

    Reachable in kind and not in this archive:
    :func:`~pappascout.adapters.faceit._to_match` builds ``teams`` from the
    payload's faction mapping keeping only the mappings, so a bye, a forfeit
    or an un-drawn opponent yields one entry. Measured 2026-09-24: all 66
    rows of the developer's index carry exactly two, so it is latent.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(
        archive,
        [
            {
                "match_id": _M1,
                "finished_at": "2026-09-20T18:39:44+00:00",
                "teams": [{"name": _THEIRS, "roster": _THEIR_PLAYERS}],
            }
        ],
    )
    fact = _facts(archive)[_M1]
    assert fact.opponent is None
    # The date is unaffected: only the side lookup failed.
    assert fact.played_on == date(2026, 9, 20)


def test_a_row_naming_three_sides_names_no_opponent(tmp_path: Path) -> None:
    """The other arity case. One side disjoint is not one side identified.

    With three entries and one of them a stranger, the shipped rule named
    that stranger: it counted candidates for "not us" and never checked that
    what was left was one side, and ours.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(
        archive,
        [
            {
                "match_id": _M1,
                "finished_at": "2026-09-20T18:39:44+00:00",
                "teams": [
                    {"name": _OURS, "roster": _OUR_PLAYERS[:2]},
                    {"name": _THEIRS, "roster": _THEIR_PLAYERS},
                    {"name": "Kolmas", "roster": _OUR_PLAYERS[2:]},
                ],
            }
        ],
    )
    assert _facts(archive)[_M1].opponent is None


def test_a_lineup_of_strangers_does_not_make_us_our_own_opponent(
    tmp_path: Path,
) -> None:
    """The case that must not ship, and the one the shipped rule got wrong.

    The subject fields five players none of whom is in its own registered
    squad, and one of them is registered with the opponent. The side that
    shares no player with us is then **ours**, and the shipped rule printed
    our own name as the opponent -- the worst wrong answer available, because
    it reads exactly like a right one.

    Closed by the clause that the subject's side must hold **every** player
    observed in the match: here neither side does, so neither can be the
    subject and nobody is named.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(
        archive,
        [
            _entry(
                _M1,
                # Our own registered squad holds nobody we actually played.
                ours=["registered-1", "registered-2"],
                # ...and one of the players we did play is registered there.
                theirs=[*_THEIR_PLAYERS, _OUR_PLAYERS[0]],
            )
        ],
    )
    assert _facts(archive)[_M1].opponent is None


def test_a_player_the_index_lists_nowhere_costs_only_that_match() -> None:
    """What the rule costs, and that the cost is confined to one match.

    "The subject's side holds **every** player observed in the match" means
    a match in which the subject fielded somebody the index lists nowhere has
    no opponent. That is the safe direction -- the alternative printed a name
    -- and it is per match because the comparison set is per match
    (:func:`~pappascout.stages.aggregate._match_rosters`).

    **This is the test that separates the two comparison sets.** With the
    team's whole-sample roster, which the first version used, one
    unregistered player would silence the opponent on *every* match of the
    report, including the ones he did not play: the union carries him into
    each comparison. Here the two matches are given their own players, and
    only the second loses its name.

    Built on the reading function rather than on an archive, because what is
    under test is the rule and not the plumbing: two lineups joined into one
    team need a fixture forty lines long and would add nothing to the claim.
    """
    first = frozenset(_OUR_PLAYERS)
    second = frozenset({*_OUR_PLAYERS[:4], "never-registered"})
    reading = aggregate_stage.MatchIndexReading(
        order=(_M2, _M1),
        facts=aggregate_stage._facts_of(
            [
                _entry(_M1, finished_at="2026-09-13T18:04:44+00:00"),
                _entry(_M2, finished_at="2026-09-20T18:39:44+00:00"),
            ],
            {_M1: first, _M2: second},
        ),
    )
    assert reading.facts[_M1].opponent == _THEIRS
    assert reading.facts[_M2].opponent is None
    # Both are still in the index and both still carry their day.
    assert reading.facts[_M2].played_on == date(2026, 9, 20)
    assert first != second, (
        "precondition: the two matches must have different players, or this "
        "test cannot tell a per-match set from the team's union"
    )


def test_the_comparison_set_is_the_players_of_that_matchs_demos() -> None:
    """:func:`_match_rosters` keys on the match and unions only its lineups.

    Asserted on the mapping itself and not through a name, because this is
    the value the rule above rests on: were it to become the team's whole
    roster again, every other test in this block would still pass on an
    archive whose squads happen to be stable -- which the developer's is.

    The two maps of one ``best_of`` share a key, and a substitution inside it
    unions the two lineups and nothing wider.
    """
    sources = TeamSources(
        team_key=TEAM,
        lineup_keys=["one", "two"],
        demos=[("one", f"{_M1}-0"), ("two", f"{_M1}-1"), ("one", f"{_M2}-0")],
        roster=["a", "b", "c", "d"],
        missing=[],
        lineup_players={
            "one": frozenset({"a", "b", "c"}),
            "two": frozenset({"a", "b", "d"}),
        },
    )
    rosters = aggregate_stage._match_rosters(sources)

    assert set(rosters) == {_M1, _M2}
    # The best_of's two maps came from two lineups: their union, and only it.
    assert rosters[_M1] == frozenset({"a", "b", "c", "d"})
    # The other match saw one lineup, so it is narrower than the team's union.
    assert rosters[_M2] == frozenset({"a", "b", "c"})
    assert rosters[_M2] < frozenset(sources.roster)


def test_a_match_with_no_demo_of_ours_gets_no_opponent(tmp_path: Path) -> None:
    """Nothing was observed in it, so no side can be recognised.

    Such a match is still **in** the facts -- the index holds it and
    ``indexed`` says so -- and no reader asks for its name: the report looks
    up only its own demos' matches. The value is asserted rather than left
    unstated, because the alternative would be a name resolved against some
    other match's players.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    stranger = "1-63d01f95-4728-45d3-8f5a-d95ae1f58a79"
    _write_index(archive, [_entry(_M1), _entry(stranger)])
    facts = _facts(archive)
    assert facts[_M1].opponent == _THEIRS
    assert stranger in facts
    assert facts[stranger].opponent is None
    assert facts[stranger].played_on == date(2026, 9, 20)


def test_an_offset_is_converted_and_not_sliced(tmp_path: Path) -> None:
    """The UTC date, which two docstrings claimed before the code did it.

    ``2026-09-21T01:30:00+03:00`` is 22:30 UTC on the **20th**, and taking
    ``.date()`` off the parsed value gave the 21st. ``discover`` writes every
    value ``+00:00`` today -- measured 2026-09-24, all 31 dated rows -- so
    nothing in the archive showed it, and the format permits the offset.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(
        archive, [_entry(_M1, finished_at="2026-09-21T01:30:00+03:00")]
    )
    assert _facts(archive)[_M1].played_on == date(2026, 9, 20)


def test_a_timestamp_without_a_zone_yields_no_date(tmp_path: Path) -> None:
    """Its day depends on a zone nobody wrote down.

    This story's answer to an unknown is to say it is unknown, so the row
    states that the date is missing rather than picking the likely reading.
    It costs nothing today -- no naive value is in the index -- and the order
    is unaffected, because that sorts the raw strings.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    _write_index(archive, [_entry(_M1, finished_at="2026-09-20T18:39:44")])
    fact = _facts(archive)[_M1]
    assert fact.played_on is None
    # Still indexed and still named: only the day is unknown.
    assert fact.opponent == _THEIRS


def test_a_name_that_is_not_a_string_is_printed_as_it_stands(
    tmp_path: Path,
) -> None:
    """The index is free text and the report quotes it.

    A test rather than only a sentence in the prose, because the alternative
    -- refusing a name that is not a string -- would silently drop a real
    opponent over a type, and a reader should see which of the two was
    chosen.
    """
    archive = build_archive(tmp_path, {f"{_M1}-0": TEAM})
    numeric = _entry(_M1)
    numeric["teams"][1]["name"] = 123
    _write_index(archive, [numeric])
    assert _facts(archive)[_M1].opponent == "123"


def test_the_short_reports_source_changes_the_params_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Story 5.2, review round 2: the short report's rules are code
    constants (the burst time, the floor dwell), so the stage hashes the
    module's source, as ``render`` hashes its own: an edit re-runs it."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    first = Manifest.read(archive.report_manifest(TEAM)).params_hash
    source = Path(aggregate_stage.short_report_module.__file__)
    edited = tmp_path / "short_report.py"
    edited.write_text(
        source.read_text(encoding="utf-8").replace(
            "REPLAY_FLOOR_DWELL_SECONDS = 1.0", "REPLAY_FLOOR_DWELL_SECONDS = 2.0"
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        aggregate_stage, "short_report_module", type("M", (), {"__file__": str(edited)})
    )
    result = run(archive)
    assert not result.skipped
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash != first


def test_the_callout_table_changes_the_params_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Story 4.13, AD-13: the callout table is an input to the parameter hash,
    so editing a callout or a junction runs the stage again -- and reading
    the same table again does not. Mutated through the stage's own name for
    the loader, because the stage reads the file shipped with the code."""
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM})
    run(archive)
    first = Manifest.read(archive.report_manifest(TEAM)).params_hash
    run(archive)
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash == first

    real = aggregate_stage.load_callouts

    def edit(**update):
        def edited(map_pool: list[str]):
            table = real(map_pool)
            lobby = table["de_nuke"]["Lobby"]
            table["de_nuke"]["Lobby"] = lobby.model_copy(update=update)
            return table

        return edited

    # Provenance changes no route, so it does not re-run the stage.
    monkeypatch.setattr(
        aggregate_stage, "load_callouts", edit(note="an edited note", neighbours=9)
    )
    assert run(archive).skipped
    assert Manifest.read(archive.report_manifest(TEAM)).params_hash == first

    # Each of the four fields that change a route does.
    for update in (
        {"callout": "aula"},
        {"junction": False, "junction_source": None},
        {"coarse": True},
        {"confidence": "inferred"},
    ):
        monkeypatch.setattr(aggregate_stage, "load_callouts", edit(**update))
        assert not run(archive).skipped, update
        edited_hash = Manifest.read(archive.report_manifest(TEAM)).params_hash
        assert edited_hash != first, update
        monkeypatch.setattr(aggregate_stage, "load_callouts", real)
        run(archive)
