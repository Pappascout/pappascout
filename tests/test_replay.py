"""Tests for the short report's 2D replay (Story 5.2).

The lead's phase 2 decisions (``spec-5-2-round-replay.md``, "His answers on
the sample (2026-10-15)"): ``parse`` writes every round's tracks at four a
second, cut from the point cloud's read, and the grenades' bursts by the
game's own events; ``aggregate`` puts the shown rounds' replays into
``report.json``; ``render`` draws them. The replay runs to the round's end,
HE and flashes show briefly at their burst, a "nimet" toggle (off by
default) names the scouted team's players, and starting one replay pauses
the others.

The script's behaviour is tested by running it in node against a small
stand-in for the page (``_JS_HARNESS``), whose slider sanitises its value as
a browser does; without node those tests skip and say so. Every name in this
file is made up.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd
import polars as pl
import pytest
from PIL import Image

from conftest import require_replay
from pappascout.adapters import demo_parser as dp
from pappascout.adapters.demo_parser import Demoparser2Adapter
from pappascout.adapters.protocols import ParseDiagnostics
from pappascout.cli import _render_parse
from pappascout.domain.report import (
    PictureFit,
    PictureFloor,
    MapPicture,
    ReplayGrenade,
    ReplayTrack,
    Report,
    ShortDeath,
    ShortReplay,
)
from pappascout.domain.schemas import TRACKS
from pappascout.domain.short_report import (
    REPLAY_BURST_SECONDS,
    REPLAY_FLOOR_DWELL_SECONDS,
    _rules,
    _track_steps,
    short_rounds_for,
)
from pappascout.errors import ParseError
from pappascout.render.short import (
    DOT_RADIUS,
    FLASH_RADIUS,
    HE_RADIUS,
    REPLAY_FIRE_RADIUS,
    REPLAY_GRENADE_CODE,
    REPLAY_NAMES_FI,
    SIDE_COLOUR,
    _legend,
    _projector,
    _replay_data,
    _rgb,
    render_short_report,
)
from test_calibration import CALIBRATION_DEMOS
from test_demo_parser_logic import (
    A_PLAYERS,
    B_PLAYERS,
    AREA_SNAP_UNITS,
    DEMO_MAGIC,
    UTILITY,
    _sample_rows,
    build,
    long_match,
)
from test_short_report import (
    DEMO,
    FOE,
    LOBBY,
    OWN,
    RULES,
    TWO_FLOORS,
    _base_image,
    _built,
    _png,
    burst,
    death,
    grenade,
    one,
    row,
)
from test_short_report import build as build_short
from test_stage_aggregate import TEAM, build_archive
from test_stage_aggregate import run as aggregate_run
from test_stage_parse import (  # noqa: F401 - pytest fixtures
    FakeParser,
    MAP_DEMO_ID,
    archive,
    build_bursts,
    build_events,
    build_rounds,
    demo,
    parse_settings,
    run_parse,
)

TICK_RATE = 64.0


# -- The parse: tracks ----------------------------------------------------------------


def _every_tick(
    fake,
    *,
    no_life_state: tuple[str, ...] = (),
    not_finite: tuple[str, ...] = (),
    float_ids: bool = False,
):
    """The fake's whole-demo read returns every tick of every round, with
    the sample rows' positions -- the real read holds every tick.
    ``no_life_state``: these players' rows have a position and no life
    state. ``not_finite``: these players' x is infinite. ``float_ids``: the
    steamids are numbers, and one row has none, so pandas makes the column
    floats -- as it does to a real demo's."""
    original = fake.parse_ticks

    def parse_ticks(props, *, ticks=None):
        if ticks is not None:
            return original(props, ticks=ticks)
        fake.tick_calls.append((tuple(props), ()))
        rows = [
            r
            for spec in fake.rounds_model
            if spec.freeze_tick is not None and spec.end_tick is not None
            for tick in range(spec.freeze_tick, spec.end_tick + 1)
            for r in _sample_rows(spec, tick)
        ]
        for r in rows:
            if r["steamid"] in no_life_state:
                r[dp._LIFE_STATE] = None
            if r["steamid"] in not_finite:
                r[dp._X] = float("inf")
        columns = [*props, "tick", "steamid", "name"]
        frame = pd.DataFrame(
            [{n: r.get(n) for n in columns} for r in rows], columns=columns
        )
        if float_ids:
            extra = frame.iloc[[0]].assign(steamid=None)
            frame = pd.concat([frame, extra], ignore_index=True)
            frame["steamid"] = pd.to_numeric(frame["steamid"])
        return frame

    fake.parse_ticks = parse_ticks
    return fake


def _parse(fake, tmp_path: Path, **adapter: Any):
    """The adapter's tables and the adapter, for its diagnostics."""
    path = tmp_path / "fake.dem"
    path.write_bytes(DEMO_MAGIC + b"\x00" + b"x" * 64)
    adapter_ = Demoparser2Adapter(
        exclude_weapons=UTILITY, area_snap_units=AREA_SNAP_UNITS, **adapter
    )
    adapter_._open = lambda *args, **kwargs: fake  # type: ignore[method-assign]
    return adapter_.parse_demo(path, (2.0, 5.0)), adapter_


def test_tracks_are_four_a_second_and_end_on_the_rounds_end_tick(
    tmp_path: Path,
) -> None:
    """410 ticks: steps at 0, 16, ... 400 (0-6.25 s), and the end tick 410
    itself (6.40625 s) last -- between two steps, as a round's end is."""
    rounds = long_match(played=1, duration=410)
    tables, _ = _parse(_every_tick(build(rounds)), tmp_path)
    tracks = tables.tracks
    expected = [k * 0.25 for k in range(26)] + [410 / TICK_RATE]
    for player in [*A_PLAYERS, *B_PLAYERS]:
        mine = tracks.filter(pl.col("player_id") == player).sort("t_s")
        assert mine["t_s"].to_list() == expected, player
    assert set(tracks.filter(pl.col("player_id").is_in(A_PLAYERS))["side"]) == {"T"}
    assert set(tracks.filter(pl.col("player_id").is_in(B_PLAYERS))["side"]) == {"CT"}
    assert tracks["round_no"].null_count() == tracks.height  # the stage numbers


def test_a_track_carries_the_lineup_of_the_side_its_player_was_on(
    tmp_path: Path,
) -> None:
    """The adapter's own tables, across a side swap: every track row has the
    side and the lineup its player's sample rows have in that round, and fed
    on to the replay, only the scouted lineup's tracks carry an id. A track
    with the other side's lineup would make the opponent the scouted team
    and write his ids into ``report.json``."""
    rounds = long_match(played=2, duration=400)
    rounds[1].a_side = "CT"
    tables, _ = _parse(_every_tick(build(rounds)), tmp_path)
    cols = ["round_raw", "player_id", "side", "lineup_key"]
    tracked = tables.tracks.select(cols).unique()
    sampled = tables.ticks.select(cols).unique()
    assert tracked.height == 2 * len(A_PLAYERS + B_PLAYERS)
    assert tracked.sort(cols).equals(sampled.sort(cols))
    a_key = sampled.filter(pl.col("player_id") == A_PLAYERS[0])["lineup_key"][0]
    assert set(sampled.filter(pl.col("player_id") == B_PLAYERS[0])["side"]) == {
        "T",
        "CT",
    }

    numbered = tables.tracks.with_columns(
        pl.lit(DEMO).alias("map_demo_id"), pl.col("round_raw").alias("round_no")
    )
    for number in (1, 2):
        (shown,) = short_rounds_for(
            [row("pistol", round_no=number)],
            [],
            [],
            [],
            [a_key],
            {DEMO: 0},
            None,
            rounds=[],
            tracks=numbered.filter(pl.col("round_no") == number),
            bursts=[],
            picture=None,
            track_steps={DEMO: 0.25},
        )
        assert shown.replay is not None
        named = {t.player_id for t in shown.replay.tracks if t.own}
        assert named == set(A_PLAYERS)
        assert all(t.player_id is None for t in shown.replay.tracks if not t.own)
        a_side = "T" if number == 1 else "CT"
        assert {t.side for t in shown.replay.tracks if t.own} == {a_side}


def test_a_float_steamid_column_still_names_its_players(tmp_path: Path) -> None:
    """One row with no steamid turns pandas' column into floats; the tracks
    read it through the integer (``_thrower_id``), so ``1001`` stays
    ``"1001"`` and not ``"1001.0"``, which would match no player."""
    rounds = long_match(played=1, duration=100)
    rounds[0].a_players = ["1001", "1002", "1003", "1004", "1005"]
    rounds[0].b_players = ["2001", "2002", "2003", "2004", "2005"]
    tables, _ = _parse(_every_tick(build(rounds), float_ids=True), tmp_path)
    assert set(tables.tracks["player_id"]) == {
        *rounds[0].a_players,
        *rounds[0].b_players,
    }


def test_a_pawnless_or_half_read_player_has_no_track_rows(
    tmp_path: Path,
) -> None:
    rounds = long_match(played=1, duration=100)
    rounds[0].sample_pawnless = (A_PLAYERS[1],)
    rounds[0].a_dead_at_sample = 1  # A_PLAYERS[0] is dead
    fake = _every_tick(
        build(rounds), no_life_state=(A_PLAYERS[3],), not_finite=(B_PLAYERS[0],)
    )
    tables, _ = _parse(fake, tmp_path)
    tracks = tables.tracks
    assert tracks.filter(pl.col("player_id") == A_PLAYERS[1]).is_empty()
    # A position with no life state is a pawn half read, not a row: neither
    # alive nor dead can be claimed for it. An infinite position is no
    # position.
    assert tracks.filter(pl.col("player_id") == A_PLAYERS[3]).is_empty()
    assert tracks.filter(pl.col("player_id") == B_PLAYERS[0]).is_empty()
    dead = tracks.filter(pl.col("player_id") == A_PLAYERS[0])
    assert not dead.is_empty() and not dead["is_alive"].any()
    assert tracks.filter(pl.col("player_id") == A_PLAYERS[2])["is_alive"].all()


