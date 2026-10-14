"""Tests for the short report (Story 5.1): the rounds, the line, the picture,
the stage.

Every table is built by hand here: the rules are the product owner's
decisions of 2026-10-06 and 2026-10-14 and the lead's of 2026-10-14
(``tiivis-raportti-pyynto-2026-10-06.md`` and the review round in the BMAD
output), and each test says which one it holds.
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

import pytest
from PIL import Image

from conftest import REAL_SETTINGS
from pappascout.archive.manifest import Manifest
from pappascout.cli import _render_report
from pappascout.domain import aggregate as aggregate_module
from pappascout.domain.models import CalloutEntry, load_settings
from pappascout.domain.report import (
    MapPicture,
    PictureFit,
    PictureFloor,
    PlayedMap,
    Report,
    RoutePlace,
    ShortDeath,
    ShortGrenade,
    ShortPosition,
    ShortReportRules,
    ShortRound,
)
from pappascout.domain.short_report import (
    FIRE_AIRBURST_SECONDS,
    SHORT_ROUND_TYPES,
    picture_moment,
    short_rounds_for,
)
from pappascout.render.short import (
    BLOCK_FI,
    DIRECT_FI,
    IMAGE_MISSING_FI,
    SIDE_COLOUR,
    _base_image,
    _caption,
    _line,
    _picture,
    _place,
    _round_meta,
    render_short_report,
)
from pappascout.stages import render as render_stage
from test_stage_aggregate import TEAM, build_archive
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
        "y": 0.0,
        "z": 0.0,
        "area": area,
        "is_alive": alive,
    }


def path(player: str, *areas: str, **kwargs: Any) -> list[dict[str, Any]]:
    """One player at the grid's points, one area each."""
    return [tick(player, s, a, **kwargs) for s, a in zip(GRID, areas)]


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


def grenade(
    number: int,
    kind: str,
    thrown: float,
    burst: float,
    area: str,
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
    rows, ticks, deaths=(), events=(), *, order=None, callouts=None, groups=None
) -> list[ShortRound]:
    return short_rounds_for(
        rows,
        ticks,
        list(events),
        list(deaths),
        iter([OWN]),  # a generator, read once (the review's B10)
        order or {DEMO: 0},
        callouts,
        groups,
    )


RULES = ShortReportRules(
    round_types=list(SHORT_ROUND_TYPES),
    rounds_per_block=3,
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
        sites=[], groups=[], players_without_route=0, setup=[], rotations=[],
        last_sample_seconds=45.0, utility=[], first_death_seconds=None,
        asked_seconds=12.0, moment_seconds=12.0, moment_after_asked=False,
        players_sampled=10, players_in_round=10, alive=[], deaths=[],
        grenades=[],
    )
    return ShortRound(**{**base, **fields})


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
    (s,) = build(
        [row("pistol")],
        path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby"),
        deaths=[death("b", 13.0)],
    )
    assert s.first_death_seconds == 13.0 and s.moment_seconds == 9.0


# -- Deaths as crosses, at the kill's own position (his answer 6) ----------------


def test_a_cross_is_at_the_kills_position_and_the_dead_are_not_dots() -> None:
    """The victim's sample says x=100 at 6 s; the kill says x=-40 at 5 s.
    The cross is the kill's, because a player can move between samples, and
    the dead player is no dot."""
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby") + [
        tick("b", 6.0, "Mid", lineup=FOE, side="CT", x=100.0, alive=False)
    ]
    (s,) = build([row("pistol")], ticks, deaths=[death("b", 5.0, x=-40.0)])
    assert s.moment_seconds == 6.0 and s.moment_after_asked
    assert [(d.side, d.x, d.y, d.seconds) for d in s.deaths] == [
        ("CT", -40.0, 7.0, 5.0)
    ]
    assert [(p.side, p.x) for p in s.alive] == [("T", 0.0)]
    assert (s.players_sampled, s.players_in_round) == (2, 2)


def test_a_death_after_the_moment_is_not_drawn() -> None:
    (s,) = build(
        [row("pistol")],
        path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby"),
        deaths=[death("b", 5.0, x=1.0), death("c", 6.5, x=2.0)],
    )
    assert s.moment_seconds == 6.0
    assert [d.seconds for d in s.deaths] == [5.0]


