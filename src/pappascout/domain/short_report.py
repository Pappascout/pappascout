"""The short report's rounds (Story 5.1).

The product owner's short report shows, per map, side and buy type, the
three latest rounds: one line saying where the round went, and one picture
of both teams at one moment. This module picks those rounds and derives the
line's parts and the picture's marks, and ``aggregate`` writes them into
``report.json`` (:attr:`~pappascout.domain.report.MapReport.short_rounds`),
so ``render`` only formats them. **It computes with the long report's own
engines** -- the route's per-player junction paths
(:func:`~pappascout.domain.aggregate._round_paths`), the callout naming
(:func:`~pappascout.domain.aggregate._route_place`) and the grenade pairing
(:func:`~pappascout.domain.aggregate._grenades`) -- so a place is named the
same way in both reports. Nothing here is Finnish: the words are
``render``'s.

The picture's moment
--------------------
His rule (2026-10-06): 12 s after the freeze time ended, or 3 s before the
round's first death -- of either team -- if that comes earlier. Positions
exist only at the sample points (``[parse].snapshot_seconds``, 6 to 45 s
every 3 s), so the picture is at **the latest sample point at or before the
asked moment**, never a later one. When the asked moment is before the
first sample point (a death before 9 s), the first sample point is used and
:attr:`~pappascout.domain.report.ShortRound.moment_after_asked` says so.

What the picture draws (his answers of 2026-10-14):

* every player **alive** at the sample point, at the sample's position;
* every death **at or before** the moment, at the death event's own position
  (the victim's, from the kill) -- never a sample's, because a player can
  move for up to 3 s between two samples;
* every smoke and fire of **either** team in the air or burning at the
  moment, at the position its trajectory ended (``EVENTS``' detonation
  row). **The detonation row's moment is not a smoke's burst**: it is the
  trajectory's last point, and a smoke's projectile lasts until the smoke is
  gone -- measured over the archive's 1 778 smokes, the row comes a median
  24.5 s after the throw (10th to 90th percentile 23.0 to 29.1 s), where a
  flash's comes 1.6 s after it and a fire's 1.4 to 1.6 s. So a smoke is
  drawn when it was **thrown** at or before the moment and its trajectory
  had not yet ended; it may still have been in flight at the moment, and
  the legend says so. A fire is drawn when it **landed** at or before the
  moment and the moment is inside its nominal burn
  (:data:`FIRE_BURN_SECONDS`); the archive records no fire's end, so one put
  out early is still drawn.

The line
--------
Per player of the scouted team, from his junction path with the spawn
stripped (:func:`~pappascout.domain.aggregate._from_first_junction`):

* **a player who stood on a bombsite** (the game's ``BombsiteA`` /
  ``BombsiteB``, :data:`~pappascout.constants.SITE_AREAS`, alive at a sample
  point) is counted under that site by **his way in only** (his decision 1,
  2026-10-14): the last junction he was seen at before the site. His first
  junction is not a way in, so a player seen at no junction after it is
  *suoraan* (``way_in`` ``None``). A step named like the site itself (a
  non-site area his callout also calls the site) is not a way in;
* **any other player** is ``start -> end``: his first junction and the last
  place he was seen alive -- or the place he died, from the deaths table;
* **a player with no junction** (never left the spawn at a sample point) is
  counted in ``players_without_route``.

The line's utility is the team's own smokes and fires (his decision 2:
smokes and molotovs, flashes dropped) thrown by the round's last sample
point, named by where they detonated, in throw order. A detonation's place
is always an estimate (``EVENTS.area_source``), and one with no place is
left out.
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
    _round_key,
    _round_paths,
    _route_place,
    _token_place,
    _uncertain_callouts,
)
from pappascout.domain.models import MapCallouts
from pappascout.domain.report import (
    MapPicture,
    Report,
    PictureFloor,
    RoutePlace,
    ShortDeath,
    ShortGrenade,
    ShortGroup,
    ShortPosition,
    ShortRound,
    ShortSite,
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
#: A fire's nominal burn in seconds: the figure
#: :func:`~pappascout.domain.aggregate._detonations` states (*"a molotov
#: burns for seven seconds"*). Nominal, because the archive records no
#: fire's end. A smoke needs none: its trajectory ends when it is gone.
FIRE_BURN_SECONDS = 7.0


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


def map_picture(callouts: MapCallouts | None) -> MapPicture | None:
    """The guide image a map's splits are drawn on, with one floor per
    distinct fit and height range (Nuke draws its lower floor apart), or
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
            PictureFloor(fit=split.fit, zmin=split.zmin, zmax=split.zmax),
        )
    if image is None:
        return None
    return MapPicture(image=image, floors=list(floors.values()))


