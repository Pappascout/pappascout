"""Tests for the short report (Story 5.1): the rounds, the line, the picture,
the legend, the model and the stage.

Every table is built by hand here: the rules are the product owner's
decisions of 2026-10-06 and 2026-10-14 and the lead's of the two review
rounds (``tiivis-raportti-pyynto-2026-10-06.md`` and the review notes in the
BMAD output), and each test says which one it holds.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import html as html_module
import io
import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from PIL import Image

from conftest import REAL_SETTINGS
from pappascout.archive.manifest import Manifest
from pappascout.cli import _render_report
from pappascout.domain import aggregate as aggregate_module
from pappascout.domain.models import load_callouts, load_settings
from pappascout.domain.report import (
    MapPicture,
    MapReport,
    PictureFit,
    PictureFloor,
    PlayedMap,
    Report,
    RoundTypeReport,
    RoutePattern,
    RoutePatternRound,
    RoutePlace,
    Sample,
    ShortDeath,
    ShortGrenade,
    ShortGroup,
    ShortPosition,
    ShortReportRules,
    ShortRound,
    ShortSite,
    ShortSpot,
    ShortUtility,
    ShortWay,
    SideReport,
)
from pappascout.domain.report import PATTERN_MIN_ROUNDS, ROUTE_PATTERN_ROUND_TYPES
from pappascout.domain.schemas import BURSTS, TRACKS
from pappascout.domain.short_report import (
    SHORT_GRENADES,
    SHORT_ROUND_TYPES,
    _rules,
    map_picture,
    picture_moment,
    short_rounds_for,
)
from pappascout.errors import PappascoutError
from pappascout.render import short_format_digest
from pappascout.render import view as view_module
from pappascout.render.view import GRENADE_TYPE_FI
from pappascout.render.short import (
    _REPLAY_JS,
    BLOCK_FI,
    CROSS_EDGE,
    CROSS_EDGE_WIDTH,
    CROSS_RADIUS,
    CROSS_WIDTH,
    DETAILS_FI,
    DIRECT_FI,
    DOT_RADIUS,
    FIRE_FILL,
    FLASH_FILL,
    FLASH_RADIUS,
    FLASH_RIM,
    GRENADE_RIM_WIDTH,
    HE_RADIUS,
    HE_WIDTH,
    OPPONENT_DOT_RADIUS,
    OPPONENT_RIM,
    OPPONENT_RIM_WIDTH,
    OWN_RIM,
    OWN_RIM_WIDTH,
    FIRE_RADIUS,
    SMOKE_FILL,
    SMOKE_RADIUS,
    SUMMARY_PATTERNS,
    IMAGE_MISSING_FI,
    NO_IMAGE_FI,
    NO_SAMPLE_FI,
    SIDE_COLOUR,
    _base_image,
    _caption,
    _legend,
    _line,
    _map_section,
    _picture,
    _place,
    _rgb,
    _round_meta,
    _summary,
    image_problem,
    render_short_report,
)
from pappascout.stages import render as render_stage
from test_aggregate import death_row, deaths_frame, event_rows, events_frame
from test_stage_aggregate import OPPONENT, TEAM, build_archive
from test_stage_aggregate import run as aggregate_run

SRC = Path(__file__).resolve().parents[1] / "src" / "pappascout"
DEMO = "demo-1"
OWN = "own"
FOE = "foe"
GRID = [6.0, 9.0, 12.0, 15.0, 18.0]


# -- Builders ---------------------------------------------------------------------


def tick(
    player: str,
    seconds: float,
    area: str,
    *,
    lineup: str = OWN,
    side: str = "T",
    round_no: int = 1,
    demo: str = DEMO,
    x: float = 0.0,
    y: float = 0.0,
    alive: bool = True,
) -> dict[str, Any]:
    return {
        "map_demo_id": demo,
        "round_no": round_no,
        "player_id": player,
        "lineup_key": lineup,
        "side": side,
        "sample_kind": "time",
        "sample_t_s": seconds,
        "t_s": seconds,
        "x": x,
        "y": y,
        "z": 0.0,
        "area": area,
        "is_alive": alive,
    }


def path(player: str, *areas: str, grid=GRID, **kwargs: Any) -> list[dict[str, Any]]:
    """One player at the grid's points, one area each."""
    return [tick(player, s, a, **kwargs) for s, a in zip(grid, areas)]


def death(
    victim: str,
    seconds: float,
    *,
    x: float = 0.0,
    side: str = "CT",
    lineup: str = FOE,
    area: str = "Mid",
) -> dict[str, Any]:
    return {
        "map_demo_id": DEMO,
        "round_no": 1,
        "t_s": seconds,
        "victim_id": victim,
        "victim_lineup_key": lineup,
        "victim_side": side,
        "victim_x": x,
        "victim_y": 7.0,
        "victim_z": 0.0,
        "victim_area": area,
        "attacker_lineup_key": OWN,
    }


def own_death(victim: str, seconds: float, area: str, **kwargs: Any) -> dict:
    return death(victim, seconds, side="T", lineup=OWN, area=area, **kwargs)


def grenade(
    number: int,
    kind: str,
    thrown: float,
    burst: float,
    area: str | None,
    *,
    lineup: str = OWN,
    side: str = "T",
    x: float = 0.0,
) -> list[dict[str, Any]]:
    common = {
        "map_demo_id": DEMO,
        "round_no": 1,
        "grenade_no": number,
        "grenade_type": kind,
        "lineup_key": lineup,
        "side": side,
        "y": 0.0,
        "z": 0.0,
    }
    return [
        {**common, "event_kind": "grenade_thrown", "t_s": thrown, "x": 0.0,
         "area": "TSpawn", "area_source": "observed"},
        {**common, "event_kind": "grenade_detonate", "t_s": burst, "x": x,
         "area": area, "area_source": "point_cloud"},
    ]


def burst(
    number: int, start: float, end: float | None, *, x: float = 0.0, z: float = 0.0
) -> dict[str, Any]:
    """The game's own burst of grenade ``number`` (``BURSTS``, Story 5.2)."""
    return {
        "map_demo_id": DEMO,
        "round_raw": 1,
        "round_no": 1,
        "grenade_no": number,
        "burst_t_s": start,
        "end_t_s": end,
        "x": x,
        "y": 0.0,
        "z": z,
    }


NO_TRACKS = pl.DataFrame(schema=TRACKS)


def row(
    round_type: str, round_no: int = 1, side: str = "T", demo: str = DEMO
) -> dict[str, Any]:
    return {
        "map_demo_id": demo,
        "round_no": round_no,
        "side": side,
        "round_type": round_type,
        "won": True,
    }


def build(
    rows,
    ticks,
    deaths=(),
    events=(),
    *,
    order=None,
    callouts=None,
    rounds=(),
    bursts=(),
    tracks=NO_TRACKS,
    picture=None,
    track_steps=None,
) -> list[ShortRound]:
    return short_rounds_for(
        rows,
        ticks,
        list(events),
        list(deaths),
        iter([OWN]),  # a generator, read once (the first review's B10)
        order or {DEMO: 0},
        callouts,
        rounds=list(rounds),
        tracks=tracks,
        bursts=list(bursts),
        picture=picture,
        track_steps=(
            {r["map_demo_id"]: 0.25 for r in rows}
            if track_steps is None
            else track_steps
        ),
    )


def one(*args: Any, **kwargs: Any) -> ShortRound:
    (s,) = build(*args, **kwargs)
    return s


LOBBY = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby")

RULES = ShortReportRules(
    round_types=list(SHORT_ROUND_TYPES),
    rounds_per_block=3,
    grenades=["smoke", "molotov", "incendiary"],
    picture_seconds=12.0,
    before_death_seconds=3.0,
    sample_seconds=GRID,
    sample_interval_seconds=3.0,
    track_seconds=0.25,
    burst_seconds=0.5,
    floor_dwell_seconds=1.0,
)


def short(**fields: Any) -> ShortRound:
    base: dict[str, Any] = dict(
        map_demo_id=DEMO, round_no=1, side="T", round_type="pistol", won=True,
        sites=[], later=[], bomb=None, groups=[], players_without_route=0,
        setup=[],
        setup_seconds=None, last_sample_seconds=45.0, utility=[],
        first_death_seconds=None, asked_seconds=12.0, moment_seconds=12.0,
        moment_after_asked=False, players_sampled=10, players_in_round=10,
        alive=[], deaths=[], grenades=[], replay=None,
    )
    return ShortRound(**{**base, **fields})


def place(area: str) -> RoutePlace:
    return RoutePlace(area=area, flag=None)


# -- The picture's moment (his decision 2 of 2026-10-06) --------------------------


@pytest.mark.parametrize(
    ("first_death", "expected"),
    [
        (None, (12.0, 12.0, False)),
        (30.0, (12.0, 12.0, False)),
        (15.0, (12.0, 12.0, False)),
        # Between two samples: the earlier, never a later one.
        (14.9, (11.9, 9.0, False)),
        (12.0, (9.0, 9.0, False)),
        # Before the first sample: the first, flagged.
        (8.0, (5.0, 6.0, True)),
    ],
)
def test_the_picture_is_at_12_s_or_3_s_before_the_first_death(
    first_death, expected
) -> None:
    asked, used, after = picture_moment(GRID, first_death)
    assert (round(asked, 6), used, after) == expected
    assert picture_moment([], first_death)[1:] == (None, False)


def test_the_first_death_of_either_team_moves_the_moment() -> None:
    s = one([row("pistol")], LOBBY, deaths=[death("b", 13.0)])
    assert s.first_death_seconds == 13.0 and s.moment_seconds == 9.0


# -- Deaths as crosses, at the kill's own position (his answer 6) ----------------


def test_a_cross_is_at_the_kills_position_and_the_dead_are_not_dots() -> None:
    """The victim's sample says x=100 at 6 s; the kill says x=-40 at 5 s."""
    ticks = LOBBY + [tick("b", 6.0, "Mid", lineup=FOE, side="CT", x=100.0,
                          alive=False)]
    s = one([row("pistol")], ticks, deaths=[death("b", 5.0, x=-40.0)])
    assert s.moment_seconds == 6.0 and s.moment_after_asked
    assert [(d.side, d.x, d.y, d.seconds) for d in s.deaths] == [
        ("CT", -40.0, 7.0, 5.0)
    ]
    assert [(p.side, p.x) for p in s.alive] == [("T", 0.0)]
    assert (s.players_sampled, s.players_in_round) == (2, 2)


def test_a_death_is_drawn_up_to_and_at_the_moment_and_not_after() -> None:
    s = one([row("pistol")], LOBBY, deaths=[
        death("b", 5.0, x=1.0), death("c", 6.0, x=2.0), death("d", 6.01, x=3.0)
    ])
    assert s.moment_seconds == 6.0
    assert [d.seconds for d in s.deaths] == [5.0, 6.0]


# -- The T line ------------------------------------------------------------------


def test_a_site_player_is_counted_by_his_last_way_in_only() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Mid", "Squeaky", "BombsiteA")
        + path("b", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
        + path("c", "TSpawn", "Lobby", "BombsiteA", "BombsiteA", "BombsiteA")
        + path("d", "TSpawn", "Outside", "Garage", "Garage", "Garage")
        + path("e", "TSpawn", "TSpawn", "TSpawn", "TSpawn", "TSpawn")
    )
    s = one([row("pistol")], ticks)
    (site,) = s.sites
    assert site.site == "A" and site.seconds == 12.0
    assert [(w.way_in.area if w.way_in else None, w.players) for w in site.ways] == [
        ("Squeaky", 2),
        (None, 1),
    ]
    assert _line(s) == (
        f"A-sitelle 12 s, 3 pelaajaa: 2 Squeaky kautta · 1 {DIRECT_FI}. "
        "Muut: 1 Outside -> Garage · 1 ilman reittiä."
    )


def test_a_dead_players_sample_on_the_site_is_no_entry() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby") + [
        tick("a", 18.0, "BombsiteA", alive=False)
    ]
    s = one([row("pistol")], ticks)
    assert s.sites == [] and _line(s).startswith("Ei sitellä 18 s mennessä. ")


