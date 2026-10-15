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
stand-in for the page (``_JS_HARNESS``); without node those tests skip and
say so. Every name in this file is made up.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd
import polars as pl
import pytest

from pappascout.adapters import demo_parser as dp
from pappascout.adapters.demo_parser import Demoparser2Adapter
from pappascout.domain.report import (
    ReplayGrenade,
    ReplayTrack,
    Report,
    ShortDeath,
    ShortReplay,
)
from pappascout.domain.schemas import TRACKS
from pappascout.errors import ParseError
from pappascout.render.short import (
    BURST_SHOWN_SECONDS,
    FLASH_RADIUS,
    HE_RADIUS,
    REPLAY_GRENADE_CODE,
    REPLAY_NAMES_FI,
    _legend,
    _projector,
    _replay_data,
    render_short_report,
)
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


# -- The parse: tracks and bursts ----------------------------------------------------


def _every_tick(fake, *, no_life_state: tuple[str, ...] = ()):
    """The fake's whole-demo read returns every tick of every round, with
    the sample rows' positions -- the real read holds every tick.
    ``no_life_state``: these players' rows have a position and no life
    state."""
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
        columns = [*props, "tick", "steamid", "name"]
        return pd.DataFrame(
            [{n: r.get(n) for n in columns} for r in rows], columns=columns
        )

    fake.parse_ticks = parse_ticks
    return fake


def _parse(fake, tmp_path: Path):
    """The adapter's tables and the adapter, for its diagnostics."""
    path = tmp_path / "fake.dem"
    path.write_bytes(DEMO_MAGIC + b"\x00" + b"x" * 64)
    adapter = Demoparser2Adapter(
        exclude_weapons=UTILITY, area_snap_units=AREA_SNAP_UNITS
    )
    adapter._open = lambda *args, **kwargs: fake  # type: ignore[method-assign]
    return adapter.parse_demo(path, (2.0, 5.0)), adapter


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
    assert tracks["lineup_key"].n_unique() == 2
    assert tracks["round_no"].null_count() == tracks.height  # the stage numbers


def test_a_pawnless_player_has_no_track_rows_and_the_dead_are_kept_dead(
    tmp_path: Path,
) -> None:
    rounds = long_match(played=1, duration=100)
    rounds[0].sample_pawnless = (A_PLAYERS[1],)
    rounds[0].a_dead_at_sample = 1  # A_PLAYERS[0] is dead
    fake = _every_tick(build(rounds), no_life_state=(A_PLAYERS[3],))
    tables, _ = _parse(fake, tmp_path)
    tracks = tables.tracks
    assert tracks.filter(pl.col("player_id") == A_PLAYERS[1]).is_empty()
    # A position with no life state is a pawn half read, not a row: neither
    # alive nor dead can be claimed for it.
    assert tracks.filter(pl.col("player_id") == A_PLAYERS[3]).is_empty()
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