def test_the_stage_numbers_the_tracks_and_drops_the_warmup(
    parse_settings, archive, demo
) -> None:
    rounds = build_rounds(played=3, warmup=1)
    run_parse(parse_settings, archive, FakeParser(rounds), demo)
    tracks = pl.read_parquet(archive.parsed_table(MAP_DEMO_ID, "tracks"))
    assert sorted(tracks["round_no"].unique().to_list()) == [1, 2, 3]
    assert set(tracks["map_demo_id"]) == {MAP_DEMO_ID}


@pytest.mark.parametrize(
    "change",
    [
        ("TRACK_STEP_SECONDS", 0.5),
        ("BURST_MATCH_TICKS", 6),
        ("BURST_EVENTS", {**dp.BURST_EVENTS, "decoy_started": (None, frozenset())}),
        # An event's expiry, and its types, each on its own.
        (
            "BURST_EVENTS",
            {**dp.BURST_EVENTS, "hegrenade_detonate": ("x", frozenset({"he"}))},
        ),
        (
            "BURST_EVENTS",
            {**dp.BURST_EVENTS, "hegrenade_detonate": (None, frozenset({"smoke"}))},
        ),
    ],
)
def test_the_parse_hash_holds_the_codes_parse_constants(
    parse_settings, monkeypatch: pytest.MonkeyPatch, change
) -> None:
    """The track step and the burst rules are code, not settings: a change
    must still reparse the archive, so the stage hashes them. The fire's
    radius is a ``[parse]`` setting and in the hash with the section."""
    from pappascout.stages import parse as parse_stage

    name, value = change
    before = parse_stage._params_hash(parse_settings)
    target = parse_stage if name == "TRACK_STEP_SECONDS" else dp
    monkeypatch.setattr(target, name, value)
    assert parse_stage._params_hash(parse_settings) != before


def test_the_fire_radius_setting_reaches_the_hash_and_the_adapter(
    parse_settings,
) -> None:
    from pappascout.stages import parse as parse_stage

    wider = parse_settings.model_copy(update={"fire_match_units": 200.0})
    assert parse_stage._params_hash(wider) != parse_stage._params_hash(
        parse_settings
    )
    assert parse_stage.default_parser(wider).fire_match_units == 200.0


@pytest.mark.parametrize("table", ["tracks", "bursts"])
def test_a_missing_or_outdated_replay_table_reparses(
    parse_settings, archive, demo, table: str
) -> None:
    """Both tables are expected outputs and held to their contract: an
    archive without one, or with one of an old shape, is parsed again
    without ``--force``."""
    parser = FakeParser()
    run_parse(parse_settings, archive, parser, demo)
    path = archive.parsed_table(MAP_DEMO_ID, table)
    path.unlink()
    assert not run_parse(parse_settings, archive, parser, demo).skipped
    assert path.is_file()
    pl.read_parquet(path).drop("x").write_parquet(path)
    assert not run_parse(parse_settings, archive, parser, demo).skipped
    assert run_parse(parse_settings, archive, parser, demo).skipped
    assert parser.calls == 3


def test_the_run_reports_unmatched_bursts_and_the_replays_rows(
    parse_settings, archive, demo
) -> None:
    parser = FakeParser()
    parser.diagnostics = ParseDiagnostics(
        tick_rate=64.0, tick_rate_measured=True, rounds_seen=3,
        bursts_without_grenade=3,
    )
    result = run_parse(parse_settings, archive, parser, demo)
    assert result.stats["bursts_without_grenade"] == 3
    text = _render_parse(result, regulation_rounds=24)
    assert "Burst unmatched" in text
    tracks = pl.read_parquet(archive.parsed_table(MAP_DEMO_ID, "tracks"))
    bursts = pl.read_parquet(archive.parsed_table(MAP_DEMO_ID, "bursts"))
    assert (result.stats["track_rows"], result.stats["bursts"]) == (
        tracks.height,
        bursts.height,
    )
    assert f"{tracks.height} track rows, {bursts.height} grenade bursts" in text
    skipped = run_parse(parse_settings, archive, parser, demo)
    assert skipped.skipped and skipped.stats["track_rows"] == tracks.height


# -- The parse: bursts ----------------------------------------------------------------


def _thrown(tables, gtype: str) -> list[dict[str, Any]]:
    events = tables.events
    return events.filter(
        (pl.col("event_kind") == "grenade_thrown") & (pl.col("grenade_type") == gtype)
    ).sort("t_s").to_dicts()


def _burst_row(tick: int, entity: int, x: float = 0.0) -> dict[str, Any]:
    return {"tick": tick, "entityid": entity, "x": x, "y": 0.0, "z": 0.0}


def test_smoke_he_and_flash_bursts_match_their_trajectory_by_id_and_window(
    tmp_path: Path,
) -> None:
    """The game recycles an entity id (the events table's measured fact):
    two smokes share id 7, and each burst matches the trajectory whose window
    holds it -- from the throw to two ticks after its last point. An expiry
    is its own burst's: the first after it and before the id's next burst.
    A burst the game records twice within two ticks is one burst: its repeat
    neither counts as unmatched nor cuts its expiry. HE and flash are
    instant."""
    rounds = long_match(played=1, duration=4000)
    f = rounds[0].freeze_tick
    rounds[0].grenades = [
        (7, A_PLAYERS[0], "CSmokeGrenadeProjectile", 100, 50),  # f+100..149
        (7, A_PLAYERS[1], "CSmokeGrenadeProjectile", 1000, 50),  # f+1000..1049
        (8, A_PLAYERS[2], "CHEGrenadeProjectile", 200, 30),  # f+200..229
        (9, A_PLAYERS[3], "CFlashbangProjectile", 300, 20),  # f+300..319
    ]
    fake = build(rounds)
    fake.events["smokegrenade_detonate"] = [
        # Before the first smoke's throw: in no window, though id 7 is.
        _burst_row(f + 50, 7, x=99.0),
        _burst_row(f + 140, 7, x=11.0),
        _burst_row(f + 1045, 7, x=22.0),
        _burst_row(f + 1046, 7, x=23.0),  # the same burst, recorded again
        _burst_row(f + 1047, 7, x=24.0),  # and again, two ticks after it
        _burst_row(f + 1500, 99),  # no trajectory has id 99
        # The HE's id inside its window, but a smoke's event.
        _burst_row(f + 210, 8, x=88.0),
    ]
    fake.events["smokegrenade_expired"] = [
        # Before the first smoke's burst: an earlier use of the id.
        _burst_row(f + 60, 7),
        # On the first smoke's own burst tick: not after it.
        _burst_row(f + 140, 7),
        # On the second smoke's burst tick: not before the id's next burst.
        _burst_row(f + 1045, 7),
        # The second smoke's. The first recorded none of its own, so it
        # must not take this one.
        _burst_row(f + 1045 + 1412, 7),
    ]
    fake.events["hegrenade_detonate"] = [
        _burst_row(f + 229, 8, x=33.0),
        _burst_row(f + 230, 8, x=34.0),  # the same burst, recorded again
        _burst_row(f + 205, 8, x=35.0),  # another in its window: one burst each
        {"tick": f + 229, "entityid": 8, "x": None, "y": 0.0, "z": 0.0},
    ]
    # Two ticks after the flash's last point: still its window.
    fake.events["flashbang_detonate"] = [_burst_row(f + 321, 9, x=44.0)]
    tables, adapter = _parse(fake, tmp_path)
    bursts = {r["grenade_no"]: r for r in tables.bursts.to_dicts()}
    first, second = _thrown(tables, "smoke")
    assert bursts[first["grenade_no"]]["x"] == 11.0
    assert bursts[first["grenade_no"]]["burst_t_s"] == 140 / TICK_RATE
    assert bursts[first["grenade_no"]]["end_t_s"] is None
    assert bursts[second["grenade_no"]]["x"] == 22.0
    assert bursts[second["grenade_no"]]["end_t_s"] == (1045 + 1412) / TICK_RATE
    (he,) = _thrown(tables, "he")
    (flash,) = _thrown(tables, "flashbang")
    for g, tick, x in ((he, 229, 33.0), (flash, 321, 44.0)):
        b = bursts[g["grenade_no"]]
        assert b["burst_t_s"] == b["end_t_s"] == tick / TICK_RATE
        assert b["x"] == x
    assert len(bursts) == 4
    # f+50, id 99, the smoke event on the HE's id, the HE's second burst.
    # The rows recorded twice, and the row with no position, are not rows.
    assert adapter.diagnostics.bursts_without_grenade == 4


