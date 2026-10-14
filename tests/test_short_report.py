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
import io
import json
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
    RoutePlace,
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
)
from pappascout.domain.short_report import (
    FIRE_AIRBURST_SECONDS,
    SHORT_ROUND_TYPES,
    picture_moment,
    short_rounds_for,
)
from pappascout.errors import PappascoutError
from pappascout.render import view as view_module
from pappascout.render.short import (
    BLOCK_FI,
    DIRECT_FI,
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
    _round_meta,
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
    rows, ticks, deaths=(), events=(), *, order=None, callouts=None
) -> list[ShortRound]:
    return short_rounds_for(
        rows,
        ticks,
        list(events),
        list(deaths),
        iter([OWN]),  # a generator, read once (the first review's B10)
        order or {DEMO: 0},
        callouts,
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
    fire_burn_seconds=7.0,
    fire_airburst_seconds=FIRE_AIRBURST_SECONDS,
    sample_seconds=GRID,
    sample_interval_seconds=3.0,
)


def short(**fields: Any) -> ShortRound:
    base: dict[str, Any] = dict(
        map_demo_id=DEMO, round_no=1, side="T", round_type="pistol", won=True,
        sites=[], groups=[], players_without_route=0, setup=[],
        setup_seconds=None, last_sample_seconds=45.0, utility=[],
        first_death_seconds=None, asked_seconds=12.0, moment_seconds=12.0,
        moment_after_asked=False, players_sampled=10, players_in_round=10,
        alive=[], deaths=[], grenades=[],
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
        f"A-sitelle 12 s: 2 Squeaky, 1 {DIRECT_FI} · "
        "1 Outside -> Garage, 1 ilman reittiä"
    )


def test_a_dead_players_sample_on_the_site_is_no_entry() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby") + [
        tick("a", 18.0, "BombsiteA", alive=False)
    ]
    s = one([row("pistol")], ticks)
    assert s.sites == [] and _line(s).startswith("ei sitellä · ")


def test_a_death_on_the_site_any_time_in_the_round_reaches_it() -> None:
    """The lead's A2-A3 of round 2: the window is the round, and the dead
    are counted from the deaths table, after the last sample point too."""
    ticks = (
        path("a", "TSpawn", "Lobby", "Squeaky", "Squeaky", "Squeaky")
        + path("b", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
    )
    deaths = [own_death("a", 50.0, "BombsiteA"), own_death("b", 60.0, "BombsiteA")]
    s = one([row("pistol")], ticks, deaths=deaths)
    (site,) = s.sites
    assert (site.site, site.seconds, site.died) == ("A", 15.0, 2)
    assert _line(s) == "A-sitelle 15 s: 2 Squeaky (2 kuoli)"


def test_a_player_who_died_after_the_last_sample_reads_kuoli() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
    s = one([row("pistol")], ticks, deaths=[own_death("a", 40.0, "Garage")])
    assert _line(s) == "ei sitellä · 1 Lobby -> kuoli Garage"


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
    assert _line(s).endswith("2 Lobby -> Mid, 1 Outside -> kuoli Garage")
    assert [g.died for g in s.groups] == [False, True]


def test_two_sites_are_in_the_order_they_were_reached() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Ramp", "BombsiteB", "BombsiteB")
        + path("b", "TSpawn", "Lobby", "Lobby", "Hut", "BombsiteA")
    )
    s = one([row("pistol")], ticks)
    assert [(x.site, x.seconds) for x in s.sites] == [("B", 15.0), ("A", 18.0)]
    assert _line(s).startswith("B-sitelle 15 s: ")
    assert "; A-sitelle 18 s: " in _line(s)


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
    assert _line(s) == "12 s: 2 Ramp, 1 Heaven, 1 kuoli Mid"


def test_without_a_12_s_sample_the_ct_line_names_the_last_before_it() -> None:
    ticks = path("a", "CTSpawn", "Heaven", side="CT", grid=[6.0, 9.0])
    s = one([row("pistol", side="CT")], ticks)
    assert s.setup_seconds == 9.0 and _line(s) == "9 s: 1 Heaven"


def test_the_opponent_is_not_in_the_ct_line() -> None:
    ticks = path("a", "CTSpawn", "Heaven", "Heaven", "Heaven", side="CT") + path(
        "z", "TSpawn", "Ramp", "Ramp", "Ramp", lineup=FOE)
    deaths = [death("y", 8.0, side="T", lineup=FOE, area="Ramp")]
    s = one([row("pistol", side="CT")], ticks, deaths=deaths)
    assert _line(s) == "12 s: 1 Heaven"
    assert len(s.alive) == 2


