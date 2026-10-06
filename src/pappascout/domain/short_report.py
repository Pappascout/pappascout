"""The short report's rounds (Story 5.1, phase 1 prototype).

The product owner's short report shows, per map, side and buy type, the
three latest rounds: one line saying where the round went, and one picture
of both teams at one moment. This module picks those rounds and derives
what the line and the picture are made of. **It computes from the same
engines the long report does** -- the route's per-player junction paths
(:func:`~pappascout.domain.aggregate._round_paths`), the callout naming
(:func:`~pappascout.domain.aggregate._route_place`) and the grenade pairing
(:func:`~pappascout.domain.aggregate._grenades`) -- so a place is named the
same way in both reports. Nothing here is Finnish: the words are
``render``'s.

The picture's moment
--------------------
His rule (2026-10-06): 12 s after the freeze time ended, or 3 s before the
round's first death if that comes earlier. The positions exist only at the
sample points (``[parse].snapshot_seconds``, 6 to 45 s every 3 s), so the
moment is **the latest sample point at or before the asked moment** -- a
picture never shows a moment later than the one asked for, so it never
shows the first death's aftermath. When the asked moment is before the
first sample point (a death before 9 s), the first sample point is used
and :attr:`ShortRound.moment_after_asked` says so.

The line
--------
Per player of the scouted team, from his junction path with the spawn
stripped (:func:`~pappascout.domain.aggregate._from_first_junction`):

* **a player who stood on a bombsite** (the game's ``BombsiteA`` /
  ``BombsiteB``, :data:`~pappascout.constants.SITE_AREAS`, at a sample
  point while alive) is ``start -> via -> site``: his first junction, the
  last junction he was seen at before the site, and the site;
* **any other player** is ``start -> end``: his first junction and the last
  place he was seen alive -- or the place he died, from the deaths table;
* **a player with no junction** (never left the spawn at a sample point) is
  left out, and :attr:`ShortRound.players_without_route` counts him.

Players with the same ``(start, via, end, died)`` are one group. A site's
moment is the first sample point a player of the team stood on it.

The utility is the team's own smokes, flashes and fires thrown on the round
by its last sample point (the route's window), named by where they
detonated, in throw order. A detonation's place is always an estimate (the
nearest cell of the demo's point cloud, ``EVENTS.area_source``), and one
with no place is left out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pappascout.constants import SITE_AREAS
from pappascout.domain import sampling
from pappascout.domain.aggregate import (
    RoundKey,
    _demo_place,
    _from_first_junction,
    _grenades,
    _observed_area,
    _round_key,
    _round_paths,
    _route_place,
    _uncertain_callouts,
)
from pappascout.domain.models import MapCallouts
from pappascout.domain.report import RouteFlag

__all__ = [
    "SHORT_ROUND_TYPES",
    "SHORT_ROUNDS_PER_BLOCK",
    "PICTURE_SECONDS",
    "PICTURE_BEFORE_DEATH_SECONDS",
    "SHORT_GRENADES",
    "Dot",
    "Group",
    "SiteEntry",
    "Grenade",
    "ShortRound",
    "picture_moment",
    "short_rounds_for",
]

#: The buy types his example lists, in his order: pistol, force, eco,
#: default (``full``, :data:`~pappascout.constants.ROUND_TYPE_FI`). The half
#: buy and overtime are not in his example.
SHORT_ROUND_TYPES: tuple[str, ...] = ("pistol", "force", "eco", "full")
#: His decision 4: the three latest.
SHORT_ROUNDS_PER_BLOCK = 3
#: His decision 2: 12 s after freeze end ...
PICTURE_SECONDS = 12.0
#: ... or 3 s before the first death, if that is earlier.
PICTURE_BEFORE_DEATH_SECONDS = 3.0
#: The utility the line names (the spec: smoke, flash, molotov).
SHORT_GRENADES: tuple[str, ...] = ("smoke", "flashbang", "molotov", "incendiary")


@dataclass(frozen=True)
class Dot:
    """One living player at the picture's moment: side and position."""

    side: str
    x: float
    y: float
    z: float
    scouted: bool


@dataclass(frozen=True)
class Group:
    """Players who took the same way (see the module's docstring)."""

    players: int
    start: tuple[str | None, RouteFlag | None] | None
    via: tuple[str | None, RouteFlag | None] | None
    end: tuple[str | None, RouteFlag | None] | None
    site: str | None
    died: bool


@dataclass(frozen=True)
class SiteEntry:
    """A bombsite the team stood on: which, when first, how many players."""

    site: str
    seconds: float
    players: int


