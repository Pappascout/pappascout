"""The short report's rounds (Story 5.1).

The product owner's short report shows, per map, side and buy type, three
example rounds, chosen round-robin over the block's maps in the map's demo
order (newest match first, undated demos after the dated ones by their id):
the latest round of each map, then the next-latest, newest map first
(Story 5.3), shown in the demo order with the later round first inside a
demo:
one line saying where the round went, and one picture of both teams at one
moment. This module picks those rounds and derives the
line's parts and the picture's marks, and ``aggregate`` writes them into
``report.json`` (:attr:`~pappascout.domain.report.MapReport.short_rounds`,
with the rules in :attr:`~pappascout.domain.report.Report.short_report`), so
``render`` only formats them. **It computes with the long report's own
engines** -- named once, as a contract, in
:data:`~pappascout.domain.aggregate.SHORT_REPORT_PARTS` -- so a place is
named the same way in both reports. Nothing here is Finnish: the words are
``render``'s.

Both teams' tables, and the lineup filters
------------------------------------------
:func:`with_short_rounds` is the report's **second builder**, and unlike
:func:`~pappascout.domain.aggregate.build_report` it reads both teams'
tables, because the picture and the replay draw both. The rule: the
opponent's positions, deaths and grenades go **into the picture and the
replay, never the line**; every part of the line reads the scouted team
alone, through its lineup -- **its sample points** (the routes, the site
entries, the CT positions), **its deaths** (the site entries by death, the
later sites, every *kuoli*), **its kills** (the later sites, by the
attacker's area) and **its grenades** (the line's utility).
``tests/test_short_report.py`` holds each one. **Only the scouted team's
tracks carry** ``player_id`` (Story 5.2): the opponent is drawn, never
named. **The opponent's time reaches the picture, its caption and the
replay**: the round's first death, of either team, moves the picture's
moment, and the replay runs to the round's end whoever ended it; no part of
the line reads either -- the CT positions are at their own 12 s sample
point, not the picture's.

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
* every smoke and fire of **either** team burning at the moment, **from
  its burst to its expiry by the game's own events**, at the burst's
  position (``parse``'s ``BURSTS``, Story 5.2). ``EVENTS``' detonation row
  is not the burst: it is the trajectory's last point, a median 24.5 s
  after a smoke's throw. Story 5.1 therefore drew a smoke from its throw
  and a fire for a nominal 7 s, and dropped every fire whose trajectory
  ended at its 2.000 s fuse as one that burst in the air and never burned.
  **That rule was measured false** (2026-10-15, the archive's 16 distinct
  demos after the re-parse): 244 of its 270 fires at the fuse have an
  ``inferno_startburn`` matched and burn as long as a landed one (a median
  5.5 s), 40-80 units below the trajectory's end where it fell -- as 1 060
  of its 1 082 landed fires do. Whether a fire burned is the game's event,
  not its timing: a fire **no burn matched** (``parse``'s match by time and
  place, ``[parse].fire_match_units``) is in neither the picture nor the
  line. That says what the parse could pair, not that the game recorded no
  burn.

The replay (Story 5.2)
----------------------
Each short round carries :class:`~pappascout.domain.report.ShortReplay`:
both teams' tracks (``parse``'s ``TRACKS``) to **the round's end** -- the
tracks' last step is the round's end tick -- every death of the round at the
kill's own moment and position, and every smoke, fire, HE and flash from its
burst to its expiry, clipped to the end. The opponent's tracks, deaths and
grenades are drawn as in the picture and never reach the line (the rule
above); only the scouted team's tracks carry the ``player_id`` ``render``
names them by. The step is the one **the demo's own** tracks were observed
at (:func:`_track_steps`), and a row's step is the nearest one, so a demo
whose tick rate is not a whole number indexes as one that is. Each track
carries its steps' floors (:attr:`~pappascout.domain.report.ReplayTrack.floors`,
decided by :meth:`~pappascout.domain.report.MapPicture.floor_of` with
:data:`REPLAY_FLOOR_DWELL_SECONDS`) and the steps where the floor changes,
so ``render`` projects and snaps on them and computes nothing.

The line
--------
**T side** (his decision 1 of 2026-10-14, and the lead's A1-A6 of the third
round). A player **reached a site** when he was sampled alive on the game's
``BombsiteA`` / ``BombsiteB`` (:data:`~pappascout.constants.SITE_AREAS`), or
was killed on it **by the round's last sample point** -- the window the
route's own death step has (:func:`~pappascout.domain.aggregate
._junction_path`); the site's moment is the earliest of those. A death after
the last sample point is no entry: the path from his last sample to the site
is not seen, so a way in read off it would be false (*"B-sitelle 139,8 s:
1 t ramp"*). He is counted under the site by **his way in only**: the last
junction his route was sampled at before that moment; his first junction is
not a way in, so a player seen at no junction after it is *suoraan*
(``way_in`` ``None``), and a step named like the site itself is not a way
in. The site counts how many of its players died **at any moment of the
round**, on it or off it, from the deaths table.

What came **after the last sample point** is said apart, never as an entry:
a site where one of the team's players was killed, or killed from, and that
no sample reached (:class:`~pappascout.domain.report.ShortLater`); and the
bomb, when the round's win reason says it exploded or was defused
(:data:`BOMB_WIN_REASONS`). **Any other player** is ``start -> end``: his
first junction (the spawn stripped, :func:`~pappascout.domain.aggregate
._from_first_junction`) and the last place he was sampled alive -- or, if he
died at any moment, the place of the kill. A player killed in a round with no
sample point has no route, and is still in the line by his death's place.

**CT side** (the lead's A1 of the second round): where each CT stands at
the **12 s sample point** -- or the round's last sample point before it,
named -- by his callouts, grouped by place and counted; a CT killed by that
sample point is ``kuoli <place>``, and only that, even if a sample there
still holds him. No site grouping: the stack rule's site groups put mid,
transit and spawn areas under a site and differ from demo to demo, and 19 of
74 rotations read off them were false.

**Both sides**: the team's own smokes and fires (his decision 2: smokes
and molotovs, flashes dropped) thrown by the last sample point, named by
where they detonated, in throw order; a fire only when it burned (above). A
detonation's place is always an estimate (``EVENTS.area_source``), and one
with no place is left out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from math import isfinite
from typing import Any, get_args

import polars as pl

from pappascout.constants import SITE_AREAS
from pappascout.domain import sampling
from pappascout.domain.aggregate import (
    RoundKey,
    _death_step,
    _demo_place,
    _from_first_junction,
    _grenades,
    _group_by_demo,
    _observed_area,
    _place_order,
    _position,
    _round_key,
    _round_paths,
    _route_deaths,
    _route_place,
    _sample_seconds,
    _spawn_labels,
    _token_place,
    _uncertain_callouts,
    demo_order_of,
)
from pappascout.domain.models import MapCallouts
from pappascout.domain.report import (
    ROUTE_PATTERN_ROUND_TYPES,
    MapPicture,
    PictureFit,
    PictureFloor,
    ReplayGrenade,
    ReplayGrenadeType,
    ReplayTrack,
    Report,
    RoutePlace,
    ShortBomb,
    ShortDeath,
    ShortGrenade,
    ShortGrenadeType,
    ShortGroup,
    ShortLater,
    ShortPosition,
    ShortReplay,
    ShortReportRules,
    ShortRound,
    ShortSite,
    ShortSpot,
    ShortUtility,
    ShortWay,
)
from pappascout.errors import AggregateError

__all__ = [
    "SHORT_ROUND_TYPES",
    "SHORT_ROUNDS_PER_BLOCK",
    "PICTURE_SECONDS",
    "PICTURE_BEFORE_DEATH_SECONDS",
    "SHORT_GRENADES",
    "REPLAY_GRENADES",
    "REPLAY_BURST_SECONDS",
    "REPLAY_FLOOR_DWELL_SECONDS",
    "BOMB_WIN_REASONS",
    "picture_moment",
    "map_picture",
    "short_rounds_for",
    "with_short_rounds",
]

#: The buy types the short report shows: his example's pistol, force, eco
#: and default, and the half buy (his decision 3, 2026-10-14) -- exactly the
#: types the route patterns are built for, so it is that tuple and not a
#: second list. The **order** the blocks print in is ``render``'s, its
#: ``ROUND_TYPE_ORDER``, which ``domain`` may not import (the layering rule).
SHORT_ROUND_TYPES: tuple[str, ...] = ROUTE_PATTERN_ROUND_TYPES
#: His decision 4 of 2026-10-06: three rounds; since Story 5.3 chosen
#: round-robin over the block's maps, newest map first.
SHORT_ROUNDS_PER_BLOCK = 3
#: His decision 2 of 2026-10-06: 12 s after freeze end ...
PICTURE_SECONDS = 12.0
#: ... or 3 s before the first death, if that is earlier.
PICTURE_BEFORE_DEATH_SECONDS = 3.0
#: The grenades the line names and the picture draws -- the report model's
#: :data:`~pappascout.domain.report.ShortGrenadeType`, read from it.
SHORT_GRENADES: tuple[str, ...] = get_args(ShortGrenadeType)
_FIRES = frozenset({"molotov", "incendiary"})
#: The grenades the replay draws -- the report model's
#: :data:`~pappascout.domain.report.ReplayGrenadeType`, read from it.
REPLAY_GRENADES: tuple[str, ...] = get_args(ReplayGrenadeType)
#: How long the replay shows an HE's or a flash's burst (the lead's decision
#: 2 of 2026-10-15: "briefly at their burst"). The game records their effect
#: as instant, so this is a drawing rule, written into the report's rules.
REPLAY_BURST_SECONDS = 0.5
#: A visit to another floor of the picture shorter than this, with the same
#: floor before and after it, belongs to that floor (the lead's decision 10
#: of review round 2). Nuke's floors meet at z -470, where a player walks on
#: the boundary: the review measured 25 such visits, each a jump of some
#: 220 px across the picture and back.
REPLAY_FLOOR_DWELL_SECONDS = 1.0
#: The round win reasons (``ROUNDS.win_reason``) that say the bomb was
#: planted, and how it ended. Measured 2026-10-14 over the archive's 724
#: round rows: ``t_killed`` 278, ``ct_killed`` 270, ``bomb_exploded`` 90,
#: ``bomb_defused`` 82, ``time_ran_out`` 4.
BOMB_WIN_REASONS: dict[str, ShortBomb] = {
    "bomb_exploded": "exploded",
    "bomb_defused": "defused",
}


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


def map_picture(
    map_name: str, callouts: MapCallouts | None
) -> MapPicture | None:
    """The guide image a map's splits are drawn on, one floor per distinct
    fit and height range (Nuke draws its lower floor apart), lowest first;
    ``None`` for a map with no split.

    Raises:
        AggregateError: If the map's splits name two images: each split's
            fit is to its own image, so one picture cannot hold them both.
    """
    images = {
        entry.split.image
        for entry in (callouts or {}).values()
        if entry.split is not None
    }
    if not images:
        return None
    if len(images) > 1:
        raise AggregateError(
            f"The splits of {map_name} in callouts.toml name {len(images)} "
            f"guide images ({', '.join(sorted(images))}). The short report "
            "draws a map on one picture, and each split's fit is to its own "
            "image.\nGive every split of the map the same image and fit, then "
            "run the aggregate again."
        )
    floors: dict[tuple, PictureFloor] = {}
    for entry in (callouts or {}).values():
        split = entry.split
        if split is None:
            continue
        floors.setdefault(
            (split.fit.model_dump_json(), split.zmin, split.zmax),
            PictureFloor(
                fit=PictureFit(**split.fit.model_dump()),
                zmin=split.zmin,
                zmax=split.zmax,
            ),
        )
    return MapPicture(
        image=images.pop(),
        floors=sorted(floors.values(), key=lambda floor: floor.floor_band),
    )


def _finite(*values: Any) -> bool:
    return all(v is not None and isfinite(v) for v in values)


def _place(token: Any) -> RoutePlace:
    area, flag, other, other_flag = _token_place(token)
    return RoutePlace(
        area=area, flag=flag, alternates_with=other, alternates_flag=other_flag
    )


def _death_place(
    death: Any, callouts: MapCallouts | None, uncertain: frozenset[str]
) -> RoutePlace:
    """Where a kill happened (a :func:`~pappascout.domain.aggregate
    ._route_deaths` value), named as the route names a death's step."""
    return _place(_death_step(death, callouts, uncertain))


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
    *,
    rounds: Sequence[Mapping[str, Any]],
    tracks: pl.DataFrame,
    bursts: Sequence[Mapping[str, Any]],
    picture: MapPicture | None,
    track_steps: Mapping[str, float],
) -> list[ShortRound]:
    """One map's short rounds: per side (T, CT) and per
    :data:`SHORT_ROUND_TYPES` type, :data:`SHORT_ROUNDS_PER_BLOCK` rounds
    chosen round-robin over the block's maps (the module's docstring), shown
    in the demo order, the later round first inside a demo.

    Args:
        rows: The map's ``CLASSIFIED`` rows (the scouted team's).
        ticks: The map's sample points of **both** teams.
        events: The map's grenade events of **both** teams.
        deaths: The map's deaths of **both** teams.
        lineup_keys: The scouted team's lineup ids. Read once into a tuple,
            so a generator is not consumed by the first of its readers.
        demo_order: ``map_demo_id`` -> place, newest first
            (:func:`~pappascout.domain.aggregate.demo_order_of`). A demo it
            does not place sorts after, by its id.
        callouts: The map's callout table.
        rounds: The map's ``ROUNDS`` rows, for each round's win reason.
        tracks: The map's ``TRACKS`` rows of **both** teams (Story 5.2), a
            frame: a map's tracks are hundreds of thousands of rows, and only
            the shown rounds' are read.
        bursts: The map's ``BURSTS`` rows (Story 5.2).
        picture: The map's picture, whose floors a track's steps are on;
            ``None`` puts every step on one floor.
        track_steps: ``map_demo_id`` -> the demo's observed track step
            (:func:`_track_steps`); a demo it does not name has no replay.
    """
    own = tuple(lineup_keys)
    own_set = set(own)
    own_ticks = [t for t in ticks if t["lineup_key"] in own_set]
    ticks_by_round = _by_round(ticks)
    deaths_by_round = _by_round(deaths)
    reasons = {
        key: row["win_reason"]
        for row in rounds
        if (key := _round_key(row)) is not None
    }
    burst_of = {
        (str(b["map_demo_id"]), int(b["grenade_no"])): b for b in bursts
    }
    tracks_by_round = {
        (str(demo), int(number)): frame
        for (demo, number), frame in tracks.partition_by(
            ["map_demo_id", "round_no"], as_dict=True
        ).items()
        if number is not None
    }

    def order(r: Mapping[str, Any]) -> tuple:
        """The demo order, newest first, the later round first in a demo."""
        return _demo_place(demo_order, r["map_demo_id"]) + (-int(r["round_no"]),)

    shorts: list[ShortRound] = []
    for side in ("T", "CT"):
        for round_type in SHORT_ROUND_TYPES:
            # Story 5.3 (the lead's decision 3 on phase 1): round-robin over
            # the block's maps, newest map first -- the latest round of each
            # of the latest maps, then the next-latest, newest map first --
            # so a block of three maps shows one round of each and a block
            # of one map still shows SHORT_ROUNDS_PER_BLOCK. Shown in the
            # demo order, the later round first inside a demo.
            by_demo: dict[str, list[Mapping[str, Any]]] = {}
            for r in sorted(
                (
                    r
                    for r in rows
                    if r["side"] == side and r["round_type"] == round_type
                ),
                key=order,
            ):
                by_demo.setdefault(r["map_demo_id"], []).append(r)
            robin = [
                demo_rows[k]
                for k in range(SHORT_ROUNDS_PER_BLOCK)
                for demo_rows in by_demo.values()
                if k < len(demo_rows)
            ]
            chosen = sorted(robin[:SHORT_ROUNDS_PER_BLOCK], key=order)
            if not chosen:
                continue
            outcome, paths = _round_paths(chosen, own_ticks, deaths, own, callouts)
            # The second lineup filter: the scouted team's own deaths, as
            # the route reads them (the earliest per player).
            died = _route_deaths(deaths, set(outcome), own)
            shorts.extend(
                _short_round(
                    key,
                    side,
                    round_type,
                    outcome[key],
                    paths[key][0],
                    ticks_by_round.get(key, []),
                    deaths_by_round.get(key, []),
                    died.get(key, {}),
                    reasons.get(key),
                    events,
                    own_set,
                    callouts,
                    burst_of,
                    tracks_by_round.get(key),
                    picture,
                    track_steps.get(key[0]),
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
    died: Mapping[str, Any],
    win_reason: str | None,
    events: Sequence[Mapping[str, Any]],
    own: set[str],
    callouts: MapCallouts | None,
    burst_of: Mapping[tuple[str, int], Mapping[str, Any]],
    round_tracks: pl.DataFrame | None,
    picture: MapPicture | None,
    track_step: float | None,
) -> ShortRound:
    uncertain = _uncertain_callouts(callouts)
    time_ticks = [
        t for t in round_ticks if t["sample_kind"] == sampling.TIME_SAMPLE
    ]
    moments = sorted({_sample_seconds(t) for t in time_ticks})
    last = moments[-1] if moments else None
    timed_deaths = [
        d for d in round_deaths if d["t_s"] is not None and d["t_s"] >= 0
    ]
    first_death = min((float(d["t_s"]) for d in timed_deaths), default=None)
    asked, moment, after = picture_moment(moments, first_death)

    sites: list[ShortSite] = []
    later: list[ShortLater] = []
    groups: list[ShortGroup] = []
    without = 0
    setup: list[ShortSpot] = []
    setup_seconds: float | None = None
    if side == "T":
        sites, later, groups, without = _t_line(
            paths, time_ticks, round_deaths, died, own, last, callouts, uncertain
        )
    else:
        setup, setup_seconds = _ct_line(
            time_ticks, died, own, moments, callouts, uncertain
        )

    utility: dict[tuple[str, RoutePlace], int] = {}
    burning: list[ShortGrenade] = []
    grenades = sorted(
        _grenades(events, [key]),
        key=lambda g: (g["t_s"] is None, g["t_s"] or 0.0),
    )
    for grenade in grenades:
        gtype = grenade["grenade_type"]
        thrown, ended = grenade["t_s"], grenade["detonate_t_s"]
        burst = burst_of.get((key[0], grenade["grenade_no"]))
        if gtype not in SHORT_GRENADES or thrown is None or ended is None:
            continue
        # A fire the game recorded no burn for never burned (the module's
        # docstring): in neither the line nor the picture.
        if gtype in _FIRES and burst is None:
            continue
        # The line: the scouted team's own (the grenades' lineup filter),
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
        # The picture: either team's, burning at the moment by the game's
        # own burst and expiry, at the burst's position.
        if (
            burst is not None
            and moment is not None
            and grenade["side"] in ("T", "CT")
            and 0 <= burst["burst_t_s"] <= moment
            and (burst["end_t_s"] is None or moment < burst["end_t_s"])
            and _finite(burst["x"], burst["y"], burst["z"])
        ):
            burning.append(
                ShortGrenade(
                    side=grenade["side"],
                    x=burst["x"],
                    y=burst["y"],
                    z=burst["z"],
                    grenade_type=gtype,
                    seconds=burst["burst_t_s"],
                )
            )

    at_moment = [
        t for t in time_ticks if moment is not None and _sample_seconds(t) == moment
    ]
    return ShortRound(
        map_demo_id=key[0],
        round_no=key[1],
        side=side,
        round_type=round_type,
        won=won,
        sites=sites,
        later=later,
        bomb=BOMB_WIN_REASONS.get(win_reason or "") if side == "T" else None,
        groups=groups,
        players_without_route=without,
        setup=setup,
        setup_seconds=setup_seconds,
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
            for d in timed_deaths
            if moment is not None
            and d["t_s"] <= moment
            and d["victim_side"] in ("T", "CT")
            and _finite(d["victim_x"], d["victim_y"], d["victim_z"])
        ],
        grenades=burning,
        replay=_replay(
            round_tracks,
            timed_deaths,
            grenades,
            burst_of,
            key,
            own,
            picture,
            track_step,
        ),
    )