def test_a_fire_matches_its_trajectory_by_time_and_place_nearest_first(
    tmp_path: Path,
) -> None:
    """A fire's burn has an entity of its own: it matches the trajectory that
    ended within two ticks (either way) and ``fire_match_units`` (128)
    horizontally, the nearest first, one burn each, and burns where it
    fell. Each trajectory's end: x = 100 i + 40 * 29, y = -100 i for the
    thrower's index i."""
    rounds = long_match(played=1, duration=4000)
    f = rounds[0].freeze_tick
    rounds[0].grenades = [
        (20, A_PLAYERS[0], "CMolotovProjectile", 500, 30),  # f+529, (1160, 0)
        (21, A_PLAYERS[1], "CMolotovProjectile", 500, 30),  # f+529, (1260, -100)
        (22, A_PLAYERS[0], "CMolotovProjectile", 900, 30),  # f+929, x 1160
        (23, A_PLAYERS[2], "CHEGrenadeProjectile", 1300, 30),  # f+1329, x 1360
    ]
    fake = build(rounds)
    fake.events["inferno_startburn"] = [
        # Within 128 of both, nearer the second (64) than the first (78):
        # the second's.
        {"tick": f + 530, "entityid": 555, "x": 1215.0, "y": -55.0, "z": -60.0},
        # The first fire's, 120 units away: inside 128.
        {"tick": f + 529, "entityid": 556, "x": 1040.0, "y": 0.0, "z": 0.0},
        # The same fire again: it has its burn already.
        {"tick": f + 529, "entityid": 557, "x": 1160.0, "y": 0.0, "z": 0.0},
        # The third fire's end, each failing one test: 3840 units away, 3
        # ticks late, 3 ticks early.
        {"tick": f + 930, "entityid": 558, "x": 5000.0, "y": 0.0, "z": 0.0},
        {"tick": f + 932, "entityid": 559, "x": 1160.0, "y": 0.0, "z": 0.0},
        {"tick": f + 926, "entityid": 560, "x": 1160.0, "y": 0.0, "z": 0.0},
        # An HE's end exactly: not a fire.
        {"tick": f + 1329, "entityid": 561, "x": 1360.0, "y": -200.0, "z": 0.0},
        # Two ticks late, the limit itself: the third fire's.
        {"tick": f + 931, "entityid": 562, "x": 1160.0, "y": 0.0, "z": 0.0},
    ]
    fake.events["inferno_expire"] = [
        {"tick": f + 882, "entityid": 555, "x": 0.0, "y": 0.0, "z": 0.0},
    ]
    fake.events["hegrenade_detonate"] = [_burst_row(f + 1329, 23, x=7.0)]
    tables, adapter = _parse(fake, tmp_path)
    first, second, third = _thrown(tables, "molotov")[:3]
    by_no = {b["grenade_no"]: b for b in tables.bursts.to_dicts()}
    assert (
        by_no[second["grenade_no"]]["burst_t_s"],
        by_no[second["grenade_no"]]["end_t_s"],
        by_no[second["grenade_no"]]["x"],
        by_no[second["grenade_no"]]["z"],
    ) == (530 / TICK_RATE, 882 / TICK_RATE, 1215.0, -60.0)
    assert by_no[first["grenade_no"]]["x"] == 1040.0
    assert by_no[third["grenade_no"]]["burst_t_s"] == 931 / TICK_RATE
    (he,) = _thrown(tables, "he")
    assert by_no[he["grenade_no"]]["x"] == 7.0
    assert len(by_no) == 4
    assert adapter.diagnostics.bursts_without_grenade == 5

    # The radius is the setting's: at 100 units the burn 120 away matches
    # nothing, and the first fire takes the later one on its own end.
    tables, adapter = _parse(fake, tmp_path, fire_match_units=100.0)
    by_no = {b["grenade_no"]: b for b in tables.bursts.to_dicts()}
    assert by_no[first["grenade_no"]]["x"] == 1160.0


@pytest.mark.parametrize("away, matched", [(127.9, True), (128.0, False)])
def test_a_fires_burn_matches_closer_than_the_radius(
    tmp_path: Path, away: float, matched: bool
) -> None:
    """``fire_match_units`` is a strict bound: a burn exactly 128 units from
    the fire's end is not its burn."""
    rounds = long_match(played=1, duration=4000)
    f = rounds[0].freeze_tick
    rounds[0].grenades = [(20, A_PLAYERS[0], "CMolotovProjectile", 500, 30)]
    fake = build(rounds)
    fake.events["inferno_startburn"] = [
        {"tick": f + 529, "entityid": 555, "x": 1160.0 + away, "y": 0.0, "z": 0.0},
    ]
    tables, _ = _parse(fake, tmp_path)
    assert (tables.bursts.height == 1) is matched


def test_a_burst_event_missing_a_field_is_a_library_rename(tmp_path: Path) -> None:
    rounds = long_match(played=1, duration=4000)
    rounds[0].grenades = [(8, A_PLAYERS[2], "CHEGrenadeProjectile", 200, 30)]
    fake = build(rounds)
    fake.events["hegrenade_detonate"] = [{"tick": 1229, "entityid": 8}]
    with pytest.raises(ParseError, match="BURST_EVENTS"):
        _parse(fake, tmp_path)


@pytest.mark.parametrize("fault", ["names no grenade", "names one twice"])
def test_the_stage_refuses_a_burst_table_that_disagrees_with_the_events(
    parse_settings, archive, demo, fault: str
) -> None:
    rounds = build_rounds(played=2, warmup=0)
    events = build_events(rounds)
    bursts = build_bursts(events)
    if fault == "names no grenade":
        bursts = bursts.head(1).with_columns(
            pl.lit(99999, pl.Int32).alias("grenade_no")
        )
        message = "does not hold"
    else:
        bursts = pl.concat([bursts.head(1), bursts.head(1)])
        message = "1 grenades twice"
    with pytest.raises(ParseError, match=message):
        run_parse(
            parse_settings,
            archive,
            FakeParser(rounds, events=events, bursts=bursts),
            demo,
        )


@pytest.mark.archive
def test_the_archives_tracks_agree_with_its_sample_points() -> None:
    """The real archive: every track's side and lineup are its player's
    sample points' in that round, and every burst names a grenade. Skips,
    saying why, on an archive parsed before Story 5.2."""
    root = require_replay(*CALIBRATION_DEMOS)
    cols = ["round_no", "player_id", "side", "lineup_key"]
    for demo_id in CALIBRATION_DEMOS:
        parsed = root / "parsed" / demo_id
        tracks = pl.read_parquet(parsed / "tracks.parquet")
        ticks = pl.read_parquet(parsed / "ticks.parquet")
        assert not tracks.is_empty(), demo_id
        joined = (
            tracks.select(cols)
            .unique()
            .join(ticks.select(cols).unique(), on=cols[:2], suffix="_tick")
        )
        assert joined.height > 0, demo_id
        assert (joined["side"].cast(pl.Utf8) == joined["side_tick"].cast(pl.Utf8)).all()
        assert (joined["lineup_key"] == joined["lineup_key_tick"]).all(), demo_id
        bursts = pl.read_parquet(parsed / "bursts.parquet")
        events = pl.read_parquet(parsed / "events.parquet")
        assert set(bursts["grenade_no"]) <= set(events["grenade_no"]), demo_id


# -- The replay in report.json ------------------------------------------------------


def _track_rows(
    player: str,
    lineup: str,
    side: str,
    steps: list[float],
    *,
    dead_from: float = 99.0,
    z: float = 0.0,
    demo: str = DEMO,
) -> list[dict[str, Any]]:
    return [
        {
            "map_demo_id": demo,
            "round_raw": 1,
            "round_no": 1,
            "player_id": player,
            "lineup_key": lineup,
            "side": side,
            "t_s": t,
            "x": 10.4 + t,
            "y": -3.6,
            "z": z,
            "is_alive": t < dead_from,
        }
        for t in steps
    ]


def _frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=TRACKS, orient="row")


END = 1.1
STEPS = [0.0, 0.25, 0.5, 0.75, 1.0, END]
TRACKS_FRAME = _frame(
    _track_rows("a", OWN, "T", STEPS)
    + _track_rows("z", FOE, "CT", STEPS, dead_from=0.5)
    # Never alive: no track at all.
    + _track_rows("y", FOE, "CT", STEPS, dead_from=-1.0)
)


def test_the_replay_holds_both_teams_to_the_rounds_end() -> None:
    replay = one([row("pistol")], LOBBY, tracks=TRACKS_FRAME).replay
    assert replay is not None
    assert (replay.step_seconds, replay.end_seconds) == (0.25, END)
    by_side = {t.side: t for t in replay.tracks}
    assert len(replay.tracks) == 2
    own, foe = by_side["T"], by_side["CT"]
    # The end, between two steps, takes the next step: ceil(1.1 / 0.25) = 5.
    assert len(own.steps()) == 6 and own.steps()[5] == (12, -4, 0)
    assert own.own and own.player_id == "a"
    # The opponent is nameless, and his track ends where he died.
    assert not foe.own and foe.player_id is None and len(foe.steps()) == 2
    assert own.jumps == [] and foe.jumps == []
    assert own.floors == "0" * 6 and foe.floors == "00"


#: Nuke's floors meet at z -470: below it the lower floor (0), from it up
#: the upper (1).
AT_470 = MapPicture(
    image="guide.png",
    floors=[
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=20, by=80), zmin=None, zmax=-470),
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=60, by=80), zmin=-470, zmax=None),
    ],
)


def _floored(heights: list[float | None]) -> tuple[str, list[int]]:
    """A track at ``heights`` every 0.25 s on :data:`AT_470`; ``None`` is a
    step the player is not seen at."""
    steps = [0.25 * k for k in range(len(heights))]
    rows = [
        {**r, "z": 0.0 if z is None else z, "is_alive": z is not None}
        for r, z in zip(_track_rows("a", OWN, "T", steps), heights)
    ]
    (shown,) = build_short([row("pistol")], LOBBY, tracks=_frame(rows), picture=AT_470)
    (track,) = shown.replay.tracks
    return track.floors, track.jumps