@dataclass(frozen=True)
class Grenade:
    """One grenade type landing at one place, and how many."""

    grenade_type: str
    place: tuple[str | None, RouteFlag | None]
    estimated: bool
    count: int


@dataclass(frozen=True)
class ShortRound:
    """One round of a block, as the short report shows it."""

    map_demo_id: str
    round_no: int
    won: bool | None
    groups: tuple[Group, ...]
    players_without_route: int
    sites: tuple[SiteEntry, ...]
    grenades: tuple[Grenade, ...]
    last_sample_seconds: float | None
    first_death_seconds: float | None
    asked_seconds: float
    moment_seconds: float | None
    moment_after_asked: bool
    dots: tuple[Dot, ...]


def picture_moment(
    moments: Sequence[float], first_death: float | None
) -> tuple[float, float | None, bool]:
    """The asked moment, the sample point used, and whether it is later.

    >>> picture_moment([6.0, 9.0, 12.0, 15.0], None)
    (12.0, 12.0, False)
    >>> picture_moment([6.0, 9.0, 12.0, 15.0], 13.5)
    (10.5, 9.0, False)
    >>> picture_moment([6.0, 9.0, 12.0], 7.0)
    (4.0, 6.0, True)
    >>> picture_moment([], 7.0)
    (4.0, None, False)
    """
    asked = PICTURE_SECONDS
    if first_death is not None:
        asked = min(asked, first_death - PICTURE_BEFORE_DEATH_SECONDS)
    before = [m for m in moments if m <= asked]
    if before:
        return asked, max(before), False
    if moments:
        return asked, min(moments), True
    return asked, None, False


def _by_round(rows: Iterable[Mapping[str, Any]]) -> dict[RoundKey, list]:
    grouped: dict[RoundKey, list] = {}
    for row in rows:
        key = _round_key(row)
        if key is not None:
            grouped.setdefault(key, []).append(row)
    return grouped


def short_rounds_for(
    rows: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    deaths: Sequence[Mapping[str, Any]],
    lineup_keys: Iterable[str],
    demo_order: Mapping[str, int],
    callouts: MapCallouts | None,
) -> dict[tuple[str, str], list[ShortRound]]:
    """One map's blocks: ``(side, round_type)`` -> the latest rounds.

    Args:
        rows: The map's ``CLASSIFIED`` rows (the scouted team's).
        ticks: The map's sample points of **both** teams -- the picture
            shows both; the route reads the team's own.
        events: The map's grenade events of both teams.
        deaths: The map's deaths of both teams -- the picture's moment is
            the round's first death, whoever died.
        lineup_keys: The scouted team's lineup ids.
        demo_order: ``map_demo_id`` -> place, newest first (the long
            report's own order, :func:`~pappascout.domain.aggregate
            .played_maps_for`).
        callouts: The map's callout table.
    """
    own = set(lineup_keys)
    own_ticks = [t for t in ticks if t["lineup_key"] in own]
    own_events = [e for e in events if e["lineup_key"] in own]
    ticks_by_round = _by_round(ticks)
    first_death: dict[RoundKey, float] = {}
    for row in deaths:
        key = _round_key(row)
        if key is None or row["t_s"] is None or row["t_s"] < 0:
            continue
        first_death[key] = min(first_death.get(key, row["t_s"]), row["t_s"])

    blocks: dict[tuple[str, str], list[ShortRound]] = {}
    for side in ("T", "CT"):
        for round_type in SHORT_ROUND_TYPES:
            chosen = sorted(
                (
                    r
                    for r in rows
                    if r["side"] == side and r["round_type"] == round_type
                ),
                # Newest match first; inside a match the latest round first.
                key=lambda r: _demo_place(demo_order, r["map_demo_id"])
                + (-int(r["round_no"]),),
            )[:SHORT_ROUNDS_PER_BLOCK]
            if not chosen:
                continue
            outcome, paths = _round_paths(
                chosen, own_ticks, deaths, lineup_keys, callouts
            )
            blocks[(side, round_type)] = [
                _short_round(
                    key,
                    outcome[key],
                    paths[key][0],
                    ticks_by_round.get(key, []),
                    own,
                    own_events,
                    first_death.get(key),
                    callouts,
                )
                for key in outcome
            ]
    return blocks


