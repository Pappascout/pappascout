"""``render`` -- the tests of the report's selection and formatting.

The stage reads neither a demo nor the archive, so the whole report is
tested from hand-built :class:`~pappascout.domain.report.Report` objects.
The tests match the rows of spec-2-4's I/O matrix and its acceptance
criteria.

The builder functions are in this file, because ``test_stage_render`` and
``test_cli_report`` use the same ones: three copies would drift, and the
stage's test could then pass on a report the rendering's test never sees.

**The fixture covers both variants of every branch in which the report
chooses.** A first-contact sample point is a different kind from a time
sample point, and an observed detonation area is a different thing from one
derived from the point cloud; both pairs have to be in the fixture, or only
one direction is guarded and a wrong default goes through every claim
unnoticed.
"""

from __future__ import annotations


import hashlib
import re
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from pappascout.constants import (
    ANOMALY_RULE_FI,
    ANOMALY_RULES,
    ROUND_TYPE_FI,
    ROUND_TYPES,
    SIDES,
    UTILITY_BUCKET_ALL,
    UTILITY_BUCKET_UNKNOWN,
    seconds_label,
)
from conftest import REAL_SETTINGS
from pappascout.domain.aggregate import routes_for
from pappascout.domain.models import load_callouts, load_settings
from pappascout.domain.report import (
    Anomaly,
    AnomalyPoint,
    AnomalyRound,
    PlaceName,
    PlacePart,
    _statistic_places,
    AnomalyScan,
    AreaDistribution,
    AreaOrientation,
    ArmedCount,
    ArmedPlayers,
    ArmoredCount,
    ArmoredPlayers,
    DeathReport,
    FirstContactArea,
    FirstDeathArea,
    GrenadeCount,
    KillArea,
    MapReport,
    MissingDemo,
    PlayedMap,
    PlayersCount,
    Position,
    Report,
    RosterEntry,
    RosterSample,
    ROUTE_ROUND_TYPE,
    RoundRecord,
    RoundRoute,
    RoundTypeReport,
    RouteFlag,
    RoutePattern,
    RoutePatternRound,
    RoutePlace,
    RouteStep,
    Sample,
    SampleBucket,
    SideReport,
    TeamReport,
    UtilityCounts,
    UtilityUse,
    slugify,
)
from pappascout.domain.models import PLAYERS_ON_SERVER, ReportSettings
from pappascout.errors import PappascoutError
from pappascout.render import view as view_module
from pappascout.render import (
    build_view,
    render_report,
    round_list_demo_ids,
    template_digest,
    template_text,
)
from pappascout.render.view import (
    ANOMALY_HEADING,
    GRENADE_ORDER,
    GRENADE_TYPE_FI,
    HABITS_LABEL,
    HABITS_POINTER,
    MAX_ANOMALY_LINES,
    MAX_DEATH_LINES,
    MERGED_EQUIPMENT_LABEL,
    PATTERN_ROUND_TYPES,
    PROTECTED_ROUND_TYPES,
    RECORD_UNKNOWN_OUTCOME,
    RECORD_VERB,
    ROUND_TYPE_ORDER,
    SIDE_ORDER,
    TRACEABILITY_HEADING,
    MATCH_SAMPLE_UNIT,
    MAP_POOL_LABEL,
    MATCH_DATE_MISSING,
    MATCH_NOT_INDEXED,
    OPPONENT_MISSING,
    OPPONENT_PREFIX,
    PLAYED_MAPS_ORDERED,
    PLAYED_MAPS_UNORDERED,
    RECENCY_NEWEST_ABSENT,
    RECENCY_NEWEST_INCLUDED,
    ROUND_LABEL,
    ROUTE_ARROW,
    ROUTE_COARSE_MARK,
    ROUTE_DIED,
    ROUTE_PATTERN_AREA_LABEL,
    ROUTE_PATTERN_LABEL,
    ROUTE_PATTERN_PEAK,
    ROUTE_PATTERN_STAYED,
    ROUTE_RETURN,
    UNKNOWN_AREA,
    UNKNOWN_MAP_LABEL,
    UNNAMED_PLAYER,
    Claim,
    block_min_rounds,
    pattern_min_rounds,
    record_text,
    matches_text,
    rounds_text,
    times_text,
)

# Private, but imported on purpose: the traceability chapter's explanation
# is a constant, and copying a fragment of it into the test would make two
# truths of it -- the same rationale as with TEAM_SLUG and
# TRACEABILITY_HEADING.
from pappascout.render.view import (
    _PRUNING_KEPT_THE_BLOCK,
    _TRACEABILITY_NOTE,
    _identifier,
    _join_fi,
)

# Private for the same reason: the reading guide's record example is
# built from this value through ``record_text``, and a fragment copied
# into the test would be the second copy the constant exists to avoid.
from pappascout.render.view import _LEGEND_RECORD

TEAM_KEY = "aaaaaaaaaaaaaaaa"
TEAM_NAME = "MatureMayhem"

#: The slug the default report gets: it is derived from the NAME and not from
#: the id, because the name is an observation. The file-name tests read it
#: from here, so that the rule is not in two places in two different forms.
TEAM_SLUG = "maturemayhem"

#: A roster in which everyone has a name and a SteamID64. The body speaks in
#: names and the traceability chapter carries the ids (Story 2.12), so the
#: fixture has to hold both -- with names alone the chapter's claims could not
#: be written.
DEFAULT_ROSTER = [
    RosterEntry(player_id=str(n), display_name=f"pelaaja{n}")
    for n in range(1, 6)
]

#: A roster whose ids are **in the shape of a SteamID64 but invented**.
#:
#: The default roster's ``1``..``5`` are not fit for the claim that no id
#: appears in the body: they do not match :data:`IDENTIFIER_SHAPE`, so the
#: claim would pass even when the numbers are still in the body. The shape is
#: therefore what this fixture brings -- not anybody's real id.
#:
#: **Real ids do not belong in this file.** The archive is not in git but the
#: tests are, and the pair of a genuine player name and a SteamID64 is
#: personal data whose committing adds not one claim: the measurement
#: concerns the shape (``7656119`` + 10 digits), and the shape needs nobody
#: real.
STEAM_ROSTER = [
    RosterEntry(
        player_id=f"765611900000000{number:02d}", display_name=f"pelaaja{number}"
    )
    for number in range(1, 8)
]

#: An id's **shape**: a 16-character digest or a 17-digit SteamID64.
#:
#: A shape and not a list, so that the claim "there are no ids in the body"
#: does not lean on which strings the test happens to know. Three extensions
#: compared with spec-2-12's manual ``grep``, each for its own reason: upper
#: case included (a digest can come from a source using either case), the
#: ``7656119`` prefix dropped (a SteamID64's shape is 17 digits, and a player
#: is no less a player because his account is newer) and the anchoring
#: removed from the shape's edges (a longer hex run is still an id).
#:
#: **The shape does not recognise demo ids and cannot.**
#: ``ANCIENT_vs_RCAVE_VETERANS`` does not resemble a digest, and a FACEIT
#: id's longest hex runs are 12 characters. They are verified
#: **literally**: the test knows its fixture's demo ids and claims about them
#: by name.
IDENTIFIER_SHAPE = re.compile(r"[0-9a-fA-F]{16}|[0-9]{17}")

#: A Markdown code span. It is needed because the round appendix's exception
#: is **narrower than the chapter**: an id may be in a path, and a path is a
#: code span.
CODE_SPAN = re.compile(r"`[^`]*`")

#: A FACEIT id that does not hold the map's name (Story 2.11). When the map's
#: name is not recognised, ``map_name`` **is** this string -- that is, the map
#: chapter's heading is an id, and that is the body's third exception.
FACEIT_DEMO_ID = "1-79f71e00-1396-4f53-a0b4-782ee9742023-1-1"

#: A demo that did not make it into the sample. The id is in the body on
#: purpose: the reason contains a command the reader copies.
MISSING_DEMO_ID = "ANCIENT_vs_RCAVE_VETERANS"

#: The backtick as a constant: test text that contains code spans is easier
#: to read by name than by character, and Markdown's nested backticks are
#: precisely the place where the quoting gets muddled.
BACKTICK = "`"

#: Seven areas each of which has exactly one round: the pruning threshold (3)
#: takes them all, and the median alone is left. The same setup as in the
#: RCAVE de_anubis default block the retro measured.
FIRST_CONTACT_SPREAD = (
    "Alley",
    "BombsiteB",
    "Bricks",
    "Bridge",
    "Connector",
    "Middle",
    "Palace",
)

DEMO_ID = "Ancient_vs_kaljukostaja"

#: A ``best_of`` match: two demos of it are two maps and **one** match.
#:
#: A real-shaped FACEIT id, because :func:`~pappascout.domain.selection
#: .match_of` resolves only ids of the convention's form -- a made-up
#: ``1-abc-0`` is its own match and would not make the fixture it is for.
_BO2_MATCH = "1-4c98a93e-19da-4baa-8633-f0f8d2e9a809"

#: A second match, for a map two different matches were played on.
_OTHER_MATCH = "1-59f69cad-5d14-47d5-85c5-805ecf208076"

#: The threshold the report carries with it. The same number as in
#: ``settings.toml``; the tests read it from the report and not from the
#: settings -- exactly as ``render`` itself does.
SMALL_SAMPLE = 3

#: The threshold for joining lineups
#: (``[thresholds].team_identity_min_common``, AD-6). In the same default
#: fixture as :data:`SMALL_SAMPLE`, because the lineup row writes it out in
#: the same way as the small-sample row writes its own -- and without it the
#: fixture would not look like a real report.
MIN_COMMON = 3

#: The round lists' paths, as the stage would hand them in. Absolute, because
#: the report is pasted into Discord and the reader does not know where the
#: archive's root is.
ROUND_LISTS = (rf"C:\arkisto\classified\{TEAM_KEY}\{DEMO_ID}.md",)


# --- The builder functions ------------------------------------------------------


def sample(
    rounds: int,
    demos: int = 1,
    bucket: str = "unknown",
    matches: int | None = None,
) -> Sample:
    """The sample in one bucket; the others stay zero.

    ``matches`` defaults to the demo count -- a sample of single-map matches,
    which is what every fixture written before Story 4.9 describes. A test
    about the match count states its own number.
    """
    zero = SampleBucket(demos=0, rounds=0)
    buckets = {"league": zero, "other": zero, "unknown": zero}
    buckets[bucket] = SampleBucket(demos=demos, rounds=rounds)
    total = sum(b.demos for b in buckets.values())
    return Sample(
        demos=total,
        rounds=sum(b.rounds for b in buckets.values()),
        matches=total if matches is None else matches,
        **buckets,
    )


def roster_sample(
    rounds: int, demos: int = 1, bucket: str = "unknown"
) -> RosterSample:
    """Roster breakdown in one bucket; the others stay zero.

    Default bucket is ``unknown``, which is the state of every demo in the
    archive: the fixture therefore renders the sentence the reader actually
    sees today, and a test that wants the split asks for it.
    """
    zero = SampleBucket(demos=0, rounds=0)
    buckets = {"full": zero, "partial": zero, "unknown": zero}
    buckets[bucket] = SampleBucket(demos=demos, rounds=rounds)
    return RosterSample(
        demos=sum(b.demos for b in buckets.values()),
        rounds=sum(b.rounds for b in buckets.values()),
        **buckets,
    )


def area(
    name: str | None,
    m: int,
    bars: dict[int, int],
    *,
    matches_m: int | None = None,
    matches: dict[int, int] | None = None,
    newest: dict[int, bool | None] | None = None,
) -> AreaDistribution:
    """An area's distribution. ``bars`` is ``player count -> rounds``.

    The match counts default to **one match**, which is the shape the
    one-demo fixtures in this file have and what every test written before
    Story 4.9 means. ``matches`` and ``newest`` are ``player count -> value``
    for a test that is about those columns.
    """
    matches = matches or {}
    newest = newest or {}
    total = 1 if matches_m is None else matches_m
    return AreaDistribution(
        area=name,
        m=m,
        matches_m=total,
        players_dist=[
            PlayersCount(
                players=players,
                n=n,
                matches=matches.get(players, min(n, total)),
                newest=newest.get(players),
            )
            for players, n in bars.items()
            if n
        ],
    )


def position(
    seconds: float | None,
    areas: list[AreaDistribution],
    m: int,
    *,
    kind: str = "time",
    median: float | None = None,
    missing: int = 0,
    matches_m: int | None = None,
) -> Position:
    return Position(
        sample_kind=kind,
        seconds=seconds,
        seconds_median=median,
        m=m,
        matches_m=1 if matches_m is None else matches_m,
        rounds_missing=missing,
        areas=areas,
    )


def first_contact_position(
    areas: list[AreaDistribution],
    m: int,
    *,
    median: float | None = 9.05,
    matches_m: int | None = None,
) -> Position:
    """A first-contact sample point: no nominal seconds, a median instead."""
    return position(
        None,
        areas,
        m,
        kind="first_contact",
        median=median,
        matches_m=matches_m,
    )


def armed(m: int, bars: dict[int, int], unknown: int = 0) -> ArmedPlayers:
    return ArmedPlayers(
        m=m,
        rounds_unknown=unknown,
        counts=[ArmedCount(armed=count, n=n) for count, n in bars.items() if n],
    )


def armored(m: int, bars: dict[int, int], unknown: int = 0) -> ArmoredPlayers:
    return ArmoredPlayers(
        m=m,
        rounds_unknown=unknown,
        counts=[ArmoredCount(armored=count, n=n) for count, n in bars.items() if n],
    )


def counts(grenade_type: str, m: int, bars: dict[int, int]) -> UtilityCounts:
    return UtilityCounts(
        grenade_type=grenade_type,
        m=m,
        counts=[GrenadeCount(thrown=thrown, n=n) for thrown, n in bars.items() if n],
    )


def use(
    grenade_type: str,
    throw: str | None,
    detonate: str | None,
    *,
    n: int,
    m: int,
    throws: int | None = None,
    bucket: str = "0-5",
    source: str | None = "point_cloud",
) -> UtilityUse:
    return UtilityUse(
        grenade_type=grenade_type,
        throw_area=throw,
        detonate_area=detonate,
        area_source=source if detonate is not None else None,
        seconds_bucket=bucket,
        n=n,
        throws=throws if throws is not None else n,
        m=m,
    )


def deaths(
    *,
    first: dict[str | None, int] | None = None,
    rounds_missing: int = 0,
    median: float | None = None,
    kills: dict[str | None, int] | None = None,
) -> DeathReport:
    """The deaths part of the report.

    ``first`` is area -> rounds, ``kills`` area -> kills. The denominators
    are computed from the sums, because that is precisely the model's
    contract: the first-death distribution's ``m`` is rounds and the kill
    distribution's ``m`` is kills.

    ``rounds_missing`` has to be given so that ``m + rounds_missing`` is the
    round type's sample -- the model checks that. :func:`round_type` fills it
    in for you when no deaths part is given.
    """
    first = first or {}
    kills = kills or {}
    m = sum(first.values())
    total = sum(kills.values())
    return DeathReport(
        m=m,
        rounds_missing=rounds_missing,
        first_death_seconds_median=median,
        first_death_areas=[
            FirstDeathArea(area=area, n=n, m=m) for area, n in first.items() if n
        ],
        kills_total=total,
        kills=[KillArea(area=area, n=n, m=total) for area, n in kills.items() if n],
    )


def round_type(
    name: str,
    rounds: int,
    *,
    positions: list[Position] | None = None,
    utility: list[UtilityUse] | None = None,
    utility_counts: list[UtilityCounts] | None = None,
    players_armed: ArmedPlayers | None = None,
    players_armored: ArmoredPlayers | None = None,
    first_contact: list[FirstContactArea] | None = None,
    death_report: DeathReport | None = None,
    small_sample: bool | None = None,
    record: RoundRecord | None = None,
    demos: int = 1,
    matches: int | None = None,
    routes: list[RoundRoute] | None = None,
    route_patterns: list[RoutePattern] | None = None,
    area_route_patterns: list[RoutePattern] | None = None,
) -> RoundTypeReport:
    return RoundTypeReport(
        round_type=name,
        sample=sample(rounds, demos=demos, matches=matches),
        small_sample=rounds < SMALL_SAMPLE if small_sample is None else small_sample,
        # Every round lost unless the test says otherwise. Not a neutral
        # default: the model demands that the record cover the sample, so
        # SOME record has to be here, and a loss is the one value that cannot
        # be mistaken for the fixture making a point. A test about the record
        # passes its own.
        record=record if record is not None else RoundRecord(
            wins=0, losses=rounds, unknown=0
        ),
        positions=positions or [],
        utility=utility or [],
        utility_counts=utility_counts or [],
        players_armed=players_armed or armed(0, {}),
        players_armored=players_armored or armored(0, {}),
        first_contact=first_contact or [],
        # Without deaths every round is "ei omia kuolemia" -- and the model's
        # cross-check demands that the deaths cover the whole sample.
        deaths=(
            death_report
            if death_report is not None
            else deaths(rounds_missing=rounds)
        ),
        # A pistol block carries one route row per round and no other type
        # carries any (Story 4.11), so the default has to follow the name:
        # a fixture that is not about the route still has to satisfy the
        # model. The default rows have no steps -- the round that was over
        # before the first sample point, which is a real state and the
        # cheapest one that asserts nothing about a route.
        #
        # The demo id is a **fixed** one and deliberately not the map's: this
        # helper is called before ``map_report`` and cannot know the map's
        # demos, and a route whose demo the map does not list renders as the
        # bare id. That keeps the filler visibly filler in the goldens, and
        # it is the state
        # ``test_a_route_whose_demo_the_map_does_not_list_carries_the_id``
        # pins. A test about the heading passes its own ``routes``.
        routes=(
            routes
            if routes is not None
            else (
                [
                    RoundRoute(map_demo_id="Nuke_vs_a", round_no=n, won=False)
                    for n in range(1, rounds + 1)
                ]
                if name == ROUTE_ROUND_TYPE
                else []
            )
        ),
        route_patterns=route_patterns or [],
        area_route_patterns=area_route_patterns or [],
    )


def side(
    name: str,
    round_types: list[RoundTypeReport],
    *,
    demos: int = 1,
    matches: int | None = None,
) -> SideReport:
    """One side. ``demos`` is the demos its rounds come from.

    It has to be stated rather than inferred, and Story 4.9 is what made that
    matter: a match count is a **union** and not a sum, so the model holds
    each level to holding no more matches than its children hold between them
    (:func:`~pappascout.domain.report._check_matches_are_bounded`). A side
    left at one demo under a three-demo map is a report that cannot exist,
    and it used to build without complaint because demo counts are not
    compared at this level.
    """
    return SideReport(
        side=name,
        sample=sample(
            sum(rt.sample.rounds for rt in round_types),
            demos=demos,
            matches=matches,
        ),
        round_types=round_types,
    )


def hand_imported(*ids: str) -> list[PlayedMap]:
    """A map's demo list as a **hand-imported** archive gives it.

    The default for every fixture that says nothing about dates or
    opponents, and it is this archive's common case rather than a null
    object: measured 2026-09-24, two of the three teams in the developer's
    archive are entirely hand-imported demos and no row of theirs is in the
    match index. A fixture that wants the league case is claiming something,
    so it builds its rows itself and passes them as ``played``.
    """
    return [
        PlayedMap(map_demo_id=demo, indexed=False, played_on=None, opponent=None)
        for demo in ids
    ]


def named(*areas: str, flag: str | None = None) -> list[PlaceName]:
    """Each game area as a callout of its own name, with one ``flag`` --
    by default a certain one, the fixture's stand-in for a table that names
    every place as the game does, so every row prints its game name
    unmarked and the tests below measure what they are about."""
    return [
        PlaceName(area=area, callout=area, flag=flag, parts=[])
        for area in sorted(set(areas))
    ]


def map_report(
    name: str,
    sides: list[SideReport],
    *,
    demo_ids: list[str] | None = None,
    played: list[PlayedMap] | None = None,
    source: str = "map_demo_id",
    places: list[PlaceName] | None = None,
) -> MapReport:
    ids = (
        [entry.map_demo_id for entry in played]
        if played
        else (demo_ids or [DEMO_ID])
    )
    return MapReport(
        map_name=name,
        map_name_source=source,
        played_maps=played if played else hand_imported(*ids),
        sample=sample(
            sum(s.sample.rounds for s in sides),
            demos=len(ids),
            matches=max((s.sample.matches for s in sides), default=None),
        ),
        sides=sides,
        # Unless a test names them: every place the statistics count under,
        # each its own certain callout (:func:`named`).
        places=places if places is not None else named(*_statistic_places(sides)),
    )


def _with_anomaly_places(entry: MapReport, anomalies: list[Anomaly]) -> MapReport:
    """The map with a place for every game area its anomalies name, which
    the model requires (Story 4.15) -- each a certain callout of its own
    name, as :func:`named` gives, unless the test named it already."""
    listed = {place.area for place in entry.places}
    wanted = {
        area
        for anomaly in anomalies
        if anomaly.map_name == entry.map_name
        for area in [anomaly.area]
        + [
            name
            for rows in anomaly.rounds
            for point in rows.points
            for name in (*point.areas, *point.sources)
        ]
    }
    if wanted <= listed:
        return entry
    return MapReport(
        **{
            **dict(entry),
            "places": [*entry.places, *named(*(wanted - listed))],
        }
    )


def scan(**overrides) -> AnomalyScan:
    """The anomaly rules' coverage for the fixture.

    The default is **full coverage without blind spots**, because that is the
    state in which an empty anomaly chapter is a measured negative. Blind
    spots are built separately in the tests that concern them -- otherwise
    every other test would measure the warning's text by accident.
    """
    values: dict[str, object] = {
        "rules": ["ct_advance", "crunch", "stack"],
        "rules_deferred": [],
        "rounds_scanned": 2,
        "crunch_rounds": 1,
        "advance_rounds": 0,
        "stack_rounds": 1,
    }
    values.update(overrides)
    return AnomalyScan(**values)


def report(
    maps: list[MapReport] | None = None,
    *,
    anomalies: list[Anomaly] | None = None,
    scan_: AnomalyScan | None = None,
    missing_demos: list[MissingDemo] | None = None,
    unclassified: int = 0,
    unpaired: int = 0,
    thresholds_used: dict | None = None,
    classify_thresholds: dict | None = None,
    display_name: str = TEAM_NAME,
    display_name_source: str | None = None,
    name_alternatives: list[str] | None = None,
    roster: list[RosterEntry] | None = None,
    lineup_keys: list[str] | None = None,
    generated_at: datetime | None = None,
    roster_sample_: RosterSample | None = None,
    matches: int | None = None,
) -> Report:
    entries = maps or []
    rounds = sum(m.sample.rounds for m in entries)
    demos = sum(m.sample.demos for m in entries)
    # The source is the fixture's OWN parameter and not derived from the
    # name. Were it derived by the rule "name == id", the case ``_has_name``
    # is written for -- an observed name that happens to look like the id --
    # would never be exercised at all.
    source = display_name_source or (
        "team_key" if display_name == TEAM_KEY else "clan_name"
    )
    return Report(
        generated_at=generated_at or datetime(2026, 8, 30, 12, 0, tzinfo=UTC),
        tool_versions={"pappascout": "0.1.0"},
        team=TeamReport(
            key=TEAM_KEY,
            # The slug is derived from the display name, as ``aggregate``
            # derives it; the model guards this pair.
            slug=slugify(display_name) or slugify(TEAM_KEY),
            display_name=display_name,
            display_name_source=source,
            display_name_alternatives=list(name_alternatives or []),
            lineup_keys=list(lineup_keys or [TEAM_KEY]),
            roster=list(roster if roster is not None else DEFAULT_ROSTER),
            roster_source="lineups",
        ),
        sample=sample(rounds, demos=demos, matches=matches),
        # The roster breakdown defaults to **the same sample, wholly
        # unknown**, which is the archive's state for as long as ``select``
        # has not been run over it. The league and roster totals are equal,
        # which the model requires; a test that measures the split hands in
        # its own value.
        roster_sample=(
            roster_sample(rounds, demos=demos)
            if roster_sample_ is None
            else roster_sample_
        ),
        thresholds_used=(
            {
                "thresholds": {
                    "small_sample_rounds": SMALL_SAMPLE,
                    "team_identity_min_common": MIN_COMMON,
                    # The anomaly thresholds into the fixture, because the
                    # reading guide reads them from the report and does not
                    # invent them. The same numbers as in settings.toml.
                    "advance_t_share": 0.80,
                    "advance_area_min_observations_per_point": 5,
                    "advance_max_sample_s": 30.0,
                    "advance_min_players": 1,
                    "crunch_min_players": 2,
                    "crunch_min_sources": 2,
                    "crunch_lookback_s": 9.0,
                    "stack_min_players": 4,
                    "stack_max_areas": 2,
                    "stack_sample_s": 15.0,
                    "stack_group_margin": 1.25,
                    "stack_site_separation_min": 2.0,
                }
            }
            if thresholds_used is None
            else thresholds_used
        ),
        classify_thresholds=(
            {"full_equip_min": 4000}
            if classify_thresholds is None
            else classify_thresholds
        ),
        unpaired_detonations=unpaired,
        missing_demos=missing_demos or [],
        unclassified_rounds=unclassified,
        # The default is empty: the anomaly chapter exists even when there
        # are no anomalies, and that is exactly the background state of every
        # other test.
        anomalies=anomalies or [],
        anomaly_scan=scan_ if scan_ is not None else scan(),
        maps=[_with_anomaly_places(entry, anomalies or []) for entry in entries],
    )


def pistol_map() -> MapReport:
    """One map with a pistol round on both sides.

    The T-side block covers **every** kind of row the report can write: a
    time sample point, a first-contact sample point, grenade counts, the
    grenades' targets (both an observed and a derived area) and the armed
    count.
    """
    return map_report(
        "de_ancient",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        positions=[
                            position(
                                15.0,
                                [
                                    area("Middle", 1, {3: 1}),
                                    area("MainHall", 1, {2: 1}),
                                ],
                                1,
                            ),
                            first_contact_position([area("Middle", 1, {2: 1})], 1),
                        ],
                        utility_counts=[
                            counts("smoke", 1, {2: 1}),
                            counts("flashbang", 1, {2: 1}),
                        ],
                        utility=[
                            use("smoke", "TSpawn", "Middle", n=1, m=1),
                            use(
                                "flashbang",
                                "TSpawn",
                                "MainHall",
                                n=1,
                                m=1,
                                source="observed",
                            ),
                        ],
                        players_armed=armed(1, {0: 1}),
                        # The pistol round's whole plot on one row: 0 armed,
                        # 5 kevlars.
                        players_armored=armored(1, {5: 1}),
                    )
                ],
            ),
            side("CT", [round_type("pistol", 1)]),
        ],
    )


def default_map(rounds: int = 8) -> MapReport:
    """A map whose default block holds both a pattern and a single
    observation.
    """
    return map_report(
        "de_inferno",
        [
            side(
                "T",
                [
                    round_type(
                        "full",
                        rounds,
                        positions=[
                            position(
                                15.0,
                                [
                                    # A pattern: it repeats on 4 rounds.
                                    area("Apartments", rounds, {3: 4, 0: rounds - 4}),
                                    # A single one: 1 round, not a pattern.
                                    area("Banana", rounds, {2: 1, 0: rounds - 1}),
                                ],
                                rounds,
                            )
                        ],
                        utility_counts=[counts("smoke", rounds, {2: 5, 0: rounds - 5})],
                        utility=[
                            use("smoke", "TSpawn", "BombsiteB", n=4, m=rounds),
                            use("flashbang", "TSpawn", "Banana", n=1, m=rounds),
                        ],
                    )
                ],
            )
        ],
        demo_ids=["inferno_vs_ryhmarama"],
    )


def demo_map(
    demo_ids: list[str],
    *,
    name: str = "de_nuke",
    source: str = "map_demo_id",
) -> MapReport:
    """A map whose **demo ids** are the test's subject.

    The content is deliberately the smallest possible: these tests care about
    the map's heading and the traceability chapter's map row, not about the
    observation rows.
    """
    return map_report(
        name,
        [
            side(
                "T",
                [round_type("eco", 2, demos=len(demo_ids))],
                demos=len(demo_ids),
            )
        ],
        demo_ids=demo_ids,
        source=source,
    )


def unknown_map(demo_id: str = FACEIT_DEMO_ID) -> MapReport:
    """A map whose name was not recognised: **the name is the demo id**.

    This is how ``aggregate`` builds it (see
    :class:`~pappascout.domain.report.MapReport`): without an observation and
    without an inference from the pool, the name is the ``map_demo_id``
    itself and the source is ``unknown``. The fixture therefore does not
    imagine the situation but reproduces it.
    """
    return demo_map([demo_id], name=demo_id, source="unknown")


def missing_demo(demo_id: str = MISSING_DEMO_ID) -> MissingDemo:
    """A missing demo whose reason contains a command to run.

    The wording is ``aggregate``'s own (``stages/aggregate.py``): that
    command is precisely the reason the id stays on the body's row.
    """
    return MissingDemo(
        match=demo_id,
        reason=(
            "Kokoonpanotaulua (lineups.parquet) ei saatu luettua, joten ei "
            "tiedetä kuuluuko demo tälle joukkueelle. Aja parsinta uudelleen: "
            f"uv run pappascout parse {demo_id}"
        ),
    )


#: The pruning rules **as they are in ``settings.toml``** (Story 2.13). The
#: tests' default is production's default: if the fixture ran with pruning
#: switched off, the whole test set would describe a report nobody gets --
#: and every pruning fault would pass unnoticed.
#:
#: ``ReportSettings()`` and not hand-written values: that the defaults agree
#: with the settings file is ``test_settings``'s claim, and it is not written
#: out here a second time.
DEFAULT_PRUNING = ReportSettings()

#: Pruning entirely off. This story's most important test runs the report
#: with this and demands that the result is character for character the same
#: as before Story 2.13.
NO_PRUNING = ReportSettings(
    drop_saturated_equipment_lines=False,
    merge_equal_equipment_lines=False,
    skip_sample_seconds=[],
    max_utility_targets=0,
    max_kill_areas=0,
)


def render(entry: Report, settings: ReportSettings = DEFAULT_PRUNING) -> str:
    """The report with the round lists' paths -- as the stage writes it."""
    return render_report(entry, settings=settings, round_list_paths=ROUND_LISTS)


def view_of(
    entry: Report,
    settings: ReportSettings = DEFAULT_PRUNING,
    *,
    round_list_paths: tuple[str, ...] = (),
):
    """The view with the same pruning default as :func:`render`.

    A helper and not a direct ``build_view`` call, so that the default is in
    **one place** in the tests: written twice, one half of the test set could
    run with pruning on and the other with it off, and nothing would say
    which was which.
    """
    return build_view(
        entry, settings=settings, round_list_paths=round_list_paths
    )


def report_sections(text: str) -> list[tuple[str, str]]:
    """The report chapter by chapter: ``(heading, content without the heading
    line)``.

    The heading and the content separately, because the id exceptions fall in
    different places: a map chapter's **heading** can be a demo id (when the
    map's name was not recognised), but its content still has to be clean. As
    one string neither claim could be made.

    The first item is the document's start before any ``## `` heading, and
    its heading is the empty string: it holds the report's ``# `` title,
    which is just as much the body.
    """
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        if line.startswith("## "):
            sections.append((line[3:], []))
        else:
            sections[-1][1].append(line)
    return [(heading, "\n".join(lines)) for heading, lines in sections]


def side_of(view, side: str = "T"):
    """The first map's side by name, not by position.

    Since Story 4.12 the view lists the sides CT first (``SIDE_ORDER``), so
    ``sides[0]`` on a two-side map is the CT side; a test that means the T
    side says so.
    """
    return next(entry for entry in view.maps[0].sides if entry.side == side)


def section_text(text: str, heading: str) -> str:
    """One chapter's content. A missing chapter is an error, not an empty
    string.
    """
    for name, content in report_sections(text):
        if name == heading:
            return content
    raise AssertionError(f"the report has no chapter {heading!r}")


def summary_text(text: str) -> str:
    """The summary's content -- the part the reader reads first."""
    return section_text(text, "Yhteenveto")


def traceability_text(text: str) -> str:
    """The traceability chapter's content."""
    return section_text(text, TRACEABILITY_HEADING)


# --- The basic shape ------------------------------------------------------------


def test_report_has_the_structure_the_spec_asks_for() -> None:
    """Title, summary, map, buy class, side, the last three chapters.

    Since Story 4.12 the buy class is the section and the side heads the
    block inside it; the side's own sample is a row at the top of the map.
    """
    text = render(report([pistol_map()]))
    for expected in (
        f"# {TEAM_NAME} -- scouting-raportti",
        "## Yhteenveto",
        "## `de_ancient` -- 2 kierrosta, 1 demo 1 ottelussa",
        "- **CT-puoli:** 1 kierros 1 ottelussa",
        "- **T-puoli:** 1 kierros 1 ottelussa",
        "### Pistooli",
        "**CT-puoli** (1 kierros 1 ottelussa, voitettu 0-1)",
        "**T-puoli** (1 kierros 1 ottelussa, voitettu 0-1)",
        "## Kierrosliite",
        "## Lukuohje",
        f"## {TRACEABILITY_HEADING}",
    ):
        assert expected in text, expected


def test_report_ends_with_exactly_one_newline() -> None:
    text = render(report([pistol_map()]))
    assert text.endswith("\n")
    assert not text.endswith("\n\n")


def test_positions_utility_and_first_contact_are_bullets_not_paragraphs() -> None:
    """The product owner's analysis is bullets; the report is of the same
    shape.

    **Two shapes since Story 4.11 and not one**, and the difference is stated
    rather than absorbed into a looser pattern: an observation row is a
    bullet at the block's own level, and a pistol route adds rows that are a
    nested bullet (a starting group) or an indented continuation (``-> 4
    Control``). None of the three is a paragraph, which is what this test is
    about -- the report is read in the minutes before a match.

    So the assertion is split: **every** row is one of the three, and the
    observation rows in particular are still flush-left bullets. Written as
    one pattern over all of them, a row that lost its dash would pass as long
    as it happened to be indented.
    """
    text = render(report([pistol_map()]))
    # The T block, the one with observation rows (under ``### Pistooli``
    # since Story 4.12).
    body = text.split("**T-puoli** (1 kierros 1 ottelussa, voitettu 0-1)")[1]
    body = body.split("\n\n")[0]
    # The first line is the end of the heading ("-- pieni otanta"), not an
    # observation.
    rows = [row for row in body.splitlines()[1:] if row.strip()]
    assert rows, body
    assert all(
        row.startswith("- ") or row.lstrip().startswith(("- ", "-> "))
        for row in rows
    ), rows
    # The route rows are the ones the block opens with; everything after them
    # is an observation and is a bullet of the block's own level.
    observations = [row for row in rows if not row.startswith("  ")]
    assert all(row.startswith("- ") for row in observations), observations
    assert any("s: " in row for row in observations), observations


def test_areas_stay_in_english_and_text_is_finnish() -> None:
    """Callouts in English, the text in Finnish -- there is no translation
    layer.
    """
    text = render(report([pistol_map()]))
    assert "Middle 3" in text
    assert "MainHall 2" in text
    assert "kierroksesta" in text
    assert "utility:" in text


# --- The first-contact sample point ---------------------------------------------


def test_first_contact_position_is_labelled_by_its_median_not_by_zero_seconds() -> None:
    """First contact is not a time sample point and has no seconds.

    Without this test, removing the ``sample_kind`` guard would label every
    first-contact row as ``0 s`` and the median would vanish -- in every real
    report, without a single other claim noticing anything.
    """
    text = render(report([pistol_map()]))
    assert (
        "- ensikontakti (mediaani 9,1 s): "
        "Middle 2 (1/1 kierroksesta)" in text
    )
    assert "- 0 s:" not in text


def test_first_contact_without_a_median_is_still_labelled_first_contact() -> None:
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        positions=[
                            first_contact_position(
                                [area("Ramp", 1, {2: 1})], 1, median=None
                            )
                        ],
                    )
                ],
            )
        ],
    )
    text = render(report([entry]))
    assert "- ensikontakti: Ramp 2 (1/1 kierroksesta)" in text


def test_time_and_first_contact_positions_are_told_apart() -> None:
    """Two kinds of sample point in the same block get different labels."""
    view = view_of(report([pistol_map()]), round_list_paths=ROUND_LISTS)
    labels = [
        line.label
        for line in side_of(view).round_types[0].lines
        if line.label and ("s" in line.label or "ensikontakti" in line.label)
    ]
    assert "15 s" in labels
    assert any(label.startswith("ensikontakti") for label in labels)


# --- Every claim carries its sample ---------------------------------------------

#: One claim's sample as the template sets it.
_SAMPLE = re.compile(r" \(\d+/\d+ kierroksesta(?:, [^)]*)?\)")


#: The start of a map chapter's heading. **The name is a code span** (Story
#: 2.15, B1): it is free text the demo gave, and bare, a workshop map's name
#: broke the heading in the middle. A constant, because four test helpers
#: split the report at this point -- as four literals they would drift.
MAP_HEADING_START = "## `de_"


def observation_rows(text: str) -> list[str]:
    """The observation rows: the bullets that are not italic notes."""
    body = text.split(MAP_HEADING_START)[1].split("## Kierrosliite")[0]
    return [
        row
        for row in body.splitlines()
        if row.startswith("- ") and not row.startswith("- *")
    ]


def claim_segments(row: str) -> list[str]:
    """Split a row into claims by removing the samples.

    Returns the claims' texts without their samples. The note at the end of
    the row (``" -- ..."``) and the label at the start (``"- 15 s: "``) are
    cut off, so what is left is only the part every piece of which **has to**
    carry its sample.
    """
    part = row[2:]
    if " -- " in part:
        part = part.split(" -- ")[0]
    if ": " in part:
        part = part.split(": ", 1)[1]
    return _SAMPLE.sub("\x00", part).split("\x00")


def test_every_claim_on_every_line_carries_its_own_sample() -> None:
    """Spec-2-4's acceptance criterion word for word.

    The check is two-directional, because a bare "the row has a sample" would
    pass on a row that has three claims and a sample on only one:

    1. Every row **ends** in a sample, that is, the last claim has not been
       left without one.
    2. The pieces between the samples are whole claims and do not contain the
       separator ``", "`` -- if a claim were left without a sample, it would
       merge into its neighbour and the separator would stay inside the
       piece.
    """
    text = render(report([pistol_map(), default_map()]))
    rows = observation_rows(text)
    assert rows
    for row in rows:
        segments = claim_segments(row)
        if len(segments) == 1:
            # A row without claims is a bare note (a missing sample, say).
            assert "(" not in segments[0], row
            continue
        assert segments[-1] == "", row
        for index, segment in enumerate(segments[:-1]):
            text_only = segment[2:] if index else segment
            assert text_only, row
            assert ", " not in text_only, row


def test_the_number_of_samples_matches_the_number_of_claims() -> None:
    """The other direction of the same rule, counted from the view model.

    If one claim were left without a sample, the number of samples would be
    smaller than the number of claims -- regardless of where on the row it
    is.
    """
    entry = report([pistol_map(), default_map()])
    text = render(entry)
    view = view_of(entry, round_list_paths=ROUND_LISTS)
    claims = sum(
        len(line.claims)
        for map_view in view.maps
        for side_view in map_view.sides
        for round_view in side_view.round_types
        for line in round_view.lines
    )
    assert claims > 0
    assert len(re.findall(r"\(\d+/\d+ kierroksesta", text)) == claims


def test_sample_is_written_as_n_of_m_rounds() -> None:
    text = render(report([pistol_map()]))
    assert "Middle 3 (1/1 kierroksesta)" in text


# --- Filtered round types vs. protected ones ------------------------------------


def test_default_shows_only_repeating_patterns() -> None:
    """On full buys the broad lines are told, not the round-by-round."""
    text = render(report([default_map()]))
    assert "Apartments 3 (4/8 kierroksesta)" in text
    assert "Banana 2" not in text
    assert "vain toistuvat kuviot" in text


def test_default_says_how_many_observations_it_left_out() -> None:
    """The filtering is not silent: the number left out is written out."""
    text = render(report([default_map()]))
    assert re.search(
        r"toistuvat vähintään 3 kierroksella; \d+ harvinaisempaa havaintoa jäi pois",
        text,
    ), text


def one_block_report(round_type_name: str, rounds: int, **kwargs) -> Report:
    """A report of one map, one side and one round-type block.

    The block's round count is the second argument, because the pattern
    threshold is capped at it: a fixture that does not say the round count
    out loud says nothing about which threshold was used.
    """
    entry = round_type(round_type_name, rounds, **kwargs)
    return report([map_report("de_nuke", [side("T", [entry])])])


def test_a_saving_round_is_filtered_like_the_default() -> None:
    """``eco``, ``force`` and ``half`` are pattern types too (2026-09-11).

    They used to be written round by round, which in a block of a handful of
    rounds meant writing every single observation: in the real three-map
    report ``eco`` took 27 % of the body for 7 % of the rounds, and almost
    every row of a two-round block read ``(1/2 kierroksesta)`` -- one
    observation out of two, which is not a pattern.

    The fixture has four rounds, so the threshold is the report's own 3 and
    the cap does not come into it: the bar seen once goes and the bar seen
    three times stays.
    """
    for name in ("eco", "force", "half"):
        text = render(
            one_block_report(
                name,
                4,
                positions=[position(6.0, [area("Ramp", 4, {2: 3, 1: 1})], 4)],
            )
        )
        assert "Ramp 1 (1/4 kierroksesta)" not in text, name
        assert "Ramp 2 (3/4 kierroksesta)" in text, name
        assert "vain toistuvat kuviot" in text, name
        assert (
            "Vain kuviot, jotka toistuvat vähintään 3 kierroksella; "
            "1 harvinaisempaa havaintoa jäi pois."
        ) in text, name


def test_a_protected_round_type_shows_every_observation() -> None:
    """Pistol and anomaly are the round-by-round ones, and only they.

    The same fixture as above: on a protected type the bar seen once stays
    and no block claims to have filtered anything.
    """
    for name in ("pistol", "anomaly"):
        text = render(
            one_block_report(
                name,
                4,
                positions=[position(6.0, [area("Ramp", 4, {2: 3, 1: 1})], 4)],
            )
        )
        assert "Ramp 1 (1/4 kierroksesta)" in text, name
        assert "vain toistuvat kuviot" not in text, name
        assert "jäi pois" not in text, name


def test_every_round_type_is_either_filtered_or_protected() -> None:
    """There is no third state, and the gap is what this change closed.

    Until 2026-09-11 ``eco``, ``force`` and ``half`` were on neither list:
    not filtered, and not protected for any stated reason. A round type that
    falls between the two is written round by round by accident rather than
    by decision, and nothing in the code says so.
    """
    assert PATTERN_ROUND_TYPES | PROTECTED_ROUND_TYPES == set(ROUND_TYPES)
    assert not PATTERN_ROUND_TYPES & PROTECTED_ROUND_TYPES


def test_protected_round_types_never_claim_that_a_threshold_dropped_anything() -> None:
    """On a protected round type the threshold is 1, and no bar can fall
    below it.
    """
    text = render(report([pistol_map()]))
    assert "jäi pois" not in text
    assert "kynnyksen alta" not in text


# --- The threshold is capped at the block's round count (2026-09-11) ------------


@pytest.mark.parametrize(
    ("threshold", "rounds", "expected"),
    [
        (3, 2, 2),  # two rounds: only what happened in both
        (3, 3, 3),
        (3, 4, 3),  # the cap is inert as soon as the block is big enough
        (3, 6, 3),
        (3, 62, 3),  # the block that holds the data is untouched
        (3, 1, 1),  # nothing can repeat; the filter demands nothing
        (3, 0, 1),  # a floor, so that no block claims to filter at 0
        (None, 4, None),  # no threshold in the report -> no filtering
    ],
)
def test_the_threshold_is_capped_at_the_blocks_round_count(
    threshold: int | None, rounds: int, expected: int | None
) -> None:
    """A cap and not a proportion.

    "At least half the rounds" was the first proposal: at 62 rounds it would
    demand 31 and gut the one block that actually holds the data. The 62-row
    is in the table for precisely that reason -- it is the row a proportional
    rule would fail.
    """
    assert block_min_rounds(threshold, rounds) == expected


def test_a_two_round_block_keeps_only_what_happened_in_both_rounds() -> None:
    """The cap is what makes filtering a two-round block possible at all.

    At the report's uncapped threshold of 3 the block would empty; at the
    cap of 2 the observation made on both rounds stays and the one made on
    one round goes.
    """
    text = render(
        one_block_report(
            "eco",
            2,
            positions=[position(6.0, [area("Ramp", 2, {2: 1, 0: 1})], 2)],
            players_armed=armed(2, {1: 2}),
        )
    )
    assert "aseistettuja ostoajan lopussa: 1 (2/2 kierroksesta)" in text
    assert "Ramp 2 (1/2 kierroksesta)" not in text
    assert "Ramp 0 (1/2 kierroksesta)" not in text


def test_the_block_states_the_threshold_it_really_used() -> None:
    """A block that said "3" while filtering at 2 would be a false claim.

    The sentence states the number, so with the cap it has to be the capped
    number -- and the two wordings say which of the two rules produced it.
    """
    two = render(one_block_report("eco", 2, players_armed=armed(2, {1: 2})))
    assert "toistuvat kaikilla 2 kierroksella" in two
    assert "vähintään 3" not in two

    four = render(one_block_report("eco", 4, players_armed=armed(4, {1: 4})))
    assert "toistuvat vähintään 3 kierroksella" in four
    assert "kaikilla 4" not in four


def test_a_one_round_block_is_not_marked_as_filtered() -> None:
    """At a capped threshold of 1 the filter demands nothing.

    Every observation in a one-round block was made on every round of it, so
    marking the block "vain toistuvat kuviot" would claim a selection that
    was not made. The round count in the heading already says why.
    """
    text = render(
        one_block_report(
            "eco",
            1,
            positions=[position(6.0, [area("Ramp", 1, {2: 1})], 1)],
        )
    )
    assert "Ramp 2 (1/1 kierroksesta)" in text
    assert "vain toistuvat kuviot" not in text
    assert "toistuvat" not in text


def test_a_block_the_cap_empties_says_the_sample_was_too_small() -> None:
    """A bare heading is not an answer, and neither is a bare threshold.

    When the cap takes every row, the reason is not that the team did
    nothing repeatedly -- it is that two rounds cannot hold a repetition.
    The sentence says that, and it points at ``report.json`` so that the
    reader knows the observations still exist.
    """
    text = render(
        one_block_report(
            "eco",
            2,
            death_report=deaths(first={"Ramp": 1, "Palace": 1}),
        )
    )
    assert (
        "Yksikään havainto ei toistunut kaikilla 2 kierroksella: otanta on "
        "liian pieni, jotta mikään ehtisi toistua. Havainnot ovat "
        "report.jsonissa."
    ) in text


def test_a_block_with_no_observations_does_not_blame_the_threshold() -> None:
    """Nothing was offered to the threshold, so it took nothing.

    The branch used to ask whether the round type was filtered at all, which
    answers a different question: a ``full`` block with nothing in it was
    made to say that nothing passed the threshold.
    """
    text = render(one_block_report("full", 0))
    assert "Ei havaintoja tältä kierrostyypiltä." in text
    assert "Ei kuvioita, jotka ylittäisivät kynnyksen." not in text


def test_the_pattern_threshold_also_applies_to_counts_and_armed_players() -> None:
    """The threshold concerns every kind of row, not only the positions.

    When no bar repeats, the whole row is left out even from a large sample
    -- and that is intended: a scattered distribution is not a pattern. The
    ones left out are counted into the number the block gives.

    **The armour row is included**, because the threshold really bites on the
    ``full`` branches in particular and those are the report's most common.
    Without it, the armour row's filtering would be wholly untested: in every
    other test the round type is ``pistol`` or ``eco``, where ``min_n`` is 1.
    """
    scattered = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "full",
                        8,
                        # Eight rounds, eight different readings: nothing
                        # repeats three times.
                        players_armed=armed(8, dict.fromkeys(range(8), 1)),
                        players_armored=armored(8, dict.fromkeys(range(8), 1)),
                        utility_counts=[
                            counts("smoke", 8, dict.fromkeys(range(8), 1))
                        ],
                    )
                ],
            )
        ],
    )
    text = render(report([scattered]), NO_PRUNING)
    assert "aseistettuja ostoajan lopussa" not in text
    assert "panssaroituja ostoajan lopussa" not in text
    assert "utility:" not in text
    # 8 armed bars + 8 armour bars + 7 grenade bars (zero is not an
    # observation and therefore not something to drop).
    assert "23 harvinaisempaa havaintoa jäi pois" in text

    # **The same number with pruning** (Story 2.13, review round 1, item A):
    # the threshold's bookkeeping is a claim about the data and not a
    # presentation choice, so pruning does not touch it. The counters are
    # identical here, that is, rule 2 would merge the rows -- and if the
    # merging happened before the row builder, the number would be 15 and the
    # block would claim something different about the data from an unpruned
    # report.
    assert "23 harvinaisempaa havaintoa jäi pois" in render(report([scattered]))


def test_the_pattern_threshold_keeps_a_repeating_armored_bar() -> None:
    """The threshold must not eat a pattern that really repeats.

    A pair with the previous one: a bare "the row vanished" claim would pass
    on an implementation that always drops the armour row from a ``full``
    branch.
    """
    repeating = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "full",
                        8,
                        players_armored=armored(8, {5: 6, 4: 1, 3: 1}),
                    )
                ],
            )
        ],
    )
    text = render(report([repeating]))
    assert "panssaroituja ostoajan lopussa: 5 (6/8 kierroksesta)" in text
    assert "4 (1/8" not in text
    assert "2 harvinaisempaa havaintoa jäi pois" in text


def test_pattern_threshold_comes_from_the_report_not_from_code() -> None:
    """The threshold is read from ``thresholds_used``; without it nothing is
    filtered.
    """
    without = report([default_map()], thresholds_used={})
    assert pattern_min_rounds(without) is None
    text = render(without)
    assert "Banana 2 (1/8 kierroksesta)" in text
    assert "Toistumisen kynnystä ei ollut raportissa" in text


@pytest.mark.parametrize("value", [0, -1, "3", True, None])
def test_unusable_threshold_is_treated_as_missing(value: object) -> None:
    """An unusable threshold must not silently turn into a filter."""
    entry = report(
        [default_map()], thresholds_used={"thresholds": {"small_sample_rounds": value}}
    )
    assert pattern_min_rounds(entry) is None


# --- The I/O matrix -------------------------------------------------------------


def test_small_sample_is_marked_not_hidden() -> None:
    """A sample below the threshold is marked, but the observation still
    shows.
    """
    text = render(report([pistol_map()]))
    assert "### Pistooli" in text
    assert (
        "**T-puoli** (1 kierros 1 ottelussa, voitettu 0-1) -- pieni otanta"
        in text
    )
    assert "Middle 3" in text


def test_unknown_league_status_is_said_out_loud() -> None:
    """When no demo's kind is known, the summary says so."""
    text = render(report([pistol_map()]))
    assert "**Liigatieto:**" in text
    assert "tuntematon" in text


def in_league(entry: Report) -> Report:
    """Move the report's whole sample from the ``unknown`` bucket into the
    ``league`` bucket.

    The bucket is in the structure at every level, and the model checks the
    sums **one bucket at a time**, so changing the top level alone will not
    do. The round trip through the model (``model_dump`` ->
    ``model_validate``) also makes sure that the report survives
    serialisation -- which is exactly what ``render`` does when it reads
    ``report.json``.
    """
    data = entry.model_dump(mode="json")

    def swap(node: object) -> None:
        if isinstance(node, dict):
            if {"league", "other", "unknown"} <= set(node):
                node["league"] = node["unknown"]
                node["unknown"] = {"demos": 0, "rounds": 0}
            for value in node.values():
                swap(value)
        elif isinstance(node, list):
            for value in node:
                swap(value)

    swap(data)
    return Report.model_validate(data)


def test_confirmed_league_demos_do_not_trigger_the_warning() -> None:
    entry = in_league(report([pistol_map()]))
    assert entry.sample.league.demos == 1
    assert "**Liigatieto:**" not in render(entry)


# --- Roster class (Story 3.9) ---------------------------------------------------


def three_demo_report(rounds: int = 6) -> Report:
    """A report of one map played across three demos.

    Three, because the roster split needs at least two known demos plus an
    unknown one before the line can be read wrong: with one demo every bucket
    count is either 0 or the total.
    """
    return report(
        [
            map_report(
                "de_nuke",
                [side("T", [round_type("full", rounds, demos=3)], demos=3)],
                demo_ids=["Nuke_vs_a", "Nuke_vs_b", "Nuke_vs_c"],
            )
        ]
    )


def with_roster(entry: Report, buckets: dict[str, tuple[int, int]]) -> Report:
    """Replace the report's roster breakdown. ``bucket -> (demos, rounds)``.

    Missing buckets are zero. The model requires the roster totals to equal
    the league totals, so a test that gets the arithmetic wrong fails at
    construction instead of in an assertion about text. The round trip through
    ``model_dump`` -> ``model_validate`` is the one ``render`` does when it
    reads ``report.json``.
    """
    filled = {
        name: {
            "demos": buckets.get(name, (0, 0))[0],
            "rounds": buckets.get(name, (0, 0))[1],
        }
        for name in ("full", "partial", "unknown")
    }
    data = entry.model_dump(mode="json")
    data["roster_sample"] = {
        "demos": sum(b["demos"] for b in filled.values()),
        "rounds": sum(b["rounds"] for b in filled.values()),
        **filled,
    }
    return Report.model_validate(data)


#: The whole sentence for the unknown case, asserted as one string.
#:
#: A prefix assertion would let the half that carries the information -- which
#: bucket the demos went into, and that the split is therefore absent -- be
#: deleted while both this test and ``GOLDEN`` were updated to match.
UNKNOWN_ROSTER_ROW = (
    "- **Rosteriluokka:** yhdenkään demon rosteriluokkaa ei ole vahvistettu: "
    "kaikki ovat lokerossa tuntematon, eikä otanta erottele 5/5- ja "
    "4/5-karttoja"
)


def test_an_unknown_roster_class_is_said_once_without_a_zero_split() -> None:
    """While ``select`` has not been run over the archive: zeros are not news."""
    text = render(three_demo_report())
    assert UNKNOWN_ROSTER_ROW in text
    assert "5/5: 0 demoa" not in text
    assert text.count("**Rosteriluokka:**") == 1


def test_both_roster_classes_are_reported_with_demo_and_round_counts() -> None:
    """AC: with demos classified ``5/5`` and ``4/5``, the summary says both."""
    text = render(
        with_roster(
            three_demo_report(),
            {"full": (1, 3), "partial": (2, 3)},
        )
    )
    assert (
        "**Rosteriluokka:** 5/5: 1 demo / 3 kierrosta, "
        "4/5: 2 demoa / 3 kierrosta, tuntematon: 0 demoa / 0 kierrosta"
    ) in text
    assert "yhdenkään demon rosteriluokkaa" not in text


def test_a_partly_known_roster_class_keeps_the_unknown_bucket() -> None:
    """I/O matrix: one ``5/5`` and two unknown -- the split is still shown."""
    text = render(
        with_roster(three_demo_report(), {"full": (1, 2), "unknown": (2, 4)})
    )
    assert (
        "**Rosteriluokka:** 5/5: 1 demo / 2 kierrosta, "
        "4/5: 0 demoa / 0 kierrosta, tuntematon: 2 demoa / 4 kierrosta"
    ) in text


def test_the_roster_line_scales_with_the_data() -> None:
    """The counts are read from the report; a hardcoded line would not move."""
    few = render(with_roster(three_demo_report(), {"full": (1, 1), "partial": (2, 5)}))
    many = render(
        with_roster(three_demo_report(12), {"full": (2, 9), "partial": (1, 3)})
    )
    assert "5/5: 1 demo / 1 kierros, 4/5: 2 demoa / 5 kierrosta" in few
    assert "5/5: 2 demoa / 9 kierrosta, 4/5: 1 demo / 3 kierrosta" in many


def test_a_wholly_partial_roster_is_reported_and_not_called_unknown() -> None:
    """Every classified map played with a stand-in -- the weakest evidence.

    This is the case the story exists for: the observation is weaker and
    therefore has to be *said*. A branch that asked only about ``full``
    would print "yhdenkään demon rosteriluokkaa ei ole vahvistettu" over
    measured ``4/5`` numbers.
    """
    text = render(with_roster(three_demo_report(), {"partial": (3, 6)}))
    assert (
        "**Rosteriluokka:** 5/5: 0 demoa / 0 kierrosta, "
        "4/5: 3 demoa / 6 kierrosta"
    ) in text
    assert "yhdenkään demon rosteriluokkaa" not in text


def test_the_partial_gloss_is_absent_when_no_demo_is_partial() -> None:
    """A notation the row's own numbers do not use sends the reader looking."""
    text = render(with_roster(three_demo_report(), {"full": (3, 6)}))
    assert "5/5: 3 demoa / 6 kierrosta" in text
    assert "vakirosterin ulkopuolelta" not in text


def test_neither_breakdown_note_speaks_of_demos_that_are_not_there() -> None:
    """Item 7: an empty sample has no demos to make a claim about.

    Both notes are claims about the demos in the sample. With none in it, the
    ``Otanta`` row already says ``0 demoa`` and the empty-data note says the
    rest, so the two rows stay silent -- and they stay silent *together*, or
    the reader learns to trust one and not the other.
    """
    text = render(report([]))
    assert "Aineistoa ei ole" in text
    assert "**Rosteriluokka:**" not in text
    assert "**Liigatieto:**" not in text


def test_the_roster_line_says_what_a_partial_class_means() -> None:
    """``4/5`` is a notation the reader cannot interpret without a gloss."""
    text = render(with_roster(three_demo_report(), {"full": (2, 4), "partial": (1, 2)}))
    assert "yksi pelaaja oli vakirosterin ulkopuolelta" in text


def test_missing_demos_get_their_own_section_with_reasons() -> None:
    text = render(
        report(
            [pistol_map()],
            missing_demos=[MissingDemo(match="Nuke_vs_imuaijat", reason="ei parsittu")],
        )
    )
    assert "## Puuttuvat demot" in text
    assert "Nuke_vs_imuaijat" in text
    assert "ei parsittu" in text


def test_unclassified_rounds_are_mentioned_in_the_summary() -> None:
    text = render(report([pistol_map()], unclassified=4))
    assert "**Luokittelemattomat:**" in text
    assert "4 kierrosta" in text


def test_unpaired_detonations_are_mentioned_in_the_summary() -> None:
    text = render(report([pistol_map()], unpaired=7))
    assert "**Parittomat räjähdykset:**" in text
    assert "7 kpl" in text


def test_a_round_type_that_does_not_exist_gets_no_empty_heading() -> None:
    """A map without a force: the heading is not written empty.

    Since Story 4.12 a round type is a section heading (``### Force``), so
    that is what must be absent; the block heading names the side. The
    pistol section is asserted present so the absence is not vacuous.
    """
    text = render(report([pistol_map()]))
    assert "### Pistooli" in text
    assert "### Force" not in text
    assert "### Eco" not in text


def test_a_round_type_without_observations_says_so_rather_than_going_silent() -> None:
    """A round type without observations and a block the threshold ate are
    different things.

    The number of rounds is itself an observation: if there are rounds, the
    team either lost players or did not, and both are told. "No observations"
    is therefore reserved for a block that has no rounds at all -- otherwise
    it would claim ignorance in a situation about which something is known.
    """
    nothing = map_report(
        "de_nuke",
        [side("T", [round_type("eco", 0)])],
    )
    assert "Ei havaintoja tältä kierrostyypiltä." in render(report([nothing]))

    # The same block with its rounds says that nobody died -- and does not
    # claim to be without observations.
    played = map_report("de_nuke", [side("T", [round_type("eco", 4)])])
    text = render(report([played]))
    assert "ei omia kuolemia 4 kierroksella" in text
    assert "Ei havaintoja tältä kierrostyypiltä." not in text

    # On full buys the filtering rule is still told, even when the block has
    # a row.
    default = map_report("de_nuke", [side("T", [round_type("full", 8)])])
    assert "Vain kuviot, jotka toistuvat vähintään 3 kierroksella" in render(
        report([default])
    )


def test_a_side_without_round_types_is_not_a_bare_heading() -> None:
    """Since Story 4.12 the side is a row at the top of the map chapter, and
    its note stands directly under that row."""
    entry = map_report("de_nuke", [side("CT", [])])
    text = render(report([entry]))
    row = next(line for line in text.splitlines() if line.startswith("- **CT-"))
    after = text.split(row + "\n", 1)[1]
    assert after.startswith("  - *Ei yhtään luokiteltua kierrostyyppiä"), after


def test_a_map_without_sides_is_not_a_bare_heading() -> None:
    entry = map_report("de_nuke", [])
    text = render(report([entry]))
    assert "## `de_nuke`" in text
    assert "Ei havaintoja kummaltakaan puolelta" in text


def test_area_without_a_name_is_named_and_explained() -> None:
    """``area = null`` is an unknown area, and the absence of coordinates is
    stated.
    """
    unknown = map_report(
        "de_anubis",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        positions=[position(6.0, [area(None, 1, {4: 1})], 1)],
                    )
                ],
            )
        ],
    )
    text = render(report([unknown]))
    assert f"{UNKNOWN_AREA} 4 (1/1 kierroksesta)" in text
    assert "Koordinaatteja ei ole report.jsonissa" in text


def test_the_unknown_area_note_is_absent_when_every_area_is_known() -> None:
    assert "Koordinaatteja ei ole" not in render(report([pistol_map()]))


def test_empty_report_still_writes_a_summary_and_says_there_is_no_data() -> None:
    """An empty report: the summary is written, and the absence of data is
    stated.
    """
    text = render(report([]))
    assert "## Yhteenveto" in text
    assert "Aineistoa ei ole" in text
    # Two claims and not one: the protected heading (``## `de_``) is the one
    # this version sets, but the unprotected one (``## de_``) is absent too
    # -- otherwise the test would pass on a report in which the protection
    # has been forgotten.
    assert MAP_HEADING_START not in text
    assert "## de_" not in text


def test_unknown_map_name_is_flagged_in_the_heading() -> None:
    entry = map_report(
        "1-uuid-1-1",
        [side("T", [round_type("pistol", 1)])],
        demo_ids=["1-uuid-1-1"],
        source="unknown",
    )
    assert "kartan nimeä ei tunnistettu" in render(report([entry]))


@pytest.mark.parametrize("source", ["demo_header", "map_demo_id"])
def test_a_known_map_name_is_not_flagged(source: str) -> None:
    """The mark belongs only to the source ``unknown`` (Story 2.11).

    ``demo_header`` is an observation from the demo's header and
    ``map_demo_id`` an inference from the id; both are recognised names. A
    condition that lists the known sources would silently make every new
    source "unknown".
    """
    entry = map_report(
        "de_ancient",
        [side("T", [round_type("pistol", 1)])],
        source=source,
    )
    text = render(report([entry]))
    assert "kartan nimeä ei tunnistettu" not in text
    assert "de_ancient" in text


def test_missing_sample_point_is_reported_not_dropped() -> None:
    """45 s is missing from a round that was decided earlier -- the
    difference is written out.
    """
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "eco",
                        4,
                        positions=[
                            position(45.0, [area("Ramp", 3, {1: 3})], 3, missing=1)
                        ],
                    )
                ],
            )
        ],
    )
    assert "näyte puuttuu 1 kierrokselta" in render(report([entry]))


# --- Utility --------------------------------------------------------------------


def test_grenade_counts_answer_how_many_were_thrown() -> None:
    """The target analysis's line *"2 savua 2 valoo"*."""
    text = render(report([pistol_map()]))
    assert "savu 2 kpl (1/1 kierroksesta)" in text
    assert "valo 2 kpl (1/1 kierroksesta)" in text


def test_grenade_uses_answer_where_it_went() -> None:
    """The target analysis's line *"T-spawnista CT-savu B sitelle"*."""
    text = render(report([pistol_map()]))
    assert "savu: TSpawn -> Middle (arvio) 0-5 s (1/1 kierroksesta)" in text


def test_only_a_derived_area_is_marked_as_an_estimate() -> None:
    """An observed area is an observation and must not be marked an estimate.

    The fixture has both directions: the smoke's detonation area is derived
    (``point_cloud``) and the flash's observed (``observed``). Without the
    observed case, removing the condition would mark **every** area an
    estimate, and the reading guide would claim the observations to be
    estimates -- without a single claim failing.
    """
    text = render(report([pistol_map()]))
    assert "savu: TSpawn -> Middle (arvio)" in text
    assert "valo: TSpawn -> MainHall 0-5 s" in text
    assert "MainHall (arvio)" not in text


def test_the_estimate_note_appears_only_when_something_was_estimated() -> None:
    observed_only = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        utility=[
                            use("smoke", "TSpawn", "Ramp", n=1, m=1, source="observed")
                        ],
                    )
                ],
            )
        ],
    )
    text = render(report([observed_only]))
    assert "(arvio)" not in text
    # The bare word "pistepilvestä" can no longer be searched for: since
    # Story 2.14 the stack's site groups are read from it too, and that
    # explanation is always written. The claim concerns the detonation area's
    # estimate in particular, so it is searched for in that sentence of its
    # own.
    assert "alue on luettu demon pistepilvestä" not in text


def test_estimated_detonation_area_is_marked_and_explained() -> None:
    text = render(report([pistol_map()]))
    assert "(arvio)" in text
    assert "alue on luettu demon pistepilvestä" in text


def test_throws_are_reported_when_they_outnumber_the_rounds() -> None:
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        utility=[use("flashbang", "TSpawn", None, n=1, m=1, throws=2)],
                    )
                ],
            )
        ],
    )
    assert "2 heittoa" in render(report([entry]))


def test_one_line_per_grenade_type_not_per_throw() -> None:
    """Five smoke rows would take five rows to say one thing."""
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        utility=[
                            use("smoke", "TSpawn", "BombsiteA", n=1, m=1),
                            use("smoke", "TSpawn", "BombsiteB", n=1, m=1),
                        ],
                    )
                ],
            )
        ],
    )
    text = render(report([entry]))
    assert len([row for row in text.splitlines() if row.startswith("- savu:")]) == 1
    assert "BombsiteA" in text
    assert "BombsiteB" in text


@pytest.mark.parametrize(
    "bucket,expected,unexpected",
    [
        ("10-20", "10-20 s", None),
        (UTILITY_BUCKET_ALL, None, "kaikki s"),
        (UTILITY_BUCKET_UNKNOWN, "(heittoaika tuntematon)", "tuntematon s"),
    ],
)
def test_special_bucket_names_are_not_glued_to_the_word_seconds(
    bucket: str, expected: str | None, unexpected: str | None
) -> None:
    """``kaikki`` ("all") and ``tuntematon`` ("unknown") are not time
    intervals.
    """
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        utility=[
                            use("smoke", "TSpawn", "Ramp", n=1, m=1, bucket=bucket)
                        ],
                    )
                ],
            )
        ],
    )
    text = render(report([entry]))
    if expected is not None:
        assert expected in text
    if unexpected is not None:
        assert unexpected not in text


def test_finnish_names_cover_every_grenade_type_the_parser_knows() -> None:
    """A new grenade type must be left neither without a name nor without a
    place in the order.
    """
    from pappascout.adapters.demo_parser import FIRE_ITEM_TYPES, GRENADE_TYPES

    known = set(GRENADE_TYPES.values()) | set(FIRE_ITEM_TYPES.values())
    assert known <= set(GRENADE_TYPE_FI)
    assert known <= set(GRENADE_ORDER)


# --- The armed count ------------------------------------------------------------


def test_armed_players_are_shown_with_the_caveat_that_they_are_not_kevlar() -> None:
    """The counter is "armour AND an upgraded weapon" -- it is not the number
    of kevlars.
    """
    text = render(report([pistol_map()]))
    assert "aseistettuja ostoajan lopussa: 0 (1/1 kierroksesta)" in text
    assert "kevlarien määrän" in text


def test_the_kevlar_caveat_is_absent_when_no_armed_line_was_written() -> None:
    entry = map_report("de_nuke", [side("T", [round_type("pistol", 1)])])
    assert "kevlarien määrä" not in render(report([entry]))


def test_an_armed_line_alone_still_gets_its_own_definition() -> None:
    """The armed row alone: the explanation is its own and not the pair's.

    The third branch of :func:`_player_counter_legend`. Without this test a
    lone armed row could be left without a definition or get a sentence that
    speaks of an armour row that is not in the report.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("pistol", 1, players_armed=armed(1, {0: 1}))])],
    )
    text = render(report([entry]))
    assert "Aseistettu = panssari JA parannettu ase" in text
    assert "panssaroitu = panssari, aseesta riippumatta" not in text


def test_rounds_without_an_inventory_reading_are_reported() -> None:
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("eco", 4, players_armed=armed(3, {0: 3}, unknown=1))])],
    )
    assert "havainto puuttuu 1 kierrokselta" in render(report([entry]))


# --- The armour count (Story 2.8) -----------------------------------------------


def test_the_armored_line_reads_the_product_owners_five_kevlars() -> None:
    """*"5 kevlaria"*: the armour row is in the report as a row of its own
    with its samples.
    """
    text = render(report([pistol_map()]))
    assert "panssaroituja ostoajan lopussa: 5 (1/1 kierroksesta)" in text


def test_the_two_counters_stand_side_by_side_and_differ() -> None:
    """Both rows in the same block with different numbers -- that difference
    is the observation.

    Without this test an implementation that renders the same distribution
    twice would pass every other claim.
    """
    view = view_of(report([pistol_map()]))
    lines = {
        line.label: tuple(claim.text for claim in line.claims)
        for line in side_of(view).round_types[0].lines
    }
    assert lines["aseistettuja ostoajan lopussa"] == ("0",)
    assert lines["panssaroituja ostoajan lopussa"] == ("5",)


def test_the_armored_line_follows_the_armed_line() -> None:
    """The order is part of the observation: the rows are read as a pair."""
    view = view_of(report([pistol_map()]))
    labels = [line.label for line in side_of(view).round_types[0].lines]
    assert (
        labels.index("panssaroituja ostoajan lopussa")
        == labels.index("aseistettuja ostoajan lopussa") + 1
    )


def test_the_legend_explains_the_two_counters_as_one_nested_pair() -> None:
    """The explanation is **one paragraph**, because the numbers are nested.

    Two separate sentences would leave "aseistettuja 0" and "panssaroituja 5"
    as two loose numbers. The reading guide has to state the subset relation,
    the shared tick and the shared divisor, because the rows' difference
    comes about from them.
    """
    text = render(report([pistol_map()]))
    assert "aseistetut ovat panssaroitujen osajoukko" in text
    assert "samalta tickiltä samasta pelaajajoukosta" in text
    assert "jakaja on sama" in text


def test_the_legend_says_the_counters_are_holdings_not_purchases() -> None:
    """Armour survives the round, so the number is not a buy observation.

    The exception is the pistol round, and that is exactly what saves the row
    *"5 kevlaria"*. Both halves belong in the reading guide: without the
    first the reader reads every eco as a purchase, without the second he
    doubts the pistol round too.
    """
    text = render(report([pistol_map()]))
    assert "hallussapitoa eivätkä ostoja" in text
    assert "Poikkeus on pistoolikierros" in text


def test_the_armored_line_alone_still_gets_its_own_definition() -> None:
    """The armour row alone: the explanation must not speak of the armed."""
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("pistol", 1, players_armored=armored(1, {5: 1}))])],
    )
    text = render(report([entry]))
    assert "Panssaroitu = panssari ostoajan lopussa, aseesta riippumatta" in text
    assert "Aseistettu = panssari JA parannettu ase" not in text


def test_the_armored_legend_is_absent_when_no_armored_line_was_written() -> None:
    entry = map_report("de_nuke", [side("T", [round_type("pistol", 1)])])
    assert "aseesta riippumatta" not in render(report([entry]))


def test_the_ancient_ct_row_reads_no_kevlars() -> None:
    """*"Kitit ja duelit takaboksille piiloon (ei kevuja)"*: 1/5 kevlars."""
    entry = map_report(
        "de_ancient",
        [side("CT", [round_type("pistol", 1, players_armored=armored(1, {1: 1}))])],
    )
    assert "panssaroituja ostoajan lopussa: 1 (1/1 kierroksesta)" in render(
        report([entry])
    )


def test_a_wholly_unreadable_armor_observation_still_gets_a_line() -> None:
    """``m=0, rounds_unknown=n``: the row is written although there are no
    claims.

    Without the row the reader could not tell the branch "nobody had armour"
    (which would show as a zero) from the branch "the armour could not be
    read" (which would simply be missing) -- and preserving that difference
    is exactly why this column exists. The row is a bare label and a note,
    the same shape as on a round type without deaths.
    """
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [round_type("eco", 4, players_armored=armored(0, {}, unknown=4))],
            )
        ],
    )
    view = view_of(report([entry]))
    lines = [
        line
        for line in view.maps[0].sides[0].round_types[0].lines
        if line.label == "panssaroituja ostoajan lopussa"
    ]

    assert len(lines) == 1
    assert lines[0].claims == ()
    assert lines[0].note == "havainto puuttuu 4 kierrokselta"


def test_a_wholly_unreadable_armed_observation_still_gets_a_line() -> None:
    """The same branch on the armed row -- it was unverified even before
    this.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("eco", 4, players_armed=armed(0, {}, unknown=4))])],
    )
    view = view_of(report([entry]))
    lines = [
        line
        for line in view.maps[0].sides[0].round_types[0].lines
        if line.label == "aseistettuja ostoajan lopussa"
    ]

    assert len(lines) == 1
    assert lines[0].claims == ()
    assert lines[0].note == "havainto puuttuu 4 kierrokselta"


def test_a_note_only_counter_line_still_gets_its_legend() -> None:
    """A label without a definition would be worse than a missing row.

    The flag is raised by the row being written and not by the existence of
    claims: the row "panssaroituja ostoajan lopussa: havainto puuttuu 4
    kierrokselta" is as new a concept to the reader as a row with claims.
    """
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [round_type("eco", 4, players_armored=armored(0, {}, unknown=4))],
            )
        ],
    )
    text = render(report([entry]))
    assert "panssaroituja ostoajan lopussa" in text
    assert "Panssaroitu = panssari ostoajan lopussa, aseesta riippumatta" in text


def test_rounds_without_an_armor_reading_are_reported() -> None:
    """A missing observation is said out loud -- it is not zero kevlars."""
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [round_type("eco", 4, players_armored=armored(3, {0: 3}, unknown=1))],
            )
        ],
    )
    assert "havainto puuttuu 1 kierrokselta" in render(report([entry]))


# --- First contact's presence list ----------------------------------------------


def test_presence_only_first_contact_areas_are_not_lost() -> None:
    """A presence without a corresponding distribution row is written on a
    row of its own.

    The report shows first contact from the sample point, because that is a
    superset. The assumption must not be left an assumption: if the
    aggregation produced an area only into the presence list, the observation
    would otherwise vanish without a trace.
    """
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        positions=[first_contact_position([area("Ramp", 1, {2: 1})], 1)],
                        first_contact=[
                            FirstContactArea(
                                area="Ramp",
                                n=1,
                                m=1,
                                matches=1,
                                matches_m=1,
                                newest=None,
                            ),
                            FirstContactArea(
                                area="Heaven",
                                n=1,
                                m=1,
                                matches=1,
                                matches_m=1,
                                newest=None,
                            ),
                        ],
                    )
                ],
            )
        ],
    )
    text = render(report([entry]))
    assert (
        "ensikontakti, vain läsnäolo: Heaven (1/1 kierroksesta)"
        in text
    )
    # Ramp is in the distribution already, so it is not repeated.
    assert text.count("Ramp") == 1


def test_no_presence_line_when_the_distribution_covers_everything() -> None:
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "pistol",
                        1,
                        positions=[first_contact_position([area("Ramp", 1, {2: 1})], 1)],
                        first_contact=[
                            FirstContactArea(
                                area="Ramp",
                                n=1,
                                m=1,
                                matches=1,
                                matches_m=1,
                                newest=None,
                            )
                        ],
                    )
                ],
            )
        ],
    )
    assert "vain läsnäolo" not in render(report([entry]))


# --- The summary's readability --------------------------------------------------


def test_a_team_without_a_name_says_so_instead_of_repeating_the_hash() -> None:
    """The source ``team_key`` means that no name was observed.

    No digest is written into the title in the name's place: it would read as
    if the team were named that. Story 2.12: neither is the digest written on
    the summary's row -- the body states the absence **with its reason** and
    says where the id is to be found, and the id itself is in the
    traceability chapter.
    """
    entry = report(
        [pistol_map()], display_name=TEAM_KEY, display_name_source="team_key"
    )
    text = render(entry)
    summary = summary_text(text)

    assert text.startswith("# Scouting-raportti -- joukkueen nimi ei tiedossa")
    assert "nimi ei ole tiedossa." in summary
    assert "team_clan_name" in summary
    assert TEAM_KEY not in summary
    # The row also says where the id is to be found: for a nameless team it
    # is all the reader has.
    assert TRACEABILITY_HEADING in summary
    assert f"**Joukkueen tunniste:** `{TEAM_KEY}`" in traceability_text(text)


def test_an_observed_name_that_looks_like_the_key_is_still_a_name() -> None:
    """The source settles it, not a comparison with the id (``_has_name``).

    This is the one case ``_has_name`` exists for: a team's clan name can
    look exactly like its own id, and a rule based on comparison would then
    claim the observation was missing -- that is, it would hide a name read
    from the demo.
    """
    entry = report(
        [pistol_map()], display_name=TEAM_KEY, display_name_source="clan_name"
    )
    text = render(entry)
    assert text.startswith(f"# {TEAM_KEY} -- scouting-raportti")
    assert "nimi ei ole tiedossa" not in text
    assert f"- **Joukkue:** {TEAM_KEY}" in text


def test_a_name_with_markdown_characters_cannot_break_the_report() -> None:
    """A string the demo gave must not turn into structure (P1).

    Every one of Markdown's structural characters occurs in CS2 names. The
    escaping is done at presentation time, not in the data: ``report.json``
    keeps the observation as it is.
    """
    entry = report(
        [pistol_map()],
        display_name="*|LOL|*",
        display_name_source="clan_name",
        name_alternatives=["<b>hax</b>"],
        roster=[RosterEntry(player_id="1", display_name="a_b  c" + chr(10) + "d")],
    )
    text = render(entry)

    assert text.startswith("# " + chr(92) + "*" + chr(92) + "|LOL" + chr(92) + "|" + chr(92) + "*")
    assert chr(92) + "<b" + chr(92) + ">hax" in text
    # A newline and runs of spaces are cleaned up visibly. The name is in the
    # summary on its own and in the traceability chapter as its id's label
    # after the ordinal, so the same escaping has to be verified in both.
    assert "a" + chr(92) + "_b c d" in summary_text(text)
    assert "**1. a" + chr(92) + "_b c d:** `1`" in traceability_text(text)
    # The model itself keeps the observation as it is.
    assert entry.team.display_name == "*|LOL|*"


def test_a_known_team_name_is_used_in_the_title() -> None:
    """The name into the title and the summary **without the id** (Story
    2.12).
    """
    text = render(report([pistol_map()]))

    assert text.startswith(f"# {TEAM_NAME} -- scouting-raportti")
    assert f"- **Joukkue:** {TEAM_NAME}" in summary_text(text)
    assert TEAM_KEY not in summary_text(text)
    assert f"**Joukkueen tunniste:** `{TEAM_KEY}`" in traceability_text(text)


def test_the_roster_speaks_names_and_the_chapter_carries_the_ids() -> None:
    """The summary in names, the traceability chapter in name -> SteamID64
    pairs.

    Story 2.6 wrote both on the same row. The rationale did not turn false --
    the id is still the only traceable value -- but the place changed: seven
    17-digit numbers beside the names make the body's row a list that is not
    read in the rush before a match.
    """
    text = render(report([pistol_map()], roster=STEAM_ROSTER))
    summary = summary_text(text)
    traceability = traceability_text(text)

    expected = f"- **Rosteri:** {len(STEAM_ROSTER)} pelaajaa "
    assert expected + "(havaittu demoista): " in summary
    for index, player in enumerate(STEAM_ROSTER, start=1):
        assert player.display_name in summary
        assert player.player_id not in summary
        assert (
            f"**{index}. {player.display_name}:** `{player.player_id}`"
            in traceability
        )


def test_a_player_without_a_name_keeps_the_row_and_says_the_name_is_missing() -> None:
    """A nameless player does not vanish: the count matches and the id is in
    its own chapter.

    Three claims together, because they are the same rule: a silently dropped
    player would shrink the roster, a nameless place on the row would make
    him nameless by accident, and without the traceability chapter's row his
    id would vanish from the report entirely.
    """
    named, nameless = STEAM_ROSTER[0], STEAM_ROSTER[1]
    entry = report(
        [pistol_map()],
        roster=[named, RosterEntry(player_id=nameless.player_id)],
    )
    text = render(entry)
    summary = summary_text(text)

    assert "- **Rosteri:** 2 pelaajaa (havaittu demoista): " in summary
    assert f"{named.display_name}, {UNNAMED_PLAYER}" in summary
    assert nameless.player_id not in summary
    assert (
        f"**2. {UNNAMED_PLAYER}:** `{nameless.player_id}`"
        in traceability_text(text)
    )


def test_conflicting_team_names_are_listed_instead_of_disappearing() -> None:
    """The most often observed into the title, the others listed -- the
    conflict does not vanish.
    """
    entry = report([pistol_map()], name_alternatives=["MM Academy"])
    text = render(entry)
    assert text.startswith(f"# {TEAM_NAME} -- scouting-raportti")
    assert "Muut havaitut nimet" in text
    assert "MM Academy" in text


def test_thresholds_are_listed_once_and_without_raw_dictionaries() -> None:
    """The thresholds are provenance; braces and repetition take up space for
    nothing.
    """
    entry = report(
        [pistol_map()],
        classify_thresholds={"full_equip_min": 4000, "armed_players_min": 3},
        thresholds_used={
            "thresholds": {"full_equip_min": 4000, "small_sample_rounds": 3},
            "aggregate": {"utility_seconds_buckets": [5.0, 10.0]},
        },
    )
    text = render(entry)
    summary = text.split("## Yhteenveto")[1].split("##")[0]
    assert "{" not in summary
    assert "}" not in summary
    assert summary.count("full_equip_min") == 1
    assert "small_sample_rounds 3" in summary
    assert "utility_seconds_buckets 5/10" in summary


def test_a_threshold_that_differs_between_the_two_records_is_shown_twice() -> None:
    """An identical pair is dropped, a differing one is not: the difference
    is precisely what says something.
    """
    entry = report(
        [pistol_map()],
        classify_thresholds={"full_equip_min": 4000},
        thresholds_used={"thresholds": {"full_equip_min": 3000}},
    )
    summary = render(entry).split("## Yhteenveto")[1].split("##")[0]
    assert "full_equip_min 4000" in summary
    assert "full_equip_min 3000" in summary


def test_a_naive_timestamp_is_not_labelled_utc() -> None:
    entry = report([pistol_map()], generated_at=datetime(2026, 8, 30, 12, 0))
    text = render(entry)
    assert "2026-08-30 12:00 (aikavyöhyke tuntematon)" in text
    assert "12:00 UTC" not in text


def test_an_offset_timestamp_is_converted_to_utc_not_relabelled() -> None:
    helsinki = timezone(timedelta(hours=3))
    entry = report(
        [pistol_map()], generated_at=datetime(2026, 8, 30, 12, 0, tzinfo=helsinki)
    )
    assert "2026-08-30 09:00 UTC" in render(entry)


# --- The bounds -----------------------------------------------------------------


def test_report_contains_no_interpretation() -> None:
    """No "fake", no "rush", no counter-strategy -- only the observations."""
    text = render(report([pistol_map(), default_map()])).lower()
    for word in ("fake", "rush", "antisträt", "kannattaa", "suositel"):
        assert word not in text, word


def test_normal_buying_is_never_explained_by_the_previous_round() -> None:
    """R-1: a normal buy is not explained by the previous round's win."""
    text = render(report([default_map()])).lower()
    for word in ("voitti", "edellisen kierroksen", "hävisi"):
        assert word not in text, word


def test_no_html_and_no_images() -> None:
    text = render(report([pistol_map()]))
    assert "<" not in text
    assert "![" not in text


# --- The round appendix ---------------------------------------------------------


def test_round_appendix_lists_the_paths_the_stage_resolved() -> None:
    """There are no per-round rows in report.json; render does not compute
    them.
    """
    text = render(report([pistol_map()]))
    assert "## Kierrosliite" in text
    assert "eivät ole report.jsonissa" in text
    assert ROUND_LISTS[0] in text


def test_round_appendix_without_paths_does_not_dangle_a_colon() -> None:
    """An empty list after a colon would read as if the list had been lost."""
    text = render_report(report([pistol_map()]), settings=DEFAULT_PRUNING)
    appendix = text.split("## Kierrosliite")[1].split("## Lukuohje")[0].strip()
    assert not appendix.endswith(":")
    assert "polkuja ei annettu" in appendix


def test_the_view_names_the_demos_but_not_the_paths() -> None:
    """Building a path belongs to the stage, which sees the archive."""
    assert round_list_demo_ids(report([pistol_map(), default_map()])) == [
        DEMO_ID,
        "inferno_vs_ryhmarama",
    ]


# --- Technical traceability (Story 2.12) ----------------------------------------

#: Four lineup ids that were joined into the same team.
#:
#: The shape is measured from the RCAVE report of 2026-08-31 (a 16-character
#: digest, four lineups on one team); the values are invented for the same
#: reason as :data:`STEAM_ROSTER`'s. **The last one is deliberately**
#: :data:`TEAM_KEY`: ``lineups_of_same_team`` always returns the target
#: included, so in a real report the team's own lineup is on the list -- and
#: that is exactly what makes the body's count easily one too large.
LINEUP_KEYS = ["0f1e2d3c4b5a6978", "1a2b3c4d5e6f7081", "2b3c4d5e6f708192", TEAM_KEY]


def crowded_report() -> Report:
    """A report that holds **every** source of an id and every exception.

    Four joined lineups, seven players with ids in SteamID64 shape, two named
    maps, one map whose name was not recognised, and one missing demo.
    Without every one of these the cleanliness claim would be true only of
    whatever the fixture happens to contain.
    """
    return report(
        [pistol_map(), default_map(), unknown_map()],
        roster=STEAM_ROSTER,
        lineup_keys=LINEUP_KEYS,
        missing_demos=[missing_demo()],
    )


def literal_identifiers(entry: Report) -> list[str]:
    """The fixture's ids **by name**, as they would appear in the report.

    The shape (:data:`IDENTIFIER_SHAPE`) does not recognise demo ids and
    cannot: ``ANCIENT_vs_RCAVE_VETERANS`` does not resemble a digest. They
    therefore have to be listed, and the list is derived from the report and
    not hand-written -- a hand-written one would fall behind as soon as the
    fixture gets a new demo.
    """
    names = [entry.team.key, *entry.team.lineup_keys]
    names += [row.player_id for row in entry.team.roster]
    for map_report in entry.maps:
        names += map_report.map_demo_ids
    names += [missing.match for missing in entry.missing_demos]
    return sorted(set(names))


def test_no_identifier_appears_in_the_body_outside_the_three_exceptions() -> None:
    """The acceptance criterion whole, exceptions included.

    The claim is made **chapter by chapter** and not as one string, and every
    chapter is either checked or released by a named rule. An earlier version
    of this test cut the round appendix out before the check, that is, it
    could not see a leak from precisely the place where ids still are -- and
    its rule was therefore invisible.

    Four exceptions, and which rule releases which:

    1. ``Kierrosliite`` -- the id is **in a path**, and a path is a code
       span. The exception is therefore narrower than the chapter: outside
       code spans the round appendix is checked like any other body.
    2. ``Puuttuvat demot`` -- the id is part of a command the reader copies,
       and the command does not work without it. The whole chapter is
       released.
    3. An unrecognised map's **heading** -- then ``map_name`` *is* the
       ``map_demo_id``, that is, the id is the map's only name. Only the
       heading is released; the chapter's content has to be clean.
    4. A map chapter's demo list (Story 4.10) -- the id says which demo the
       row is about, and on a hand-imported demo, which has neither a date
       nor an opponent, it is the row's only distinguishing mark. Released
       **as narrowly as the round appendix**: only inside a code span, so a
       bare id anywhere in a map chapter still fails.

    The name is kept even though the exception grew, because it is the name
    the reading guide's own sentence is checked against in
    :func:`test_the_legend_names_all_three_exceptions`, and renaming a test
    is not what makes the count true.
    """
    entry = crowded_report()
    text = render(entry)
    view = view_of(entry, round_list_paths=ROUND_LISTS)
    unnamed_headings = {m.heading for m in view.maps if m.name_unknown}
    map_headings = {m.heading for m in view.maps}
    literals = literal_identifiers(entry)

    def assert_clean(what: str, where: str) -> None:
        assert IDENTIFIER_SHAPE.search(what) is None, (
            where,
            IDENTIFIER_SHAPE.findall(what),
        )
        for literal in literals:
            assert literal not in what, (where, literal)

    checked_headings = 0
    for heading, content in report_sections(text):
        if heading not in unnamed_headings:  # exception 3 is only the heading
            assert_clean(heading, f"heading {heading!r}")
            checked_headings += 1
        if heading in ("Puuttuvat demot", TRACEABILITY_HEADING):
            continue  # exception 2, and the chapter that is for ids
        if heading in map_headings or heading == "Kierrosliite":
            # Exceptions 1 and 4, both narrow: a code span and nothing else.
            content = CODE_SPAN.sub("", content)
        assert_clean(content, f"chapter {heading!r}")

    # The fixture covers exception 3 -- without this the loop could have
    # passed without meeting it once.
    assert len(unnamed_headings) == 1
    # An exact number and not a lower bound: a loop that checks nothing would
    # pass a lower bound. Ten chapters, of which the unrecognised map's
    # heading is released.
    assert checked_headings == 9


def test_every_identifier_the_body_dropped_is_in_the_chapter() -> None:
    """Removing is a **move**: nothing falls out on the way.

    The missing demo's id is not in the chapter and does not belong there: it
    is not any map branch's demo but a demo that stayed outside the sample,
    and it is in the body with its command. The claim therefore lists exactly
    the sources that left the body.
    """
    entry = crowded_report()
    traceability = traceability_text(render(entry))

    moved = [entry.team.key, *entry.team.lineup_keys]
    moved += [row.player_id for row in entry.team.roster]
    for map_report in entry.maps:
        moved += map_report.map_demo_ids
    for identifier in moved:
        assert identifier in traceability, identifier
    assert missing_demo().match not in traceability


def test_the_exceptions_are_not_vacuous() -> None:
    """The four exceptions are real, not written just in case.

    Without this the cleanliness test could pass because the released
    chapters hold no id at all -- and the reading guide's sentence about the
    exceptions would be false in the other direction.
    """
    entry = crowded_report()
    text = render(entry)

    paths = section_text(text, "Kierrosliite")
    assert TEAM_KEY in paths
    assert IDENTIFIER_SHAPE.search(CODE_SPAN.sub("", paths)) is None

    missing = section_text(text, "Puuttuvat demot")
    assert missing_demo().match in missing
    assert f"uv run pappascout parse {missing_demo().match}" in missing

    headings = [heading for heading, _ in report_sections(text)]
    assert FACEIT_DEMO_ID in " ".join(headings)

    # Exception 4: the demo list carries the id of every demo of every map,
    # and it carries it in a code span. Both halves are asserted -- the first
    # is what releases the chapter, the second is what keeps the release
    # narrow.
    for map_report in entry.maps:
        chapter = next(
            content
            for heading, content in report_sections(text)
            if map_report.map_name in heading
        )
        for demo_id in map_report.map_demo_ids:
            assert f"`{demo_id}`" in chapter, (map_report.map_name, demo_id)


def test_the_legend_names_all_three_exceptions() -> None:
    """The report must not claim more about itself than is true.

    The reading guide is the place where the report states its own rules. If
    it says "the body speaks in names only", four chapters above it make the
    sentence a lie.

    The count is asserted as the Finnish word the sentence uses, because that
    is the half a new exception leaves behind: Story 4.10 added the map
    chapter's demo list, and the list of named exceptions below would have
    gone on passing while the sentence still said "three".
    """
    legend = section_text(render(crowded_report()), "Lukuohje")

    assert TRACEABILITY_HEADING in legend
    assert "Neljä poikkeusta" in legend
    assert "kierrosliitteen polut" in legend
    assert "puuttuvan demon rivi" in legend
    assert "nimeä ei tunnistettu" in legend
    assert "karttojen listan rivit" in legend
    assert "vain nimillä" not in legend


def test_the_chapter_note_separates_identifiers_from_thresholds() -> None:
    """A threshold is not an id, and the chapter's explanation says why.

    The thresholds meet literally the same criterion as the ids (the machine
    needs them, the human does not), but the difference is genuine: a
    threshold says **how the number was computed**, so the claim cannot be
    judged without it. Without this sentence the next reader would move them
    too.
    """
    traceability = traceability_text(render(report([pistol_map()])))

    assert _TRACEABILITY_NOTE in traceability
    assert "Kynnykset" in _TRACEABILITY_NOTE
    assert "miten luku laskettiin" in _TRACEABILITY_NOTE


def test_the_traceability_chapter_is_the_last_one() -> None:
    """The ids stop being the first thing the reader sees.

    The chapter is last and not anywhere: the reading guide says where the
    ids are to be found, and the chapter cannot come before it -- the ids
    would then be back in the middle of the body.
    """
    headings = [heading for heading, _ in report_sections(render(crowded_report()))]

    assert headings[-3:] == ["Kierrosliite", "Lukuohje", TRACEABILITY_HEADING]


def test_the_chapter_name_is_the_same_in_the_template_and_in_the_code() -> None:
    """The heading belongs to the template, but the report's own text refers
    to it.

    Without this claim, renaming the chapter would leave in the summary and
    the reading guide two references to a chapter that does not exist -- and
    no test would notice, because both references read the same constant.
    """
    assert "## " + TRACEABILITY_HEADING in template_text()


def test_the_roster_rows_are_in_the_same_order_as_the_names_in_the_body() -> None:
    """The promise about the order that two docstrings give is checkable.

    The row's label is ``<ordinal>. <the same string as in the body>``, so
    the reader finds his player by counting. Without this test the promise
    would be a mere sentence: changing the loops' order would break nothing.
    """
    roster = [
        RosterEntry(player_id="76561190000000101", display_name="cee"),
        RosterEntry(player_id="76561190000000102"),
        RosterEntry(player_id="76561190000000103", display_name="aaa"),
    ]
    text = render(report([pistol_map()], roster=roster))

    roster_row = next(
        line
        for line in summary_text(text).splitlines()
        if line.startswith("- **Rosteri:**")
    )
    listed = roster_row.split("(havaittu demoista): ")[1].split(", ")
    labels = [
        line.split("**")[1].rstrip(":")
        for line in traceability_text(text).splitlines()
        if line.startswith("- **") and line[4].isdigit()
    ]

    assert listed == ["cee", UNNAMED_PLAYER, "aaa"]
    assert labels == [f"{n}. {name}" for n, name in enumerate(listed, start=1)]


def test_two_players_without_a_name_get_two_distinguishable_rows() -> None:
    """A name is not a unique key, so the label cannot be the name alone.

    Two nameless players would without the ordinal produce two identical
    rows, and the reader could not say which SteamID64 belongs to which. The
    same goes for two with the same name, which is ordinary in CS2.
    """
    roster = [
        RosterEntry(player_id="76561190000000201"),
        RosterEntry(player_id="76561190000000202"),
        RosterEntry(player_id="76561190000000203", display_name="kaksoset"),
        RosterEntry(player_id="76561190000000204", display_name="kaksoset"),
    ]
    traceability = traceability_text(render(report([pistol_map()], roster=roster)))

    for index, player in enumerate(roster, start=1):
        name = player.display_name or UNNAMED_PLAYER
        assert f"- **{index}. {name}:** `{player.player_id}`" in traceability
    rows = [line for line in traceability.splitlines() if line.startswith("- **")]
    assert len(rows) == len(set(rows))


def test_several_lineups_are_a_checkable_count_with_its_threshold() -> None:
    """I/O matrix: four ``lineup_keys``.

    The row's number is **checkable**: ``lineup_keys`` contains the target's
    own lineup, so a bare count would read as if one more had been joined
    than was. The row gives the number joined and the total, and the
    threshold the decision was made on -- as the neighbouring row gives its
    own.
    """
    entry = report([pistol_map()], lineup_keys=LINEUP_KEYS)
    text = render(entry)
    summary = summary_text(text)
    traceability = traceability_text(text)

    assert (
        "- **Kokoonpanot:** 3 muuta kokoonpanoa liitetty samaksi joukkueeksi "
        f"vähintään {MIN_COMMON} yhteisen pelaajan perusteella; yhteensä 4 "
        f"kokoonpanoa, tunnisteet luvussa {TRACEABILITY_HEADING}" in summary
    )
    for key in LINEUP_KEYS:
        assert key not in summary
        assert "`" + key + "`" in traceability
    assert "**Kokoonpanotunnisteet:**" in traceability


def test_the_lineup_row_says_the_rule_in_words_when_the_threshold_is_absent(
) -> None:
    """A missing threshold must not make the rendering invent a number.

    The same rule as with the pattern limit: the value is read from the
    report, and if it is not there, the row gives the rationale in words. A
    hardcoded threshold would be computation in the wrong layer.
    """
    entry = report(
        [pistol_map()], lineup_keys=LINEUP_KEYS, thresholds_used={"thresholds": {}}
    )
    summary = summary_text(render(entry))

    assert (
        "- **Kokoonpanot:** 3 muuta kokoonpanoa liitetty samaksi joukkueeksi "
        "yhteisten pelaajien perusteella; yhteensä 4 kokoonpanoa, tunnisteet "
        f"luvussa {TRACEABILITY_HEADING}" in summary
    )


def test_a_single_lineup_is_the_team_key_and_is_not_printed_twice() -> None:
    """I/O matrix: one ``lineup_key``.

    There is no row in the body at all -- "joining" one lineup into the same
    team is not an observation. Neither is there a row of its own in the
    traceability chapter, but for a different reason from the one previously
    supposed: ``team.key`` **is** that lineup id, so a row of its own would
    repeat the team row word for word. The id therefore does not vanish, and
    the team row says it is both.
    """
    text = render(report([pistol_map()]))
    summary = summary_text(text)
    traceability = traceability_text(text)

    assert "- **Kokoonpanot:**" not in summary
    # The row's PREFIX and not the bare word: the team row's own text
    # mentions the lineup id in lower case, and a bare word search would pass
    # by accident -- or fail if the sentence were written with a capital.
    assert "- **Kokoonpanotunniste" not in traceability
    assert (
        f"- **Joukkueen tunniste:** `{TEAM_KEY}` -- sama arvo kuin joukkueen "
        "ainoa kokoonpanotunniste" in traceability
    )
    assert traceability.count(TEAM_KEY) == 1


def test_an_empty_roster_says_the_source_was_empty_and_lists_nobody() -> None:
    """I/O matrix: an empty ``roster``.

    The body says the source is empty as before, and the traceability chapter
    has no roster row at all -- an empty name -> id pair would be an invented
    row.
    """
    entry = report([pistol_map()], roster=[])
    text = render(entry)

    assert (
        "- **Rosteri:** ei pelaajia (havaittu demoista -- lähde tyhjä)"
        in summary_text(text)
    )
    traceability = traceability_text(text)
    assert f"`{TEAM_KEY}`" in traceability
    assert UNNAMED_PLAYER not in traceability


def test_a_map_shows_only_the_demo_count_and_the_chapter_names_the_demos() -> None:
    """I/O matrix: ``map_demo_ids`` per map.

    The map's heading gives the **number** of demos; which demos summed into
    one branch is a traceability question and therefore in a chapter of its
    own.
    """
    demos = [MISSING_DEMO_ID, FACEIT_DEMO_ID]
    text = render(report([demo_map(demos, name="de_ancient")]))
    traceability = traceability_text(text)

    assert "`de_ancient` -- 2 kierrosta, 2 demoa 2 ottelussa" in text
    for demo_id in demos:
        assert demo_id not in summary_text(text)
        assert "`" + demo_id + "`" in traceability
    assert "- **`de_ancient`:** " in traceability


def test_a_map_whose_name_was_not_recognised_gets_a_label_that_says_so() -> None:
    """I/O matrix: ``map_name_source`` is ``unknown``.

    Then ``map_name`` is the ``map_demo_id`` itself, so the name is not fit
    to be the label: the row would be ``- **<id>:** `<the same id>``` and
    would say nothing. The label says instead what it is about, and the
    ordinal says which map chapter the row concerns.
    """
    entry = report([pistol_map(), unknown_map()])
    traceability = traceability_text(render(entry))

    assert f"- **kartta 2, nimeä ei tunnistettu:** `{FACEIT_DEMO_ID}`" in traceability
    assert f"**`{FACEIT_DEMO_ID}`:**" not in traceability


def test_two_unrecognised_maps_do_not_get_the_same_label() -> None:
    """A label is a label only if it identifies its row.

    Without the ordinal two unrecognised maps would produce two rows with the
    same label, that is, the same fault as with two nameless players.
    """
    other = "1-a52ebff2-a23d-45eb-beb7-37271d96ddfd-1-1"
    entry = report([unknown_map(), unknown_map(other)])
    traceability = traceability_text(render(entry))

    assert f"- **kartta 1, nimeä ei tunnistettu:** `{FACEIT_DEMO_ID}`" in traceability
    assert f"- **kartta 2, nimeä ei tunnistettu:** `{other}`" in traceability


def test_a_map_name_with_markdown_characters_keeps_the_row_a_single_pair() -> None:
    """A genuine fault case: a workshop map broke the row.

    Story 2.11 decided that a name read from the header is not validated
    against a map pool, so ``*|Aim|* Botz [beta]`` is a legal observation.
    Bare, the label's bold was left unclosed and the row stopped reading as a
    label/value pair -- and it is that row that carries the demo ids. A code
    span keeps the row one pair with **any** string, without the map getting
    a different spelling from the map chapter's heading.
    """
    name = "*|Aim|* Botz [beta]"
    entry = report([demo_map([MISSING_DEMO_ID], name=name)])
    traceability = traceability_text(render(entry))

    assert f"- **`{name}`:** `{MISSING_DEMO_ID}`" in traceability
    # The same spelling as in the map chapter's heading: escaping would
    # produce another, and the report is read raw as well.
    assert f"## `{name}` -- " in render(entry)
    row = next(
        line for line in traceability.splitlines() if line.startswith("- **")
    )
    assert row.count("**") == 2


def test_a_demo_id_is_a_code_span_so_it_stays_usable() -> None:
    """An id's worth is that it can be copied out of the report as it is.

    :func:`markdown_text` would protect the underscores but would make the
    value a different string, which no longer matches any directory in the
    archive.
    """
    traceability = traceability_text(render(report([demo_map([MISSING_DEMO_ID])])))

    assert "`" + MISSING_DEMO_ID + "`" in traceability
    assert chr(92) + "_" not in traceability


def test_a_backtick_in_an_identifier_falls_back_to_escaping() -> None:
    """The backtick is the only character a code span cannot contain.

    A broken code span would set the rest of the report wrongly, which is
    worse than losing copyability on one row. On Windows the backtick is
    legal in a file name, that is possible in a demo id.
    """
    demo_id = "demo" + chr(96) + "vs" + chr(96) + "toinen"
    traceability = traceability_text(render(report([demo_map([demo_id])])))

    assert (
        "demo" + chr(92) + chr(96) + "vs" + chr(92) + chr(96) + "toinen"
        in traceability
    )
    assert chr(96) + "demo" not in traceability


def test_an_empty_report_still_gets_the_traceability_chapter() -> None:
    """A team has an id even when there are no maps.

    An empty report is precisely the case in which the reader asks "which
    team was this about" -- and the id is the only answer there is to that.
    The template sets the chapter unconditionally, so an empty sequence would
    produce a bare heading; that is not guarded, because :func:`build_view`
    cannot produce it.
    """
    view = view_of(report([]))

    assert view.traceability
    assert view.traceability[0].label == "Joukkueen tunniste"
    assert f"`{TEAM_KEY}`" in traceability_text(render(report([])))


# --- The structure's coverage ---------------------------------------------------


def test_every_round_type_has_a_place_in_the_report() -> None:
    """A new round type cannot vanish from the report in silence."""
    assert set(ROUND_TYPE_ORDER) == set(ROUND_TYPES)
    assert PATTERN_ROUND_TYPES <= set(ROUND_TYPES)


def test_pistol_and_saving_rounds_come_before_default() -> None:
    """The order is spec-2-4's structure: pistol, the savings, the default."""
    order = list(ROUND_TYPE_ORDER)
    assert order.index("pistol") == 0
    for saving in ("eco", "force", "half"):
        assert order.index(saving) < order.index("full")


def test_the_buy_classes_run_in_the_product_owners_order() -> None:
    """*"ct-pistol, t pistol --> ct force, t force --> ct eco, t eco --> ct
    half, t half"* (2026-09-26, Story 4.12): force before eco, and default,
    which he did not name, after the half-buy."""
    order = [name for name in ROUND_TYPE_ORDER if name in PO_BUY_CLASSES]
    assert order == list(PO_BUY_CLASSES)


def test_every_side_has_a_place_in_the_side_order() -> None:
    """A side missing from ``SIDE_ORDER`` would sort last in silence rather
    than vanish, but it would also break "CT before T" without a word."""
    assert set(SIDE_ORDER) == set(SIDES)
    assert SIDE_ORDER == ("CT", "T")


#: The product owner's buy classes in his order, and the section headings
#: they print as. Written out here as the claim under test -- the view's
#: order is what is being checked, so it cannot be the source.
PO_BUY_CLASSES = ("pistol", "force", "eco", "half", "full")
PO_HEADINGS = ["Pistooli", "Force", "Eco", "Puoliosto", "Default"]


def _both_sides_map(
    ct_types: tuple[str, ...] = PO_BUY_CLASSES,
    t_types: tuple[str, ...] = PO_BUY_CLASSES,
) -> MapReport:
    """A map whose sides played these buy classes, given in the **reverse**
    of the report's order and with T first, so an order that merely followed
    the model would fail."""
    return map_report(
        "de_nuke",
        [
            side("T", [round_type(name, 2) for name in reversed(t_types)]),
            side("CT", [round_type(name, 2) for name in reversed(ct_types)]),
        ],
    )


def _sections(text: str) -> list[tuple[str, list[str]]]:
    """The map chapter's buy-class sections: heading and the block headings
    under it, in the order printed."""
    chapter = _map_chapter(text, "de_nuke")
    sections: list[tuple[str, list[str]]] = []
    for line in chapter.splitlines():
        if line.startswith("### "):
            sections.append((line[4:], []))
        elif line.startswith("**") and sections:
            sections[-1][1].append(line.split("**")[1])
    return sections


def test_a_map_is_ordered_by_buy_class_then_side() -> None:
    """The I/O matrix's first row: every class, each with CT then T."""
    sections = _sections(render(report([_both_sides_map()])))
    assert [heading for heading, _ in sections] == PO_HEADINGS
    for heading, blocks in sections:
        assert blocks == ["CT-puoli", "T-puoli"], heading


def test_a_side_that_never_played_a_class_gets_no_empty_block() -> None:
    """No CT half-buy: the half-buy section holds the T block only."""
    ct = tuple(name for name in PO_BUY_CLASSES if name != "half")
    sections = dict(_sections(render(report([_both_sides_map(ct_types=ct)]))))
    assert sections["Puoliosto"] == ["T-puoli"]
    assert sections["Force"] == ["CT-puoli", "T-puoli"]


def test_a_class_neither_side_played_has_no_section() -> None:
    """No half-buys at all: no section, not an empty one."""
    types = tuple(name for name in PO_BUY_CLASSES if name != "half")
    text = render(report([_both_sides_map(types, types)]))
    assert [heading for heading, _ in _sections(text)] == [
        heading for heading in PO_HEADINGS if heading != "Puoliosto"
    ]
    assert "### Puoliosto" not in text


def test_the_side_rows_come_ct_first_with_their_samples() -> None:
    """The side's own sample, which was its heading until Story 4.12, is a
    row at the top of the map chapter -- CT first, like the blocks."""
    text = render(report([_both_sides_map()]))
    chapter = text.split("## `de_nuke`")[1]
    ct = chapter.index("- **CT-puoli:** 10 kierrosta 1 ottelussa")
    t = chapter.index("- **T-puoli:** 10 kierrosta 1 ottelussa")
    assert ct < t < chapter.index("### Pistooli")


def test_every_block_is_printed_once_under_its_own_class() -> None:
    """The regrouping neither drops nor duplicates: the view's classes hold
    exactly the sides' blocks, as the same objects."""
    view = view_of(report([_both_sides_map(ct_types=("pistol", "eco"))]))
    chapter = view.maps[0]
    regrouped = [
        (side.side, block.round_type)
        for buy_class in chapter.buy_classes
        for side, block in buy_class.blocks
    ]
    original = [
        (side.side, block.round_type)
        for side in chapter.sides
        for block in side.round_types
    ]
    assert sorted(regrouped) == sorted(original)
    assert len(regrouped) == len(set(regrouped))
    for buy_class in chapter.buy_classes:
        for side, block in buy_class.blocks:
            assert block.round_type == buy_class.round_type
            assert any(block is entry for entry in side.round_types)


def test_two_blocks_of_one_type_on_one_side_are_both_printed() -> None:
    """``_buy_class_views`` says so: the model does not forbid it, and the
    regrouping must neither merge the two nor keep only one."""
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("eco", 2), round_type("eco", 3)])],
    )
    sections = dict(_sections(render(report([entry]))))
    assert sections == {"Eco": ["T-puoli", "T-puoli"]}


def test_the_reading_guide_states_the_order_the_report_prints() -> None:
    """The structure sentence names the round types **this report prints**,
    in the order it prints them, and the sides in ``SIDE_ORDER``.

    Both expectations are derived from the same source -- the fixture's types
    sorted by ``ROUND_TYPE_ORDER`` -- and checked, one against the guide and
    one against the printed headings, so the guide and the sections cannot
    disagree without one of the two failing. The fixture leaves out the
    half-buy, and poikkeama and jatkoaika are absent too: the sentence must
    not name a section the report lacks.
    """
    played = ("pistol", "force", "eco", "full")
    text = render(report([_both_sides_map(played, played)]))
    expected = [
        ROUND_TYPE_FI[name] for name in ROUND_TYPE_ORDER if name in played
    ]
    sides = " ja sitten ".join(f"{side}-puolen" for side in SIDE_ORDER)
    guide = text.split("## Lukuohje")[1]
    assert (
        "Kartan luku etenee kierrostyypeittäin; tämän raportin kierrostyypit "
        f"järjestyksessä: {_join_fi(expected)}. Kunkin kierrostyypin alla on "
        f"ensin {sides} lohko."
    ) in guide
    assert "puoliosto" not in guide.split("Kartan luku")[1].split(".")[0]
    assert [heading.lower() for heading, _ in _sections(text)] == expected
    for _, blocks in _sections(text):
        assert blocks == [f"{side}-puoli" for side in SIDE_ORDER]


def test_an_empty_report_has_no_structure_sentence() -> None:
    """No map, no map chapter: the guide must not describe one. And a map
    whose sides printed no round type at all has no section for the sentence
    to list, so it is left out there too rather than listing nothing."""
    assert "Kartan luku etenee" not in render(report([]))
    no_sides = render(report([map_report("de_nuke", [])]))
    assert "## `de_nuke`" in no_sides
    assert "Kartan luku etenee" not in no_sides


@pytest.mark.parametrize(
    "raw,expected",
    [("eco", "Eco"), ("OT", "OT"), ("HE", "HE"), ("puoliosto", "Puoliosto"), ("", "")],
)
def test_capitalising_a_heading_leaves_the_other_letters_alone(
    raw: str, expected: str
) -> None:
    """``str.capitalize`` would turn the abbreviation "OT" into "Ot".

    The round types' Finnish names are ordinary words today, but the list is
    in ``constants`` and not here -- the rule must not lean on whatever
    happens to be there now.
    """
    from pappascout.render.view import _capitalise

    assert _capitalise(raw) == expected


# --- The win-loss record (Story 4.8) --------------------------------------------


def test_the_record_is_on_the_round_types_own_sample_line() -> None:
    """The record stands beside the round count, not in a row of its own.

    The line the reader sees is the block's heading, so the record is read at
    the same moment as the sample it belongs to. A bullet of its own would
    have put it below the observations, where the reader meets it after
    forming a view of them.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("full", 22, record=RoundRecord(
            wins=15, losses=7, unknown=0
        ))])],
    )
    text = render(report([entry]))
    assert "**T-puoli** (22 kierrosta 1 ottelussa, voitettu 15-7)" in text


@pytest.mark.parametrize("unknown", [1, 2])
def test_the_record_names_the_unknown_outcomes_instead_of_hiding_them(
    unknown: int,
) -> None:
    """An unread outcome is named on the line and is never a loss.

    Measured 2026-09-23: nothing in the real archive reaches this branch (0
    nulls in 511 classified rounds), which is precisely why the wording is
    pinned rather than left to the first archive that does.

    **Parametrised over one and two, and one is not decoration.** With only
    ``unknown=2`` here, changing the condition in
    :func:`~pappascout.render.view.record_text` from ``if record.unknown`` to
    ``if record.unknown > 1`` left the whole suite green (measured
    2026-09-23: 782 passed over the five files that touch the record). A
    23-round block with one unread outcome would then print ``voitettu
    15-7`` and drop the round in silence, against a heading that says 23 --
    and the reading guide promises those are the same rounds. The first null
    to appear in real data will almost certainly be a single round, because
    the bucket is unobserved today.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("full", 22 + unknown, record=RoundRecord(
            wins=15, losses=7, unknown=unknown
        ))])],
    )
    text = render(report([entry]))
    assert (
        f"**T-puoli** ({22 + unknown} kierrosta 1 ottelussa, voitettu 15-7, "
        f"{unknown} kierroksen tulos ei tiedossa)" in text
    )


def test_a_block_whose_every_outcome_is_unknown_does_not_say_nobody_won(
) -> None:
    """``voitettu 0-0`` is never printed for a measured group (Story 4.8).

    It is the exact string
    :data:`~pappascout.domain.report.REPORT_SCHEMA_VERSION` refuses as a
    default, for a reason that applies to the rendering word for word: it
    does not read as a missing measurement, it reads as a round type nobody
    won and nobody lost. Printed first on the line, with the repair in a
    trailing clause, it would be read before the clause that corrects it.

    The shape is the report's own -- ``ei omia kuolemia 3 kierroksella``
    likewise replaces the figure instead of printing a zero beside it.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("eco", 3, record=RoundRecord(
            wins=0, losses=0, unknown=3
        ))])],
    )
    text = render(report([entry]))
    heading = next(row for row in text.splitlines() if row.startswith("**T-puoli**"))
    assert "3 kierroksen tulos ei tiedossa" in heading
    assert "0-0" not in heading
    assert RECORD_VERB not in heading


def test_a_group_without_unknown_outcomes_says_nothing_about_them() -> None:
    """No standing clause about an absence on hundreds of blocks."""
    assert RECORD_UNKNOWN_OUTCOME not in record_text(
        RoundRecord(wins=15, losses=7, unknown=0)
    )
    assert record_text(RoundRecord(wins=15, losses=7, unknown=0)) == (
        f"{RECORD_VERB} 15-7"
    )


def test_the_report_states_the_record_without_deriving_a_rate() -> None:
    """No percentage, no ratio and no verdict (Story 4.8).

    **An equality and not a list of absences.** The first version of this
    test asserted that ``"%"`` and ``"68"`` were missing from the heading,
    which constrains almost nothing: a reviewer appended the derived verdict
    ``-- enemmist\u00f6 voitettu`` -- no percent sign, no digits -- and the test
    named for this property stayed green. What the report owes the reader is
    that the heading is **the sample and the record and nothing else**, so
    that is what is compared, composed from the two functions that build it.

    Checked on the rendered document and not on ``record_text``, because a
    derived figure could be appended anywhere between the model and the
    template; the marks the block already carries are matched explicitly so
    that a new one cannot slip in beside them.
    """
    record = RoundRecord(wins=15, losses=7, unknown=0)
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("full", 22, record=record)])],
    )
    text = render(report([entry]))
    line = next(
        row for row in text.splitlines() if row.startswith("**T-puoli**")
    )
    assert line == (
        f"**T-puoli** ({rounds_text(22)} {matches_text(1)}, "
        f"{record_text(record)})"
        " -- vain toistuvat kuviot"
    )


def test_every_round_type_block_carries_a_record() -> None:
    """Not one heading in the document is left without one.

    The gap this story closes is that the report describes a habit without
    saying whether it worked. A record on some blocks and not others would
    leave the reader to guess which silence means what.
    """
    text = render(pruning_report(), NO_PRUNING)
    headings = [
        row
        for row in text.splitlines()
        if row.startswith("**") and "kierros" in row
    ]
    # A floor, because the body of the loop is the whole assertion: an empty
    # list would pass while covering nothing. The fixture has five blocks.
    assert len(headings) == 5, headings
    for heading in headings:
        assert RECORD_VERB in heading, heading


def test_a_clean_sweep_is_still_marked_a_small_sample() -> None:
    """Three rounds, three wins: ``3-0`` -- and the block is still marked.

    The record and the small-sample mark are separate claims and the record
    must not quieten the mark. Three wins out of three is the shape most
    likely to read as a finding, and it is exactly the shape the threshold
    exists to hedge: one repetition is not a pattern, and the block has to go
    on saying so beside the count.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("full", 3, small_sample=True, record=RoundRecord(
            wins=3, losses=0, unknown=0
        ))])],
    )
    text = render(report([entry]))
    heading = next(
        row for row in text.splitlines() if row.startswith("**T-puoli**")
    )
    assert "voitettu 3-0" in heading
    assert "pieni otanta" in heading


def test_the_reading_guide_explains_the_record() -> None:
    """Every convention in the report is defined in the guide, this one too.

    **And the example it shows is the heading's own string**, produced by the
    same function, so the guide cannot come to explain a line the report no
    longer prints. A fragment written out here by hand would be a third copy
    of it and would go on passing after the wording changed.
    """
    entry = map_report(
        "de_nuke",
        [side("T", [round_type("full", 22, record=_LEGEND_RECORD)])],
    )
    text = render(report([entry]))
    guide = text.split("## Lukuohje")[1]
    example = record_text(_LEGEND_RECORD)
    assert example in guide
    heading = next(
        row for row in text.splitlines() if row.startswith("**T-puoli**")
    )
    assert example in heading


def test_the_reading_guide_says_the_missing_rate_is_a_decision() -> None:
    """The guide states that no share is derived from the record.

    Without the sentence the absence of a percentage reads as an omission,
    and the next reader asks for one. Story 4.8: the report states the count
    and the reader is the analyst.
    """
    text = render(report([pistol_map()]))
    guide = text.split("## Lukuohje")[1]
    assert "osuutta tai arviota" in guide
    assert "%" not in guide.split("Ensikontaktin rivi")[0]


def test_a_round_type_heading_uses_the_finnish_name_capitalised() -> None:
    entry = map_report("de_nuke", [side("T", [round_type("ot", 4)])])
    text = render(report([entry]))
    # The section heading since Story 4.12; the block under it names the side.
    assert "### Jatkoaika" in text
    assert "**T-puoli** (4 kierrosta 1 ottelussa, voitettu 0-4)" in text


def test_view_is_built_without_touching_the_report() -> None:
    """``Report`` is a frozen contract; the view must not touch it up."""
    entry = report([pistol_map()])
    before = entry.model_dump_json()
    view_of(entry, round_list_paths=ROUND_LISTS)
    assert entry.model_dump_json() == before


# --- The template ---------------------------------------------------------------


def test_template_digest_is_the_sha256_of_the_template_itself() -> None:
    """The digest has to be bound to the template's content, not to any old
    value.

    Without this claim the digest could be replaced by a constant and both
    tests about it would pass -- whereupon editing the template would produce
    a different report under an unchanged ``params_hash``, that is, exactly
    the state the digest was added to prevent.
    """
    expected = hashlib.sha256(template_text().encode("utf-8")).hexdigest()
    assert template_digest() == expected
    assert re.fullmatch(r"[0-9a-f]{64}", template_digest())


def test_editing_the_template_changes_both_the_digest_and_the_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The digest and the rendering read the same file -- not two different
    caches.
    """
    import pappascout.render as render_pkg

    original = template_text()
    edited = tmp_path / "edited.md.j2"
    edited.write_text(original + "\nEXTRA-ROW\n", encoding="utf-8")

    before_digest = template_digest()
    before_text = render(report([pistol_map()]))

    monkeypatch.setattr(render_pkg, "template_path", lambda: edited)
    assert template_digest() != before_digest
    assert render(report([pistol_map()])) != before_text
    assert "EXTRA-ROW" in render(report([pistol_map()]))


def test_a_broken_template_is_a_pappascout_error_not_a_jinja_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Jinja's ``TemplateError`` does not inherit from ``PappascoutError``."""
    from pappascout.errors import PappascoutError

    import pappascout.render as render_pkg

    broken = tmp_path / "broken.md.j2"
    broken.write_text("{% for x in %}", encoding="utf-8")
    monkeypatch.setattr(render_pkg, "template_path", lambda: broken)

    with pytest.raises(PappascoutError, match="Rendering the report template"):
        render(report([pistol_map()]))


# --- The whole document's shape -------------------------------------------------

#: The golden output of a small report.
#:
#: Substring claims do not see the document's shape: blank lines, the gaps
#: between headings, nor what ``render._tidy`` does to the template's output.
#: The shape comes about in two places (the template and the post-processing),
#: so it is locked whole. This test failing means that the report's layout
#: changed -- which is sometimes right, and then this text is updated.
#: Last updated in Story 4.12. What changed, exactly: each side heading
#: (``### T-puoli -- …``) became a side row (``- **T-puoli:** …``); each
#: block heading's label changed from the round type (``**Eco**``) to the
#: side (``**T-puoli**``) under a new ``### Eco`` section, with the rest of
#: the heading line unchanged; the habit row was reworded; four reading-guide
#: paragraphs changed and one was added. Every block's body lines are
#: unchanged.
GOLDEN = """\
# MatureMayhem -- scouting-raportti

## Yhteenveto

- **Joukkue:** MatureMayhem
- **Rosteri:** 5 pelaajaa (havaittu demoista): pelaaja1, pelaaja2, pelaaja3, pelaaja4, pelaaja5
- **Otanta:** 4 pelattua karttaa, 8 kierrosta (demoa/kierrosta: liiga 0 / 0, muut 0 / 0, tuntematon 4 / 8)
- **Karttavalikoima:** `de_nuke` 2 kertaa; `de_dust2` 2 kertaa
- **Liigatieto:** yhdenkään demon lajia ei ole vahvistettu: kaikki ovat lokerossa tuntematon, eikä otannassa ole yhtään varmistettua liigaottelua
- **Rosteriluokka:** yhdenkään demon rosteriluokkaa ei ole vahvistettu: kaikki ovat lokerossa tuntematon, eikä otanta erottele 5/5- ja 4/5-karttoja
- **Pieni otanta:** alle 3 kierrosta merkitään (pieni otanta); havaintoa ei silti piiloteta
- **Luokittelun kynnykset:** full_equip_min 4000
- **Aggregoinnin kynnykset:** advance_area_min_observations_per_point 5, advance_max_sample_s 30, advance_min_players 1, advance_t_share 0,8, crunch_lookback_s 9, crunch_min_players 2, crunch_min_sources 2, small_sample_rounds 3, stack_group_margin 1,25, stack_max_areas 2, stack_min_players 4, stack_sample_s 15, stack_site_separation_min 2, team_identity_min_common 3
- **Karsinnan säännöt:** anomaly_min_matches 0, drop_saturated_equipment_lines kyllä, max_kill_areas 3, max_utility_targets 2, merge_equal_equipment_lines kyllä, skip_sample_seconds ei yhtään
- **Aineisto koottu:** 2026-08-30 12:00 UTC (pappascout 0.1.0)

## Poikkeamat

- Crunch (`de_nuke`, CT-puoli, havaittu: eco): Lobby (1/4 kierroksesta, T-osuus 0,89 alueen 64 havainnosta)
  - kierros 23 (eco): 2 pelaajaa, yhtä aikaa suunnista Arch ja TopofMid
- *CT-etenemiset ovat karttalukujen kohdassa Huomioitavaa: ne kertovat pelaajan tai joukkueen tavasta eivätkä joukkueen strategiasta.*

## `de_nuke` -- 4 kierrosta, 2 demoa 2 ottelussa

- **Kartat:**
  - ei otteluindeksissä (`Ancient_vs_kaljukostaja`)
  - ei otteluindeksissä (`ANCIENT_vs_RCAVE_VETERANS`)

- **Huomioitavaa:**
  - CT-pelaaja puskee alueelle Squeaky säästökierroksilla, kerran: eco 1 (1/4 säästökierroksesta, 1/2 ottelussa; eco k23 `Ancient_vs_kaljukostaja`)

- **T-puoli:** 4 kierrosta 2 ottelussa

### Eco

**T-puoli** (4 kierrosta 2 ottelussa, voitettu 0-4) -- vain toistuvat kuviot
- 6 s: Ramp 2 (3/4 kierroksesta, 2/2 ottelussa, uusin mukana)
- ensikontakti (mediaani 9,1 s): Ramp 1 (3/4 kierroksesta, 2/2 ottelussa, uusin mukana)
- utility: savu 1 kpl (3/4 kierroksesta)
- aseistettuja ostoajan lopussa: 0 (4/4 kierroksesta)
- panssaroituja ostoajan lopussa: 3 (4/4 kierroksesta)
- ensimmäinen kuolema (mediaani 24,0 s): Cave (3/3 kierroksesta) -- ei omia kuolemia 1 kierroksella
- tapot alueittain: Middle (4/7 taposta), BombsiteB (3/7 taposta)
- *Vain kuviot, jotka toistuvat vähintään 3 kierroksella; jokainen havainto ylitti kynnyksen.*

## `de_dust2` -- 4 kierrosta, 2 demoa 2 ottelussa

- **Kartat:**
  - ei otteluindeksissä (`Dust2_vs_a`)
  - ei otteluindeksissä (`Dust2_vs_b`)

- **T-puoli:** 4 kierrosta 2 ottelussa

### Eco

**T-puoli** (4 kierrosta 2 ottelussa, voitettu 0-4) -- vain toistuvat kuviot
- 6 s: LongA 2 (3/4 kierroksesta, 2/2 ottelussa)
- ensimmäinen kuolema: ei omia kuolemia 4 kierroksella
- *Vain kuviot, jotka toistuvat vähintään 3 kierroksella; jokainen havainto ylitti kynnyksen.*

## Kierrosliite

Kierros, tyyppi ja perustelu eivät ole report.jsonissa: se sisältää reunajakaumia, ei kierroskohtaisia rivejä. Liite on classify-vaiheen kierroslistassa, jossa jokaisella kierroksella on päätös ja sen lähtöarvot:

- `C:\\arkisto\\classified\\aaaaaaaaaaaaaaaa\\Ancient_vs_kaljukostaja.md`

## Lukuohje

- Jokainen väite kantaa otantansa muodossa (n/m kierroksesta): n on kierrokset, joissa havainto tehtiin, m lohkon kaikki kierrokset eli saman puolen kyseisen kierrostyypin kierrokset. Mediaanin otanta rivin otsikossa (esimerkiksi "mediaani 14,2 s, 7/9 kierroksesta") noudattaa tätä sääntöä: se kertoo, monellako kierroksella ajoitus mitattiin. Saman rivin aluevaateet laskevat sen sijaan vain niitä kierroksia, joilla havainto oli olemassa, joten niiden nimittäjä on pienempi.
- Lohkon otsikon tulos (esimerkiksi "voitettu 15-7") laskee lohkon omat kierrokset: ensin voitetut, sitten hävityt. Ne ovat samat kierrokset, jotka otsikon kierrosmäärä laskee. Jos jonkin kierroksen tulosta ei saatu, se sanotaan otsikossa erikseen eikä lasketa tappioksi. Raportti kertoo luvun eikä johda siitä osuutta tai arviota: tulkinta on lukijan.
- Kierrosten rinnalla luetaan ottelut (n/m ottelussa): kolme kierrosta kolmesta ottelusta on tapa, kolme kierrosta yhdestä ottelusta tapahtui kerran, ja pelkkä kierrosmäärä kirjoittaa ne samalla tavalla. Kartan otsikko, puolten rivit ja lohkojen otsikot kertovat ottelumäärän aina. Väitekohtainen ottelumäärä on näytepisteiden riveillä ja ensikontaktin läsnäolorivillä; muilla riveillä lukee vain kierrokset, ja niiden nimittäjä on otsikon ottelumäärä. Ottelumäärä jätetään riviltä pois silloin, kun se on sama murtoluku kuin kierrosmäärä -- esimerkiksi pistoolilohkossa, jossa jokainen ottelu antaa yhden kierroksen -- ja kokonaan silloin, kun lohkossa on vain yksi ottelu. Tuoreusmerkintä kirjoitetaan siltikin, jos kartalla on useampi ottelu.
- Merkintä "uusin mukana" tai "ei uusimmassa" kertoo, onko **kartan uusin ottelu** niiden joukossa, joissa havainto tehtiin. Se vastaa kysymykseen "päteekö tämä yhä" -- osuus ei vastaa: sama 3/4 syntyy kolmesta vanhimmasta ottelusta ja kolmesta uusimmasta. **Uusin on kartan uusin eikä lohkon oma uusin**, ja se on merkinnän koko arvo: jos lohkossa ei ole yhtään kierrosta kartan uusimmasta ottelusta, koko lohko lukee "ei uusimmassa" -- eli tämä lohko on vanhaa tietoa. Kokonaan merkitty rivi voi syntyä myös siitä, että uusimman ottelun havainnot jäivät rivin kynnyksen alle tai näytepisteestä puuttuu kierroksia; rivin oma huomautus kertoo puuttuvat kierrokset ja lohkon huomautus kertoo karsitut havainnot. Ottelut eivät ole painotettuja millään luvulla: raportti kertoo havainnot siinä järjestyksessä kuin ne tapahtuivat, jotta jokainen luku on tarkistettavissa demoilta. Merkintä puuttuu kahdessa tapauksessa: kun kartalla on vain yksi ottelu, jolloin jokainen havainto on siinä ja kartan otsikko sanoo sen jo, ja kun otteluiden järjestystä ei tiedetä -- esimerkiksi käsin tuodulle demolle, jota ei ole otteluindeksissä.
- **Ottelumäärät eivät laske yhteen tasojen välillä, kierrosmäärät laskevat.** Sama ottelu voi pelata kaksi karttaa ja pelaa aina molemmat puolet, joten se on mukana useamman otsikon ottelumäärässä: karttojen ottelumäärät yhteen laskettuna saa suuremman luvun kuin otteluita on. Kierrokset sen sijaan jakautuvat kartoille, puolille ja kierrostyypeille kukin täsmälleen kerran, joten ne laskevat yhteen. Yhteenvedon rivi kertoo pelattujen karttojen määrän juuri tästä syystä: se on luku, jonka voi laskea yhteen.
- Jokaisen kartan alussa on karttojen lista: yksi rivi per pelattu kartta, ja rivillä pelipäivä, vastustaja ja demon tunniste. Listan otsikko on "Kartat uusin ensin" silloin, kun jokaisen rivin pelipäivä tiedetään, ja pelkkä "Kartat" silloin, kun yhdenkin rivin päivä puuttuu -- järjestystä ei silloin voi luvata. Päivä ja vastustaja tulevat arkiston otteluindeksistä, jonka discover-vaihe kirjoittaa, eikä raportti arvaa kumpaakaan mistään muualta. Raportti kertoo vastustajan nimen eikä arvioi sitä: vahvuus, sijoitus ja vastaavat ovat lukijan tulkintaa. Lukuja ei myöskään ryhmitellä vastustajan mukaan -- se veisi kierroksia niiltä lohkoilta, joilla niitä on, niille joilla ei ole. Yhteenvedon "Karttavalikoima" laskee samat kartat: kuinka monta kertaa kukin kartta on pelattu, yhteensä yhtä monta kuin otannan pelatut kartat.
- Kartan luku etenee kierrostyypeittäin; tämän raportin kierrostyypit järjestyksessä: eco. Kunkin kierrostyypin alla on ensin CT-puolen ja sitten T-puolen lohko. Puoli, joka ei pelannut kierrostyyppiä, jää siitä pois, eikä kierrostyyppiä, jota kumpikaan puoli ei pelannut, kirjoiteta. Puolten omat kierros- ja ottelumäärät ovat kartan luvussa omilla riveillään ennen ensimmäistä kierrostyyppiä.
- "ei otteluindeksissä" kartan rivillä tarkoittaa, ettei demon ottelua löydy arkiston otteluindeksistä -- tavallisimmin siksi, että demo on tuotu käsin eikä sen takana ole liigaottelua. Silloin rivillä ei ole päivää eikä vastustajaa, eikä raportti lue niitä tiedostonimestä: tiedostonimi ei ole havainto, ja siitä luettu nimi olisi väite, jota ei voi tarkistaa. Rivin tunniste kertoo, mistä demosta on kyse.
- Ensikontaktin rivi kertoo elossa olevat pelaajat alueittain sillä hetkellä, kun kierroksen ensimmäinen ristiinpuolinen osuma tapahtui.
- Raportti nimeää paikat calloutteina: karttalukujen rivit, reitit, Huomioitavaa ja luvun Poikkeamat rivit. Kaksi pelin aluetta, joilla on sama callout, ovat yksi paikka, ja niiden pelaajat lasketaan yhdessä yhdeksi luvuksi. Merkitsemätön paikka on varma callout. Poikkeamasäännöt (CT-eteneminen, Crunch ja Stack) lasketaan kuitenkin pelin alueilla, koska ne on kalibroitu niillä: niiden rivi nimeää paikan calloutina, ja kun callout kattaa useamman pelin alueen, rivin oma pelin alue on calloutin perässä suluissa, samoissa kuin paikan merkintä.
- Luvun Poikkeamat T-osuus on **demon oma havainto** siitä, kumman puolen aluetta alue on: se on alueen elossa-havainnoista aikanäytepisteillä laskettu T-puolen osuus, **molempien joukkueiden** riveistä. Ei karttatietokantaa eikä käsin annettua aluejakoa -- ja eri demo voi antaa samalle alueelle eri osuuden, joten havaintomäärä on osuuden vieressä. Alue on T:n aluetta, kun osuus on vähintään 0,80 ja alueella on vähintään 5 havaintoa näytepistettä kohden; sitä vähemmällä alue ei ole kummankaan puolen aluetta eikä tuota poikkeamaa.
- **CT-eteneminen**: subjektin CT-pelaaja alueella, joka on siinä demossa T:n hallussa, **säästökierroksella** (eco, force tai puoliosto). Vähintään 1 pelaaja alueella ja havainto enintään 30 sekunnin kohdalla kierroksen alusta. Kirjataan tavaksi karttaluvun kohtaan Huomioitavaa eikä Poikkeamat-lukuun, ja saman alueen säästökierrokset lasketaan yhdessä kierrostyypistä riippumatta. Rivi sanoo, että CT-pelaajat puskevat alueelle: T:n hallussa olevalla alueella oleminen säästökierroksella on jo etenemistä. Stack- ja crunch-rivit eivät sano puskusta mitään, eri syistä: stack on kasauma CT:n omalla sitellä, eikä siitä erotu, odottaako se vai puskeeko se; crunchilla on oma nimensä strategiana, ja tapa ei ole strategia.
- **Crunch**: sama T:n alue, mutta pelaajien on **saavuttava** sinne yhtä aikaa eri suunnista -- lähtösuunta on pelaajan oma alue 9 sekuntia aiemmin. Vähintään 2 pelaajaa ja 2 eri suuntaa. **Crunchia ei ole rajattu kierrostyyppiin**, toisin kuin etenemistä, joten sen otanta on puolen kaikki kierrokset ja nimiö kertoo millä kierrostyypeillä se havaittiin. Sama kierros voi siis tuottaa molemmat rivit, ja täysi osto vain crunchin.
- **Stack**: subjektin puolustus kasautuneena saman alueryhmän alueille. Alueryhmä on **johdettu tästä demosta**: jokaisen alueen keskipiste lasketaan demon omasta pistepilvestä, ja alue kuuluu lähemmän siten ryhmään, jos toinen site on vähintään 1,25 kertaa kauempana. Ei karttatietokantaa eikä käsin annettua aluejakoa. Osuma vaatii vähintään 4 pelaajaa enintään 2 saman siten ryhmän alueella 15 sekunnin kohdalla. Spawnissa seisova ei laske, eikä alue jonka geometria jättää **ilman ryhmää** tuota osumaa -- ja se on demokohtainen havainto eikä sääntö: sama alue voi kuulua ryhmään yhdellä kartalla ja jäädä ilman ryhmää toisella. **Rivin alue on vain rivin nimilappu**: ensimmäinen kierroksen nimeämistä alueista, suurin ensin ja tasatilanteessa pelin aluenimen aakkosissa ensimmäinen -- ei väite siitä, että juuri siellä olisi ollut eniten pelaajia. Havainto on kierrosrivin alueissa: viisi pelaajaa B-siten ryhmän alueella, joka ei itse ole site, on B-siten stack, vaikka kukaan ei seiso sitellä. Rivin luku on muotoa 4/5 -- kasassa olleet kaikista elossa olleista, myös spawnissa tai ryhmättömällä alueella seisovista. **Stackia ei ole rajattu kierrostyyppiin** eikä se lue alueen T-osuutta, joten se ei ole kummankaan toisen säännön tiukempi eikä löysempi muoto. Sääntö ei myöskään nimeä kuviota: **kasauma on havainto, ei nimi** -- odottaako se paikallaan vai puskeeko se, ei erotu tästä havainnosta.
- Stackin kattavuus on 1/1 CT-kierroksesta. Jokaiselta demolta saatiin siteryhmät.
- Aseistettu = panssari JA parannettu ase ostoajan lopussa; panssaroitu = panssari, aseesta riippumatta. Luvut ovat **sisäkkäisiä**: aseistetut ovat panssaroitujen osajoukko, molemmat on luettu samalta tickiltä samasta pelaajajoukosta, ja jakaja on sama. Rivien ero on siis se havainto -- pistoolikierroksella aseistettuja on tyypillisesti 0 (800 $ ei riitä sekä kevlariin että parannettuun aseeseen), joten panssaririvi on se, joka kertoo kevlarien määrän.
- Molemmat luvut ovat **hallussapitoa eivätkä ostoja**: panssari ja ase säilyvät kierroksen yli hengissä selvinneellä, eikä vaurioitunutta panssaria eroteta ehjästä. Poikkeus on pistoolikierros -- puoliaika alkaa puhtaalta pöydältä, joten siellä luvut kertovat mitä ostettiin.
- Tapot alueittain: alue on **ampujan** oma alue tappohetkellä, ja otanta (n/m taposta) laskee tappoja eikä kierroksia -- kierrostyypillä on yleensä enemmän tappoja kuin kierroksia.
- Runko puhuu nimillä: joukkueen ja kokoonpanojen tiivisteet, pelaajien SteamID64 ja karttojen demotunnisteet ovat raportin viimeisessä luvussa Tekninen jäljitettävyys. Neljä poikkeusta, joissa tunniste on rungossa siksi että se on siellä ainoa käyttökelpoinen muoto: kierrosliitteen polut, puuttuvan demon rivi (tunniste on osa komentoa, jonka voi kopioida), kartta, jonka nimeä ei tunnistettu (tunniste on kartan ainoa nimi), ja karttojen listan rivit (tunniste kertoo, minkä demon rivistä on kyse, ja käsin tuodulla demolla se on rivin ainoa tuntomerkki).
- Raportti kuvaa vain havainnot. Tulkinta ja vastastrategia ovat lukijan.

## Tekninen jäljitettävyys

Tunnisteet, jotka eivät ole rungossa: joukkueen ja kokoonpanojen tiivisteet, pelaajien SteamID64 ja karttojen demotunnisteet. Mitään ei ole poistettu -- ne ovat täällä, koska ne palvelevat vain jäljittämistä. Kynnykset, työkaluversiot ja aikaleima jäivät yhteenvetoon, koska ne kertovat miten luku laskettiin, eikä väitettä voi arvioida ilman niitä; tunniste ei muuta yhtäkään raportin lukua. Rungossa tunniste on vain siellä, missä se on ainoa käyttökelpoinen muoto: kierrosliitteen polussa, puuttuvan demon komennossa, kartassa, jonka nimeä ei tunnistettu, ja karttaluvun karttalistan riveillä, joilla se kertoo minkä demon rivistä on kyse.

- **Joukkueen tunniste:** `aaaaaaaaaaaaaaaa` -- sama arvo kuin joukkueen ainoa kokoonpanotunniste
- **1. pelaaja1:** `1`
- **2. pelaaja2:** `2`
- **3. pelaaja3:** `3`
- **4. pelaaja4:** `4`
- **5. pelaaja5:** `5`
- **`de_nuke`:** `Ancient_vs_kaljukostaja`, `ANCIENT_vs_RCAVE_VETERANS`
- **`de_dust2`:** `Dust2_vs_a`, `Dust2_vs_b`
"""


def golden_report() -> Report:
    """A small report whose whole output is locked into :data:`GOLDEN`.

    **Every row repeats at least three times** (2026-09-11). ``eco`` is a
    pattern round type now, so a bar seen once or twice is not written at
    all -- and a golden whose rows the threshold removes locks the shape of
    an empty block rather than of a report. The numbers were raised for
    that and for nothing else; the rows, their order and their labels are
    the same ones.
    """
    entry = map_report(
        "de_nuke",
        [
            side(
                "T",
                [
                    round_type(
                        "eco",
                        4,
                        demos=2,
                        # The recency mark is in the golden because it is
                        # the one thing on a claim that is not a number:
                        # locked nowhere, a rendering that stopped writing
                        # it would leave every other test green. The block
                        # holds two matches, so both marks appear and the
                        # match fraction is not the round fraction -- a
                        # one-match block would print neither.
                        positions=[
                            position(
                                6.0,
                                [
                                    area(
                                        "Ramp",
                                        4,
                                        {2: 3, 0: 1},
                                        matches_m=2,
                                        matches={2: 2, 0: 1},
                                        newest={2: True, 0: False},
                                    )
                                ],
                                4,
                                matches_m=2,
                            ),
                            first_contact_position(
                                [
                                    area(
                                        "Ramp",
                                        4,
                                        {1: 3, 0: 1},
                                        matches_m=2,
                                        matches={1: 2, 0: 1},
                                        newest={1: True, 0: False},
                                    )
                                ],
                                4,
                                matches_m=2,
                            ),
                        ],
                        utility_counts=[counts("smoke", 4, {1: 3, 0: 1})],
                        # Both player counters are included for the same
                        # reason as the deaths: only the golden locks that
                        # they are consecutive and that the reading guide
                        # gets two different explanations and not one. The
                        # values differ (0 and 3) so that rule 2 does not
                        # merge them, and neither is 5, so that rule 1 does
                        # not drop one.
                        players_armed=armed(4, {0: 4}),
                        players_armored=armored(4, {3: 4}),
                        # The deaths are included because it is this fixture
                        # that locks the document's shape: without them the
                        # rows' place, the note and the new reading-guide
                        # paragraph would be locked nowhere.
                        death_report=deaths(
                            first={"Cave": 3},
                            rounds_missing=1,
                            median=24.0,
                            kills={"Middle": 4, "BombsiteB": 3},
                        ),
                    )
                ],
                demos=2,
            )
        ],
        demo_ids=[DEMO_ID, MISSING_DEMO_ID],
    )
    # A SECOND MAP WHOSE MATCHES HAVE NO KNOWN ORDER, so that the golden holds
    # one rendered bar with ``newest = null`` (Story 4.9, verification
    # review). Every bar of the first map is ``true``, so the state that
    # separates "the newest is not among them" from "nobody knows which is
    # newest" reached no golden at all, and the mutation collapsing ``null``
    # to ``false`` in the view was caught only by older fixtures that happen
    # to default the field to ``None``.
    #
    # It is a whole map and not a single bar because the state is a property
    # of the map: the mark is the map's newest match, so within one chapter
    # the answer is known for every bar or for none. Two hand-imported demos
    # of one map is exactly the shape -- two matches, so the chapter does
    # carry match fractions, and no order, so it carries no mark.
    unordered = map_report(
        "de_dust2",
        [
            side(
                "T",
                [
                    round_type(
                        "eco",
                        4,
                        demos=2,
                        matches=2,
                        positions=[
                            position(
                                6.0,
                                [
                                    area(
                                        "LongA",
                                        4,
                                        {2: 3, 0: 1},
                                        matches_m=2,
                                        matches={2: 2, 0: 1},
                                        newest={2: None, 0: None},
                                    )
                                ],
                                4,
                                matches_m=2,
                            )
                        ],
                    )
                ],
                demos=2,
                matches=2,
            )
        ],
        demo_ids=["Dust2_vs_a", "Dust2_vs_b"],
    )
    # One crunch, so that the golden locks the anomaly chapter's shape and
    # place as well, and one CT advance, which since Story 4.5 is a habit
    # printed in its map chapter. The empty chapter is locked in a test of its
    # own -- both variants cannot be in the same output, and this is the one
    # in which the row's shape can be seen.
    return report(
        [entry, unordered],
        anomalies=[
            anomaly(
                map_name="de_nuke",
                area="Lobby",
                rounds=[anomaly_round(round_no=23, seconds=[30.0])],
                orientation=[(DEMO_ID, 0.89, 64)],
                m=4,
            ),
            anomaly(
                rule="ct_advance",
                map_name="de_nuke",
                area="Squeaky",
                rounds=[anomaly_round(round_no=23, seconds=[30.0], players=1)],
                orientation=[(DEMO_ID, 0.95, 98)],
                m=4,
            ),
        ],
    )


def test_the_whole_document_matches_the_golden_output() -> None:
    assert render(golden_report()) == GOLDEN


# --- Deaths and kills (Story 2.7) -----------------------------------------------


#: The number of rounds in :func:`death_report`'s block.
DEATH_ROUNDS = 4


def death_report(**kwargs) -> Report:
    """A report of one pistol-round block with the given deaths part.

    ``rounds_missing`` is filled in so that the deaths cover the whole sample
    -- otherwise the model's cross-check would reject every call in which the
    deathless rounds have not been counted by hand.
    """
    kwargs.setdefault(
        "rounds_missing", DEATH_ROUNDS - sum((kwargs.get("first") or {}).values())
    )
    entry = round_type(
        "pistol", DEATH_ROUNDS, death_report=deaths(**kwargs)
    )
    return report([map_report("de_ancient", [side("CT", [entry])])])


def test_a_round_type_gets_at_most_two_death_lines() -> None:
    """The bound: at most two rows per round type.

    The report already runs to hundreds of rows, and the deaths were added to
    explain the other rows and not to be a chapter of their own. The rows are
    counted from the **list rows**, not by a string search: the view is what
    the template sets.
    """
    view = view_of(
        death_report(
            first={"Cave": 3, "Long": 1},
            median=24.0,
            kills={"Middle": 4, "BombsiteB": 2},
        )
    )
    lines = view.maps[0].sides[0].round_types[0].lines
    labels = [line.label for line in lines]
    # Two as a literal and not as the constant: the constant compared with
    # itself is a tautology that would pass even when the limit is raised by
    # accident. The same rule as with pinning the schema version.
    assert len(lines) == 2
    assert MAX_DEATH_LINES == 2
    assert labels == ["ensimmäinen kuolema (mediaani 24,0 s)", "tapot alueittain"]


def test_the_first_death_line_reads_like_the_target_analysis() -> None:
    """*"Ensimmäinen kuolema mediaani 24 s, useimmin Cave (3/4
    kierroksesta)"*.
    """
    text = render(death_report(first={"Cave": 3, "Long": 1}, median=24.0))
    assert "- ensimmäinen kuolema (mediaani 24,0 s): Cave (3/4 kierroksesta)" in text
    assert "Long (1/4 kierroksesta)" in text


def test_the_kill_line_reads_like_the_target_analysis() -> None:
    """*"Tapot: Middle 4, BombsiteB 2"* -- the area and the count, largest
    first.
    """
    text = render(death_report(kills={"BombsiteB": 2, "Middle": 4}))
    assert (
        "- tapot alueittain: Middle (4/6 taposta), BombsiteB (2/6 taposta)"
        in text
    )


def test_the_kill_sample_is_kills_not_rounds() -> None:
    """The denominator is kills, and the row says so itself.

    The row is read on its own, far from the reading guide. "4/6
    kierroksesta" would in a four-round block be an outright impossible
    sentence.
    """
    view = view_of(death_report(kills={"Middle": 4, "BombsiteB": 2}))
    line = next(
        line
        for line in view.maps[0].sides[0].round_types[0].lines
        if line.label == "tapot alueittain"
    )
    assert [c.unit for c in line.claims] == ["taposta", "taposta"]
    assert [c.sample_text for c in line.claims] == [
        "4/6 taposta",
        "2/6 taposta",
    ]


def test_every_other_claim_still_counts_rounds() -> None:
    """The unit is an exception and not a new default."""
    assert Claim(text="Cave", n=1, m=2).sample_text == "1/2 kierroksesta"


def test_rounds_without_an_own_death_are_said_out_loud() -> None:
    """A round on which the team lost nobody does not vanish in silence."""
    text = render(death_report(first={"Cave": 2}, median=20.0, rounds_missing=2))
    assert "ei omia kuolemia 2 kierroksella" in text


def test_a_first_death_line_without_a_median_is_still_labelled() -> None:
    """A missing timing must not take the area away."""
    view = view_of(death_report(first={"Cave": 1}))
    assert (
        view.maps[0].sides[0].round_types[0].lines[0].label
        == "ensimmäinen kuolema"
    )


def test_a_round_type_where_nobody_died_still_says_so() -> None:
    """"Ei omia kuolemia 4 kierroksella" is an **observation**, not
    emptiness.

    It says that the team lost nobody -- a different thing from nothing being
    known about the round type. The row is therefore a bare label and a note
    without a single claim, and that is precisely the rule: a row is written
    when it has a claim **or** an observation.
    """
    view = view_of(death_report())
    lines = view.maps[0].sides[0].round_types[0].lines

    assert [line.label for line in lines] == ["ensimmäinen kuolema"]
    assert lines[0].claims == ()
    assert lines[0].note == "ei omia kuolemia 4 kierroksella"


def test_a_round_type_without_rounds_gets_no_death_line_at_all() -> None:
    """The guard's other branch: a bare label with neither will not do.

    Without this, the previous test would read as if the row were always
    written.
    """
    entry = round_type("pistol", 0, death_report=deaths())
    view = view_of(report([map_report("de_ancient", [side("CT", [entry])])]))

    assert view.maps[0].sides[0].round_types[0].lines == ()


def test_the_kill_line_stands_on_its_own_without_any_deaths() -> None:
    """The kill row does not need a death row for company.

    A round type on which the team killed but lost nobody is ordinary -- and
    the kill row must not vanish because the first-death row has no claims.
    """
    view = view_of(death_report(kills={"Middle": 2}))
    labels = [line.label for line in view.maps[0].sides[0].round_types[0].lines]

    assert labels == ["ensimmäinen kuolema", "tapot alueittain"]


def test_an_unknown_first_death_area_is_named_and_explained() -> None:
    """An unknown position is a different thing from an empty area -- and it
    is explained.

    A bare ``UNKNOWN_AREA in text`` would not prove the explanation:
    ``_area(None)`` returns exactly that string **as the claim's text**, so
    the claim would pass even if the flag were left unraised. The reading
    guide's sentence is a different string, and only it tells the reader what
    the name means.
    """
    text = render(death_report(first={None: 1}, median=9.0))
    assert f"- ensimmäinen kuolema (mediaani 9,0 s): {UNKNOWN_AREA} " in text
    assert "pelin aluenimeä ei saatu" in text


def test_an_unknown_kill_area_is_named_and_explained() -> None:
    """The same on the kills side: a kill without an area neither drops out
    nor goes unexplained.

    A test of its own, because the flag is raised by a different row from the
    first-death case -- a shared test would leave one of them unexercised.
    """
    text = render(death_report(kills={None: 2}))
    assert f"- tapot alueittain: {UNKNOWN_AREA} (2/2 taposta)" in text
    assert "pelin aluenimeä ei saatu" in text


def test_the_unknown_area_note_stays_away_when_every_death_area_is_known() -> None:
    """An explanation without a case would be a reading guide to something
    that is not in the report.
    """
    text = render(death_report(first={"Cave": 1}, median=9.0, kills={"Middle": 1}))
    assert "pelin aluenimeä ei saatu" not in text


def test_the_kill_note_explains_the_denominator() -> None:
    """The reading guide says once where the kills' denominator comes
    from.
    """
    text = render(death_report(kills={"Middle": 2}))
    assert "laskee tappoja eikä kierroksia" in text
    assert "ampujan" in text


def test_the_kill_note_is_absent_when_no_kill_line_was_written() -> None:
    """An explanation without a row would be a reading guide to something
    that is not in the report.
    """
    text = render(death_report(first={"Cave": 1}, median=9.0))
    assert "laskee tappoja eikä kierroksia" not in text


def test_the_pattern_threshold_also_applies_to_deaths() -> None:
    """On full buys only the repeating patterns are told -- of the deaths
    too.
    """
    entry = round_type(
        "full",
        10,
        death_report=deaths(
            first={"Cave": 4, "Long": 1},
            rounds_missing=5,
            median=20.0,
            kills={"Middle": 5, "Pit": 1},
        ),
    )
    text = render(report([map_report("de_ancient", [side("CT", [entry])])]))
    assert "Cave (4/5 kierroksesta)" in text
    assert "Long" not in text
    assert "Middle (5/6 taposta)" in text
    assert "Pit" not in text
    assert "harvinaisempaa havaintoa jäi pois" in text


def test_saving_rounds_keep_every_death_observation() -> None:
    """On saving rounds every observation is written."""
    text = render(death_report(first={"Cave": 3, "Long": 1}, median=20.0))
    assert "Cave" in text and "Long" in text


def test_exceeding_the_death_line_limit_is_an_error_not_a_quiet_growth(
    monkeypatch,
) -> None:
    """The guard exists and it bites.

    Exceeding the limit cannot come about with the present code, so it is
    constructed by lowering the limit. Without this test the guard would be a
    claim nothing verifies -- and such a guard disappears at the next edit.
    """
    monkeypatch.setattr(view_module, "MAX_DEATH_LINES", 1)
    with pytest.raises(PappascoutError, match="There were 2 death rows"):
        view_of(death_report(first={"Cave": 1}, median=9.0, kills={"Middle": 1}))


# --- The anomaly chapter (Story 2.5) --------------------------------------------


def anomaly_text(text: str) -> str:
    """The anomaly chapter's content. A missing chapter is an error, not an
    empty string.
    """
    return section_text(text, ANOMALY_HEADING)


#: The directions a crunch fixture's points get when a test names none.
DEFAULT_SOURCES = ["Arch", "TopofMid"]


def anomaly_round(
    *,
    round_no: int = 18,
    demo: str = DEMO_ID,
    round_type: str = "eco",
    seconds: list[float] | None = None,
    players: int = 2,
    sources: list[str] | None = None,
    alive: int | None = None,
    areas: list[str] | None = None,
    points: list[AnomalyPoint] | None = None,
) -> AnomalyRound:
    """One round row under an anomaly.

    ``seconds``, ``players`` and ``alive`` are a shortcut to one pair of
    numbers at every sample point; ``points`` is given when the points have
    **different** numbers -- and that case is exactly why a round does not
    carry one maximum.

    ``alive`` and ``areas`` are **only on a stack**, and ``None`` is their
    right value elsewhere: the two other rules do not count the living and do
    not ask where the crowd stood, and an invented figure does not stand out
    on the row from a measured one.

    ``sources`` is the crunch's and goes onto **every** point the shortcut
    builds (Story 4.5: the directions are a sample point's observation). A
    test whose points differ in their directions gives ``points`` itself.
    """
    return AnomalyRound(
        map_demo_id=demo,
        round_no=round_no,
        round_type=round_type,
        points=points
        if points is not None
        else [
            AnomalyPoint(
                sample_t_s=value,
                players=players,
                alive=alive,
                areas=list(areas or ()),
                sources=list(sources or ()),
            )
            for value in (seconds if seconds is not None else [30.0])
        ],
    )


def anomaly(
    *,
    rule: str = "crunch",
    map_name: str = "de_ancient",
    map_name_source: str = "map_demo_id",
    side: str = "CT",
    area: str = "TSideLower",
    rounds: list[AnomalyRound] | None = None,
    orientation: list[tuple[str, float, int]] | None = None,
    site: str | None = None,
    m: int = 3,
    small_sample: bool = False,
) -> Anomaly:
    """One anomaly row. The defaults are the calibration's Ancient round 18.

    ``round_types``, ``n`` and ``players_max`` are derived from the rounds,
    because the model watches that they match them -- the fixture must not be
    able to build a row that disagrees with itself.

    **A crunch by default since Story 4.5**: the CT advance left the anomaly
    chapter for the map chapters' habits block, so a test of the chapter's
    own mechanics needs a rule the chapter prints. A crunch round given
    without directions gets :data:`DEFAULT_SOURCES` on every point, because
    the model requires them there.
    """
    entries = rounds if rounds is not None else [anomaly_round()]
    if rule == "crunch":
        entries = [
            entry.model_copy(
                update={
                    "points": [
                        point
                        if point.sources
                        else point.model_copy(update={"sources": DEFAULT_SOURCES})
                        for point in entry.points
                    ]
                }
            )
            for entry in entries
        ]
    types = {entry.round_type for entry in entries}
    return Anomaly(
        rule=rule,
        map_name=map_name,
        map_name_source=map_name_source,
        side=side,
        area=area,
        site=site,
        round_types=[name for name in ROUND_TYPES if name in types],
        rounds=entries,
        orientation=[
            AreaOrientation(map_demo_id=demo, t_share=share, observations=count)
            for demo, share, count in (
                orientation
                if orientation is not None
                else [(entry.map_demo_id, 0.88, 24) for entry in entries[:1]]
            )
        ],
        players_max=max(entry.players_max for entry in entries),
        n=len(entries),
        m=m,
        small_sample=small_sample,
    )


def crunch_anomaly(**overrides) -> Anomaly:
    """A crunch row: the source areas are mandatory on every round."""
    overrides.setdefault("rule", "crunch")
    overrides.setdefault(
        "rounds", [anomaly_round(sources=["Arch", "TopofMid"])]
    )
    return anomaly(**overrides)


def stack_anomaly(**overrides) -> Anomaly:
    """A stack row: the site group, the living and the crowd's areas are
    mandatory, the orientation forbidden.

    Four defaults in one place, because the model watches them together: the
    area is the one the crowd stood on and has to be among the round's own
    areas, ``site`` names the group, and every round says how many players
    were alive. The orientation is empty -- the rule does not read it.
    """
    overrides.setdefault("rule", "stack")
    overrides.setdefault("area", "BombsiteB")
    overrides.setdefault("site", "B")
    overrides.setdefault("orientation", [])
    overrides.setdefault(
        "rounds",
        [
            anomaly_round(
                round_no=13,
                seconds=[15.0],
                players=4,
                alive=5,
                areas=["BombsiteB"],
            )
        ],
    )
    return anomaly(**overrides)


def test_the_anomaly_chapter_exists_even_without_anomalies() -> None:
    """An empty anomaly chapter is an observation: the rules were run, they
    stayed silent.
    """
    text = render(report([pistol_map()]))
    assert f"## {ANOMALY_HEADING}" in text
    assert "Ei poikkeamia" in anomaly_text(text)


def test_the_empty_chapter_says_what_was_run_and_on_what() -> None:
    """**"No anomalies" is an observation only about what was examined.**

    Four things without which the empty chapter would claim a measured
    negative about a blind spot as well: how many rounds the rules saw, how
    many rounds **each** of them can hit on, whether some demo's orientation
    was left empty and whether the site groups went unobtained from some
    demo.
    """
    text = anomaly_text(render(report([pistol_map()])))
    assert "CT-eteneminen, Crunch ja Stack" in text
    assert "2 kierrokselle" in text
    # The stack's own coverage number: it is not the crunch's number, because
    # a silenced demo is in the crunch's denominator but not in the stack's.
    assert "stack 1 kierroksella" in text
    assert "sokeita pisteitä ei ole" in text
    # The stack's blind spot is **in the reading guide** and not here: it is
    # written also when there are anomalies, and from two places the empty
    # chapter would set the same sentence twice.
    assert "siteryhmiä" not in text


def test_a_deferred_rule_is_still_named_when_there_is_one() -> None:
    """The setting must not go untested because the list is empty.

    ``ANOMALY_RULES_DEFERRED`` emptied in Story 2.14, and with that the whole
    coverage sentence would without this test be unexercised code -- it would
    come back to life only with the next deferred rule, by which time nobody
    remembers it exists. The number is the coverage's denominator, so it has
    to be kept exercised.
    """
    text = anomaly_text(
        render(report([pistol_map()], scan_=scan(rules_deferred=["rotate"])))
    )
    assert "Arkkitehtuuri nimeää 4 poikkeamasääntöä" in text
    assert "1 on toteuttamatta (rotate)" in text


def test_the_empty_chapter_names_the_blind_spots() -> None:
    """An empty orientation is a blind spot and not a measured negative."""
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                scan_=scan(demos_without_orientation=[DEMO_ID]),
            )
        )
    )
    assert "1 demo ei antanut" in text
    assert "sokea piste eikä havainto" in text


def test_the_empty_chapter_mentions_unclassified_rounds() -> None:
    """Unclassified rounds are outside the rules."""
    text = anomaly_text(render(report([pistol_map()], unclassified=4)))
    assert "4 kierrosta jäi kokonaan tutkimatta" in text


def test_the_empty_chapter_exists_in_an_empty_report() -> None:
    """A report without maps gets the anomaly chapter too."""
    assert "Ei poikkeamia" in anomaly_text(render(report()))


def test_an_anomaly_line_carries_area_sample_and_orientation() -> None:
    """The summary row: what, where, how often and on what grounds."""
    text = anomaly_text(render(report([pistol_map()], anomalies=[anomaly()])))
    assert "Crunch (`de_ancient`, CT-puoli, havaittu: eco): TSideLower" in text
    assert "1/3 kierroksesta" in text
    assert "T-osuus 0,88 alueen 24 havainnosta" in text


def test_the_round_line_carries_the_round_number() -> None:
    """The scout's next act is to open that round in the demo."""
    text = anomaly_text(render(report([pistol_map()], anomalies=[anomaly()])))
    assert "  - kierros 18 (eco): 2 pelaajaa" in text


def test_a_crunch_line_names_its_source_areas_per_round() -> None:
    """The matrix's row 2: in a crunch the source areas as well -- within the
    round.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    crunch_anomaly(
                        area="Middle",
                        rounds=[
                            anomaly_round(
                                round_no=2,
                                seconds=[15.0],
                                players=5,
                                sources=["Arch", "TopofMid"],
                            )
                        ],
                        orientation=[(DEMO_ID, 0.83, 60)],
                    )
                ],
            )
        )
    )
    assert "Crunch (`de_ancient`, CT-puoli, havaittu: eco): Middle" in text
    assert (
        "  - kierros 2 (eco): 5 pelaajaa, yhtä aikaa "
        "suunnista Arch ja TopofMid"
    ) in text


def test_two_crunch_rounds_never_merge_their_directions() -> None:
    """**Simultaneity does not cross the round boundary.**

    The union ("suunnista A, B, C ja D") would read as four simultaneous
    directions, which is the opposite of the definition. The round rows exist
    precisely to prevent this.

    **The narrower boundary is a sample point** since Story 4.5, and this
    fixture cannot reach it: each round here has one point. That invariant is
    pinned where it can be --
    :func:`test_a_crunch_round_entered_twice_says_it_was_not_simultaneous`
    and :func:`test_a_crunch_is_simultaneous_when_one_point_holds_every_direction`
    build rounds with two points and different directions.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    crunch_anomaly(
                        m=4,
                        rounds=[
                            anomaly_round(
                                round_no=3, seconds=[15.0], players=2,
                                sources=["Alley", "BombsiteB"],
                            ),
                            anomaly_round(
                                round_no=10, round_type="full", seconds=[15.0],
                                players=3,
                                sources=["Arch", "LowerTunnel", "TopofMid"],
                            ),
                        ],
                        orientation=[(DEMO_ID, 0.81, 54)],
                    )
                ],
            )
        )
    )
    assert "2/4 kierroksesta" in text
    assert "kierros 3 (eco): 2 pelaajaa, yhtä aikaa suunnista Alley ja BombsiteB" in text
    assert (
        "kierros 10 (default): 3 pelaajaa, yhtä aikaa suunnista Arch, "
        "LowerTunnel ja TopofMid"
    ) in text
    # The union of four directions is nowhere.
    assert "Alley, BombsiteB, Arch" not in text


def test_a_stack_line_names_the_site_its_group_and_the_survivors() -> None:
    """A stack row says what the rule measured -- and nothing else.

    On the summary row the area is **the area the crowd stood on** and the
    extra is the group, not the T share: the rule does not read the
    orientation, so a share would concern another question. On the round row
    the player count is a fraction, because four out of five and four out of
    four are different observations.

    The round row does not repeat a single area after the summary row has
    named it: one area is the summary's own figure, and the row would say the
    same word twice.
    """
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[stack_anomaly(m=9)]))
    )
    assert "Stack (`de_ancient`, CT-puoli, havaittu: eco): BombsiteB" in text
    assert "1/9 kierroksesta" in text
    assert "B-siten ryhmässä" in text
    assert "  - kierros 13 (eco): 4/5 pelaajaa" in text
    # The sample point is NOT on the row (Story 4.5). The rule still reads
    # 15 s and the legend still says so; what is gone is the seconds in the
    # round row, where a dense grid would have written a list of them.
    assert "kohdalla" not in text
    # There is no T share, because it was not measured.
    assert "T-osuus" not in text


def test_a_stack_round_row_names_the_areas_the_crowd_is_on() -> None:
    """Two areas is the observation the summary row cannot carry.

    "At most two areas" is the rule itself, so a row that named only the
    biggest of them would read as a crowd on one area where the rule saw it on
    two. This is the archive's Anubis round 4 in shape: ``BackofB`` 2 +
    ``BombsiteB`` 2, and the product owner's own "B stack".
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    stack_anomaly(
                        area="BackofB",
                        m=9,
                        rounds=[
                            anomaly_round(
                                round_no=4,
                                seconds=[15.0],
                                players=4,
                                alive=5,
                                areas=["BackofB", "BombsiteB"],
                            )
                        ],
                    )
                ],
            )
        )
    )
    assert "Stack (`de_ancient`, CT-puoli, havaittu: eco): BackofB" in text
    assert (
        "  - kierros 4 (eco): 4/5 pelaajaa, alueilla BackofB ja "
        "BombsiteB"
    ) in text


def test_a_one_area_stack_row_does_not_repeat_the_area() -> None:
    """The summary row has named it already, so the round row stays quiet.

    The alternative was measured against the report's own rows and rejected:
    "Alley ... alueella Alley" says the same word twice on a row whose whole
    job is the round number and the fraction. (The moment was on it too
    until Story 4.5 took it off.)
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    stack_anomaly(
                        area="Alley",
                        m=9,
                        rounds=[
                            anomaly_round(
                                round_no=14,
                                seconds=[15.0],
                                players=5,
                                alive=5,
                                areas=["Alley"],
                            )
                        ],
                    )
                ],
            )
        )
    )
    assert "havaittu: eco): Alley" in text
    assert "  - kierros 14 (eco): 5/5 pelaajaa" in text
    assert "alueella Alley" not in text
    assert "alueilla" not in text


def test_the_stack_legend_states_the_concentration_and_the_moment() -> None:
    """The reading guide describes the rule the code actually runs.

    Three claims that were wrong in it until Story 4.4: the area bound, the
    single sample point, and that the row's area is the crowd's own and not
    the site's. The numbers come from the report's own thresholds, so a
    changed setting changes the sentence.
    """
    text = render(report([pistol_map()], anomalies=[stack_anomaly()]))
    assert (
        "Osuma vaatii vähintään 4 pelaajaa enintään 2 saman siten ryhmän "
        "alueella 15 sekunnin kohdalla" in text
    )
    assert "Rivin alue on vain rivin nimilappu" in text
    assert "ilman ryhmää" in text
    # The old conditions are gone from the guide, not merely from the code.
    assert "sitellä itsellään" not in text
    # And two claims the guide must NOT make (round 1, items 4 and 7): that a
    # crowd in the map's middle cannot produce a row -- Inferno's Middle is
    # one of the archive's five -- and that the row's area holds most of the
    # crowd, which a tie decides by the alphabet.
    assert "kartan jaettu keski" not in text
    assert "jolla joukosta on suurin osa" not in text


def test_a_stack_line_never_claims_directions() -> None:
    """The directions are the crunch's observation; a stack does not count
    them.
    """
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[stack_anomaly()]))
    )
    assert "suunnista" not in text


def test_all_five_alive_reads_as_five_of_five() -> None:
    """The calibration's two extreme hits: 5/5 is a different observation
    from 4/5.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    stack_anomaly(
                        area="BombsiteA",
                        site="A",
                        m=12,
                        rounds=[
                            anomaly_round(
                                round_no=2,
                                seconds=[30.0],
                                players=5,
                                alive=5,
                                areas=["BombsiteA"],
                            ),
                            anomaly_round(
                                round_no=7,
                                seconds=[6.0],
                                players=4,
                                alive=5,
                                areas=["BombsiteA"],
                            ),
                        ],
                    )
                ],
            )
        )
    )
    assert "  - kierros 2 (eco): 5/5 pelaajaa" in text
    assert "  - kierros 7 (eco): 4/5 pelaajaa" in text


def test_the_stack_rows_sit_in_the_same_chapter_as_the_other_rules() -> None:
    """The chapter's rules share one chapter -- and the order comes from
    ``ANOMALY_RULES``.

    The anomaly chapter is the epic's most valuable output, and stack must
    not be left as a block of its own: the reader compares the rows with each
    other. The CT advance is **not** here since Story 4.5 -- it is a habit and
    sits in the map chapter (:func:`test_an_advance_is_a_habit_in_the_map_chapter`).
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[stack_anomaly(), crunch_anomaly()],
            )
        )
    )
    order = [
        text.index("Crunch ("),
        text.index("Stack ("),
    ]
    assert order == sorted(order)
    assert "CT-eteneminen (" not in text


def test_the_stack_legend_names_the_silenced_demos() -> None:
    """The silence has to be recorded also when there ARE anomalies.

    The empty chapter's text is then not set at all, so the coverage would go
    untold in precisely the report in which the reader sees rows from the
    other maps but not from the silenced one.

    **The reason clause is asserted and not only the tail.** Until Story 4.3
    this paragraph told the reader that on a map where A and B are stacked on
    different floors the distance to the site cannot say which one it is, and
    named Nuke as the case. That change is the proof it can -- on the other
    axis -- so the sentence is now about failing on *both* axes. Nothing
    pinned the old wording: the tail sentence was asserted and the clause
    carrying the claim was not, so it could have been replaced by anything
    and stayed green. That is the guard that stops guarding in silence, and
    this assertion is what closes it.
    """
    text = render(
        report(
            [pistol_map()],
            anomalies=[stack_anomaly()],
            scan_=scan(
                rounds_scanned=9,
                crunch_rounds=9,
                stack_rounds=4,
                demos_without_site_groups=["Nuke_vs_imuaijat"],
            ),
        )
    )
    assert "Stackin kattavuus on 4/9 CT-kierroksesta" in text
    assert "1 demo ilman siteryhmiä" in text
    assert "kummallakaan akselilla" in text
    assert "ei vaakatasossa eikä korkeudella" in text
    assert "muttei havainto siitä, ettei stackeja ollut" in text
    # The superseded reason must not come back: it was a claim about one
    # axis written as a claim about the map.
    assert "mikä tahansa" not in text
    assert "Alley, Arch" not in text


def test_a_crunch_label_says_the_types_are_observations_not_a_limit() -> None:
    """Crunch is not restricted to a round type, and the label says so."""
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    crunch_anomaly(
                        m=4,
                        rounds=[
                            anomaly_round(round_no=1, sources=["A", "B"]),
                            anomaly_round(
                                round_no=2, round_type="full", sources=["A", "B"]
                            ),
                        ],
                    )
                ],
            )
        )
    )
    assert "havaittu: eco, default" in text


def test_an_advance_never_claims_source_areas() -> None:
    """For an advance an empty list means "not asked" and not "no
    directions" -- and the habit row, where advances are printed since
    Story 4.5, says nothing about where anybody came from.
    """
    text = render(report([pistol_map()], anomalies=[_advance()]))
    assert "suunnista" not in text.split("## Lukuohje")[0]


def test_a_chapter_round_line_names_its_round_type() -> None:
    """The chapter's rules are not scoped by round type, so each round row
    says which type it was."""
    text = anomaly_text(render(report([pistol_map()], anomalies=[anomaly()])))
    assert "kierros 18 (eco): " in text


def test_the_round_row_never_enumerates_the_sample_points() -> None:
    """Story 4.5: the sample points are a tool, not the report's content.

    This row used to list them ("15 ja 30 s kohdalla"), and that was the last
    place ``[parse].snapshot_seconds`` reached the reader. The grid is now a
    dense internal series, so the same round would read
    "12/15/18/21/24 s kohdalla" -- a sentence about the settings file rather
    than about the opponent.

    **A negative guard, and deliberately a wide one.** It does not search for
    the old phrasing: a row that wrote the seconds some other way would slip
    past that and still be the defect. It searches for the seconds
    themselves, in a fixture whose two sample points are numbers that appear
    nowhere else on the row.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[anomaly(rounds=[anomaly_round(seconds=[15.0, 30.0])])],
            )
        )
    )
    row = text.split("- kierros 18 (eco):")[1].splitlines()[0]
    assert row.strip() == "2 pelaajaa, yhtä aikaa suunnista Arch ja TopofMid"
    assert "15" not in row
    assert "30" not in row
    assert "kohdalla" not in text


def test_two_demos_give_the_same_area_two_shares() -> None:
    """An average would be a number that has not been observed."""
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    anomaly(
                        rounds=[
                            anomaly_round(round_no=1, demo="demo-a"),
                            anomaly_round(round_no=2, demo="demo-b"),
                        ],
                        orientation=[("demo-a", 0.88, 24), ("demo-b", 0.84, 37)],
                    )
                ],
            )
        )
    )
    assert (
        "T-osuus 0,88 alueen 24 havainnosta; "
        "T-osuus 0,84 alueen 37 havainnosta"
    ) in text


def test_two_demos_make_the_round_line_name_its_demo() -> None:
    """The round number does not identify when the map has two demos."""
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    anomaly(
                        rounds=[
                            anomaly_round(round_no=1, demo="demo-a"),
                            anomaly_round(round_no=2, demo="demo-b"),
                        ],
                        orientation=[("demo-a", 0.88, 24), ("demo-b", 0.84, 37)],
                    )
                ],
            )
        )
    )
    assert (
        "kierros 1 (eco): 2 pelaajaa, yhtä aikaa suunnista Arch ja TopofMid "
        "-- `demo-a`"
    ) in text


def test_one_demo_leaves_the_identifier_out_of_the_round_line() -> None:
    """The guard's other branch: with one demo the id does not belong in the
    body.
    """
    text = anomaly_text(render(report([pistol_map()], anomalies=[anomaly()])))
    assert DEMO_ID not in text


def test_differing_counts_read_as_a_peak() -> None:
    """**The maximum must not come back as a per-moment claim.**

    Measured, MatureMayhem Anubis round 4: at 15 s five players out of five,
    at 30 s four. The row once read "5/5 pelaajaa 15 ja 30 s kohdalla" -- the
    maximum attached to **both** moments, a claim about data that does not
    exist. That was fixed by giving each moment its own number; Story 4.5
    cannot do that, because there are no moments on the row any more.

    What it says instead is ``jopa``: the most seen at any of the round's
    observed moments, marked as a peak, which is as true at fourteen sample
    points as at four. The defect the older test guarded against is still
    guarded -- 5/5 must not stand as the round's count -- it is refused by
    the word now rather than by the seconds.

    **``jopa`` and not ``enintään`` since Story 4.12** (the product owner,
    2026-09-26): ``enintään`` read as a cap. The word changed; what the
    number is did not. The old word is asserted absent from the row so a
    half-done rename cannot pass.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    stack_anomaly(
                        m=12,
                        rounds=[
                            anomaly_round(
                                round_no=4,
                                points=[
                                    AnomalyPoint(
                                        sample_t_s=15.0,
                                        players=5,
                                        alive=5,
                                        areas=["BombsiteB"],
                                        sources=[],
                                    ),
                                    AnomalyPoint(
                                        sample_t_s=30.0,
                                        players=4,
                                        alive=5,
                                        areas=["BombsiteB"],
                                        sources=[],
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        )
    )
    assert "  - kierros 4 (eco): jopa 5/5 pelaajaa" in text
    assert "enintään 5/5" not in text
    # The peak is marked as one. An unmarked "5/5 pelaajaa" would be the
    # old defect in new clothes: the peak read as the round's observation.
    assert "  - kierros 4 (eco): 5/5 pelaajaa" not in text
    assert "kohdalla" not in text


def test_an_advance_over_two_sample_points_reads_as_a_peak() -> None:
    """The same fault concerned all three rules, not only the stack.

    Measured, MatureMayhem Inferno round 2: at 15 s five players in Middle,
    at 30 s **one**. The row read "5 pelaajaa 15 ja 30 s kohdalla", which
    claimed five at a moment where there was one. It now says as many as
    five (``jopa``), which is what was observed.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    anomaly(
                        area="Middle",
                        rounds=[
                            anomaly_round(
                                round_no=2,
                                points=[
                                    AnomalyPoint(
                                        sample_t_s=15.0, players=5, sources=[]
                                    ),
                                    AnomalyPoint(
                                        sample_t_s=30.0, players=1, sources=[]
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        )
    )
    assert "  - kierros 2 (eco): jopa 5 pelaajaa" in text
    assert "  - kierros 2 (eco): 5 pelaajaa" not in text


def test_equal_counts_are_stated_without_a_peak_mark() -> None:
    """When every moment saw the same count, that count is an observation.

    The condition compares **all** the numbers, so ``jopa`` appears only
    where the moments really differ. Written on every row it would turn an
    observation into a peak and lose the difference between the two -- the
    mirror image of the fault the mark exists to prevent. ``enintään`` is
    asserted absent as well: it was the mark before Story 4.12, and a guard
    on the new word alone would not see the old one come back.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    stack_anomaly(
                        m=12,
                        rounds=[
                            anomaly_round(
                                round_no=4,
                                seconds=[15.0, 30.0],
                                players=4,
                                alive=5,
                                areas=["BombsiteB"],
                            )
                        ],
                    )
                ],
            )
        )
    )
    assert "  - kierros 4 (eco): 4/5 pelaajaa" in text
    assert "jopa" not in text
    assert "enintään" not in text


def test_a_stack_over_two_demos_also_names_them() -> None:
    """The same guard on a stack, although it has no orientation.

    The count is read **from the rounds** and not from the orientation for
    exactly this reason: read from the orientation, a stack's id would always
    be left out, and Ancient's two demos are in the same map chapter (Story
    2.11).
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    stack_anomaly(
                        m=18,
                        rounds=[
                            anomaly_round(
                                round_no=13,
                                demo="demo-a",
                                seconds=[15.0],
                                players=4,
                                alive=5,
                                areas=["BombsiteB"],
                            ),
                            anomaly_round(
                                round_no=16,
                                demo="demo-b",
                                seconds=[30.0],
                                players=4,
                                alive=5,
                                areas=["BombsiteB"],
                            ),
                        ],
                    )
                ],
            )
        )
    )
    assert "kierros 13 (eco): 4/5 pelaajaa -- `demo-a`" in text
    assert "kierros 16 (eco): 4/5 pelaajaa -- `demo-b`" in text


def test_a_small_sample_anomaly_is_marked_not_hidden() -> None:
    """One round is a valid sample and is marked as small."""
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[anomaly(m=1, small_sample=True)],
            )
        )
    )
    assert "1/1 kierroksesta" in text
    assert "pieni otanta" in text


def test_the_small_sample_mark_is_not_confused_with_the_label() -> None:
    """``--`` means only one thing on the row: a note.

    The label used to have the same separator, so the same mark meant two
    different things on the same row. The label's parts are in parentheses
    now.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[anomaly(m=1, small_sample=True)],
            )
        )
    )
    row = next(r for r in text.splitlines() if r.startswith("- "))
    assert row.count(" -- ") == 1
    assert row.endswith("pieni otanta")


def test_an_unrecognised_map_never_puts_its_identifier_in_the_body() -> None:
    """The body speaks in names; an unrecognised map is named in place.

    The label is **the same string** as on the traceability chapter's map
    row, so the reader can connect the row to the right map chapter.
    """
    entry = map_report(FACEIT_DEMO_ID, [side("CT", [round_type("eco", 1)])],
                       demo_ids=[FACEIT_DEMO_ID], source="unknown")
    text = render(
        report(
            [entry],
            anomalies=[
                anomaly(
                    map_name=FACEIT_DEMO_ID,
                    map_name_source="unknown",
                    rounds=[anomaly_round(demo=FACEIT_DEMO_ID)],
                    m=1,
                )
            ],
        )
    )
    chapter = anomaly_text(text)
    assert FACEIT_DEMO_ID not in chapter
    assert "kartta 1, nimeä ei tunnistettu" in chapter
    assert "kartta 1, nimeä ei tunnistettu" in traceability_text(text)


def test_the_anomaly_chapter_comes_before_the_map_chapters() -> None:
    """The anomalies are the epic's most valuable output and do not belong at
    the end.
    """
    text = render(report([pistol_map()], anomalies=[anomaly()]))
    headings = [heading for heading, _ in report_sections(text) if heading]
    assert headings.index(ANOMALY_HEADING) < headings.index(
        "`de_ancient` -- 2 kierrosta, 1 demo 1 ottelussa"
    )
    assert headings.index("Yhteenveto") < headings.index(ANOMALY_HEADING)


def test_the_anomaly_chapter_follows_the_missing_demos_chapter() -> None:
    """The order is summary, missing demos, anomalies, maps."""
    text = render(
        report(
            [pistol_map()],
            anomalies=[anomaly()],
            missing_demos=[MissingDemo(match=MISSING_DEMO_ID, reason="ei demoa")],
        )
    )
    headings = [heading for heading, _ in report_sections(text) if heading]
    assert headings.index("Puuttuvat demot") < headings.index(ANOMALY_HEADING)


def test_the_anomaly_lines_are_bullets_not_paragraphs() -> None:
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[anomaly(area="Ramp"), crunch_anomaly()],
            )
        )
    )
    rows = [row for row in text.splitlines() if row.strip()]
    assert len(rows) == 4  # two summary rows and two round rows
    assert all(row.lstrip().startswith("- ") for row in rows), rows


def test_the_most_repeated_anomaly_comes_first() -> None:
    """The chapter raises what repeats."""
    once = anomaly(area="Ramp", m=4)
    twice = anomaly(
        area="TSideLower",
        m=4,
        rounds=[anomaly_round(round_no=1), anomaly_round(round_no=2)],
    )
    text = anomaly_text(render(report([pistol_map()], anomalies=[once, twice])))
    assert text.index("TSideLower") < text.index("Ramp")


def test_the_chapter_has_a_line_cap_and_says_what_it_dropped() -> None:
    """The chapter is the report's first content chapter and must not grow
    without bound.

    The cap on death rows is structural, so exceeding it is an error. The
    number of anomalies is a property of the data, so an error would abort
    the run over data that cannot be chosen -- the bound is applied and the
    number left out is written out, as with the pattern threshold.
    """
    many = [
        anomaly(area=f"Alue{i:02d}", m=MAX_ANOMALY_LINES + 5)
        for i in range(MAX_ANOMALY_LINES + 3)
    ]
    text = anomaly_text(render(report([pistol_map()], anomalies=many)))
    rows = [r for r in text.splitlines() if r.startswith("- ")]
    # 20 summary rows + one note row.
    assert len(rows) == MAX_ANOMALY_LINES + 1
    assert "3 poikkeamaa jäi pois" in text
    assert "report.jsonissa" in text


def test_the_cap_note_is_absent_when_nothing_was_dropped() -> None:
    """The guard's other branch: a silent bound is not the only danger."""
    text = anomaly_text(render(report([pistol_map()], anomalies=[anomaly()])))
    assert "jäi pois" not in text


def test_the_chapter_heading_is_the_same_in_the_code_and_the_template() -> None:
    """The same guard as with the traceability chapter: two copies would
    drift.
    """
    assert f"## {ANOMALY_HEADING}" in template_text()


def test_the_legend_explains_what_the_t_share_means() -> None:
    """The reading guide says that the orientation is the demo's own
    observation.
    """
    legend = section_text(render(report([pistol_map()])), "Lukuohje")
    assert "demon oma havainto" in legend
    assert "molempien joukkueiden" in legend


def test_the_legend_names_the_thresholds_from_the_report() -> None:
    """The thresholds are read from the report and not invented in the
    rendering.

    An adjusted ``settings.toml`` shows in the report's text only if the text
    comes from the report -- the same rule as with the pattern threshold.
    """
    legend = section_text(render(report([pistol_map()])), "Lukuohje")
    assert "vähintään 0,80" in legend
    assert "vähintään 5 havaintoa näytepistettä kohden" in legend
    assert "enintään 30 sekunnin kohdalla" in legend
    assert "9 sekuntia aiemmin" in legend


def test_the_legend_follows_a_changed_threshold() -> None:
    """A guard that the number is not hardcoded.

    ``crunch_lookback_s`` was added to this report's thresholds in Story 4.6
    and asserted on by nothing -- the legend's sentence would have gone on
    saying 9 seconds under any setting and the golden report would still have
    matched, because the golden is rendered at the default. The look-back is
    the one number in this paragraph a reader cannot check against a row, so
    the row for it is here.
    """
    legend = section_text(
        render(
            report(
                [pistol_map()],
                thresholds_used={
                    "thresholds": {
                        "small_sample_rounds": SMALL_SAMPLE,
                        "team_identity_min_common": MIN_COMMON,
                        "advance_t_share": 0.9,
                        "advance_area_min_observations_per_point": 10,
                        "advance_max_sample_s": 15.0,
                        "advance_min_players": 2,
                        "crunch_min_players": 3,
                        "crunch_min_sources": 3,
                        "crunch_lookback_s": 6.0,
                    }
                },
            )
        ),
        "Lukuohje",
    )
    assert "vähintään 0,90" in legend
    assert "vähintään 10 havaintoa näytepistettä kohden" in legend
    assert "enintään 15 sekunnin kohdalla" in legend
    assert "Vähintään 2 pelaajaa alueella" in legend
    assert "Vähintään 3 pelaajaa ja 3 eri suuntaa" in legend
    assert "6 sekuntia aiemmin" in legend
    assert "9 sekuntia aiemmin" not in legend


def test_the_legend_says_the_rule_in_words_when_the_look_back_is_absent() -> None:
    """An old report has no ``crunch_lookback_s``, and the sentence must still
    be true.

    The rendering falls back to a wording that names no number at all (the
    exact phrase is in the assertion below) rather than printing one it does
    not have. The alternative it must not take is the one this branch exists
    to prevent: writing the code's default beside a report that was produced
    with some other value. The branch had no test, so the fallback could have
    been deleted or turned into a hardcoded 9 in silence.
    """
    legend = section_text(
        render(
            report(
                [pistol_map()],
                thresholds_used={
                    "thresholds": {
                        "small_sample_rounds": SMALL_SAMPLE,
                        "team_identity_min_common": MIN_COMMON,
                        "crunch_min_players": 2,
                        "crunch_min_sources": 2,
                    }
                },
            )
        ),
        "Lukuohje",
    )
    assert "pelaajan oma alue hetkeä aiemmin" in legend
    assert "sekuntia aiemmin" not in legend


def test_the_legend_defines_both_rules() -> None:
    """Without the definitions the rules' asymmetry is invisible.

    The reader cannot otherwise know why an area appears on an ``eco`` row
    but not on a ``default`` row.
    """
    legend = section_text(render(report([pistol_map()])), "Lukuohje")
    assert "**CT-eteneminen**" in legend
    assert "**Crunch**" in legend
    assert "säästökierroksella" in legend
    assert "ei ole rajattu kierrostyyppiin" in legend


def test_the_legend_is_written_even_for_an_empty_chapter() -> None:
    """The reader of a clean report needs the method more than anyone.

    The rationale differs from the reading guide's other paragraphs: these do
    not explain a row that is in the report but what was measured.
    """
    legend = section_text(render(report()), "Lukuohje")
    assert "demon oma havainto" in legend
    assert "**Crunch**" in legend


def test_the_areas_stay_in_english_in_the_anomaly_chapter() -> None:
    """Callouts in English, the text in Finnish -- the same rule as
    elsewhere.
    """
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[
                    crunch_anomaly(
                        rounds=[
                            anomaly_round(
                                sources=["SideEntrance", "TSideUpper"]
                            )
                        ]
                    )
                ],
            )
        )
    )
    assert "SideEntrance" in text
    assert "TSideUpper" in text


def test_the_anomaly_chapter_carries_no_interpretation() -> None:
    """No interpretation and no counter-strategy -- only the observation."""
    text = anomaly_text(render(report([pistol_map()], anomalies=[anomaly()])))
    for word in ("fake", "rush", "kannattaa", "suositus", "vastaus"):
        assert word not in text.lower()


def test_a_single_player_is_not_written_in_the_plural() -> None:
    """Four of the six calibrated hits are one player's observation."""
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[anomaly(rounds=[anomaly_round(players=1)])],
            )
        )
    )
    assert "kierros 18 (eco): 1 pelaaja" in text


def test_every_anomaly_rule_has_a_finnish_name_in_the_view() -> None:
    """The view indexes the map directly, so a missing name breaks it."""
    for rule in ANOMALY_RULES:
        assert ANOMALY_RULE_FI[rule]


# --- Pruning (Story 2.13) -------------------------------------------------------

#: Utility's targets in :func:`pruning_map`'s eco block: nine targets on one
#: row. Measured, ten rows had between five and nine targets, and such a row
#: is a list and not a pattern.
#:
#: **Five of the nine repeat at least three times** (2026-09-11). ``eco`` is
#: a filtered round type now, so the pattern threshold reaches this row
#: before rule 4 does: with only two targets above the threshold the row
#: would already be at the limit and rule 4 would prune nothing, and the
#: tests that watch rule 4 would pass without the rule existing.
PRUNE_UTILITY = {
    "BombsiteA": 4,
    "Palace": 4,
    "Connector": 3,
    "Ramp": 3,
    "Apartments": 3,
    "Catwalk": 1,
    "Jungle": 1,
    "Underpass": 1,
    "Window": 1,
}

#: The kill areas in the same block: nine areas on one row. Five of them
#: repeat at least three times, for the same reason as in
#: :data:`PRUNE_UTILITY` -- rule 5's limit is three, so fewer than four
#: surviving areas would leave the rule nothing to do.
PRUNE_KILLS = {
    "BombsiteA": 5,
    "Palace": 4,
    "Connector": 4,
    "Ramp": 3,
    "Apartments": 3,
    "Catwalk": 1,
    "Jungle": 1,
    "Underpass": 1,
    "Window": 1,
}

#: Only the named sample point off (rule 3). The default is to keep it, so
#: this is the only rule whose switching **on** is a separate choice.
SKIP_45 = ReportSettings(skip_sample_seconds=[45.0])


def pruning_map() -> MapReport:
    """A map every block of which touches a different pruning rule.

    One fixture and not five, because the rules affect each other: rule 1
    drops a row rule 2 would otherwise merge, pattern filtering can drop a
    row before pruning gets there, and the unpruned block is the point of
    comparison for all of them. Five separate fixtures would never show the
    order.

    * **eco** -- a saturated armour row (rule 1), an armed row that is
      **not** saturated, four time sample points (rule 3), nine utility
      targets (rule 4) and nine kill areas (rule 5).
    * **force** -- identical equipment rows (rule 2).
    * **half-buy** -- differing equipment rows (1 armed, 3 armoured): the I/O
      matrix's row on which both rows stay.
    * **default** -- a block in which **pattern filtering bites**: the
      armour row and the 45 s sample point fall below the threshold, so
      neither is ever built and rule 3 has nothing to skip. It was precisely
      that interaction that broke the story's core promise on review round
      1.
    * **pistol** -- saturated and identical equipment rows, four targets,
      five kill areas and a 45 s sample point. None of them is pruned.

    **Every block but the pistol one is pattern-filtered since 2026-09-11**,
    and the fixture had to be re-measured for it. Two things changed, and
    both are the same requirement -- *a rule can only be watched where it
    has something left to do*:

    1. **What each row observes now repeats often enough to survive the
       threshold.** Before, the eco, force and half-buy blocks were written
       round by round, so a bar of ``1`` reached the pruning rules; now it
       does not reach them, and a fixture left as it was would have tested
       the rules by deleting their input.
    2. **The default block has four rounds and not two.** The threshold is
       capped at the block's round count, so a two-round block filters at 2
       -- and at 2 the saturated row (``5`` on two rounds out of two) passes
       the threshold and rule 1 drops it, which is the exact opposite of
       what this block is here to show. Four rounds keeps the block at the
       report's own threshold of 3, where the row falls below it. The cost
       is that the block is no longer a small sample; the small-sample mark
       is watched elsewhere.
    """
    return map_report(
        "de_mirage",
        [
            side(
                "T",
                [
                    round_type(
                        "eco",
                        4,
                        positions=[
                            position(6.0, [area("Middle", 4, {2: 4})], 4),
                            position(15.0, [area("Middle", 4, {2: 4})], 4),
                            position(30.0, [area("Middle", 4, {1: 4})], 4),
                            position(45.0, [area("Middle", 4, {1: 3, 0: 1})], 4),
                        ],
                        utility=[
                            use("smoke", "TSpawn", target, n=n, m=4)
                            for target, n in PRUNE_UTILITY.items()
                        ],
                        players_armed=armed(4, {0: 4}),
                        players_armored=armored(4, {5: 4}),
                        death_report=deaths(
                            first={"Palace": 3},
                            rounds_missing=1,
                            kills=PRUNE_KILLS,
                        ),
                    ),
                    round_type(
                        "force",
                        3,
                        players_armed=armed(3, {3: 3}),
                        players_armored=armored(3, {3: 3}),
                    ),
                    round_type(
                        "half",
                        2,
                        players_armed=armed(2, {1: 2}),
                        players_armored=armored(2, {3: 2}),
                    ),
                    round_type(
                        "full",
                        SMALL_SAMPLE + 1,
                        positions=[
                            position(
                                6.0,
                                [area("Middle", SMALL_SAMPLE + 1, {2: 4})],
                                SMALL_SAMPLE + 1,
                            ),
                            position(
                                45.0,
                                [area("Middle", SMALL_SAMPLE + 1, {1: 2, 0: 2})],
                                SMALL_SAMPLE + 1,
                            ),
                        ],
                        players_armored=armored(SMALL_SAMPLE + 1, {5: 2, 4: 2}),
                        death_report=deaths(
                            first={"Palace": 1, "Ramp": 1},
                            rounds_missing=2,
                            median=20.0,
                        ),
                    ),
                ],
            ),
            side(
                "CT",
                [
                    round_type(
                        "pistol",
                        2,
                        positions=[
                            position(30.0, [area("Middle", 2, {2: 2})], 2),
                            position(45.0, [area("Middle", 2, {1: 2})], 2),
                        ],
                        utility=[
                            use("flashbang", "CTSpawn", target, n=n, m=2)
                            for target, n in {
                                "BombsiteA": 2,
                                "Connector": 1,
                                "Jungle": 1,
                                "Palace": 1,
                            }.items()
                        ],
                        players_armed=armed(2, {5: 2}),
                        players_armored=armored(2, {5: 2}),
                        death_report=deaths(
                            first={"Connector": 2},
                            kills={
                                "BombsiteA": 3,
                                "Palace": 2,
                                "Connector": 1,
                                "Jungle": 1,
                                "Window": 1,
                            },
                        ),
                    )
                ],
            ),
        ],
        demo_ids=["Mirage_vs_karsinta"],
    )


def pruning_report() -> Report:
    """A report that holds :func:`pruning_map` and nothing else."""
    return report([pruning_map()])


def content_rows(text: str) -> list[str]:
    """The map chapters' rows -- the number the epic's metric concerns.

    The same bound as :func:`observation_rows`'s, but the italic notes are
    included: pruning's price is a row even when that row is a note, and
    without them the measurement would make pruning look more effective than
    it is.
    """
    body = text.split(MAP_HEADING_START)[1].split("## Kierrosliite")[0]
    return [row for row in body.splitlines() if row.startswith("- ")]


def map_chapter(text: str) -> str:
    """The map chapter whole -- the part pruning can touch.

    The golden locks this and not the whole document: the summary, the
    anomaly chapter, the round appendix, the reading guide's standing
    paragraphs and the traceability chapter are already locked in
    :data:`GOLDEN`, and as two copies any other report change would break two
    goldens over one thing.
    """
    return MAP_HEADING_START + text.split(MAP_HEADING_START)[1].split(
        "## Kierrosliite"
    )[0].rstrip(
        "\n"
    )


def block(text: str, heading: str) -> str:
    """One round-type block's rows.

    A block and not the whole report, because every pruning rule is
    per round type: the claim "the row vanished" has to be made about the
    block it was supposed to vanish from, or the same claim would pass even
    when the row vanished from the wrong block.

    Since Story 4.12 the round type is a section (``### Eco``) and the block
    under it is headed by its side; this takes the section's **first**
    block, which on the one-side reports these tests build is the only one.
    """
    section = text.split(f"\n### {heading}\n", 1)[1]
    part = section.split("\n**", 1)[1]
    rows: list[str] = []
    for row in part.splitlines()[1:]:
        if not row.strip():
            if rows:
                break
            continue
        rows.append(row)
    return "\n".join(rows)


def threshold_note(text: str, heading: str = "Default") -> str:
    """The block's pattern-filtering note -- **a claim about the data**, not
    presentation.

    A helper of its own, because it is this row that is item A: pruning must
    not change it, and making the claim about the whole block would pass even
    when the note changed and some other row vanished at the same time.
    """
    rows = [
        row
        for row in block(text, heading).splitlines()
        if "kuviot, jotka toistuvat" in row or "kynnystä ei ollut" in row
    ]
    return rows[0] if rows else ""


# --- Every rule off: the report is character for character the same ------------

#: The golden of :func:`pruning_map`'s map chapter with **pruning entirely
#: off**.
#:
#: The claim is a regression guard: pruning does not change the map chapter
#: in any way when every rule is switched off. The fixture triggers all five
#: rules, so the test also fails if some rule prunes while its setting is
#: off -- and that is the fault it is primarily looking for.
#:
#: **The provenance was reproducible against the code before Story 2.13**
#: (baseline ``e9a8c88``), by copying this file's ``pruning_map()`` into a
#: worktree at that commit and rendering it there without the settings
#: parameter. **That reproduction no longer holds, and it must not be
#: attempted** (2026-09-11): the pattern threshold now reaches ``eco``,
#: ``force`` and ``half`` and is capped at the block's round count, so the
#: unpruned chapter at ``e9a8c88`` is a different text on purpose. The
#: fixture's numbers were raised in the same change, which would make the
#: comparison meaningless even if the filter had not moved.
#:
#: The claim the repository can still check by itself on every run is the
#: one that matters here: **this text does not change** when pruning is off.
#: Story 2.13's own evidence -- the empty ``diff`` against the archive's
#: real reports -- stands as a record of that story and is in the spec's
#: Manual checks section; it is not re-runnable against today's renderer,
#: and the measurement that replaces it is the re-rendered report recorded
#: with the 2026-09-11 change.
#: Re-set in Story 4.12 for the buy-class order. What changed, exactly: the
#: side headings became side rows, CT first; each block heading's label
#: changed from its round type to its side, under a ``### <round type>``
#: section; the blocks run in the new order. Every block's body lines, and
#: the rest of each heading line, are unchanged.
GOLDEN_PRUNING_OFF_CHAPTER = """\
## `de_mirage` -- 15 kierrosta, 1 demo 1 ottelussa

- **Kartat:**
  - ei otteluindeksissä (`Mirage_vs_karsinta`)

- **CT-puoli:** 2 kierrosta 1 ottelussa
- **T-puoli:** 13 kierrosta 1 ottelussa

### Pistooli

**CT-puoli** (2 kierrosta 1 ottelussa, voitettu 0-2) -- pieni otanta
- **`Nuke_vs_a` -- häviö** (kierros 1)
  - *kierros ratkesi ennen ensimmäistä näytepistettä*
- **`Nuke_vs_a` -- häviö** (kierros 2)
  - *kierros ratkesi ennen ensimmäistä näytepistettä*
- 30 s: Middle 2 (2/2 kierroksesta)
- 45 s: Middle 1 (2/2 kierroksesta)
- valo: CTSpawn -> BombsiteA (arvio) 0-5 s (2/2 kierroksesta), CTSpawn -> Connector (arvio) 0-5 s (1/2 kierroksesta), CTSpawn -> Jungle (arvio) 0-5 s (1/2 kierroksesta), CTSpawn -> Palace (arvio) 0-5 s (1/2 kierroksesta)
- aseistettuja ostoajan lopussa: 5 (2/2 kierroksesta)
- panssaroituja ostoajan lopussa: 5 (2/2 kierroksesta)
- ensimmäinen kuolema: Connector (2/2 kierroksesta)
- tapot alueittain: BombsiteA (3/8 taposta), Palace (2/8 taposta), Connector (1/8 taposta), Jungle (1/8 taposta), Window (1/8 taposta)

### Force

**T-puoli** (3 kierrosta 1 ottelussa, voitettu 0-3) -- vain toistuvat kuviot
- aseistettuja ostoajan lopussa: 3 (3/3 kierroksesta)
- panssaroituja ostoajan lopussa: 3 (3/3 kierroksesta)
- ensimmäinen kuolema: ei omia kuolemia 3 kierroksella
- *Vain kuviot, jotka toistuvat kaikilla 3 kierroksella; jokainen havainto ylitti kynnyksen.*

### Eco

**T-puoli** (4 kierrosta 1 ottelussa, voitettu 0-4) -- vain toistuvat kuviot
- 6 s: Middle 2 (4/4 kierroksesta)
- 15 s: Middle 2 (4/4 kierroksesta)
- 30 s: Middle 1 (4/4 kierroksesta)
- 45 s: Middle 1 (3/4 kierroksesta)
- savu: TSpawn -> BombsiteA (arvio) 0-5 s (4/4 kierroksesta), TSpawn -> Palace (arvio) 0-5 s (4/4 kierroksesta), TSpawn -> Apartments (arvio) 0-5 s (3/4 kierroksesta), TSpawn -> Connector (arvio) 0-5 s (3/4 kierroksesta), TSpawn -> Ramp (arvio) 0-5 s (3/4 kierroksesta)
- aseistettuja ostoajan lopussa: 0 (4/4 kierroksesta)
- panssaroituja ostoajan lopussa: 5 (4/4 kierroksesta)
- ensimmäinen kuolema: Palace (3/3 kierroksesta) -- ei omia kuolemia 1 kierroksella
- tapot alueittain: BombsiteA (5/23 taposta), Connector (4/23 taposta), Palace (4/23 taposta), Apartments (3/23 taposta), Ramp (3/23 taposta)
- *Vain kuviot, jotka toistuvat vähintään 3 kierroksella; 8 harvinaisempaa havaintoa jäi pois.*

### Puoliosto

**T-puoli** (2 kierrosta 1 ottelussa, voitettu 0-2) -- pieni otanta -- vain toistuvat kuviot
- aseistettuja ostoajan lopussa: 1 (2/2 kierroksesta)
- panssaroituja ostoajan lopussa: 3 (2/2 kierroksesta)
- ensimmäinen kuolema: ei omia kuolemia 2 kierroksella
- *Vain kuviot, jotka toistuvat kaikilla 2 kierroksella; jokainen havainto ylitti kynnyksen.*

### Default

**T-puoli** (4 kierrosta 1 ottelussa, voitettu 0-4) -- vain toistuvat kuviot
- 6 s: Middle 2 (4/4 kierroksesta)
- ensimmäinen kuolema (mediaani 20,0 s, 2/4 kierroksesta): ei omia kuolemia 2 kierroksella
- *Vain kuviot, jotka toistuvat vähintään 3 kierroksella; 5 harvinaisempaa havaintoa jäi pois.*"""


def test_with_every_rule_off_the_map_chapter_is_what_it_was() -> None:
    """The story's most important test: pruning changes nothing else.

    Substring claims are not enough for this: they do not see the rows'
    order, the claims' order within a row, nor the blocks' notes, and those
    are exactly what "character for character the same" means.
    """
    text = render(pruning_report(), NO_PRUNING)
    assert map_chapter(text) == GOLDEN_PRUNING_OFF_CHAPTER
    # And the rest of the document carries no trace of pruning either: the
    # reading guide has no paragraph about a rule that is off, and the
    # summary has no row about rules that are not there. The map chapter is
    # locked into the golden, and these two cover what pruning could change
    # elsewhere -- the other chapters are locked in :data:`GOLDEN`.
    assert "[report]." not in section_text(text, "Lukuohje")
    assert "Karsinnan säännöt" not in summary_text(text)


def test_the_summary_row_appears_only_when_a_rule_is_on() -> None:
    """Every rule off -> no row: the report is as it was.

    The row says with which rules the report was written. When none is on,
    there is nothing to report -- and writing the row would break the story's
    most important promise, which is a report character for character the
    same as before Story 2.13. One rule is enough to bring the row, and the
    row then lists **all** the values, the switched-off ones included.
    """
    assert "Karsinnan säännöt" not in summary_text(
        render(pruning_report(), NO_PRUNING)
    )
    one_rule = ReportSettings(
        drop_saturated_equipment_lines=False,
        merge_equal_equipment_lines=False,
        max_utility_targets=0,
        max_kill_areas=1,
    )
    summary = summary_text(render(pruning_report(), one_rule))
    assert "Karsinnan säännöt" in summary
    assert "max_kill_areas 1" in summary
    assert "drop_saturated_equipment_lines ei" in summary


def test_pruning_never_touches_the_report_model() -> None:
    """``report.json`` is the source of traceability: pruning does not write
    into it.

    The model is serialised before and after the rendering and compared as
    bytes. A pruned value is therefore still on the machine, and switching
    the setting back needs only a new rendering -- not a re-aggregation.
    """
    entry = pruning_report()
    before = entry.model_dump_json()
    render(entry)
    render(entry, NO_PRUNING)
    assert entry.model_dump_json() == before


def test_every_rule_is_its_own_setting() -> None:
    """The product owner can switch any rule off without a code change.

    One at a time: switching each rule off brings back its own row, and one
    setting does not drive two rules.
    """
    entry = pruning_report()
    with_defaults = render(entry)

    without_saturated = render(
        entry, ReportSettings(drop_saturated_equipment_lines=False)
    )
    assert "panssaroituja ostoajan lopussa: 5 (4/4" in block(
        without_saturated, "Eco"
    )
    assert "- panssaroituja ostoajan lopussa" not in block(with_defaults, "Eco")

    without_merge = render(entry, ReportSettings(merge_equal_equipment_lines=False))
    assert MERGED_EQUIPMENT_LABEL not in without_merge
    assert MERGED_EQUIPMENT_LABEL in with_defaults

    assert "45 s:" in block(with_defaults, "Eco")
    assert "45 s:" not in block(render(entry, SKIP_45), "Eco")

    # The row each limit brings back has to be one the **limit** removed:
    # the pattern threshold reaches this block too now, and a target seen on
    # one round out of four is gone before the limit is consulted -- such a
    # row would show the rule working while the rule did nothing.
    without_target_limit = render(entry, ReportSettings(max_utility_targets=0))
    assert "Apartments" in block(without_target_limit, "Eco")
    assert "Apartments" not in block(with_defaults, "Eco")

    without_kill_limit = render(entry, ReportSettings(max_kill_areas=0))
    assert "Apartments (3/23 taposta)" in block(without_kill_limit, "Eco")
    assert "Apartments (3/23 taposta)" not in block(with_defaults, "Eco")


# --- Item A: pruning does not change a claim about the data ------------------


PRUNING_VARIANTS = {
    "all defaults": DEFAULT_PRUNING,
    "rule 3 on": SKIP_45,
    "saturated only": ReportSettings(
        merge_equal_equipment_lines=False,
        max_utility_targets=0,
        max_kill_areas=0,
    ),
    "sample point only": ReportSettings(
        drop_saturated_equipment_lines=False,
        merge_equal_equipment_lines=False,
        skip_sample_seconds=[45.0],
        max_utility_targets=0,
        max_kill_areas=0,
    ),
}


@pytest.mark.parametrize("name", sorted(PRUNING_VARIANTS))
def test_the_pattern_threshold_note_is_the_same_with_and_without_pruning(
    name: str,
) -> None:
    """Item A, review round 1: the block's threshold note is **a claim about
    the data**.

    The number of observations the threshold dropped is not a presentation
    choice but an observation of what did not repeat enough. If pruning short
    circuited the row builder, the counter would shrink along with the
    pruning and the block would say *"jokainen havainto ylitti kynnyksen"* in
    a report in which one did not.

    In the fixture's ``default`` block both the saturated equipment row and
    the 45 s sample point fall below the threshold, so both pruning rules hit
    a row that would not be written anyway.

    **Rule 3 is the exception since Story 4.5, and it is compared against
    the report that never had the point.** A skipped sample point is the
    analysis's grid, not a row the report dropped, so its observations are
    not "harvinaisempaa" in the block's note -- the dense grid doubled that
    count once (97 -> 204) with nothing on the page to account for it. So
    with rule 3 on, the note must equal the note of the same report with the
    skipped points removed from ``report.json`` and pruning off: hiding a
    point and never having had it read the same.
    """
    entry = pruning_report()
    settings = PRUNING_VARIANTS[name]
    plain = threshold_note(render(entry, NO_PRUNING))
    assert "harvinaisempaa havaintoa jäi pois" in plain
    expected = (
        threshold_note(
            render(_without_time_points(entry, settings.skip_sample_seconds),
                   NO_PRUNING)
        )
        if settings.skip_sample_seconds
        else plain
    )
    assert threshold_note(render(entry, settings)) == expected
    if settings.skip_sample_seconds:
        # And the removal is visible: the fixture's 45 s point carries
        # observations the threshold drops, so the two notes differ.
        assert expected != plain


def _without_time_points(entry: Report, seconds) -> Report:
    """The same report with the named time sample points taken out of
    every block, as a parse that never sampled them would have written it."""
    hidden = {float(value) for value in seconds}
    data = entry.model_dump(mode="json")
    for map_body in data["maps"]:
        for side_body in map_body["sides"]:
            for type_body in side_body["round_types"]:
                type_body["positions"] = [
                    p
                    for p in type_body["positions"]
                    if not (
                        p["sample_kind"] == "time" and p["seconds"] in hidden
                    )
                ]
    return Report.model_validate(data)


def test_a_row_the_threshold_already_dropped_is_not_claimed_as_pruned() -> None:
    """Item A2: the reading guide does not claim to have pruned a row that
    was not written.

    Rule 3 leaves the 45 s sample point unwritten, but here the threshold
    got there first: the point's only visible bar was seen on two rounds out
    of four, so the row is never built. Rule 3 therefore removed nothing,
    and it must not say that it did -- the missing row's reason is the
    threshold, and the block's own note says so.

    **The rule this is asked of changed on 2026-09-11**, and the reason is
    the cap. It used to be rule 1, on a two-round block whose saturated
    armour row the threshold dropped before rule 1 could see it. Saturation
    means the one bar carries every round (``n = m``) and the threshold is
    now capped at the block's round count, so a saturated row always clears
    it: that combination no longer exists, and a test built on it would
    watch an impossible state. Rule 3's row has no such tie between ``n``
    and ``m``, so the order of the two mechanisms is still observable
    there.
    """
    entry = report(
        [
            map_report(
                "de_nuke",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "full",
                                SMALL_SAMPLE + 1,
                                positions=[
                                    position(
                                        6.0,
                                        [area("Middle", SMALL_SAMPLE + 1, {2: 4})],
                                        SMALL_SAMPLE + 1,
                                    ),
                                    position(
                                        45.0,
                                        [
                                            area(
                                                "Middle",
                                                SMALL_SAMPLE + 1,
                                                {1: 2, 0: 2},
                                            )
                                        ],
                                        SMALL_SAMPLE + 1,
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry, SKIP_45)
    assert "6 s: Middle 2 (4/4 kierroksesta)" in text
    assert "45 s:" not in text
    legend = section_text(text, "Lukuohje")
    assert "Näytepistettä 45 s ei kirjoiteta" not in legend
    assert "[report]." not in legend


def test_a_pruned_row_does_not_leave_its_explanation_behind() -> None:
    """A dropped row's explanation does not stay in the reading guide.

    The only unknown area is on the 45 s sample point, which is left
    unwritten. The reading guide would otherwise explain a mark that is not
    in the report -- the same fault as a pruning paragraph about a rule that
    did not hit.
    """
    entry = report(
        [
            map_report(
                "de_nuke",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                2,
                                positions=[
                                    position(6.0, [area("Ramp", 2, {2: 2})], 2),
                                    position(45.0, [area(None, 2, {1: 2})], 2),
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    assert UNKNOWN_AREA in render(entry, NO_PRUNING)
    assert UNKNOWN_AREA not in render(entry, SKIP_45)


# --- Rule 1: the saturated equipment row --------------------------------------


def test_a_saturated_equipment_line_is_left_out() -> None:
    """I/O matrix: the default block, 5 armoured on every round."""
    eco = block(render(pruning_report()), "Eco")
    assert "- panssaroituja ostoajan lopussa" not in eco
    # The armed row is not saturated (0), so it stays: the rule concerns a
    # saturated reading and not equipment rows in general.
    assert "aseistettuja ostoajan lopussa: 0 (4/4 kierroksesta)" in eco


def test_the_legend_says_what_a_missing_equipment_line_means() -> None:
    """Nothing vanishes in silence: the reading guide says what the absence
    means.
    """
    legend = section_text(render(pruning_report()), "Lukuohje")
    assert "Kylläinen kalustorivi on jätetty pois" in legend
    assert f"vain arvo {PLAYERS_ON_SERVER}" in legend
    # Saturation is not the only reason: the threshold can drop the same row,
    # and the reading guide must not claim otherwise (review round 1, item
    # D4).
    assert "Kylläisyys ei ole ainoa syy" in legend
    assert "[report].drop_saturated_equipment_lines" in legend


def test_a_zero_line_is_not_saturated_even_though_it_never_varies() -> None:
    """*"Ei kevuja"* is an observation, not an expectation.

    One bar with the value 0 is just as monotonous a row as one with the
    value 5, but it says the opposite thing -- and it is that row that is in
    the target analysis (Ancient, CT). The rule is written for the value, not
    for the absence of variation.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco", 3, players_armored=armored(3, {0: 3})
                            )
                        ],
                    )
                ],
            )
        ]
    )
    assert "panssaroituja ostoajan lopussa: 0 (3/3 kierroksesta)" in render(entry)


def test_a_saturated_line_with_unreadable_rounds_stays() -> None:
    """A note about unreadable rounds is an observation and does not
    vanish.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                4,
                                players_armored=armored(3, {5: 3}, unknown=1),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry)
    assert "panssaroituja ostoajan lopussa: 5 (3/3 kierroksesta)" in text
    assert "havainto puuttuu 1 kierrokselta" in text


def test_a_varying_equipment_line_is_not_saturated() -> None:
    """Two bars mean that the reading varied -- variation is an
    observation.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco", 4, players_armored=armored(4, {5: 3, 4: 1})
                            )
                        ],
                    )
                ],
            )
        ]
    )
    assert "panssaroituja ostoajan lopussa: 5 (3/4" in render(entry)


def test_both_counters_saturated_and_identical_drop_before_they_merge() -> None:
    """The rules' order is load-bearing: the saturated row is dropped
    **before** the merging.

    If the merging happened first, one row would be written into the block,
    and that row is precisely the expectation ("all five had both a weapon
    and armour on every round") rule 1 leaves unsaid. Without this test the
    order would be documented but not enforced.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                3,
                                players_armed=armed(3, {5: 3}),
                                players_armored=armored(3, {5: 3}),
                                death_report=deaths(
                                    first={"Middle": 3}, median=20.0
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry)
    assert MERGED_EQUIPMENT_LABEL not in text
    assert "ostoajan lopussa" not in text
    legend = section_text(text, "Lukuohje")
    assert "Kylläinen kalustorivi on jätetty pois" in legend
    assert "kirjoitettu yhtenä" not in legend


# --- Rule 2: identical equipment rows into one --------------------------------


def test_identical_equipment_lines_become_one_line_that_says_both() -> None:
    """I/O matrix: armed and armoured with the same distribution.

    In the fixture the number is 3 on every round -- not 5, so that the test
    measures the merging and not rule 1.
    """
    force = block(render(pruning_report()), "Force")
    assert MERGED_EQUIPMENT_LABEL in force
    assert "3 (3/3 kierroksesta)" in force
    assert "- aseistettuja ostoajan lopussa" not in force
    assert "- panssaroituja ostoajan lopussa" not in force


def test_the_merged_line_keeps_both_definitions_in_the_legend() -> None:
    """The merged row carries both numbers, so both are defined.

    Without both flags the reader would see the label "aseistettuja ja
    panssaroituja" without a definition of either word -- and the difference
    between the definitions is exactly what makes identical numbers an
    observation.
    """
    legend = section_text(render(pruning_report()), "Lukuohje")
    assert "Aseistettu = panssari JA parannettu ase" in legend
    assert "panssaroitu = panssari, aseesta riippumatta" in legend
    assert "Aseistettujen ja panssaroitujen rivi on kirjoitettu yhtenä" in legend
    assert "[report].merge_equal_equipment_lines" in legend


def test_differing_equipment_lines_stay_two_lines() -> None:
    """I/O matrix: 1 armed, 3 armoured -> two rows as before."""
    half = block(render(pruning_report()), "Puoliosto")
    assert "aseistettuja ostoajan lopussa: 1 (2/2 kierroksesta)" in half
    assert "panssaroituja ostoajan lopussa: 3 (2/2 kierroksesta)" in half
    assert MERGED_EQUIPMENT_LABEL not in half


def test_the_same_bars_with_a_different_note_are_not_the_same_line() -> None:
    """The bars identical, ``rounds_unknown`` different: the rows' notes
    differ.

    The note is an observation ("havainto puuttuu 1 kierrokselta"), so a
    merged row would give it for only one of the counters.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                4,
                                players_armed=armed(3, {3: 3}, unknown=1),
                                players_armored=armored(3, {3: 3}),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry)
    assert MERGED_EQUIPMENT_LABEL not in text
    assert "aseistettuja ostoajan lopussa: 3 (3/3 kierroksesta)" in text
    assert "panssaroituja ostoajan lopussa: 3 (3/3 kierroksesta)" in text


# --- Rule 3: the sample point off ---------------------------------------------


def test_the_late_sample_point_stays_by_default() -> None:
    """The default is to keep it: 45 s is not repetition but a thin
    observation.
    """
    assert ReportSettings().skip_sample_seconds == []
    assert "45 s:" in block(render(pruning_report()), "Eco")


def test_a_named_sample_point_can_be_left_out() -> None:
    """The setting on -> the row is left out, and the other sample points
    stay.
    """
    eco = block(render(pruning_report(), SKIP_45), "Eco")
    assert "45 s:" not in eco
    assert "6 s:" in eco
    assert "15 s:" in eco
    assert "30 s:" in eco


def test_the_legend_says_in_words_that_the_analysis_samples_more_densely() -> None:
    """The paragraph gives the reason and the setting -- **and no seconds**.

    Story 4.5: the rules read a dense series so that they see the players
    move, and the report says what happened in the round rather than where
    everyone was at each second. The reader learns that once, in words. The
    paragraph used to name the missing points, and on the dense grid that
    was ten seconds in a row -- the grid on the page, which is the thing the
    story keeps off it. The claim it made before that -- that
    ``[parse].snapshot_seconds`` has not changed -- is gone too, because it is
    exactly what did change.
    """
    legend = section_text(render(pruning_report(), SKIP_45), "Lukuohje")
    paragraph = [row for row in legend.splitlines() if "skip_sample_seconds" in row]
    assert len(paragraph) == 1
    assert "näytepisteitä, joita raportti ei tulosta" in paragraph[0]
    # Of what was read: conditional on the demo, because an archive can mix
    # dense and four-point demos (review round 1).
    assert "tiheämmin jäsennetyistä demoista" in paragraph[0]
    assert "koskee vain tulostettuja näytepisteitä" in paragraph[0]
    assert "45" not in paragraph[0]
    assert "Näytepistettä" not in paragraph[0]
    # The refuted sentence is gone rather than reworded: it said the parse
    # grid had not moved, and it has.
    assert "[parse].snapshot_seconds ole muuttunut" not in legend


def test_the_legend_does_not_quote_one_sample_points_numbers_for_another() -> None:
    """The paragraph does not claim measured numbers about a sample point
    that was not measured.

    45 s's coverage numbers (53 %, 81 %) are in ``settings.toml``, where they
    justify the default. In the reading guide they would be wrong as soon as
    the setting names some other sample point -- and that is a valid choice.
    """
    legend = section_text(
        render(pruning_report(), ReportSettings(skip_sample_seconds=[30.0])),
        "Lukuohje",
    )
    assert "[report].skip_sample_seconds" in legend
    assert "53 %" not in legend
    assert "81 %" not in legend


def test_the_sample_point_setting_matches_the_label_not_the_float() -> None:
    """``45`` and ``45.0`` mean the same row.

    The setting's value is a TOML number a human wrote and the sample point
    is the report's float; if the match were a float comparison, the spelling
    would settle whether the row is removed.
    """
    text = render(pruning_report(), ReportSettings(skip_sample_seconds=[45]))
    assert "45 s:" not in block(text, "Eco")


def test_the_setting_and_the_row_label_share_one_formatter() -> None:
    """Two layers, one formatter (:func:`seconds_label`).

    The load-time check "two values would look the same on the row" and the
    row's label are the same function. Without a shared source they would
    agree only today: adding one decimal to the row would make two settings
    values the same row without the validation noticing.
    """
    assert seconds_label(45.0) == "45"
    assert seconds_label(9.5) == "9,5"
    assert view_module._seconds(9.5) == seconds_label(9.5)
    with pytest.raises(ValidationError, match="twice"):
        ReportSettings(skip_sample_seconds=[45.0, 45.0000001])


def test_first_contact_is_not_a_sample_point_that_can_be_named() -> None:
    """First contact is the round's own moment, not a chosen sample point.

    It has no nominal number of seconds, so no value of the setting can hit
    it -- not the median's number of seconds either.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                2,
                                positions=[
                                    first_contact_position(
                                        [area("Middle", 2, {2: 2})], 2, median=9.0
                                    )
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry, ReportSettings(skip_sample_seconds=[9.0]))
    assert (
        "ensikontakti (mediaani 9,0 s): "
        "Middle 2 (2/2 kierroksesta)" in text
    )


# --- Rules 4 and 5: the most common, and the number dropped on the row --------


def test_a_utility_line_keeps_the_two_most_common_targets() -> None:
    """I/O matrix: 9 targets on the row -> the two most common + a
    mention.
    """
    eco = block(render(pruning_report()), "Eco")
    smoke = [row for row in eco.splitlines() if row.startswith("- savu:")][0]
    assert "TSpawn -> BombsiteA (arvio) 0-5 s (4/4 kierroksesta)" in smoke
    assert "TSpawn -> Palace (arvio) 0-5 s (4/4 kierroksesta)" in smoke
    assert "Connector" not in smoke
    # Three and not seven: the four targets seen on a single round fell
    # below the pattern threshold, and this note counts only what the
    # **limit** dropped.
    assert "3 harvinaisempaa kohdetta jäi pois" in smoke


def test_the_target_limit_counts_targets_not_claims() -> None:
    """Item C: the same target in two time buckets is **one** target.

    The time buckets (``[aggregate].utility_seconds_buckets``) produce two
    claims about the same target. By bounding claims, the two retained places
    could be the same target twice, and the row would lose every other target
    while the note calls them targets.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                6,
                                utility=[
                                    use(
                                        "smoke", "TSpawn", "BombsiteA",
                                        n=5, m=6, bucket="0-5",
                                    ),
                                    use(
                                        "smoke", "TSpawn", "BombsiteA",
                                        n=4, m=6, bucket="5-10",
                                    ),
                                    use(
                                        "smoke", "TSpawn", "Ramp",
                                        n=4, m=6, bucket="0-5",
                                    ),
                                    use(
                                        "smoke", "TSpawn", "Palace",
                                        n=3, m=6, bucket="0-5",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    smoke = [
        row
        for row in block(render(entry), "Eco").splitlines()
        if row.startswith("- savu:")
    ][0]
    # Two targets: BombsiteA (both buckets) and Ramp.
    assert "BombsiteA (arvio) 0-5 s" in smoke
    assert "BombsiteA (arvio) 5-10 s" in smoke
    assert "Ramp" in smoke
    assert "Palace" not in smoke
    assert "1 harvinaisempaa kohdetta jäi pois" in smoke


def test_a_kept_claim_does_not_borrow_the_other_explanation() -> None:
    """An estimate and an unknown area do not light each other up.

    The row has two targets: one has an **observed** detonation area but an
    unknown throwing area, and the other (derived, "(arvio)") is dropped over
    the limit. The reading guide then holds the unknown area's explanation
    but **not** the estimate's -- and the other way round if it is the
    unknown one that goes over the limit.

    Found in our own code on review round 1: two flags had been bundled into
    one boolean, so one explanation appeared because of the other. The fault
    was latent, because in no fixture was there an unknown throwing area with
    an observed detonation area.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                4,
                                utility=[
                                    use(
                                        "smoke", None, "Middle",
                                        n=3, m=4, source="observed",
                                    ),
                                    use(
                                        "smoke", "TSpawn", "Ramp",
                                        n=2, m=4, source="point_cloud",
                                    ),
                                    use(
                                        "smoke", "TSpawn", "Palace",
                                        n=1, m=4, source="observed",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    legend = section_text(
        render(entry, ReportSettings(max_utility_targets=1)), "Lukuohje"
    )
    assert UNKNOWN_AREA in legend
    assert "(arvio) räjähdysalueen perässä" not in legend

    # And to the other side of the limit: when the estimate stays on the row,
    # its explanation comes -- and the unknown area's explanation does not
    # come with it.
    entry_two = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                4,
                                utility=[
                                    use(
                                        "smoke", "TSpawn", "Middle",
                                        n=3, m=4, source="point_cloud",
                                    ),
                                    use(
                                        "smoke", None, "Ramp",
                                        n=2, m=4, source="observed",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    legend_two = section_text(
        render(entry_two, ReportSettings(max_utility_targets=1)), "Lukuohje"
    )
    assert "(arvio) räjähdysalueen perässä" in legend_two
    assert UNKNOWN_AREA not in legend_two


def test_a_kill_line_keeps_the_three_most_common_areas() -> None:
    """I/O matrix: 9 areas on the row -> the three most common + a
    mention.
    """
    eco = block(render(pruning_report()), "Eco")
    kills = [row for row in eco.splitlines() if "tapot alueittain" in row][0]
    assert "BombsiteA (5/23 taposta)" in kills
    assert "Connector (4/23 taposta)" in kills
    assert "Palace (4/23 taposta)" in kills
    assert "Ramp" not in kills
    # Two and not six: the four areas with a single kill fell below the
    # pattern threshold, and this note counts only what the limit dropped.
    assert "2 harvinaisempaa aluetta jäi pois" in kills


def test_the_limit_continues_through_a_tie() -> None:
    """Item E1: an equally common observation is not *rarer*.

    Four equally common areas at a limit of three: cutting the limit in the
    middle would drop one of two observations with identical samples and the
    note would call it rarer. The limit is "the most common", not "at most
    three".
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                4,
                                death_report=deaths(
                                    first={"Middle": 4},
                                    median=20.0,
                                    kills={
                                        "BombsiteA": 3,
                                        "Palace": 3,
                                        "Ramp": 3,
                                        "Jungle": 3,
                                    },
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    kills = [
        row
        for row in block(render(entry), "Eco").splitlines()
        if "tapot alueittain" in row
    ][0]
    for name in ("BombsiteA", "Palace", "Ramp", "Jungle"):
        assert name in kills
    assert "jäi pois" not in kills


def test_the_dropped_count_follows_the_pattern_filter_wording() -> None:
    """The same sentence as with pattern filtering: "N harvinaisempaa X jäi
    pois".

    The wording is a precedent and not a matter of taste: the reader sees the
    same sentence about observations left out for two different reasons, and
    it is the same thing -- the row saying what is missing from it.
    """
    text = render(pruning_report())
    assert "harvinaisempaa kohdetta jäi pois" in text
    assert "harvinaisempaa aluetta jäi pois" in text
    assert "harvinaisempaa havaintoa jäi pois" in render(report([default_map()]))


def test_a_line_at_the_limit_gets_no_note() -> None:
    """An empty note would set a dash on the row with nothing after it."""
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                2,
                                utility=[
                                    use("smoke", "TSpawn", "Middle", n=2, m=2),
                                    use("smoke", "TSpawn", "Ramp", n=2, m=2),
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry)
    assert "Ramp" in text
    assert "jäi pois" not in text


def test_the_legend_names_the_limits_and_their_settings() -> None:
    legend = section_text(render(pruning_report()), "Lukuohje")
    assert "kirjoitetaan 2 yleisintä **kohdetta**" in legend
    assert "[report].max_utility_targets" in legend
    assert "kirjoitetaan 3 yleisintä aluetta" in legend
    assert "[report].max_kill_areas" in legend


# --- The protected round types ------------------------------------------------


def test_the_pistol_block_is_not_pruned_by_any_pruning_rule() -> None:
    """The spec's Always rule: on a pistol round the number is a buy
    observation.

    One test for the four rules that prune, because the claim is one: the
    same block, in which every one of them would hit, is identical with the
    delivered settings and with pruning entirely off.

    **Rule 3 is compared separately, because Story 4.5 took it out of the
    set.** It no longer preserves a row when it is switched off -- it prints
    the internal sample-point grid, fourteen rows per block on this
    archive -- so leaving it on here is not a weakening of the protection.
    The comparison is therefore against "pruning off **but** rule 3 on",
    which is the exact claim: everything the protection covers is untouched,
    and the one thing it no longer covers is.
    """
    pruned = block(render(pruning_report(), SKIP_45), "Pistooli")
    plain = block(
        render(
            pruning_report(),
            NO_PRUNING.model_copy(update={"skip_sample_seconds": [45.0]}),
        ),
        "Pistooli",
    )
    assert pruned == plain
    # And by name, so that the rows cannot vanish from both at once.
    assert "aseistettuja ostoajan lopussa: 5 (2/2 kierroksesta)" in pruned
    assert "panssaroituja ostoajan lopussa: 5 (2/2 kierroksesta)" in pruned
    assert "CTSpawn -> Palace" in pruned
    assert "Window (1/8 taposta)" in pruned
    # Rule 3 reaches this block, and that is the change. Without the
    # assertion the comparison above would also pass if rule 3 had stopped
    # working altogether.
    assert "45 s:" not in pruned
    assert "45 s:" in block(render(pruning_report(), NO_PRUNING), "Pistooli")


def test_an_anomaly_block_is_protected_because_the_line_is_the_anomaly() -> None:
    """``anomaly`` is an economy that looked impossible.

    The round type's **whole rationale** is the equipment row: ``classify``
    marked the round an anomaly because the buy did not match the previous
    round's outcome. Dropping the saturated row would remove the block's only
    reason to exist.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "anomaly",
                                2,
                                players_armed=armed(2, {5: 2}),
                                players_armored=armored(2, {5: 2}),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry)
    assert "aseistettuja ostoajan lopussa: 5 (2/2 kierroksesta)" in text
    assert "panssaroituja ostoajan lopussa: 5 (2/2 kierroksesta)" in text
    assert MERGED_EQUIPMENT_LABEL not in text


def test_overtime_is_not_protected_and_the_reason_is_measured() -> None:
    """``ot`` is **not** protected: overtime's starting money is a full buy.

    Overtime's first round looks like a pistol round, but
    ``[league].ot_start_money`` is $12,500 in this league, so everyone buys
    full equipment and ``5/5`` is the expectation as on a full buy. The
    dependency is written into ``PROTECTED_ROUND_TYPES``'s docstring: if the
    starting money falls to pistol level, ``ot`` has to be protected.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "ot",
                                3,
                                players_armed=armed(3, {5: 3}),
                                players_armored=armored(3, {5: 3}),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    assert "ostoajan lopussa" not in render(entry)
    assert "ot" not in PROTECTED_ROUND_TYPES


def test_the_protected_round_types_are_named_and_bounded() -> None:
    """The bound is named, so that widening it is a contract change."""
    assert PROTECTED_ROUND_TYPES == frozenset({"pistol", "anomaly"})
    assert PROTECTED_ROUND_TYPES <= set(ROUND_TYPES)
    # The pattern bound and the pruning bound are different sets for
    # different reasons; if they intersected, the same block would be both
    # "patterns only" and unpruned.
    assert not PROTECTED_ROUND_TYPES & PATTERN_ROUND_TYPES


def test_every_pruning_paragraph_says_the_exception_out_loud() -> None:
    """Item D1: an unqualified sentence and an unpruned block in the same
    report.

    A paragraph that says "the two most common targets are written" is a
    false sentence in a report whose pistol block prints four -- unless it
    says the exception out loud. The claim is driven from
    ``PROTECTED_ROUND_TYPES``, so a sixth protected type or a sixth rule
    inherits the check.

    **Rule 3's paragraph must NOT carry the sentence**, and that is asserted
    here rather than left out. Since Story 4.5 rule 3 applies on a protected
    round type too, so the exception sentence would be a claim the same
    report refutes -- the very fault this test exists to catch, pointing the
    other way.
    """
    legend = section_text(render(pruning_report(), SKIP_45), "Lukuohje")
    paragraphs = [row for row in legend.splitlines() if "[report]." in row]
    assert len(paragraphs) == 5
    rule_three = [row for row in paragraphs if "skip_sample_seconds" in row]
    assert len(rule_three) == 1
    for paragraph in paragraphs:
        if paragraph in rule_three:
            assert "Karsinta ei koske näitä kierrostyyppejä" not in paragraph
            assert "koskee myös suojattuja kierrostyyppejä" in paragraph
            continue
        assert "Karsinta ei koske näitä kierrostyyppejä" in paragraph
        for round_type_name in PROTECTED_ROUND_TYPES:
            assert ROUND_TYPE_FI[round_type_name] in paragraph


# --- The block that would empty -----------------------------------------------


def emptied_block_report() -> Report:
    """A block whose **only** row is a saturated equipment row.

    The state is more particular than it looks, which is why it is in a
    function of its own. A round type that has rounds almost always has a
    death row: if the team lost a player, the row has an area, and if it did
    not, the row has a note ("ei omia kuolemia 3 kierroksella"). Neither is
    pruned, so the block does not empty.

    The only route to an empty block runs through the **pattern threshold**:
    on a full buy every scattered first-death area falls below the threshold,
    and if the team lost a player on every round, there is no note either.
    One row is then left, and its saturation would trigger rule 1.
    """
    return report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "full",
                                8,
                                players_armored=armored(8, {5: 8}),
                                death_report=deaths(
                                    first={f"Alue{n}": 1 for n in range(8)}
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )


def test_a_rule_that_would_empty_a_block_keeps_the_lines_and_says_so() -> None:
    """I/O matrix: a rule would remove every row of the block -> the rows
    stay.

    An empty block would stop saying anything, and that is **a suppression
    decision and not pruning** -- suppression is scoped out of this story.
    """
    text = render(emptied_block_report())
    assert "panssaroituja ostoajan lopussa: 5 (8/8 kierroksesta)" in text
    assert "Karsinta olisi poistanut tästä lohkosta jokaisen rivin" in text
    # The reading guide does not claim to have pruned anything, because
    # nothing was pruned.
    assert "Kylläinen kalustorivi on jätetty pois" not in text


def test_the_kept_block_is_the_same_block_as_without_pruning() -> None:
    """The return to the unpruned form is complete and not partial.

    The block is row for row the same as without pruning -- the only
    difference is the note that says why. Without this claim an
    implementation could return one row and prune the rest.
    """
    entry = emptied_block_report()
    kept = block(render(entry), "Default")
    plain = block(render(entry, NO_PRUNING), "Default")
    assert kept == plain + f"\n- *{_PRUNING_KEPT_THE_BLOCK}*"


def test_a_skipped_sample_point_never_prints_even_when_it_would_empty_the_block(
) -> None:
    """No hidden sample point reaches the page, **including** the block
    pruning would otherwise have emptied.

    The branch this story was revived from let such a row back through the
    empty-block return (Story 2.13's "Ask First": an empty block is
    suppression), and on the dense archive it printed ``42 s: BombsiteA`` in
    a report that shows four seconds -- which the story's acceptance
    criterion forbids. A hidden point is the analysis's grid and not a row
    the report chose to drop, so it is never built into the block at all and
    the return has nothing to bring back. The block keeps what it prints
    anyway (here, first deaths), and no "kept unpruned" note appears, because
    nothing was pruned.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "CT",
                        [
                            round_type(
                                "full",
                                8,
                                positions=[
                                    position(
                                        9.0, [area("BombsiteA", 8, {1: 8})], 8
                                    )
                                ],
                                death_report=deaths(
                                    first={f"Alue{n}": 1 for n in range(8)}
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = block(render(entry, ReportSettings(skip_sample_seconds=[9.0])), "Default")
    assert "9 s:" not in text
    assert _PRUNING_KEPT_THE_BLOCK not in text
    # The row exists, so the test is not vacuous: unhidden, it prints.
    assert "9 s: BombsiteA 1 (8/8 kierroksesta)" in block(
        render(entry, NO_PRUNING), "Default"
    )
    # And the other branch: with a second row to fall back on, the skipped
    # sample point really does go. Without this the test above would pass for
    # a rule 3 that had stopped working.
    with_company = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "CT",
                        [
                            round_type(
                                "full",
                                8,
                                positions=[
                                    position(
                                        9.0, [area("BombsiteA", 8, {1: 8})], 8
                                    ),
                                    position(
                                        15.0, [area("Ramp", 8, {1: 8})], 8
                                    ),
                                ],
                                death_report=deaths(
                                    first={f"Alue{n}": 1 for n in range(8)}
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    other = block(
        render(with_company, ReportSettings(skip_sample_seconds=[9.0])), "Default"
    )
    assert "9 s:" not in other
    assert "15 s: Ramp 1 (8/8 kierroksesta)" in other
    assert _PRUNING_KEPT_THE_BLOCK not in other


def test_the_kept_block_does_not_undo_a_shortened_row() -> None:
    """Truncating a row (rules 4 and 5) is no part of the return.

    Truncation cannot empty a block, so undoing it would only bring back the
    5-9 item list the whole story is written against. The block has a
    saturated equipment row (rule 1 would drop it) **and** nine kill areas,
    because of which the block does not empty -- so the truncation stands and
    rule 1 is undone.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "eco",
                                4,
                                players_armored=armored(4, {5: 4}),
                                death_report=deaths(
                                    first={"Middle": 4},
                                    median=20.0,
                                    kills=PRUNE_KILLS,
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    eco = block(render(entry), "Eco")
    assert "- panssaroituja ostoajan lopussa" not in eco
    assert "harvinaisempaa aluetta jäi pois" in eco
    assert "Karsinta olisi poistanut" not in eco


def test_a_block_that_was_empty_anyway_is_not_blamed_on_pruning() -> None:
    """The threshold ate everything, and pruning had no part in it.

    The same fixture as above but without the saturated row: the block
    empties from the threshold, and that is said with the sentence it has
    always been said with.
    """
    entry = report(
        [
            map_report(
                "de_ancient",
                [
                    side(
                        "T",
                        [
                            round_type(
                                "full",
                                8,
                                death_report=deaths(
                                    first={f"Alue{n}": 1 for n in range(8)}
                                ),
                            )
                        ],
                    )
                ],
            )
        ]
    )
    text = render(entry)
    assert "Ei kuvioita, jotka ylittäisivät kynnyksen." in text
    assert "Karsinta olisi poistanut" not in text


# --- The reading guide and the summary tell of the rules ---------------------


def test_the_legend_explains_only_the_rules_that_pruned_something() -> None:
    """An explanation of a rule that did not hit would be a claim about the
    report that does not hold.

    On the pistol map every rule is on but none prunes, so not one pruning
    paragraph is written -- nor the settings' names.
    """
    legend = section_text(render(report([pistol_map()])), "Lukuohje")
    assert "Kylläinen kalustorivi on jätetty pois" not in legend
    assert "yleisintä **kohdetta**" not in legend
    assert "[report]." not in legend


def test_the_summary_names_the_rules_even_when_nothing_was_pruned() -> None:
    """Item D5: the reader of a clean report sees the adjusted value.

    The pruning paragraphs are written only about the rules that hit, so
    their absence does not say whether a rule was on. The summary lists the
    ``[report]`` section on the same grounds as the thresholds: the reader
    judges a claim by how it was computed -- and pruning decides which claims
    he sees.
    """
    summary = summary_text(render(report([pistol_map()]), SKIP_45))
    assert "Karsinnan säännöt" in summary
    for key in ReportSettings.model_fields:
        assert key in summary
    # A count and not the seconds (Story 4.5): the list is the analysis's
    # grid, and the summary does not show the grid either.
    assert "skip_sample_seconds 1 näytepiste" in summary
    assert "skip_sample_seconds 45" not in summary
    assert "max_kill_areas 3" in summary


def test_the_summary_row_is_mechanical_so_a_sixth_rule_joins_it() -> None:
    """The row comes about from the section's fields, not from a
    hand-written sentence.

    A hand-written sentence would fall behind precisely when a rule is added
    -- and that is this story's own failure mode (a setting that shows
    nowhere).
    """
    summary = summary_text(render(report([pistol_map()])))
    row = [line for line in summary.splitlines() if "Karsinnan säännöt" in line][0]
    assert row.count(",") == len(ReportSettings.model_fields) - 1
    assert "ei yhtään" in row


# --- The metric: how much shorter ---------------------------------------------


def test_the_delivered_defaults_shorten_the_report() -> None:
    """**The delivered configuration** shortens the report, not some other
    one.

    An earlier version of this test measured with rule 3, which is off by
    default -- that is, the configuration nobody runs. The number is the
    fixture's and not the RCAVE report's, so it is not a measured percentage;
    the claim is the direction, and that every row left out is explained.
    """
    plain = content_rows(render(pruning_report(), NO_PRUNING))
    delivered = content_rows(render(pruning_report(), DEFAULT_PRUNING))
    assert len(delivered) < len(plain)
    # Two rows: the eco block's saturated armour row and the other half of
    # the merged pair. The default block's saturated row is not among them,
    # because the threshold dropped it already -- and the 45 s row stays,
    # because rule 3 is off by default.
    assert len(plain) - len(delivered) == 2
    # With rule 3 on the sample point goes too: one row from the eco block
    # and one from the pistol block -- the protection does not cover rule 3
    # since Story 4.5 -- while the default block's row was below the pattern
    # threshold already.
    with_rule_three = content_rows(render(pruning_report(), SKIP_45))
    assert len(delivered) - len(with_rule_three) == 2


# --- Story 2.15: the retro's consistency fixes -----------------------------------


#: The case the retro measured (A2): RCAVE ``de_anubis`` default. Nine
#: rounds, an own death on seven and **every one in a different area**, so
#: every area row's repetition is 1 and the pruning threshold (3) takes them
#: all.
PRUNED_AWAY_DEATHS = {
    "Alley": 1,
    "BombsiteB": 1,
    "Bricks": 1,
    "Bridge": 1,
    "Connector": 1,
    "Middle": 1,
    "Palace": 1,
}


def pruned_death_report(**kwargs) -> Report:
    """A default block that pruning concerns (``full`` is a pattern type).

    :func:`death_report` builds a pistol block, and pistol is **protected**
    from pruning (``PROTECTED_ROUND_TYPES``) -- A2 cannot recur there.
    """
    rounds = kwargs.pop("rounds", 9)
    kwargs.setdefault(
        "rounds_missing", rounds - sum((kwargs.get("first") or {}).values())
    )
    entry = round_type("full", rounds, death_report=deaths(**kwargs))
    return report([map_report("de_ancient", [side("CT", [entry])])])


def test_a_median_left_alone_by_pruning_carries_its_own_sample() -> None:
    """A2: pruning can strip the sample from a claim that is left behind.

    Measured from the RCAVE report: when each of the seven deaths was in a
    different area, every area row fell below the threshold and the row was
    left as
    ``ensimmäinen kuolema (mediaani 14,2 s): ei omia kuolemia 2 kierroksella``
    -- a timing without a single number saying what it was computed from. The
    epic's second criterion is *"and not one claim is presented without a
    sample"*, and a median is a claim.
    """
    text = render(pruned_death_report(first=PRUNED_AWAY_DEATHS, median=14.2))
    assert (
        "- ensimmäinen kuolema (mediaani 14,2 s, 7/9 kierroksesta): "
        "ei omia kuolemia 2 kierroksella"
    ) in text


def test_a_median_beside_its_areas_is_not_given_a_second_sample() -> None:
    """A2's other direction: a row that already has a sample does not
    change.

    **This is the fix's bound.** The area rows carry the sample themselves,
    and a number added to the label would be the same sample twice on the
    same row -- and would change every working row in the report.
    """
    text = render(
        pruned_death_report(
            first={"Outside": 4, "Ramp": 3}, rounds=8, median=19.1
        )
    )
    row = next(
        line for line in text.splitlines() if "ensimmäinen kuolema" in line
    )
    # The claim concerns **this row**, not the report: "kierroksesta)" hits
    # anywhere in the report, so it would prove nothing about the label.
    assert row == (
        "- ensimmäinen kuolema (mediaani 19,1 s): Outside (4/7 kierroksesta), "
        "Ramp (3/7 kierroksesta) -- ei omia kuolemia 1 kierroksella"
    )


def test_a_first_death_line_without_a_median_stays_a_bare_label() -> None:
    """Without a median the row has no claim, so it has no sample either.

    ``ei omia kuolemia 9 kierroksella`` is a coverage note: it says that the
    team lost nobody. A sample would give a sample to a claim that is not
    there.
    """
    text = render(pruned_death_report(first={}, median=None))
    assert "- ensimmäinen kuolema: ei omia kuolemia 9 kierroksella" in text
    assert "kierroksesta)" not in text.split("### Default")[1].split("##")[0]


def test_a_workshop_map_name_is_protected_in_the_chapter_heading() -> None:
    """B1: the map's name was the body's only unprotected string the demo
    gave.

    Story 2.11 made ``map_name`` free demo text: ``*|Aim|* Botz [beta]`` is a
    legal observation. Bare, the heading broke in the middle and the bold was
    left unclosed for the whole rest of the report.

    The protection is **a code span and not escaping**, and the mechanism is
    borrowed from ``_map_label``: the same map in two spellings would read as
    two maps, and the report is read raw as well.
    """
    name = "*|Aim|* Botz [beta]"
    text = render(report([demo_map([MISSING_DEMO_ID], name=name)]))
    assert f"## {BACKTICK}{name}{BACKTICK} -- " in text
    # The heading line contains no unpaired emphasis character outside the
    # code span: that is exactly what broke the row before the fix.
    heading = next(
        line
        for line in text.splitlines()
        if line.startswith("## ") and "Botz" in line
    )
    assert heading.count(BACKTICK) == 2
    assert "*" not in heading.replace(name, "")


def test_a_workshop_map_name_is_protected_on_the_anomaly_line() -> None:
    """B1: the same rule on the anomaly row.

    The row carries the anomaly's sample, so breaking it would take with it
    precisely the number the row exists for.
    """
    name = "*|Aim|* Botz [beta]"
    text = anomaly_text(
        render(
            report(
                [map_report(name, [side("CT", [round_type("eco", 3)])])],
                anomalies=[anomaly(map_name=name)],
            )
        )
    )
    assert f"Crunch ({BACKTICK}{name}{BACKTICK}, CT-puoli, havaittu: eco)" in text


def test_an_unrecognised_map_label_is_our_own_text_and_stays_bare() -> None:
    """B1's bound: an unrecognised map's label holds no character the demo
    gave.

    The label is ``UNKNOWN_MAP_LABEL``, that is a sentence we wrote, and a
    code span would make it look like an id.
    """
    text = anomaly_text(
        render(
            report(
                [
                    map_report(
                        MISSING_DEMO_ID,
                        [side("CT", [round_type("eco", 3)])],
                        source="unknown",
                    )
                ],
                anomalies=[
                    anomaly(map_name=MISSING_DEMO_ID, map_name_source="unknown")
                ],
            )
        )
    )
    label = UNKNOWN_MAP_LABEL.format(index=1)
    assert f"Crunch ({label}, CT-puoli, havaittu: eco)" in text


def test_both_threshold_readers_agree_on_a_value_below_one() -> None:
    """B4: two readers, one lookup -- and the copies had already drifted.

    ``_threshold_int`` demanded a positive value, ``_threshold_float``
    accepted zero and negatives, although the former's own rationale is
    *"as two copies one would drift"*. ``ThresholdSettings`` demands a
    positive value from every threshold, so zero is a threshold for neither.
    """
    entry = report([pistol_map()], thresholds_used={"thresholds": {
        "small_sample_rounds": 0,
        "advance_t_share": 0.0,
        "advance_max_sample_s": -1.0,
    }})
    assert view_module._threshold_int(entry, "small_sample_rounds") is None
    assert view_module._threshold_float(entry, "small_sample_rounds") is None
    assert view_module._threshold_float(entry, "advance_t_share") is None
    assert view_module._threshold_float(entry, "advance_max_sample_s") is None


def test_only_the_type_and_its_own_floor_differ_between_the_readers() -> None:
    """B4: two conditions are left to the callers, and both are dictated by
    the type.

    The permitted type (``int`` vs. any number) and the floor in the form the
    type requires (``>= 1`` for a count, ``> 0`` for a share). The floors are
    not the same condition twice but the same rule -- a threshold is positive
    -- in two units: ``advance_t_share = 0.80`` is the smallest threshold in
    use, and an integer floor would reject it.

    Everything else -- the section, the key, ``bool``, finiteness -- is the
    same code, so it cannot drift.
    """
    entry = report([pistol_map()], thresholds_used={"thresholds": {
        "advance_t_share": 0.80,
        "small_sample_rounds": 3,
        "a-switch": True,
        "a-string": "three",
        "an-infinity": float("inf"),
    }})
    assert view_module._threshold_float(entry, "advance_t_share") == 0.80
    assert view_module._threshold_int(entry, "advance_t_share") is None
    assert view_module._threshold_int(entry, "small_sample_rounds") == 3
    assert view_module._threshold_float(entry, "small_sample_rounds") == 3.0
    for name in ("a-switch", "a-string", "an-infinity", "no-such-threshold"):
        assert view_module._threshold_int(entry, name) is None, name
        assert view_module._threshold_float(entry, name) is None, name


def test_a_report_without_a_threshold_section_reads_as_no_threshold() -> None:
    """B4: a shared condition, not two copies -- a missing section is the
    same for both.
    """
    entry = report([pistol_map()], thresholds_used={})
    assert view_module._threshold_int(entry, "small_sample_rounds") is None
    assert view_module._threshold_float(entry, "advance_t_share") is None


def test_the_anomaly_legend_has_as_many_paragraphs_as_it_claims() -> None:
    """B5: the docstring is the rule's only statement, so it has to be
    guarded.

    There were three paragraphs in Story 2.5 and five after Story 2.14, but
    the docstring still said three. The number is in this test, so that the
    next rule cannot add a paragraph while the docstring goes stale in
    silence.
    """
    entry = report([pistol_map()])
    assert len(view_module._anomaly_legend(entry)) == 5


def test_the_module_docstring_names_only_functions_that_exist() -> None:
    """B5: the module docstring's list of functions must not name one that
    does not exist.

    **This is a weaker claim than the previous version promised, and that is
    deliberate.** The earlier test repeated the docstring's six names by
    hand, whereupon a seventh function would have passed in silence -- it
    promised a guard that was not there. The set cannot be derived from the
    code syntactically: ``_identifier`` has nine callers, but some of them
    (``_map_label``, ``_team_key_text``) **are** the traceability chapter and
    not the body, and the difference is in the meaning and not in the form.

    What can be proved is proved: every named function exists. The list's
    completeness is left to review, and this docstring says so instead of the
    test's name claiming otherwise.
    """
    doc = view_module.__doc__ or ""
    named = set(re.findall(r":func:`(_[a-z_]+)`", doc))
    assert named, "the module docstring names no function at all"
    missing = sorted(name for name in named if not hasattr(view_module, name))
    assert not missing, missing
    # Story 2.15's own finding: ``_anomaly_map_label`` was missing from the
    # list.
    assert "_anomaly_map_label" in named


def test_a_first_contact_median_left_alone_by_pruning_carries_its_sample() -> None:
    """The same fault as in A2, one function further away in the same
    report.

    ``_position_label`` set ``ensikontakti (mediaani 14,2 s)`` without a
    sample, and ``_position_line`` writes the row also when pruning has taken
    every area claim. What was left was the **character for character same
    shape** A2 fixed on the first-death row:
    ``ensikontakti (mediaani 14,2 s): näyte puuttuu 2 kierrokselta``.
    """
    entry = round_type(
        "full",
        9,
        positions=[
            position(
                None,
                [
                    area(name, 7, {1: 1, 0: 6})
                    for name in FIRST_CONTACT_SPREAD
                ],
                7,
                kind="first_contact",
                median=14.2,
                missing=2,
            )
        ],
    )
    text = render(report([map_report("de_ancient", [side("CT", [entry])])]))
    row = next(line for line in text.splitlines() if "ensikontakti" in line)
    assert row == (
        "- ensikontakti (mediaani 14,2 s, 7/9 kierroksesta): "
        "näyte puuttuu 2 kierrokselta"
    )


def test_a_first_contact_median_beside_its_areas_is_left_alone() -> None:
    """The fix's bound: a row that already has a sample does not change."""
    entry = round_type(
        "full",
        9,
        positions=[
            position(
                None,
                [
                    area("Middle", 7, {1: 4, 0: 3}),
                    area("Ramp", 7, {1: 3, 0: 4}),
                ],
                7,
                kind="first_contact",
                median=14.2,
                missing=2,
            )
        ],
    )
    text = render(report([map_report("de_ancient", [side("CT", [entry])])]))
    row = next(line for line in text.splitlines() if "ensikontakti" in line)
    assert row.startswith("- ensikontakti (mediaani 14,2 s): Middle 1 (4/7 ")
    assert "mediaani 14,2 s," not in row


def test_a_time_sample_left_alone_by_pruning_gets_no_invented_sample() -> None:
    """A time sample point's label is the name of a moment and not a claim.

    ``15 s`` claims nothing, so the row has no sample it could carry -- and
    an invented number would look on the row exactly like a measured one.
    """
    entry = round_type(
        "full",
        9,
        positions=[
            position(
                15.0,
                [
                    area(name, 7, {1: 1, 0: 6})
                    for name in FIRST_CONTACT_SPREAD
                ],
                7,
                missing=2,
            )
        ],
    )
    text = render(report([map_report("de_ancient", [side("CT", [entry])])]))
    row = next(line for line in text.splitlines() if line.startswith("- 15 s"))
    assert row == "- 15 s: näyte puuttuu 2 kierrokselta"


def test_a_hostile_area_name_does_not_break_the_position_line() -> None:
    """The area is text the demo gave just as the team's and the map's names
    are.

    The game gives ``m_szLastPlaceName``, and it is not validated against any
    list: a workshop map's area ``*|Aim|* Botz [beta]`` is a legal
    observation. Bare it broke the observation row in the middle -- and the
    row carries the claim's sample.
    """
    hostile = "*|Aim|* Botz [beta]"
    entry = round_type(
        "eco", 3, positions=[position(15.0, [area(hostile, 3, {2: 3})], 3)]
    )
    text = render(report([map_report("de_ancient", [side("CT", [entry])])]))
    row = next(line for line in text.splitlines() if line.startswith("- 15 s"))
    assert hostile not in row
    assert (
        "\\*\\|Aim\\|\\* Botz \\[beta\\] 2 (3/3 kierroksesta)"
        in row
    )


def test_a_hostile_area_name_does_not_break_the_anomaly_line() -> None:
    """**Both** halves of an anomaly row are text the demo gave.

    The map's name was protected as a code span in Story 2.15, but the same
    row's area was left bare -- that is, the row still broke, now from its
    right half. Either alone is not enough.
    """
    hostile = "*|Aim|* Botz [beta]"
    text = anomaly_text(
        render(
            report(
                [pistol_map()],
                anomalies=[anomaly(area=hostile)],
            )
        )
    )
    assert hostile not in text
    assert "\\*\\|Aim\\|\\* Botz \\[beta\\] (1/3 kierroksesta" in text


def test_a_real_area_name_is_untouched_by_the_protection() -> None:
    """The protection's price is zero on real areas.

    Not one of CS2's ``env_cs_place`` names holds a Markdown structural
    character, so the report does not change -- which is exactly why the
    protection could be added without changing a single number.
    """
    text = render(report([pistol_map()]))
    rows = observation_rows(text)
    assert rows
    # The observation rows only: the round appendix's paths are Windows
    # paths, in which the backslash is content and not an escape.
    assert not [row for row in rows if "\\" in row]

# --- The match count and the recency mark (Story 4.9) ---------------------------


def test_a_claim_states_both_units_and_the_round_count_comes_first() -> None:
    """``7/9 kierroksesta, 3/4 ottelussa`` -- the rounds stay where they were.

    The order is the decision: the round count is the honest sample size and
    ``small_sample`` is read from it, so it keeps the place the reader's eye
    already goes to and the match count is added beside it.
    """
    claim = Claim(text="Outside 3", n=7, m=9, matches_n=3, matches_m=4)
    assert claim.sample_text == "7/9 kierroksesta, 3/4 ottelussa"


def test_a_match_fraction_identical_to_the_round_one_is_not_printed() -> None:
    """The product owner's decision of 2026-09-24, taken on the rendered block.

    A pistol round is one per map, so every entry in that block printed the
    same fraction twice -- ``3/4 kierroksesta, 3/4 ottelussa`` -- and the
    heading already states the block's match count. The mark is **not**
    dropped with it: it is the one thing on the line the round fraction
    cannot say.
    """
    same = Claim(text="Outside 3", n=3, m=4, matches_n=3, matches_m=4)
    assert same.sample_text == "3/4 kierroksesta"
    marked = Claim(
        text="Outside 3", n=3, m=4, matches_n=3, matches_m=4, newest=False
    )
    assert marked.sample_text == "3/4 kierroksesta, ei uusimmassa"


def test_a_one_match_map_carries_no_recency_mark() -> None:
    """A map of one match has nothing to mark, and it is the common shape.

    Measured 2026-09-24 over all three teams of the developer's archive: with
    this rule at the **block** level instead, the two hand-imported teams
    printed the mark 304 and 197 times against 2 and 2 of the other form,
    because their maps hold one demo each. With it here they print 1 and 2 --
    only on the one map either of them played twice -- and the scouted team,
    whose maps hold three and four matches, keeps 235 against 155.
    """
    entry = round_type(
        "eco",
        2,
        positions=[position(15.0, [area("Ramp", 2, {2: 2})], 2)],
    )
    text = render(report([map_report("de_nuke", [side("T", [entry])])]))
    row = next(line for line in text.splitlines() if line.startswith("- 15 s"))
    assert row == "- 15 s: Ramp 2 (2/2 kierroksesta)"
    assert RECENCY_NEWEST_INCLUDED not in text.split("## Lukuohje")[0]


def test_a_one_match_block_on_a_many_match_map_keeps_its_mark() -> None:
    """The rule is the map's and not the block's, and this is the difference.

    Since the mark became the map's newest match, a block holding one match
    still says something: whether that match is the map's most recent. The
    reviewer's sharpest case was exactly this -- a one-round eco block whose
    only match was the oldest, printing that the newest was among them.
    """
    stale = round_type(
        "eco",
        1,
        positions=[
            position(
                15.0,
                [area("TopofMid", 1, {4: 1}, newest={4: False})],
                1,
            )
        ],
    )
    fresh = round_type(
        "full",
        4,
        demos=2,
        matches=2,
        positions=[
            position(
                15.0,
                [area("Ramp", 4, {2: 4}, matches_m=2, matches={2: 2},
                      newest={2: True})],
                4,
                matches_m=2,
            )
        ],
    )
    text = render(
        report(
            [
                map_report(
                    "de_dust2",
                    [side("T", [stale, fresh], demos=2, matches=2)],
                    demo_ids=[f"{_BO2_MATCH}-0", f"{_OTHER_MATCH}-0"],
                )
            ],
            matches=2,
        )
    )
    assert f"TopofMid 4 (1/1 kierroksesta, {RECENCY_NEWEST_ABSENT})" in text
    assert (
        f"Ramp 2 (4/4 kierroksesta, 2/2 ottelussa, {RECENCY_NEWEST_INCLUDED})"
        in text
    )


def test_a_one_match_block_states_no_match_sample_on_its_claims() -> None:
    """Both halves would repeat the heading on every line of the block.

    Two of the three teams in the developer's archive are entirely
    hand-imported demos, one map per match, so this is the common shape and
    not a corner: every claim would gain ``1/1 ottelussa, uusin mukana``,
    both true and both already known from ``(2 kierrosta 1 ottelussa)``.
    """
    entry = round_type(
        "eco",
        2,
        positions=[position(15.0, [area("Ramp", 2, {2: 2})], 2)],
    )
    text = render(report([map_report("de_nuke", [side("T", [entry])])]))
    row = next(line for line in text.splitlines() if line.startswith("- 15 s"))
    assert row == "- 15 s: Ramp 2 (2/2 kierroksesta)"
    assert "### Eco" in text
    assert "**T-puoli** (2 kierrosta 1 ottelussa," in text


def test_a_claim_without_a_match_sample_prints_what_it_always_printed() -> None:
    """The rows the model gives no match count to are unchanged, exactly."""
    assert Claim(text="Middle 2", n=1, m=2).sample_text == "1/2 kierroksesta"


def test_a_claim_refuses_half_a_match_sample() -> None:
    """A fraction with one half missing is not a sample."""
    with pytest.raises(ValueError, match="both its numerator"):
        Claim(text="Outside 3", n=3, m=4, matches_n=3)
    with pytest.raises(ValueError, match="both its numerator"):
        Claim(text="Outside 3", n=3, m=4, matches_m=4)


def test_the_recency_mark_says_which_way_round_it_is() -> None:
    """Both forms are written; neither is the absence of the other."""
    present = Claim(text="Control 4", n=1, m=4, matches_n=1, matches_m=4, newest=True)
    absent = Claim(text="Outside 3", n=3, m=4, matches_n=3, matches_m=4, newest=False)
    assert present.sample_text.endswith(RECENCY_NEWEST_INCLUDED)
    assert absent.sample_text.endswith(RECENCY_NEWEST_ABSENT)
    assert RECENCY_NEWEST_INCLUDED != RECENCY_NEWEST_ABSENT


def test_no_mark_is_written_when_the_order_is_not_known() -> None:
    """``None`` writes nothing rather than choosing one of the two words.

    The reading guide is what says that a missing mark means the matches have
    no order -- the row itself must not claim anything, and a ``False`` here
    would tell the reader the observation had stopped.
    """
    claim = Claim(text="Outside 3", n=7, m=9, matches_n=3, matches_m=4, newest=None)
    assert claim.sample_text == "7/9 kierroksesta, 3/4 ottelussa"
    assert RECENCY_NEWEST_ABSENT not in claim.sample_text


def test_the_pistol_case_of_the_intent_renders_both_numbers_and_the_mark() -> None:
    """The measurement of 2026-09-23, rendered.

    ``de_nuke`` T pistol at 15 s: Outside on three rounds of four, and those
    three are the three **oldest** matches. The old line read ``Outside 1 (3/4
    kierroksesta)`` and a reader concluded "mostly Outside"; the new one says
    in the same breath that the newest match is not among them.
    """
    entry = round_type(
        "pistol",
        4,
        demos=4,
        positions=[
            position(
                15.0,
                [
                    area(
                        "Outside",
                        4,
                        {1: 3, 0: 1},
                        matches_m=4,
                        matches={1: 3, 0: 1},
                        newest={1: False, 0: True},
                    ),
                    area(
                        "Control",
                        4,
                        {4: 1, 0: 3},
                        matches_m=4,
                        matches={4: 1, 0: 3},
                        newest={4: True, 0: False},
                    ),
                ],
                4,
                matches_m=4,
            )
        ],
    )
    text = render(
        report(
            [
                map_report(
                    "de_nuke",
                    [side("T", [entry], demos=4)],
                    demo_ids=[f"1-m{n}-0" for n in range(4)],
                )
            ]
        )
    )
    row = next(line for line in text.splitlines() if line.startswith("- 15 s"))
    # The fractions are identical -- a pistol round is one per map -- so only
    # the mark is left, which is the whole finding.
    assert "Outside 1 (3/4 kierroksesta, ei uusimmassa)" in row
    assert "Control 4 (1/4 kierroksesta, uusin mukana)" in row


def test_the_round_type_heading_states_the_match_count() -> None:
    """Every block's heading, so that every row has a match denominator."""
    entry = round_type("pistol", 4, demos=4)
    text = render(
        report(
            [
                map_report(
                    "de_nuke",
                    [side("T", [entry], demos=4)],
                    demo_ids=[f"1-m{n}-0" for n in range(4)],
                )
            ]
        )
    )
    assert "**T-puoli** (4 kierrosta 4 ottelussa, voitettu 0-4)" in text
    assert "- **T-puoli:** 4 kierrosta 4 ottelussa" in text


def test_the_summary_says_how_many_matches_the_demos_came_from() -> None:
    """The row that used to mislead: 8 demos over 4 matches.

    Measured 2026-09-24 on the real archive -- every match of the scouted team
    played two maps. ``8 demoa`` was the whole of the row, and a reader
    counting matches had nothing else on it.
    """
    maps = [
        map_report(
            "de_nuke",
            [side("T", [round_type("eco", 4, demos=4)], demos=4)],
            demo_ids=[f"1-m{n}-1" for n in range(4)],
        ),
        map_report(
            "de_dust2",
            [side("T", [round_type("eco", 4, demos=4)], demos=4)],
            demo_ids=[f"1-m{n}-0" for n in range(4)],
        ),
    ]
    text = render(report(maps, matches=4))
    assert "**Otanta:** 8 pelattua karttaa, 8 kierrosta" in text
    # The root states no match count at all; the map headings still do, and
    # adding those up gives more than the report holds.
    assert "4 ottelussa" not in summary_text(text)
    assert "`de_nuke` -- 4 kierrosta, 4 demoa 4 ottelussa" in text


def test_the_map_heading_states_demos_and_matches_both() -> None:
    """Both, because they answer different questions.

    The demo is the file the reader opens to check a claim; the match is what
    they are asking about. On this archive a map's two numbers differ only
    when the same match played it twice, so the pair is written and not
    reasoned about.
    """
    text = render(
        report(
            [
                map_report(
                    "de_nuke",
                    [side("T", [round_type("eco", 2, demos=2)], demos=2)],
                    demo_ids=["1-m1-0", "1-m2-0"],
                )
            ]
        )
    )
    assert "## `de_nuke` -- 2 kierrosta, 2 demoa 2 ottelussa" in text


def test_the_reading_guide_explains_both_the_unit_and_the_mark() -> None:
    """Written always, like the record's entry: every heading carries the count.

    The paragraph has to name **which rows** carry a per-claim match count,
    because the rows that do not are the majority -- their silence must not be
    read as "one match".
    """
    text = render(report([pistol_map()]))
    legend = text.split("## Lukuohje")[1]
    assert MATCH_SAMPLE_UNIT in legend
    assert RECENCY_NEWEST_INCLUDED in legend
    assert RECENCY_NEWEST_ABSENT in legend
    assert "ensikontaktin" in legend
    assert "järjestystä ei tiedetä" in legend


def test_every_heading_states_matches_and_not_demos() -> None:
    """The three headings are told apart from the demo count, not assumed.

    **Measured gap** (Story 4.9 review): every other fixture in this file
    gives its sample as many matches as demos, so a rendering that put
    ``sample.demos`` on the map, side or round-type heading passed the whole
    render suite -- and the archive suite does not render. One ``best_of``
    match over two maps is the shape that separates them, and it is the real
    archive's shape: eight demos, four matches.

    All three headings are asserted in one test on purpose. Split, each would
    be satisfied by the number that happens to be right on its own level.
    """
    entry = round_type("full", 6, demos=2, matches=1)
    text = render(
        report(
            [
                map_report(
                    "de_nuke",
                    [side("T", [entry], demos=2, matches=1)],
                    demo_ids=[f"{_BO2_MATCH}-0", f"{_BO2_MATCH}-1"],
                )
            ],
            matches=1,
        )
    )
    assert "## `de_nuke` -- 6 kierrosta, 2 demoa 1 ottelussa" in text
    assert "- **T-puoli:** 6 kierrosta 1 ottelussa" in text
    assert "**T-puoli** (6 kierrosta 1 ottelussa," in text
    # The demo count must not have been printed as the match count anywhere.
    assert "2 ottelussa" not in text


def test_the_presence_line_prints_its_own_match_numerator() -> None:
    """``n`` and ``matches`` differ on the presence row too, and it shows.

    **Measured gap** (Story 4.9 verification review): every fixture that
    rendered this row had ``n == matches``, so passing ``entry.n`` as the
    match numerator was green -- while the identical mutation on the
    sample-point row reddened seven tests. Three rounds over two matches is
    the smallest fixture that separates them.
    """
    entry = round_type(
        "full",
        3,
        demos=2,
        matches=2,
        first_contact=[
            FirstContactArea(
                area="Banana", n=3, m=3, matches=2, matches_m=2, newest=True
            )
        ],
    )
    text = render(
        report(
            [
                map_report(
                    "de_inferno",
                    [side("T", [entry], demos=2, matches=2)],
                    demo_ids=[f"{_BO2_MATCH}-0", f"{_OTHER_MATCH}-0"],
                )
            ],
            matches=2,
        )
    )
    assert (
        "ensikontakti, vain läsnäolo: Banana "
        f"(3/3 kierroksesta, 2/2 ottelussa, {RECENCY_NEWEST_INCLUDED})" in text
    )


# --- Who and when: the map's demo list and the map pool (Story 4.10) ------------


#: The opponent the fixtures below name. **Invented and not the archive's**:
#: the repository is public and the denylist that guards it is machine-local
#: (AD-12). Nothing in the rendering depends on what the string is.
OPPONENT_NAME = "Vastarannan kiiski"


def league_demo(
    demo_id: str,
    *,
    day: date | None = date(2026, 9, 20),
    opponent: str | None = OPPONENT_NAME,
) -> PlayedMap:
    """One demo whose match the index holds."""
    return PlayedMap(
        map_demo_id=demo_id, indexed=True, played_on=day, opponent=opponent
    )


def listed(played: list[PlayedMap]) -> tuple[str, tuple[str, ...]]:
    """The label and the rows a one-map report prints for that demo list."""
    n = len(played)
    view = view_of(
        report(
            [
                map_report(
                    "de_nuke",
                    [
                        side(
                            "T",
                            [round_type("pistol", n, demos=n, matches=n)],
                            demos=n,
                            matches=n,
                        )
                    ],
                    played=played,
                )
            ]
        )
    )
    return view.maps[0].played_maps_label, view.maps[0].played_maps


def test_a_league_demo_states_the_day_the_opponent_and_the_file() -> None:
    """The ordinary row, whole. Three parts in one order on every row."""
    _, rows = listed([league_demo("a-0")])
    assert rows == (f"2026-09-20, vastustaja {OPPONENT_NAME} (`a-0`)",)


def test_a_demo_outside_the_index_says_so_once_for_both_absences() -> None:
    """One phrase, because there is one reason.

    A hand-imported demo has no date and no opponent, and it has neither for
    the same single reason. Two "not known" marks on one row would read as
    two independent gaps.
    """
    _, rows = listed(hand_imported("Nuke_vs_hand"))
    assert rows == (f"{MATCH_NOT_INDEXED} (`Nuke_vs_hand`)",)


def test_an_indexed_demo_names_each_absence_on_its_own() -> None:
    """Here the two really are independent, so the row says both.

    The index holds 35 of 66 matches with no finish time, and every one of
    them names its teams: a row that folded the two together would tell the
    reader the match is not in the index, which is false and sends them
    looking in the wrong place.
    """
    _, undated = listed([league_demo("a-0", day=None)])
    assert undated == (
        f"{MATCH_DATE_MISSING}, vastustaja {OPPONENT_NAME} (`a-0`)",
    )

    _, unnamed = listed([league_demo("a-0", opponent=None)])
    assert unnamed == (f"2026-09-20, {OPPONENT_MISSING} (`a-0`)",)


def test_an_opponents_name_is_escaped_and_the_id_is_a_code_span() -> None:
    """Two strings from two sources, protected in two different ways.

    The name is free text the match index gave, so it is escaped: a team
    whose name holds an asterisk would otherwise set the rest of the chapter
    in italics. The id has to survive copying byte for byte, so it is a code
    span -- the same split the round appendix and the traceability chapter
    make.
    """
    _, rows = listed([league_demo("a_0", opponent="*Aim* [beta]")])
    assert rows == (
        "2026-09-20, vastustaja \\*Aim\\* \\[beta\\] (`a_0`)",
    )


def test_the_label_promises_the_order_only_when_it_is_known() -> None:
    """The one sentence a reader could check against the rows below it.

    With every date known the list really is newest first. With one row
    dateless it is not, and a heading that said so would be false about that
    row -- so the claim is dropped rather than qualified.
    """
    label, _ = listed([league_demo("a-0"), league_demo("b-0", day=date(2026, 8, 30))])
    assert label == PLAYED_MAPS_ORDERED

    mixed, _ = listed([league_demo("a-0"), *hand_imported("Nuke_vs_hand")])
    assert mixed == PLAYED_MAPS_UNORDERED


def test_the_summary_states_the_map_pool() -> None:
    """Which maps the team plays and how many times each.

    The order is the report's own -- most played first -- so the row reads as
    a table of contents for the chapters below it.
    """
    entry = report(
        [
            map_report(
                "de_nuke",
                [
                    side(
                        "T",
                        [round_type("pistol", 4, demos=2, matches=2)],
                        demos=2,
                        matches=2,
                    )
                ],
                played=[league_demo(f"n-{i}") for i in range(2)],
            ),
            map_report(
                "de_dust2",
                [side("T", [round_type("pistol", 2)])],
                played=[league_demo("d-0")],
            ),
        ],
        matches=3,
    )
    row = next(
        item for item in view_of(entry).summary if item.label == MAP_POOL_LABEL
    )
    assert row.value == (
        f"`de_nuke` {times_text(2)}; `de_dust2` {times_text(1)}"
    )


def test_the_map_pool_counts_demos_and_not_matches() -> None:
    """The printed number is the played maps, on a map where the two differ.

    **The test this replaces checked neither half of its name.** Its first
    assertion, ``sum(m.sample.demos) == sample.demos``, is a ``Report``
    invariant the fixture must satisfy to be constructible -- it cannot fail
    from any change to ``view.py``. Its second counted the words ``kertaa``
    and ``kerran``, which counts **maps** and never reads the number beside
    them. Measured: swapping ``entry.sample.demos`` for ``entry.sample.matches``
    was green across 354 tests, and no archive fixture can see it -- every
    map of all three teams has ``demos == matches``.

    So the fixture here is a map of **two demos from one match**, which is
    the I/O matrix's "possible in principle" row, and the assertion is the
    printed string. The claim matters beyond the test: the reading guide
    tells the Finnish reader that ``Karttavalikoima`` totals the sample's
    played maps, and under that mutation the sentence becomes false on
    exactly this map while the report states it anyway.
    """
    entry = report(
        [
            map_report(
                "de_nuke",
                [
                    side(
                        "T",
                        [round_type("pistol", 4, demos=2, matches=1)],
                        demos=2,
                        matches=1,
                    )
                ],
                played=[league_demo(f"n-{i}") for i in range(2)],
            ),
            map_report(
                "de_dust2",
                [side("T", [round_type("pistol", 2)])],
                played=[league_demo("d-0")],
            ),
        ],
        matches=2,
    )
    nuke = next(m for m in entry.maps if m.map_name == "de_nuke")
    assert (nuke.sample.demos, nuke.sample.matches) == (2, 1), (
        "precondition: the map must have more demos than matches, or the "
        "printed number cannot tell the two apart"
    )
    row = next(
        item for item in view_of(entry).summary if item.label == MAP_POOL_LABEL
    )
    assert row.value == (
        f"`de_nuke` {times_text(2)}; `de_dust2` {times_text(1)}"
    )
    # The guide's promise, on this report: the pool totals the played maps.
    assert 2 + 1 == entry.sample.demos


def test_the_map_pool_names_an_unrecognised_map_by_its_ordinal() -> None:
    """The summary must not be where a demo id comes back.

    When the name could not be read, ``map_name`` **is** the ``map_demo_id``
    -- so a row built from the name alone would put an id in the chapter the
    reader sees first, which Story 2.12 emptied of ids. The spelling is the
    traceability chapter's, so the reader can connect the two rows.
    """
    entry = report(
        [
            map_report(
                FACEIT_DEMO_ID,
                [side("T", [round_type("pistol", 2)])],
                demo_ids=[FACEIT_DEMO_ID],
                source="unknown",
            )
        ]
    )
    row = next(
        item for item in view_of(entry).summary if item.label == MAP_POOL_LABEL
    )
    assert FACEIT_DEMO_ID not in row.value
    assert row.value.startswith(UNKNOWN_MAP_LABEL.format(index=1))


def test_an_empty_report_states_no_map_pool() -> None:
    """A bare label would say the team plays no maps.

    What is true is that this archive holds none of them, and the ``Otanta``
    row and the empty-data note already say that. The same shape as the
    ``Liigatieto`` row, which is silent on an empty sample for the same
    reason.
    """
    labels = [item.label for item in view_of(report([])).summary]
    assert MAP_POOL_LABEL not in labels


def test_the_guide_explains_the_unindexed_mark_only_when_it_appears() -> None:
    """A flagged note, so it never explains a mark that is on no row.

    On a report built entirely from league demos the sentence would describe
    a phrase the reader cannot find -- the failure the pruning notes are
    flagged to avoid. The sentence itself is what tells the reader the report
    will **not** read an opponent out of a file name, so it has to be there
    whenever the phrase is.
    """
    with_hand = report(
        [
            map_report(
                "de_nuke",
                [side("T", [round_type("pistol", 2)])],
                played=[*hand_imported("Nuke_vs_hand")],
            )
        ]
    )
    all_league = report(
        [
            map_report(
                "de_nuke",
                [side("T", [round_type("pistol", 2)])],
                played=[league_demo("a-0")],
            )
        ]
    )
    assert any(MATCH_NOT_INDEXED in note for note in view_of(with_hand).legend)
    assert not any(
        MATCH_NOT_INDEXED in note for note in view_of(all_league).legend
    )


def test_the_guide_always_explains_the_list_itself() -> None:
    """Unconditional, because every map chapter carries the list.

    The two things the rows cannot say for themselves are where the name
    comes from and that the report passes no judgement on it -- and the
    second is a boundary the story set rather than a formatting choice.
    """
    notes = view_of(
        report(
            [
                map_report(
                    "de_nuke",
                    [side("T", [round_type("pistol", 2)])],
                    played=[league_demo("a-0")],
                )
            ]
        )
    ).legend
    note = next(note for note in notes if "karttojen lista" in note)
    assert PLAYED_MAPS_ORDERED in note
    assert PLAYED_MAPS_UNORDERED in note
    assert "otteluindeksistä" in note
    assert "eikä arvioi sitä" in note
    # The story's sharpest **Never**, and until this line the only thing
    # holding it was the golden document's prose. Measured 2026-09-23:
    # a new axis takes rounds from the groups that have them and gives
    # them to the groups that do not. The absence itself is guarded in
    # ``test_layering`` by reading the source.
    assert "ryhmitellä vastustajan mukaan" in note
    assert MAP_POOL_LABEL in note


# --- Who and when: the cases the review round found unguarded (Story 4.10) ----


def test_an_indexed_but_undated_row_drops_the_orders_promise() -> None:
    """The commonest cause of a missing date, and it reached no test.

    :func:`test_the_label_promises_the_order_only_when_it_is_known` exercised
    the unordered case with a **hand-imported** row only, so the whole label
    rested on ``indexed`` and nothing showed it: mutating
    ``every_demo_is_placed`` from ``played_on is not None`` to ``indexed``
    left ``-m "not demo"`` at 3485 passed, 0 failed, and the archive cannot
    see it either -- its one indexed team is all-dated and the other two are
    all-unindexed.

    The mutation prints :data:`PLAYED_MAPS_ORDERED` over a list whose last
    row reads :data:`MATCH_DATE_MISSING`, which is the exact sentence the
    two labels exist to keep true. Measured: 35 of the archive's 66 indexed
    matches carry no finish time, so this row is the ordinary one.
    """
    label, rows = listed(
        [league_demo("a-0"), league_demo("b-0", day=None)]
    )
    assert label == PLAYED_MAPS_UNORDERED
    assert any(MATCH_DATE_MISSING in row for row in rows)
    # And the row is still indexed, so the mutation's own condition holds.
    assert not any(MATCH_NOT_INDEXED in row for row in rows)


def test_the_guide_defines_the_marks_of_an_indexed_row() -> None:
    """The highest finding of the round: a mark printed and never defined.

    Both ``MATCH_DATE_MISSING`` and ``OPPONENT_MISSING`` were explained in
    the note gated on "some demo is outside the index", so a report whose
    every demo **is** indexed -- the scouted team's own -- could print either
    with nothing in the reading guide saying what it meant.

    The two flags are asserted apart, in both directions, because one flag
    covering both marks is exactly the defect.
    """
    undated = report(
        [
            map_report(
                "de_nuke",
                [side("T", [round_type("pistol", 2)])],
                played=[league_demo("a-0", day=None)],
            )
        ]
    )
    notes = view_of(undated).legend
    assert any(MATCH_DATE_MISSING in note for note in notes)
    assert any(OPPONENT_MISSING in note for note in notes)
    # ...and the note about a demo OUTSIDE the index is not written,
    # because no row is outside it. Asserted on that note's own sentence
    # and not on the constant: the note above quotes the constant too, to
    # tell the reader the two marks are different things.
    assert not any("tiedostonimest" in note for note in notes)


def test_the_two_kinds_of_absence_are_explained_apart() -> None:
    """A report with a hand-imported demo explains that mark and not the others.

    The inverse of the test above, so neither flag can quietly become the
    other: an unindexed row says one thing, and the two marks an indexed row
    can carry say another.
    """
    notes = view_of(
        report(
            [
                map_report(
                    "de_nuke",
                    [side("T", [round_type("pistol", 2)])],
                    played=[*hand_imported("Nuke_vs_hand")],
                )
            ]
        )
    ).legend
    assert any(MATCH_NOT_INDEXED in note for note in notes)
    assert not any(MATCH_DATE_MISSING in note for note in notes)


def test_the_guide_says_the_opponent_lookup_can_fail_and_not_only_the_index() -> None:
    """``OPPONENT_MISSING`` is not only "the index holds no name".

    :func:`~pappascout.stages.aggregate._opponent_name` returns ``None``
    whenever the row's two sides cannot be told apart by the players
    observed, and the first version of this note told the reader the archive
    did not hold a name -- while the index may name both teams perfectly
    well. A guide sentence is a standing claim and not a measurement of
    today's index.
    """
    note = next(
        note
        for note in view_of(
            report(
                [
                    map_report(
                        "de_nuke",
                        [side("T", [round_type("pistol", 2)])],
                        played=[league_demo("a-0", opponent=None)],
                    )
                ]
            )
        ).legend
        if OPPONENT_MISSING in note
    )
    assert "ei voi erottaa" in note
    assert "ei arvaa" in note or "arvaisi" in note


def test_an_empty_report_explains_no_map_list_and_no_pool() -> None:
    """The guide and the summary have to agree about what is on the page.

    An empty report has no map chapter and no ``Karttavalikoima`` row -- the
    summary omits the row deliberately, with a comment saying the two rows
    have to agree -- and the guide's paragraph describes both. Three
    reviewers reported this independently, which is what a paragraph marked
    "unconditional" in a comment earns.
    """
    view = view_of(report([]))
    assert MAP_POOL_LABEL not in [item.label for item in view.summary]
    assert not any(PLAYED_MAPS_ORDERED in note for note in view.legend)
    assert not any(MAP_POOL_LABEL in note for note in view.legend)
    # The empty report still says why it is empty.
    assert view.empty_note


def test_the_map_pool_separates_with_a_semicolon() -> None:
    """Because the unknown-map label carries a comma of its own.

    ``kartta 2, nimeä ei tunnistettu`` comma-joined turned two maps into
    three fragments in **Yhteenveto**, the first chapter. The label's two
    other uses put it in a bold key on a row of its own, where its comma
    never meets another; this row is the first place it sits in a list.
    """
    entry = report(
        [
            map_report(
                "de_nuke",
                [side("T", [round_type("pistol", 4)])],
                played=[league_demo("n-0")],
            ),
            map_report(
                FACEIT_DEMO_ID,
                [side("T", [round_type("pistol", 2)])],
                demo_ids=[FACEIT_DEMO_ID],
                source="unknown",
            ),
        ],
        matches=2,
    )
    row = next(
        item for item in view_of(entry).summary if item.label == MAP_POOL_LABEL
    )
    assert row.value == (
        f"`de_nuke` {times_text(1)}; "
        f"{UNKNOWN_MAP_LABEL.format(index=2)} {times_text(1)}"
    )
    # One separator between two maps, not two.
    assert row.value.count(";") == 1


def test_the_map_pool_follows_the_chapters_and_not_its_own_number() -> None:
    """The row inherits ``build_report``'s order, which is in rounds.

    Its docstring said "most played first and the name on a tie", which is
    the sort's comment word for word and describes neither the key nor the
    number printed. Measured on the real archive: a map of one demo and 28
    rounds precedes one of one demo and 22, and four maps of one demo each
    come out in round order rather than alphabetically.

    Here the counts descend while the rounds ascend, so a row sorted by its
    own number would be in the other order.
    """
    entry = report(
        [
            map_report(
                "de_dust2",
                [side("T", [round_type("pistol", 10)])],
                played=[league_demo("d-0")],
            ),
            map_report(
                "de_nuke",
                [
                    side(
                        "T",
                        [round_type("pistol", 3, demos=3, matches=3)],
                        demos=3,
                        matches=3,
                    )
                ],
                played=[league_demo(f"n-{i}") for i in range(3)],
            ),
        ],
        matches=4,
    )
    assert [m.map_name for m in entry.maps] == ["de_dust2", "de_nuke"]
    row = next(
        item for item in view_of(entry).summary if item.label == MAP_POOL_LABEL
    )
    assert row.value == (
        f"`de_dust2` {times_text(1)}; `de_nuke` {times_text(3)}"
    )


def test_the_traceability_row_lists_a_maps_demos_newest_first() -> None:
    """``map_demo_ids`` projects the played-map order, and the chapter shows it.

    The round appendix does **not** get that order -- it sorts and merges
    across the whole report -- and the property's docstring now says so. This
    pins the half that is true.
    """
    entry = report(
        [
            map_report(
                "de_nuke",
                [
                    side(
                        "T",
                        [round_type("pistol", 2, demos=2, matches=2)],
                        demos=2,
                        matches=2,
                    )
                ],
                played=[
                    league_demo("zeta-0"),
                    league_demo("alpha-0", day=date(2026, 8, 30)),
                ],
            )
        ],
        matches=2,
    )
    assert entry.maps[0].map_demo_ids == ["zeta-0", "alpha-0"]
    row = next(
        item
        for item in view_of(entry).traceability
        if "de_nuke" in item.label
    )
    assert row.value == "`zeta-0`, `alpha-0`"
    # The appendix's own order is alphabetical and merged, which is a
    # different thing and is right for a list of files.
    assert round_list_demo_ids(entry) == ["alpha-0", "zeta-0"]


# --- The pistol round's route (Story 4.11) --------------------------------------


def seen(
    area: str | None,
    players: int,
    seconds: float,
    steps: list[RouteStep] | None = None,
    *,
    flag: RouteFlag | None = None,
) -> RouteStep:
    """A group observed alive somewhere."""
    return RouteStep(
        fate="seen",
        seconds=seconds,
        area=area,
        flag=flag,
        players=players,
        steps=steps or [],
    )


def killed(
    area: str | None,
    seconds: float,
    players: int = 1,
    *,
    flag: RouteFlag | None = None,
) -> RouteStep:
    """A group a death record places."""
    return RouteStep(
        fate="died", seconds=seconds, area=area, flag=flag, players=players
    )


def lost(seconds: float, players: int = 1) -> RouteStep:
    """A group the sample lost, with nothing to account for it."""
    return RouteStep(
        fate="gone", seconds=seconds, area=None, flag=None, players=players
    )


def one_route(
    steps: list[RouteStep],
    *,
    won: bool | None = True,
    round_no: int = 1,
    demo: str = DEMO_ID,
) -> list[RoundRoute]:
    return [
        RoundRoute(map_demo_id=demo, round_no=round_no, won=won, steps=steps)
    ]


def route_report(
    steps: list[RouteStep],
    *,
    won: bool | None = True,
    round_no: int = 1,
    played: list[PlayedMap] | None = None,
) -> Report:
    """A one-map report whose pistol block holds exactly this one route."""
    demo = played[0].map_demo_id if played else DEMO_ID
    entry = round_type(
        "pistol",
        1,
        routes=one_route(steps, won=won, round_no=round_no, demo=demo),
    )
    return report([map_report("de_nuke", [side("T", [entry])], played=played)])


def route_rows(text: str) -> list[str]:
    """The route rows of the rendered pistol block, in order."""
    return [
        row
        for row in block(text, "Pistooli").splitlines()
        if row.startswith("- **") or row.startswith("  ")
    ]


def test_a_group_that_stays_together_writes_the_shared_stretch_once() -> None:
    """The product owner's rejection of the first two renderings, as a test.

    He asked twice for this: the first mock gave every leaf a whole row and
    repeated ``4 OutsideTunnel -> 4 UpperTunnel`` four times, and he asked
    why it repeated. So the stretch appears **once** in the whole block, and
    the assertion counts rather than matches -- a substring check would pass
    on the repeating version too.
    """
    text = render(
        route_report(
            [
                seen("Outside", 4, 6.0, [
                    seen("Control", 4, 15.0, [
                        seen("Ramp", 2, 30.0, [seen("Ramp", 2, 45.0)]),
                        seen("Hell", 2, 30.0, [seen("Hell", 2, 45.0)]),
                    ]),
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 4 Outside -> Control",
        "    - 2 Ramp -> Ramp",
        "    - 2 Hell -> Hell",
    ]
    assert text.count("-> Control") == 1, text


def test_a_terminal_division_is_read_on_one_line() -> None:
    """The spec's "terminal split" row, in his own words and numbers.

    ``2 Ramp, 1 Heaven, 1 Hell`` is how he wrote it, and it is one row
    because none of the three goes anywhere afterwards: three rows would
    spend three lines saying where a round ended.
    """
    text = render(
        route_report(
            [
                seen("Outside", 4, 6.0, [
                    seen("Control", 4, 15.0, [
                        seen("Ramp", 2, 30.0),
                        seen("Heaven", 1, 30.0),
                        seen("Hell", 1, 30.0),
                    ]),
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 4 Outside -> Control -> 2 Ramp, 1 Heaven, 1 Hell",
    ]


def test_a_division_that_keeps_moving_is_nested_under_the_point_it_split_at(
) -> None:
    """The approved form's own example, rendered.

    Two spaces per list level, and the division is the **nesting**: the row
    ends where the group came apart and each part is an item one level in,
    so a reader's eye runs down a column of list markers that a Markdown
    preview turns into a nested list.
    """
    text = render(
        route_report(
            [
                seen("OutsideTunnel", 4, 6.0, [
                    seen("UpperTunnel", 4, 15.0, [
                        seen("UpperTunnel", 1, 30.0, [
                            seen("UpperTunnel", 1, 45.0)
                        ]),
                        seen("LowerTunnel", 1, 30.0, [seen("Catwalk", 1, 45.0)]),
                        seen("Middle", 1, 30.0, [seen("LowerTunnel", 1, 45.0)]),
                        seen("MidDoors", 1, 30.0, [killed("MidDoors", 37.0)]),
                    ]),
                ]),
                seen("OutsideLong", 1, 6.0, [
                    seen("TopofMid", 1, 15.0, [
                        seen("OutsideLong", 1, 30.0, [
                            seen("OutsideLong", 1, 45.0)
                        ])
                    ])
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 4 OutsideTunnel -> UpperTunnel",
        "    - 1 UpperTunnel -> UpperTunnel",
        "    - 1 LowerTunnel -> Catwalk",
        "    - 1 Middle -> LowerTunnel",
        "    - 1 MidDoors -> kuoli MidDoors (37 s)",
        "  - 1 OutsideLong -> TopofMid -> OutsideLong -> OutsideLong",
    ]


def test_the_parts_of_one_division_are_siblings_and_not_a_sequence(
) -> None:
    """The defect the form pass was called to fix, pinned.

    ``2 Outside`` divides at 30 s into a player who goes on and a player who
    was killed at 27 s. The old rendering spliced the survivor's chain onto
    the shared row and shifted the death underneath it, so the death read as
    something that happened **after** a row ending in a later second -- the
    seconds ran backwards down the page. They are two parts of one moment
    and are now two items at one level.
    """
    text = render(
        route_report(
            [
                seen("Outside", 4, 6.0, [
                    seen("Outside", 2, 15.0, [
                        seen("Mini", 1, 30.0, [seen("Mini", 1, 45.0)]),
                        killed("Mini", 27.0),
                    ]),
                    seen("Vending", 1, 15.0, [
                        seen("Lobby", 1, 30.0, [seen("Lobby", 1, 45.0)])
                    ]),
                    seen("Lobby", 1, 15.0, [
                        seen("Hut", 1, 30.0, [seen("Hut", 1, 45.0)])
                    ]),
                ]),
            ]
        )
    )
    rows = route_rows(text)[1:]
    assert rows == [
        "  - 4 Outside",
        "    - 2 Outside",
        "      - 1 Mini -> Mini",
        "      - 1 kuoli Mini (27 s)",
        "    - 1 Vending -> Lobby -> Lobby",
        "    - 1 Lobby -> Hut -> Hut",
    ]
    # The two parts of the 30 s division are SIBLINGS, at one indent, and
    # neither is spliced onto the row that carried the shared stretch.
    survivor, dead = rows[2], rows[3]
    assert survivor.index("-") == dead.index("-"), (survivor, dead)


def test_a_death_states_its_place_and_its_own_moment() -> None:
    """``kuoli`` and where, which is the product owner's correction.

    The seconds are the **death's** and not the sample point's -- 27 s under
    a 30-second point -- which is the whole reason the number is printed.
    """
    text = render(
        route_report([seen("Outside", 1, 6.0, [killed("Mini", 27.0)])])
    )
    assert "  - 1 Outside -> kuoli Mini (27 s)" in text


def test_a_player_the_sample_lost_is_not_written_as_a_death() -> None:
    """The two claims the story exists to keep apart, side by side.

    A missing sample point is not evidence of a death, and the row says only
    what is true: the sample lost the player. Asserted **negatively as
    well**, because the failure this guards is the row reading as a death.

    The negative assertion covers **the whole block**. It used to be bounded
    by splitting on ``"- 6 s"``, a token this fixture's block does not
    contain at all -- so the split was a no-op dressed as a bound, and a
    reader would have taken the claim to be narrower than it was.
    """
    text = render(route_report([seen("Outside", 1, 6.0, [lost(15.0)])]))
    rows = block(text, "Pistooli")
    assert "  - 1 Outside -> poistui otannasta" in rows
    assert ROUTE_DIED not in rows


def test_a_round_that_reached_no_sample_point_says_so_and_claims_no_route(
) -> None:
    """The row is written and states why it is empty.

    Dropping it would leave the heading counting a round the reader never
    sees; writing a bare bold line would leave a heading with nothing under
    it.
    """
    text = render(route_report([]))
    assert route_rows(text)[1:] == [
        "  - *kierros ratkesi ennen ensimmäistä näytepistettä*"
    ]


def test_the_rows_heading_says_when_against_whom_and_how_it_ended() -> None:
    """Three things in one order, and the round number beside them.

    The date and the opponent come from the map's own demo list and not from
    the route, so this also checks that the join by ``map_demo_id`` holds.
    """
    played = [
        PlayedMap(
            map_demo_id="1-aaa-0",
            indexed=True,
            played_on=date(2026, 9, 20),
            opponent="popsiCS",
        )
    ]
    text = render(
        route_report(
            [seen("Outside", 1, 6.0)], won=True, round_no=13, played=played
        )
    )
    assert (
        "- **2026-09-20, vastustaja popsiCS -- voitto** (kierros 13)" in text
    )


@pytest.mark.parametrize(
    ("won", "expected"),
    [(True, "voitto"), (False, "häviö"), (None, "kierroksen tulos ei tiedossa")],
)
def test_every_outcome_including_the_unread_one_is_written_out(
    won: bool | None, expected: str
) -> None:
    """Three states and three words, and the third is not a defeat.

    ``won`` is nullable in the classified table, so an unread outcome is a
    gap in the recording. It borrows the block record's own wording, because
    it is the same state of the same column.
    """
    text = render(route_report([seen("Outside", 1, 6.0)], won=won))
    assert f"-- {expected}** ({ROUND_LABEL} 1, " in text


def test_a_hand_imported_demo_says_it_is_not_in_the_index() -> None:
    """The same phrase the map's own demo list uses, for the same absence.

    Two "not known" marks side by side would read as two independent gaps;
    the demo has neither a date nor an opponent for one single reason.
    """
    text = render(route_report([seen("Outside", 1, 6.0)]))
    assert (
        f"- **{MATCH_NOT_INDEXED} -- voitto** (kierros 1, "
        f"{_identifier(DEMO_ID)})" in text
    )


def test_a_route_whose_demo_the_map_does_not_list_carries_the_id() -> None:
    """A hand-edited report, and the one thing about it that is certainly
    true.

    ``aggregate`` cannot produce this -- a map's routes are built from the
    map's own rows -- and the row must not print :data:`MATCH_NOT_INDEXED`,
    which would be a **claim about the match index** for a demo that may
    well be in it under another map.
    """
    played = [
        PlayedMap(
            map_demo_id="1-aaa-0",
            indexed=True,
            played_on=date(2026, 9, 20),
            opponent="popsiCS",
        )
    ]
    entry = round_type(
        "pistol", 1, routes=one_route([seen("Outside", 1, 6.0)], demo="elsewhere")
    )
    text = render(
        report([map_report("de_nuke", [side("T", [entry])], played=played)])
    )
    assert "- **`elsewhere` -- voitto** (kierros 1)" in text
    assert "ei otteluindeksissä -- voitto" not in text


def test_the_routes_come_before_the_blocks_observation_rows() -> None:
    """His sketch's order: the route is what the pistol block is about.

    Set after the marginal distributions they would read as a footnote to
    them, which is the opposite of what he asked for.
    """
    text = render(
        route_report([seen("Outside", 1, 6.0)])
    )
    rows = block(text, "Pistooli").splitlines()
    first_observation = next(
        index
        for index, row in enumerate(rows)
        if row.startswith("- ensimmäinen kuolema")
    )
    assert rows[0].startswith(f"- **{MATCH_NOT_INDEXED} -- voitto**"), rows
    assert rows[1] == "  - 1 Outside", rows
    assert first_observation == 2, rows


def test_the_reading_guide_explains_the_route_only_where_there_is_one() -> None:
    """Flagged, like the two match-index notes and unlike the record's.

    A report with no pistol block would otherwise carry a paragraph defining
    an indentation that appears nowhere in it -- the same rule the unindexed
    demo's note follows.
    """
    with_route = render(route_report([seen("Outside", 1, 6.0)]))
    without = render(
        report([map_report("de_nuke", [side("T", [round_type("eco", 1)])])])
    )
    assert "Pistoolilohkon rivit kertovat reitin" in with_route
    assert "Pistoolilohkon rivit kertovat reitin" not in without
    assert "poistui otannasta" in with_route
    # Story 4.19: the block opens with its "Reitti:" rows before the rounds'
    # bold rows, and the paragraph says so.
    (trees,) = [
        line
        for line in with_route.splitlines()
        if line.startswith("- Pistoolilohkon rivit")
    ]
    assert f'"{ROUTE_PATTERN_LABEL}:"-riveillä' in trees, trees
    assert "poistui otannasta" not in without


def test_the_reading_guide_says_the_arrow_is_not_adjacency() -> None:
    """The spec's "Never", written where the reader meets the arrow.

    These are positions several seconds apart, and the product owner
    corrected exactly that reading once, on ``Ruins -> Banana 27``: the way
    goes through an area the sampling never saw.
    """
    guide = render(route_report([seen("Outside", 1, 6.0)])).split("## Lukuohje")[1]
    assert "ei tarkoita, että paikat olisivat vierekkäin" in guide


def test_the_reading_guide_denies_that_a_rows_end_is_the_rounds_end() -> None:
    """The one sentence that tells the reader how to read the end of a row.

    It said *"kierros oli jo ohi"* and was **wrong for 97.3 per cent of the
    rows it described**: measured over the archive, 285 of the 293 rounds
    that reach the grid's last point record a death after it, so the usual
    reason a row stops is that the sampling ran out while the round ran on.

    The negative assertion is the one that matters: a sentence that merely
    mentions the grid while still telling the reader the round was over
    would satisfy a positive check on its own.
    """
    guide = render(route_report([seen("Outside", 1, 6.0)])).split("## Lukuohje")[1]
    assert "Rivin loppuminen ei tarkoita, että kierros olisi ohi" in guide
    assert "otanta loppui kesken kierroksen" in guide
    assert "kierros oli jo ohi" not in guide


def test_an_unnamed_area_on_a_route_is_marked_and_explained() -> None:
    """A living tick the game gave no place name is the report's own
    ``tuntematon alue``.

    It raises the same flag every other area row raises, so the reading
    guide's existing paragraph covers it -- and it is emphatically not
    "poistui otannasta", which is a player the sample lost.
    """
    text = render(route_report([seen(None, 1, 6.0)]))
    assert "  - 1 tuntematon alue" in text
    assert "tuntematon alue: pelin aluenimeä ei saatu" in text
    assert "poistui otannasta" not in block(text, "Pistooli")


def test_an_area_name_from_a_workshop_map_cannot_break_the_row() -> None:
    """The fourth string the demo gives, escaped as the other three are.

    An area is free text out of ``m_szLastPlaceName``; unescaped, a name
    holding an asterisk would set the rest of the chapter in italics -- and
    the row carries the claim.
    """
    text = render(route_report([seen("*|Aim|* Botz", 1, 6.0)]))
    assert r"  - 1 \*\|Aim\|\* Botz" in text


@pytest.mark.parametrize(
    ("played_on", "opponent", "expected"),
    [
        (None, "popsiCS", "päivämäärä ei tiedossa, vastustaja popsiCS"),
        (date(2026, 9, 20), None, "2026-09-20, vastustaja ei tiedossa"),
        (None, None, "päivämäärä ei tiedossa, vastustaja ei tiedossa"),
    ],
)
def test_an_indexed_demo_writes_out_whichever_half_is_missing(
    played_on: date | None, opponent: str | None, expected: str
) -> None:
    """Two parts in one order, and neither is dropped when it is absent.

    ``_played_map_line``'s rule, and the same reason: a dropped part would
    move the other, and a reader scanning four rows for a date would find a
    name in its place. They are independent -- 35 of the archive's 66
    indexed matches carry no finish time and every one of them can still be
    named -- so all three combinations are written out.

    Not one of them is :data:`MATCH_NOT_INDEXED`, which means something
    else: the index does not hold the match at all.
    """
    played = [
        PlayedMap(
            map_demo_id="1-aaa-0",
            indexed=True,
            played_on=played_on,
            opponent=opponent,
        )
    ]
    text = render(route_report([seen("Outside", 1, 6.0)], played=played))
    assert f"- **{expected} -- voitto** (kierros 1)" in text
    assert "ei otteluindeksissä" not in block(text, "Pistooli")


def test_a_deaths_second_is_rounded_and_not_truncated() -> None:
    """The one place the two differ, pinned without the archive.

    Measured 2026-09-25: mutating ``round`` to ``int`` left **839
    non-archive tests passing**, because every other fixture's death lands
    on a whole second. The archive's own ``t_s`` is four decimals, so this
    is the shape of every real row and not a corner.

    Both directions are here, because a rounding is two claims: 21.9531
    must not read as the second before it, and 26.4 must not read as the
    second after.
    """
    text = render(
        route_report(
            [
                seen("Outside", 2, 6.0, [
                    killed("Lobby", 21.9531),
                    killed("Mini", 26.4),
                ]),
            ]
        )
    )
    assert "1 kuoli Lobby (22 s)" in text
    assert "1 kuoli Mini (26 s)" in text
    assert "(21 s)" not in text


def test_a_half_second_rounds_to_even_and_the_guide_does_not_promise_otherwise(
) -> None:
    """``round`` is half-to-even, and the docstring says so rather than
    hiding it.

    26.5 s prints ``26`` and 27.5 s prints ``28``. It is pinned because it
    is surprising, not because it is right: the archive's ``t_s`` is tick
    arithmetic and never lands on an exact half, so this is a property of
    the stdlib call and the place a future reader will trip.
    """
    text = render(
        route_report(
            [
                seen("Outside", 2, 6.0, [
                    killed("Lobby", 26.5),
                    killed("Mini", 27.5),
                ]),
            ]
        )
    )
    assert "1 kuoli Lobby (26 s)" in text
    assert "1 kuoli Mini (28 s)" in text


def test_a_block_whose_rounds_reached_no_sample_point_gets_no_route_guide(
) -> None:
    """The flag counts **rows**, and this is the state that tells them apart.

    Measured 2026-09-25: gating the flag on ``entry.routes`` instead of on
    the rows they render left all 784 non-archive tests passing, because no
    fixture held a pistol block made only of rounds that reached no sample
    point. Such a block prints the note and not one route row, so the
    guide's two paragraphs would define an indentation, an arrow and a
    ``poistui otannasta`` that appear nowhere in the report -- which is the
    exact failure ``_Flags.routes_shown`` exists to prevent.
    """
    text = render(route_report([]))
    assert "*kierros ratkesi ennen ensimmäistä näytepistettä*" in text
    assert ROUTE_ARROW not in block(text, "Pistooli")
    assert "Pistoolilohkon rivit kertovat reitin" not in text
    assert "Rivin loppuminen ei tarkoita" not in text


def test_a_player_the_sample_lost_and_finds_again_keeps_their_route() -> None:
    """The rendered half of the ``gone`` continuation.

    The domain builds the branch; this is what the reader sees of it. The
    row must **not** stop at the loss, because the two areas under it are
    positions the archive really holds.
    """
    text = render(
        route_report(
            [
                seen("Outside", 1, 6.0),
                RouteStep(
                    fate="gone",
                    seconds=6.0,
                    area=None,
                    flag=None,
                    players=1,
                    steps=[seen("Lobby", 1, 15.0, [seen("Hut", 1, 30.0)])],
                ),
            ]
        )
    )
    assert "  - 1 poistui otannasta -> Lobby -> Hut" in text


# --- The form pass (Story 4.11, review round 2) ---------------------------------


def test_every_route_row_is_a_markdown_list_item() -> None:
    """The shape a Markdown preview needs, asserted without a renderer.

    **Why this is a test and not a matter of taste.** The rows used to open
    with ``-> ``, which is not a list marker. Rendered through CommonMark --
    which is how the product owner reads the report -- those lines were lazy
    continuations of the paragraph in the item above, **every space of their
    indentation was discarded**, and a whole block collapsed into one line:
    a reader saw an eleven-step chain where the data held a division. That
    is the one misreading this story exists to prevent.

    Three properties, and each is a different way to break it again:

    * every row is a list item (``- `` after its indent), so nothing is a
      lazy continuation;
    * every indent is a whole number of two-space levels, so a marker never
      lands between columns;
    * no row jumps more than one level deeper than the row before it, which
      is what CommonMark needs to nest rather than to start a new list.

    Asserted on the raw rows and not through a Markdown library on purpose:
    a rendering dependency in the test suite would be a second thing to keep
    working for a property the shape itself states.
    """
    text = render(
        route_report(
            [
                seen("Outside", 3, 6.0, [
                    seen("Outside", 2, 15.0, [
                        seen("Mini", 1, 30.0, [seen("Mini", 1, 45.0)]),
                        killed("Mini", 27.0),
                    ]),
                    seen("Lobby", 1, 15.0, [seen("Hut", 1, 30.0)]),
                ]),
                seen("TSpawn", 1, 6.0, [seen("Outside", 1, 15.0)]),
            ]
        )
    )
    rows = [row for row in route_rows(text) if row.startswith(" ")]
    assert len(rows) >= 5, rows

    levels = []
    for row in rows:
        indent = len(row) - len(row.lstrip(" "))
        assert indent % 2 == 0, row
        assert row[indent:].startswith("- "), row
        assert not row.lstrip().startswith(ROUTE_ARROW), row
        levels.append(indent // 2)

    assert min(levels) == 1, levels
    for before, after in zip(levels, levels[1:], strict=False):
        assert after <= before + 1, (before, after, rows)


def test_no_part_of_a_division_is_spliced_onto_the_row_above_it() -> None:
    """The row ends at the division point. Every part, no exceptions.

    The old rendering gave the **first** part's chain to the parent's row
    and only the rest their own, which made one arbitrary part look like the
    continuation of the group and the others like afterthoughts. Here the
    group divides three ways at 15 s: the row carrying ``4 Outside`` must
    end there, and all three parts must be at one level under it.
    """
    text = render(
        route_report(
            [
                seen("Outside", 4, 6.0, [
                    seen("Lobby", 2, 15.0, [seen("Hut", 2, 30.0)]),
                    seen("Vending", 1, 15.0, [seen("Mini", 1, 30.0)]),
                    seen("Ramp", 1, 15.0, [seen("Heaven", 1, 30.0)]),
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 4 Outside",
        "    - 2 Lobby -> Hut",
        "    - 1 Vending -> Mini",
        "    - 1 Ramp -> Heaven",
    ]


def test_two_deaths_that_print_alike_are_written_once_with_their_count() -> None:
    """The near-tie merge, inline.

    26.4 s and 26.49 s are two observations in the model and round to the
    same second, so unmerged the reader is shown ``1 kuoli Mini (26 s)``
    twice and cannot tell one death written twice from two. Merged it reads
    as the same two deaths at an identical moment always have --
    ``aggregate`` groups those into one step, so without this the rendering
    disagreed with itself either side of a rounding boundary.
    """
    text = render(
        route_report(
            [
                seen("Outside", 3, 6.0, [
                    killed("Mini", 26.4),
                    killed("Mini", 26.49),
                    killed("Lobby", 19.0),
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 3 Outside -> 2 kuoli Mini (26 s), 1 kuoli Lobby (19 s)",
    ]


def test_deaths_a_second_apart_stay_two_parts() -> None:
    """The merge is on the **printed** text and nothing wider.

    Two deaths that round to different seconds are two claims the reader can
    act on separately, and merging them would hide a real difference. The
    boundary is exactly "would these two rows read alike".
    """
    text = render(
        route_report(
            [
                seen("Outside", 2, 6.0, [
                    killed("Mini", 26.4),
                    killed("Mini", 27.6),
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 2 Outside -> 1 kuoli Mini (26 s), 1 kuoli Mini (28 s)",
    ]


def test_parts_that_print_alike_but_carry_branches_stay_apart() -> None:
    """Only leaves merge, and a branch is never a leaf.

    Two parts whose heads read the same still went different ways, so the
    rows are not the same row however they begin -- merging them would throw
    one of the two journeys away. The heads here are identical by
    construction.
    """
    text = render(
        route_report(
            [
                seen("Outside", 2, 6.0, [
                    RouteStep(
                        fate="gone", seconds=15.0, area=None, flag=None,
                        players=1,
                        steps=[seen("Lobby", 1, 30.0)],
                    ),
                    RouteStep(
                        fate="gone", seconds=15.0, area=None, flag=None,
                        players=1,
                        steps=[seen("Ramp", 1, 30.0)],
                    ),
                ]),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 2 Outside",
        "    - 1 poistui otannasta -> Lobby",
        "    - 1 poistui otannasta -> Ramp",
    ]


def test_an_unindexed_demo_is_told_apart_by_its_id() -> None:
    """Two rows that would otherwise be the same row.

    An unindexed demo has no date and no opponent, so two of them on one map
    whose pistol rounds share a number and an outcome render identically --
    the confusion :meth:`~pappascout.domain.report.RoundTypeReport
    ._check_routes_are_the_round_types_own_rounds` refuses one layer up, let
    through by the rendering. The id is what tells them apart, exactly as it
    does on the map's own demo list.
    """
    played = hand_imported("Nuke_vs_a", "Nuke_vs_b")
    entry = round_type(
        "pistol",
        2,
        routes=[
            RoundRoute(
                map_demo_id=demo, round_no=1, won=True,
                steps=[seen("Outside", 1, 6.0)],
            )
            for demo in ("Nuke_vs_a", "Nuke_vs_b")
        ],
        record=RoundRecord(wins=2, losses=0, unknown=0),
        demos=2,
    )
    text = render(
        report([map_report("de_nuke", [side("T", [entry], demos=2)], played=played)])
    )
    headings = [row for row in route_rows(text) if row.startswith("- **")]
    assert headings == [
        f"- **{MATCH_NOT_INDEXED} -- voitto** (kierros 1, `Nuke_vs_a`)",
        f"- **{MATCH_NOT_INDEXED} -- voitto** (kierros 1, `Nuke_vs_b`)",
    ]
    assert len(set(headings)) == 2, headings


def test_an_indexed_demo_carries_no_id_on_the_row() -> None:
    """The id is on the row only where it is the row's only identifier.

    An indexed row is already told apart by its date and its opponent, and
    an id on it would do the traceability chapter's work twice in the body
    -- which is the rule the report keeps everywhere else.
    """
    played = [
        PlayedMap(
            map_demo_id="1-aaa-0",
            indexed=True,
            played_on=date(2026, 9, 20),
            opponent="popsiCS",
        )
    ]
    text = render(
        route_report([seen("Outside", 1, 6.0)], played=played)
    )
    assert "(kierros 1)" in text
    assert "1-aaa-0" not in block(text, "Pistooli")


def test_the_reading_guide_calls_the_division_a_nesting() -> None:
    """The guide describes the carrier the form actually uses.

    It described **indentation**, which a Markdown preview discards; the
    rows are list items now and the division is the nesting. The paragraph
    also has to say the thing a nested list does not say by itself: rows at
    one level are alternatives to each other and not a sequence, which is
    why their seconds are not in increasing order.
    """
    guide = render(route_report([seen("Outside", 1, 6.0)])).split("## Lukuohje")[1]
    assert "Jakautuminen on listan sisennys, ei nuoli" in guide
    assert "toistensa vaihtoehtoja" in guide


def test_a_crunch_round_entered_twice_says_it_was_not_simultaneous() -> None:
    """Story 4.5: ``yhtä aikaa`` only when every sample point names the same
    directions.

    The round below reached the area at two moments from two different pairs
    of directions, with two players each time. Its union is four directions,
    and "yhtä aikaa suunnista" over four would claim a moment with four
    directions and two players -- the state the model now refuses on a single
    point. The row says ``eri hetkinä`` instead, and names no moment.
    """
    entry = AnomalyRound(
        map_demo_id=DEMO_ID,
        round_no=3,
        round_type="eco",
        points=[
            AnomalyPoint(sample_t_s=27.0, players=2, sources=["Middle", "OutsideLong"]),
            AnomalyPoint(sample_t_s=30.0, players=2, sources=["MidDoors", "Ruins"]),
        ],
    )
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[crunch_anomaly(rounds=[entry])]))
    )
    assert (
        "kierros 3 (eco): 2 pelaajaa, suunnista MidDoors, Middle, OutsideLong "
        "ja Ruins eri hetkinä"
    ) in text
    assert "yhtä aikaa" not in text
    # The other branch: the same directions at both moments are simultaneous.
    same = entry.model_copy(
        update={
            "points": [
                AnomalyPoint(sample_t_s=s, players=2, sources=["Arch", "TopofMid"])
                for s in (27.0, 30.0)
            ]
        }
    )
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[crunch_anomaly(rounds=[same])]))
    )
    assert "2 pelaajaa, yhtä aikaa suunnista Arch ja TopofMid" in text
    assert "eri hetkinä" not in text


# --- The route in his callouts (Story 4.13) -----------------------------------


def test_the_count_is_written_once_at_the_head_of_a_row() -> None:
    """Form B, which the product owner chose on 2026-09-26: a group that stays
    together does not change size, so the count is the row's and not every
    step's. The parts of a division keep theirs, because there the number is
    what differs."""
    text = render(
        route_report(
            [
                seen("outside", 4, 6.0, [
                    seen("lobby", 4, 9.0, [
                        seen("radio", 4, 12.0, [
                            seen("ramp", 4, 18.0, [
                                seen("hell", 2, 21.0),
                                seen("admin", 2, 21.0),
                            ]),
                        ]),
                    ]),
                ], flag="coarse"),
            ]
        )
    )
    assert route_rows(text)[1:] == [
        "  - 4 outside (karkea) -> lobby -> radio -> ramp -> 2 hell, 2 admin",
    ]


def test_a_coarse_place_is_marked_and_the_guide_explains_the_mark() -> None:
    text = render(route_report([seen("outside", 1, 6.0, flag="coarse")]))
    assert "  - 1 outside (karkea)" in route_rows(text)
    guide = text.split("## Lukuohje")[1]
    assert "(karkea) paikan perässä" in guide
    assert "(pelin nimi) paikan perässä" not in guide


def test_a_game_name_is_marked_and_the_guide_explains_the_mark() -> None:
    text = render(route_report([seen("Crane", 1, 6.0, flag="no_callout")]))
    assert "  - 1 Crane (pelin nimi)" in route_rows(text)
    guide = text.split("## Lukuohje")[1]
    assert "(pelin nimi) paikan perässä" in guide
    assert "(karkea) paikan perässä" not in guide


def test_a_death_in_a_flagged_place_carries_the_mark_before_its_second() -> None:
    text = render(
        route_report(
            [seen("lobby", 1, 6.0, [killed("outside", 27.0, flag="coarse")])]
        )
    )
    assert "  - 1 lobby -> kuoli outside (karkea) (27 s)" in route_rows(text)


def test_a_map_without_a_table_is_named_once_and_its_steps_are_unmarked() -> None:
    """The spec's matrix: *"game names throughout, flagged once for the
    map"* -- no mark on the steps, one sentence naming the map."""
    text = render(
        route_report(
            [seen("Lobby", 2, 6.0, [seen("Vending", 2, 9.0, flag="no_table")],
                  flag="no_table")]
        )
    )
    assert route_rows(text)[1:] == ["  - 2 Lobby -> Vending"]
    guide = text.split("## Lukuohje")[1]
    assert "ei ole callout-taulua" in guide
    assert "`de_nuke`" in guide.split("ei ole callout-taulua")[1]


def test_no_callout_note_is_printed_for_a_translated_route() -> None:
    """Each flag's paragraph only where its mark is printed."""
    guide = render(route_report([seen("lobby", 1, 6.0)])).split("## Lukuohje")[1]
    assert "callout-taulua" not in guide
    assert "(karkea)" not in guide
    assert "(pelin nimi)" not in guide


def test_the_reading_guide_says_the_route_keeps_only_the_junctions() -> None:
    """The steps are not sample points any more, and the guide must stop
    saying they are: the route reads every point and keeps the start, the
    junctions and the last observation, in callouts.

    Since Story 4.15 the callouts are said once for the whole report, and
    the route paragraph must stop claiming the rest of the report is in the
    game's names -- it is not."""
    guide = render(route_report([seen("lobby", 1, 6.0)])).split("## Lukuohje")[1]
    assert "läpikulkupaikat jätetään pois" in guide
    assert "Raportti nimeää paikat calloutteina" in guide
    assert "toisin kuin muualla raportissa" not in guide
    assert "calloutteja eivätkä pelin aluenimiä" not in guide
    assert "näytepisteestä seuraavaan" not in guide


def test_the_nuke_pistol_the_product_owner_saw_reads_through_his_junctions() -> None:
    """Story 4.13's acceptance criterion, built through the **shipped** table
    and the real ``aggregate`` -> ``render`` path rather than hand-built
    steps: the archive's 2026-09-20 ``de_nuke`` T pistol, its players' dense
    paths as the archive holds them (``tests/data/pistol_routes.json`` pins
    the archive's own rendering; this is the same round in miniature). Four
    run through Lobby and radio to Ramp before they divide, one of them via
    his *trophy* without leaving the row, and the fifth is a branch of his
    own.
    """
    table = load_callouts(
        load_settings(REAL_SETTINGS, env_files=()).league.map_pool
    )["de_nuke"]
    grid = [6.0 + 3 * n for n in range(7)]
    # Every player has a row at every moment, as ``parse`` writes them; a
    # shorter path here would read as a player the sample lost.
    paths = {
        "p1": ["TSpawn", "Outside", "Outside", "Outside", "Outside", "Outside",
               "Outside"],
        "p2": ["Outside", "Lobby", "Trophy", "Control", "Ramp", "Hell", "Hell"],
        "p3": ["Outside", "Lobby", "Trophy", "Control", "Ramp", "Admin", "Hell"],
        "p4": ["Outside", "Lobby", "Trophy", "Control", "Ramp", "Heaven",
               "Heaven"],
        "p5": ["Outside", "Lobby", "Vending", "Control", "Ramp", "Hell", "Hell"],
    }
    ticks = [
        {
            "map_demo_id": DEMO_ID,
            "round_no": 1,
            "player_id": player,
            "sample_kind": "time",
            "sample_t_s": grid[index],
            "area": area,
            "is_alive": True,
        }
        for player, areas in paths.items()
        for index, area in enumerate(areas)
    ]
    routes = routes_for(
        [{"map_demo_id": DEMO_ID, "round_no": 1, "won": True}],
        ticks,
        [],
        ["team"],
        {DEMO_ID: 0},
        table,
    )
    text = render(route_report(routes[0].steps))
    assert route_rows(text)[1:] == [
        "  - 4 outside (karkea) -> lobby -> radio -> ramp -> 3 hell, 1 heaven",
        "  - 1 t spawn -> outside (karkea)",
    ]


def test_an_uncertain_callout_is_marked_and_explained() -> None:
    """Story 4.13 review: an inferred or guessed callout does not print like
    his word."""
    text = render(route_report([seen("window", 1, 6.0, flag="inferred")]))
    assert "  - 1 window (päätelty)" in route_rows(text)
    guide = text.split("## Lukuohje")[1]
    assert "(päätelty) paikan perässä" in guide
    assert "(arvio) reitin" not in guide


def test_a_coarse_uncertain_place_prints_both_words_in_one_bracket() -> None:
    text = render(route_report([seen("canal", 1, 6.0, flag="coarse_inferred")]))
    assert "  - 1 canal (karkea, päätelty)" in route_rows(text)
    guide = text.split("## Lukuohje")[1]
    assert "(karkea) paikan perässä" in guide
    assert "(päätelty) paikan perässä" in guide


def test_a_back_and_forth_prints_both_places_with_their_marks() -> None:
    step = RouteStep(
        fate="seen", seconds=6.0, area="main", flag=None,
        alternates_with="outside", alternates_flag="coarse", players=1,
        steps=[seen("a site", 1, 20.0)],
    )
    text = render(route_report([step]))
    assert route_rows(text)[1:] == ["  - 1 main ⇄ outside (karkea) -> a site"]
    assert "edestakaisin" in text.split("## Lukuohje")[1]


def test_the_no_table_note_names_each_map_once() -> None:
    """Two blocks of one untranslated map, and a second map: each named
    once, in the order the report meets them."""
    def block_of(map_name: str, sides: list[str]):
        return map_report(
            map_name,
            [
                side(
                    name,
                    [round_type("pistol", 1, routes=one_route(
                        [seen("Lobby", 1, 6.0, flag="no_table")]
                    ))],
                )
                for name in sides
            ],
        )

    text = render(report([
        block_of("de_mirage", ["CT", "T"]), block_of("de_cache", ["T"])
    ]))
    guide = text.split("## Lukuohje")[1]
    note = next(
        line for line in guide.splitlines() if "ei ole callout-taulua" in line
    )
    assert note.count("`de_mirage`") == 1, note
    assert note.count("`de_cache`") == 1, note


# --- The match rule, and the advance as a habit (Story 4.5) --------------------

#: The product owner's rule as shipped: printed from two matches on.
MATCH_RULE = ReportSettings(anomaly_min_matches=2)

#: Two league matches of one map: two demo ids of different matches, dated.
MATCH_A = "1-aaaaaaaa-0000-0000-0000-000000000001-0"
MATCH_B = "1-bbbbbbbb-0000-0000-0000-000000000002-0"


def _two_match_map() -> MapReport:
    """``de_nuke`` from two dated matches, with a CT eco and force block."""
    return map_report(
        "de_nuke",
        [
            side(
                "CT",
                [
                    round_type("eco", 3, demos=2, matches=2),
                    round_type("force", 2, demos=2, matches=2),
                ],
                demos=2,
                matches=2,
            )
        ],
        played=[
            PlayedMap(map_demo_id=MATCH_B, indexed=True,
                      played_on=date(2026, 9, 20), opponent="B-joukkue"),
            PlayedMap(map_demo_id=MATCH_A, indexed=True,
                      played_on=date(2026, 9, 13), opponent="A-joukkue"),
        ],
    )


def _advance(rounds=None, *, map_name="de_ancient", area="TSideLower", m=3):
    """A CT advance row. One eco round of one demo unless told otherwise."""
    entries = rounds if rounds is not None else [anomaly_round()]
    return anomaly(
        rule="ct_advance",
        map_name=map_name,
        area=area,
        rounds=entries,
        orientation=[
            (demo, 0.93, 296)
            for demo in dict.fromkeys(entry.map_demo_id for entry in entries)
        ],
        m=m,
    )


def _lobby_habit() -> Anomaly:
    """The product owner's own example: Nuke, Lobby, eco in one match and
    force in another -- one habit, *"sama tapa"*."""
    return _advance(
        [
            anomaly_round(demo=MATCH_A, round_no=19, round_type="force", players=1),
            anomaly_round(demo=MATCH_B, round_no=14, round_type="eco", players=1),
        ],
        map_name="de_nuke",
        area="Lobby",
        m=5,
    )


def _map_chapter(text: str, name: str) -> str:
    """One map chapter's text, heading to the next chapter."""
    return text.split(f"## `{name}`")[1].split(chr(10) + "## ")[0]


def test_an_advance_is_a_habit_in_the_map_chapter() -> None:
    """His distinction, 2026-09-25: an advance is a habit and not a strategy.

    It is printed in the map chapter under the habits label, **not** in the
    anomaly chapter, and the anomaly chapter says where it went.
    """
    text = render(report([_two_match_map()], anomalies=[_lobby_habit()]), MATCH_RULE)
    chapter = _map_chapter(text, "de_nuke")
    assert f"- **{HABITS_LABEL}:**" in chapter
    # Said in words since Story 4.12: what they do, how often, on which buys.
    assert (
        "  - CT-pelaaja puskee alueelle Lobby säästökierroksilla, 2 kertaa: "
        "force 1, eco 1 (2/5 säästökierroksesta, 2/2 ottelussa; eco k14 "
        "2026-09-20, force k19 2026-09-13)"
    ) in chapter
    # Newest match first, as the played-maps list above it -- although the
    # model holds the rounds the other way round.
    assert [e.map_demo_id for e in _lobby_habit().rounds] == [MATCH_A, MATCH_B]
    anomalies = anomaly_text(text)
    assert "CT-eteneminen (" not in anomalies
    assert HABITS_POINTER in anomalies


def test_a_habit_is_worded_as_an_observation_and_names_no_pattern() -> None:
    """A habit must not read as a strategy: none of the strategy words, no
    "usein", nothing about why.

    **``pusku`` left this list deliberately in Story 4.12**, and the row now
    says ``puskee``. A habit row reports a CT player **inside ground the T
    side holds, on a save round**; being there *is* having pushed. At the
    shipped ``anomaly_min_matches`` 2 the row is raised only when it recurs
    across matches (this test runs with that rule on); with the rule off a
    one-match visit prints with the same verb.
    :func:`test_stack_and_crunch_rows_name_no_push` pins the other half, for
    reasons of its own. The verb is asserted present, so the change is
    visible here and not merely unguarded: ``"pusku"`` is not a substring of
    ``"puskee"``, so the old list would have gone on passing in silence.
    """
    text = render(report([_two_match_map()], anomalies=[_lobby_habit()]), MATCH_RULE)
    row = [r for r in _map_chapter(text, "de_nuke").splitlines() if "Lobby" in r][0]
    assert " puskee alueelle Lobby " in row, row
    for word in ("crunch", "rush", "stack", "usein", "strat"):
        assert word not in row.lower(), word


def test_stack_and_crunch_rows_name_no_push() -> None:
    """The other half of Story 4.12's rule: the word stays out of the stack
    and crunch rows, and **for different reasons**.

    * **stack** -- a concentration on the CTs' own site. The project
      refuted, twice, a rule that tried to tell it apart as waiting or
      pushing; it cannot be told, so the row names neither.
    * **crunch** -- it is on T-held ground too, so "being there is having
      pushed" would fit it; that is not why the word is kept off. The crunch
      has its own name, the product owner's word for that strategy, and a
      habit is not a strategy (his decision, 2026-09-25), so the habit's verb
      does not belong on it.

    The stem ``pusk`` and not ``pusku``, so neither the noun nor any form of
    the verb can slip in.

    Only the chapter's rows are read: the reading guide's stack paragraph
    says, rightly, that the observation does not tell *"odottaako se
    paikallaan vai puskeeko se"*.
    """
    text = anomaly_text(
        render(
            report([pistol_map()], anomalies=[crunch_anomaly(), stack_anomaly()])
        )
    )
    rows = [row for row in text.splitlines() if row.lstrip().startswith("- ")]
    assert any(row.startswith("- Crunch (") for row in rows), rows
    assert any(row.startswith("- Stack (") for row in rows), rows
    for row in rows:
        assert "pusk" not in row.lower(), row


def test_eco_and_force_in_two_matches_are_one_habit() -> None:
    """Grouped per map and area across save types, the example passes the
    rule; per type it was two one-match rows and neither did."""
    habit = _lobby_habit()
    assert habit.matches == 2
    assert habit.round_types == ["eco", "force"]
    split = [
        _advance([entry], map_name="de_nuke", area="Lobby") for entry in habit.rounds
    ]
    assert [row.matches for row in split] == [1, 1]


def test_a_one_match_advance_is_counted_and_not_raised() -> None:
    """*"jos jokin tällainen toistuu ottelusta toiseen se tulee nostaa
    esiin"* -- and one match's visit is not that, but it is still counted."""
    text = render(report([pistol_map()], anomalies=[_advance()]), MATCH_RULE)
    chapter = _map_chapter(text, "de_ancient")
    assert f"- **{HABITS_LABEL}:**" in chapter
    assert (
        "1 T:n alue, jolla CT-pelaaja nähtiin vain yhdessä ottelussa, jäi "
        "nostamatta"
    ) in chapter
    # The row's own words since Story 4.12 -- "alueella" would pass vacuously.
    assert "alueelle TSideLower" not in chapter
    assert "puskee" not in chapter


def test_a_map_with_no_advance_has_no_habits_block() -> None:
    """No block, not an empty one."""
    text = render(report([pistol_map()], anomalies=[]), MATCH_RULE)
    assert HABITS_LABEL not in _map_chapter(text, "de_ancient")


def test_two_maps_of_one_match_are_one_match_for_the_rule() -> None:
    """A best-of series is one opponent on one evening, not a habit across
    matches: the two demos below are maps ``-0`` and ``-1`` of one match."""
    row = _advance(
        [
            anomaly_round(demo=MATCH_A, round_no=4),
            anomaly_round(demo=MATCH_A[:-1] + "1", round_no=9),
        ]
    )
    assert row.matches == 1


def test_a_one_match_crunch_is_counted_and_not_printed() -> None:
    """The crunch is a strategy and stays in the anomaly chapter, match-ruled
    per area; the stack is printed as before."""
    text = anomaly_text(
        render(
            report([pistol_map()], anomalies=[crunch_anomaly(), stack_anomaly()]),
            MATCH_RULE,
        )
    )
    assert "Crunch (" not in text
    assert "Stack (" in text
    assert "1 crunch-rivi jäi pois, koska se havaittiin vain yhdessä ottelussa" in text
    assert "[report].anomaly_min_matches" in text


def test_a_two_match_crunch_is_printed() -> None:
    """The other branch."""
    row = anomaly(
        rounds=[
            anomaly_round(demo=MATCH_A, round_no=4),
            anomaly_round(demo=MATCH_B, round_no=9),
        ],
        orientation=[(MATCH_A, 0.88, 24), (MATCH_B, 0.88, 24)],
    )
    text = anomaly_text(render(report([pistol_map()], anomalies=[row]), MATCH_RULE))
    assert "Crunch (" in text
    assert "jäi pois" not in text


def test_the_rule_off_raises_every_advance_and_prints_every_crunch() -> None:
    """``0`` is off, as every false value in the section is."""
    text = render(report([pistol_map()], anomalies=[_advance(), crunch_anomaly(area="Ramp")]))
    # "kerran" for one, not "1 kerran" (Story 4.12 review).
    assert "alueelle TSideLower säästökierroksilla, kerran: eco 1 (1/3 " in text
    assert "1 kerran: " not in text
    assert "Crunch (" in anomaly_text(text)
    assert "jäi nostamatta" not in text


# --- Review round 1 (Story 4.5): the cases each claim names ---------------------


def test_advances_elsewhere_do_not_make_the_chapter_say_no_anomalies() -> None:
    """With CT advances in the report and no crunch or stack printed, the
    chapter must not state that the advance rule found nothing beside its
    rows in Huomioitavaa."""
    text = anomaly_text(
        render(report([_two_match_map()], anomalies=[_lobby_habit()]), MATCH_RULE)
    )
    assert "Ei poikkeamia" not in text
    assert "ei ole crunch- eikä stack-rivejä" in text
    assert HABITS_POINTER in text
    # The other branch: a report with no anomaly at all still says so.
    empty = anomaly_text(render(report([pistol_map()], anomalies=[]), MATCH_RULE))
    assert "Ei poikkeamia" in empty
    assert HABITS_POINTER not in empty


def _habit_row(rounds) -> str:
    """The one habit row a two-match ``de_nuke`` Lobby advance prints."""
    text = render(
        report(
            [_two_match_map()],
            anomalies=[_advance(rounds, map_name="de_nuke", area="Lobby", m=5)],
        ),
        MATCH_RULE,
    )
    chapter = _map_chapter(text, "de_nuke")
    return [row for row in chapter.splitlines() if "Lobby" in row][0]


def _pts(*counts: int) -> list[AnomalyPoint]:
    """Advance points three seconds apart with these player counts."""
    return [
        AnomalyPoint(sample_t_s=15.0 + 3 * i, players=count, sources=[])
        for i, count in enumerate(counts)
    ]


def test_a_habit_states_one_player_as_the_singular() -> None:
    """Every point of every round saw one player."""
    row = _habit_row(
        [
            anomaly_round(demo=MATCH_A, round_no=4, points=_pts(1, 1)),
            anomaly_round(demo=MATCH_B, round_no=9, points=_pts(1)),
        ]
    )
    # One player is not a peak: no "jopa" (Story 4.12).
    assert row.startswith("  - CT-pelaaja puskee alueelle Lobby")


def test_a_habit_states_an_equal_count_as_the_observation() -> None:
    """Every point saw two: the count is the observation, not a peak."""
    row = _habit_row(
        [
            anomaly_round(demo=MATCH_A, round_no=4, points=_pts(2, 2)),
            anomaly_round(demo=MATCH_B, round_no=9, points=_pts(2)),
        ]
    )
    assert row.startswith("  - 2 CT-pelaajaa puskee alueelle Lobby")


def test_a_habit_states_differing_points_as_a_peak_within_one_round() -> None:
    """The dense grid's case: one round's points saw 3, 5 and 1 players.

    Compared by the rounds' maxima both rounds read 5 and the row would print
    a flat "5 CT-pelaajaa" -- a peak stated as a fact (review round 1,
    measured on ``de_inferno`` Middle, 3/4/5/5/4/2/2/1).
    """
    row = _habit_row(
        [
            anomaly_round(demo=MATCH_A, round_no=4, points=_pts(3, 5, 1)),
            anomaly_round(demo=MATCH_B, round_no=9, points=_pts(5)),
        ]
    )
    # "jopa" and not "enintään" since Story 4.12: a peak, not a cap.
    assert row.startswith("  - jopa 5 CT-pelaajaa puskee alueelle Lobby")


def test_a_habit_counts_each_buy_type_from_its_own_rounds() -> None:
    """How many times, and how many on each type, read from the row's own
    rounds (Story 4.12) -- two ecos and a half-buy, so a per-type count that
    were a flag or a guess would show, and no force is named because none of
    these rounds was one."""
    row = _habit_row(
        [
            anomaly_round(demo=MATCH_A, round_no=4, round_type="eco"),
            anomaly_round(demo=MATCH_B, round_no=9, round_type="half"),
            anomaly_round(demo=MATCH_B, round_no=11, round_type="eco"),
        ]
    )
    assert " säästökierroksilla, 3 kertaa: eco 2, puoliosto 1 (" in row, row
    assert "force" not in row


def test_a_habit_states_differing_rounds_as_a_peak() -> None:
    """Each round flat, the rounds different from each other: 2 and 2 in one,
    3 in the other. The peak is read over **every** point of **every**
    round, so the row says ``jopa 3`` -- reading only the first round, or
    looking for variation only inside a round, would print a flat count."""
    row = _habit_row(
        [
            anomaly_round(demo=MATCH_A, round_no=4, points=_pts(2, 2)),
            anomaly_round(demo=MATCH_B, round_no=9, points=_pts(3)),
        ]
    )
    assert row.startswith("  - jopa 3 CT-pelaajaa puskee alueelle Lobby"), row


def test_a_habit_lists_buy_types_in_the_report_order_not_count_order() -> None:
    """The rounds arrive eco, force, half, half: model order, count order and
    ``ROUND_TYPE_ORDER`` all differ, so only the report's own order prints
    ``force 1, eco 1, puoliosto 2``."""
    row = _habit_row(
        [
            anomaly_round(demo=MATCH_A, round_no=4, round_type="eco"),
            anomaly_round(demo=MATCH_A, round_no=5, round_type="force"),
            anomaly_round(demo=MATCH_B, round_no=9, round_type="half"),
            anomaly_round(demo=MATCH_B, round_no=10, round_type="half"),
        ]
    )
    assert ", 4 kertaa: force 1, eco 1, puoliosto 2 (" in row, row


def test_the_observed_label_uses_the_report_order() -> None:
    """A crunch seen on eco, half and force: the model holds the types in
    ``constants.ROUND_TYPES`` order (eco, half, force); the label prints them
    in ``ROUND_TYPE_ORDER``, the order the sections and the habit row use,
    so one report never lists the types two ways round."""
    row = crunch_anomaly(
        rounds=[
            anomaly_round(round_no=4, round_type="eco", sources=["Arch", "Mid"]),
            anomaly_round(round_no=5, round_type="half", sources=["Arch", "Mid"]),
            anomaly_round(round_no=6, round_type="force", sources=["Arch", "Mid"]),
        ],
        m=6,
    )
    assert row.round_types == ["eco", "half", "force"]
    text = anomaly_text(render(report([pistol_map()], anomalies=[row])))
    assert "havaittu: force, eco, puoliosto)" in text, text


def test_a_constant_player_count_is_no_peak_when_only_the_alive_differ() -> None:
    """A stack round at 4/5 and 4/4: the same four players, the number alive
    being the denominator. No ``jopa`` -- one player count is not a peak --
    and the fraction is the moment with the most alive."""
    points = [
        AnomalyPoint(
            sample_t_s=15.0, players=4, alive=5, areas=["BombsiteB"], sources=[]
        ),
        AnomalyPoint(
            sample_t_s=30.0, players=4, alive=4, areas=["BombsiteB"], sources=[]
        ),
    ]
    entry = AnomalyRound(
        map_demo_id=DEMO_ID, round_no=13, round_type="eco", points=points
    )
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[stack_anomaly(rounds=[entry])]))
    )
    assert "kierros 13 (eco): 4/5 pelaajaa" in text, text
    assert "jopa" not in text


def test_a_crunch_is_simultaneous_when_one_point_holds_every_direction() -> None:
    """``Anubis_vs_ryhmarama`` round 10 on the dense grid: three directions at
    15 s, two of them again at 18 s. One moment held all three, so the row
    says ``yhtä aikaa`` on either grid (review round 1)."""
    entry = AnomalyRound(
        map_demo_id=DEMO_ID,
        round_no=10,
        round_type="full",
        points=[
            AnomalyPoint(
                sample_t_s=15.0,
                players=3,
                sources=["Alley", "BombsiteB", "LowerTunnel"],
            ),
            AnomalyPoint(
                sample_t_s=18.0, players=3, sources=["Alley", "BombsiteB"]
            ),
        ],
    )
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[crunch_anomaly(rounds=[entry])]))
    )
    assert "yhtä aikaa suunnista Alley, BombsiteB ja LowerTunnel" in text
    assert "eri hetkinä" not in text


def test_the_cap_counts_only_rows_the_match_rule_prints() -> None:
    """The match rule runs first, so the cap's count is of printable rows: 22
    two-match crunches and one one-match crunch leave 2 over the cap and 1 to
    the match rule -- not 3 over the cap."""

    def two_match(index: int) -> Anomaly:
        return anomaly(
            area=f"Alue{index:02d}",
            m=MAX_ANOMALY_LINES + 5,
            rounds=[
                anomaly_round(demo=MATCH_A, round_no=4),
                anomaly_round(demo=MATCH_B, round_no=9),
            ],
            orientation=[(MATCH_A, 0.88, 24), (MATCH_B, 0.88, 24)],
        )

    rows = [two_match(index) for index in range(MAX_ANOMALY_LINES + 2)]
    rows.append(anomaly(area="Yksi", m=MAX_ANOMALY_LINES + 5))
    text = anomaly_text(render(report([pistol_map()], anomalies=rows), MATCH_RULE))
    assert "2 poikkeamaa jäi pois" in text
    assert "1 crunch-rivi jäi pois" in text


def test_a_threshold_above_two_says_fewer_than_n_matches() -> None:
    """``alle N ottelussa`` -- the form the shipped two never prints."""
    text = anomaly_text(
        render(
            report([pistol_map()], anomalies=[crunch_anomaly()]),
            ReportSettings(anomaly_min_matches=3),
        )
    )
    assert "koska se havaittiin alle 3 ottelussa" in text


def test_habits_are_ordered_by_matches_then_rounds_then_area() -> None:
    """``(-matches, -n, area)``: the most recurrent first."""
    third = "1-cccccccc-0000-0000-0000-000000000003-0"
    played = [
        PlayedMap(
            map_demo_id=demo,
            indexed=True,
            played_on=date(2026, 9, day),
            opponent="X",
        )
        for demo, day in ((third, 27), (MATCH_B, 20), (MATCH_A, 13))
    ]
    nuke = map_report(
        "de_nuke",
        [
            side(
                "CT",
                [round_type("eco", 6, demos=3, matches=3)],
                demos=3,
                matches=3,
            )
        ],
        played=played,
    )

    def habit(area: str, demos_rounds) -> Anomaly:
        return _advance(
            [anomaly_round(demo=demo, round_no=no) for demo, no in demos_rounds],
            map_name="de_nuke",
            area=area,
            m=6,
        )

    rows = [
        habit("Alpha", [(MATCH_A, 1), (MATCH_B, 2)]),
        habit("Beta", [(MATCH_A, 3), (MATCH_B, 4), (MATCH_B, 5)]),
        habit("Gamma", [(MATCH_A, 6), (MATCH_B, 7), (third, 8)]),
        habit("Aaa", [(MATCH_A, 9), (MATCH_B, 10)]),
    ]
    text = render(report([nuke], anomalies=rows), MATCH_RULE)
    order = [
        area
        for line in _map_chapter(text, "de_nuke").splitlines()
        for area in ("Gamma", "Beta", "Aaa", "Alpha")
        if f"alueelle {area} " in line
    ]
    # Gamma: 3 matches. Beta: 2 matches, 3 rounds. Aaa and Alpha: 2 and 2, by
    # area name.
    assert order == ["Gamma", "Beta", "Aaa", "Alpha"]


@pytest.mark.parametrize("five_alive_first", [True, False])
def test_a_tied_peak_takes_the_moment_with_more_alive(five_alive_first: bool) -> None:
    """Of two moments with four players, the one with five alive is the
    defence's choice: the row reads ``jopa 4/5`` whichever comes first,
    and ``4/4`` would be the other claim."""
    alive = (5, 4) if five_alive_first else (4, 5)
    points = [
        AnomalyPoint(
            sample_t_s=15.0, players=4, alive=alive[0], areas=["BombsiteB"],
            sources=[],
        ),
        AnomalyPoint(
            sample_t_s=30.0, players=4, alive=alive[1], areas=["BombsiteB"],
            sources=[],
        ),
        AnomalyPoint(
            sample_t_s=45.0, players=3, alive=5, areas=["BombsiteB"], sources=[]
        ),
    ]
    entry = AnomalyRound(
        map_demo_id=DEMO_ID, round_no=13, round_type="eco", points=points
    )
    text = anomaly_text(
        render(report([pistol_map()], anomalies=[stack_anomaly(rounds=[entry])]))
    )
    assert "kierros 13 (eco): jopa 4/5 pelaajaa" in text


def test_the_summary_counts_hidden_points_in_the_plural() -> None:
    """``10 näytepistettä`` -- the plural beside the singular tested above."""
    settings = ReportSettings(skip_sample_seconds=[float(s) for s in range(1, 11)])
    summary = summary_text(render(report([pistol_map()]), settings))
    assert "skip_sample_seconds 10 näytepistettä" in summary


# --- The routes a save-round block repeats (Story 4.14) ------------------------


def place(area: str | None, flag: RouteFlag | None = None) -> RoutePlace:
    return RoutePlace(area=area, flag=flag)


def pattern(
    areas: Sequence[str],
    players: Sequence[int],
    *,
    stayed: bool = False,
    demos: Sequence[str] | None = None,
    newest: bool | None = None,
    flag: RouteFlag | None = None,
) -> RoutePattern:
    """One pattern taken in ``len(players)`` rounds, one demo each unless
    ``demos`` names them -- each its own match, as the ids are not composed."""
    ids = list(demos) if demos is not None else [f"d{n}" for n in range(len(players))]
    return RoutePattern(
        path=[place(area, flag) for area in areas],
        stayed=stayed,
        rounds=[
            RoutePatternRound(map_demo_id=demo, round_no=n + 1, players=count)
            for n, (demo, count) in enumerate(zip(ids, players, strict=True))
        ],
        newest=newest,
    )


def pattern_block(
    patterns: list[RoutePattern],
    *,
    rounds: int = 7,
    matches: int = 4,
    name: str = "force",
    area: list[RoutePattern] | None = None,
) -> Report:
    """One save block on one map of ``matches`` hand-imported demos, with
    ``area`` its area-level patterns (Story 4.32)."""
    ids = [f"d{n}" for n in range(matches)]
    entry = round_type(
        name,
        rounds,
        demos=matches,
        matches=matches,
        route_patterns=patterns,
        area_route_patterns=area,
    )
    return report(
        [
            map_report(
                "de_nuke",
                [side("T", [entry], demos=matches, matches=matches)],
                demo_ids=ids,
            )
        ],
        matches=matches,
    )


def pattern_lines(entry: Report, label: str = ROUTE_PATTERN_LABEL) -> list[str]:
    """A block's printed pattern rows under one label: the fine level's by
    default, the area level's (Story 4.32) with its own."""
    return [
        line
        for line in render(entry).splitlines()
        if line.startswith(f"- {label}:")
    ]


def test_a_recurring_route_prints_his_two_numbers() -> None:
    """The spec's first row, in his form: the rounds of the block, the
    matches, the recency mark, and the players."""
    entry = pattern_block(
        [pattern(["outside", "lobby", "hut"], [3, 3, 3], newest=True)]
    )
    assert pattern_lines(entry) == [
        f"- {ROUTE_PATTERN_LABEL}: outside {ROUTE_ARROW} lobby {ROUTE_ARROW} hut, "
        f"3 pelaajaa (3/7 kierroksesta, 3/4 {MATCH_SAMPLE_UNIT}, "
        f"{RECENCY_NEWEST_INCLUDED})"
    ]


def test_a_route_below_the_blocks_threshold_is_not_printed() -> None:
    """Decision 3: the block's own threshold -- three of seven rounds at the
    shipped setting -- decides, and two rounds do not reach it."""
    entry = pattern_block([pattern(["outside", "lobby"], [3, 3])])
    assert pattern_lines(entry) == []


def test_a_small_blocks_threshold_is_capped() -> None:
    """The cap: a two-round block needs both rounds, as its note says. A
    one-round block prints none, because the model holds no pattern of one
    round for it to print."""
    two = pattern_block([pattern(["hell"], [2, 2], stayed=True)], rounds=2, matches=2)
    assert len(pattern_lines(two)) == 1
    view = view_of(pattern_block([], rounds=1, matches=1))
    block = view.maps[0].buy_classes[0].blocks[0][1]
    assert block.patterns == ()


def test_with_no_threshold_every_recurring_path_prints() -> None:
    """With no threshold in the report the block filters nothing, and every
    path the model holds -- two rounds or more -- prints."""
    entry = pattern_block([pattern(["hell"], [2, 2], stayed=True)])
    unthresholded = entry.model_copy(update={"thresholds_used": {}})
    assert len(pattern_lines(unthresholded)) == 1
    view = view_of(unthresholded)
    line = view.maps[0].buy_classes[0].blocks[0][1].patterns[0]
    assert line.claims[0].n == 2


def test_a_prefix_that_recurs_more_is_printed_beside_its_extension() -> None:
    """The spec's matrix: ``outside -> lobby`` 4/7 and ``outside -> lobby ->
    hut`` 3/7 -- both, because the prefix recurs more."""
    entry = pattern_block(
        [
            pattern(["outside", "lobby"], [4, 4, 4, 4]),
            pattern(["outside", "lobby", "hut"], [3, 3, 3], stayed=True),
        ]
    )
    assert len(pattern_lines(entry)) == 2


# --- The area level beside the fine places (Story 4.32) -----------------------


#: The opening of the guide's area-level note, from the label it explains.
AREA_GUIDE = f'"{ROUTE_PATTERN_AREA_LABEL}:" -rivit'


def area_pattern_lines(entry: Report) -> list[str]:
    return pattern_lines(entry, ROUTE_PATTERN_AREA_LABEL)


#: The opening of the guide's note on the fine ``Reitti:`` lines.
ROUTE_GUIDE = f'"{ROUTE_PATTERN_LABEL}:" pistooli-'


def test_an_area_line_prints_after_the_fine_lines_under_its_own_label() -> None:
    """A case the shipped table produces: Anubis's *pizza* is written on
    BombsiteB's split only, so at the area level it dissolves into *b site*
    and a hold the fine place broke up reads whole. The area line prints
    right after the block's fine lines, labelled, and the guide says how
    the level is read."""
    entry = pattern_block(
        [pattern(["pizza"], [2, 2, 2], stayed=True)],
        area=[pattern(["b site"], [3, 2, 3, 2])],
    )
    text = render(entry)
    rows = text.splitlines()
    fine = rows.index(
        f"- {ROUTE_PATTERN_LABEL}: pizza, 2 pelaajaa {ROUTE_PATTERN_STAYED} "
        f"(3/7 kierroksesta, 3/4 {MATCH_SAMPLE_UNIT})"
    )
    assert rows[fine + 1] == (
        f"- {ROUTE_PATTERN_AREA_LABEL}: b site, {ROUTE_PATTERN_PEAK} 3 pelaajaa "
        f"(4/7 kierroksesta, 4/4 {MATCH_SAMPLE_UNIT})"
    )
    assert text.count(AREA_GUIDE) == 1
    # The note states the table's rule and what holds (review round 2,
    # decisions 18, 21, 25 and 26): a place no other area names is read as
    # the player's area, one another area names keeps it, a coarse area
    # stays fine, the points may differ, what the same-claim rule compares
    # and what it does not, and the field.
    (note,) = [row for row in rows if AREA_GUIDE in row]
    for words in (
        "jonka nimeä mikään muu kartan alue ei käytä, luetaan sen pelin "
        "alueen calloutina, jossa pelaaja oli",
        "myös toinen alue käyttää, pitää nimensä",
        "alueella, jonka oma nimi on karkea, paikat ovat tarkkoja",
        f'Siksi reitin kohdat voivat erota "{ROUTE_PATTERN_LABEL}:"-rivin '
        "kohdista",
        f'Rivi jätetään pois, kun lohkon tulostettu "{ROUTE_PATTERN_LABEL}:"-rivi '
        "sanoo saman: samat paikat, pelaajat, kierrosmäärä, ottelut ja uusin "
        "ottelu; sitä, mitkä kierrokset ne ovat, ei verrata",
        "kentässä area_route_patterns.",
    ):
        assert words in note, words


def test_an_area_line_alone_writes_the_route_guide_too() -> None:
    """An area line is a route row like a fine one -- the stayed word, the
    peak word, the arrow -- so where it is the block's only route row the
    guide's note on route rows is written beside the area level's own."""
    text = render(pattern_block([], area=[pattern(["b site"], [3, 3, 3])]))
    assert text.count(ROUTE_GUIDE) == 1
    assert text.count(AREA_GUIDE) == 1
    assert ROUTE_GUIDE not in render(pattern_block([]))


def test_an_area_line_with_other_matches_or_recency_is_printed() -> None:
    """The claim is compared whole: the same place, players and rounds in
    other matches, or with the newest match in where the fine line's was
    not, says something the fine line does not, and prints."""
    fine = pattern(["b site"], [2, 2, 2], demos=["d0", "d0", "d1"], newest=False)
    other_matches = pattern(["b site"], [2, 2, 2], newest=False)
    other_recency = pattern(
        ["b site"], [2, 2, 2], demos=["d0", "d0", "d1"], newest=True
    )
    for area in (other_matches, other_recency):
        assert len(area_pattern_lines(pattern_block([fine], area=[area]))) == 1
    assert area_pattern_lines(pattern_block([fine], area=[fine])) == []


def test_the_twin_with_a_certain_name_is_printed() -> None:
    """The lead's decision 4: a path naming other places on the same rounds
    and players is another claim and prints -- the case measured on a250400,
    ``b doors -> b site`` beside his ``b slope`` (inferred) ``-> b site``,
    where the area level said the name is certain. Under the table's rule
    of 2026-10-22 that archive pair is gone (another area writes *b slope*
    too, so it keeps its name); the rule it stands for is this."""
    fine = pattern(["b slope", "b site"], [1, 1, 1], stayed=True)
    fine = fine.model_copy(
        update={
            "path": [
                place("b slope", "inferred"),
                place("b site"),
            ]
        }
    )
    area = pattern(["b doors", "b site"], [1, 1, 1], stayed=True)
    assert area_pattern_lines(pattern_block([fine], area=[area])) == [
        f"- {ROUTE_PATTERN_AREA_LABEL}: b doors {ROUTE_ARROW} b site, 1 pelaaja "
        f"{ROUTE_PATTERN_STAYED} (3/7 kierroksesta, 3/4 {MATCH_SAMPLE_UNIT})"
    ]


def test_an_area_line_making_a_fine_lines_claim_is_not_printed() -> None:
    """The lead's rule of 2026-10-15: an area line prints unless a printed
    fine line of its block makes the same claim -- path, players and rounds
    alike, only the label apart. Where it is the only area line, the guide's
    note about the level is not written either."""
    same = pattern(["mid doors"], [2, 2, 2, 2])
    entry = pattern_block([same], area=[same])
    assert area_pattern_lines(entry) == []
    assert AREA_GUIDE not in render(entry)


def test_an_area_line_differing_only_in_its_players_is_printed() -> None:
    """Measured in alueittain-suunnitelma-2026-10-15.md: the area level's
    *mid talo, jopa 3* beside the fine *mid talo, 2* on the same rounds is a
    line the splits broke -- the third player stood in the same game area
    at a spot named otherwise -- so it prints."""
    entry = pattern_block(
        [pattern(["mid talo"], [2, 2, 2, 2])],
        area=[pattern(["mid talo"], [3, 2, 2, 2])],
    )
    assert area_pattern_lines(entry) == [
        f"- {ROUTE_PATTERN_AREA_LABEL}: mid talo, {ROUTE_PATTERN_PEAK} 3 "
        f"pelaajaa (4/7 kierroksesta, 4/4 {MATCH_SAMPLE_UNIT})"
    ]


def test_an_area_line_with_a_fine_lines_words_on_other_rounds_is_printed() -> None:
    """The claim is compared whole and not by its words: an area line naming
    the same place and players as a fine line, over more rounds, says what
    the fine line does not -- the rounds the split names took apart."""
    entry = pattern_block(
        [pattern(["b site"], [2, 2, 2])],
        area=[pattern(["b site"], [2, 2, 2, 2])],
    )
    assert area_pattern_lines(entry) == [
        f"- {ROUTE_PATTERN_AREA_LABEL}: b site, 2 pelaajaa "
        f"(4/7 kierroksesta, 4/4 {MATCH_SAMPLE_UNIT})"
    ]


def test_the_area_level_is_selected_by_the_blocks_own_rules() -> None:
    """The block's threshold and the redundant-prefix rule apply among the
    area level's own patterns, as among the fine ones: two rounds of seven
    do not print, and a moved prefix whose rounds a printed extension holds
    is hidden."""
    entry = pattern_block(
        [],
        area=[
            pattern(["b site"], [2, 2]),
            pattern(["a site"], [3, 3, 3]),
            pattern(["a site", "ct"], [2, 2, 2]),
        ],
    )
    assert area_pattern_lines(entry) == [
        f"- {ROUTE_PATTERN_AREA_LABEL}: a site {ROUTE_ARROW} ct, 2 pelaajaa "
        f"(3/7 kierroksesta, 3/4 {MATCH_SAMPLE_UNIT})"
    ]


def test_a_mark_on_an_area_line_is_explained() -> None:
    """A printed area line's marks reach the guide as a fine line's do: a
    coarse place there writes the coarse note, an alternation the return
    note, and a block whose area line carries neither writes neither."""
    coarse_note = f"({ROUTE_COARSE_MARK.strip(' ()')}) paikan perässä"
    return_note = f"A {ROUTE_RETURN} B reitillä"
    back = RoutePattern(
        path=[
            RoutePlace(
                area="b site", flag=None, alternates_with="banana",
                alternates_flag=None,
            )
        ],
        stayed=True,
        rounds=[
            RoutePatternRound(map_demo_id=f"d{n}", round_no=n + 1, players=1)
            for n in range(3)
        ],
        newest=None,
    )
    shown = render(
        pattern_block([], area=[pattern(["outside"], [2, 2, 2], flag="coarse"), back])
    )
    assert coarse_note in shown
    assert return_note in shown
    plain = render(pattern_block([], area=[pattern(["b site"], [2, 2, 2])]))
    assert coarse_note not in plain
    assert return_note not in plain


def test_a_prefix_as_frequent_as_its_extension_is_not_printed() -> None:
    """The spec's matrix: both 3/7 -- only the extension, which says it."""
    entry = pattern_block(
        [
            pattern(["outside", "lobby"], [4, 4, 4]),
            pattern(["outside", "lobby", "hut"], [3, 3, 3]),
        ]
    )
    (only,) = pattern_lines(entry)
    assert "hut" in only


def test_a_prefix_is_hidden_by_round_sets_and_not_by_counts() -> None:
    """Story 4.23 decision 5: one of the prefix's rounds is not among the
    extension's -- the one-place division rule can drop a whole-side round
    from a prefix and not from its extension -- so the prefix says something
    the extension does not, and both print: at the same count, and with the
    extension outnumbering it, which the count rule hid."""
    prefix = pattern(["outside", "lobby"], [4, 4, 4], demos=["d0", "d1", "d3"])
    for demos in (["d0", "d1", "d2"], ["d0", "d1", "d2", "d2"]):
        extension = pattern(
            ["outside", "lobby", "hut"], [3] * len(demos), demos=demos
        )
        assert len(pattern_lines(pattern_block([prefix, extension]))) == 2, demos


def test_a_round_is_its_demo_and_its_number() -> None:
    """The round set's key is (demo, round number): two rounds of one demo
    are two rounds. The prefix's round 2 of d0 is not among the extension's
    rounds, though d0 is, so a key of the demo alone would hide the prefix;
    a key of the number alone is ruled out by the test above."""

    def taken(areas: list[str], rounds: list[tuple[str, int]]) -> RoutePattern:
        return pattern(areas, [3] * len(rounds)).model_copy(
            update={
                "rounds": [
                    RoutePatternRound(map_demo_id=demo, round_no=number, players=3)
                    for demo, number in rounds
                ]
            }
        )

    prefix = taken(["outside", "lobby"], [("d0", 1), ("d0", 2), ("d1", 3)])
    extension = taken(["outside", "lobby", "hut"], [("d0", 1), ("d0", 4), ("d1", 3)])
    assert len(pattern_lines(pattern_block([prefix, extension]))) == 2
    same = taken(["outside", "lobby", "hut"], [("d0", 1), ("d0", 2), ("d1", 3)])
    (only,) = pattern_lines(pattern_block([prefix, same]))
    assert "hut" in only


def test_a_stayed_extension_does_not_hide_the_group_that_moved() -> None:
    """The second DECIDED rule 5, from the review's measurement: two players
    last seen alive at the end of a path are a part of the group, and must
    not stand in for the five who took its prefix."""
    entry = pattern_block(
        [
            pattern(["outside", "lobby"], [5, 5, 5]),
            pattern(["outside", "lobby", "hut"], [2, 2, 2], stayed=True),
        ]
    )
    texts = pattern_lines(entry)
    assert len(texts) == 2
    assert any("lobby, 5 pelaajaa (" in text for text in texts), texts


def test_a_prefix_is_compared_with_every_printed_extension() -> None:
    """``A`` 4, ``A -> B`` 4, ``A -> B -> C`` 3: ``A`` outnumbers the longest
    extension and still says nothing ``A -> B`` does not."""
    entry = pattern_block(
        [
            pattern(["outside"], [4, 4, 4, 4]),
            pattern(["outside", "lobby"], [4, 4, 4, 4]),
            pattern(["outside", "lobby", "hut"], [3, 3, 3], stayed=True),
        ]
    )
    texts = pattern_lines(entry)
    assert len(texts) == 2
    assert not any(f"outside, " in text for text in texts), texts


def test_a_stayed_path_is_never_suppressed_by_an_extension() -> None:
    """Those who went further are other players: the one last seen at lobby
    prints though the group's path through lobby to hut recurs as often."""
    entry = pattern_block(
        [
            pattern(["outside", "lobby"], [1, 1, 1], stayed=True),
            pattern(["outside", "lobby", "hut"], [3, 3, 3]),
        ]
    )
    texts = pattern_lines(entry)
    assert len(texts) == 2
    assert any(f"1 pelaaja {ROUTE_PATTERN_STAYED} (" in text for text in texts)


def test_a_varying_count_is_a_peak_and_a_constant_one_is_stated() -> None:
    """Story 4.12's word: ``jopa`` when the group's size varied, the number
    alone when it did not, and one player in the singular."""
    entry = pattern_block(
        [
            pattern(["outside", "lobby"], [2, 4, 3]),
            pattern(["hell"], [2, 2, 2], stayed=True),
            pattern(["outside", "t roof"], [1, 1, 1], stayed=True),
        ]
    )
    texts = pattern_lines(entry)
    assert f"lobby, {ROUTE_PATTERN_PEAK} 4 pelaajaa (" in texts[0]
    assert f"hell, 2 pelaajaa {ROUTE_PATTERN_STAYED} (" in texts[1]
    assert f"t roof, 1 pelaaja {ROUTE_PATTERN_STAYED} (" in texts[2]


def test_one_match_block_prints_no_match_fraction_and_one_match_map_no_mark() -> None:
    """The rules every other row obeys: a block of one match has every
    fraction ``1/1`` and a map of one match has nothing to mark."""
    entry = pattern_block(
        [pattern(["hell"], [2, 2], stayed=True, demos=["d0", "d0"], newest=True)],
        rounds=2,
        matches=1,
    )
    (only,) = pattern_lines(entry)
    assert only.endswith("(2/2 kierroksesta)"), only


def test_the_patterns_open_the_block_before_its_sample_point_rows() -> None:
    """Decision 7: the routes at the top of the block -- the first row under
    its heading -- and the sample-point rows under them as they were."""
    entry = pattern_block(
        [pattern(["hell"], [2, 2, 2], stayed=True)],
    )
    entry.maps[0].sides[0].round_types[0].positions.append(
        Position(
            sample_kind="time",
            seconds=15.0,
            m=7,
            matches_m=4,
            rounds_missing=0,
            areas=[
                AreaDistribution(
                    area="Lobby",
                    m=7,
                    matches_m=4,
                    players_dist=[
                        PlayersCount(players=0, n=4, matches=3, newest=None),
                        PlayersCount(players=3, n=3, matches=3, newest=None),
                    ],
                )
            ],
        )
    )
    lines = render(entry).splitlines()
    first = next(
        i for i, l in enumerate(lines) if l.startswith(f"- {ROUTE_PATTERN_LABEL}:")
    )
    sample_row = next(i for i, l in enumerate(lines) if l.startswith("- 15 s:"))
    assert first < sample_row
    assert lines[first - 1].startswith("**T-puoli**"), lines[first - 1]


def test_a_pistol_route_on_two_maps_prints_before_the_rounds() -> None:
    """Story 4.19. The pistol is protected, so its block filters nothing and
    the model's floor of two rounds is its threshold (decision 2): a path of
    two rounds prints in a four-round pistol block, where the same path in a
    four-round force block stays under that block's own threshold. One
    pistol per map makes the two fractions one, so the match count is not
    printed again (decision 4), and the line opens the block, before the
    per-round routes (decision 3)."""
    patterns = [pattern(["outside", "lobby"], [3, 3], newest=True)]
    assert pattern_lines(pattern_block(patterns, rounds=4, name="force")) == []
    pistol = pattern_block(patterns, rounds=4, name=ROUTE_ROUND_TYPE)
    assert pattern_lines(pistol) == [
        f"- {ROUTE_PATTERN_LABEL}: outside {ROUTE_ARROW} lobby, 3 pelaajaa "
        f"(2/4 kierroksesta, {RECENCY_NEWEST_INCLUDED})"
    ]
    lines = render(pistol).splitlines()
    first = lines.index(pattern_lines(pistol)[0])
    assert lines[first - 1].startswith("**T-puoli**"), lines[first - 1]
    assert lines[first + 1].startswith("- **"), lines[first + 1]
    # Decision 6: the guide's paragraph names the pistol block it now covers.
    (guide,) = [l for l in lines if l.startswith(f'- "{ROUTE_PATTERN_LABEL}:"')]
    assert "pistooli" in guide.split("lohkon alussa")[0], guide
    # Item 8 of the review: the paragraph no longer reads a pistol block's
    # rows "as in the pistol block", and it says a lone player's path in a
    # tree is not counted by an unmarked row.
    assert "kuten pistoolilohkossa" not in guide, guide
    assert "kaksi pelaajaa kulki reitin yhdessä" in guide, guide


def test_a_default_route_prints_at_the_blocks_own_threshold() -> None:
    """Story 4.22. The default is a filtered type, so its block's own
    threshold decides, as on a force block (decision 2): two rounds of four
    do not print and three of seven do. The line opens the block (decision
    3). That no per-round tree follows is the model's to guard -- it
    refuses routes on every type but the pistol
    (``test_report_model.test_only_the_pistol_type_may_carry_routes``)."""
    two = [pattern(["outside", "lobby"], [3, 3], newest=True)]
    assert pattern_lines(pattern_block(two, rounds=4, name="full")) == []
    three = [pattern(["outside", "lobby"], [3, 3, 3], newest=True)]
    default = pattern_block(three, rounds=7, name="full")
    assert pattern_lines(default) == pattern_lines(
        pattern_block(three, rounds=7, name="force")
    )
    assert pattern_lines(default) == [
        f"- {ROUTE_PATTERN_LABEL}: outside {ROUTE_ARROW} lobby, 3 pelaajaa "
        f"(3/7 kierroksesta, 3/4 {MATCH_SAMPLE_UNIT}, {RECENCY_NEWEST_INCLUDED})"
    ]
    lines = render(default).splitlines()
    first = lines.index(pattern_lines(default)[0])
    assert lines[first - 1].startswith("**T-puoli**"), lines[first - 1]


def test_a_default_route_says_whether_the_newest_match_took_it() -> None:
    """Story 4.22, the recency half of his two numbers on a default block:
    the model's ``newest`` prints as the mark, either way."""
    for newest, mark in (
        (True, RECENCY_NEWEST_INCLUDED),
        (False, RECENCY_NEWEST_ABSENT),
    ):
        entry = pattern_block(
            [pattern(["outside", "lobby"], [3, 3, 3], newest=newest)],
            name="full",
        )
        (only,) = pattern_lines(entry)
        assert only.endswith(f", {mark})"), only


def test_the_guide_names_every_pattern_type_and_where_sampling_ends() -> None:
    """Story 4.22, decision 6 and the review: the paragraph's list of blocks
    is exactly the five pattern types, so none can drop out and the list
    cannot be padded; it reads true of a block with no trees; and it says
    that the sampling ends at the report's last sample point, so a stayed
    mark on a long round is that point and not the round's end."""
    entry = pattern_block(
        [pattern(["outside", "lobby"], [3, 3, 3], newest=True)], name="full"
    )
    entry.maps[0].sides[0].round_types[0].positions.append(
        Position(
            sample_kind="time",
            seconds=45.0,
            m=7,
            matches_m=4,
            rounds_missing=0,
            areas=[
                AreaDistribution(
                    area="Lobby",
                    m=7,
                    matches_m=4,
                    players_dist=[
                        PlayersCount(players=3, n=7, matches=4, newest=None),
                    ],
                )
            ],
        )
    )
    # An earlier point too, so the sentence has to name the last one.
    positions = entry.maps[0].sides[0].round_types[0].positions
    positions.insert(0, positions[0].model_copy(update={"seconds": 15.0}))
    lines = render(entry).splitlines()
    (guide,) = [l for l in lines if l.startswith(f'- "{ROUTE_PATTERN_LABEL}:"')]
    assert guide.startswith(
        f'- "{ROUTE_PATTERN_LABEL}:" pistooli-, eco-, force-, puoliosto- ja '
        "default-lohkon alussa on reitti, "
    ), guide
    assert "reittipuussa" not in guide and "reittipuissa" not in guide, guide
    assert "kierros, jolla sen kulki vain yksi pelaaja" in guide, guide
    assert (
        "Näytepisteet loppuvat kohtaan 45 s, joten pitkällä kierroksella "
        f'"{ROUTE_PATTERN_STAYED}" tarkoittaa yleensä'
    ) in guide, guide


def test_the_guide_explains_the_patterns_only_when_one_printed() -> None:
    """The paragraph for a row the report shows, and not otherwise."""
    marker = f'"{ROUTE_PATTERN_LABEL}:"'
    shown = pattern_block([pattern(["hell"], [2, 2, 2], stayed=True)])
    hidden = pattern_block([pattern(["hell"], [2, 2], stayed=True)])
    assert marker in render(shown)
    assert marker not in render(hidden)


def test_a_pattern_names_its_places_as_the_pistol_route_does() -> None:
    """One spelling for both: the marks and the alternation are the pistol's
    (``_route_place_label``), and a pattern of a map with no table names the
    map in the guide."""
    coarse = pattern_block(
        [pattern(["outside", "lobby"], [2, 2, 2], stayed=True, flag="coarse")]
    )
    (only,) = pattern_lines(coarse)
    assert "outside (karkea) -> lobby (karkea)" in only
    untranslated = pattern_block(
        [pattern(["Outside"], [2, 2, 2], stayed=True, flag="no_table")]
    )
    assert "Näillä kartoilla ei ole callout-taulua" in render(untranslated)
    returning = pattern_block(
        [
            RoutePattern(
                path=[
                    RoutePlace(
                        area="b site",
                        flag=None,
                        alternates_with="b doors",
                        alternates_flag=None,
                    )
                ],
                stayed=True,
                rounds=[
                    RoutePatternRound(map_demo_id=f"d{n}", round_no=1, players=2)
                    for n in range(3)
                ],
                newest=None,
            )
        ]
    )
    (only,) = pattern_lines(returning)
    assert f"b site {ROUTE_RETURN} b doors, 2 pelaajaa" in only


def test_a_pattern_that_did_not_print_does_not_name_its_map_in_the_guide() -> None:
    """The no-table sentence follows a printed row, not the model."""
    below = pattern_block([pattern(["Outside"], [2, 2], stayed=True, flag="no_table")])
    assert "ei ole callout-taulua" not in render(below)


def test_a_prefix_differing_in_a_flag_or_an_alternation_is_not_extended() -> None:
    """The prefix rule compares whole places: ``outside -> lobby`` is not a
    prefix of ``outside (karkea) -> lobby -> hut``, nor of ``outside ⇄ main
    -> lobby -> hut``, so it prints beside either at an equal count."""
    flagged = pattern_block(
        [
            pattern(["outside", "lobby"], [3, 3, 3]),
            RoutePattern(
                path=[place("outside", "coarse"), place("lobby"), place("hut")],
                stayed=False,
                rounds=[
                    RoutePatternRound(map_demo_id=f"d{n}", round_no=1, players=3)
                    for n in range(3)
                ],
                newest=None,
            ),
        ]
    )
    assert len(pattern_lines(flagged)) == 2
    alternating = pattern_block(
        [
            pattern(["outside", "lobby"], [3, 3, 3]),
            RoutePattern(
                path=[
                    RoutePlace(area="outside", flag=None, alternates_with="main"),
                    place("lobby"),
                    place("hut"),
                ],
                stayed=False,
                rounds=[
                    RoutePatternRound(map_demo_id=f"d{n}", round_no=1, players=3)
                    for n in range(3)
                ],
                newest=None,
            ),
        ]
    )
    assert len(pattern_lines(alternating)) == 2


def test_the_no_table_note_reads_the_printed_patterns_only() -> None:
    """A map is named for its missing table only when a **printed** row is
    in the game's words: an unprinted pattern flagged ``no_table`` beside a
    printed certain one names nothing."""
    entry = pattern_block(
        [
            pattern(["hell"], [2, 2, 2], stayed=True),
            pattern(["Outside"], [2, 2], stayed=True, flag="no_table"),
        ]
    )
    assert len(pattern_lines(entry)) == 1
    assert "ei ole callout-taulua" not in render(entry)


# --- The whole report in his callouts (Story 4.15) -----------------------------


#: A Nuke-shaped set of places, invented for these tests: every mark a place
#: can carry, and one callout (*radio*) fed by two game areas.
NUKE_PLACES = [
    PlaceName(area="Control", callout="radio", flag=None, parts=[]),
    PlaceName(area="Crane", callout="Crane", flag="no_callout", parts=[]),
    PlaceName(area="Hut", callout="hut", flag="inferred", parts=[]),
    PlaceName(area="Lobby", callout="lobby", flag=None, parts=[]),
    PlaceName(area="Outside", callout="outside", flag="coarse", parts=[]),
    PlaceName(area="Trophy", callout="radio", flag=None, parts=[]),
]


def callout_report(
    round_type_: RoundTypeReport,
    *,
    anomalies: list[Anomaly] | None = None,
    places: list[PlaceName] | None = None,
) -> Report:
    """One ``de_nuke`` block named through :data:`NUKE_PLACES`."""
    return report(
        [
            map_report(
                "de_nuke",
                [side("CT", [round_type_])],
                places=NUKE_PLACES if places is None else places,
            )
        ],
        anomalies=anomalies,
    )


def guide_of(text: str) -> str:
    return text.split("## Lukuohje")[1]


def test_a_statistic_carries_its_places_mark_and_the_guide_explains_it() -> None:
    """Every statistic row marks its place as the route does, from the
    map's places: coarse, inferred and the game's own name -- and each mark's
    paragraph is in the guide, with the vocabulary said once."""
    entry = round_type(
        "pistol",
        1,
        positions=[
            position(
                15.0,
                [
                    area("Crane", 1, {1: 1}),
                    area("hut", 1, {1: 1}),
                    area("outside", 1, {2: 1}),
                ],
                1,
            )
        ],
    )
    text = render(callout_report(entry))
    line = next(row for row in text.splitlines() if row.startswith("- 15 s:"))
    assert "outside (karkea) 2" in line
    assert "hut (päätelty) 1" in line
    assert "Crane (pelin nimi) 1" in line
    guide = guide_of(text)
    assert "(karkea) paikan perässä" in guide
    assert "(päätelty) paikan perässä" in guide
    assert "(pelin nimi) paikan perässä" in guide
    assert guide.count("Raportti nimeää paikat calloutteina") == 1


def test_first_contact_and_deaths_mark_their_places() -> None:
    """The first-contact presence row, the first death and the kills read
    the same marks -- each builder names its place through the map."""
    entry = round_type(
        "pistol",
        2,
        first_contact=[
            FirstContactArea(
                area="hut", n=1, m=2, matches=1, matches_m=1, newest=None
            )
        ],
        death_report=deaths(first={"outside": 1}, rounds_missing=1,
                            kills={"hut": 1}),
    )
    text = render(callout_report(entry))
    assert "ensikontakti, vain läsnäolo: hut (päätelty) (1/2" in text
    assert "ensimmäinen kuolema: outside (karkea) (1/1" in text
    assert "tapot alueittain: hut (päätelty) (1/1" in text


def test_an_estimated_target_carries_both_words_in_one_bracket() -> None:
    """``outside (karkea, arvio)``: the callout's mark and the estimate's
    word are one bracket, as the route's two marks are, so the reader meets
    the guide's words and not a bracket after a bracket."""
    entry = round_type(
        "pistol", 1, utility=[use("smoke", "outside", "outside", n=1, m=1)]
    )
    text = render(callout_report(entry))
    assert "savu: outside (karkea) -> outside (karkea, arvio) 0-5 s" in text
    assert "(karkea) (arvio)" not in text
    guide = guide_of(text)
    assert "(arvio) räjähdysalueen perässä" in guide
    assert "(karkea) paikan perässä" in guide
    # The guide explains the shared bracket the row prints, not only a
    # bare "(arvio)" the reader never meets on it.
    estimate = next(note for note in guide.split("\n- ") if "räjähdysalueen" in note)
    assert "samoissa sulkeissa" in estimate
    assert '"(karkea, arvio)"' in estimate


def test_a_rule_row_names_the_callout_and_the_game_area_where_it_merges() -> None:
    """The spec's third decision: a stack on ``Control`` and ``Trophy`` is
    two game areas of one *radio*, and each is named with its part. An area
    whose callout no other area feeds takes no bracket."""
    crowd = stack_anomaly(
        map_name="de_nuke",
        area="Control",
        site="A",
        rounds=[
            anomaly_round(
                round_no=13,
                seconds=[15.0],
                players=4,
                alive=5,
                areas=["Control", "Trophy"],
            )
        ],
    )
    lone = stack_anomaly(
        map_name="de_nuke",
        area="Lobby",
        site="A",
        rounds=[
            anomaly_round(
                round_no=14,
                seconds=[15.0],
                players=4,
                alive=5,
                areas=["Lobby"],
            )
        ],
    )
    text = render(
        callout_report(round_type("eco", 3), anomalies=[crowd, lone])
    )
    chapter = text.split("## Poikkeamat")[1].split("\n## ")[0]
    assert "): radio (Control) (" in chapter
    assert "alueilla radio (Control) ja radio (Trophy)" in chapter
    assert "): lobby (" in chapter
    assert "lobby (Lobby)" not in chapter


def test_a_crunchs_directions_and_a_habits_place_are_named_as_callouts() -> None:
    """The two other rule rows: a crunch's directions and a CT advance's
    habit row, which reads ``alueelle radio (Control)``."""
    crunch = crunch_anomaly(
        map_name="de_nuke",
        area="Hut",
        rounds=[anomaly_round(sources=["Lobby", "Trophy"])],
    )
    advance = anomaly(rule="ct_advance", map_name="de_nuke", area="Control")
    text = render(
        callout_report(round_type("eco", 3), anomalies=[crunch, advance]),
        ReportSettings(anomaly_min_matches=0),
    )
    assert "hut (päätelty) (" in text
    assert "suunnista lobby ja radio (Trophy)" in text
    assert "puskee alueelle radio (Control) säästökierroksilla" in text
    assert "(päätelty) paikan perässä" in guide_of(text)


def test_a_dropped_kill_or_target_does_not_explain_its_mark() -> None:
    """Pruning's rule for every presentation flag: a mark on a claim rule 4
    or 5 dropped would explain a place the reader never sees. Without the
    caps the same claims print and the paragraph returns, so the absence is
    the pruning's."""
    # Four rounds, so the block's repetition threshold (3) passes every
    # claim below and only the caps can drop the least common, hut -- as a
    # kill area, as a target and as a throw area (``hut -> silo``, whose
    # target is unmarked, so only the throw can raise the mark).
    entry = round_type(
        "full",
        4,
        utility=[
            use("smoke", "lobby", "lobby", n=4, m=4, source="observed"),
            use("smoke", "lobby", "radio", n=4, m=4, source="observed"),
            use("smoke", "radio", "hut", n=3, m=4, source="observed"),
            use("smoke", "hut", "silo", n=3, m=4, source="observed"),
        ],
        death_report=deaths(
            first={}, rounds_missing=4,
            kills={"lobby": 5, "radio": 5, "outside": 4, "hut": 3},
        ),
        small_sample=False,
    )
    places = [*NUKE_PLACES, PlaceName(area="Silo", callout="silo", flag=None, parts=[])]
    capped = render(
        callout_report(entry, places=places),
        ReportSettings(max_kill_areas=3, max_utility_targets=2),
    )
    assert "hut (päätelty)" not in capped
    assert "(päätelty) paikan perässä" not in guide_of(capped)
    open_ = render(
        callout_report(entry, places=places),
        ReportSettings(max_kill_areas=0, max_utility_targets=0),
    )
    assert "hut (päätelty)" in open_
    assert "(päätelty) paikan perässä" in guide_of(open_)


def test_a_map_with_no_table_prints_game_names_and_is_named_once() -> None:
    """``no_table`` places print unmarked, the guide names the map in its
    no-table sentence, and the vocabulary paragraph -- which would claim
    callouts -- is left out of a report that names none."""
    entry = round_type(
        "pistol",
        1,
        positions=[position(15.0, [area("Outside", 1, {2: 1})], 1)],
    )
    text = render(
        callout_report(entry, places=named("Outside", flag="no_table"))
    )
    assert "Outside 2 (1/1" in text
    guide = guide_of(text)
    assert "Näillä kartoilla ei ole callout-taulua" in guide
    assert "`de_nuke`" in guide.split("ei ole callout-taulua")[1]
    assert "Raportti nimeää paikat calloutteina" not in guide


def test_a_rule_area_no_place_names_prints_as_it_is() -> None:
    """The one fallback of ``_Places.ruled``: reachable only by a view built
    of parts, since the model refuses such a row on a report's map."""
    assert view_module._Places.of(None).ruled("Hut", view_module._Flags()) == "Hut"


def test_a_marked_merged_callout_carries_its_game_area_in_the_marks_bracket() -> None:
    """The inferred mark and the game's name share one bracket, not two
    brackets in a row: the one-bracket rule the route's marks keep."""
    places = [
        PlaceName(area="Bridge", callout="t talo", flag="inferred", parts=[]),
        PlaceName(area="Upstairs", callout="t talo", flag="inferred", parts=[]),
    ]
    crowd = stack_anomaly(
        map_name="de_inferno",
        area="Bridge",
        site="B",
        rounds=[
            anomaly_round(
                round_no=4, seconds=[15.0], players=4, alive=5, areas=["Bridge"]
            )
        ],
    )
    text = render(
        report(
            [
                map_report(
                    "de_inferno",
                    [side("CT", [round_type("eco", 3)])],
                    places=places,
                )
            ],
            anomalies=[crowd],
        )
    )
    assert "): t talo (päätelty, Bridge) (" in text
    assert "(päätelty) (Bridge)" not in text


def test_the_vocabulary_names_every_rule_and_no_place() -> None:
    """The rule list is the rules' own names, not a hand copy, and the stack
    paragraph's examples name no place -- a name there would be a copy of the
    table or the game and untrue on a map the other one describes."""
    entry = round_type(
        "pistol", 1, positions=[position(15.0, [area("hut", 1, {1: 1})], 1)]
    )
    guide = guide_of(render(callout_report(entry, anomalies=[stack_anomaly(
        map_name="de_nuke", area="Lobby", site="A",
        rounds=[anomaly_round(round_no=14, seconds=[15.0], players=4, alive=5,
                              areas=["Lobby"])],
    )])))
    vocabulary = next(
        note for note in guide.split("\n- ") if "nimeää paikat calloutteina" in note
    )
    for rule in ANOMALY_RULES:
        assert ANOMALY_RULE_FI[rule] in vocabulary, rule
    stack = next(note for note in guide.split("\n- ") if note.startswith("**Stack**"))
    for name in ("Middle", "middle", "Alley", "alley", "BombsiteB", "b site"):
        assert name not in stack, name


def test_a_kill_rows_mark_alone_is_explained() -> None:
    """The kill row's marks reach the guide through its own bookkeeping
    (``_death_lines``): with the only marked place in the kill row, the
    mark's paragraph is there."""
    entry = round_type(
        "pistol",
        1,
        death_report=deaths(first={}, rounds_missing=1, kills={"hut": 1}),
    )
    text = render(callout_report(entry))
    assert "tapot alueittain: hut (päätelty)" in text
    assert "(päätelty) paikan perässä" in guide_of(text)


def test_a_hidden_sample_point_does_not_explain_its_mark() -> None:
    """A sample point rule 3 hides is built into a throwaway bookkeeping, so
    the only coarse place being on it explains nothing; shown, it does."""
    entry = round_type(
        "pistol",
        1,
        positions=[
            position(15.0, [area("hut", 1, {1: 1})], 1),
            position(45.0, [area("outside", 1, {1: 1})], 1),
        ],
    )
    hidden = render(callout_report(entry), ReportSettings(skip_sample_seconds=[45.0]))
    assert "outside (karkea)" not in hidden
    assert "(karkea) paikan perässä" not in guide_of(hidden)
    shown = render(callout_report(entry), ReportSettings(skip_sample_seconds=[]))
    assert "(karkea) paikan perässä" in guide_of(shown)


def test_absorb_carries_a_mark_only_from_a_row_that_stayed() -> None:
    """``_Flags.absorb``'s rule for the callout marks, measured directly:
    no row that names a place reaches ``keep=False`` with a mark today (a
    position line that names one always prints), so the rule is pinned on
    the bookkeeping itself."""
    for name in ("route_coarse", "route_inferred", "route_no_callout",
                 "callouts_named"):
        dropped = view_module._Flags()
        dropped.absorb(view_module._Flags(**{name: True}), keep=False)
        assert getattr(dropped, name) is False, name
        kept = view_module._Flags()
        kept.absorb(view_module._Flags(**{name: True}), keep=True)
        assert getattr(kept, name) is True, name
    dropped = view_module._Flags()
    dropped.absorb(view_module._Flags(route_no_table=["de_nuke"]), keep=False)
    assert dropped.route_no_table == []


def test_a_no_table_map_named_only_by_a_rule_row_is_named_in_the_guide() -> None:
    """A map whose only printed place is on an anomaly row still gets the
    no-table sentence: ``_Places.ruled`` notes the map as ``counted`` does."""
    crowd = stack_anomaly(
        map_name="de_nuke",
        area="Lobby",
        site="A",
        rounds=[
            anomaly_round(
                round_no=14, seconds=[15.0], players=4, alive=5, areas=["Lobby"]
            )
        ],
    )
    text = render(
        callout_report(
            round_type("eco", 3),
            anomalies=[crowd],
            places=named("Lobby", flag="no_table"),
        )
    )
    assert "): Lobby (" in text
    guide = guide_of(text)
    assert "Näillä kartoilla ei ole callout-taulua" in guide
    assert "`de_nuke`" in guide.split("ei ole callout-taulua")[1]


def test_a_statistic_under_an_inferred_part_of_a_split_area_is_marked() -> None:
    """Story 4.17: a statistic counted under a part of a split area finds
    its mark on the part (``MapReport.places[].parts``), so a part that is
    only inferred prints the inferred mark and the guide explains it -- and
    a certain part beside it prints bare."""
    entry = round_type(
        "pistol",
        1,
        positions=[
            position(
                15.0,
                [area("kontakti", 1, {1: 1}), area("t red", 1, {2: 1})],
                1,
            )
        ],
    )
    places = [
        place
        for place in NUKE_PLACES
        if place.area != "Outside"
    ] + [
        PlaceName(
            area="Outside",
            callout="outside",
            flag="coarse",
            parts=[
                PlacePart(callout="kontakti", flag="inferred"),
                PlacePart(callout="t red", flag=None),
            ],
        )
    ]
    text = render(callout_report(entry, places=places))
    line = next(row for row in text.splitlines() if row.startswith("- 15 s:"))
    assert "kontakti (päätelty) 1" in line
    assert "t red 2" in line
    assert "(päätelty) paikan perässä" in guide_of(text)