# -- The utility (his decision 2, the lead's A5) ----------------------------------


def test_the_line_names_own_smokes_and_fires_only() -> None:
    events = (
        grenade(1, "smoke", 3.0, 30.0, "Garage")
        + grenade(2, "smoke", 4.0, 31.0, "Garage")
        + grenade(3, "flashbang", 5.0, 6.6, "Ramp")
        + grenade(4, "molotov", 5.0, 6.5, "Heaven")
        + grenade(5, "incendiary", 6.0, 7.0, "Hut")
        + grenade(6, "molotov", 5.0, 7.0, "Silo")  # the 2.0 s fuse
        + grenade(7, "smoke", 5.0, 30.0, "Secret", lineup=FOE, side="CT")
        + grenade(8, "smoke", 19.0, 40.0, "Main")  # after the last sample
        + grenade(9, "smoke", 4.0, 30.0, None)  # no place
    )
    s = one([row("pistol")], LOBBY, events=events)
    assert _line(s).endswith(" · savu Garage ×2 · molotov Heaven · poltto Hut")


@pytest.mark.parametrize(
    ("landed", "kept"),
    [(1.95, True), (1.96, True), (1.984, True), (1.99, False), (2.0, False)],
)
def test_the_fire_cut_is_at_1_99_s(landed: float, kept: bool) -> None:
    # Thrown at 0 s, so the landing is the throw-to-detonation time exactly.
    events = grenade(1, "molotov", 0.0, landed, "Heaven")
    # A death at 9 s puts the picture at 6 s, inside the fire's burn.
    s = one([row("pistol")], LOBBY, events=events, deaths=[death("b", 9.0)])
    assert bool(s.utility) is kept and bool(s.grenades) is kept


def test_the_picture_draws_both_teams_smokes_and_burning_fires() -> None:
    events = (
        grenade(1, "smoke", 3.0, 30.0, "Garage", x=1.0)
        + grenade(2, "smoke", 13.0, 40.0, "Garage", x=2.0)  # thrown after 12
        + grenade(3, "smoke", 4.0, 30.0, "Secret", lineup=FOE, side="CT", x=3.0)
        + grenade(4, "molotov", 5.0, 6.5, "Heaven", x=4.0)  # burns 6.5-13.5
        + grenade(5, "incendiary", 1.0, 2.5, "Mid", lineup=FOE, side="CT",
                  x=5.0)  # out at 9.5
        + grenade(6, "smoke", 12.0, 30.0, "Ramp", x=6.0)  # thrown at 12
        + grenade(7, "smoke", 1.0, 12.0, "Ramp", x=7.0)  # gone at 12
        + grenade(8, "incendiary", 3.5, 5.0, "Mid", lineup=FOE, side="CT",
                  x=8.0)  # burns until exactly 12
        + grenade(9, "incendiary", 10.5, 12.0, "Mid", lineup=FOE, side="CT",
                  x=9.0)  # landed at 12
    )
    s = one([row("pistol")], LOBBY, events=events)
    assert sorted((g.grenade_type, g.side, g.x, g.seconds) for g in s.grenades) == [
        ("incendiary", "CT", 9.0, 12.0),
        ("molotov", "T", 4.0, 6.5),  # a fire's seconds is its landing
        ("smoke", "CT", 3.0, 4.0),
        ("smoke", "T", 1.0, 3.0),
        ("smoke", "T", 6.0, 12.0),
    ]


# -- The three lineup filters (Winston's Q1) --------------------------------------