def test_the_track_step_is_in_the_parse_hash(
    parse_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step is the domain's constant, not a setting: a change must still
    reparse the archive, so the stage hashes it."""
    from pappascout.stages import parse as parse_stage

    before = parse_stage._params_hash(parse_settings)
    monkeypatch.setattr(parse_stage, "TRACK_STEP_SECONDS", 0.5)
    assert parse_stage._params_hash(parse_settings) != before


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
    holds it. A smoke lasts until its expiry; HE and flash are instant."""
    rounds = long_match(played=1, duration=4000)
    f = rounds[0].freeze_tick
    rounds[0].grenades = [
        (7, A_PLAYERS[0], "CSmokeGrenadeProjectile", 100, 50),
        (7, A_PLAYERS[1], "CSmokeGrenadeProjectile", 1000, 50),
        (8, A_PLAYERS[2], "CHEGrenadeProjectile", 200, 30),
        (9, A_PLAYERS[3], "CFlashbangProjectile", 300, 20),
    ]
    fake = build(rounds)
    fake.events["smokegrenade_detonate"] = [
        _burst_row(f + 140, 7, x=11.0),
        _burst_row(f + 1045, 7, x=22.0),
        _burst_row(f + 1500, 99),  # no trajectory has id 99
    ]
    fake.events["smokegrenade_expired"] = [
        _burst_row(f + 140 + 1412, 7),
        _burst_row(f + 1045 + 1412, 7),
    ]
    fake.events["hegrenade_detonate"] = [_burst_row(f + 229, 8)]
    fake.events["flashbang_detonate"] = [_burst_row(f + 319, 9)]
    tables, adapter = _parse(fake, tmp_path)
    bursts = {r["grenade_no"]: r for r in tables.bursts.to_dicts()}
    first, second = _thrown(tables, "smoke")
    assert bursts[first["grenade_no"]]["x"] == 11.0
    assert bursts[second["grenade_no"]]["x"] == 22.0
    assert bursts[first["grenade_no"]]["burst_t_s"] == 140 / TICK_RATE
    assert bursts[first["grenade_no"]]["end_t_s"] - 140 / TICK_RATE == 1412 / TICK_RATE
    (he,) = _thrown(tables, "he")
    (flash,) = _thrown(tables, "flashbang")
    for g, tick in ((he, 229), (flash, 319)):
        b = bursts[g["grenade_no"]]
        assert b["burst_t_s"] == b["end_t_s"] == tick / TICK_RATE
    assert len(bursts) == 4
    assert adapter.diagnostics.bursts_without_grenade == 1


def test_a_fire_matches_its_trajectory_by_time_and_place(tmp_path: Path) -> None:
    """A fire's burn has an entity of its own: it matches the trajectory that
    ended within two ticks and 64 units of it, and burns where it fell."""
    rounds = long_match(played=1, duration=4000)
    f = rounds[0].freeze_tick
    rounds[0].grenades = [
        (20, A_PLAYERS[0], "CMolotovProjectile", 500, 30),  # ends at f+529, x 1160
        (21, A_PLAYERS[0], "CMolotovProjectile", 900, 30),  # ends at f+929, x 1160
    ]
    fake = build(rounds)
    fake.events["inferno_startburn"] = [
        {"tick": f + 530, "entityid": 555, "x": 1165.0, "y": 2.0, "z": -60.0},
        # The second fire's end, each failing exactly one of the two tests:
        # on time but 3840 units away, and in place but 7 ticks late.
        {"tick": f + 930, "entityid": 556, "x": 5000.0, "y": 0.0, "z": 0.0},
        {"tick": f + 936, "entityid": 557, "x": 1160.0, "y": 0.0, "z": 0.0},
    ]
    fake.events["inferno_expire"] = [{"tick": f + 882, "entityid": 555, "x": 0.0, "y": 0.0, "z": 0.0}]
    tables, adapter = _parse(fake, tmp_path)
    landed, unburned = _thrown(tables, "molotov")
    # The second fire gets neither burn.
    (b,) = tables.bursts.to_dicts()
    assert b["grenade_no"] == landed["grenade_no"]
    assert (b["burst_t_s"], b["end_t_s"], b["x"], b["z"]) == (
        530 / TICK_RATE,
        882 / TICK_RATE,
        1165.0,
        -60.0,
    )
    # Too far (5000 units) and too late (6 ticks after the end).
    assert adapter.diagnostics.bursts_without_grenade == 2


def test_a_burst_event_missing_a_field_is_a_library_rename(tmp_path: Path) -> None:
    rounds = long_match(played=1, duration=4000)
    rounds[0].grenades = [(8, A_PLAYERS[2], "CHEGrenadeProjectile", 200, 30)]
    fake = build(rounds)
    fake.events["hegrenade_detonate"] = [{"tick": 1229, "entityid": 8}]
    with pytest.raises(ParseError, match="BURST_EVENTS"):
        _parse(fake, tmp_path)


def test_the_stage_refuses_a_burst_naming_no_grenade(
    parse_settings, archive, demo
) -> None:
    rounds = build_rounds(played=2, warmup=0)
    events = build_events(rounds)
    bursts = build_bursts(events).with_columns(pl.lit(99999, pl.Int32).alias("grenade_no"))
    with pytest.raises(ParseError, match="does not hold"):
        run_parse(
            parse_settings,
            archive,
            FakeParser(rounds, events=events, bursts=bursts.head(1)),
            demo,
        )


# -- The replay in report.json ----------------------------------------------------


def _track_rows(
    player: str, lineup: str, side: str, steps: list[float], *, dead_from: float = 99.0
) -> list[dict[str, Any]]:
    return [
        {
            "map_demo_id": DEMO,
            "round_raw": 1,
            "round_no": 1,
            "player_id": player,
            "lineup_key": lineup,
            "side": side,
            "t_s": t,
            "x": 10.4 + t,
            "y": -3.6,
            "z": 0.0,
            "is_alive": t < dead_from,
        }
        for t in steps
    ]


END = 1.1
STEPS = [0.0, 0.25, 0.5, 0.75, 1.0, END]
TRACKS_FRAME = pl.DataFrame(
    _track_rows("a", OWN, "T", STEPS) + _track_rows("z", FOE, "CT", STEPS, dead_from=0.5),
    schema=TRACKS,
    orient="row",
)


def test_the_replay_holds_both_teams_to_the_rounds_end() -> None:
    replay = one([row("pistol")], LOBBY, tracks=TRACKS_FRAME).replay
    assert replay is not None
    assert (replay.step_seconds, replay.end_seconds) == (0.25, END)
    by_side = {t.side: t for t in replay.tracks}
    own, foe = by_side["T"], by_side["CT"]
    # The end, between two steps, takes the next step: ceil(1.1 / 0.25) = 5.
    assert len(own.steps()) == 6 and own.steps()[5] == (12, -4, 0)
    assert own.own and own.player_id == "a"
    # The opponent is nameless, and his track ends where he died.
    assert not foe.own and foe.player_id is None and len(foe.steps()) == 2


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
    )
    bursts = [
        burst(1, 0.5, 22.5),  # its expiry clipped to the end
        burst(2, 0.4, 0.4),
        burst(3, 0.5, 0.5),
        burst(4, END + 0.5, END + 6.0),
        burst(5, 0.2, 0.2),
    ]
    s = one([row("pistol")], LOBBY, events=events, bursts=bursts, tracks=TRACKS_FRAME)
    assert s.replay is not None
    assert sorted(
        (g.grenade_type, g.side, g.seconds, g.until_seconds) for g in s.replay.grenades
    ) == [
        ("flashbang", "T", 0.5, 0.5),
        ("he", "CT", 0.4, 0.4),
        ("smoke", "T", 0.5, END),
    ]