def test_a1_a_death_after_the_last_sample_is_no_site_entry() -> None:
    """The lead's A1 of round 3: a death on a site after the last sample
    point gave a false way in (*"B-sitelle 139,8 s: 1 t ramp"*). It is no
    entry; the player is a group ending at his death, and the site is said
    as a later site."""
    ticks = (
        path("a", "TSpawn", "Lobby", "Squeaky", "Squeaky", "Squeaky")
        + path("b", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
    )
    deaths = [own_death("a", 50.0, "BombsiteA"), own_death("b", 60.0, "BombsiteA")]
    s = one([row("pistol")], ticks, deaths=deaths)
    (site,) = s.sites
    assert (site.site, site.seconds, site.died) == ("A", 15.0, 1)
    # A is reached by a sample, so the later death there is no later site.
    assert s.later == []
    assert _line(s) == (
        "A-sitelle 15 s, 1 pelaaja: 1 Squeaky kautta (1 kuoli). "
        "Muut: 1 Lobby -> kuoli BombsiteA."
    )


def test_a_player_who_died_after_the_last_sample_reads_kuoli() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
    s = one([row("pistol")], ticks, deaths=[own_death("a", 40.0, "Garage")])
    assert _line(s) == (
        "Ei sitellä 18 s mennessä. Pelaajat: 1 Lobby -> kuoli Garage."
    )


def test_only_the_scouted_teams_deaths_count_in_the_line() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
    deaths = [death("a", 20.0, side="T", lineup=FOE, area="BombsiteB")]
    s = one([row("pistol")], ticks, deaths=deaths)
    assert [(x.site, x.died) for x in s.sites] == [("A", 0)]


def test_groups_are_counted_and_ordered_by_size() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
        + path("b", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
        + path("c", "TSpawn", "Outside", "Outside", "Outside", "Outside")
    )
    s = one([row("pistol")], ticks, deaths=[own_death("c", 10.0, "Garage")])
    assert _line(s).endswith(
        "Pelaajat: 2 Lobby -> Mid · 1 Outside -> kuoli Garage."
    )
    assert [g.died for g in s.groups] == [False, True]


def test_two_sites_are_in_the_order_they_were_reached() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Ramp", "BombsiteB", "BombsiteB")
        + path("b", "TSpawn", "Lobby", "Lobby", "Hut", "BombsiteA")
    )
    s = one([row("pistol")], ticks)
    assert [(x.site, x.seconds) for x in s.sites] == [("B", 15.0), ("A", 18.0)]
    assert _line(s).startswith("B-sitelle 15 s, 1 pelaaja: ")
    assert "; A-sitelle 18 s, 1 pelaaja: " in _line(s)


def _split_site(tmp_path: Path):
    entry = 'neighbours = 2\nconfidence = "stated"\nsource = "t"\n'
    junction = 'junction = true\njunction_source = "t"\n'
    text = (
        f'[de_nuke.Lobby]\ncallout = "lobby"\n{junction}{entry}'
        f'[de_nuke.Squeaky]\ncallout = "squeaky"\n{junction}{entry}'
        f'[de_nuke.BombsiteA]\ncallout = "a site"\ncoarse = true\n'
        f"junction = false\n{entry}"
        "[de_nuke.BombsiteA.split]\n"
        'image = "a.png"\norigin = [0.0, 0.0]\ncell = [20.0, 10.0]\n'
        'columns = "ABCD"\nrows = 4\nsource = "t"\n'
        "[de_nuke.BombsiteA.split.fit]\nsx = 1.0\nsy = 1.0\nbx = 0.0\nby = 0.0\n"
        '[[de_nuke.BombsiteA.split.parts]]\ncallout = "a box"\ncells = ["A1a"]\n'
        'junction = true\njunction_source = "t"\nconfidence = "stated"\nsource = "t"\n'
    )
    path_ = tmp_path / "callouts.toml"
    path_.write_text(text, encoding="utf-8")
    return load_callouts(["de_nuke"], path_)["de_nuke"]


def test_a_split_sites_own_part_is_never_its_way_in(tmp_path: Path) -> None:
    """The site's part *a box* is where he stood on the site, not how he
    came in: the way in is the junction before the site's moment."""
    callouts = _split_site(tmp_path)
    ticks = path("a", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA",
                 x=2.0, y=-2.0)
    s = one([row("pistol")], ticks, callouts=callouts)
    assert [(w.way_in.area if w.way_in else None) for w in s.sites[0].ways] == [
        "squeaky"
    ]


# -- The CT line (the lead's A1 of round 2) --------------------------------------


def test_the_ct_line_is_where_they_stand_at_12_s_and_who_died() -> None:
    ticks = (
        path("a", "CTSpawn", "Heaven", "Heaven", "Heaven", "Heaven", side="CT")
        + path("b", "CTSpawn", "Ramp", "Ramp", "Ramp", "Heaven", side="CT")
        + path("c", "CTSpawn", "Ramp", "Ramp", "Ramp", "Ramp", side="CT")
        + path("d", "CTSpawn", "Mid", side="CT")  # killed at 10 s
    )
    deaths = [death("d", 10.0, side="CT", lineup=OWN, area="Mid"),
              death("e", 30.0, side="CT", lineup=OWN, area="Ramp")]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths)
    assert s.setup_seconds == 12.0
    assert _line(s) == "Asetelma 12 s: 2 Ramp · 1 Heaven · 1 kuoli Mid."


def test_without_a_12_s_sample_the_ct_line_names_the_last_before_it() -> None:
    ticks = path("a", "CTSpawn", "Heaven", side="CT", grid=[6.0, 9.0])
    s = one([row("pistol", side="CT")], ticks)
    assert s.setup_seconds == 9.0 and _line(s) == "Asetelma 9 s: 1 Heaven."


def test_the_opponent_is_not_in_the_ct_line() -> None:
    ticks = path("a", "CTSpawn", "Heaven", "Heaven", "Heaven", side="CT") + path(
        "z", "TSpawn", "Ramp", "Ramp", "Ramp", lineup=FOE)
    deaths = [death("y", 8.0, side="T", lineup=FOE, area="Ramp")]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths)
    assert _line(s) == "Asetelma 12 s: 1 Heaven."
    assert len(s.alive) == 2


# -- The utility (his decision 2, the lead's A5) ----------------------------------


def test_the_line_names_own_smokes_and_fires_only() -> None:
    events = (
        grenade(1, "smoke", 3.0, 30.0, "Garage")
        + grenade(2, "smoke", 4.0, 31.0, "Garage")
        + grenade(3, "flashbang", 5.0, 6.6, "Ramp")
        + grenade(4, "molotov", 5.0, 6.5, "Heaven")
        + grenade(5, "incendiary", 6.0, 7.0, "Hut")
        + grenade(6, "molotov", 5.0, 6.0, "Silo")  # the game saw no burn
        + grenade(7, "smoke", 5.0, 30.0, "Secret", lineup=FOE, side="CT")
        + grenade(8, "smoke", 19.0, 40.0, "Main")  # after the last sample
        + grenade(9, "smoke", 4.0, 30.0, None)  # no place
    )
    bursts = [burst(4, 6.5, 12.0), burst(5, 7.0, 12.5)]
    s = one([row("pistol")], LOBBY, events=events, bursts=bursts)
    assert _line(s).endswith(". Savu: Garage ×2. Molotov: Heaven. Poltto: Hut.")


@pytest.mark.parametrize(
    ("landed", "burned", "kept"),
    [
        # Story 5.1 dropped a fire at the 2.000 s fuse as one that never
        # burned; the game's own burn says otherwise (Story 5.2).
        (2.0, True, True),
        (1.5, True, True),
        # No recorded burn: never burned, whatever its timing.
        (1.5, False, False),
        (2.0, False, False),
    ],
)
def test_a_fire_is_named_and_drawn_only_when_the_game_recorded_its_burn(
    landed: float, burned: bool, kept: bool
) -> None:
    events = grenade(1, "molotov", 0.0, landed, "Heaven")
    bursts = [burst(1, landed, landed + 5.5)] if burned else []
    # A death at 9 s puts the picture at 6 s, inside the fire's burn.
    s = one([row("pistol")], LOBBY, events=events, deaths=[death("b", 9.0)],
            bursts=bursts)
    assert bool(s.utility) is kept and bool(s.grenades) is kept


def test_the_picture_draws_both_teams_smokes_and_fires_by_their_bursts() -> None:
    """Story 5.2: from the game's own burst to its expiry, at the burst's
    position -- never the trajectory's (``x`` + 100 here)."""
    events = (
        grenade(1, "smoke", 3.0, 30.0, "Garage", x=1.0)
        + grenade(2, "smoke", 13.0, 40.0, "Garage", x=2.0)
        + grenade(3, "smoke", 4.0, 30.0, "Secret", lineup=FOE, side="CT", x=3.0)
        + grenade(4, "molotov", 5.0, 6.5, "Heaven", x=4.0)
        + grenade(5, "incendiary", 1.0, 2.5, "Mid", lineup=FOE, side="CT", x=5.0)
        + grenade(6, "smoke", 10.0, 30.0, "Ramp", x=6.0)
        + grenade(7, "smoke", 1.0, 12.0, "Ramp", x=7.0)
        + grenade(8, "incendiary", 3.5, 5.0, "Mid", lineup=FOE, side="CT", x=8.0)
        + grenade(9, "incendiary", 10.5, 12.0, "Mid", lineup=FOE, side="CT", x=9.0)
        + grenade(10, "smoke", 2.0, 30.0, "Ramp", x=10.0)
    )
    bursts = [
        burst(1, 4.5, 26.5, x=101.0),  # burning at 12
        burst(2, 14.5, 36.5, x=102.0),  # bursts after 12
        burst(3, 5.0, 27.0, x=103.0),  # the opponent's, burning
        burst(4, 6.5, 13.5, x=104.0),  # burning
        burst(5, 2.5, 9.5, x=105.0),  # out at 9.5
        burst(6, 12.0, 34.0, x=106.0),  # bursts at the moment exactly
        burst(7, 1.0, 12.0, x=107.0),  # expires at the moment exactly
        burst(8, 5.0, 12.0, x=108.0),  # burns until exactly 12
        burst(9, 12.0, 17.5, x=109.0),  # lit at 12
        burst(10, 3.0, None, x=110.0),  # no expiry recorded: still burning
    ]
    s = one([row("pistol")], LOBBY, events=events, bursts=bursts)
    assert sorted((g.grenade_type, g.side, g.x, g.seconds) for g in s.grenades) == [
        ("incendiary", "CT", 109.0, 12.0),
        ("molotov", "T", 104.0, 6.5),
        ("smoke", "CT", 103.0, 5.0),
        ("smoke", "T", 101.0, 4.5),
        ("smoke", "T", 106.0, 12.0),
        ("smoke", "T", 110.0, 3.0),
    ]


def test_a_grenade_with_no_burst_is_not_in_the_picture() -> None:
    """A smoke the game recorded no burst for is still named by the line
    (its place is the trajectory's), but the picture draws only bursts."""
    events = grenade(1, "smoke", 3.0, 30.0, "Garage")
    s = one([row("pistol")], LOBBY, events=events)
    assert s.grenades == [] and [u.grenade_type for u in s.utility] == ["smoke"]


# -- The three lineup filters (Winston's Q1) --------------------------------------


def test_the_opponent_makes_no_route_no_site_and_no_line_utility() -> None:
    ticks = LOBBY + path(
        "z", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA", lineup=FOE
    )
    deaths = [death("y", 10.0, side="T", lineup=FOE, area="BombsiteB")]
    events = grenade(1, "smoke", 3.0, 30.0, "Garage", lineup=FOE)
    s = one([row("pistol")], ticks, deaths=deaths, events=events,
            bursts=[burst(1, 4.5, 26.5)])
    assert s.sites == [] and [g.players for g in s.groups] == [1]
    assert s.utility == []
    assert len(s.alive) == 2 and len(s.grenades) == 1 and len(s.deaths) == 0


# -- Which rounds, in which order -------------------------------------------------


def test_the_three_latest_newest_match_first_and_the_half_buy_block() -> None:
    rows = (
        [row("force", n, demo="old") for n in (3, 5, 7)]
        + [row("force", n, demo="new") for n in (2, 4)]
        + [row("half", n) for n in (3, 5, 7, 9)]
    )
    keys = [("old", 3), ("old", 5), ("old", 7), ("new", 2), ("new", 4)] + [
        (DEMO, n) for n in (3, 5, 7, 9)
    ]
    ticks = [
        t
        for demo, n in keys
        for t in path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby",
                      round_no=n, demo=demo)
    ]
    shorts = build(rows, ticks, order={"new": 0, "old": 1, DEMO: 2})
    force = [(s.map_demo_id, s.round_no) for s in shorts if s.round_type == "force"]
    assert force == [("new", 4), ("new", 2), ("old", 7)]
    assert [s.round_no for s in shorts if s.round_type == "half"] == [9, 7, 5]
    assert SHORT_ROUND_TYPES is ROUTE_PATTERN_ROUND_TYPES
    assert set(SHORT_ROUND_TYPES) == {"pistol", "eco", "half", "force", "full"}
    assert BLOCK_FI["half"] == "PUOLIOSTOT"


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (PlayedMap(map_demo_id=DEMO, indexed=True, played_on=date(2026, 9, 20),
                   opponent="<foe & co>"),
         "20.09.2026 · vs &lt;foe &amp; co&gt; · kierros 4 · häviö"),
        # Undated: the id tells two matches against one opponent apart.
        (PlayedMap(map_demo_id=DEMO, indexed=True, played_on=None,
                   opponent=None),
         "päivämäärä ei tiedossa · vastustaja ei tiedossa · demo-1 · "
         "kierros 4 · häviö"),
        (PlayedMap(map_demo_id=DEMO, indexed=True, played_on=None,
                   opponent="foe"),
         "päivämäärä ei tiedossa · vs foe · demo-1 · kierros 4 · häviö"),
        (PlayedMap(map_demo_id="ANCIENT_vs_<A VERY LONG NAME>", indexed=False,
                   played_on=None, opponent=None),
         "ei otteluindeksissä · ANCIENT_vs_&lt;A VERY LONG NAME&gt; · "
         "kierros 4 · häviö"),
        # Not on the map's demo list: the id alone, no claim about the index.
        (None, "demo-1 · kierros 4 · häviö"),
    ],
)
def test_the_round_header_has_his_date_and_the_id_where_a_date_is_missing(
    entry, expected
) -> None:
    s = short(map_demo_id=entry.map_demo_id if entry else DEMO, round_no=4,
              won=False)
    assert _round_meta(s, entry) == expected


