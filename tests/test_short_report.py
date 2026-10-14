"""Tests for the short report (Story 5.1): the rounds, the line, the picture.

Every table is built by hand here: the rules are the product owner's
decisions of 2026-10-06 and 2026-10-14 (``tiivis-raportti-pyynto-2026-10-06
.md`` in the BMAD output), and each test states which one it holds.
"""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image

from pappascout.domain.models import GuideFit
from pappascout.domain.report import (
    MapPicture,
    MapReport,
    PictureFloor,
    PlayedMap,
    ShortRound,
)
from pappascout.domain.short_report import (
    SHORT_ROUND_TYPES,
    picture_moment,
    short_rounds_for,
)
from pappascout.render.short import BLOCK_FI, DIRECT_FI, _line, _map_section

DEMO = "demo-1"
OWN = "own"
FOE = "foe"
GRID = [6.0, 9.0, 12.0, 15.0, 18.0]


def tick(
    player: str,
    seconds: float,
    area: str,
    *,
    lineup: str = OWN,
    side: str = "T",
    round_no: int = 1,
    x: float = 0.0,
    alive: bool = True,
) -> dict[str, Any]:
    return {
        "map_demo_id": DEMO,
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
    victim: str, seconds: float, *, x: float, side: str = "CT", lineup: str = FOE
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
        "victim_area": "Mid",
        "attacker_lineup_key": OWN,
    }


def row(round_type: str, round_no: int = 1, side: str = "T") -> dict[str, Any]:
    return {
        "map_demo_id": DEMO,
        "round_no": round_no,
        "side": side,
        "round_type": round_type,
        "won": True,
    }


def build(rows, ticks, deaths=(), events=()) -> list[ShortRound]:
    return short_rounds_for(rows, ticks, list(events), list(deaths), [OWN], {DEMO: 0}, None)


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


def test_the_first_death_of_either_team_moves_the_moment() -> None:
    shorts = build(
        [row("pistol")],
        path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby"),
        deaths=[death("b", 13.0, x=5.0)],
    )
    (short,) = shorts
    assert short.first_death_seconds == 13.0
    assert short.moment_seconds == 9.0


# -- Deaths as crosses, at the event's own position (his answer 6) ---------------


def test_a_cross_is_at_the_death_events_own_position() -> None:
    """The victim's sample says x=100 at 6 s; the kill says x=-40 at 5 s.
    The cross is the kill's, because a player can move between samples."""
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby") + [
        tick("b", 6.0, "Mid", lineup=FOE, side="CT", x=100.0, alive=False)
    ]
    (short,) = build([row("pistol")], ticks, deaths=[death("b", 5.0, x=-40.0)])
    assert short.moment_seconds == 6.0 and short.moment_after_asked
    assert [(d.side, d.x, d.y, d.seconds) for d in short.deaths] == [
        ("CT", -40.0, 7.0, 5.0)
    ]


def test_a_death_after_the_moment_is_not_drawn() -> None:
    ticks = path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby")
    (short,) = build(
        [row("pistol")],
        ticks,
        deaths=[death("b", 5.0, x=1.0), death("c", 6.5, x=2.0)],
    )
    assert short.moment_seconds == 6.0
    assert [d.seconds for d in short.deaths] == [5.0]


def test_the_model_refuses_a_cross_after_the_moment() -> None:
    (short,) = build(
        [row("pistol")],
        path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby"),
        deaths=[death("b", 5.0, x=1.0)],
    )
    data = short.model_dump()
    data["deaths"][0]["seconds"] = 7.0
    with pytest.raises(ValueError, match="draws an event"):
        ShortRound.model_validate(data)


# -- The line: the way in only (his decision 1 of 2026-10-14) ---------------------


def test_a_site_player_is_counted_by_his_way_in_only() -> None:
    ticks = (
        path("a", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
        + path("b", "TSpawn", "Lobby", "Squeaky", "BombsiteA", "BombsiteA")
        + path("c", "TSpawn", "Lobby", "BombsiteA", "BombsiteA", "BombsiteA")
        + path("d", "TSpawn", "Outside", "Garage", "Garage", "Garage")
    )
    (short,) = build([row("pistol")], ticks)
    ((site),) = short.sites
    assert site.site == "A" and site.seconds == 12.0
    assert [(w.way_in.area if w.way_in else None, w.players) for w in site.ways] == [
        ("Squeaky", 2),
        (None, 1),
    ]
    line = _line(short)
    assert line.startswith(f"A-sitelle 12 s: 2 Squeaky, 1 {DIRECT_FI} · ")
    # The start is dropped for site players, kept for the others.
    assert "Lobby" not in line
    assert "1 Outside → Garage" in line


# -- The half buy is a block of its own (his decision 3 of 2026-10-14) ------------


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (100, 100), (30, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_the_half_buy_has_its_own_block_with_its_three_latest() -> None:
    rows = [row("half", n) for n in (3, 5, 7, 9)] + [row("force", 11)]
    ticks = [
        t
        for n in (3, 5, 7, 9, 11)
        for t in path("a", "TSpawn", "Lobby", "Lobby", "Lobby", "Lobby", round_no=n)
    ]
    shorts = build(rows, ticks)
    half = [s.round_no for s in shorts if s.round_type == "half"]
    assert "half" in SHORT_ROUND_TYPES
    assert half == [9, 7, 5]

    picture = MapPicture(
        image="guide.png",
        floors=[
            PictureFloor(
                fit=GuideFit(sx=0.1, sy=0.1, bx=50.0, by=50.0), zmin=None, zmax=None
            )
        ],
    )
    map_report = MapReport.model_construct(
        map_name="de_test",
        played_maps=[
            PlayedMap(map_demo_id=DEMO, indexed=False, played_on=None, opponent=None)
        ],
        short_rounds=shorts,
        picture=picture,
    )
    html = "\n".join(_map_section(map_report, {"guide.png": _png()}))
    heading = f"<h4>{BLOCK_FI['half']}</h4>"
    assert heading == "<h4>PUOLIOSTOT</h4>"
    block = html.split(heading)[1].split("<h4>")[0]
    assert block.count("class='round'") == 3
    assert block.count("<img src='data:image/jpeg;base64,") == 3