def _finite(*values: Any) -> bool:
    return all(v is not None and isfinite(v) for v in values)


def _place(token: Any) -> RoutePlace:
    area, flag, other, other_flag = _token_place(token)
    return RoutePlace(
        area=area, flag=flag, alternates_with=other, alternates_flag=other_flag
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
) -> list[ShortRound]:
    """One map's short rounds: per side (T, CT) and per
    :data:`SHORT_ROUND_TYPES` type, the :data:`SHORT_ROUNDS_PER_BLOCK`
    latest, newest first.

    Args:
        rows: The map's ``CLASSIFIED`` rows (the scouted team's).
        ticks: The map's sample points of **both** teams -- the picture
            shows both; the route reads the team's own.
        events: The map's grenade events of **both** teams.
        deaths: The map's deaths of **both** teams -- the moment is the
            round's first death, whoever died, and the picture crosses both.
        lineup_keys: The scouted team's lineup ids.
        demo_order: ``map_demo_id`` -> place, newest first: the long
            report's own order (:func:`~pappascout.domain.aggregate
            .played_maps_for`). Inside a match the later round comes first.
        callouts: The map's callout table.
    """
    own = set(lineup_keys)
    own_ticks = [t for t in ticks if t["lineup_key"] in own]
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
            outcome, paths = _round_paths(
                chosen, own_ticks, deaths, lineup_keys, callouts
            )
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
                    own,
                    callouts,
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
    moments = sorted({float(t["sample_t_s"]) for t in time_ticks})

    # Each own player's first moment on a bombsite, alive.
    entry: dict[str, tuple[float, str]] = {}
    for t in sorted(time_ticks, key=lambda t: t["sample_t_s"]):
        site = site_of.get(t["area"])
        player = str(t["player_id"])
        if (
            site is not None
            and t["lineup_key"] in own
            and t["is_alive"]
            and player not in entry
        ):
            entry[player] = (float(t["sample_t_s"]), site)

    ways: dict[str, Counter[RoutePlace | None]] = {}
    groups: Counter[tuple[RoutePlace | None, RoutePlace | None, bool]] = Counter()
    without = 0
    for player, tokens in paths.items():
        seen = _from_first_junction(
            [tok for tok in tokens if tok.fate == "seen"], spawns
        )
        died = bool(tokens) and tokens[-1].fate == "died"
        if player in entry:
            moment, site = entry[player]
            before = [
                tok
                for tok in seen
                if tok.seconds < moment and tok.label != site_label[site]
            ]
            # His decision 1: the way in only. The first junction is where
            # he started, not a way in, so it alone leaves him *suoraan*.
            way_in = _place(before[-1]) if len(before) >= 2 else None
            ways.setdefault(site, Counter())[way_in] += 1
        elif seen or died:
            start = _place(seen[0]) if seen else None
            end = _place(tokens[-1] if died else seen[-1])
            if end == start and not died:
                end = None
            groups[(start, end, died)] += 1
        else:
            without += 1

    first: dict[str, float] = {}
    for moment, site in entry.values():
        first[site] = min(first.get(site, moment), moment)

    first_death = min(
        (
            float(d["t_s"])
            for d in round_deaths
            if d["t_s"] is not None and d["t_s"] >= 0
        ),
        default=None,
    )
    asked, moment, after = picture_moment(moments, first_death)

    utility: dict[tuple[str, RoutePlace], int] = {}
    burning: list[ShortGrenade] = []
    for grenade in sorted(
        _grenades(events, [key]),
        key=lambda g: (g["t_s"] is None, g["t_s"] or 0.0),
    ):
        gtype = grenade["grenade_type"]
        if gtype not in SHORT_GRENADES:
            continue
        # The line: the team's own, thrown by the last sample point, with a
        # place. Named as the statistics name a detonation (named_rows): by
        # its own position, and never by a height band.
        if (
            grenade["lineup_key"] in own
            and grenade["t_s"] is not None
            and moments
            and grenade["t_s"] <= moments[-1]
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
        # The picture: either team's, in the air or burning at the moment
        # (the module's docstring: a smoke's row is its end, a fire's its
        # landing).
        thrown = grenade["t_s"]
        ended = grenade["detonate_t_s"]
        position = grenade["detonate_position"]
        if gtype == "smoke":
            since, until = thrown, ended
        else:
            since = ended
            until = None if ended is None else ended + FIRE_BURN_SECONDS
        if (
            moment is not None
            and since is not None
            and until is not None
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

    alive = [
        ShortPosition(side=t["side"], x=t["x"], y=t["y"], z=t["z"])
        for t in time_ticks
        if moment is not None
        and float(t["sample_t_s"]) == moment
        and t["is_alive"]
        and _finite(t["x"], t["y"], t["z"])
    ]
    crosses = [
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
    ]

    def _group_order(item: tuple) -> tuple:
        return (-item[1], str(item[0]))

    return ShortRound(
        map_demo_id=key[0],
        round_no=key[1],
        side=side,
        round_type=round_type,
        won=won,
        sites=[
            ShortSite(
                site=site,
                seconds=first[site],
                ways=[
                    ShortWay(way_in=way_in, players=n)
                    # Most players first; *suoraan* after every named way.
                    for way_in, n in sorted(
                        ways[site].items(),
                        key=lambda item: (
                            -item[1],
                            item[0] is None,
                            str(item[0]),
                        ),
                    )
                ],
            )
            for site in sorted(first, key=lambda s: (first[s], s))
        ],
        groups=[
            ShortGroup(players=n, start=start, end=end, died=died)
            for (start, end, died), n in sorted(groups.items(), key=_group_order)
        ],
        players_without_route=without,
        last_sample_seconds=moments[-1] if moments else None,
        utility=[
            ShortUtility(grenade_type=gtype, place=place, count=n)
            for (gtype, place), n in utility.items()
        ],
        first_death_seconds=first_death,
        asked_seconds=asked,
        moment_seconds=moment,
        moment_after_asked=after,
        alive=alive,
        deaths=crosses,
        grenades=burning,
    )


def with_short_rounds(
    report: Report,
    *,
    classified: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    deaths: Sequence[Mapping[str, Any]],
    callouts: Mapping[str, MapCallouts],
) -> Report:
    """The report with every map's short rounds and picture filled in.

    Apart from :func:`~pappascout.domain.aggregate.build_report` because it
    reads **both teams'** rows, which ``build_report`` is deliberately never
    handed (its ``area_orientation`` argument says why); the ``aggregate``
    stage has them before its lineup filter. The maps, their demos and their
    order are the report's own (:attr:`MapReport.played_maps`), so the two
    reports cannot disagree about which round is the newest.
    """
    maps = []
    for map_report in report.maps:
        demos = [entry.map_demo_id for entry in map_report.played_maps]
        wanted = set(demos)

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
                        {demo: place for place, demo in enumerate(demos)},
                        map_callouts,
                    ),
                    "picture": map_picture(map_callouts),
                }
            )
        )
    # Validated again as a whole: ``model_copy`` does not run the validators.
    return Report.model_validate(
        report.model_copy(update={"maps": maps}).model_dump()
    )