# -- The caption (every variant) ---------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "caption"),
    [
        ({}, "Kuva 12 s"),
        ({"first_death_seconds": 30.0}, "Kuva 12 s"),
        # Asked exactly 12: no death note.
        ({"first_death_seconds": 15.0}, "Kuva 12 s"),
        ({"first_death_seconds": 13.5, "asked_seconds": 10.5,
          "moment_seconds": 9.0}, "Kuva 9 s (ensimmäinen kuolema 13,5 s)"),
        # The moment equal to the asked one, a whole-second death.
        ({"first_death_seconds": 12.0, "asked_seconds": 9.0,
          "moment_seconds": 9.0}, "Kuva 9 s (ensimmäinen kuolema 12 s)"),
        ({"first_death_seconds": 7.6, "asked_seconds": 4.6,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 7,6 s)"),
        # The moment equal to the death: the picture is after it.
        ({"first_death_seconds": 6.0, "asked_seconds": 3.0,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 6 s)"
         " -- kuva on ensimmäisen kuoleman jälkeen"),
        ({"first_death_seconds": 5.0, "asked_seconds": 2.0,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 5 s)"
         " -- kuva on ensimmäisen kuoleman jälkeen"),
        # One decimal would read 6, a death at the moment with no "after"
        # note; two decimals keep it true, and no more are shown.
        ({"first_death_seconds": 6.0234, "asked_seconds": 3.0234,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 6,02 s)"),
        ({"players_sampled": 9}, "Kuva 12 s · 9/10 pelaajaa näkyvissä"),
    ],
)
def test_every_caption(fields, caption) -> None:
    assert _caption(short(**fields), RULES) == caption


# -- The legend reads every rule from report.json (C18) ----------------------------


@pytest.mark.parametrize(
    ("field", "value", "text"),
    [
        ("picture_seconds", 11.0, "Kuva: 11 s kohdalla"),
        ("picture_seconds", 11.0, "CT-rivi: sijainnit 11 s kohdalla"),
        ("before_death_seconds", 2.5, "tai 2,5 s ennen kierroksen"),
        ("sample_seconds", [3.0, 6.0, 9.0], "Näytepisteet 3-9 s"),
        ("sample_seconds", [3.0, 6.0, 9.0], " 9 s asti"),
        ("sample_seconds", [3.0, 6.0, 9.0], "pelaaja sitellä, elossa tai "
         "kuolleena, 9 s mennessä"),
        ("sample_interval_seconds", 2.0, "Näytepisteet 6-18 s 2 s välein."),
        ("rounds_per_block", 4, "Esimerkkikierroksia enintään 4: "),
        ("grenades", ["smoke"], "Utility: omat (savu) "),
        ("grenades", ["smoke", "incendiary"], "Utility: omat (savu, poltto) "),
    ],
)
def test_the_legend_states_each_rule_from_the_report(field, value, text) -> None:
    rules = RULES.model_copy(update={field: value})
    assert text in _legend(rules, undated=False, team="X", step=None)


def test_the_legend_states_the_game_recorded_windows_and_no_airburst_rule() -> None:
    """Story 5.2: the 1.99 s airburst claim was measured false and is gone;
    the legend says the windows are the game's own, and of a fire left out
    only what the parse knows: no burn matched it (not that the game
    recorded none)."""
    text = _legend(RULES, undated=False, team="X", step=None)
    assert "pelin omien tapahtumien mukaan" in text
    assert "tuli, johon ei osunut yhtään syttymistä" in text
    assert "ei kirjannut" not in text
    assert "1,99" not in text and "ilmassa" not in text


def test_the_legend_states_the_undated_order_only_when_it_applies() -> None:
    uneven = _legend(
        RULES.model_copy(update={"sample_interval_seconds": None}),
        undated=False,
        team="X",
        step=None,
    )
    assert "Näytepisteet 6-18 s.<" in uneven and "välein" not in uneven
    assert "Päiväämättömät" not in _legend(
        RULES, undated=False, team="X", step=None
    )
    assert (
        "Päiväämättömät demot tulevat päivättyjen jälkeen tunnisteen mukaan"
        in _legend(RULES, undated=True, team="X", step=None)
    )


# -- The picture's content ---------------------------------------------------------


def _collected() -> dict:
    """``render``'s empty replay collection, as ``render_short_report``
    starts it."""
    return {"maps": [], "rounds": [], "n": []}


def _png(size: int = 100) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (size, size), (0, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


TWO_FLOORS = MapPicture(
    image="guide.png",
    floors=[
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=20, by=80), zmin=None, zmax=0),
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=60, by=80), zmin=0, zmax=None),
    ],
)


def _drawn(s: ShortRound) -> Image.Image:
    uri = _picture(s, TWO_FLOORS, _base_image(_png()))
    data = base64.b64decode(uri.removeprefix("data:image/jpeg;base64,"))
    return Image.open(io.BytesIO(data)).convert("RGB")


def _near(pixel, colour, slack=60) -> bool:
    return all(abs(a - b) <= slack for a, b in zip(pixel, colour))


def _blue(pixel) -> bool:
    return pixel[2] > 180 and pixel[0] < 120


def _red(pixel) -> bool:
    return pixel[0] > 180 and pixel[2] < 120


def test_the_picture_draws_each_side_on_its_floor_at_the_fits_scale() -> None:
    """100 px scaled to 480: a position at (10, 10) is (30, 70) on the lower
    floor's fit and (70, 70) on the upper one's, times 4.8."""
    image = _drawn(short(alive=[
        ShortPosition(side="CT", x=10, y=10, z=-50),
        ShortPosition(side="T", x=10, y=10, z=50),
    ]))
    assert image.size == (480, 480)
    ct, t = image.getpixel((144, 336)), image.getpixel((336, 336))
    assert _blue(ct) and _near(ct, SIDE_COLOUR["CT"])
    assert _red(t) and _near(t, SIDE_COLOUR["T"])
    assert _near(image.getpixel((240, 240)), (0, 0, 0))


def test_a_cross_is_in_its_sides_colour() -> None:
    image = _drawn(short(deaths=[
        ShortDeath(side="T", x=10, y=40, z=50, seconds=5.0),
        ShortDeath(side="CT", x=10, y=40, z=-50, seconds=5.0),
    ]))
    assert _red(image.getpixel((336, 192)))
    assert _blue(image.getpixel((144, 192)))


def test_smokes_and_fires_are_filled_and_rimmed_in_the_throwers_colour() -> None:
    image = _drawn(short(grenades=[
        ShortGrenade(side="CT", x=-10, y=10, z=50, grenade_type="smoke",
                     seconds=3.0),
        ShortGrenade(side="T", x=30, y=10, z=50, grenade_type="molotov",
                     seconds=8.0),
    ]))
    smoke = image.getpixel((240, 336))
    assert 60 < smoke[0] < 200 and abs(smoke[0] - smoke[2]) < 30
    # The fill over the black test image: the fire's colour at its alpha.
    fire = tuple(round(c * FIRE_FILL[3] / 255) for c in FIRE_FILL[:3])
    assert _near(image.getpixel((432, 336)), fire)
    # The rims, one pixel inside each radius, in the side's colour.
    assert _blue(image.getpixel((240 + SMOKE_RADIUS - 1, 336)))
    assert _red(image.getpixel((432 + FIRE_RADIUS - 1, 336)))


# -- The model refuses what it cannot vouch for (M01-M16) -------------------------


def _death(**kw):
    return ShortDeath(**{"side": "T", "x": 0, "y": 0, "z": 0, "seconds": 1.0, **kw})


INVALID: dict[str, Any] = {
    "a position that is not finite": lambda: ShortPosition(
        side="T", x=float("inf"), y=0, z=0),
    "a death before freeze end": lambda: _death(seconds=-1.0),
    "a grenade the report does not name": lambda: ShortGrenade(
        side="T", x=0, y=0, z=0, grenade_type="flashbang", seconds=1.0),
    "a utility the report does not name": lambda: ShortUtility(
        grenade_type="he", place=place("x"), count=1),
    "a utility counted zero times": lambda: ShortUtility(
        grenade_type="smoke", place=place("x"), count=0),
    "a way of no players": lambda: ShortWay(way_in=None, players=0),
    "a site with no way in": lambda: ShortSite(site="A", seconds=1.0, ways=[],
                                               died=0),
    "more dead than reached the site": lambda: ShortSite(
        site="A", seconds=1.0, ways=[ShortWay(way_in=None, players=1)], died=2),
    "a group naming no place": lambda: ShortGroup(players=1, start=None,
                                                  end=None, died=False),
    "a spot of no players": lambda: ShortSpot(place=place("x"), players=0,
                                              died=False),
    "more sampled than in the round": lambda: short(players_sampled=11),
    "a setup with no moment": lambda: short(
        setup=[ShortSpot(place=place("x"), players=1, died=False)]),
    "a picture with no moment": lambda: short(
        moment_seconds=None, alive=[ShortPosition(side="T", x=0, y=0, z=0)]),
    "an after flag with no moment": lambda: short(
        moment_seconds=None, moment_after_asked=True, players_sampled=0),
    "an after flag that disagrees": lambda: short(moment_after_asked=True),
    "a death after the moment": lambda: short(deaths=[_death(seconds=13.0)]),
    "a grenade after the moment": lambda: short(grenades=[ShortGrenade(
        side="T", x=0, y=0, z=0, grenade_type="smoke", seconds=13.0)]),
    "rules with no grenade": lambda: ShortReportRules.model_validate(
        RULES.model_dump() | {"grenades": []}),
    "floors that leave a gap": lambda: MapPicture(image="g.png", floors=[
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=0, by=0), zmin=None, zmax=0),
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=0, by=0), zmin=10, zmax=None),
    ]),
    "floors that overlap": lambda: MapPicture(image="g.png", floors=[
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=0, by=0), zmin=None, zmax=10),
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=0, by=0), zmin=0, zmax=None),
    ]),
    "floors that leave the top undrawn": lambda: MapPicture(image="g.png", floors=[
        PictureFloor(fit=PictureFit(sx=1, sy=1, bx=0, by=0), zmin=None, zmax=0),
    ]),
}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_the_model_refuses(case: str) -> None:
    with pytest.raises(ValueError):
        INVALID[case]()


# -- The stage, end to end (the reviews' S, O and a ids) --------------------------


def _report_settings():
    return load_settings(REAL_SETTINGS, env_files=()).report


def _append(archive, demo: str, table: str, frame: pl.DataFrame) -> None:
    target = archive.parsed_table(demo, table)
    pl.concat([pl.read_parquet(target), frame]).write_parquet(target)