def test_the_model_refuses_a_cross_after_the_moment() -> None:
    data = short(
        moment_seconds=6.0, asked_seconds=2.0, moment_after_asked=True,
        deaths=[ShortDeath(side="CT", x=0, y=0, z=0, seconds=5.0)],
    ).model_dump()
    data["deaths"][0]["seconds"] = 7.0
    with pytest.raises(ValueError, match="draws an event"):
        ShortRound.model_validate(data)


# -- The T line (his decision 1, the lead's A2 and A3) ----------------------------


def test_a_site_player_is_counted_by_his_last_way_in_only() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Mid", "Squeaky", "BombsiteA")
        + path("b", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
        + path("c", "TSpawn", "Lobby", "BombsiteA", "BombsiteA", "BombsiteA")
        + path("d", "TSpawn", "Outside", "Garage", "Garage", "Garage")
        + path("e", "TSpawn", "TSpawn", "TSpawn", "TSpawn", "TSpawn")
    )
    (s,) = build([row("pistol")], ticks)
    (site,) = s.sites
    assert site.site == "A" and site.seconds == 12.0
    assert [(w.way_in.area if w.way_in else None, w.players) for w in site.ways] == [
        ("Squeaky", 2),
        (None, 1),
    ]
    assert _line(s) == (
        f"A-sitelle 12 s: 2 Squeaky, 1 {DIRECT_FI} · "
        "1 Outside → Garage, 1 ilman reittiä"
    )


def test_a_dead_players_sample_on_the_site_is_no_entry() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby") + [
        tick("a", 18.0, "BombsiteA", alive=False)
    ]
    (s,) = build([row("pistol")], ticks)
    assert s.sites == []
    assert _line(s).startswith("ei sitellä 18 s mennessä")


def test_a_death_on_the_site_reaches_it_and_is_counted() -> None:
    """The lead's A3: killed on the site is on it; A2: the dead stay in the
    line."""
    ticks = path("a", "TSpawn", "Lobby", "Squeaky", "Squeaky", "Squeaky")
    deaths = [death("a", 13.0, side="T", lineup=OWN, area="BombsiteA")]
    (s,) = build([row("pistol")], ticks, deaths=deaths)
    (site,) = s.sites
    assert (site.site, site.seconds, site.died) == ("A", 13.0, 1)
    assert _line(s) == "A-sitelle 13 s: 1 Squeaky (1 kuoli)"


def test_a_step_named_like_the_site_is_not_a_way_in() -> None:
    entry = dict(junction=True, junction_source="t", neighbours=2,
                 confidence="stated", source="t")
    callouts = {
        "Lobby": CalloutEntry(callout="lobby", **entry),
        "Rim": CalloutEntry(callout="a site", **entry),
        "BombsiteA": CalloutEntry(callout="a site", **entry),
    }
    ticks = path("a", "TSpawn", "Lobby", "Rim", "BombsiteA", "BombsiteA")
    (s,) = build([row("pistol")], ticks, callouts=callouts)
    assert s.sites[0].ways[0].way_in is None


def test_groups_name_the_died_and_count_alike_players() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
        + path("b", "TSpawn", "Lobby", "Mid", "Mid", "Mid")
        + path("c", "TSpawn", "Outside", "Outside", "Outside", "Outside")
    )
    deaths = [death("c", 10.0, side="T", lineup=OWN, area="Garage")]
    (s,) = build([row("pistol")], ticks, deaths=deaths)
    assert _line(s).endswith("2 Lobby → Mid, 1 Outside → kuoli Garage")


def test_two_sites_are_in_the_order_they_were_reached() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Ramp", "BombsiteB", "BombsiteB")
        + path("b", "TSpawn", "Lobby", "Lobby", "Hut", "BombsiteA")
    )
    (s,) = build([row("pistol")], ticks)
    assert [(x.site, x.seconds) for x in s.sites] == [("B", 15.0), ("A", 18.0)]


# -- The CT line (the lead's A1) --------------------------------------------------