@pytest.mark.parametrize(
    "heights, floors, jumps",
    [
        # The edge hunter's sequences from the archive: a player walking on
        # the boundary. Every visit above it is under the 1 s dwell with the
        # lower floor on both sides, so it is the lower floor's.
        ([-481, -472, -472, -466, -468, -476, -481, -479], "00000000", []),
        ([-484, -454, -474], "000", []),
        # The last visit has no lower floor after it: it stays, a jump.
        ([-506, -459, -446, -480, -472, -460], "000001", [5]),
        # A visit of four steps lasts the dwell itself: it stays.
        ([-480, -460, -460, -460, -460, -480], "011110", [1, 5]),
        # Two short visits: one pass absorbs one, the second the other.
        ([-480, -460, -480, -460, -480], "00000", []),
        # The span counts the unseen steps: one step above, then three
        # unseen, is four steps between the lower floor's -- not short.
        ([-480, -460, None, None, None, -480], "01---0", [1]),
        # An unseen step inside a short visit stays unseen.
        ([-480, -460, None, -460, -480], "00-00", []),
        # A lone step seen inside 20 s of unseen ones is no short visit.
        ([-480, -460, *[None] * 80, -480], "01" + "-" * 80 + "0", [1]),
        # A visit at the track's start has no floor before it: a jump.
        ([-460, -480, -480, -480], "1000", [1]),
    ],
)
def test_a_short_visit_to_another_floor_belongs_to_the_floor_around_it(
    heights: list[float], floors: str, jumps: list[int]
) -> None:
    assert REPLAY_FLOOR_DWELL_SECONDS == 1.0
    assert _floored(heights) == (floors, jumps)
    assert [AT_470.floor_of(z) for z in (-471, -470, -469)] == [0, 1, 1]


def test_with_no_picture_every_step_is_on_one_floor() -> None:
    rows = [
        {**r, "z": z}
        for r, z in zip(_track_rows("a", OWN, "T", STEPS), [50, -50, -50, -50, -50, 50])
    ]
    (shown,) = build_short([row("pistol")], LOBBY, tracks=_frame(rows))
    assert (shown.replay.tracks[0].floors, shown.replay.tracks[0].jumps) == (
        "000000",
        [],
    )


def test_the_replays_step_is_the_one_its_demos_tracks_were_parsed_at() -> None:
    halves = [0.0, 0.5, 1.0, 1.1]
    frame = _frame(_track_rows("a", OWN, "T", halves))
    assert _track_steps(frame) == {DEMO: 0.5}
    assert _track_steps(_frame(_track_rows("a", OWN, "T", [0.0]))) == {}
    # A tie goes to the longer gap: the end tick's is the shorter.
    assert _track_steps(_frame(_track_rows("a", OWN, "T", [0.0, 0.25, 0.45]))) == {
        DEMO: 0.25
    }
    replay = one([row("pistol")], LOBBY, tracks=frame, track_steps={DEMO: 0.5}).replay
    assert replay is not None and replay.step_seconds == 0.5
    assert len(replay.tracks[0].steps()) == 4  # 0, 0.5, 1.0 and the end
    assert one([row("pistol")], LOBBY, tracks=frame, track_steps={}).replay is None
    # The rules state the one step, and none when nothing was parsed or the
    # demos' steps differ.
    assert _rules([], [0.5, 0.5]).track_seconds == 0.5
    assert _rules([], []).track_seconds is None
    assert _rules([], [0.5, 0.25]).track_seconds is None


@pytest.mark.parametrize("hz", [63.9, 64.2])
def test_a_missing_step_stays_missing_whatever_the_tick_rate(hz: float) -> None:
    """No row at step 200 (a tick the parser returned nobody at): the rows
    after it keep their own steps. At 64.2 Hz the 9-decimal step is a hair
    long, so rounding down would put step 201 on 200."""
    ticks = round(hz / 4)
    moments = [k * ticks / hz for k in range(400) if k != 200]
    frame = _frame(_track_rows("a", OWN, "T", moments, dead_from=1e9))
    replay = one(
        [row("pistol")], LOBBY, tracks=frame, track_steps=_track_steps(frame)
    ).replay
    (track,) = replay.tracks
    assert len(track.steps()) == 400
    assert [k for k, p in enumerate(track.steps()) if p is None] == [200]


def test_a_demos_step_is_one_value_over_its_rounds() -> None:
    """Five rounds at 63.9 Hz: every gap is 16 ticks, so the step is one
    value, 0.250391236 -- the gaps rounded, so a float's last digits do not
    split them. A round's own gaps only: rounds of one moment have none."""
    rows = [
        {**r, "round_no": n, "round_raw": n}
        for n in range(1, 6)
        for r in _track_rows(
            "a", OWN, "T", [k * 16 / 63.9 for k in range(40)], dead_from=1e9
        )
    ]
    assert _track_steps(_frame(rows)) == {DEMO: 0.250391236}
    lone = [
        {**r, "round_no": n, "round_raw": n}
        for n in range(1, 6)
        for r in _track_rows("a", OWN, "T", [0.0])
    ]
    assert _track_steps(_frame(lone)) == {}


@pytest.mark.parametrize("hz", [63.9, 64.2, 64.0, 128.0])
def test_a_rows_step_is_the_nearest_whatever_the_tick_rate(hz: float) -> None:
    """At a tick rate that is not a whole number the step is not a round
    number of seconds either (16 ticks at 63.9 Hz is 0.2504 s): every row
    takes its nearest step, and the end tick the next one after the last."""
    ticks = round(hz / 4)
    moments = [k * ticks / hz for k in range(400)] + [(399 * ticks + 7) / hz]
    frame = _frame(_track_rows("a", OWN, "T", moments, dead_from=1e9))
    steps = _track_steps(frame)
    replay = one([row("pistol")], LOBBY, tracks=frame, track_steps=steps).replay
    assert replay is not None
    (track,) = replay.tracks
    assert len(track.steps()) == 401 and None not in track.steps()


def test_a_demo_parsed_at_another_step_keeps_its_own(tmp_path: Path) -> None:
    """Two demos of one map, one parsed at 0.125 s and one at 0.25 s: each
    replay steps at its demo's own, and the rules state none. One step for
    the whole team put the finer demo's rows past its replay's end."""
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM, "Nuke_vs_b": TEAM}, map_names={
            "Nuke_vs_a": "de_nuke", "Nuke_vs_b": "de_nuke"
        }
    )
    path = archive.parsed_table("Nuke_vs_b", "tracks")
    pl.read_parquet(path).with_columns(pl.col("t_s") / 2).write_parquet(path)
    aggregate_run(archive)
    report = Report.model_validate_json(
        archive.report_json(TEAM).read_text(encoding="utf-8")
    )
    steps = {
        r.map_demo_id: r.replay.step_seconds
        for m in report.maps
        for r in m.short_rounds or []
    }
    assert steps == {"Nuke_vs_a": 0.25, "Nuke_vs_b": 0.125}
    assert report.short_report.track_seconds is None


def test_the_rules_state_the_replays_one_step_in_both_directions(
    tmp_path: Path,
) -> None:
    """The report holds the rules' step to its shown replays, so render can
    state it without checking: a step no replay steps at is refused, and so
    is none while every replay steps at one."""
    _, report = _built(tmp_path, None)
    data = report.model_dump(mode="json")
    data["short_report"]["track_seconds"] = 0.5
    with pytest.raises(ValueError, match="rules state the track step 0.5"):
        Report.model_validate(data)
    data["short_report"]["track_seconds"] = None
    with pytest.raises(ValueError, match="rules state the track step None"):
        Report.model_validate(data)


def test_one_demos_replays_step_at_one_step(tmp_path: Path) -> None:
    """Steps may differ between demos (the rules then state none), never
    within one."""
    _, report = _built(tmp_path, None)
    data = report.model_dump(mode="json")
    data["short_report"]["track_seconds"] = None
    shown = [r for m in data["maps"] for r in m["short_rounds"] or []]
    assert len(shown) > 1 and len({r["map_demo_id"] for r in shown}) == 1
    shown[0]["replay"]["step_seconds"] = 0.125
    with pytest.raises(ValueError, match="more than one step"):
        Report.model_validate(data)


def test_the_rules_step_is_the_shown_replays_not_every_demos(
    tmp_path: Path,
) -> None:
    """Four demos of one map: the oldest has no shown round (three a block),
    and its tracks step at 0.125 s. The rules state the shown replays' 0.25.
    """
    demos = {f"Nuke_vs_{c}": TEAM for c in "abcd"}
    archive = build_archive(
        tmp_path, demos, map_names={d: "de_nuke" for d in demos}
    )
    path = archive.parsed_table("Nuke_vs_d", "tracks")
    pl.read_parquet(path).with_columns(pl.col("t_s") / 2).write_parquet(path)
    aggregate_run(archive)
    report = Report.model_validate_json(
        archive.report_json(TEAM).read_text(encoding="utf-8")
    )
    shown = {r.map_demo_id for m in report.maps for r in m.short_rounds or []}
    assert "Nuke_vs_d" not in shown and shown
    assert report.short_report.track_seconds == 0.25


def test_the_replay_draws_every_death_to_the_end_and_nothing_after_it() -> None:
    deaths = [death("b", 0.9), death("c", END), death("d", END + 0.01)]
    s = one([row("pistol")], LOBBY, deaths=deaths, tracks=TRACKS_FRAME)
    assert s.replay is not None
    assert [d.seconds for d in s.replay.deaths] == [0.9, END]