def _built(tmp_path: Path, image: bytes | None, demos=None):
    demos = demos or {"Nuke_vs_a": "de_nuke"}
    archive = build_archive(tmp_path, {demo: TEAM for demo in demos},
                            map_names=dict(demos))
    for demo in demos:
        # The opponent's smoke in the air at 6 s, and an opponent killed at
        # 5 s: the picture must show both, and the line neither.
        smoke = event_rows(demo, 1, 7, "smoke", lineup=OPPONENT, side="CT",
                           t_s=1.0)
        smoke[1]["t_s"] = 30.0
        _append(archive, demo, "events", events_frame(smoke))
        _append(archive, demo, "bursts", pl.DataFrame(
            [{**burst(7, 1.5, 23.5), "map_demo_id": demo}], schema=BURSTS,
            orient="row"))
        # Killed by no player (a fall), so only the both-teams table holds
        # it: the stage's lineup filter keeps a row whose victim or attacker
        # is the scouted team's.
        _append(archive, demo, "deaths", deaths_frame([death_row(
            demo, 1, victim=f"{OPPONENT}-p2", victim_lineup=OPPONENT,
            victim_side="CT", attacker=None, t_s=5.0)]))
    aggregate_run(archive)
    report = Report.model_validate_json(
        archive.report_json(TEAM).read_text(encoding="utf-8")
    )
    for m in report.maps:
        if m.picture is not None and image is not None:
            target = archive.resolve(f"callouts/{m.picture.image}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(image)
    return archive, report


def test_aggregate_draws_the_opponents_ticks_events_and_deaths(
    tmp_path: Path,
) -> None:
    _, report = _built(tmp_path, None)
    pistol = next(r for r in report.maps[0].short_rounds if r.round_no == 1)
    assert {p.side for p in pistol.alive} == {"T", "CT"}
    assert [(g.side, g.grenade_type) for g in pistol.grenades] == [("CT", "smoke")]
    assert [d.side for d in pistol.deaths] == ["CT"]
    assert pistol.utility == [] or all(u.grenade_type == "smoke"
                                       for u in pistol.utility)


def test_aggregate_keeps_each_maps_rounds_in_its_demo_order(
    tmp_path: Path,
) -> None:
    _, report = _built(tmp_path, None, {"Nuke_vs_b": "de_nuke",
                                        "Nuke_vs_a": "de_nuke",
                                        "Dust2_vs_c": "de_dust2"})
    for m in report.maps:
        demos = [p.map_demo_id for p in m.played_maps]
        rounds = [r.map_demo_id for r in m.short_rounds
                  if (r.side, r.round_type) == ("T", "pistol")]
        assert rounds == demos[:3]
        assert {r.map_demo_id for r in m.short_rounds} <= set(demos)


def test_with_short_rounds_follows_the_reports_own_demo_order(
    tmp_path: Path,
) -> None:
    """O02: the order is the report's ``played_maps``, not the demo id."""
    from pappascout.domain.short_report import with_short_rounds

    archive, report = _built(tmp_path, None, {"Nuke_vs_a": "de_nuke",
                                              "Nuke_vs_b": "de_nuke"})
    m = report.maps[0]
    flipped = report.model_copy(update={"maps": [m.model_copy(update={
        "played_maps": list(reversed(m.played_maps))})]})
    demos = [p.map_demo_id for p in flipped.maps[0].played_maps]

    def parsed(name: str) -> list[dict]:
        return [
            r
            for d in demos
            for r in pl.read_parquet(archive.parsed_table(d, name)).to_dicts()
        ]

    rebuilt = with_short_rounds(
        flipped,
        classified=[
            r
            for d in demos
            for r in pl.read_parquet(archive.classified(TEAM, d)).to_dicts()
        ],
        ticks=parsed("ticks"),
        events=parsed("events"),
        deaths=parsed("deaths"),
        rounds=parsed("rounds"),
        callouts=load_callouts(
            load_settings(REAL_SETTINGS, env_files=()).league.map_pool
        ),
        tracks=pl.concat(
            [pl.read_parquet(archive.parsed_table(d, "tracks")) for d in demos]
        ),
        bursts=parsed("bursts"),
    )
    pistols = [r.map_demo_id for r in rebuilt.maps[0].short_rounds
               if (r.side, r.round_type) == ("T", "pistol")]
    assert pistols == demos == ["Nuke_vs_b", "Nuke_vs_a"]


def test_the_report_is_built_whole_or_not_at_all(tmp_path: Path) -> None:
    """M16: ``None`` is not built and ``[]`` built; one map cannot differ."""
    _, report = _built(tmp_path, None)
    data = report.model_dump()
    unbuilt = dict(data, short_report=None)
    with pytest.raises(ValueError, match="does not agree"):
        Report.model_validate(unbuilt)
    unbuilt["maps"] = [dict(m, short_rounds=None) for m in data["maps"]]
    with pytest.raises(ValueError, match="does not agree"):
        Report.model_validate(unbuilt)  # the picture is still there
    unbuilt["maps"] = [dict(m, short_rounds=None, picture=None)
                       for m in data["maps"]]
    assert Report.model_validate(unbuilt).short_report is None
    half = dict(data, maps=[dict(m, short_rounds=None) for m in data["maps"]])
    with pytest.raises(ValueError, match="does not agree"):
        Report.model_validate(half)


def test_the_blocks_print_in_the_long_reports_order() -> None:
    """R12: pistol, force, eco, half buy, default -- the long report's
    ``ROUND_TYPE_ORDER``, whatever order the rules list them in."""
    entry = PlayedMap(map_demo_id=DEMO, indexed=False, played_on=None,
                      opponent=None)
    rounds = [short(round_type=t, round_no=n)
              for n, t in enumerate(["full", "half", "eco", "force", "pistol"], 1)]
    m = MapReport.model_construct(map_name="de_x", played_maps=[entry],
                                  short_rounds=rounds, picture=None, sides=[])
    html = "\n".join(_map_section(m, {}, RULES, _collected(), {}, None))
    assert re.findall(r"<h4>(.*?)</h4>", html) == [
        "PISTOOLI", "FORCE TAKUT", "ECO TAKUT", "PUOLIOSTOT", "DEFAULT"
    ]


def test_report_writes_the_short_report_beside_the_markdown(tmp_path: Path) -> None:
    image = _png()
    archive, report = _built(tmp_path, image)
    picture = report.maps[0].picture
    result = render_stage.run(_report_settings(), archive, TEAM)
    md, html_rel = result.outputs
    assert html_rel.name == md.name.removesuffix(".md") + ".html"
    html = archive.resolve(html_rel).read_text(encoding="utf-8")
    assert "<img src='data:image/jpeg;base64," in html
    assert "<div class='cap'>Kuva 6 s" in html
    manifest = Manifest.read(archive.resolve(result.manifest_path))
    assert manifest.outputs == [str(md), str(html_rel)]
    assert [(i.result_id, i.sha256) for i in manifest.inputs[1:]] == [
        (f"callouts/{picture.image}", hashlib.sha256(image).hexdigest())
    ]
    assert "pillow" in manifest.tool_versions
    assert f"Short report written: {html_rel}" in _render_report(result)


def _truncated_png() -> bytes:
    """A PNG that :func:`Image.open` accepts and ``load()`` refuses."""
    buffer = io.BytesIO()
    Image.effect_noise((64, 64), 50).convert("RGB").save(buffer, format="PNG")
    data = buffer.getvalue()[:-200]
    Image.open(io.BytesIO(data))  # the header still reads
    return data


def test_a_truncated_image_is_caught_by_its_load() -> None:
    assert image_problem(_truncated_png()) is not None
    assert image_problem(_png()) is None


@pytest.mark.parametrize("kind", ["empty", "truncated", "missing"])
def test_an_unusable_guide_image_costs_the_pictures_not_the_run(
    tmp_path: Path, kind: str
) -> None:
    image = {"empty": b"", "truncated": _truncated_png(), "missing": None}[kind]
    archive, report = _built(tmp_path, image)
    picture = report.maps[0].picture
    result = render_stage.run(_report_settings(), archive, TEAM)
    html = archive.resolve(result.outputs[1]).read_text(encoding="utf-8")
    assert "<img" not in html and html.count(IMAGE_MISSING_FI) == 1
    manifest = Manifest.read(archive.resolve(result.manifest_path))
    assert (f"callouts/{picture.image}", "") in [
        (i.result_id, i.sha256) for i in manifest.inputs
    ]
    assert f"callouts/{picture.image}" in _render_report(result)


def test_a_taken_short_report_name_moves_the_report_on(tmp_path: Path) -> None:
    archive, _ = _built(tmp_path, _png())
    stamp = datetime(2026, 10, 14, 12, 0)
    first = render_stage.run(_report_settings(), archive, TEAM, now=stamp)
    archive.resolve(first.outputs[0]).unlink()  # the .html stays
    second = render_stage.run(_report_settings(), archive, TEAM, now=stamp)
    assert second.outputs[1] != first.outputs[1]
    assert second.outputs[0].name.endswith("-02.md")


def test_a_short_report_that_exists_is_refused_and_the_manifest_written(
    tmp_path: Path, monkeypatch
) -> None:
    """The exclusive create (S05): a .html that appeared after the
    reservation is never overwritten, and the manifest of the written
    Markdown is still written (B11)."""
    archive, _ = _built(tmp_path, _png())
    real = render_stage.reserve_path

    def reserve(archive_, team_key, stamp, slug):
        path, name = real(archive_, team_key, stamp, slug)
        html = archive_.resolve(f"reports/{team_key}/{name[:-3]}.html")
        html.write_text("an old report", encoding="utf-8")
        return path, name

    monkeypatch.setattr(render_stage, "reserve_path", reserve)
    with pytest.raises(PappascoutError, match="already exists"):
        render_stage.run(_report_settings(), archive, TEAM)
    (html,) = archive.reports_dir(TEAM).glob("*.html")
    assert html.read_text(encoding="utf-8") == "an old report"
    (manifest,) = archive.reports_dir(TEAM).glob("*.manifest.json")
    assert [o.endswith(".md") for o in Manifest.read(manifest).outputs] == [True]


def test_render_short_report_escapes_every_name_and_keeps_the_map_order(
    tmp_path: Path,
) -> None:
    archive = build_archive(
        tmp_path, {"Nuke_vs_a": TEAM, "Dust2_vs_b": TEAM},
        map_names={"Nuke_vs_a": "de_nuke", "Dust2_vs_b": "de_dust2"},
    )
    aggregate_run(archive)
    data = json.loads(archive.report_json(TEAM).read_text(encoding="utf-8"))
    data["team"]["display_name"] = "<b>tiimi & co"
    data["team"]["slug"] = "b-tiimi-co"
    data["maps"].reverse()  # render keeps the order it is given
    # A name that sorts last, so a render that re-sorted would show it.
    data["maps"][0]["map_name"] = "de_zz<x&y>"
    for entry in data["maps"][0]["played_maps"]:
        entry.update(indexed=True, played_on="2026-09-20", opponent="<o&p>")
    spot = {"area": "a<b>", "flag": None, "alternates_with": None,
            "alternates_flag": None}
    data["maps"][0]["short_rounds"][0]["groups"].append(
        {"players": 1, "start": spot, "end": None, "died": False}
    )
    report = Report.model_validate(data)
    html = render_short_report(report, {})
    assert html is not None
    assert "<meta name='viewport' content='width=device-width,initial-scale=1'>" in html
    assert "&lt;B&gt;TIIMI &amp; CO ANALYYSI" in html and "<b>" not in html
    assert "vs &lt;o&amp;p&gt;" in html and "a&lt;b&gt;" in html
    assert "<x&y>" not in html.lower()
    titles = [line for line in html.splitlines() if line.startswith("<li>")]
    second = report.maps[1].map_name.removeprefix("de_")
    assert titles == [
        "<li>ZZ&lt;X&amp;Y&gt; 1</li>", f"<li>{second.upper()} 1</li>"
    ]
    sections = re.findall(r"display:inline'>(.*?)</h2>", html)
    assert sections == ["Zz&lt;x&amp;y&gt;", second.capitalize()]


def test_a_map_without_a_picture_or_a_sample_says_so() -> None:
    entry = PlayedMap(map_demo_id=DEMO, indexed=False, played_on=None,
                      opponent=None)
    rounds = [short(round_no=1), short(round_no=2), short(
        round_no=3, moment_seconds=None, players_sampled=0)]
    for picture, images, reason in [
        (None, {}, NO_IMAGE_FI),
        (TWO_FLOORS, {}, IMAGE_MISSING_FI),
    ]:
        m = MapReport.model_construct(map_name="de_x", played_maps=[entry],
                                      short_rounds=rounds, picture=picture,
                                      sides=[])
        html = "\n".join(_map_section(m, images, RULES, _collected(), {}, None))
        assert html.count(f"Ei kuvia: {reason}") == 1
        assert html.count(f"Ei kuvaa: {NO_SAMPLE_FI}") == 1
    m = MapReport.model_construct(map_name="de_x", played_maps=[entry],
                                  short_rounds=rounds[:1], picture=TWO_FLOORS,
                                  sides=[])
    html = "\n".join(
        _map_section(m, {"guide.png": _png()}, RULES, _collected(), {}, None)
    )
    assert "<div class='cap'>Kuva 12 s</div>" in html
    assert html.count("Ei kierroksia: ") == 2  # once per side


def test_a_report_without_a_short_report_writes_none() -> None:
    report = Report.model_construct(short_report=None, maps=[])
    assert render_short_report(report, {}) is None


# -- The schema's record, and the contracts with the long report ------------------


def test_the_schema_entry_says_new_fields_with_a_default() -> None:
    data = json.loads(
        (Path(__file__).parent / "data" / "schema_changes.json").read_text(
            encoding="utf-8"
        )
    )
    entry = data["meaning_only"]["22.0.0"]
    assert "new fields with a default" in entry and "7.0.0" in entry
    assert data["versions"]["22.0.0"] == []


def _private_reads(source: Path, module: str) -> set[str]:
    """The private names a source reads from ``module``: imported by name;
    read as an attribute of the module under any name it is bound to --
    ``import a.b.c`` (then ``a.b.c._x``), ``import a.b.c as m``, ``from a.b
    import c``, or a package alias (``from a import b as p``, then
    ``p.c._x``); or by ``getattr(<the module>, "_x")``."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    bound: dict[str, str] = {}
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names |= {a.name for a in node.names if a.name.startswith("_")}
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                bound[a.asname or a.name] = f"{node.module}.{a.name}"
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    bound[a.asname] = a.name
                else:
                    head = a.name.partition(".")[0]
                    bound[head] = head

    def dotted(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return bound.get(node.id)
        if isinstance(node, ast.Attribute):
            outer = dotted(node.value)
            return None if outer is None else f"{outer}.{node.attr}"
        return None

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("_")
            and dotted(node.value) == module
        ):
            names.add(node.attr)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and dotted(node.args[0]) == module
            and isinstance(node.args[1], ast.Constant)
            and str(node.args[1].value).startswith("_")
        ):
            names.add(node.args[1].value)
    return names


def test_the_finder_sees_a_module_alias(tmp_path: Path) -> None:
    source = tmp_path / "m.py"
    source.write_text(
        "from pappascout.domain import aggregate as agg\nx = agg._secret\n",
        encoding="utf-8",
    )
    assert _private_reads(source, "pappascout.domain.aggregate") == {"_secret"}


@pytest.mark.parametrize(
    ("source", "module", "contract"),
    [
        ("domain/short_report.py", "pappascout.domain.aggregate",
         aggregate_module.SHORT_REPORT_PARTS),
        ("render/short.py", "pappascout.render.view",
         view_module.SHORT_REPORT_VIEW_PARTS),
    ],
)
def test_the_short_reports_private_reads_are_the_named_contract(
    source, module, contract
) -> None:
    assert _private_reads(SRC / source, module) == set(contract)


def test_a_place_is_written_by_the_long_reports_function() -> None:
    assert _place(RoutePlace(area="x<y", flag="coarse")) == "x&lt;y (karkea)"


# -- Review round 3: the T line (the lead's A1-A6) --------------------------------


def foe_kill(seconds: float, attacker_area: str, *, lineup: str = OWN) -> dict:
    """An opponent killed by ``lineup``'s player standing in ``attacker_area``."""
    return {**death("z", seconds), "attacker_lineup_key": lineup,
            "attacker_area": attacker_area}


def round_row(win_reason: str | None) -> dict[str, Any]:
    return {"map_demo_id": DEMO, "round_no": 1, "win_reason": win_reason}


def test_a1_a_death_on_the_site_by_the_last_sample_is_an_entry() -> None:
    """The window is the route's own (its death step): killed on the site by
    the last sample point is on the site, and his way in is the junction
    before the kill. The moment is shown to a tenth (12,34 -> 12,3)."""
    ticks = path("a", "TSpawn", "Lobby", "Squeaky") + path(
        "b", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
    s = one([row("pistol")], ticks, deaths=[own_death("a", 12.34, "BombsiteA")])
    assert [(x.site, x.seconds) for x in s.sites] == [("A", 12.34)]
    assert _line(s) == (
        "A-sitelle 12,3 s, 1 pelaaja: 1 Squeaky kautta (1 kuoli). "
        "Muut: 1 Lobby -> Mid."
    )


def test_a2_no_site_is_said_by_the_rounds_own_last_sample() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Mid", grid=[6.0, 9.0, 12.0])
    s = one([row("pistol")], ticks)
    assert _line(s) == "Ei sitellä 12 s mennessä. Pelaajat: 1 Lobby -> Mid."


def test_a3_after_the_last_sample_a_site_is_said_as_later() -> None:
    """Killed on B at 40 s and killing from A at 35 s, both after the last
    sample point (18 s): later sites, earliest first. The opponent killing
    from a site, and the team's kill from a site by the last sample point,
    are not."""
    ticks = path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
    deaths = [
        own_death("a", 40.0, "BombsiteB"),
        foe_kill(35.0, "BombsiteA"),
        foe_kill(30.0, "BombsiteB", lineup=FOE),
        foe_kill(18.0, "BombsiteB"),
    ]
    s = one([row("pistol")], ticks, deaths=deaths)
    assert [(x.site, x.seconds) for x in s.later] == [("A", 35.0), ("B", 40.0)]
    assert _line(s) == (
        "Ei sitellä 18 s mennessä. Myöhemmin A-sitellä 35 s. "
        "Myöhemmin B-sitellä 40 s. Pelaajat: 1 Lobby -> kuoli BombsiteB."
    )


def test_a3_a_kill_from_a_site_before_the_last_sample_is_not_later() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
    s = one([row("pistol")], ticks, deaths=[foe_kill(18.0, "BombsiteB")])
    assert s.later == []


@pytest.mark.parametrize(
    ("side", "reason", "bomb", "text"),
    [
        ("T", "bomb_exploded", "exploded", "Pommi räjähti"),
        ("T", "bomb_defused", "defused", "Pommi purettiin"),
        ("T", "t_killed", None, None),
        ("T", None, None, None),
        ("CT", "bomb_exploded", None, None),
    ],
)
def test_a3_the_bomb_is_read_from_the_rounds_win_reason(
    side, reason, bomb, text
) -> None:
    ticks = path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid", side=side)
    s = one([row("pistol", side=side)], ticks, rounds=[round_row(reason)])
    assert s.bomb == bomb
    if text is not None:
        assert _line(s) == (
            f"Ei sitellä 18 s mennessä. {text}. Pelaajat: 1 Lobby -> Mid."
        )


def test_a4_a_site_player_who_died_off_the_site_counts_as_dead() -> None:
    """(N kuoli) is the site's players who died at any moment of the round,
    on the site or off it: here at 40 s, in Garage."""
    ticks = path("a", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
    s = one([row("pistol")], ticks, deaths=[own_death("a", 40.0, "Garage")])
    assert _line(s) == "A-sitelle 15 s, 1 pelaaja: 1 Squeaky kautta (1 kuoli)."


def test_a5_a_round_with_no_sample_keeps_its_dead() -> None:
    """No sample point: no path, no no-site part, and the dead still in the
    line by where they died."""
    deaths = [own_death("a", 10.0, "Garage"), own_death("b", 20.0, "BombsiteA")]
    s = one([row("pistol")], [], deaths=deaths)
    assert s.last_sample_seconds is None and s.sites == [] and s.later == []
    assert _line(s) == "Pelaajat: 1 kuoli BombsiteA · 1 kuoli Garage."


def test_a4_a6_the_legend_says_whose_deaths_and_when() -> None:
    legend = _legend(RULES, undated=False, team="X", step=None)
    assert "(N kuoli) = sitelle menneistä kuoli kierroksen aikana" in legend
    assert "; T:n kuoli X = kuoli kierroksen aikana paikassa X" in legend
    assert "; CT:n kuoli X = kuollut siihen mennessä" in legend
    assert "Myöhemmin X-sitellä = 18 s jälkeen oma pelaaja kuoli" in legend
    assert "Pommi räjähti / purettiin = kierroksen voittotapa" in legend
    # Whose deaths and when differ by side: neither rule is said of both.
    assert "; CT:n kuoli X = kuoli kierroksen aikana" not in legend
    assert "; T:n kuoli X = kuollut siihen mennessä" not in legend


def test_the_legend_with_no_sample_grid_says_so() -> None:
    legend = _legend(
        RULES.model_copy(
            update={"sample_seconds": [], "sample_interval_seconds": None}
        ),
        undated=False,
        team="X",
        step=None,
    )
    assert "Näytepisteet ?-? s." in legend and " ? s asti" in legend


# -- Review round 3: the CT line --------------------------------------------------


def test_the_ct_line_needs_a_sample_by_12_s() -> None:
    ticks = path("a", "CTSpawn", "Heaven", side="CT", grid=[15.0, 18.0])
    s = one([row("pistol", side="CT")], ticks)
    assert (s.setup, s.setup_seconds, _line(s)) == ([], None, "")


def test_a_ct_killed_exactly_at_the_sample_point_is_dead_there() -> None:
    ticks = path("a", "CTSpawn", "Heaven", "Heaven", side="CT") + path(
        "b", "CTSpawn", "Mid", side="CT")
    deaths = [death("b", 12.0, side="CT", lineup=OWN, area="Mid")]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths)
    assert _line(s) == "Asetelma 12 s: 1 Heaven · 1 kuoli Mid."


def test_a_dead_cts_alive_sample_at_12_s_does_not_count_him_twice() -> None:
    """The kill (10 s) is the table's word, whatever the sample says."""
    ticks = path("a", "CTSpawn", "Mid", "Mid", side="CT")
    deaths = [death("a", 10.0, side="CT", lineup=OWN, area="Mid")]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths)
    assert _line(s) == "Asetelma 12 s: 1 kuoli Mid."


def test_a_ct_sampled_dead_at_12_s_with_no_death_row_is_not_standing() -> None:
    ticks = path("a", "CTSpawn", "Heaven", side="CT") + [
        tick("a", 12.0, "Mid", side="CT", alive=False)
    ] + path("b", "CTSpawn", "Ramp", "Ramp", side="CT")
    s = one([row("pistol", side="CT")], ticks)
    assert _line(s) == "Asetelma 12 s: 1 Ramp."


def test_the_living_spots_come_before_the_dead_whatever_the_count() -> None:
    ticks = path("a", "CTSpawn", "Heaven", "Heaven", side="CT")
    deaths = [death(v, 8.0, side="CT", lineup=OWN, area="Mid") for v in "bc"]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths)
    assert _line(s) == "Asetelma 12 s: 1 Heaven · 2 kuoli Mid."