def _replay(
    round_tracks: pl.DataFrame | None,
    timed_deaths: Sequence[Mapping[str, Any]],
    grenades: Sequence[Mapping[str, Any]],
    burst_of: Mapping[tuple[str, int], Mapping[str, Any]],
    key: RoundKey,
    own: set[str],
    picture: MapPicture | None,
    step: float | None,
) -> ShortReplay | None:
    """The round's replay (the module's docstring), or ``None`` when no
    track was parsed for it. The end is the tracks' last step: ``parse``
    makes the round's end tick that step.

    A moment's step is the **nearest** step (a demo at 63.9 Hz steps
    0.2504 s, and a ceiling put 399 of 400 rows one step late), and never
    one an earlier moment holds: the round's end tick, between two steps,
    takes the next."""
    if round_tracks is None or round_tracks.is_empty() or step is None:
        return None
    index: dict[float, int] = {}
    last = -1
    for moment in sorted(set(round_tracks["t_s"].to_list())):
        last = index[moment] = max(round(moment / step), last + 1)
    end = float(round_tracks["t_s"].max())  # type: ignore[arg-type]
    tracks = []
    for (player, side, lineup), rows in sorted(
        round_tracks.partition_by(
            ["player_id", "side", "lineup_key"], as_dict=True
        ).items(),
        key=lambda item: (str(item[0][1]), str(item[0][0])),
    ):
        points: list[tuple[int, int, int] | None] = [None] * (
            last + 1
        )
        for t_s, x, y, z, alive in rows.select(
            "t_s", "x", "y", "z", "is_alive"
        ).iter_rows():
            if alive and _finite(x, y, z):
                points[index[t_s]] = (round(x), round(y), round(z))
        encoded = ReplayTrack.encode(points)
        if not encoded:
            continue
        floors = _floors(points[: len(encoded.split(";"))], picture, step)
        mine = lineup in own
        tracks.append(
            ReplayTrack(
                side=side,
                own=mine,
                player_id=str(player) if mine else None,
                points=encoded,
                floors=floors,
                jumps=ReplayTrack.floor_changes(floors),
            )
        )
    replay_grenades = []
    for grenade in grenades:
        burst = burst_of.get((key[0], grenade["grenade_no"]))
        if (
            burst is None
            or grenade["grenade_type"] not in REPLAY_GRENADES
            or not 0 <= burst["burst_t_s"] <= end
            or not _finite(burst["x"], burst["y"], burst["z"])
        ):
            continue
        until = end if burst["end_t_s"] is None else min(end, burst["end_t_s"])
        replay_grenades.append(
            ReplayGrenade(
                side=grenade["side"],
                x=burst["x"],
                y=burst["y"],
                z=burst["z"],
                grenade_type=grenade["grenade_type"],
                seconds=burst["burst_t_s"],
                until_seconds=until,
            )
        )
    return ShortReplay(
        step_seconds=step,
        end_seconds=end,
        step_count=last + 1,
        tracks=tracks,
        deaths=[
            ShortDeath(
                side=d["victim_side"],
                x=d["victim_x"],
                y=d["victim_y"],
                z=d["victim_z"],
                seconds=float(d["t_s"]),
            )
            for d in timed_deaths
            if d["t_s"] <= end
            and d["victim_side"] in ("T", "CT")
            and _finite(d["victim_x"], d["victim_y"], d["victim_z"])
        ],
        grenades=replay_grenades,
    )