def test_the_replay_draws_each_grenade_from_its_burst_to_its_expiry() -> None:
    events = (
        grenade(1, "smoke", 0.1, 0.9, "Garage", x=1.0)
        + grenade(2, "he", 0.2, 0.4, "Ramp", lineup=FOE, side="CT")
        + grenade(3, "flashbang", 0.3, 0.5, "Ramp")
        + grenade(4, "molotov", 0.3, 0.6, "Heaven")  # bursts after the end
        + grenade(5, "decoy", 0.1, 0.2, "Ramp")  # not drawn
        + grenade(6, "smoke", 0.1, 0.9, "Ramp")  # no burst recorded
        + grenade(7, "incendiary", 0.1, 0.3, "Ramp")  # no expiry recorded
        + grenade(8, "smoke", 0.1, 0.3, "Ramp")  # bursts before freeze end
        + grenade(9, "smoke", 0.1, 0.3, "Ramp")  # bursts on the end itself
    )
    bursts = [
        burst(1, 0.5, 22.5),  # its expiry clipped to the end
        burst(2, 0.4, 0.4),
        burst(3, 0.5, 0.5),
        burst(4, END + 0.5, END + 6.0),
        burst(5, 0.2, 0.2),
        burst(7, 0.3, None),  # burns to the end
        burst(8, -0.5, 0.5),
        burst(9, END, None),
    ]
    s = one([row("pistol")], LOBBY, events=events, bursts=bursts, tracks=TRACKS_FRAME)
    assert s.replay is not None
    assert sorted(
        (g.grenade_type, g.side, g.seconds, g.until_seconds) for g in s.replay.grenades
    ) == [
        ("flashbang", "T", 0.5, 0.5),
        ("he", "CT", 0.4, 0.4),
        ("incendiary", "T", 0.3, END),
        ("smoke", "T", 0.5, END),
        ("smoke", "T", END, END),
    ]


def test_bursts_are_their_own_demos_when_two_demos_share_a_grenade_no() -> None:
    """``grenade_no`` is the parse's running number per demo: demo-2's
    grenade 1 must not lend its burst to demo-1's grenade 1, in the line,
    the picture or the replay."""
    other = "demo-2"
    events = grenade(1, "molotov", 0.2, 0.4, "Ramp") + [
        {**e, "map_demo_id": other}
        for e in grenade(1, "molotov", 0.2, 0.4, "Heaven")
    ]
    ticks = LOBBY + [{**t, "map_demo_id": other} for t in LOBBY]
    frame = pl.concat(
        [TRACKS_FRAME, TRACKS_FRAME.with_columns(pl.lit(other).alias("map_demo_id"))]
    )
    shown = {
        s.map_demo_id: s
        for s in build_short(
            [row("pistol"), row("pistol", demo=other)],
            ticks,
            events=events,
            bursts=[{**burst(1, 0.5, 0.9), "map_demo_id": other}],
            tracks=frame,
            order={DEMO: 0, other: 1},
        )
    }
    assert [g.grenade_type for g in shown[other].replay.grenades] == ["molotov"]
    assert shown[DEMO].replay.grenades == []
    assert not any(u.grenade_type == "molotov" for u in shown[DEMO].utility)
    assert any(u.grenade_type == "molotov" for u in shown[other].utility)


@pytest.mark.parametrize("kind", ["molotov", "incendiary"])
def test_a_fire_no_burn_matched_is_in_neither_the_line_nor_the_picture(
    kind: str,
) -> None:
    events = grenade(1, kind, 1.0, 3.0, "Ramp") + grenade(2, kind, 1.0, 3.0, "Ramp")
    s = one(
        [row("pistol")],
        LOBBY,
        events=events,
        bursts=[burst(2, 3.0, 9.0)],
        tracks=TRACKS_FRAME,
    )
    assert [u.count for u in s.utility if u.grenade_type == kind] == [1]


@pytest.mark.parametrize(
    "burst_at, drawn",
    [
        (11.0, True),  # burst before the picture's moment (12 s)
        (13.0, False),  # thrown at 5 s, but burst only after the moment
        (-0.5, False),  # a burst before the freeze end is no burst of it
    ],
)
def test_the_pictures_smoke_is_drawn_from_its_burst_not_its_throw(
    burst_at: float, drawn: bool
) -> None:
    s = one(
        [row("pistol")],
        LOBBY,
        events=grenade(1, "smoke", 5.0, 30.0, "Ramp"),
        bursts=[burst(1, burst_at, 30.0)],
    )
    assert s.moment_seconds == 12.0
    assert [g.seconds for g in s.grenades] == ([burst_at] if drawn else [])


def test_a_round_with_no_track_has_no_replay() -> None:
    assert one([row("pistol")], LOBBY).replay is None


def _track(points: str, floors: str, jumps: list[int], **kw) -> ReplayTrack:
    return ReplayTrack(
        side=kw.get("side", "T"), own=kw.get("own", False),
        player_id=kw.get("player_id"), points=points, floors=floors, jumps=jumps,
    )


INVALID = {
    "an own track with no player": lambda: _track("1,2,3", "0", [], own=True),
    "a named opponent": lambda: _track("1,2,3", "0", [], player_id="z"),
    "a trailing unseen step": lambda: _track("1,2,3;", "0-", []),
    "a step that is not three whole numbers": lambda: _track("1,2;3,4,5", "00", []),
    "floors one step short": lambda: _track("1,2,3;4,5,6", "0", []),
    "a floor on an unseen step": lambda: _track("1,2,3;;4,5,6", "000", []),
    "no floor on a seen step": lambda: _track("1,2,3;;4,5,6", "0--", []),
    "a floor that is not a number": lambda: _track("1,2,3", "x", []),
    "a jump where the floor stays": lambda: _track("1,2,3;4,5,6", "00", [1]),
    "no jump where the floor changes": lambda: _track("1,2,3;4,5,6", "01", []),
    "a jump across an unseen step": lambda: _track("1,2,3;;4,5,6", "0-1", [2]),
    "a grenade that ends before it bursts": lambda: ReplayGrenade(
        side="T", x=0, y=0, z=0, grenade_type="he", seconds=2.0, until_seconds=1.0
    ),
    "a track longer than the round": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        step_count=3,
        tracks=[
            _track("1,1,1;" * 3 + "1,1,1", "0000", [])
        ],
        deaths=[],
        grenades=[],
    ),
    "more steps than the round has": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        step_count=4,
        tracks=[],
        deaths=[],
        grenades=[],
    ),
    "a track longer than its replay": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        step_count=2,
        tracks=[_track("1,1,1;1,1,1;1,1,1", "000", [])],
        deaths=[],
        grenades=[],
    ),
    "a death after the end": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        step_count=3,
        tracks=[],
        deaths=[ShortDeath(side="T", x=0, y=0, z=0, seconds=0.6)],
        grenades=[],
    ),
    "a grenade burning after the end": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        step_count=3,
        tracks=[],
        deaths=[],
        grenades=[
            ReplayGrenade(
                side="T", x=0, y=0, z=0, grenade_type="smoke", seconds=0.1,
                until_seconds=0.7,
            )
        ],
    ),
}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_the_replay_model_refuses(case: str) -> None:
    with pytest.raises(ValueError):
        INVALID[case]()


def test_a_track_round_trips_through_its_string() -> None:
    steps = [None, (1, -2, 3), None, (40, 5, -6)]
    track = _track(ReplayTrack.encode([*steps, None]), "-0-0", [])
    assert track.points == ";1,-2,3;;40,5,-6" and track.steps() == steps


def test_aggregate_writes_each_shown_rounds_replay_and_its_rules(
    tmp_path: Path,
) -> None:
    """The stage end to end: every shown round of the archive carries its
    replay, both teams' tracks, the own players named; the rules state the
    step the tracks were parsed at and the bursts' drawing time."""
    _, report = _built(tmp_path, None)
    shown = [r for m in report.maps for r in m.short_rounds or []]
    assert shown and all(r.replay is not None for r in shown)
    for r in shown:
        assert {t.side for t in r.replay.tracks} == {"T", "CT"}
        assert all((t.player_id is not None) == t.own for t in r.replay.tracks)
    rules = report.short_report
    assert rules.track_seconds == 0.25 and rules.burst_seconds == REPLAY_BURST_SECONDS


# -- The render ---------------------------------------------------------------------

#: The round the script is tested on. The end, 2.3125 s, is between two
#: steps (step 9 at 2.25 s, the end tick's step 10), off the slider's old
#: 0.05 s grid, and a quarter past step 9 -- where a dot that rounds to the
#: nearer step showed the dead. Track ``k`` runs along ``y = -300 k``, 100
#: units a step, so each is told apart by its pixel row, inside the picture
#: of :func:`_page`'s Nuke.
JS_END = 148 / 64


def _steps(k: int, seen, y: int | None = None) -> str:
    y = -300 * k if y is None else y
    return ";".join(
        f"{100 * s},{y},50" if s in seen else "" for s in range(max(seen) + 1)
    )


def _js_track(k: int, seen, floor=lambda s: "0", y=None, **who) -> ReplayTrack:
    """Track ``k`` of :data:`JS_REPLAY`: seen at ``seen``, every step at
    z 50, on the floor ``floor`` says -- render must read the floors, not
    the height."""
    floors = "".join(floor(s) if s in seen else "-" for s in range(max(seen) + 1))
    return ReplayTrack(
        side=who.get("side", "T"),
        own=who.get("own", True),
        player_id=who.get("player_id"),
        points=_steps(k, seen, y),
        floors=floors,
        jumps=ReplayTrack.floor_changes(floors),
    )