def test_the_ct_line_names_by_callout_and_split_position(tmp_path: Path) -> None:
    """Standing in the split site at a part's position names the part; a
    place with a callout names the callout; a death keeps its place's flag
    (Mid has no callout) and its position (the part, not the coarse site)."""
    callouts = _split_site(tmp_path)
    ticks = (
        path("a", "CTSpawn", "BombsiteA", "BombsiteA", side="CT", x=2.0, y=-2.0)
        + path("b", "CTSpawn", "Lobby", "Lobby", side="CT")
    )
    deaths = [
        death("c", 8.0, side="CT", lineup=OWN, area="Mid"),
        death("d", 9.0, side="CT", lineup=OWN, area="BombsiteA"),
    ]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths, callouts=callouts)
    assert _line(s) == (
        "Asetelma 12 s: 1 a box · 1 lobby · 1 kuoli Mid (pelin nimi) · "
        "1 kuoli a box."
    )


# -- Review round 3: the rules, the picture, the digest ---------------------------


def test_the_rules_name_the_short_grenades() -> None:
    assert SHORT_GRENADES == ("smoke", "molotov", "incendiary")
    assert _rules([], []).grenades == list(SHORT_GRENADES)


def _two_splits(tmp_path: Path, second_image: str):
    split = (
        "[de_nuke.{area}.split]\n{floor}\n"
        'image = "{image}"\norigin = [0.0, 0.0]\ncell = [20.0, 10.0]\n'
        'columns = "ABCD"\nrows = 4\nsource = "t"\n'
        "[de_nuke.{area}.split.fit]\nsx = 1.0\nsy = 1.0\nbx = 0.0\nby = 0.0\n"
        '[[de_nuke.{area}.split.parts]]\ncallout = "{name}"\ncells = ["A1a"]\n'
        'junction = true\njunction_source = "t"\nconfidence = "stated"\n'
        'source = "t"\n'
    )
    entry = 'neighbours = 2\nconfidence = "stated"\nsource = "t"\n'
    text = "".join(
        f'[de_nuke.{area}]\ncallout = "{name} site"\ncoarse = true\n'
        f"junction = false\n{entry}"
        + split.format(area=area, image=image, name=name, floor=floor)
        # Two floors, as Nuke's: the loader refuses two images on one floor.
        for area, image, name, floor in [
            ("BombsiteA", "a.png", "a box", "zmax = 0.0"),
            ("BombsiteB", second_image, "b box", "zmin = 0.0"),
        ]
    )
    target = tmp_path / "callouts.toml"
    target.write_text(text, encoding="utf-8")
    return load_callouts(["de_nuke"], target)["de_nuke"]


def test_map_picture_refuses_two_images_in_one_map(tmp_path: Path) -> None:
    assert map_picture("de_nuke", _two_splits(tmp_path, "a.png")).image == "a.png"
    with pytest.raises(PappascoutError, match="de_nuke .* 2 guide images"):
        map_picture("de_nuke", _two_splits(tmp_path, "b.png"))
    assert map_picture("de_nuke", None) is None


def test_the_format_digest_is_the_modules_normalised_bytes() -> None:
    """Computed here from the file's own bytes, not by the function's
    reading of them: a digest of another file, or of nothing, fails."""
    source = (SRC / "render" / "short.py").read_bytes()
    expected = hashlib.sha256(source.replace(b"\r\n", b"\n")).hexdigest()
    assert short_format_digest() == expected
    assert expected != hashlib.sha256(b"").hexdigest()