def test_a_round_with_no_track_has_no_replay() -> None:
    assert one([row("pistol")], LOBBY).replay is None


INVALID = {
    "an own track with no player": lambda: ReplayTrack(
        side="T", own=True, player_id=None, points="1,2,3"
    ),
    "a named opponent": lambda: ReplayTrack(
        side="CT", own=False, player_id="z", points="1,2,3"
    ),
    "a trailing unseen step": lambda: ReplayTrack(
        side="T", own=False, player_id=None, points="1,2,3;"
    ),
    "a step that is not three whole numbers": lambda: ReplayTrack(
        side="T", own=False, player_id=None, points="1,2;3,4,5"
    ),
    "a grenade that ends before it bursts": lambda: ReplayGrenade(
        side="T", x=0, y=0, z=0, grenade_type="he", seconds=2.0, until_seconds=1.0
    ),
    "a track longer than the round": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        tracks=[ReplayTrack(side="T", own=False, player_id=None, points="1,1,1;" * 3 + "1,1,1")],
        deaths=[],
        grenades=[],
    ),
    "a death after the end": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
        tracks=[],
        deaths=[ShortDeath(side="T", x=0, y=0, z=0, seconds=0.6)],
        grenades=[],
    ),
    "a grenade burning after the end": lambda: ShortReplay(
        step_seconds=0.25,
        end_seconds=0.5,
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
    track = ReplayTrack(
        side="T", own=False, player_id=None, points=ReplayTrack.encode([*steps, None])
    )
    assert track.points == ";1,-2,3;;40,5,-6" and track.steps() == steps


def test_aggregate_writes_each_shown_rounds_replay(tmp_path: Path) -> None:
    """The stage end to end: every shown round of the archive carries its
    replay, both teams' tracks, the own players named."""
    _, report = _built(tmp_path, None)
    shown = [r for m in report.maps for r in m.short_rounds or []]
    assert shown and all(r.replay is not None for r in shown)
    for r in shown:
        assert {t.side for t in r.replay.tracks} == {"T", "CT"}
        assert all((t.player_id is not None) == t.own for t in r.replay.tracks)


# -- The render ---------------------------------------------------------------------


REPLAY = ShortReplay(
    step_seconds=0.25,
    end_seconds=10.0,
    tracks=[
        ReplayTrack(side="T", own=True, player_id="p-own", points="10,10,50;12,10,50"),
        ReplayTrack(side="CT", own=False, player_id=None, points="20,20,-50"),
        ReplayTrack(side="T", own=True, player_id="p-nameless", points="30,30,50"),
    ],
    deaths=[ShortDeath(side="CT", x=20, y=20, z=-50, seconds=4.0)],
    grenades=[
        ReplayGrenade(side="T", x=0, y=0, z=50, grenade_type="smoke", seconds=1.0,
                      until_seconds=9.0),
        ReplayGrenade(side="CT", x=0, y=0, z=50, grenade_type="incendiary",
                      seconds=2.0, until_seconds=7.5),
        ReplayGrenade(side="T", x=5, y=5, z=50, grenade_type="he", seconds=3.0,
                      until_seconds=3.0),
        ReplayGrenade(side="CT", x=6, y=6, z=50, grenade_type="flashbang",
                      seconds=6.0, until_seconds=6.0),
    ],
)


def test_the_replay_data_is_projected_coded_and_names_own_players_only() -> None:
    names: list[str] = []
    data = _replay_data(
        REPLAY,
        _projector(TWO_FLOORS, _base_image(_png())[1]),
        0,
        names,
        {"p-own": "Pelaaja Yksi", "p-nameless": None},
    )
    # 4.8 px a unit; the upper floor's fit is (60 + x, 80 - y) (TWO_FLOORS),
    # the lower floor's (20 + x, 80 - y).
    assert data["p"][0] == ["T", 1, [336, 336, 346, 336], 0]
    assert data["p"][1][3] is None and data["p"][2][3] is None
    assert names == ["Pelaaja Yksi"]
    assert [g[1] for g in data["g"]] == [
        REPLAY_GRENADE_CODE[t] for t in ("smoke", "incendiary", "he", "flashbang")
    ] == [0, 1, 2, 3]
    assert data["k"] == [["CT", 192, 288, 4.0]]
    assert data["e"] == 10.0 and data["d"] == 0.25


def _page(tmp_path: Path, name: str = "Pelaaja Yksi") -> str:
    """A rendered short report: the stage's own report, its rounds' replays
    replaced by :data:`REPLAY`, and one own player named ``name``."""
    _, report = _built(tmp_path, None)
    data = report.model_dump(mode="json")
    own = next(t for t in REPLAY.tracks if t.own)
    data["team"]["roster"] = [{"player_id": own.player_id, "display_name": name}]
    for m in data["maps"]:
        for r in m["short_rounds"] or []:
            r["replay"] = REPLAY.model_dump(mode="json")
    report = Report.model_validate(data)
    image = report.maps[0].picture.image
    page = render_short_report(report, {image: _png()})
    assert page is not None
    return page


def _blob(page: str) -> dict:
    match = re.search(r"id='replay-data'>(.*?)</script>", page, re.S)
    assert match
    return json.loads(match.group(1))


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
    assert "sijainnit 4 kertaa sekunnissa" in page
    assert "oranssi rengas = HE" in page and "valkoinen välähdys" in page
    assert f"{REPLAY_NAMES_FI} n&auml;ytt&auml;&auml;" in page or (
        f"{REPLAY_NAMES_FI} näyttää" in page
    )
    assert "toisen käynnistäminen pysäyttää edellisen" in page
    assert "kertaa sekunnissa" not in _legend(RULES, undated=False)


def test_the_replay_legend_reads_its_rate_from_the_report(tmp_path: Path) -> None:
    _, report = _built(tmp_path, None)
    data = report.model_dump(mode="json")
    data["short_report"]["track_seconds"] = 0.5
    page = render_short_report(
        Report.model_validate(data), {report.maps[0].picture.image: _png()}
    )
    assert page is not None and "sijainnit 2 kertaa sekunnissa" in page


def test_the_names_toggle_is_off_by_default(tmp_path: Path) -> None:
    page = _page(tmp_path)
    toggles = re.findall(r"<input type='checkbox' class='names'[^>]*>", page)
    assert toggles and all("checked" not in t for t in toggles)
    assert page.count("class='replay'") == len(toggles)


# -- The script, run in node ----------------------------------------------------------

_JS_HARNESS = r"""
const fs = require('fs'), vm = require('vm');
const page = fs.readFileSync(process.argv[2], 'utf8');
const blob = page.match(/id='replay-data'>([\s\S]*?)<\/script>/)[1];
const code = page.match(/<\/script><script>([\s\S]*?)<\/script>/)[1];
const el = (props) => Object.assign({textContent: '', value: '0', checked: false,
  addEventListener() {}}, props);
const replays = [];
const count = (page.match(/class='replay'/g) || []).length;
for (let i = 0; i < count; i++) {
  const log = [];
  const ctx = new Proxy({}, {
    get: (t, k) => (k in t ? t[k] : (...a) => log.push([k, ...a])),
    set: (t, k, v) => { t[k] = v; log.push(['set', k, v]); return true; },
  });
  const parts = {
    canvas: {getContext: () => ctx},
    '.play': el({textContent: '▶'}), 'input[type=range]': el({}),
    '.clock': el({}), '.speed': el({}), '.names': el({}),
  };
  replays.push({dataset: {r: String(i)}, log, parts, querySelector: (s) => parts[s]});
}
global.document = {getElementById: () => ({textContent: blob}),
                   querySelectorAll: () => replays};
global.Image = class { constructor() { this.complete = true; } };
global.window = {devicePixelRatio: 1};
const frames = [];
global.requestAnimationFrame = (f) => frames.push(f);
global.performance = {now: () => 0};
vm.runInThisContext(code);
const D = JSON.parse(blob);
const at = (i, t) => { const p = replays[i].parts; replays[i].log.length = 0;
  p['input[type=range]'].value = String(t); p['input[type=range]'].oninput(); return replays[i].log; };
const texts = (log) => log.filter((c) => c[0] === 'fillText').map((c) => c[1]);
const arcs = (log, r) => log.filter((c) => c[0] === 'arc' && c[3] === r).length;
const out = {};
out.namesOff = texts(at(0, 0.1));
replays[0].parts['.names'].checked = true;
out.namesOn = texts(at(0, 0.1));
const g = D.rounds[0].g, he = g.find((x) => x[1] === 2), fl = g.find((x) => x[1] === 3);
out.heAtBurst = arcs(at(0, he[4] + 0.1), D.r.he);
out.heLater = arcs(at(0, he[4] + D.burst + 0.1), D.r.he);
out.flashAtBurst = arcs(at(0, fl[4] + 0.1), D.r.flash);
out.flashLater = arcs(at(0, fl[4] + D.burst + 0.1), D.r.flash);
const play = (i) => replays[i].parts['.play'];
play(0).onclick();
const playingFirst = play(0).textContent;
play(1).onclick();
out.pause = [playingFirst, play(0).textContent, play(1).textContent];
// Run replay 1 to its end: one frame long past the end.
frames.length = 0; play(1).onclick(); play(1).onclick();
frames.shift()(1000); frames.shift()(1000 + (D.rounds[1].e + 5) * 1000);
out.end = [replays[1].parts['.clock'].textContent, play(1).textContent,
           Number(replays[1].parts['input[type=range]'].value), D.rounds[1].e];
console.log(JSON.stringify(out));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on the PATH; the replay's script is not run")
    return node


@pytest.fixture
def ran(tmp_path: Path) -> dict:
    """The script's behaviour on a page of the stage's own report."""
    page = tmp_path / "page.html"
    page.write_text(_page(tmp_path / "archive"), encoding="utf-8")
    harness = tmp_path / "harness.js"
    harness.write_text(_JS_HARNESS, encoding="utf-8")
    done = subprocess.run(
        [_node(), str(harness), str(page)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_names_show_only_when_toggled_and_only_the_scouted_teams(ran) -> None:
    assert ran["namesOff"] == []
    # One own player is named; the nameless own player and the opponent
    # are drawn without a name.
    assert ran["namesOn"] == ["Pelaaja Yksi"]


def test_he_and_flash_show_briefly_at_their_burst(ran) -> None:
    assert ran["heAtBurst"] == 1 and ran["heLater"] == 0
    assert ran["flashAtBurst"] == 1 and ran["flashLater"] == 0
    assert HE_RADIUS != FLASH_RADIUS and BURST_SHOWN_SECONDS == 0.5


def test_starting_one_replay_pauses_the_others(ran) -> None:
    playing, paused = "❚❚", "▶"
    assert ran["pause"] == [playing, paused, playing]


def test_a_replay_plays_to_the_rounds_end_and_stops(ran) -> None:
    clock, button, slider, end = ran["end"]
    assert slider == end == REPLAY.end_seconds
    assert clock == f"{end:.1f}".replace(".", ",") + " s"
    assert button == "▶"
    assert math.isclose(end, 10.0)