def test_the_ct_line_is_the_setup_at_the_moment_and_the_rotations() -> None:
    ticks = (
        path("a", "CTSpawn", "Heaven", "Heaven", "Heaven", "Heaven", side="CT")
        + path("b", "CTSpawn", "Ramp", "Ramp", "Ramp", "Ramp", side="CT")
        + path("c", "CTSpawn", "Ramp", "Ramp", "Ramp", "Heaven", side="CT")
        + path("d", "CTSpawn", "Mid", "Mid", "Mid", "Mid", side="CT")
    )
    groups = {DEMO: {"Heaven": "A", "Ramp": "B"}}
    (s,) = build([row("pistol", side="CT")], ticks, groups=groups)
    assert _line(s) == (
        "asetelma 12 s: A 1 Heaven · B 2 Ramp · 1 Mid · kierto 1 B → A (18 s)"
    )


# -- The utility (his decision 2, the lead's A5) ----------------------------------


def test_the_line_names_own_smokes_and_fires_not_flashes_or_airbursts() -> None:
    events = (
        grenade(1, "smoke", 3.0, 30.0, "Garage")
        + grenade(2, "smoke", 4.0, 31.0, "Garage")
        + grenade(3, "flashbang", 5.0, 6.6, "Ramp")
        + grenade(4, "molotov", 5.0, 6.5, "Heaven")
        + grenade(5, "molotov", 5.0, 7.0, "Silo")  # the 2.0 s fuse: airburst
        + grenade(6, "smoke", 5.0, 30.0, "Secret", lineup=FOE, side="CT")
    )
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby")
    (s,) = build([row("pistol")], ticks, events=events)
    assert _line(s).endswith(" · savu Garage ×2 · molotov Heaven")


def test_the_picture_draws_both_teams_smokes_and_burning_fires_only() -> None:
    events = (
        grenade(1, "smoke", 3.0, 30.0, "Garage", x=1.0)
        + grenade(2, "smoke", 13.0, 40.0, "Garage", x=2.0)  # thrown after 12
        + grenade(3, "smoke", 4.0, 30.0, "Secret", lineup=FOE, side="CT", x=3.0)
        + grenade(4, "molotov", 5.0, 6.5, "Heaven", x=4.0)  # burns 6.5-13.5
        + grenade(5, "incendiary", 1.0, 2.5, "Mid", lineup=FOE, side="CT",
                  x=5.0)  # out at 9.5
        + grenade(6, "molotov", 8.0, 10.0, "Silo", x=6.0)  # airburst
    )
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby")
    (s,) = build([row("pistol")], ticks, events=events)
    assert sorted((g.grenade_type, g.side, g.x) for g in s.grenades) == [
        ("molotov", "T", 4.0),
        ("smoke", "CT", 3.0),
        ("smoke", "T", 1.0),
    ]


# -- The three lineup filters (Winston's Q1) --------------------------------------


def test_the_opponent_makes_no_route_no_site_and_no_line_utility() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby") + path(
        "z", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA", lineup=FOE
    )
    deaths = [death("y", 10.0, side="T", lineup=FOE, area="BombsiteB")]
    events = grenade(1, "smoke", 3.0, 30.0, "Garage", lineup=FOE)
    (s,) = build([row("pistol")], ticks, deaths=deaths, events=events)
    assert s.sites == []
    assert [g.players for g in s.groups] == [1]
    assert s.utility == []
    # ... but the opponent is in the picture.
    assert len(s.alive) == 2 and len(s.grenades) == 1


def test_the_opponent_is_not_in_the_ct_setup() -> None:
    ticks = path("a", "CTSpawn", "Heaven", "Heaven", "Heaven", "Heaven",
                 side="CT") + path("z", "TSpawn", "Ramp", "Ramp", "Ramp",
                                   "Ramp", lineup=FOE)
    (s,) = build([row("pistol", side="CT")], ticks,
                 groups={DEMO: {"Heaven": "A", "Ramp": "B"}})
    assert _line(s) == "asetelma 12 s: A 1 Heaven"
    assert len(s.alive) == 2


# -- Which rounds, in which order (decision 4 of 2026-10-06, his 3) ---------------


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
    assert "half" in SHORT_ROUND_TYPES and BLOCK_FI["half"] == "PUOLIOSTOT"