def test_the_format_digest_is_the_same_for_crlf_and_lf(
    tmp_path: Path, monkeypatch
) -> None:
    import pappascout.render as render_package

    text = b"a = 1\nb = 2\n"
    digests = []
    for name, data in (("lf.py", text), ("crlf.py", text.replace(b"\n", b"\r\n"))):
        target = tmp_path / name
        target.write_bytes(data)
        monkeypatch.setattr(render_package, "SHORT_FORMAT_PATH", target)
        digests.append(short_format_digest())
    assert digests == [hashlib.sha256(text).hexdigest()] * 2


# -- Review round 3: the images and the stage's failure paths ---------------------


def test_every_map_with_a_picture_has_its_image_read(tmp_path: Path) -> None:
    """A map with a picture and no short rounds still has its image read, so
    the short report never says of it that the image could not be read."""
    from types import SimpleNamespace

    from pappascout.archive.paths import ArchivePaths

    archive = ArchivePaths(tmp_path)
    (tmp_path / "callouts").mkdir()
    (tmp_path / "callouts" / "guide.png").write_bytes(_png())
    report = SimpleNamespace(maps=[SimpleNamespace(picture=TWO_FLOORS,
                                                   short_rounds=[])])
    images, inputs, problems = render_stage.read_guide_images(archive, report)
    assert list(images) == ["guide.png"] and problems == []
    assert [i.result_id for i in inputs] == ["callouts/guide.png"]


def test_a_decompression_bomb_is_an_image_problem(monkeypatch) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    assert "decompression bomb" in (image_problem(_png()) or "").lower()


def _only_md_in_the_manifest(archive) -> None:
    (manifest,) = archive.reports_dir(TEAM).glob("*.manifest.json")
    assert [o.endswith(".md") for o in Manifest.read(manifest).outputs] == [True]


def test_a_failed_short_report_write_is_raised_after_the_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    archive, _ = _built(tmp_path, _png())
    real = render_stage.atomic_write_text
    broken = OSError(28, "No space left on device")

    def write(path, text):
        if str(path).endswith(".html"):
            raise broken
        return real(path, text)

    monkeypatch.setattr(render_stage, "atomic_write_text", write)
    with pytest.raises(PappascoutError, match="could not be written to") as info:
        render_stage.run(_report_settings(), archive, TEAM)
    assert info.value.__cause__ is broken
    assert list(archive.reports_dir(TEAM).glob("*.html")) == []
    _only_md_in_the_manifest(archive)


def test_a_failed_reservation_is_raised_after_the_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    archive, _ = _built(tmp_path, _png())
    real = os.open
    denied = PermissionError(13, "Permission denied")

    def reserve(path, *args, **kwargs):
        if str(path).endswith(".html"):
            raise denied
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", reserve)
    with pytest.raises(PappascoutError, match="could not be reserved") as info:
        render_stage.run(_report_settings(), archive, TEAM)
    assert info.value.__cause__ is denied
    _only_md_in_the_manifest(archive)


def test_a_failed_manifest_does_not_mask_the_short_reports_failure(
    tmp_path: Path, monkeypatch
) -> None:
    archive, _ = _built(tmp_path, _png())
    real = render_stage.atomic_write_text

    def write(path, text):
        if str(path).endswith(".html"):
            raise OSError(28, "No space left on device")
        return real(path, text)

    def manifest_write(self, path):
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(render_stage, "atomic_write_text", write)
    monkeypatch.setattr(Manifest, "write", manifest_write)
    with pytest.raises(PappascoutError) as info:
        render_stage.run(_report_settings(), archive, TEAM)
    assert "The short report could not be written to" in str(info.value)
    assert "The manifest could not be written either" in str(info.value)


# -- Review round 3: the contract finder's forms ----------------------------------


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("import pappascout.render.view\nx = pappascout.render.view._x\n", "_x"),
        ("from pappascout import render as r\nx = r.view._y\n", "_y"),
        ("from pappascout.render import view\nx = getattr(view, '_z')\n", "_z"),
        ("import pappascout.render.view as v\nx = getattr(v, '_w', None)\n", "_w"),
    ],
)
def test_the_finder_sees_imports_package_aliases_and_getattr(
    tmp_path: Path, source: str, found: str
) -> None:
    target = tmp_path / "m.py"
    target.write_text(source + "y = view_other._no\n", encoding="utf-8")
    assert _private_reads(target, "pappascout.render.view") == {found}


# -- Story 5.3: the summary, the line's sentences, the drawn legend --------------
#
# The lead's decisions 1-10 of 2026-10-23 (spec-5-3-block-summary.md, its
# sections "Lead decisions on phase 1" and "Lead decisions on his feedback").


def _pattern(
    path_: tuple[str, ...],
    rounds: list[tuple[str, int, int]],
    *,
    stayed: bool = False,
    newest: bool | None = True,
) -> RoutePattern:
    """A recurring route over ``(demo, round, players)``; a demo id that is
    not composed is its own match (``selection.match_of``)."""
    return RoutePattern(
        path=[place(a) for a in path_],
        stayed=stayed,
        rounds=[
            RoutePatternRound(map_demo_id=d, round_no=n, players=p)
            for d, n, p in rounds
        ],
        newest=newest,
    )


def _block(
    round_type: str,
    rounds: int,
    maps: int,
    patterns=(),
    area=(),
    *,
    small: bool | None = None,
) -> RoundTypeReport:
    """The block's fields the summary reads; nothing else is built."""
    return RoundTypeReport.model_construct(
        round_type=round_type,
        sample=Sample.model_construct(rounds=rounds, matches=maps),
        small_sample=rounds < 3 if small is None else small,
        route_patterns=list(patterns),
        area_route_patterns=list(area),
    )


def _summary_of(
    block: RoundTypeReport,
    *,
    threshold: int | None = 3,
    recency: bool = True,
    side: str = "T",
) -> tuple[str, list[str]]:
    """The summary's head and its lines, as the reader sees them."""
    text = _summary(block, threshold, recency, side)
    (head,) = re.findall(r"<div class='head'>(.*?)</div>", text)
    return html_module.unescape(head), [
        html_module.unescape(item) for item in re.findall(r"<li>(.*?)</li>", text)
    ]


#: The thin line's words: the model's rule, never "no common route".
NONE = "Toistuvaa reittiä yhtä paikkaa pidemmälle ei löytynyt"

FORCE = [("d1", 5, 4), ("d2", 3, 3), ("d3", 7, 4), ("d3", 9, 4)]


def test_the_summary_reads_count_first_one_route_per_line() -> None:
    """Decision 8: the block named in words, its rounds and maps; then each
    route as ``n/m kierroksella: <path>, <players>``, the maps where they
    say something the rounds do not, and the recency mark."""
    block = _block(
        "force",
        7,
        4,
        [
            _pattern(("Lobby",), FORCE),
            _pattern(
                ("Lobby", "Squeaky"),
                [("d1", 5, 1), ("d2", 3, 1), ("d3", 7, 1)],
                stayed=True,
                newest=False,
            ),
        ],
    )
    head, items = _summary_of(block)
    assert head == "T FORCE TAKUT: 7 kierrosta 4 kartasta"
    assert items == [
        "4/7 kierroksella: Lobby, yleensä 4 pelaajaa — 3/4 kartassa, uusin "
        "mukana",
        "3/7 kierroksella: Lobby -> Squeaky, 1 pelaaja jää sinne — 3/4 "
        "kartassa, ei uusimmassa",
    ]


def test_the_summary_prints_what_the_long_report_prints_for_the_block() -> None:
    """Decision 1: the summary's routes are the long report's own selection
    -- its threshold, and a moved prefix hidden when every one of its rounds
    is an extension's -- with the long report's numbers, never a recount."""
    rounds3 = [("d1", 1, 3), ("d2", 2, 3), ("d3", 3, 3)]
    block = _block(
        "full",
        9,
        3,
        [
            _pattern(("Lobby",), rounds3),  # hidden: its extension's rounds
            _pattern(("Lobby", "Ramp"), rounds3),
            _pattern(("Outside",), [("d1", 4, 2), ("d2", 5, 2)]),  # 2 < 3
            _pattern(
                ("Hut",), [("d1", 6, 1), ("d2", 7, 1), ("d3", 8, 1)], stayed=True
            ),
        ],
    )
    lines, _ = view_module._route_pattern_lines(
        block, 3, view_module._Flags(), matches=True, recency=True
    )
    long = [(c.n, c.m, c.text.split(",")[0]) for line in lines for c in line.claims]
    _, items = _summary_of(block)
    summary = [
        (
            int(i.split("/")[0]),
            int(i.split("/")[1].split()[0]),
            i.split(": ", 1)[1].split(",")[0],
        )
        for i in items
    ]
    assert summary == long == [(3, 9, "Lobby -> Ramp"), (3, 9, "Hut")]


def test_the_summary_cuts_at_three_routes_and_says_where_the_rest_are() -> None:
    patterns = [
        _pattern((a,), [("d1", n, 2), ("d2", n + 10, 2), ("d3", n + 20, 2)])
        for n, a in enumerate(["A1", "A2", "A3", "A4"], 1)
    ]
    _, items = _summary_of(_block("full", 9, 3, patterns))
    assert len(items) == SUMMARY_PATTERNS + 1 == 4
    assert items[-1] == "Lisää reittejä pitkässä raportissa."
    _, items = _summary_of(_block("full", 9, 3, patterns[:3]))
    assert len(items) == 3 and "Lisää" not in items[-1]


def test_the_area_level_speaks_only_where_the_fine_level_prints_nothing() -> None:
    area = [_pattern(("Yard",), [("d1", 1, 2), ("d2", 2, 2), ("d3", 3, 2)])]
    fine = [_pattern(("Lobby",), [("d1", 1, 2), ("d2", 2, 2), ("d3", 3, 2)])]
    _, items = _summary_of(_block("full", 9, 3, [], area))
    assert items[0].startswith("3/9 kierroksella: Yard, ")
    _, items = _summary_of(_block("full", 9, 3, fine, area))
    assert [i.split(",")[0] for i in items] == ["3/9 kierroksella: Lobby"]


@pytest.mark.parametrize(
    ("round_type", "rounds", "maps", "line"),
    [
        ("half", 1, 1, "Yksi kierros ei kerro toistoa."),
        ("force", 3, 2, f"{NONE} (vaaditaan kaikilla 3 kierroksella)."),
        ("force", 4, 2, f"{NONE} (vaaditaan vähintään 3 kierroksella)."),
        # The pistol filters nothing; the model's floor speaks.
        ("pistol", PATTERN_MIN_ROUNDS, PATTERN_MIN_ROUNDS,
         f"{NONE} (vaaditaan kaikilla {PATTERN_MIN_ROUNDS} kierroksella)."),
        ("pistol", 4, 4,
         f"{NONE} (vaaditaan vähintään {PATTERN_MIN_ROUNDS} kierroksella)."),
    ],
)
def test_a_block_with_no_printed_route_says_why(
    round_type, rounds, maps, line
) -> None:
    """Decision 5 and the lead's decision 2 on phase 1: a block is thin only
    when no route prints, and then it says why, with its base."""
    head, items = _summary_of(_block(round_type, rounds, maps))
    assert items == [line]
    assert f"{rounds} kierros" in head


def test_a_two_round_block_keeps_its_route_and_is_marked_small() -> None:
    """The lead's decision 2 on phase 1: a 2/2 route still prints (the long
    report's threshold is capped at the block's rounds), marked."""
    block = _block(
        "eco", 2, 1, [_pattern(("Hell",), [("d1", 1, 3), ("d1", 2, 3)])]
    )
    head, items = _summary_of(block)
    assert head == "T ECO TAKUT: 2 kierrosta 1 kartasta — pieni otanta"
    assert items == ["2/2 kierroksella: Hell, 3 pelaajaa — uusin mukana"]
    head, _ = _summary_of(_block("eco", 7, 3, small=False))
    assert "pieni otanta" not in head


def test_the_pistol_head_says_one_round_from_each_map() -> None:
    head, _ = _summary_of(_block("pistol", 4, 4), side="CT")
    assert head == "CT PISTOOLI: 4 kierrosta, 1 joka pelatusta kartasta (4 karttaa)"
    head, _ = _summary_of(_block("pistol", 1, 1))
    assert head == "T PISTOOLI: 1 kierros 1 kartasta — pieni otanta"
    # More pistols than maps (overtime's own): then said as counted.
    head, _ = _summary_of(_block("pistol", 5, 4))
    assert head == "T PISTOOLI: 5 kierrosta 4 kartasta"
    # Only the pistol is one per map: a force block whose rounds are its maps
    # is not (the guard on the type, review round 1's decision 31).
    head, _ = _summary_of(_block("force", 4, 4))
    assert head == "T FORCE TAKUT: 4 kierrosta 4 kartasta"