def _short_round(
    key: RoundKey,
    won: bool | None,
    paths: Mapping[str, list],
    round_ticks: Sequence[Mapping[str, Any]],
    own: set[str],
    own_events: Sequence[Mapping[str, Any]],
    first_death: float | None,
    callouts: MapCallouts | None,
) -> ShortRound:
    uncertain = _uncertain_callouts(callouts)
    spawns = frozenset(
        _route_place(area, callouts, uncertain).label
        for area in sampling.SPAWN_AREAS
    )
    site_of = {area: site for site, area in SITE_AREAS.items()}
    site_label = {
        site: _route_place(area, callouts, uncertain).label
        for site, area in SITE_AREAS.items()
    }
    time_ticks = [
        t for t in round_ticks if t["sample_kind"] == sampling.TIME_SAMPLE
    ]

    # Each own player's first moment on a bombsite, alive.
    entry: dict[str, tuple[float, str]] = {}
    for t in sorted(time_ticks, key=lambda t: t["sample_t_s"]):
        site = site_of.get(t["area"])
        if (
            site is not None
            and t["lineup_key"] in own
            and t["is_alive"]
            and t["player_id"] not in entry
        ):
            entry[str(t["player_id"])] = (float(t["sample_t_s"]), site)

    groups: Counter[tuple] = Counter()
    without = 0
    for player, tokens in paths.items():
        seen = _from_first_junction(
            [tok for tok in tokens if tok.fate == "seen"], spawns
        )
        died = bool(tokens) and tokens[-1].fate == "died"
        if player in entry:
            moment, site = entry[player]
            before = [tok for tok in seen if tok.seconds < moment]
            start = (before[0].label, before[0].flag) if before else None
            via = (before[-1].label, before[-1].flag) if before else None
            # A step named like the site itself, or like the start, says
            # nothing more: a non-site area his callout also calls the site.
            site_name = site_label[site]
            if start is not None and start[0] == site_name:
                start = None
            if via == start or (via is not None and via[0] == site_name):
                via = None
            groups[(start, via, None, site, False)] += 1
        elif seen or died:
            start = (seen[0].label, seen[0].flag) if seen else None
            last = tokens[-1] if died else seen[-1]
            end = (last.label, last.flag)
            if end == start and not died:
                end = None
            groups[(start, None, end, None, died)] += 1
        else:
            without += 1

    sites: dict[str, list[float]] = {}
    for moment, site in entry.values():
        sites.setdefault(site, []).append(moment)

    moments = sorted({float(t["sample_t_s"]) for t in time_ticks})
    grenades: dict[tuple, int] = {}
    for grenade in sorted(
        _grenades(own_events, [key]),
        key=lambda g: (g["t_s"] is None, g["t_s"] or 0.0),
    ):
        # The route's window: thrown by the round's last sample point. A
        # grenade with no moment or no place says nothing the line can name.
        if (
            grenade["grenade_type"] not in SHORT_GRENADES
            or grenade["t_s"] is None
            or not moments
            or grenade["t_s"] > moments[-1]
            or grenade["detonate_area"] is None
        ):
            continue
        # Named as the statistics name a detonation (:func:`named_rows`):
        # by its own position, and never by a height band.
        place = _route_place(
            _observed_area(grenade["detonate_area"]),
            callouts,
            uncertain,
            grenade["detonate_position"],
            stands=False,
        )
        g_key = (
            grenade["grenade_type"],
            (place.label, place.flag),
            grenade["area_source"] not in (None, "observed"),
        )
        grenades[g_key] = grenades.get(g_key, 0) + 1

    asked, moment, after = picture_moment(moments, first_death)
    dots = tuple(
        Dot(
            side=str(t["side"]),
            x=float(t["x"]),
            y=float(t["y"]),
            z=float(t["z"]),
            scouted=t["lineup_key"] in own,
        )
        for t in time_ticks
        if moment is not None
        and float(t["sample_t_s"]) == moment
        and t["is_alive"]
        and t["x"] is not None
    )
    return ShortRound(
        map_demo_id=key[0],
        round_no=key[1],
        won=won,
        groups=tuple(
            Group(n, start, via, end, site, died)
            for (start, via, end, site, died), n in sorted(
                groups.items(), key=lambda item: (-item[1], str(item[0]))
            )
        ),
        players_without_route=without,
        sites=tuple(
            SiteEntry(site, min(times), len(times))
            for site, times in sorted(sites.items(), key=lambda s: min(s[1]))
        ),
        grenades=tuple(
            Grenade(gtype, place, estimated, count)
            for (gtype, place, estimated), count in grenades.items()
        ),
        last_sample_seconds=moments[-1] if moments else None,
        first_death_seconds=first_death,
        asked_seconds=asked,
        moment_seconds=moment,
        moment_after_asked=after,
        dots=dots,
    )