def test_the_round_header_dates_or_names_the_demo() -> None:
    dated = PlayedMap(map_demo_id=DEMO, indexed=True,
                      played_on=date(2026, 9, 20), opponent="<foe & co>")
    assert _round_meta(short(round_no=4, won=False), dated) == (
        "20.09.2026 · vs &lt;foe &amp; co&gt; · kierros 4 · häviö"
    )
    long_id = "ANCIENT_vs_A_VERY_LONG_OPPONENT_NAME"
    undated = PlayedMap(map_demo_id=long_id, indexed=False, played_on=None,
                        opponent=None)
    assert _round_meta(short(map_demo_id=long_id), undated).startswith(
        "demo ANCIENT_vs_…PONENT_NAME · kierros 1"
    )


# -- The caption (every variant) ---------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "caption"),
    [
        ({}, "Kuva 12 s"),
        ({"first_death_seconds": 30.0}, "Kuva 12 s"),
        ({"first_death_seconds": 13.5, "asked_seconds": 10.5,
          "moment_seconds": 9.0}, "Kuva 9 s (ensimmäinen kuolema 13,5 s)"),
        ({"first_death_seconds": 7.6, "asked_seconds": 4.6,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 7,6 s)"),
        ({"first_death_seconds": 5.0, "asked_seconds": 2.0,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 5 s)"
         " -- kuva on ensimmäisen kuoleman jälkeen"),
        # Rounded to one decimal, 6.02 would read as 6 -- a death at the
        # picture's moment with no "after" note. Two decimals keep it true.
        ({"first_death_seconds": 6.0234, "asked_seconds": 3.0234,
          "moment_seconds": 6.0, "moment_after_asked": True},
         "Kuva 6 s, ensimmäinen näytepiste (ensimmäinen kuolema 6,02 s)"),
        ({"players_sampled": 9}, "Kuva 12 s · 9/10 pelaajaa näkyvissä"),
    ],
)
def test_every_caption(fields, caption) -> None:
    assert _caption(short(**fields), RULES) == caption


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


def test_the_picture_draws_each_side_on_its_floor_at_the_fits_scale() -> None:
    """100 px scaled to 480: a position at (10, 10) is (30, 70) on the lower
    floor's fit and (70, 70) on the upper one's, times 4.8."""
    image = _drawn(short(alive=[
        ShortPosition(side="CT", x=10, y=10, z=-50),
        ShortPosition(side="T", x=10, y=10, z=50),
    ]))
    assert image.size == (480, 480)
    ct, t = image.getpixel((144, 336)), image.getpixel((336, 336))
    # Blue for CT and red for T, read off the pixels and not the constant.
    assert ct[2] > 180 and ct[0] < 120 and _near(ct, SIDE_COLOUR["CT"])
    assert t[0] > 180 and t[2] < 120 and _near(t, SIDE_COLOUR["T"])
    assert _near(image.getpixel((240, 240)), (0, 0, 0))


def test_the_picture_crosses_the_dead_and_marks_smokes_and_fires() -> None:
    image = _drawn(short(
        deaths=[ShortDeath(side="T", x=10, y=40, z=50, seconds=5.0)],
        grenades=[
            ShortGrenade(side="CT", x=-10, y=10, z=50, grenade_type="smoke",
                         seconds=3.0),
            ShortGrenade(side="T", x=30, y=10, z=50, grenade_type="molotov",
                         seconds=8.0),
        ],
    ))
    # The cross's centre, on the upper floor: (70, 40) * 4.8.
    assert _near(image.getpixel((336, 192)), SIDE_COLOUR["T"])
    # The smoke's grey fill at (50, 70) * 4.8, the fire's orange at (90, 70).
    smoke = image.getpixel((240, 336))
    assert 60 < smoke[0] < 200 and abs(smoke[0] - smoke[2]) < 30
    assert _near(image.getpixel((432, 336)), (249, 115, 22))


def test_the_floors_must_tile_every_height() -> None:
    fit = PictureFit(sx=1, sy=1, bx=0, by=0)
    with pytest.raises(ValueError, match="overlap or leave a gap"):
        MapPicture(image="g.png", floors=[
            PictureFloor(fit=fit, zmin=None, zmax=0),
            PictureFloor(fit=fit, zmin=10, zmax=None),
        ])
    with pytest.raises(ValueError, match="undrawn"):
        MapPicture(image="g.png", floors=[PictureFloor(fit=fit, zmin=0, zmax=None)])


# -- The stage, end to end (the review's a8a, a9, a11, a12) ------------------------


def _report_settings():
    return load_settings(REAL_SETTINGS, env_files=()).report