def test_the_map_fraction_is_left_out_when_it_is_the_round_fraction() -> None:
    """The long report's rule (``Claim.sample_text``): ``3/4 kartassa`` after
    ``3/4 kierroksella`` says nothing new. A one-map block states no map
    fraction at all (``_block_states_matches``)."""
    pistol = [("d1", 1, 4), ("d2", 1, 4), ("d3", 1, 4)]
    _, (item,) = _summary_of(_block("pistol", 4, 4, [_pattern(("Lobby",), pistol)]))
    assert item == "3/4 kierroksella: Lobby, 4 pelaajaa — uusin mukana"
    one_map = [("d1", 1, 2), ("d1", 2, 2), ("d1", 3, 2)]
    _, (item,) = _summary_of(_block("full", 7, 1, [_pattern(("Lobby",), one_map)]))
    assert "kartassa" not in item


@pytest.mark.parametrize(
    ("recency", "newest", "mark"),
    [
        (True, True, " — uusin mukana"),
        (True, False, " — ei uusimmassa"),
        (True, None, ""),  # the order is not known
        (False, True, ""),  # a map of one match states no mark
    ],
)
def test_the_recency_mark_is_shown_only_where_the_map_states_one(
    recency, newest, mark
) -> None:
    pattern = _pattern(
        ("Lobby",), [("d1", 1, 2), ("d1", 2, 2), ("d1", 3, 2)], newest=newest
    )
    _, (item,) = _summary_of(_block("full", 7, 1, [pattern]), recency=recency)
    assert item == "3/7 kierroksella: Lobby, 2 pelaajaa" + mark


def test_the_map_section_takes_the_recency_rule_from_the_map() -> None:
    """``_map_states_recency``: a map of one match marks nothing, a map of
    two marks every line it can."""
    pattern = _pattern(("Lobby",), [("d1", 1, 2), ("d2", 2, 2), ("d2", 3, 2)])
    block = _block("full", 7, 2, [pattern])
    entry = PlayedMap(map_demo_id=DEMO, indexed=False, played_on=None,
                      opponent=None)
    for matches, marked in [(1, False), (2, True)]:
        m = MapReport.model_construct(
            map_name="de_x",
            played_maps=[entry],
            picture=None,
            short_rounds=[short(round_type="full")],
            sample=Sample.model_construct(matches=matches),
            sides=[SideReport.model_construct(side="T", round_types=[block])],
        )
        text = "\n".join(_map_section(m, {}, RULES, _collected(), {}, 3))
        assert ("uusin mukana" in text) is marked
        assert "<div class='head'>T DEFAULT: 7 kierrosta 2 kartasta</div>" in text


# -- Story 5.3: the T line names its parts (decision 9) ----------------------------


def test_a_sites_players_are_the_sum_of_its_ways() -> None:
    site = ShortSite(
        site="A",
        seconds=24.0,
        ways=[
            ShortWay(way_in=place("Hut"), players=2),
            ShortWay(way_in=None, players=1),
        ],
        died=3,
    )
    assert site.players == 3
    with pytest.raises(ValueError, match="died than reached it"):
        ShortSite(
            site="A", seconds=24.0, ways=[ShortWay(way_in=None, players=1)], died=2
        )


def test_the_t_line_names_the_site_its_players_and_the_others() -> None:
    s = short(
        sites=[
            ShortSite(
                site="A",
                seconds=36.0,
                ways=[
                    ShortWay(way_in=place("Hut"), players=2),
                    ShortWay(way_in=None, players=1),
                ],
                died=1,
            )
        ],
        groups=[
            ShortGroup(
                players=2, start=place("Lobby"), end=place("Ramp"), died=False
            ),
            ShortGroup(players=1, start=place("Outside"), end=None, died=False),
        ],
        utility=[
            ShortUtility(grenade_type="smoke", place=place("Garage"), count=1)
        ],
    )
    assert _line(s) == (
        "A-sitelle 36 s, 3 pelaajaa: 2 Hut kautta · 1 suoraan (1 kuoli). "
        "Muut: 2 Lobby -> Ramp · 1 Outside (viimeksi nähty siellä 45 s "
        "mennessä). "
        "Savu: Garage."
    )


def test_a_one_place_player_is_said_to_be_last_seen_there() -> None:
    """A player whose first junction is the last place he was seen alive
    -- seen at one place only, or back where he started (X -> Y -> X) --
    went nowhere the line can show: the place is where he was last seen by
    the last sample point, said so, never read as a way."""
    s = short(
        groups=[
            ShortGroup(players=1, start=place("Lobby"), end=None, died=False),
            ShortGroup(
                players=1, start=place("Lobby"), end=place("Lobby"), died=True
            ),
            ShortGroup(players=1, start=None, end=place("Mid"), died=True),
        ]
    )
    assert _line(s) == (
        "Ei sitellä 45 s mennessä. Pelaajat: 1 Lobby (viimeksi nähty siellä "
        "45 s mennessä) · 1 Lobby -> kuoli Lobby · 1 kuoli Mid."
    )


# -- Story 5.3: the drawn legend (decision 7) --------------------------------------


def test_the_legend_draws_the_replays_symbols_with_the_replays_constants() -> None:
    """Decisions 14 and 25 of review round 1: each symbol is drawn with the
    names the replay's script reads from its JSON; the scouted team and the
    opponent are each drawn in both side colours, the opponent with the
    dark rim and the smaller dot."""
    legend = _legend(RULES, undated=False, team="Tiimi <x>", step=None)
    keys = {
        words: svg
        for svg, words in re.findall(
            r"<span class='key'>(<svg.*?</svg>)(.*?)</span>", legend
        )
    }
    red, blue = _rgb(SIDE_COLOUR["T"]), _rgb(SIDE_COLOUR["CT"])

    def ring(fill, rim, width, r):
        return f"r='{r}' fill='{fill}' stroke='{rim}' stroke-width='{width}'"

    q = CROSS_RADIUS
    expected = {
        "T": [ring(red, "none", 0, DOT_RADIUS)],
        "CT": [ring(blue, "none", 0, DOT_RADIUS)],
        "Tiimi &lt;x&gt; (toistossa)": [
            ring(red, OWN_RIM, OWN_RIM_WIDTH, DOT_RADIUS),
            ring(blue, OWN_RIM, OWN_RIM_WIDTH, DOT_RADIUS),
        ],
        "vastustaja (toistossa)": [
            ring(red, OPPONENT_RIM, OPPONENT_RIM_WIDTH, OPPONENT_DOT_RADIUS),
            ring(blue, OPPONENT_RIM, OPPONENT_RIM_WIDTH, OPPONENT_DOT_RADIUS),
        ],
        "kuollut": [
            f"M{15 - q} {15 - q}L{15 + q} {15 + q}",
            f"stroke='{CROSS_EDGE}' stroke-width='{CROSS_EDGE_WIDTH}'",
            f"stroke='{red}' stroke-width='{CROSS_WIDTH}'",
        ],
        GRENADE_TYPE_FI["smoke"]: [
            ring(_rgb(SMOKE_FILL), red, GRENADE_RIM_WIDTH, SMOKE_RADIUS)
        ],
        f"{GRENADE_TYPE_FI['molotov']} / {GRENADE_TYPE_FI['incendiary']}": [
            ring(_rgb(FIRE_FILL), red, GRENADE_RIM_WIDTH, FIRE_RADIUS)
        ],
        GRENADE_TYPE_FI["flashbang"]: [
            ring(_rgb(FLASH_FILL), FLASH_RIM, GRENADE_RIM_WIDTH, FLASH_RADIUS)
        ],
        GRENADE_TYPE_FI["he"]: [
            ring("none", _rgb(FIRE_FILL[:3]), HE_WIDTH, HE_RADIUS)
        ],
    }
    assert list(keys) == list(expected)
    for words, fragments in expected.items():
        for fragment in fragments:
            assert fragment in keys[words], (words, fragment)


def test_the_replay_and_the_picture_draw_with_the_legends_names() -> None:
    """Decision 14: the script reads every rim, width and the opponent's
    radius from its JSON (the names the legend draws with), and holds no
    literal of its own; the still picture rims a dot with the same name."""
    for literal in ("o?'#fff':'#111'", "o?2:1.5", "dot-(o?0:1)",
                    "[5,'#000']", "D.he,3)", "'#fff',2)"):
        assert literal not in _REPLAY_JS, literal
    for name in ("D.st.own", "D.st.opp", "D.st.cross", "D.st.grenade",
                 "D.st.flash", "D.st.he", "D.r.opp"):
        assert name in _REPLAY_JS, name
    image = _drawn(short(alive=[ShortPosition(side="T", x=30, y=10, z=50)]))
    rim = image.getpixel((432 + DOT_RADIUS, 336))
    assert min(rim) > 150, rim  # OWN_RIM, white


def test_the_group_size_is_the_models_typical_and_peak() -> None:
    """Decisions 12 and 21: the domain says the size -- the largest, and
    the usual one as the median of the rounds rounded down -- and both
    reports read it; the short report says no "together" (decision 22)."""
    def sizes(*players):
        return _pattern(("Lobby",), [(f"d{i}", i, p) for i, p in
                                     enumerate(players, 1)])

    p = sizes(2, 2, 3, 4)
    assert (p.players_typical, p.players_max, p.players_varied) == (2, 4, True)
    assert sizes(1, 4).players_typical == 1  # the lower middle
    assert sizes(4, 3, 4, 4).players_typical == 4
    assert (sizes(3, 3).players_varied, sizes(3, 3).players_max) == (False, 3)
    block = _block("full", 9, 4, [sizes(2, 2, 3, 4)])
    _, (item,) = _summary_of(block)
    assert "Lobby, yleensä 2, enintään 4 pelaajaa —" in item
    _, (item,) = _summary_of(_block("full", 9, 4, [sizes(4, 3, 4, 4)]))
    assert "Lobby, yleensä 4 pelaajaa —" in item
    _, (item,) = _summary_of(_block("full", 9, 4, [sizes(3, 3, 3)]))
    assert "Lobby, 3 pelaajaa —" in item and "yhdessä" not in item
    # The long report keeps its own word, read off the same property.
    lines, _ = view_module._route_pattern_lines(
        block, 3, view_module._Flags(), matches=False, recency=False
    )
    assert lines[0].claims[0].text == "Lobby, jopa 4 pelaajaa"


def test_the_ct_block_says_its_setup_comes_later() -> None:
    """Decision 18: a CT pattern is a path from the first junction passed,
    and read count-first it would contradict ``Asetelma 12 s``; the CT block
    keeps its head and says the setup comes later."""
    pattern = _pattern(("Hell",), [("d1", 1, 3), ("d2", 2, 3), ("d3", 3, 3)])
    head, items = _summary_of(_block("full", 9, 3, [pattern]), side="CT")
    assert head == "CT DEFAULT: 9 kierrosta 3 kartasta"
    assert items == [
        "Alkuasetelma tulee myöhemmässä versiossa; reitit ovat pitkässä "
        "raportissa."
    ]


def test_a_side_that_all_opened_one_way_is_not_said_to_share_no_route() -> None:
    """Decision 19, on the model's own engine: five players all opening
    through one place in both rounds make no pattern (a one-place path of
    the whole side divides nothing), so the block is thin -- and the line
    says no route **beyond one place** recurred, never that none did."""
    rows = [row("eco", n) for n in (1, 2)]
    ticks = [
        t
        for n in (1, 2)
        for player in "abcde"
        for t in path(player, "TSpawn", "Mid", "Mid", "Mid", round_no=n)
    ]
    patterns = aggregate_module.route_patterns_for(
        rows, ticks, [], [OWN], {DEMO: 0}, None
    )
    assert patterns == []
    _, items = _summary_of(_block("eco", 2, 1, patterns))
    assert items == [f"{NONE} (vaaditaan kaikilla {PATTERN_MIN_ROUNDS} "
                     "kierroksella)."]
    assert "ei samaa" not in items[0]


def test_the_last_sample_point_bounds_what_the_window_says() -> None:
    """Decision 20: until Story 5.4 reads the whole round, a place last
    seen and a group still at its path's end are bounded by the last sample
    point, said with its moment."""
    s = short(
        last_sample_seconds=24.0,
        groups=[ShortGroup(players=1, start=place("Lobby"), end=None,
                           died=False)],
    )
    assert "1 Lobby (viimeksi nähty siellä 24 s mennessä)" in _line(s)
    legend = _legend(RULES, undated=False, team="X", step=None)
    assert ("jää sinne = vielä reitin päässä viimeisessä näytepisteessä "
            "(18 s), ei kierroksen lopussa") in legend


def test_the_details_explain_every_mark_a_line_prints() -> None:
    """Decision 23: each mark the lines and the summary can print, read
    from the constant that prints it."""
    legend = html_module.unescape(
        _legend(RULES, undated=False, team="X", step=None)
    )
    for mark in (
        view_module.ROUTE_RETURN,
        view_module.ROUTE_COARSE_MARK.strip(),
        view_module.ROUTE_INFERRED_MARK.strip(),
        view_module.ROUTE_NO_CALLOUT_MARK.strip(),
        view_module._capitalise(view_module.UNKNOWN_AREA),
        view_module.RECENCY_NEWEST_INCLUDED,
        view_module.RECENCY_NEWEST_ABSENT,
        "k/M kartassa",
        "viimeksi nähty siellä",
        "ilman reittiä",
        f"vähintään {PATTERN_MIN_ROUNDS} kierroksella",
    ):
        assert mark in legend, mark