JS_REPLAY = ShortReplay(
    step_seconds=0.25,
    end_seconds=JS_END,
    step_count=11,
    tracks=[
        # 0: the scouted team's runner, seen at every step to the end.
        _js_track(0, range(11), player_id="p-own"),
        # 1: an opponent seen to step 3 (0.75 s), dead by step 4.
        _js_track(1, range(4), side="CT", own=False),
        # 2: unseen at step 2 only, a gap.
        _js_track(2, [0, 1, *range(3, 11)], player_id="p-gap"),
        # 3: down a floor between steps 4 and 5, at one height throughout.
        _js_track(3, range(11), lambda s: "1" if s < 5 else "0", player_id="p-jump"),
        # 4: an opponent first seen at step 3.
        _js_track(4, range(3, 11), side="CT", own=False),
        # 5: seen to step 9 and dead at the end tick.
        _js_track(5, range(10), player_id="p-last"),
        # 6: far outside the picture (y = 100 000 units), at every step.
        _js_track(6, range(11), y=100_000, player_id="p-out"),
    ],
    deaths=[
        ShortDeath(side="CT", x=600, y=500, z=50, seconds=0.9),
        ShortDeath(side="T", x=1800, y=2500, z=50, seconds=2.3),
    ],
    grenades=[
        ReplayGrenade(side="T", x=0, y=0, z=50, grenade_type="smoke",
                      seconds=0.5, until_seconds=2.0),
        ReplayGrenade(side="CT", x=0, y=0, z=50, grenade_type="incendiary",
                      seconds=1.0, until_seconds=1.5),
        ReplayGrenade(side="T", x=5, y=5, z=50, grenade_type="he",
                      seconds=0.6, until_seconds=0.6),
        ReplayGrenade(side="CT", x=6, y=6, z=50, grenade_type="flashbang",
                      seconds=1.2, until_seconds=1.2),
        # Burning when the round ends: clipped to the end.
        ReplayGrenade(side="T", x=9, y=9, z=50, grenade_type="smoke",
                      seconds=2.2, until_seconds=JS_END),
    ],
)


def test_the_replay_data_is_projected_coded_and_names_own_players_only() -> None:
    names: list[str] = []
    data = _replay_data(
        JS_REPLAY,
        TWO_FLOORS,
        _projector(TWO_FLOORS, _base_image(_png())[1]),
        0,
        names,
        {"p-own": "Pelaaja Yksi", "p-gap": None},
    )

    # 4.8 px a unit; the upper floor's fit is (60 + x, 80 - y) (TWO_FLOORS),
    # the lower floor's (20 + x, 80 - y). Track 3 is at z 50 throughout, but
    # its floors put step 5 on the lower floor: the projection is by them.
    def px(bx: float, x: float, y: float) -> list[int]:
        return [round((bx + x) * 4.8), round((80 - y) * 4.8)]

    assert data["p"][0][:2] == ["T", 1] and data["p"][0][3] == 0
    assert data["p"][0][2][:4] == px(20, 0, 0) + px(20, 100, 0)
    assert data["p"][3][2][8:12] == px(60, 400, -900) + px(20, 500, -900)
    assert data["p"][3][4] == [5] and data["p"][0][4] == []
    assert data["p"][1][3] is None and data["p"][2][3] is None
    assert data["p"][2][2][4:6] == [None, None]
    assert names == ["Pelaaja Yksi"]
    assert [g[1] for g in data["g"]] == [
        REPLAY_GRENADE_CODE[t]
        for t in ("smoke", "incendiary", "he", "flashbang", "smoke")
    ] == [0, 1, 2, 3, 0]
    assert data["g"][0][4:] == [0.5, 2.0]  # the smoke's burst and expiry
    assert data["k"][0] == ["CT", *px(60, 600, 500), 0.9]
    assert data["e"] == JS_END and data["d"] == 0.25


def _image(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (0, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


#: The guide images' own sizes (``callouts.toml``'s names), so the fits land
#: on the canvas: Nuke 748 x 749; the second map's half as tall again.
IMAGE_SIZES = [(748, 749), (1024, 1536)]


def _on_floors(replay: dict, count: int) -> dict:
    """``replay`` (a dump) for a picture of ``count`` floors: a floor it
    does not have is the first."""
    for track in replay["tracks"]:
        if count == 1:
            track["floors"] = "".join("-" if f == "-" else "0" for f in track["floors"])
            track["jumps"] = []
    return replay


#: Two maps whose guide images differ in height, as the archive's do.
TWO_MAPS = {"Nuke_vs_a": "de_nuke", "Dust2_vs_c": "de_dust2"}


def _page(
    tmp_path: Path,
    name: str = "Pelaaja Yksi",
    replay: ShortReplay | None = JS_REPLAY,
    maps: dict[str, str] | None = None,
    rules: dict[str, Any] | None = None,
    steps: list[float] | None = None,
    named: str = "p-own",
) -> str:
    """A rendered short report: the stage's own report, its rounds' replays
    replaced by ``replay`` (stepping at ``steps[i]`` on map ``i`` when
    given), its rules updated by ``rules``, and the own player ``named``
    named ``name``. With :data:`TWO_MAPS` the second map's image is half as
    tall again. The rules' track step follows the replays, as aggregate
    states it, unless ``rules`` says otherwise."""
    _, report = _built(tmp_path, None, maps)
    data = report.model_dump(mode="json")
    stepping = set(steps or ()) or ({replay.step_seconds} if replay else set())
    data["short_report"]["track_seconds"] = (
        next(iter(stepping)) if len(stepping) == 1 else None
    )
    data["short_report"].update(rules or {})
    data["team"]["roster"] = [{"player_id": named, "display_name": name}]
    for i, m in enumerate(data["maps"]):
        for r in m["short_rounds"] or []:
            r["replay"] = (
                None
                if replay is None
                else _on_floors(
                    replay.model_dump(mode="json"), len(m["picture"]["floors"])
                )
            )
            if r["replay"] is not None and steps:
                r["replay"]["step_seconds"] = steps[i]
    report = Report.model_validate(data)
    images = {
        m.picture.image: _image(*IMAGE_SIZES[i]) for i, m in enumerate(report.maps)
    }
    page = render_short_report(report, images)
    assert page is not None
    return page


def _blob(page: str) -> dict:
    match = re.search(r"id='replay-data'>(.*?)</script>", page, re.S)
    assert match
    return json.loads(match.group(1))


def test_each_map_is_sized_by_its_own_image(tmp_path: Path) -> None:
    blob = _blob(_page(tmp_path, maps=TWO_MAPS))
    assert [m[1:] for m in blob["maps"]] == [[480, 481], [480, 720]]
    assert {r["m"] for r in blob["rounds"]} == {0, 1}
    assert "w" not in blob and "h" not in blob


def test_the_page_takes_its_colours_and_burst_time_from_the_report(
    tmp_path: Path,
) -> None:
    blob = _blob(_page(tmp_path))
    assert blob["c"] == {side: _rgb(c) for side, c in SIDE_COLOUR.items()}
    assert blob["burst"] == REPLAY_BURST_SECONDS
    assert "jump" not in blob


def test_a_report_with_no_replay_has_no_player_and_no_replay_legend(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path, replay=None)
    assert "replay-data" not in page and "<canvas" not in page
    assert "Toisto:" not in page


def test_a_players_name_cannot_close_the_script_it_travels_in(
    tmp_path: Path,
) -> None:
    name = "</script><script>alert(1)</script><!--&\"'"
    page = _page(tmp_path, name)
    blob_text = re.search(r"id='replay-data'>(.*?)</script>", page, re.S).group(1)
    assert "<" not in blob_text
    assert _blob(page)["n"] == [name]
    # The name reaches no markup at all: only the JSON blob holds it.
    assert page.count("alert(1)") == 1


def test_the_legend_states_the_replays_rules(tmp_path: Path) -> None:
    page = _page(tmp_path)
    assert "sijainnit 0,25 s välein, ja piste liikkuu niiden välillä suoraan" in page
    assert "(viivaa ei piirretä)" in page
    assert "kerroksesta toiseen piste hyppää eikä liu&#x27;u" in page
    assert "alle 1 s käynti toisessa kerroksessa piirretään ympäröivään" in page
    assert "Aukon yli piste näkyy lähimmässä havaitussa kohdassa" in page
    assert "viimeiseen kohtaan, jossa pelaaja nähtiin elossa" in page
    assert "kuvan ulkopuolinen piste piirretään kuvan reunaan" in page
    assert "oranssi rengas = HE" in page and "valkoinen välähdys" in page
    assert "räjähdyskohdassa 0,5 s ajan (piirtosääntö" in page
    assert f"{REPLAY_NAMES_FI} näyttää" in page
    assert "toisen käynnistäminen pysäyttää edellisen" in page
    assert "Toisto:" not in _legend(RULES, undated=False)
    # The picture's fire rule says what the parse can know: no burn matched.
    assert "tuli, johon ei osunut yhtään syttymistä" in _legend(RULES, undated=False)


def test_the_replay_legend_reads_its_numbers_from_the_report(
    tmp_path: Path,
) -> None:
    """The step, the dwell and the burst time are the report's, printed as
    they stand; with the demos' steps differing the legend says so."""
    page = _page(
        tmp_path,
        maps=TWO_MAPS,
        steps=[0.25, 0.125],
        rules={"floor_dwell_seconds": 2.0, "burst_seconds": 0.75},
    )
    assert "sijainnit demon oman jäsennysaskeleen välein" in page
    assert "alle 2 s käynti" in page and "räjähdyskohdassa 0,75 s ajan" in page


def test_the_names_toggle_is_off_by_default_and_the_slider_is_stepless(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path)
    toggles = re.findall(r"<input type='checkbox' class='names'[^>]*>", page)
    assert toggles and all("checked" not in t for t in toggles)
    assert page.count("class='replay'") == len(toggles)
    sliders = re.findall(r"<input type='range'[^>]*>", page)
    assert len(sliders) == len(toggles)
    assert all("step='any'" in s for s in sliders)


# -- The script, run in node --------------------------------------------------------

_JS_HARNESS = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[2], 'utf8');
const blob = page.match(/id='replay-data'>([\s\S]*?)<\/script>/)[1];
const code = page.match(/<\/script><script>([\s\S]*?)<\/script>/)[1];
const step = page.match(/type='range'[^>]*step='([^']*)'/)[1];
const el = (props) => Object.assign({textContent: '', checked: false,
  addEventListener() {}}, props);