def _built(tmp_path: Path, image: bytes | None):
    archive = build_archive(tmp_path, {"Nuke_vs_a": TEAM},
                            map_names={"Nuke_vs_a": "de_nuke"})
    aggregate_run(archive)
    report = Report.model_validate_json(
        archive.report_json(TEAM).read_text(encoding="utf-8")
    )
    picture = report.maps[0].picture
    assert picture is not None
    if image is not None:
        target = archive.resolve(f"callouts/{picture.image}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(image)
    return archive, report, picture


def test_report_writes_the_short_report_beside_the_markdown(tmp_path: Path) -> None:
    image = _png()
    archive, report, picture = _built(tmp_path, image)
    assert report.short_report is not None and report.maps[0].short_rounds
    result = render_stage.run(_report_settings(), archive, TEAM)
    md, html_rel = result.outputs
    assert html_rel.name == md.name.removesuffix(".md") + ".html"
    html = archive.resolve(html_rel).read_text(encoding="utf-8")
    assert "<img src='data:image/jpeg;base64," in html
    manifest = Manifest.read(archive.resolve(result.manifest_path))
    assert manifest.outputs == [str(md), str(html_rel)]
    assert [(i.result_id, i.sha256) for i in manifest.inputs[1:]] == [
        (f"callouts/{picture.image}", hashlib.sha256(image).hexdigest())
    ]
    assert "pillow" in manifest.tool_versions
    assert f"Short report written: {html_rel}" in _render_report(result)


@pytest.mark.parametrize("image", [b"", b"\x89PNG\r\n\x1a\n-truncated", None])
def test_an_unusable_guide_image_costs_the_pictures_not_the_run(
    tmp_path: Path, image: bytes | None
) -> None:
    archive, _, picture = _built(tmp_path, image)
    result = render_stage.run(_report_settings(), archive, TEAM)
    html = archive.resolve(result.outputs[1]).read_text(encoding="utf-8")
    assert "<img" not in html and html.count(IMAGE_MISSING_FI) == 1
    manifest = Manifest.read(archive.resolve(result.manifest_path))
    assert (f"callouts/{picture.image}", "") in [
        (i.result_id, i.sha256) for i in manifest.inputs
    ]
    assert f"callouts/{picture.image}" in _render_report(result)


def test_a_taken_short_report_name_moves_the_report_on(tmp_path: Path) -> None:
    archive, _, _ = _built(tmp_path, _png())
    stamp = datetime(2026, 10, 14, 12, 0)
    first = render_stage.run(_report_settings(), archive, TEAM, now=stamp)
    archive.resolve(first.outputs[0]).unlink()  # the .html stays
    second = render_stage.run(_report_settings(), archive, TEAM, now=stamp)
    assert second.outputs[1] != first.outputs[1]
    assert second.outputs[0].name.endswith("-02.md")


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
    place = {"area": "a<b>", "flag": None, "alternates_with": None,
             "alternates_flag": None}
    data["maps"][0]["short_rounds"][0]["groups"].append(
        {"players": 1, "start": place, "end": None, "died": False}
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


def test_a_report_without_a_short_report_writes_none() -> None:
    report = Report.model_construct(short_report=None, maps=[])
    assert render_short_report(report, {}) is None


# -- The schema's own record, and the contract with the route engine --------------


def test_the_schema_entry_says_new_fields_with_a_default() -> None:
    data = json.loads(
        (Path(__file__).parent / "data" / "schema_changes.json").read_text(
            encoding="utf-8"
        )
    )
    entry = data["meaning_only"]["22.0.0"]
    assert "new fields with a default" in entry and "7.0.0" in entry
    assert data["versions"]["22.0.0"] == []


def test_the_short_reports_private_imports_are_the_named_contract() -> None:
    """The review's 21: the route engine's private parts the short report
    uses are named in one place (``aggregate.SHORT_REPORT_PARTS``)."""
    tree = ast.parse(
        (SRC / "domain" / "short_report.py").read_text(encoding="utf-8")
    )
    private = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "pappascout.domain.aggregate"
        for alias in node.names
        if alias.name.startswith("_")
    }
    assert private == set(aggregate_module.SHORT_REPORT_PARTS)


def test_a_place_is_written_by_the_long_reports_function() -> None:
    assert _place(RoutePlace(area="x<y", flag="coarse")) == "x&lt;y (karkea)"