def test_every_details_sentence_starts_with_a_capital() -> None:
    """Decision 27; a sentence opening on a mark's bracket is the mark's."""
    legend = _legend(RULES, undated=True, team="X", step="0,25 s")
    for sentence in re.findall(r"<li>(.*?)</li>", legend):
        assert sentence[0].isupper() or sentence[0] == "(", sentence
    assert "Valinta &quot;nimet&quot; näyttää" in legend


def test_the_example_rule_says_newest_only_where_dates_exist() -> None:
    """Decision 24: undated demos are ordered by id, so the example rule
    says no "uusimman", and the undated caveat says the order is not the
    games'."""
    dated = _legend(RULES, undated=False, team="X", step=None)
    undated = _legend(RULES, undated=True, team="X", step=None)
    assert "ensin kunkin uusimman kartan viimeisin" in dated
    assert "uusimman kartan" not in undated
    assert "ensin kunkin kartan viimeisin, sitten seuraavat" in undated
    assert "tunnisteen mukaan, eivät pelijärjestyksessä." in undated


def test_the_claim_tail_is_the_long_reports_own() -> None:
    """Decisions 17 and 29: one function writes what follows a claim's
    round fraction for both reports."""
    assert view_module.claim_tail(3, 4, 3, 4, True) == [
        view_module.RECENCY_NEWEST_INCLUDED
    ]
    assert view_module.claim_tail(3, 7, 3, 4, False, match_unit="kartassa") == [
        "3/4 kartassa",
        view_module.RECENCY_NEWEST_ABSENT,
    ]
    assert view_module.claim_tail(3, 7, None, None, None) == []
    claim = view_module.Claim(text="x", n=3, m=7, matches_n=2, matches_m=4,
                              newest=False)
    assert claim.sample_text == "3/7 kierroksesta, 2/4 ottelussa, ei uusimmassa"


def test_the_summary_escapes_the_path() -> None:
    pattern = _pattern(("<b>&",), [("d1", 1, 2), ("d2", 2, 2), ("d3", 3, 2)])
    text = _summary(_block("full", 9, 3, [pattern]), 3, True, "T")
    assert "&lt;b&gt;&amp;" in text and "<b>" not in text


def test_the_reports_threshold_reaches_the_summary_end_to_end(
    tmp_path: Path,
) -> None:
    """``render_short_report`` reads the report's own threshold
    (``thresholds_used``) for the summary, as the long report does: a route
    of two rounds in a block of more shows at a threshold of two, not of
    three."""
    _, report = _built(tmp_path, None)
    m = report.maps[0]
    side = next(s for s in m.sides if s.side == "T")
    # The built default block, taken as five rounds (render validates
    # nothing), with a route of two: the threshold decides alone.
    block = next(b for b in side.round_types if b.round_type == "full")
    pattern = _pattern(("Wanted",), [("d1", 1, 2), ("d2", 2, 2)])
    block_copy = block.model_copy(update={
        "route_patterns": [pattern],
        "sample": block.sample.model_copy(update={"rounds": 5}),
    })
    sides = [
        s.model_copy(update={"round_types": [
            block_copy if b is block else b for b in s.round_types]})
        if s is side else s
        for s in m.sides
    ]
    for threshold, shown in [(3, False), (2, True)]:
        used = {**report.thresholds_used,
                "thresholds": {**report.thresholds_used["thresholds"],
                               "small_sample_rounds": threshold}}
        page = render_short_report(
            report.model_copy(update={
                "thresholds_used": used,
                "maps": [m.model_copy(update={"sides": sides}),
                         *report.maps[1:]],
            }),
            {},
        )
        assert ("Wanted" in page) is shown, threshold


def test_a_short_round_needs_its_block_and_a_map_one_match_per_map(
    tmp_path: Path,
) -> None:
    """Decisions 16 and 30: the summary reads the round's block, and writes
    the block's matches as played maps; the model refuses a report where
    either would fail in silence -- a map recorded in two demo files of one
    match among them, built by the stage."""
    from test_report_model import _with_a_short_round, full_report

    written = _with_a_short_round(full_report()).model_dump(mode="json")
    m = written["maps"][0]
    present = {(s["side"], b["round_type"]) for s in m["sides"]
               for b in s["round_types"]}
    absent = next(t for t in SHORT_ROUND_TYPES if ("T", t) not in present
                  or ("CT", t) not in present)
    side = "T" if ("T", absent) not in present else "CT"
    orphan = json.loads(json.dumps(written))
    orphan["maps"][0]["short_rounds"][0].update(side=side, round_type=absent)
    with pytest.raises(PappascoutError, match="no round type block"):
        Report.model_validate(orphan)
    match = "1-4c98a93e-19da-4baa-8633-f0f8d2e9a809"
    with pytest.raises(PappascoutError, match="1 matches in 2 played maps"):
        _built(tmp_path, None,
               demos={f"{match}-0": "de_nuke", f"{match}-1": "de_nuke"})


def test_every_other_rule_is_in_a_closed_details() -> None:
    legend = _legend(RULES, undated=True, team="X", step="0,25 s")
    keys, details = legend.split("<details", 1)
    assert details.startswith(
        " class='legend'><summary>Miten tätä luetaan</summary>"
    )
    assert " open" not in details.split(">", 1)[0]
    sentences = re.findall(r"<li>(.*?)</li>", details)
    assert len(sentences) == len(DETAILS_FI) + 2  # the replay, the undated
    # No sentence outside it, and the picture's moment only as its note.
    assert "<li>" not in keys and "Kuva" not in keys
    assert sum("Kuva: 12 s kohdalla" in x for x in sentences) == 1


# -- Story 5.3: the example rounds, round-robin over the maps ----------------------


def _robin(*demos: tuple[str, tuple[int, ...]]) -> list[tuple[str, int]]:
    """The force block's shown rounds; ``demos`` newest first."""
    rows = [row("force", n, demo=d) for d, ns in demos for n in ns]
    ticks = [
        t
        for d, ns in demos
        for n in ns
        for t in path("a", "TSpawn", "Lobby", "Lobby", round_no=n, demo=d)
    ]
    order = {d: i for i, (d, _) in enumerate(demos)}
    return [(s.map_demo_id, s.round_no) for s in build(rows, ticks, order=order)]


def test_one_map_shows_its_three_latest_rounds() -> None:
    assert _robin(("m1", (2, 5, 8, 11))) == [("m1", 11), ("m1", 8), ("m1", 5)]


def test_three_maps_show_the_latest_round_of_each() -> None:
    """Decision 3 on phase 1: the latest of each of the three latest maps,
    newest map first -- never three rounds of one map (F7: 24 of 35)."""
    shown = _robin(
        ("m1", (3, 9, 12)), ("m2", (4, 6)), ("m3", (2, 7)), ("m4", (5,))
    )
    assert shown == [("m1", 12), ("m2", 6), ("m3", 7)]


def test_two_maps_fill_up_from_the_newest_map() -> None:
    assert _robin(("m1", (3, 9)), ("m2", (4, 6, 8))) == [
        ("m1", 9),
        ("m1", 3),
        ("m2", 8),
    ]
    assert _robin(("m1", (3,)), ("m2", (4, 6, 8))) == [
        ("m1", 3),
        ("m2", 8),
        ("m2", 6),
    ]


# -- Story 5.3: the 25.0.0 rise, meaning only --------------------------------------


def test_a_24_0_0_report_is_refused_and_told_why(tmp_path: Path) -> None:
    """25.0.0 changes what ``short_rounds`` means (round-robin), not its
    shape: a 24.0.0 file still validates, so only the version gate refuses
    it, with the sentence saying what changed."""
    from test_report_model import _with_a_short_round, full_report

    from pappascout.domain.report import REPORT_SCHEMA_CHANGE, REPORT_SCHEMA_VERSION
    from pappascout.stages.render import read_report

    data = json.loads(
        (Path(__file__).parent / "data" / "schema_changes.json").read_text(
            encoding="utf-8"
        )
    )
    assert REPORT_SCHEMA_VERSION == "25.0.0"
    assert data["versions"]["25.0.0"] == []
    assert "round-robin" in data["meaning_only"]["25.0.0"]
    written = _with_a_short_round(full_report()).model_dump(mode="json")
    written["schema_version"] = "24.0.0"
    Report.model_validate(written)  # the old shape is the new one
    path_ = tmp_path / "report.json"
    path_.write_text(json.dumps(written), encoding="utf-8")
    with pytest.raises(PappascoutError) as raised:
        read_report(path_, written["team"]["key"])
    assert "24.0.0" in str(raised.value)
    assert REPORT_SCHEMA_CHANGE in str(raised.value)
    assert REPORT_SCHEMA_CHANGE.startswith("Version 25.0.0 ")
    assert "round-robin" in REPORT_SCHEMA_CHANGE


# -- Story 5.3 review round 1, item 32: the verification gap's survivors ---------


def test_the_area_level_is_held_to_the_blocks_threshold() -> None:
    """S05: the area level's routes are selected at the block's own
    threshold, as the fine level's are: a two-round area route in a block
    that asks for three stays out, and the block is thin."""
    area = [_pattern(("Yard",), [("d1", 1, 2), ("d2", 2, 2)])]
    _, items = _summary_of(_block("full", 9, 3, [], area))
    assert items == [f"{NONE} (vaaditaan vähintään 3 kierroksella)."]


def test_a_pistol_route_of_two_maps_shows_whatever_the_reports_threshold() -> None:
    """S07c: the pistol filters nothing (``block_thresholds``), so a route on
    two of four pistols prints at a report threshold of three."""
    route = _pattern(("Lobby",), [("d1", 1, 3), ("d2", 1, 3)])
    _, items = _summary_of(_block("pistol", 4, 4, [route]), threshold=3)
    assert items == ["2/4 kierroksella: Lobby, 3 pelaajaa — uusin mukana"]


def test_the_small_mark_is_the_blocks_own_flag() -> None:
    """S13: ``pieni otanta`` reads ``RoundTypeReport.small_sample``, the
    model's mark, not a count of its own: a flag that disagrees with any
    fixed round count is what prints."""
    head, _ = _summary_of(_block("eco", 5, 2, small=True))
    assert head.endswith(" — pieni otanta")
    head, _ = _summary_of(_block("eco", 2, 1, small=False))
    assert "pieni otanta" not in head


@pytest.mark.parametrize(
    ("round_type", "words"),
    [
        ("pistol", "PISTOOLI"),
        ("force", "FORCE TAKUT"),
        ("eco", "ECO TAKUT"),
        ("half", "PUOLIOSTOT"),
        ("full", "DEFAULT"),
    ],
)
def test_every_summary_names_its_block_by_the_headings_words(
    round_type, words
) -> None:
    """S26 and decision 26: one constant for the heading and the summary,
    and every word of it pinned."""
    head, _ = _summary_of(_block(round_type, 5, 3))
    assert head.startswith(f"T {words}: ")
    assert BLOCK_FI[round_type] == words


def _sectioned(t_rounds: int, ct_rounds: int) -> str:
    """One map with a default block on each side, as ``_map_section``
    writes it."""
    entry = PlayedMap(map_demo_id=DEMO, indexed=False, played_on=None,
                      opponent=None)
    m = MapReport.model_construct(
        map_name="de_x",
        played_maps=[entry],
        picture=None,
        short_rounds=[short(round_type="full", side="T"),
                      short(round_type="full", side="CT", round_no=2)],
        sample=Sample.model_construct(matches=3),
        sides=[
            SideReport.model_construct(
                side="T", round_types=[_block("full", t_rounds, 3)]),
            SideReport.model_construct(
                side="CT", round_types=[_block("full", ct_rounds, 3)]),
        ],
    )
    return "\n".join(_map_section(m, {}, RULES, _collected(), {}, 3))


def test_each_sides_summary_is_its_own_blocks() -> None:
    """S27, under decision 18: the CT block's summary reads the CT block
    -- its own rounds -- and says the CT clause."""
    text = _sectioned(7, 5)
    heads = re.findall(r"<div class='head'>(.*?)</div>", text)
    assert heads == ["T DEFAULT: 7 kierrosta 3 kartasta",
                     "CT DEFAULT: 5 kierrosta 3 kartasta"]
    ct = text.split("<h3>CT SIDE</h3>")[1]
    assert "Alkuasetelma tulee myöhemmässä versiossa" in ct


def test_the_summary_sits_under_its_heading_and_above_its_rounds() -> None:
    """S28 and S30: heading, summary, then the example rounds, per block."""
    text = _sectioned(7, 5)
    for side in ("T SIDE", "CT SIDE"):
        part = text.split(f"<h3>{side}</h3>")[1].split("<h3>")[0]
        heading = part.index("<h4>DEFAULT</h4>")
        summary = part.index("<div class='sum'>")
        first_round = part.index("<div class='round'>")
        assert heading < summary < first_round, side