def _t_line(
    paths: Mapping[str, list],
    time_ticks: Sequence[Mapping[str, Any]],
    round_deaths: Sequence[Mapping[str, Any]],
    died: Mapping[str, Any],
    own: set[str],
    last: float | None,
    callouts: MapCallouts | None,
    uncertain: frozenset[str],
) -> tuple[list[ShortSite], list[ShortLater], list[ShortGroup], int]:
    """The T line's sites, later sites and groups (the module's docstring)."""
    spawns = _spawn_labels(callouts, uncertain)
    site_of = {area: site for site, area in SITE_AREAS.items()}
    site_label = {
        site: _route_place(area, callouts, uncertain).label
        for site, area in SITE_AREAS.items()
    }
    # Each own player's first moment on a site: sampled alive on it (the
    # sample points' lineup filter), or killed on it by the last sample
    # point (the deaths' one).
    entry: dict[str, tuple[float, str]] = {}
    for t in time_ticks:
        site = site_of.get(t["area"])
        if site is not None and t["lineup_key"] in own and t["is_alive"]:
            seconds = _sample_seconds(t)
            player = str(t["player_id"])
            if player not in entry or seconds < entry[player][0]:
                entry[player] = (seconds, site)
    # After the last sample point: killed on a site, or killing from one.
    after: list[tuple[str | None, float]] = []
    for player, (area, seconds, _) in died.items():
        site = site_of.get(area)
        if site is None or last is None:
            continue
        if seconds > last:
            after.append((site, seconds))
        elif player not in entry or seconds < entry[player][0]:
            entry[player] = (seconds, site)
    if last is not None:
        after += [
            (site_of.get(_observed_area(d.get("attacker_area"))), float(d["t_s"]))
            for d in round_deaths
            if d["attacker_lineup_key"] in own
            and d["t_s"] is not None
            and d["t_s"] > last
        ]
    reached = {site for _, site in entry.values()}
    first_after: dict[str, float] = {}
    for site, seconds in after:
        if site is not None and site not in reached:
            first_after[site] = min(first_after.get(site, seconds), seconds)

    # The site players are the entries themselves -- so the lineup filters
    # above keep the opponent out of them, and a player killed on the site
    # with no route still counts (*suoraan*).
    ways: dict[str, Counter[RoutePlace | None]] = {}
    dead: Counter[str] = Counter()
    first: dict[str, float] = {}
    for player, (moment, site) in entry.items():
        seen = _from_first_junction(
            [tok for tok in paths.get(player, []) if tok.fate == "seen"], spawns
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
        dead[site] += player in died
        first[site] = min(first.get(site, moment), moment)

    # Every other player with a route or a death: a player killed in a round
    # with no sample point has no route, and is in the line by his death.
    groups: Counter[tuple[RoutePlace | None, RoutePlace | None, bool]] = Counter()
    without = 0
    for player in set(paths) | set(died):
        if player in entry:
            continue
        seen = _from_first_junction(
            [tok for tok in paths.get(player, []) if tok.fate == "seen"], spawns
        )
        death = died.get(player)
        if not seen and death is None:
            without += 1
            continue
        start = _place(seen[0]) if seen else None
        if death is not None:
            end: RoutePlace | None = _death_place(death, callouts, uncertain)
        else:
            end = _place(seen[-1])
            if end == start:
                end = None
        groups[(start, end, death is not None)] += 1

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
            died=dead[site],
        )
        for site in sorted(first, key=lambda s: (first[s], s))
    ]
    return (
        sites,
        [
            ShortLater(site=site, seconds=seconds)
            for site, seconds in sorted(
                first_after.items(), key=lambda item: (item[1], item[0])
            )
        ],
        [
            ShortGroup(players=n, start=start, end=end, died=gone)
            for (start, end, gone), n in sorted(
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
    died: Mapping[str, Any],
    own: set[str],
    moments: Sequence[float],
    callouts: MapCallouts | None,
    uncertain: frozenset[str],
) -> tuple[list[ShortSpot], float | None]:
    """Where the CTs stand at the 12 s sample point, or the last one before
    it, and where those killed by then died (the module's docstring)."""
    before = [m for m in moments if m <= PICTURE_SECONDS]
    if not before:
        return [], None
    at = max(before)
    dead = {player: d for player, d in died.items() if d[1] <= at}
    spots: Counter[tuple[RoutePlace, bool]] = Counter()
    for t in time_ticks:
        if (
            t["lineup_key"] in own
            and t["is_alive"]
            and _sample_seconds(t) == at
            and str(t["player_id"]) not in dead
        ):
            place = _route_place(
                _observed_area(t["area"]), callouts, uncertain, _position(t, "area")
            )
            spots[(RoutePlace(area=place.label, flag=place.flag), False)] += 1
    for d in dead.values():
        spots[(_death_place(d, callouts, uncertain), True)] += 1
    return (
        [
            ShortSpot(place=place, players=n, died=gone)
            for (place, gone), n in sorted(
                spots.items(),
                key=lambda item: (item[0][1], -item[1], _order(item[0][0])),
            )
        ],
        at,
    )


def _floors(
    points: Sequence[tuple[int, int, int] | None],
    picture: MapPicture | None,
    step: float,
) -> str:
    """Each step's floor (:attr:`~pappascout.domain.report.ReplayTrack.floors`):
    :meth:`~pappascout.domain.report.MapPicture.floor_of` its height, then
    every short visit to another floor, with the same floor before and after
    it, put on that floor, one at a time until none is left.

    **A visit is short in steps, not seconds:** when the steps between the
    surrounding floor's seen steps -- the visit's and the unseen ones alike
    -- are fewer than ``round(REPLAY_FLOOR_DWELL_SECONDS / step)``. No float
    comparison decides four steps against five, and a lone seen step inside
    20 s of unseen ones is no short visit. Only the visit's seen steps
    change floor; an unseen one stays unseen.

    Two properties of the rule, accepted (review round 3): **jitter at a
    real floor change can delay the drawn change by up to the dwell** (3 of
    the 301 Nuke changes on the archive's four teams, by 0.75-1.0 s; the
    legend says short visits are drawn on the floor around them); and **a
    short visit at a track's end is never absorbed**, because a real change
    on the end tick looks the same (2 of 650 Nuke tracks: one jitter, one
    real)."""
    floors = [
        None if p is None else (picture.floor_of(p[2]) if picture else 0)
        for p in points
    ]
    dwell = round(REPLAY_FLOOR_DWELL_SECONDS / step)
    while True:
        runs: list[list[int]] = []  # [floor, first step, last step]
        for i, floor in enumerate(floors):
            if floor is None:
                continue
            if runs and runs[-1][0] == floor:
                runs[-1][2] = i
            else:
                runs.append([floor, i, i])
        short = next(
            (
                (before[0], visit)
                for before, visit, after in zip(runs, runs[1:], runs[2:])
                if before[0] == after[0] and after[1] - before[2] - 1 < dwell
            ),
            None,
        )
        if short is None:
            break
        floor, (_, first, last) = short
        for i in range(first, last + 1):
            if floors[i] is not None:
                floors[i] = floor
    return "".join("-" if f is None else str(f) for f in floors)


def _track_steps(tracks: pl.DataFrame) -> dict[str, float]:
    """Each demo's step as its tracks were **parsed**: the commonest gap
    between two of a round's distinct track moments, a tie going to the
    longer gap (a round's end tick, between two steps, makes a shorter one).
    A demo with no gap has no step. The legend and the replay state this,
    not the code's constant, so a report says what its archive holds -- and
    per demo, so a demo parsed at another step is its own."""
    gaps = (
        tracks.select("map_demo_id", "round_no", "t_s")
        .unique()
        .sort("map_demo_id", "round_no", "t_s")
        .with_columns(
            pl.col("t_s").diff().over("map_demo_id", "round_no").round(9).alias("gap")
        )
        .drop_nulls("gap")
        .group_by("map_demo_id", "gap")
        .len()
        .sort(["map_demo_id", "len", "gap"], descending=[False, True, True])
    )
    steps: dict[str, float] = {}
    for demo, gap, _ in gaps.iter_rows():
        steps.setdefault(str(demo), float(gap))
    return steps


def _rules(
    ticks: Sequence[Mapping[str, Any]], track_steps: Iterable[float]
) -> ShortReportRules:
    """The short report's rules. ``track_steps`` are the **shown replays'**
    steps: one stated when they agree, else none."""
    track_steps = set(track_steps)
    grid = sorted(
        {
            _sample_seconds(t)
            for t in ticks
            if t["sample_kind"] == sampling.TIME_SAMPLE
        }
    )
    steps = {round(b - a, 6) for a, b in zip(grid, grid[1:])}
    return ShortReportRules(
        round_types=list(SHORT_ROUND_TYPES),
        rounds_per_block=SHORT_ROUNDS_PER_BLOCK,
        grenades=list(SHORT_GRENADES),
        picture_seconds=PICTURE_SECONDS,
        before_death_seconds=PICTURE_BEFORE_DEATH_SECONDS,
        sample_seconds=grid,
        sample_interval_seconds=steps.pop() if len(steps) == 1 else None,
        track_seconds=next(iter(track_steps)) if len(track_steps) == 1 else None,
        burst_seconds=REPLAY_BURST_SECONDS,
        floor_dwell_seconds=REPLAY_FLOOR_DWELL_SECONDS,
    )


def with_short_rounds(
    report: Report,
    *,
    classified: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    deaths: Sequence[Mapping[str, Any]],
    rounds: Sequence[Mapping[str, Any]],
    callouts: Mapping[str, MapCallouts],
    tracks: pl.DataFrame,
    bursts: Sequence[Mapping[str, Any]],
) -> Report:
    """The report with every map's short rounds, its picture and the rules
    filled in: the **second builder** (the module's docstring).

    Apart from :func:`~pappascout.domain.aggregate.build_report` because it
    reads both teams' tables, which ``build_report`` is deliberately never
    handed; the ``aggregate`` stage has them before its lineup filter. The
    maps, their demos and their order are the report's own
    (:attr:`MapReport.played_maps`), so the two reports cannot disagree about
    which round comes first.
    """
    tables = {
        name: _group_by_demo(rows)
        for name, rows in (
            ("classified", classified),
            ("ticks", ticks),
            ("events", events),
            ("deaths", deaths),
            ("rounds", rounds),
            ("bursts", bursts),
        )
    }
    maps = []
    track_steps = _track_steps(tracks)
    for map_report in report.maps:
        demos = [entry.map_demo_id for entry in map_report.played_maps]
        of_map = {
            name: [row for demo in demos for row in grouped.get(demo, [])]
            for name, grouped in tables.items()
        }
        map_callouts = callouts.get(map_report.map_name)
        picture = map_picture(map_report.map_name, map_callouts)
        maps.append(
            map_report.model_copy(
                update={
                    "short_rounds": short_rounds_for(
                        of_map["classified"],
                        of_map["ticks"],
                        of_map["events"],
                        of_map["deaths"],
                        report.team.lineup_keys,
                        demo_order_of(map_report.played_maps),
                        map_callouts,
                        rounds=of_map["rounds"],
                        tracks=tracks.filter(pl.col("map_demo_id").is_in(demos)),
                        bursts=of_map["bursts"],
                        picture=picture,
                        track_steps=track_steps,
                    ),
                    "picture": picture,
                }
            )
        )
    # Validated again as a whole: ``model_copy`` does not run the validators.
    return Report.model_validate(
        report.model_copy(
            update={
                "maps": maps,
                "short_report": _rules(
                    ticks,
                    (
                        r.replay.step_seconds
                        for m in maps
                        for r in m.short_rounds or []
                        if r.replay is not None
                    ),
                ),
            }
        ).model_dump()
    )