// A browser's range input: the value is clamped to [min, max] and put on the
// step grid, never past max.
const slider = () => {
  let v = 0; const o = {min: '0', max: '100', addEventListener() {}};
  Object.defineProperty(o, 'value', {get: () => String(v), set: (x) => {
    let n = Math.min(Math.max(+x, +o.min), +o.max);
    if (step !== 'any') { const s = +step; n = Math.round(n / s) * s;
      if (n > +o.max) n = Math.floor(+o.max / s) * s; }
    v = n; }});
  return o;
};
const replays = [];
const count = (page.match(/class='replay'/g) || []).length;
for (let i = 0; i < count; i++) {
  const log = [];
  const ctx = new Proxy({}, {
    get: (t, k) => (k in t ? t[k] : (...a) => log.push([k, ...a])),
    set: (t, k, v) => { t[k] = v; log.push(['set', k, v]); return true; },
  });
  const canvas = {getContext: () => ctx};
  const parts = {
    canvas, '.play': el({textContent: '▶'}), 'input[type=range]': slider(),
    '.clock': el({}), '.speed': el({textContent: '1×'}), '.names': el({}),
  };
  replays.push({dataset: {r: String(i)}, log, parts, canvas,
                querySelector: (s) => parts[s]});
}
global.document = {getElementById: () => ({textContent: blob}),
                   querySelectorAll: () => replays};
global.Image = class { constructor() { this.complete = true; } };
global.window = {devicePixelRatio: 1};
const frames = [];
global.requestAnimationFrame = (f) => frames.push(f);
vm.runInThisContext(code);
const D = JSON.parse(blob);
const bar = (i) => replays[i].parts['input[type=range]'];
const play = (i) => replays[i].parts['.play'];
const clock = (i) => replays[i].parts['.clock'].textContent;
const seek = (i, t) => { replays[i].log.length = 0; bar(i).value = String(t);
  bar(i).oninput(); return replays[i].log; };
// The rings drawn: an arc, its fill if any, its rim.
const rings = (log) => { const out = []; let open = null;
  for (const c of log) {
    if (c[0] === 'arc') open = {x: c[1], y: c[2], r: c[3], fill: null, edge: null};
    else if (open && c[0] === 'set' && c[1] === 'fillStyle') open.fill = c[2];
    else if (open && c[0] === 'set' && c[1] === 'strokeStyle') open.edge = c[2];
    else if (open && c[0] === 'stroke') { out.push(open); open = null; }
  }
  return out; };
const dots = (log) => rings(log).filter((g) => g.fill === D.c.T || g.fill === D.c.CT);
const pt = (i, track, k) => { const tr = D.rounds[i].p[track][2];
  return [tr[2 * k], tr[2 * k + 1]]; };
const at = (i, t) => dots(seek(i, t)).map((g) => [g.x, g.y]);
const crosses = (log) => log.filter((c) => c[0] === 'moveTo').length / 4;
const texts = (log) => log.filter((c) => c[0] === 'fillText').map((c) => c[1]);
const out = {};
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on the PATH; the replay's script is not run")
    return node