def test_the_opponent_makes_no_route_no_site_and_no_line_utility() -> None:
    ticks = LOBBY + path(
        "z", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA", lineup=FOE
    )
    deaths = [death("y", 10.0, side="T", lineup=FOE, area="BombsiteB")]
    events = grenade(1, "smoke", 3.0, 30.0, "Garage", lineup=FOE)
    s = one([row("pistol")], ticks, deaths=deaths, events=events)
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
    assert set(SHORT_ROUND_TYPES) == {"pistol", "eco", "half", "force", "full"}
    assert BLOCK_FI["half"] == "PUOLIOSTOT"


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (PlayedMap(map_demo_id=DEMO, indexed=True, played_on=date(2026, 9, 20),
                   opponent="<foe & co>"),
         "20.09.2026 · vs &lt;foe &amp; co&gt; · kierros 4 · häviö"),
        (PlayedMap(map_demo_id=DEMO, indexed=True, played_on=None,
                   opponent=None),
         "päivämäärä ei tiedossa · vastustaja ei tiedossa · kierros 4 · häviö"),
        (PlayedMap(map_demo_id="ANCIENT_vs_<A VERY LONG NAME>", indexed=False,
                   played_on=None, opponent=None),
         "ei otteluindeksissä · ANCIENT_vs_&lt;A VERY LONG NAME&gt; · "
         "kierros 4 · häviö"),
    ],
)
def test_the_round_header_is_written_as_the_long_reports_demo_row(
    entry, expected
) -> None:
    s = short(map_demo_id=entry.map_demo_id, round_no=4, won=False)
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
        ("picture_seconds", 11.0, "Kuvan hetki: 11 s freezetimen"),
        ("picture_seconds", 11.0, "CT: sijainnit 11 s näytepisteessä"),
        ("before_death_seconds", 2.5, "tai 2,5 s ennen kierroksen"),
        ("fire_burn_seconds", 6.0, "syttynyt alle 6 s ennen"),
        ("fire_airburst_seconds", 1.99, "räjähdys tuli 1,99 s heitosta"),
        ("fire_airburst_seconds", 1.8, "räjähdys tuli 1,8 s heitosta"),
        ("sample_seconds", [3.0, 6.0, 9.0], "Näytepisteet 3-9 s"),
        ("sample_seconds", [3.0, 6.0, 9.0], " 9 s asti"),
        ("sample_interval_seconds", 2.0, " 2 sekunnin välein"),
        ("rounds_per_block", 4, "lohkossa enintään 4 kierrosta"),
        ("grenades", ["smoke"], "Utility: omat (savu) "),
        ("grenades", ["smoke", "incendiary"], "Utility: omat (savu, poltto) "),
    ],
)
def test_the_legend_states_each_rule_from_the_report(field, value, text) -> None:
    rules = RULES.model_copy(update={field: value})
    assert text in _legend(rules, undated=False)


def test_the_legend_states_the_undated_order_only_when_it_applies() -> None:
    assert "sekunnin välein" not in _legend(
        RULES.model_copy(update={"sample_interval_seconds": None}), undated=False
    )
    assert "ilman päivämäärää" not in _legend(RULES, undated=False)
    assert (
        "Demot ilman päivämäärää tulevat päivättyjen jälkeen demon tunnisteen "
        "mukaan" in _legend(RULES, undated=True)
    )


# -- The picture's content ---------------------------------------------------------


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
    assert _near(image.getpixel((432, 336)), (249, 115, 22))
    # The rims: 13 px and 6 px out from the centres, in the side's colour.
    assert _blue(image.getpixel((240 + 12, 336)))
    assert _red(image.getpixel((432 + 5, 336)))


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
        callouts=load_callouts(
            load_settings(REAL_SETTINGS, env_files=()).league.map_pool
        ),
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
                                  short_rounds=rounds, picture=None)
    html = "\n".join(_map_section(m, {}, RULES))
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
                                      short_rounds=rounds, picture=picture)
        html = "\n".join(_map_section(m, images, RULES))
        assert html.count(f"Ei kuvia: {reason}") == 1
        assert html.count(f"Ei kuvaa: {NO_SAMPLE_FI}") == 1
    m = MapReport.model_construct(map_name="de_x", played_maps=[entry],
                                  short_rounds=rounds[:1], picture=TWO_FLOORS)
    html = "\n".join(_map_section(m, {"guide.png": _png()}, RULES))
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
    """The private names a source reads from ``module``: imported by name,
    or read as an attribute of the module imported under any alias."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    package, _, leaf = module.rpartition(".")
    aliases: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names |= {a.name for a in node.names if a.name.startswith("_")}
        elif isinstance(node, ast.ImportFrom) and node.module == package:
            aliases |= {a.asname or a.name for a in node.names if a.name == leaf}
        elif isinstance(node, ast.Import):
            aliases |= {a.asname for a in node.names if a.name == module and a.asname}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
            and node.attr.startswith("_")
        ):
            names.add(node.attr)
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
