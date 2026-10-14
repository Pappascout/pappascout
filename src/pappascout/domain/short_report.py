"""The short report's rounds (Story 5.1).

The product owner's short report shows, per map, side and buy type, the
three latest rounds: one line saying where the round went, and one picture
of both teams at one moment. This module picks those rounds and derives the
line's parts and the picture's marks, and ``aggregate`` writes them into
``report.json`` (:attr:`~pappascout.domain.report.MapReport.short_rounds`,
with the rules in :attr:`~pappascout.domain.report.Report.short_report`), so
``render`` only formats them. **It computes with the long report's own
engines** -- named once, as a contract, in
:data:`~pappascout.domain.aggregate.SHORT_REPORT_PARTS` -- so a place is
named the same way in both reports. Nothing here is Finnish: the words are
``render``'s.

Both teams' tables, and three lineup filters
--------------------------------------------
:func:`with_short_rounds` is the report's **second builder**, and unlike
:func:`~pappascout.domain.aggregate.build_report` it reads both teams'
tables, because the picture draws both. The rule: the opponent's positions,
deaths and grenades go **into the picture only**; every part of the line
reads the scouted team alone, through three lineup filters -- the route's
sample points (``own_ticks``), the site entries and the CT setup (a tick's
or a death's lineup), and the line's grenades. ``tests/test_short_report.py``
holds each one.

The picture's moment
--------------------
His rule (2026-10-06): 12 s after the freeze time ended, or 3 s before the
round's first death -- of either team -- if that comes earlier. Positions
exist only at the sample points, so the picture is at **the latest sample
point at or before the asked moment**, never a later one. When the asked
moment is before the first sample point, the first sample point is used and
:attr:`~pappascout.domain.report.ShortRound.moment_after_asked` says so.

What the picture draws (his answers of 2026-10-14):

* every player **alive** at the sample point, at the sample's position;
* every death **at or before** the moment, at the kill's own position (the
  victim's, from the deaths table) -- never a sample's, because a player can
  move for up to 3 s between two samples;
* every smoke and fire of **either** team at the moment, at the position its
  trajectory ended (``EVENTS``' detonation row). **A smoke's detonation row
  is not its burst**: it is the trajectory's last point, and a smoke's
  projectile lasts until the smoke is gone -- over the archive's 1 778
  smokes the row comes a median 24.5 s after the throw (10th to 90th
  percentile 23.0 to 29.1 s), where a flash's comes 1.6 s after it. So a
  smoke is drawn from its **throw** to that end; it may still have been in
  the air at the moment, and the legend says so. A fire is drawn from its
  **landing** for its nominal burn (:data:`FIRE_BURN_SECONDS`) -- unless it
  burst in the air (:data:`FIRE_AIRBURST_SECONDS`), when it never burned and
  is in neither the picture nor the line.

The line
--------
**T side** (his decision 1 of 2026-10-14, and the lead's A2-A3). A player
**reached a site** when he was sampled alive on the game's ``BombsiteA`` /
``BombsiteB`` (:data:`~pappascout.constants.SITE_AREAS`), or was killed on
it (the kill's victim area), by the round's last sample point; the site's
moment is the first of those. He is counted under the site by **his way in
only**: the last junction he was seen at before that moment. His first
junction is not a way in, so a player seen at no junction after it is
*suoraan* (``way_in`` ``None``); a step named like the site itself is not a
way in. The site says how many of its players died by the last sample
point. **Any other player** is ``start -> end``: his first junction (the
spawn stripped, :func:`~pappascout.domain.aggregate._from_first_junction`)
and the last place he was seen alive, or where he died.

**CT side** (the lead's A1 of 2026-10-14). Where each player **stands at
the picture's moment**, by his callout, grouped by the site group its game
area belongs to in that demo (:func:`~pappascout.domain.aggregate
.demo_site_groups`; a place in neither group stands apart), then the
**rotations**: players in one site's group at the moment who are seen in
the other's later, by the last sample point. The CT walk out of the spawn
is not the line: measured on the four teams, 152 of 230 CT players counted
under a site had left it by the end, and 140 of them would read *suoraan*.

**Both sides**: the team's own smokes and fires (his decision 2: smokes
and molotovs, flashes dropped) thrown by the last sample point, named by
where they detonated, in throw order. A detonation's place is always an
estimate (``EVENTS.area_source``), and one with no place is left out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from math import isfinite
from typing import Any

from pappascout.constants import SITE_AREAS
from pappascout.domain import sampling
from pappascout.domain.aggregate import (
    RoundKey,
    _demo_place,
    _from_first_junction,
    _grenades,
    _observed_area,
    _place_order,
    _position,
    _round_key,
    _round_paths,
    _route_place,
    _spawn_labels,
    _token_place,
    _uncertain_callouts,
    demo_order_of,
)
from pappascout.domain.models import MapCallouts
from pappascout.domain.report import (
    MapPicture,
    PictureFit,
    PictureFloor,
    Report,
    RoutePlace,
    ShortDeath,
    ShortGrenade,
    ShortGroup,
    ShortPosition,
    ShortReportRules,
    ShortRotation,
    ShortRound,
    ShortSite,
    ShortSpot,
    ShortUtility,
    ShortWay,
)

__all__ = [
    "SHORT_ROUND_TYPES",
    "SHORT_ROUNDS_PER_BLOCK",
    "PICTURE_SECONDS",
    "PICTURE_BEFORE_DEATH_SECONDS",
    "SHORT_GRENADES",
    "FIRE_BURN_SECONDS",
    "FIRE_AIRBURST_SECONDS",
    "picture_moment",
    "map_picture",
    "short_rounds_for",
    "with_short_rounds",
]

#: The buy types his example lists, in the long report's block order:
#: pistol, force, eco, the half buy (his decision 3, 2026-10-14: a block of
#: its own) and the default (``full``,
#: :data:`~pappascout.constants.ROUND_TYPE_FI`). Overtime is not in it.
SHORT_ROUND_TYPES: tuple[str, ...] = ("pistol", "force", "eco", "half", "full")
#: His decision 4 of 2026-10-06: the three latest.
SHORT_ROUNDS_PER_BLOCK = 3
#: His decision 2 of 2026-10-06: 12 s after freeze end ...
PICTURE_SECONDS = 12.0
#: ... or 3 s before the first death, if that is earlier.
PICTURE_BEFORE_DEATH_SECONDS = 3.0
#: The utility the line names and the picture draws: smokes and fires (his
#: decision 2 of 2026-10-14). ``molotov`` and ``incendiary`` are the two
#: sides' fire.
SHORT_GRENADES: tuple[str, ...] = ("smoke", "molotov", "incendiary")
_FIRES = frozenset({"molotov", "incendiary"})
#: A fire's nominal burn in seconds: the figure
#: :func:`~pappascout.domain.aggregate._detonations` states (*"a molotov
#: burns for seven seconds"*). Nominal, because the archive records no
#: fire's end.
FIRE_BURN_SECONDS = 7.0
#: A fire whose detonation row comes this long after its throw or later
#: **burst in the air at its fuse** and never burned. Measured 2026-10-14 on
#: the archive's 1 459 fires: the throw-to-detonation time is continuous up
#: to 1.984 s and then **296 sit at exactly 2.000 s** (one more at 2.469 s)
#: -- the fuse, on the 64-tick clock (2.000 = 128/64). The cut is just below
#: the fuse, so the 26 fires that landed between 1.95 and 1.99 s still burn
#: (a cut at 1.95 s would take them too): 297 airbursts, not 323.
FIRE_AIRBURST_SECONDS = 1.99


def picture_moment(
    moments: Sequence[float], first_death: float | None
) -> tuple[float, float | None, bool]:
    """The asked moment, the sample point used, and whether it is later
    than the asked one (``tests/test_short_report.py`` holds every case)."""
    asked = PICTURE_SECONDS
    if first_death is not None:
        asked = min(asked, first_death - PICTURE_BEFORE_DEATH_SECONDS)
    before = [m for m in moments if m <= asked]
    if before:
        return asked, max(before), False
    if moments:
        return asked, min(moments), True
    return asked, None, False


def map_picture(callouts: MapCallouts | None) -> MapPicture | None:
    """The guide image a map's splits are drawn on, one floor per distinct
    fit and height range (Nuke draws its lower floor apart), lowest first;
    ``None`` for a map with no split."""
    image: str | None = None
    floors: dict[tuple, PictureFloor] = {}
    for entry in (callouts or {}).values():
        split = entry.split
        if split is None:
            continue
        image = image or split.image
        if split.image != image:
            continue
        floors.setdefault(
            (split.fit.model_dump_json(), split.zmin, split.zmax),
            PictureFloor(
                fit=PictureFit(**split.fit.model_dump()),
                zmin=split.zmin,
                zmax=split.zmax,
            ),
        )
    if image is None:
        return None
    return MapPicture(
        image=image,
        floors=sorted(floors.values(), key=lambda floor: floor.floor_band),
    )


def _finite(*values: Any) -> bool:
    return all(v is not None and isfinite(v) for v in values)


def _place(token: Any) -> RoutePlace:
    area, flag, other, other_flag = _token_place(token)
    return RoutePlace(
        area=area, flag=flag, alternates_with=other, alternates_flag=other_flag
    )


def _order(place: RoutePlace | None) -> tuple:
    """The long report's place order (:func:`~pappascout.domain.aggregate
    ._place_order`); no place (*suoraan*) after every named one."""
    if place is None:
        return (1,)
    return (
        0,
        _place_order(
            (place.area, place.flag, place.alternates_with, place.alternates_flag)
        ),
    )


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
    site_groups: Mapping[str, Mapping[str, str] | None] | None = None,
) -> list[ShortRound]:
    """One map's short rounds: per side (T, CT) and per
    :data:`SHORT_ROUND_TYPES` type, the :data:`SHORT_ROUNDS_PER_BLOCK`
    latest, newest first.

    Args:
        rows: The map's ``CLASSIFIED`` rows (the scouted team's).
        ticks: The map's sample points of **both** teams.
        events: The map's grenade events of **both** teams.
        deaths: The map's deaths of **both** teams.
        lineup_keys: The scouted team's lineup ids. Read once into a tuple,
            so a generator is not consumed by the first of its readers.
        demo_order: ``map_demo_id`` -> place, newest first
            (:func:`~pappascout.domain.aggregate.demo_order_of`). A demo it
            does not place sorts after, by its id. Inside a demo the later
            round comes first.
        callouts: The map's callout table.
        site_groups: ``map_demo_id`` -> that demo's site groups, for the CT
            setup; a demo missing or ``None`` has none, and its places stand
            apart.
    """
    own = tuple(lineup_keys)
    own_set = set(own)
    own_ticks = [t for t in ticks if t["lineup_key"] in own_set]
    ticks_by_round = _by_round(ticks)
    deaths_by_round = _by_round(deaths)

    shorts: list[ShortRound] = []
    for side in ("T", "CT"):
        for round_type in SHORT_ROUND_TYPES:
            chosen = sorted(
                (
                    r
                    for r in rows
                    if r["side"] == side and r["round_type"] == round_type
                ),
                key=lambda r: _demo_place(demo_order, r["map_demo_id"])
                + (-int(r["round_no"]),),
            )[:SHORT_ROUNDS_PER_BLOCK]
            if not chosen:
                continue
            outcome, paths = _round_paths(chosen, own_ticks, deaths, own, callouts)
            shorts.extend(
                _short_round(
                    key,
                    side,
                    round_type,
                    outcome[key],
                    paths[key][0],
                    ticks_by_round.get(key, []),
                    deaths_by_round.get(key, []),
                    events,
                    own_set,
                    callouts,
                    (site_groups or {}).get(key[0]) or {},
                )
                for key in outcome
            )
    return shorts


def _short_round(
    key: RoundKey,
    side: str,
    round_type: str,
    won: bool | None,
    paths: Mapping[str, list],
    round_ticks: Sequence[Mapping[str, Any]],
    round_deaths: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    own: set[str],
    callouts: MapCallouts | None,
    groups_of: Mapping[str, str],
) -> ShortRound:
    uncertain = _uncertain_callouts(callouts)
    time_ticks = [
        t for t in round_ticks if t["sample_kind"] == sampling.TIME_SAMPLE
    ]
    moments = sorted({float(t["sample_t_s"]) for t in time_ticks})
    last = moments[-1] if moments else None
    first_death = min(
        (
            float(d["t_s"])
            for d in round_deaths
            if d["t_s"] is not None and d["t_s"] >= 0
        ),
        default=None,
    )
    asked, moment, after = picture_moment(moments, first_death)

    sites: list[ShortSite] = []
    groups: list[ShortGroup] = []
    without = 0
    setup: list[ShortSpot] = []
    rotations: list[ShortRotation] = []
    if side == "T":
        sites, groups, without = _t_line(
            paths, time_ticks, round_deaths, own, last, callouts, uncertain
        )
    elif moment is not None:
        setup, rotations = _ct_line(
            time_ticks, own, moment, callouts, uncertain, groups_of
        )

    utility: dict[tuple[str, RoutePlace], int] = {}
    burning: list[ShortGrenade] = []
    for grenade in sorted(
        _grenades(events, [key]),
        key=lambda g: (g["t_s"] is None, g["t_s"] or 0.0),
    ):
        gtype = grenade["grenade_type"]
        thrown, ended = grenade["t_s"], grenade["detonate_t_s"]
        if gtype not in SHORT_GRENADES or thrown is None or ended is None:
            continue
        if gtype in _FIRES and ended - thrown >= FIRE_AIRBURST_SECONDS:
            continue
        # The line: the scouted team's own (the third lineup filter),
        # thrown by the last sample point, with a place -- named as the
        # statistics name a detonation: by its own position, never by a
        # height band.
        if (
            grenade["lineup_key"] in own
            and last is not None
            and thrown <= last
            and grenade["detonate_area"] is not None
        ):
            place = _route_place(
                _observed_area(grenade["detonate_area"]),
                callouts,
                uncertain,
                grenade["detonate_position"],
                stands=False,
            )
            u_key = (gtype, RoutePlace(area=place.label, flag=place.flag))
            utility[u_key] = utility.get(u_key, 0) + 1
        # The picture: either team's, at the moment.
        since, until = (
            (thrown, ended) if gtype == "smoke" else (ended, ended + FIRE_BURN_SECONDS)
        )
        position = grenade["detonate_position"]
        if (
            moment is not None
            and 0 <= since <= moment < until
            and grenade["side"] in ("T", "CT")
            and position is not None
            and _finite(*position)
        ):
            burning.append(
                ShortGrenade(
                    side=grenade["side"],
                    x=position[0],
                    y=position[1],
                    z=position[2],
                    grenade_type=gtype,
                    seconds=since,
                )
            )

    at_moment = [
        t
        for t in time_ticks
        if moment is not None and float(t["sample_t_s"]) == moment
    ]
    return ShortRound(
        map_demo_id=key[0],
        round_no=key[1],
        side=side,
        round_type=round_type,
        won=won,
        sites=sites,
        groups=groups,
        players_without_route=without,
        setup=setup,
        rotations=rotations,
        last_sample_seconds=last,
        utility=[
            ShortUtility(grenade_type=gtype, place=place, count=n)
            for (gtype, place), n in utility.items()
        ],
        first_death_seconds=first_death,
        asked_seconds=asked,
        moment_seconds=moment,
        moment_after_asked=after,
        players_sampled=len({str(t["player_id"]) for t in at_moment}),
        players_in_round=len({str(t["player_id"]) for t in time_ticks}),
        alive=[
            ShortPosition(side=t["side"], x=t["x"], y=t["y"], z=t["z"])
            for t in at_moment
            if t["is_alive"] and _finite(t["x"], t["y"], t["z"])
        ],
        deaths=[
            ShortDeath(
                side=d["victim_side"],
                x=d["victim_x"],
                y=d["victim_y"],
                z=d["victim_z"],
                seconds=float(d["t_s"]),
            )
            for d in round_deaths
            if moment is not None
            and d["t_s"] is not None
            and 0 <= d["t_s"] <= moment
            and d["victim_side"] in ("T", "CT")
            and _finite(d["victim_x"], d["victim_y"], d["victim_z"])
        ],
        grenades=burning,
    )


def _t_line(
    paths: Mapping[str, list],
    time_ticks: Sequence[Mapping[str, Any]],
    round_deaths: Sequence[Mapping[str, Any]],
    own: set[str],
    last: float | None,
    callouts: MapCallouts | None,
    uncertain: frozenset[str],
) -> tuple[list[ShortSite], list[ShortGroup], int]:
    """The T line's sites and groups (the module's docstring)."""
    spawns = _spawn_labels(callouts, uncertain)
    site_of = {area: site for site, area in SITE_AREAS.items()}
    site_label = {
        site: _route_place(area, callouts, uncertain).label
        for site, area in SITE_AREAS.items()
    }
    # Each own player's first moment on a site: sampled alive on it, or
    # killed on it, by the last sample point (the second lineup filter).
    entry: dict[str, tuple[float, str]] = {}
    for t in time_ticks:
        site = site_of.get(t["area"])
        if site is not None and t["lineup_key"] in own and t["is_alive"]:
            seconds = float(t["sample_t_s"])
            player = str(t["player_id"])
            if player not in entry or seconds < entry[player][0]:
                entry[player] = (seconds, site)
    for d in round_deaths:
        site = site_of.get(_observed_area(d["victim_area"]))
        if (
            site is not None
            and d["victim_lineup_key"] in own
            and d["t_s"] is not None
            and last is not None
            and 0 <= d["t_s"] <= last
        ):
            player = str(d["victim_id"])
            if player not in entry or d["t_s"] < entry[player][0]:
                entry[player] = (float(d["t_s"]), site)

    ways: dict[str, Counter[RoutePlace | None]] = {}
    died: Counter[str] = Counter()
    first: dict[str, float] = {}
    killed_on_site = {
        str(d["victim_id"]) for d in round_deaths if d["victim_lineup_key"] in own
    }
    # The site players are the entries themselves -- so the lineup filter
    # above is what keeps the opponent out of them, and a player killed on
    # the site with no route still counts (*suoraan*).
    for player, (moment, site) in entry.items():
        tokens = paths.get(player, [])
        seen = _from_first_junction(
            [tok for tok in tokens if tok.fate == "seen"], spawns
        )
        before = [
            tok
            for tok in seen
            if tok.seconds < moment and tok.label != site_label[site]
        ]
        # His decision 1: the way in only. The first junction is where he
        # started, not a way in, so it alone leaves him *suoraan*.
        way_in = _place(before[-1]) if len(before) >= 2 else None
        ways.setdefault(site, Counter())[way_in] += 1
        died[site] += (
            tokens[-1].fate == "died" if tokens else player in killed_on_site
        )
        first[site] = min(first.get(site, moment), moment)

    groups: Counter[tuple[RoutePlace | None, RoutePlace | None, bool]] = Counter()
    without = 0
    for player, tokens in paths.items():
        if player in entry:
            continue
        seen = _from_first_junction(
            [tok for tok in tokens if tok.fate == "seen"], spawns
        )
        dead = bool(tokens) and tokens[-1].fate == "died"
        if seen or dead:
            start = _place(seen[0]) if seen else None
            end = _place(tokens[-1] if dead else seen[-1])
            if end == start and not dead:
                end = None
            groups[(start, end, dead)] += 1
        else:
            without += 1

    sites = [
        ShortSite(
            site=site,
            seconds=first[site],
            ways=[
                ShortWay(way_in=way_in, players=n)
                for way_in, n in sorted(
                    ways[site].items(), key=lambda item: (-item[1], _order(item[0]))
                )
            ],
            died=died[site],
        )
        for site in sorted(first, key=lambda s: (first[s], s))
    ]
    return (
        sites,
        [
            ShortGroup(players=n, start=start, end=end, died=dead)
            for (start, end, dead), n in sorted(
                groups.items(),
                key=lambda item: (
                    -item[1],
                    _order(item[0][0]),
                    _order(item[0][1]),
                    item[0][2],
                ),
            )
        ],
        without,
    )


def _ct_line(
    time_ticks: Sequence[Mapping[str, Any]],
    own: set[str],
    moment: float,
    callouts: MapCallouts | None,
    uncertain: frozenset[str],
    groups_of: Mapping[str, str],
) -> tuple[list[ShortSpot], list[ShortRotation]]:
    """The CT setup at the picture's moment and the rotations after it."""
    own_alive = [t for t in time_ticks if t["lineup_key"] in own and t["is_alive"]]
    spots: Counter[tuple[str | None, RoutePlace]] = Counter()
    start: dict[str, str] = {}
    for t in own_alive:
        if float(t["sample_t_s"]) != moment:
            continue
        area = _observed_area(t["area"])
        site = groups_of.get(area) if area is not None else None
        place = _route_place(area, callouts, uncertain, _position(t, "area"))
        spots[(site, RoutePlace(area=place.label, flag=place.flag))] += 1
        if site is not None:
            start[str(t["player_id"])] = site

    moved: dict[tuple[str, str], list[float]] = {}
    gone: set[str] = set()
    for t in sorted(own_alive, key=lambda t: float(t["sample_t_s"])):
        player = str(t["player_id"])
        if float(t["sample_t_s"]) <= moment or player not in start or player in gone:
            continue
        area = _observed_area(t["area"])
        site = groups_of.get(area) if area is not None else None
        if site is not None and site != start[player]:
            gone.add(player)
            moved.setdefault((start[player], site), []).append(
                float(t["sample_t_s"])
            )

    site_rank = {"A": 0, "B": 1, None: 2}
    return (
        [
            ShortSpot(site=site, place=place, players=n)
            for (site, place), n in sorted(
                spots.items(),
                key=lambda item: (site_rank[item[0][0]], -item[1], _order(item[0][1])),
            )
        ],
        [
            ShortRotation(
                from_site=a, to_site=b, players=len(times), seconds=min(times)
            )
            for (a, b), times in sorted(moved.items())
        ],
    )


def _rules(ticks: Sequence[Mapping[str, Any]]) -> ShortReportRules:
    grid = sorted(
        {
            float(t["sample_t_s"])
            for t in ticks
            if t["sample_kind"] == sampling.TIME_SAMPLE
            and t["sample_t_s"] is not None
        }
    )
    steps = {round(b - a, 6) for a, b in zip(grid, grid[1:])}
    return ShortReportRules(
        round_types=list(SHORT_ROUND_TYPES),
        rounds_per_block=SHORT_ROUNDS_PER_BLOCK,
        picture_seconds=PICTURE_SECONDS,
        before_death_seconds=PICTURE_BEFORE_DEATH_SECONDS,
        fire_burn_seconds=FIRE_BURN_SECONDS,
        fire_airburst_seconds=FIRE_AIRBURST_SECONDS,
        sample_seconds=grid,
        sample_interval_seconds=steps.pop() if len(steps) == 1 else None,
    )


def with_short_rounds(
    report: Report,
    *,
    classified: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    deaths: Sequence[Mapping[str, Any]],
    callouts: Mapping[str, MapCallouts],
    site_groups: Mapping[str, Mapping[str, str] | None],
) -> Report:
    """The report with every map's short rounds, its picture and the rules
    filled in: the **second builder** (the module's docstring).

    Apart from :func:`~pappascout.domain.aggregate.build_report` because it
    reads both teams' tables, which ``build_report`` is deliberately never
    handed; the ``aggregate`` stage has them before its lineup filter. The
    maps, their demos and their order are the report's own
    (:attr:`MapReport.played_maps`), so the two reports cannot disagree about
    which round is the newest.

    Args:
        site_groups: ``map_demo_id`` -> the demo's site groups
            (:func:`~pappascout.domain.aggregate.demo_site_groups`).
    """
    maps = []
    for map_report in report.maps:
        wanted = {entry.map_demo_id for entry in map_report.played_maps}

        def of_map(rows: Sequence[Mapping[str, Any]]) -> list:
            return [r for r in rows if str(r["map_demo_id"]) in wanted]

        map_callouts = callouts.get(map_report.map_name)
        maps.append(
            map_report.model_copy(
                update={
                    "short_rounds": short_rounds_for(
                        of_map(classified),
                        of_map(ticks),
                        of_map(events),
                        of_map(deaths),
                        report.team.lineup_keys,
                        demo_order_of(map_report.played_maps),
                        map_callouts,
                        site_groups,
                    ),
                    "picture": map_picture(map_callouts),
                }
            )
        )
    # Validated again as a whole: ``model_copy`` does not run the validators.
    return Report.model_validate(
        report.model_copy(
            update={"maps": maps, "short_report": _rules(ticks)}
        ).model_dump()
    )