def _run_js(tmp_path: Path, script: str, page: str | None = None) -> dict:
    """Run ``script`` after the harness on a page of the stage's own report
    (:data:`JS_REPLAY` in every round) and return its ``out``."""
    path = tmp_path / "page.html"
    path.write_text(page or _page(tmp_path / "archive"), encoding="utf-8")
    harness = tmp_path / "harness.js"
    harness.write_text(
        _JS_HARNESS + script + "\nconsole.log(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [_node(), str(harness), str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.fixture
def blob(tmp_path: Path) -> dict:
    return _blob(_page(tmp_path / "blob"))


def _pt(blob: dict, track: int, k: int) -> list[int]:
    tr = blob["rounds"][0]["p"][track][2]
    return [tr[2 * k], tr[2 * k + 1]]


def _on(blob: dict, dots: list, track: int) -> list | None:
    """The dot drawn for ``track``: the one on its pixel rows, or ``None``."""
    tr = blob["rounds"][0]["p"][track][2]
    rows = {y for y in tr[1::2] if y is not None}
    found = [d for d in dots if d[1] in rows]
    assert len(found) <= 1, found
    return found[0] if found else None


def test_the_legend_prints_the_step_to_two_decimals(tmp_path: Path) -> None:
    """A demo at 63.9 Hz steps 0.250391236 s: the legend says 0,25 s."""
    step = 0.250391236
    replay = JS_REPLAY.model_copy(update={"step_seconds": step})
    page = _page(tmp_path, replay=ShortReplay.model_validate(replay.model_dump()))
    assert "sijainnit 0,25 s välein" in page and "0,2503" not in page


def test_the_replays_fire_is_not_the_size_of_a_dot(tmp_path: Path) -> None:
    blob = _blob(_page(tmp_path))
    assert blob["r"]["fire"] == REPLAY_FIRE_RADIUS != blob["r"]["dot"]
    assert REPLAY_FIRE_RADIUS != DOT_RADIUS


def test_a_replay_on_a_floor_its_picture_lacks_is_refused(tmp_path: Path) -> None:
    _, report = _built(tmp_path, None)
    data = report.model_dump(mode="json")
    m = data["maps"][0]
    assert len(m["picture"]["floors"]) == 2
    track = m["short_rounds"][0]["replay"]["tracks"][0]
    track["floors"] = "1" * len(track["floors"])
    Report.model_validate(data)
    track["floors"] = "2" * len(track["floors"])
    with pytest.raises(ValueError, match="floor its picture does not have"):
        Report.model_validate(data)


#: A round for the clamp and the slide: a runner moving on both axes, and
#: four players off each edge of Nuke's picture, every step seen.
EDGES = ShortReplay(
    step_seconds=0.25,
    end_seconds=0.5,
    step_count=3,
    tracks=[
        _track(
            "0,0,50;100,-300,50;200,-600,50", "000", [], own=True,
            player_id="p-own",
        ),
        _track("-100000,0,50;-100000,0,50;-100000,0,50", "000", [], own=True,
               player_id="p-left"),
        _track("100000,0,50;100000,0,50;100000,0,50", "000", [], own=True,
               player_id="p-right"),
        _track("0,100000,50;0,100000,50;0,100000,50", "000", [], own=True,
               player_id="p-top"),
        _track("0,-100000,50;0,-100000,50;0,-100000,50", "000", [], own=True,
               player_id="p-bottom"),
    ],
    deaths=[],
    grenades=[],
)


def test_a_step_slides_on_both_axes(tmp_path: Path) -> None:
    page = _page(tmp_path / "archive", replay=EDGES)
    blob = _blob(page)
    ran = _run_js(tmp_path, "out.d = at(0, 0.125);", page)
    tr = blob["rounds"][0]["p"][0][2]
    mid = [(tr[0] + tr[2]) / 2, (tr[1] + tr[3]) / 2]
    assert tr[1] != tr[3] and mid in ran["d"]


def test_a_dot_off_any_edge_is_held_inside_it_and_named_there(
    tmp_path: Path,
) -> None:
    """Each of four players off one edge of the 480 x 481 canvas is drawn
    with his whole dot on it, and his name beside the dot drawn."""
    page = _page(tmp_path / "archive", replay=EDGES, named="p-left", name="Vasen")
    blob = _blob(page)
    ran = _run_js(
        tmp_path,
        "replays[0].parts['.names'].checked = true; const log = seek(0, 0.25);"
        "out.d = dots(log).map((g) => [g.x, g.y, g.r]);"
        "out.t = log.filter((c) => c[0] === 'fillText')"
        ".map((c) => [c[1], c[2], c[3]]);",
        page,
    )
    raw = [p[2][2:4] for p in blob["rounds"][0]["p"][1:]]
    left, right, top, bottom = raw
    assert left[0] < 0 and right[0] > 480 and top[1] < 0 and bottom[1] > 481
    held = {tuple(d) for d in ran["d"]}
    assert (6, left[1], 6) in held and (474, right[1], 6) in held
    assert (top[0], 6, 6) in held and (bottom[0], 475, 6) in held
    assert ran["t"] == [["Vasen", 14, left[1] + 4]]


def test_a_player_alive_at_an_on_grid_end_shows_on_the_last_frame(
    tmp_path: Path,
) -> None:
    """At 63.9 Hz the step is 0.250391236 s, and an end tick on the grid,
    ten steps in, is a hair past ten of them: the last step is drawn at the
    round's end, not at ten steps, or the player vanished there."""
    end = 10 * 16 / 63.9
    replay = ShortReplay(
        step_seconds=0.250391236,
        end_seconds=end,
        step_count=11,
        tracks=[
            _track(
                ";".join(f"{100 * s},0,50" for s in range(11)), "0" * 11, [],
                own=True, player_id="p-own",
            )
        ],
        deaths=[],
        grenades=[],
    )
    page = _page(tmp_path / "archive", replay=replay)
    blob = _blob(page)
    assert 10 * 0.250391236 < end
    ran = _run_js(tmp_path, "out.d = at(0, D.rounds[0].e);", page)
    tr = blob["rounds"][0]["p"][0][2]
    assert ran["d"] == [tr[20:22]]


def test_the_canvas_is_sized_by_its_own_maps_image(tmp_path: Path) -> None:
    page = _page(tmp_path / "archive", maps=TWO_MAPS)
    ran = _run_js(
        tmp_path,
        "out.sizes = replays.map((r, i) => [D.rounds[i].m, r.canvas.width, "
        "r.canvas.height]);",
        page,
    )
    sizes = {m: (w, h) for m, w, h in ran["sizes"]}
    assert sizes == {0: (480, 481), 1: (480, 720)}


def test_the_slider_reaches_the_rounds_end_and_shows_the_final_frame(
    tmp_path: Path, blob: dict
) -> None:
    """The end is off any 0.05 s grid. At it the runner is at the end tick's
    step, and the player seen alive to step 9 and dead at the end is no dot."""
    ran = _run_js(
        tmp_path,
        "out.max = +bar(0).max; out.dots = at(0, D.rounds[0].e);"
        "out.value = +bar(0).value; out.clock = clock(0);"
        "out.crosses = crosses(replays[0].log);",
    )
    assert ran["max"] == ran["value"] == JS_END
    assert ran["clock"] == "2,3 s"
    assert _on(blob, ran["dots"], 0) == _pt(blob, 0, 10)
    assert _on(blob, ran["dots"], 5) is None and _on(blob, ran["dots"], 1) is None
    # The runner, the gap, the jump, the late one, and the one outside the
    # picture, at its edge.
    assert len(ran["dots"]) == 5
    assert ran["crosses"] == 2


def test_a_player_is_not_drawn_past_his_last_step_seen_alive(
    tmp_path: Path, blob: dict
) -> None:
    ran = _run_js(
        tmp_path,
        "out.d = [0.75, 0.8, 2.25, 2.26].map((t) => at(0, t));"
        "out.cross = [crosses(seek(0, 0.85)), crosses(seek(0, 0.95))];",
    )
    at_3, after_3, at_9, after_9 = ran["d"]
    assert _on(blob, at_3, 1) == _pt(blob, 1, 3) and _on(blob, after_3, 1) is None
    assert _on(blob, at_9, 5) == _pt(blob, 5, 9) and _on(blob, after_9, 5) is None
    assert ran["cross"] == [0, 1]


def test_a_gap_holds_the_nearer_seen_step_and_never_draws_at_the_origin(
    tmp_path: Path, blob: dict
) -> None:
    ran = _run_js(
        tmp_path,
        "out.d = [0.5, 0.6, 0.7, 0.75].map((t) => at(0, t));"
        "out.sweep = []; out.origin = 0;"
        "for (let k = 0; k <= 231; k++) { const log = seek(0, k / 100);"
        "  out.sweep.push(dots(log).map((g) => [g.x, g.y]));"
        "  out.origin += rings(log).filter((g) => g.x === 0 && g.y === 0).length; }",
    )
    mid, later, early, on = ran["d"]
    assert _on(blob, mid, 2) == _pt(blob, 2, 1)
    assert _on(blob, later, 2) == _pt(blob, 2, 3)
    assert [k for k, d in enumerate(ran["sweep"]) if _on(blob, d, 2) is None] == []
    assert ran["origin"] == 0
    # The late opponent: nothing before his first seen step.
    assert _on(blob, early, 4) is None and _on(blob, on, 4) == _pt(blob, 4, 3)


def test_a_step_slides_but_a_floor_change_snaps(tmp_path: Path, blob: dict) -> None:
    """Between steps 4 (1.0 s) and 5 (1.25 s) the floor changes: the dot is
    on step 4 until half way and on step 5 from half way."""
    ran = _run_js(
        tmp_path, "out.d = [0.125, 1.1, 1.124, 1.125, 1.15].map((t) => at(0, t));"
    )
    slide, before, last_before, half, after = ran["d"]
    a, b = _pt(blob, 0, 0), _pt(blob, 0, 1)
    assert _on(blob, slide, 0) == [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
    assert _on(blob, before, 3) == _on(blob, last_before, 3) == _pt(blob, 3, 4)
    assert _on(blob, half, 3) == _on(blob, after, 3) == _pt(blob, 3, 5)


def test_a_dot_outside_the_picture_is_drawn_at_its_edge(
    tmp_path: Path, blob: dict
) -> None:
    """Dust2's guide image cuts the back of T spawn: a player there is drawn
    at the picture's edge, his whole dot on it, not off the canvas."""
    ran = _run_js(
        tmp_path,
        "const M = D.maps[D.rounds[0].m]; out.size = [M[1], M[2]];"
        "out.d = dots(seek(0, 1.0)).map((g) => [g.x, g.y, g.r]);",
    )
    width, height = ran["size"]
    raw = _pt(blob, 6, 4)
    assert raw[1] < 0  # off the top of the picture
    rows = {_pt(blob, k, 4)[1] for k in (0, 2, 3, 4, 5)}
    (edge,) = [d for d in ran["d"] if d[1] not in rows]
    assert edge == [raw[0], 6, 6]  # held at the top, by its radius
    assert all(r <= x <= width - r and r <= y <= height - r for x, y, r in ran["d"])


def test_the_canvas_draws_its_own_maps_image_at_its_size(tmp_path: Path) -> None:
    page = _page(tmp_path / "archive", maps=TWO_MAPS)
    ran = _run_js(
        tmp_path,
        "out.d = replays.map((r, i) => { const log = seek(i, 0.5);"
        "  const im = log.find((c) => c[0] === 'drawImage');"
        "  return [D.rounds[i].m, im[2], im[3], im[4], im[5]]; });",
        page,
    )
    assert {tuple(d) for d in ran["d"]} == {(0, 0, 0, 480, 481), (1, 0, 0, 480, 720)}


def test_a_smoke_burning_at_the_rounds_end_shows_on_its_last_frame(
    tmp_path: Path,
) -> None:
    ran = _run_js(
        tmp_path,
        "const late = (g) => g.r === D.r.smoke && g.fill === D.smoke;"
        "out.n = [2.1, 2.2, D.rounds[0].e].map((t) => rings(seek(0, t)).filter(late)"
        ".length);",
    )
    assert ran["n"] == [0, 1, 1]


def test_the_burst_time_is_the_reports(tmp_path: Path) -> None:
    page = _page(tmp_path / "archive", rules={"burst_seconds": 0.25})
    ran = _run_js(
        tmp_path,
        "const he = (g) => g.r === D.r.he && g.fill === null;"
        "out.he = [0.6, 0.84, 0.86].map((t) => rings(seek(0, t)).filter(he).length);",
        page,
    )
    assert ran["he"] == [1, 1, 0]


def test_smokes_fires_and_bursts_show_only_in_their_windows(
    tmp_path: Path,
) -> None:
    ran = _run_js(
        tmp_path,
        "const n = (t, f) => rings(seek(0, t)).filter(f).length;"
        "const smoke = (g) => g.r === D.r.smoke, fire = (g) => g.fill === D.fire;"
        "const he = (g) => g.r === D.r.he && g.fill === null;"
        "const flash = (g) => g.r === D.r.flash && g.fill === D.flash;"
        "out.smoke = [0.4, 0.5, 1.99, 2.0].map((t) => n(t, smoke));"
        "out.fire = [0.9, 1.0, 1.49, 1.5].map((t) => n(t, fire));"
        "out.he = [0.5, 0.6, 1.09, 1.1].map((t) => n(t, he));"
        "out.flash = [1.1, 1.2, 1.69, 1.7].map((t) => n(t, flash));",
    )
    assert ran["smoke"] == ran["fire"] == ran["he"] == ran["flash"] == [0, 1, 1, 0]
    assert HE_RADIUS != FLASH_RADIUS and REPLAY_BURST_SECONDS == 0.5


def test_the_scouted_team_has_a_white_rim_and_the_opponent_a_dark_one(
    tmp_path: Path,
) -> None:
    ran = _run_js(
        tmp_path,
        "out.rims = dots(seek(0, 1.0)).map((g) => [g.fill === D.c.T, g.edge, g.r]);",
    )
    rims = {tuple(r) for r in ran["rims"]}
    assert rims == {(True, "#fff", 6), (False, "#111", 5)}


def test_the_names_show_only_when_toggled_and_only_the_scouted_teams(
    tmp_path: Path,
) -> None:
    ran = _run_js(
        tmp_path,
        "out.off = texts(seek(0, 0.1)); replays[0].parts['.names'].checked = true;"
        "replays[0].log.length = 0; replays[0].parts['.names'].onchange();"
        "out.redrawn = texts(replays[0].log); out.on = texts(seek(0, 0.1));",
    )
    assert ran["off"] == []
    # One own player is named; the nameless own players and the opponent
    # are drawn without a name.
    assert ran["on"] == ran["redrawn"] == ["Pelaaja Yksi"]


def test_starting_one_replay_pauses_the_others(tmp_path: Path) -> None:
    ran = _run_js(
        tmp_path,
        "play(0).onclick(); const first = play(0).textContent; play(1).onclick();"
        "out.pause = [first, play(0).textContent, play(1).textContent];",
    )
    assert ran["pause"] == ["❚❚", "▶", "❚❚"]


def test_play_starts_its_clock_at_the_first_frame_and_stops_at_the_end(
    tmp_path: Path,
) -> None:
    """The first frame's timestamp is the clock's zero, whatever it is; a
    frame long past the end stops at the end; play after the end starts from
    0 again."""
    ran = _run_js(
        tmp_path,
        "frames.length = 0; play(0).onclick(); frames.shift()(5000);"
        "out.first = clock(0); frames.shift()(5000 + (D.rounds[0].e + 5) * 1000);"
        "out.end = [clock(0), play(0).textContent, +bar(0).value, frames.length];"
        "play(0).onclick(); frames.shift()(90000); out.again = clock(0);",
    )
    assert ran["first"] == "0,0 s"
    assert ran["end"] == ["2,3 s", "▶", JS_END, 0]
    assert ran["again"] == "0,0 s"


def test_the_speed_button_cycles_one_two_four(tmp_path: Path) -> None:
    ran = _run_js(
        tmp_path,
        "const s = replays[0].parts['.speed']; out.speeds = [];"
        "for (let k = 0; k < 4; k++) { s.onclick(); out.speeds.push(s.textContent); }"
        "frames.length = 0; play(0).onclick(); frames.shift()(0); frames.shift()(100);"
        "out.clock = clock(0);",
    )
    assert ran["speeds"] == ["2×", "4×", "1×", "2×"]
    assert ran["clock"] == "0,2 s"  # 0.1 s at 2x
