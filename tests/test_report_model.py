"""``domain.report`` -- the report model's tests.

The model is the shared contract of the ``aggregate`` stage and the ``render``
stage, so its checks are part of the contract and not decoration: it must not
be possible to build an invalid report even in memory. These tests need no
tables, no archive and no demos.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

# Private, but imported on purpose: the version arithmetic below has to be
# the **same** parse the gate in ``stages/render.py`` uses, or the two could
# disagree about what "one version behind" means.
from pappascout.stages.render import _version_numbers, read_report

from pappascout.domain.report import (
    MAP_NAME_SOURCES,
    Anomaly,
    PlaceName,
    PlacePart,
    MapNameSource,
    AnomalyPoint,
    AnomalyRound,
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
    REPORT_SCHEMA_CHANGE,
    REPORT_SCHEMA_VERSION,
    Report,
    RosterEntry,
    RosterSample,
    ROUTE_ROUND_TYPE,
    RoundRecord,
    RoundRoute,
    RoundTypeReport,
    ROUTE_PATTERN_ROUND_TYPES,
    RoutePattern,
    RoutePatternRound,
    RoutePlace,
    RouteStep,
    SLUG_FALLBACK,
    Sample,
    SampleBucket,
    SideReport,
    TeamReport,
    UtilityCounts,
    UtilityUse,
)
from pappascout.constants import ROSTER_BUCKETS, SAVING_ROUND_TYPES, SITE_AREAS
from pappascout.errors import AggregateError, PappascoutError


def named(*areas: str) -> list[PlaceName]:
    """Each game area as a certain callout of its own name -- the fixture's
    stand-in for a table that names every place as the game does, so the
    tests below measure what they are about and not the place names."""
    return [
        PlaceName(area=area, callout=area, flag=None, parts=[])
        for area in sorted(set(areas))
    ]


def anomaly_areas(anomalies: list[Anomaly]) -> list[str]:
    """Every game area the anomalies name: the places their map must hold
    (:meth:`Report._check_anomalies`)."""
    return [
        area
        for anomaly in anomalies
        for area in [anomaly.area]
        + [
            name
            for entry in anomaly.rounds
            for point in entry.points
            for name in (*point.areas, *point.sources)
        ]
    ]


def hand_imported(*ids: str) -> list[PlayedMap]:
    """A map's demo list as a **hand-imported** archive gives it.

    The default for every fixture that is not about the date or the opponent,
    and it is the archive's own common case rather than a null object:
    measured 2026-09-24, two of the three teams in the developer's archive
    are entirely hand-imported demos and no row of theirs is in the match
    index. A fixture that wants a date or a name builds its rows itself,
    because either is a claim.
    """
    return [
        PlayedMap(map_demo_id=demo, indexed=False, played_on=None, opponent=None)
        for demo in ids
    ]


def _pistol_routes(
    rounds: int, demo: str = "Nuke_vs_a"
) -> list[RoundRoute]:
    """One routeless route per round, for the fixtures that are about
    something else.

    The model holds a pistol block's route list to being exactly as long as
    its sample, so every pistol fixture in this file has to carry one -- and
    almost none of them is about the route. **Every row is one group
    standing in one place**, the cheapest route that reaches every field of
    :class:`RouteStep`: the schema-version fixture removes
    ``RouteStep.flag`` from a dump (Story 4.13), and a route with no step
    would give it nothing to remove.
    """
    return [
        RoundRoute(
            map_demo_id=demo,
            round_no=number,
            won=False,
            steps=[
                RouteStep(
                    fate="seen", seconds=6.0, area="lobby", flag=None, players=5
                )
            ],
        )
        for number in range(1, rounds + 1)
    ]


def sample(
    league: int = 0,
    other: int = 0,
    unknown: int = 1,
    matches: int | None = None,
) -> Sample:
    """A sample with one demo per bucket that has rounds.

    ``matches`` defaults to the demo count, which is what a sample of
    single-map matches gives -- the shape every test written before Story 4.9
    assumed. A test about the match count itself states its own number.
    """
    buckets = {
        "league": SampleBucket(demos=1 if league else 0, rounds=league),
        "other": SampleBucket(demos=1 if other else 0, rounds=other),
        "unknown": SampleBucket(demos=1 if unknown else 0, rounds=unknown),
    }
    demos = sum(b.demos for b in buckets.values())
    return Sample(
        demos=demos,
        rounds=sum(b.rounds for b in buckets.values()),
        matches=demos if matches is None else matches,
        **buckets,
    )


def roster_sample(
    full: int = 0, partial: int = 0, unknown: int = 1
) -> RosterSample:
    """Roster breakdown with one demo per bucket that has rounds.

    Mirrors :func:`sample` so a fixture can hand ``Report`` two breakdowns
    whose totals agree without restating the arithmetic at every call site.
    """
    buckets = {
        "full": SampleBucket(demos=1 if full else 0, rounds=full),
        "partial": SampleBucket(demos=1 if partial else 0, rounds=partial),
        "unknown": SampleBucket(demos=1 if unknown else 0, rounds=unknown),
    }
    return RosterSample(
        demos=sum(b.demos for b in buckets.values()),
        rounds=sum(b.rounds for b in buckets.values()),
        **buckets,
    )


def team() -> TeamReport:
    return TeamReport(
        key="aaaaaaaaaaaaaaaa",
        slug="aaaaaaaaaaaaaaaa",
        display_name="aaaaaaaaaaaaaaaa",
        lineup_keys=["aaaaaaaaaaaaaaaa"],
        roster=[RosterEntry(player_id=str(n)) for n in range(1, 6)],
        roster_source="lineups",
    )


# --- The team's name and roster -------------------------------------------------


def team_kwargs(**overrides: object) -> dict[str, object]:
    """A valid ``TeamReport`` a test breaks one thing at a time in."""
    values: dict[str, object] = {
        "key": "aaaaaaaaaaaaaaaa",
        "slug": "aaaaaaaaaaaaaaaa",
        "display_name": "aaaaaaaaaaaaaaaa",
        "lineup_keys": ["aaaaaaaaaaaaaaaa"],
        "roster": [],
        "roster_source": "lineups",
    }
    values.update(overrides)
    return values


def test_a_name_without_a_source_cannot_be_a_name() -> None:
    """``team_key`` means there is no name; then the name is the id."""
    with pytest.raises(AggregateError, match="but the source as"):
        TeamReport(
            **team_kwargs(
                display_name="MatureMayhem",
                slug="maturemayhem",
                display_name_source="team_key",
            )
        )


def test_alternatives_cannot_exist_without_an_observed_name() -> None:
    """Alternatives are observations: none without an observed name."""
    with pytest.raises(AggregateError, match="alternative names recorded"):
        TeamReport(
            **team_kwargs(
                display_name_source="team_key",
                display_name_alternatives=["MM Academy"],
            )
        )


def test_an_empty_string_cannot_be_the_observed_name() -> None:
    """An empty string is not a name -- then the source is ``team_key``."""
    with pytest.raises(AggregateError, match="recorded as an empty string"):
        TeamReport(
            **team_kwargs(display_name="   ", display_name_source="clan_name")
        )


def test_a_blank_alternative_is_refused() -> None:
    with pytest.raises(AggregateError, match="empty strings among its"):
        TeamReport(
            **team_kwargs(
                display_name="MatureMayhem",
                slug="maturemayhem",
                display_name_source="clan_name",
                display_name_alternatives=["  "],
            )
        )


def test_a_repeated_alternative_is_refused() -> None:
    """The same name twice is not two observations."""
    with pytest.raises(AggregateError, match="repeated alternative names"):
        TeamReport(
            **team_kwargs(
                display_name="MatureMayhem",
                slug="maturemayhem",
                display_name_source="clan_name",
                display_name_alternatives=["MM Academy", "MM Academy"],
            )
        )


def test_the_shown_name_cannot_be_its_own_alternative() -> None:
    with pytest.raises(AggregateError, match="among its own alternatives"):
        TeamReport(
            **team_kwargs(
                display_name="MatureMayhem",
                slug="maturemayhem",
                display_name_source="clan_name",
                display_name_alternatives=["MatureMayhem"],
            )
        )


def test_the_slug_must_follow_the_shown_name() -> None:
    """The slug ends up in the file name, so it must not disagree with the name."""
    with pytest.raises(AggregateError, match="The team's slug is"):
        TeamReport(
            **team_kwargs(
                display_name="MatureMayhem",
                slug="aaaaaaaaaaaaaaaa",
                display_name_source="clan_name",
            )
        )


def test_a_name_without_ascii_falls_back_to_the_key_not_to_a_shared_constant() -> None:
    """A Cyrillic clan: the fallback is the id, not the shared constant.

    A shared constant would give every such team the same file name, and the
    reports would then collide with each other.
    """
    team = TeamReport(
        **team_kwargs(
            display_name="Кибер",
            slug="aaaaaaaaaaaaaaaa",
            display_name_source="clan_name",
        )
    )
    assert team.slug == "aaaaaaaaaaaaaaaa"
    assert team.slug != SLUG_FALLBACK


def test_an_empty_player_name_becomes_no_name() -> None:
    """An empty name beside the SteamID would read as an empty name."""
    assert RosterEntry(player_id="1", display_name="  ").display_name is None
    assert RosterEntry(player_id="1", display_name="Sassiz").display_name == "Sassiz"


# --- The sample -----------------------------------------------------------------


def test_sample_totals_must_match_the_buckets() -> None:
    """The total is the sum of the buckets, or two figures tell two stories.

    The exception is ``AggregateError`` as in every other sum check: the same
    fault must not produce two different kinds of exception, because the
    caller catches them as one.
    """
    with pytest.raises(AggregateError, match="The sample totals"):
        Sample(
            demos=9,
            rounds=1,
            matches=9,
            league=SampleBucket(demos=0, rounds=0),
            other=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=1, rounds=1),
        )


def test_a_bucket_cannot_hold_rounds_without_a_demo() -> None:
    """Rounds are always some demo's rounds (Story 3.9).

    ``aggregate`` counts both from the same rows and cannot produce this, so a
    bucket like it comes from a ``report.json`` edited by hand. The guard is
    in the model rather than the view, so every reader of the field is covered
    and no view has to decide what the number means.
    """
    with pytest.raises(AggregateError, match="without a single demo"):
        SampleBucket(demos=0, rounds=3)


def test_a_demo_whose_rounds_all_fell_out_is_still_allowed() -> None:
    """The converse is a real state: a pruned branch, or no ``round_type``."""
    assert SampleBucket(demos=1, rounds=0).demos == 1


def test_the_totals_error_names_which_breakdown_failed() -> None:
    """One exception type, two breakdowns -- the name is the only signal."""
    with pytest.raises(AggregateError, match="league breakdown"):
        Sample(
            demos=9,
            rounds=0,
            matches=9,
            league=SampleBucket(demos=0, rounds=0),
            other=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=0, rounds=0),
        )
    with pytest.raises(AggregateError, match="roster breakdown"):
        RosterSample(
            demos=9,
            rounds=0,
            full=SampleBucket(demos=0, rounds=0),
            partial=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=0, rounds=0),
        )


def test_unknown_bucket_exists_alongside_the_other_two() -> None:
    """Three buckets, not two: an empty ``is_league`` is not ``other``."""
    s = sample(unknown=12)
    assert s.unknown.rounds == 12
    assert s.other.rounds == 0
    assert s.league.rounds == 0
    assert s.rounds == 12


# --- Roster breakdown (Story 3.9) -----------------------------------------------


def test_the_roster_breakdown_totals_must_match_its_buckets() -> None:
    """Same rule and same exception type as the league breakdown."""
    with pytest.raises(AggregateError, match="The sample totals"):
        RosterSample(
            demos=9,
            rounds=1,
            full=SampleBucket(demos=0, rounds=0),
            partial=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=1, rounds=1),
        )


def test_the_roster_breakdown_has_three_buckets_too() -> None:
    """``5/5``, ``4/5`` and unknown. Two would force a claim nobody measured."""
    s = roster_sample(unknown=12)
    assert s.unknown.rounds == 12
    assert s.full.rounds == 0
    assert s.partial.rounds == 0
    assert s.rounds == 12


def test_the_roster_nodes_buckets_are_the_bucket_list() -> None:
    """The field names are not a hand-written parallel list.

    ``aggregate`` builds the node with ``**{name: ... for name in
    ROSTER_BUCKETS}``, so a field renamed on one side surfaces as a runtime
    ``AttributeError`` deep in validation rather than as a failing import.
    """
    fields = set(RosterSample.model_fields) - {"demos", "rounds"}
    assert fields == set(ROSTER_BUCKETS)


def _report_with_breakdowns(league: Sample, roster: RosterSample) -> Report:
    """A report whose only map repeats the league breakdown handed in.

    The whole map tree carries ``league`` itself, bucket for bucket, so that
    the per-level sum checks pass and the test measures the cross-breakdown
    check rather than one of those.
    """
    return Report(
        generated_at=datetime(2026, 9, 7, tzinfo=UTC),
        team=team(),
        sample=league,
        roster_sample=roster,
        anomaly_scan=scan(rounds_scanned=league.rounds),
        maps=[
            MapReport(
                map_name="de_nuke",
                places=[],
                map_name_source="map_demo_id",
                played_maps=hand_imported("Nuke_vs_a"),
                sample=league,
                sides=[
                    SideReport(
                        side="T",
                        sample=league,
                        round_types=[
                            RoundTypeReport(
                                round_type="pistol",
                                sample=league,
                                small_sample=False,
                                positions=[],
                                utility=[],
                                utility_counts=[],
                                players_armed=ArmedPlayers(
                                    m=0, rounds_unknown=0, counts=[]
                                ),
                                players_armored=ArmoredPlayers(
                                    m=0, rounds_unknown=0, counts=[]
                                ),
                                first_contact=[],
                                deaths=DeathReport(
                                    m=0, rounds_missing=league.rounds
                                ),
                                record=RoundRecord(
                                    wins=0,
                                    losses=league.rounds,
                                    unknown=0,
                                ),
                                routes=_pistol_routes(league.rounds),
                                route_patterns=[],
                                area_route_patterns=[],
                            )
                        ],
                    )
                ],
            )
        ],
    )


def test_the_two_breakdowns_may_bucket_the_same_demo_differently() -> None:
    """Independent dimensions: a league map can be played with a stand-in."""
    report = _report_with_breakdowns(
        sample(league=3, unknown=0), roster_sample(partial=3, unknown=0)
    )
    assert report.sample.league.rounds == 3
    assert report.roster_sample.partial.rounds == 3


def test_a_report_whose_breakdowns_disagree_on_rounds_is_rejected() -> None:
    """A round in one breakdown and not the other is the fault this catches."""
    with pytest.raises(AggregateError, match="two breakdowns speak of"):
        _report_with_breakdowns(sample(unknown=3), roster_sample(unknown=2))


def test_a_report_whose_breakdowns_disagree_on_demos_is_rejected() -> None:
    """Equal rounds are not enough: a demo can fall out of a bucket alone."""
    roster = RosterSample(
        demos=2,
        rounds=3,
        full=SampleBucket(demos=1, rounds=1),
        partial=SampleBucket(demos=1, rounds=2),
        unknown=SampleBucket(demos=0, rounds=0),
    )
    with pytest.raises(AggregateError, match="two breakdowns speak of"):
        _report_with_breakdowns(sample(unknown=3), roster)


def test_the_roster_breakdown_is_required_not_defaulted() -> None:
    """An old ``report.json`` must fail rather than read as current.

    A default would have had to invent bucket counts, and the only honest
    invention -- everything ``unknown`` -- is indistinguishable from a
    measured all-unknown archive.
    """
    with pytest.raises(ValidationError, match="roster_sample"):
        Report(
            generated_at=datetime(2026, 9, 7, tzinfo=UTC),
            team=team(),
            sample=sample(unknown=1),
            anomaly_scan=scan(),
            maps=[],
        )


# --- Sigma n = m ----------------------------------------------------------------


def test_area_distribution_requires_the_sample_to_add_up() -> None:
    with pytest.raises(AggregateError, match="does not match in area"):
        AreaDistribution(
            area="BombsiteA",
            m=4,
            matches_m=4,
            players_dist=[PlayersCount(players=3, n=1, matches=1, newest=None)],
        )


def test_area_distribution_with_a_zero_bucket_adds_up() -> None:
    """The zero bucket is what makes the sum right."""
    dist = AreaDistribution(
        area="BombsiteB",
        m=4,
        matches_m=4,
        players_dist=[
            PlayersCount(players=0, n=3, matches=3, newest=None),
            PlayersCount(players=2, n=1, matches=1, newest=None),
        ],
    )
    assert sum(p.n for p in dist.players_dist) == dist.m


def test_area_distribution_rejects_the_same_player_count_twice() -> None:
    with pytest.raises(ValidationError, match="same player count twice"):
        AreaDistribution(
            area="Middle",
            m=2,
            matches_m=2,
            players_dist=[
                PlayersCount(players=1, n=1, matches=1, newest=None),
                PlayersCount(players=1, n=1, matches=1, newest=None),
            ],
        )


def test_position_areas_must_share_the_positions_sample() -> None:
    """Two different samples from the same moment would not be comparable."""
    with pytest.raises(AggregateError, match="share the same sample"):
        Position(
            sample_kind="time",
            seconds=15.0,
            m=3,
            matches_m=3,
            rounds_missing=0,
            areas=[
                AreaDistribution(
                    area="Middle",
                    m=2,
                    matches_m=2,
                    players_dist=[
                        PlayersCount(players=0, n=2, matches=2, newest=None)
                    ],
                )
            ],
        )


def test_utility_counts_require_the_sample_to_add_up() -> None:
    with pytest.raises(AggregateError, match="for grenade type"):
        UtilityCounts(
            grenade_type="smoke", m=5, counts=[GrenadeCount(thrown=1, n=2)]
        )


def test_armed_players_require_the_sample_to_add_up() -> None:
    with pytest.raises(AggregateError, match="armed players' distribution"):
        ArmedPlayers(m=3, rounds_unknown=0, counts=[ArmedCount(armed=5, n=1)])


def test_armed_players_refuse_the_same_bar_twice() -> None:
    """B2: three distributions had the duplicate guard, two did not.

    The same rule as :class:`AreaDistribution`'s, :class:`UtilityCounts`'s and
    :class:`DeathReport`'s: one bar per player count. Without it ``Σ n = m``
    passes (3 + 1 = 4), but the report would set the same bar twice with
    different figures -- one observation read as two.
    """
    with pytest.raises(ValidationError, match="same player count twice"):
        ArmedPlayers(
            m=4,
            rounds_unknown=0,
            counts=[ArmedCount(armed=5, n=3), ArmedCount(armed=5, n=1)],
        )


def test_armored_players_refuse_the_same_bar_twice() -> None:
    """B2: the same gap, and it was **duplicated** along with the copying.

    :class:`ArmoredPlayers` was copied from :class:`ArmedPlayers` in Story
    2.8, so the missing guard came along instead of being noticed. Two tests
    and not one for exactly that reason: a shared test would have passed if
    only one of the classes were fixed.
    """
    with pytest.raises(ValidationError, match="same player count twice"):
        ArmoredPlayers(
            m=4,
            rounds_unknown=0,
            counts=[ArmoredCount(armored=0, n=3), ArmoredCount(armored=0, n=1)],
        )


def test_the_player_counter_distributions_still_accept_distinct_bars() -> None:
    """The guard's other direction: different bars are different observations."""
    armed = ArmedPlayers(
        m=4,
        rounds_unknown=0,
        counts=[ArmedCount(armed=0, n=3), ArmedCount(armed=5, n=1)],
    )
    armored = ArmoredPlayers(
        m=4,
        rounds_unknown=0,
        counts=[ArmoredCount(armored=1, n=3), ArmoredCount(armored=5, n=1)],
    )
    assert [c.armed for c in armed.counts] == [0, 5]
    assert [c.armored for c in armored.counts] == [1, 5]


def test_armed_players_keep_unknown_apart_from_zero() -> None:
    """An unreadable inventory is not zero armed."""
    armed = ArmedPlayers(
        m=2, rounds_unknown=3, counts=[ArmedCount(armed=0, n=2)]
    )
    assert armed.m == 2
    assert armed.rounds_unknown == 3


# --- The kind of sample point ---------------------------------------------------


def test_a_position_refuses_the_same_area_twice() -> None:
    """Six distributions out of eight had the duplicate guard.

    A step higher than :class:`AreaDistribution`'s own guard: there the same
    **player count** twice on one area is forbidden, here the same **area**
    twice on one sample point. Without this the row would set
    ``Middle 3 (2/2 kierroksesta), Middle 1 (2/2 kierroksesta)`` -- one
    observation as two, and their sum exceeds the sample.
    """
    with pytest.raises(ValidationError, match="same area twice"):
        Position(
            sample_kind="time",
            seconds=15.0,
            m=2,
            matches_m=2,
            rounds_missing=0,
            areas=[
                AreaDistribution(
                    area="Middle",
                    m=2,
                    matches_m=2,
                    players_dist=[PlayersCount(players=3, n=2, matches=2, newest=None)],
                ),
                AreaDistribution(
                    area="Middle",
                    m=2,
                    matches_m=2,
                    players_dist=[PlayersCount(players=1, n=2, matches=2, newest=None)],
                ),
            ],
        )


def test_a_position_still_accepts_two_different_areas() -> None:
    """The guard's other direction: two areas from one moment is normal."""
    entry = Position(
        sample_kind="time",
        seconds=15.0,
        m=2,
        matches_m=2,
        rounds_missing=0,
        areas=[
            AreaDistribution(
                area="Middle",
                m=2,
                matches_m=2,
                players_dist=[
                    PlayersCount(players=3, n=2, matches=2, newest=None)
                ],
            ),
            AreaDistribution(
                area="Ramp",
                m=2,
                matches_m=2,
                players_dist=[
                    PlayersCount(players=1, n=2, matches=2, newest=None)
                ],
            ),
        ],
    )
    assert [a.area for a in entry.areas] == ["Middle", "Ramp"]


def test_time_sample_must_carry_its_nominal_second() -> None:
    with pytest.raises(ValidationError, match="A time sample point"):
        Position(
            sample_kind="time",
            seconds=None,
            m=0,
            matches_m=0,
            rounds_missing=0,
            areas=[],
        )


def test_first_contact_sample_has_no_nominal_second() -> None:
    """The moment of first contact differs every round; the median gives it."""
    with pytest.raises(ValidationError, match="no nominal second"):
        Position(
            sample_kind="first_contact",
            seconds=12.0,
            m=0,
            matches_m=0,
            rounds_missing=0,
            areas=[],
        )
    position = Position(
        sample_kind="first_contact",
        seconds=None,
        seconds_median=12.5,
        m=0,
        matches_m=0,
        rounds_missing=0,
        areas=[],
    )
    assert position.seconds_median == 12.5


def _round_type_with_positions(positions: list[Position]) -> RoundTypeReport:
    """A round type whose only content is its sample points."""
    return RoundTypeReport(
        round_type="pistol",
        sample=sample(unknown=2),
        small_sample=True,
        positions=positions,
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
        players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
        first_contact=[],
        deaths=DeathReport(m=0, rounds_missing=2),
        record=RoundRecord(wins=0, losses=2, unknown=0),
        routes=_pistol_routes(2),
        route_patterns=[],
        area_route_patterns=[],
    )


def _time_point(seconds: float) -> Position:
    """A time sample point with no areas, for the sample-point guards."""
    return Position(
        sample_kind="time",
        seconds=seconds,
        m=0,
        matches_m=0,
        rounds_missing=0,
        areas=[],
    )


@pytest.mark.parametrize("value", [-5.0, float("nan"), float("inf")])
def test_an_impossible_sample_point_is_refused_in_a_round_type(
    value: float,
) -> None:
    """The round type's sample points meet the anomaly round's conditions.

    ``AnomalyRound`` has held its own sample points to these three
    conditions, and ``RoundTypeReport`` held its to nothing at all: measured
    at ``16d8f69``, every one of these values was accepted. NaN is the worst
    of them, because it passes every comparison as false and the report
    writes it out as ``nan s kohdalla``.
    """
    with pytest.raises(ValidationError, match="sample point"):
        _round_type_with_positions([_time_point(value)])


def test_the_same_sample_point_twice_is_refused_in_a_round_type() -> None:
    """Two rows from one moment would be one observation shown as two.

    The distributions are per sample point, so ``6 s`` twice puts the same
    moment into the report with two of them and no way to tell which is the
    moment's.
    """
    with pytest.raises(ValidationError, match="sample points repeat"):
        _round_type_with_positions([_time_point(6.0), _time_point(6.0)])


def test_a_round_type_still_accepts_its_own_sample_points() -> None:
    """The guard's other direction: the real sample points pass.

    ``[parse].snapshot_seconds`` is ``6, 15, 30, 45`` plus first contact,
    whose ``seconds`` is ``None`` by contract and is therefore not compared.
    Without that exemption every real round type would fail here.
    """
    entry = _round_type_with_positions(
        [
            _time_point(6.0),
            _time_point(15.0),
            _time_point(30.0),
            Position(
                sample_kind="first_contact",
                seconds=None,
                seconds_median=12.5,
                m=0,
                matches_m=0,
                rounds_missing=0,
                areas=[],
            ),
        ]
    )
    assert [p.seconds for p in entry.positions] == [6.0, 15.0, 30.0, None]


# --- Utility --------------------------------------------------------------------


def test_utility_use_cannot_appear_in_more_rounds_than_exist() -> None:
    with pytest.raises(AggregateError, match="although there are"):
        UtilityUse(
            grenade_type="smoke",
            throw_area="TSpawn",
            detonate_area="BombsiteB",
            area_source="point_cloud",
            seconds_bucket="0-5",
            n=4,
            throws=4,
            m=2,
        )


def test_utility_use_cannot_have_fewer_throws_than_rounds() -> None:
    with pytest.raises(AggregateError, match="throws but"):
        UtilityUse(
            grenade_type="flashbang",
            throw_area=None,
            detonate_area=None,
            area_source=None,
            seconds_bucket="5-10",
            n=3,
            throws=2,
            m=5,
        )


def test_utility_use_without_an_area_keeps_its_own_bucket() -> None:
    """A grenade with no area does not drop out: a smoke goes where nobody is."""
    use = UtilityUse(
        grenade_type="smoke",
        throw_area="TSpawn",
        detonate_area=None,
        area_source=None,
        seconds_bucket="0-5",
        n=2,
        throws=2,
        m=4,
    )
    assert use.detonate_area is None
    assert use.area_source is None


def test_detonate_area_cannot_appear_without_its_source() -> None:
    """Without a source an estimate would look like an observation."""
    with pytest.raises(ValidationError, match="contradict each other"):
        UtilityUse(
            grenade_type="smoke",
            throw_area=None,
            detonate_area="BombsiteA",
            area_source=None,
            seconds_bucket="0-5",
            n=1,
            throws=1,
            m=1,
        )


def test_area_source_cannot_appear_without_its_area() -> None:
    """A source with no area would claim a derivation for a nonexistent area."""
    with pytest.raises(ValidationError, match="contradict each other"):
        UtilityUse(
            grenade_type="smoke",
            throw_area="TSpawn",
            detonate_area=None,
            area_source="point_cloud",
            seconds_bucket="0-5",
            n=1,
            throws=1,
            m=1,
        )


def test_first_contact_area_cannot_exceed_its_sample() -> None:
    with pytest.raises(AggregateError, match="The first-contact area"):
        FirstContactArea(
            area="Banana", n=3, m=2, matches=2, matches_m=2, newest=None
        )


def _round_type_with_first_contact(areas: list[FirstContactArea]):
    """A round type whose only content is the first-contact presence list."""
    return RoundTypeReport(
        round_type="pistol",
        sample=sample(unknown=2),
        small_sample=True,
        positions=[],
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(
            m=2, rounds_unknown=0, counts=[ArmedCount(armed=0, n=2)]
        ),
        players_armored=ArmoredPlayers(
            m=2, rounds_unknown=0, counts=[ArmoredCount(armored=0, n=2)]
        ),
        first_contact=areas,
        deaths=DeathReport(m=0, rounds_missing=2),
        record=RoundRecord(wins=0, losses=2, unknown=0),
        routes=_pistol_routes(2),
        route_patterns=[],
        area_route_patterns=[],
    )


def test_first_contact_refuses_the_same_area_twice() -> None:
    """The last distribution without a duplicate guard.

    ``Σ n = m`` **does not hold** in the first-contact presence list and is
    not meant to: the same round produces an observation for every area in
    which the team had a player. So a duplicate does not show up in the sum
    the way it does in the other distributions -- it would just be two rows
    about the same area with different figures:
    ``Middle (2/2 kierroksesta), Middle (1/2 kierroksesta)``.
    """
    with pytest.raises(ValidationError, match="same area twice"):
        _round_type_with_first_contact(
            [
                FirstContactArea(
                    area="Middle", n=2, m=2, matches=1, matches_m=1, newest=True
                ),
                FirstContactArea(
                    area="Middle", n=1, m=2, matches=1, matches_m=1, newest=True
                ),
            ]
        )


def test_first_contact_still_accepts_two_different_areas() -> None:
    """The guard's other direction: two areas from one moment is normal."""
    entry = _round_type_with_first_contact(
        [
            FirstContactArea(
                area="Middle", n=2, m=2, matches=1, matches_m=1, newest=True
            ),
            FirstContactArea(
                area="Ramp", n=1, m=2, matches=1, matches_m=1, newest=True
            ),
        ]
    )
    assert [a.area for a in entry.first_contact] == ["Middle", "Ramp"]


# --- The whole report -----------------------------------------------------------


def full_report() -> Report:
    round_type = RoundTypeReport(
        round_type="pistol",
        sample=sample(unknown=1),
        small_sample=True,
        positions=[
            Position(
                sample_kind="time",
                seconds=6.0,
                m=1,
                matches_m=1,
                rounds_missing=0,
                areas=[
                    AreaDistribution(
                        area="BombsiteA",
                        m=1,
                        matches_m=1,
                        players_dist=[
                            PlayersCount(players=3, n=1, matches=1, newest=None)
                        ],
                    ),
                    AreaDistribution(
                        area="BombsiteB",
                        m=1,
                        matches_m=1,
                        players_dist=[
                            PlayersCount(players=2, n=1, matches=1, newest=None)
                        ],
                    ),
                ],
            )
        ],
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(
            m=1, rounds_unknown=0, counts=[ArmedCount(armed=0, n=1)]
        ),
        players_armored=ArmoredPlayers(
            m=1, rounds_unknown=0, counts=[ArmoredCount(armored=5, n=1)]
        ),
        first_contact=[],
        deaths=DeathReport(m=0, rounds_missing=1),
        record=RoundRecord(wins=1, losses=0, unknown=0),
        routes=_pistol_routes(1),
        route_patterns=[],
        area_route_patterns=[],
    )
    return Report(
        generated_at=datetime(2026, 8, 30, 12, 0, tzinfo=UTC),
        tool_versions={"pappascout": "0.1.0"},
        team=team(),
        sample=sample(unknown=1),
        roster_sample=roster_sample(unknown=1),
        thresholds_used={"small_sample_rounds": 3},
        missing_demos=[MissingDemo(match="Nuke_vs_x", reason="ei parsittu")],
        unclassified_rounds=2,
        anomaly_scan=scan(),
        maps=[
            MapReport(
                map_name="de_anubis",
                places=named("BombsiteA", "BombsiteB"),
                map_name_source="map_demo_id",
                played_maps=hand_imported("Anubis_vs_ryhmarama"),
                sample=sample(unknown=1),
                sides=[
                    SideReport(
                        side="CT",
                        sample=sample(unknown=1),
                        round_types=[round_type],
                    )
                ],
            )
        ],
    )


def scan(**overrides) -> AnomalyScan:
    """The anomaly rules' coverage, for the fixture.

    The default is full coverage with no blind spots, because that is the
    state in which an empty anomaly section is a **measured negative** -- and
    the states that depart from it are built separately in the tests about
    them.
    """
    values: dict[str, object] = {
        "rules": ["ct_advance", "crunch", "stack"],
        "rules_deferred": [],
        "rounds_scanned": 1,
        "crunch_rounds": 1,
        "advance_rounds": 0,
        "stack_rounds": 1,
    }
    values.update(overrides)
    return AnomalyScan(**values)


def _report_with_anomalies(anomalies: list[Anomaly]) -> Report:
    """A report whose only map is ``de_ancient`` -- the anomalies' home.

    The map is in the structure because :class:`Report` enforces that an
    anomaly's map is in the report. Without the map every anomaly test would
    fail on that guard and not on what it measures.
    """
    return Report(
        generated_at=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
        team=team(),
        sample=sample(unknown=1),
        roster_sample=roster_sample(unknown=1),
        anomaly_scan=scan(),
        anomalies=anomalies,
        maps=[
            MapReport(
                map_name="de_ancient",
                places=named(*anomaly_areas(anomalies)),
                map_name_source="demo_header",
                played_maps=hand_imported("demo"),
                sample=sample(unknown=1),
                sides=[
                    SideReport(
                        side="CT",
                        sample=sample(unknown=1),
                        round_types=[
                            RoundTypeReport(
                                round_type="eco",
                                sample=sample(unknown=1),
                                small_sample=True,
                                positions=[],
                                utility=[],
                                utility_counts=[],
                                first_contact=[],
                                players_armed=ArmedPlayers(
                                    m=0, rounds_unknown=0, counts=[]
                                ),
                                players_armored=ArmoredPlayers(
                                    m=0, rounds_unknown=0, counts=[]
                                ),
                                deaths=DeathReport(m=0, rounds_missing=1),
                                record=RoundRecord(
                                    wins=0, losses=1, unknown=0
                                ),
                                routes=[],
                                route_patterns=[],
                                area_route_patterns=[],
                            )
                        ],
                    )
                ],
            )
        ],
    )


def test_report_round_trips_through_json() -> None:
    """``render`` reads exactly what ``aggregate`` wrote."""
    report = full_report()
    again = Report.model_validate_json(report.model_dump_json())
    assert again == report
    assert again.schema_version == REPORT_SCHEMA_VERSION


def test_report_rejects_an_unknown_field() -> None:
    """An unknown field is an error: a silent skip would take a figure with it.

    The name changed in Story 2.5: ``anomalies`` is now a field of the model,
    so it is no longer unknown. The guard needs a name the model does **not**
    have -- otherwise it would stop measuring anything the moment the next
    figure is added.
    """
    data = full_report().model_dump(mode="json")
    data["no-such-field"] = []
    with pytest.raises(ValidationError):
        Report.model_validate(data)


def test_report_is_frozen() -> None:
    """A contract is not a workspace: a figure is not touched up as it is read."""
    report = full_report()
    with pytest.raises(ValidationError):
        report.unclassified_rounds = 0


def test_the_three_a_two_b_row_is_readable_without_further_arithmetic() -> None:
    """The target analysis's line *"3A and 2B"* with its sample, from the model."""
    report = full_report()
    areas = report.maps[0].sides[0].round_types[0].positions[0].areas
    found = {a.area: (a.players_dist[0].players, a.players_dist[0].n, a.m) for a in areas}
    assert found["BombsiteA"] == (3, 1, 1)
    assert found["BombsiteB"] == (2, 1, 1)


# --- Sums between the levels -----------------------------------------------------


def side_with(rounds: int) -> SideReport:
    """A side with one round type and the given number of rounds."""
    return SideReport(
        side="T",
        sample=sample(unknown=rounds),
        round_types=[
            RoundTypeReport(
                round_type="pistol",
                sample=sample(unknown=rounds),
                small_sample=False,
                positions=[],
                utility=[],
                utility_counts=[],
                players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
                players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
                first_contact=[],
                deaths=DeathReport(m=0, rounds_missing=rounds),
                record=RoundRecord(wins=0, losses=rounds, unknown=0),
                routes=_pistol_routes(rounds),
                route_patterns=[],
                area_route_patterns=[],
            )
        ],
    )


def test_a_side_must_be_the_sum_of_its_round_types() -> None:
    """A round lost between the levels shows in no leaf at all."""
    with pytest.raises(AggregateError, match="at level side"):
        SideReport(
            side="T",
            sample=sample(unknown=5),
            round_types=[
                RoundTypeReport(
                    round_type="pistol",
                    sample=sample(unknown=2),
                    small_sample=True,
                    positions=[],
                    utility=[],
                    utility_counts=[],
                    players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
                    players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
                    first_contact=[],
                    deaths=DeathReport(m=0, rounds_missing=2),
                    record=RoundRecord(wins=0, losses=2, unknown=0),
                    routes=_pistol_routes(2),
                    route_patterns=[],
                    area_route_patterns=[],
                )
            ],
        )


def test_a_map_must_be_the_sum_of_its_sides() -> None:
    with pytest.raises(AggregateError, match="at level map"):
        MapReport(
            map_name="de_nuke",
            places=[],
            map_name_source="map_demo_id",
            played_maps=hand_imported("Nuke_vs_a"),
            sample=sample(unknown=9),
            sides=[side_with(3)],
        )


def test_a_map_must_list_exactly_its_own_demos() -> None:
    with pytest.raises(AggregateError, match="but lists"):
        MapReport(
            map_name="de_nuke",
            places=[],
            map_name_source="map_demo_id",
            played_maps=hand_imported("Nuke_vs_a", "Nuke_vs_b"),
            sample=sample(unknown=3),
            sides=[side_with(3)],
        )


def test_a_round_moving_between_buckets_is_caught() -> None:
    """The total can match even if a round changed bucket."""
    with pytest.raises(AggregateError, match="in bucket"):
        SideReport(
            side="T",
            sample=Sample(
                demos=1,
                rounds=3,
                matches=1,
                league=SampleBucket(demos=1, rounds=3),
                other=SampleBucket(demos=0, rounds=0),
                unknown=SampleBucket(demos=0, rounds=0),
            ),
            round_types=[
                RoundTypeReport(
                    round_type="pistol",
                    sample=sample(unknown=3),
                    small_sample=False,
                    positions=[],
                    utility=[],
                    utility_counts=[],
                    players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
                    players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
                    first_contact=[],
                    deaths=DeathReport(m=0, rounds_missing=3),
                    record=RoundRecord(wins=0, losses=3, unknown=0),
                    routes=_pistol_routes(3),
                    route_patterns=[],
                    area_route_patterns=[],
                )
            ],
        )


def test_a_report_must_be_the_sum_of_its_maps() -> None:
    with pytest.raises(AggregateError, match="at level report"):
        Report(
            generated_at=datetime(2026, 8, 30, tzinfo=UTC),
            team=team(),
            sample=sample(unknown=7),
            roster_sample=roster_sample(unknown=7),
            anomaly_scan=scan(),
            maps=[
                MapReport(
                    map_name="de_nuke",
                    places=[],
                    map_name_source="map_demo_id",
                    played_maps=hand_imported("Nuke_vs_a"),
                    sample=sample(unknown=3),
                    sides=[side_with(3)],
                )
            ],
        )


def _map_with_bucketed_demo(
    map_name: str, bucket: str, rounds: int
) -> MapReport:
    """A one-demo map whose whole sample sits in one league bucket.

    ``rounds=0`` is a real state and not a degenerate fixture: a demo whose
    rounds all fell out of the level keeps its demo count and loses its
    rounds, which is exactly what :class:`SampleBucket` allows and what makes
    a demo-only mismatch possible to build at all.
    """
    buckets = {
        name: SampleBucket(
            demos=1 if name == bucket else 0,
            rounds=rounds if name == bucket else 0,
        )
        for name in ("league", "other", "unknown")
    }
    map_sample = Sample(demos=1, rounds=rounds, matches=1, **buckets)
    sides = (
        []
        if rounds == 0
        else [
            SideReport(
                side="T",
                sample=map_sample,
                round_types=[
                    RoundTypeReport(
                        round_type="pistol",
                        sample=map_sample,
                        small_sample=False,
                        positions=[],
                        utility=[],
                        utility_counts=[],
                        players_armed=ArmedPlayers(
                            m=0, rounds_unknown=0, counts=[]
                        ),
                        players_armored=ArmoredPlayers(
                            m=0, rounds_unknown=0, counts=[]
                        ),
                        first_contact=[],
                        deaths=DeathReport(m=0, rounds_missing=rounds),
                        record=RoundRecord(
                            wins=0, losses=rounds, unknown=0
                        ),
                        routes=_pistol_routes(rounds),
                        route_patterns=[],
                        area_route_patterns=[],
                    )
                ],
            )
        ]
    )
    return MapReport(
        map_name=map_name,
        places=[],
        map_name_source="map_demo_id",
        played_maps=hand_imported(f"{map_name}_vs_a"),
        sample=map_sample,
        sides=sides,
    )


def test_a_demo_moving_between_buckets_is_caught() -> None:
    """The demo total can match even when a demo changed bucket.

    The sibling of :func:`test_a_round_moving_between_buckets_is_caught`, and
    the gap Epic 2's retrospective action (11) named: the rounds were
    reconciled bucket by bucket between the levels and the demos only in
    total. Measured at ``16d8f69``, this report was accepted -- the summary
    would have claimed two league demos over a map section showing one league
    demo and one other.

    **Every round figure here agrees**, in the total and in each bucket: the
    second demo carries no rounds, so the only thing out of place is which
    bucket its demo is counted in. Without that the round check would fire
    first and this test would not measure what its name says.
    """
    with pytest.raises(AggregateError, match="in bucket league"):
        Report(
            generated_at=datetime(2026, 8, 30, tzinfo=UTC),
            team=team(),
            sample=Sample(
                demos=2,
                rounds=2,
                matches=2,
                league=SampleBucket(demos=2, rounds=2),
                other=SampleBucket(demos=0, rounds=0),
                unknown=SampleBucket(demos=0, rounds=0),
            ),
            roster_sample=RosterSample(
                demos=2,
                rounds=2,
                full=SampleBucket(demos=2, rounds=2),
                partial=SampleBucket(demos=0, rounds=0),
                unknown=SampleBucket(demos=0, rounds=0),
            ),
            anomaly_scan=scan(
                rounds_scanned=2, crunch_rounds=2, stack_rounds=2
            ),
            maps=[
                _map_with_bucketed_demo("de_nuke", "league", 2),
                _map_with_bucketed_demo("de_anubis", "other", 0),
            ],
        )


def test_a_report_must_be_the_sum_of_its_maps_in_demos() -> None:
    """A demo that is on a map but not in the summary.

    The demo total has been compared with the maps since Story 2.3, but
    nothing tested it: measured at ``16d8f69`` and again here, neutering the
    whole comparison left this the only red test. It is written now because
    the comparison moved into :func:`_check_demos_add_up`, and a branch
    nobody exercises is a branch a refactor can drop in silence.

    The second map carries no rounds, so every round figure still agrees and
    the demo total is the only thing wrong.
    """
    with pytest.raises(AggregateError, match="demos in total"):
        Report(
            generated_at=datetime(2026, 8, 30, tzinfo=UTC),
            team=team(),
            sample=sample(unknown=3),
            roster_sample=roster_sample(unknown=3),
            anomaly_scan=scan(rounds_scanned=3, crunch_rounds=3, stack_rounds=3),
            maps=[
                _map_with_bucketed_demo("de_nuke", "unknown", 3),
                _map_with_bucketed_demo("de_anubis", "unknown", 0),
            ],
        )


def test_the_demo_buckets_still_add_up_when_they_are_right() -> None:
    """The guard's other direction: two demos in two buckets is normal.

    One league demo and one other demo is an ordinary archive -- a league
    match and a FACEIT queue game -- so the guard must pass it. The figures
    are the same two demos and two rounds as in the test above; only the
    bucketing of the second demo is now what the maps say.
    """
    report = Report(
        generated_at=datetime(2026, 8, 30, tzinfo=UTC),
        team=team(),
        sample=Sample(
            demos=2,
            rounds=2,
            matches=2,
            league=SampleBucket(demos=1, rounds=2),
            other=SampleBucket(demos=1, rounds=0),
            unknown=SampleBucket(demos=0, rounds=0),
        ),
        roster_sample=RosterSample(
            demos=2,
            rounds=2,
            full=SampleBucket(demos=2, rounds=2),
            partial=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=0, rounds=0),
        ),
        anomaly_scan=scan(rounds_scanned=2, crunch_rounds=2, stack_rounds=2),
        maps=[
            _map_with_bucketed_demo("de_nuke", "league", 2),
            _map_with_bucketed_demo("de_anubis", "other", 0),
        ],
    )
    assert report.sample.league.demos == 1
    assert report.sample.other.demos == 1


def test_unclassified_rounds_stay_outside_the_sample() -> None:
    """A round with no type does not fit the structure, nor the sample."""
    report = Report(
        generated_at=datetime(2026, 8, 30, tzinfo=UTC),
        team=team(),
        sample=sample(unknown=3),
        roster_sample=roster_sample(unknown=3),
        unclassified_rounds=4,
        anomaly_scan=scan(rounds_scanned=3),
        maps=[
            MapReport(
                map_name="de_nuke",
                places=[],
                map_name_source="map_demo_id",
                played_maps=hand_imported("Nuke_vs_a"),
                sample=sample(unknown=3),
                sides=[side_with(3)],
            )
        ],
    )
    assert report.sample.rounds == 3
    assert report.unclassified_rounds == 4


# --- DeathReport (Story 2.7) ---------------------------------------------------


def test_the_first_death_distribution_must_sum_to_its_sample() -> None:
    """``Σ n = m``. Without this the figure means nothing."""
    with pytest.raises(AggregateError, match="in the first-death areas"):
        DeathReport(
            m=3,
            rounds_missing=0,
            first_death_areas=[FirstDeathArea(area="Cave", n=2, m=3)],
        )


def test_every_first_death_area_shares_the_same_sample() -> None:
    """Two denominators in one distribution are not comparable."""
    with pytest.raises(AggregateError, match="claims a sample of"):
        DeathReport(
            m=2,
            rounds_missing=0,
            first_death_areas=[
                FirstDeathArea(area="Cave", n=1, m=2),
                FirstDeathArea(area="Long", n=1, m=1),
            ],
        )


def test_the_same_first_death_area_may_not_appear_twice() -> None:
    with pytest.raises(ValueError, match="same area twice"):
        DeathReport(
            m=2,
            rounds_missing=0,
            first_death_areas=[
                FirstDeathArea(area="Cave", n=1, m=2),
                FirstDeathArea(area="Cave", n=1, m=2),
            ],
        )


def test_a_first_death_area_cannot_exceed_the_rounds() -> None:
    with pytest.raises(AggregateError, match="The first-death area"):
        FirstDeathArea(area="Cave", n=3, m=2)


def test_the_kill_distribution_must_sum_to_the_kills() -> None:
    """The kill distribution's denominator is **kills**, and the sum must match."""
    with pytest.raises(AggregateError, match="in the kill areas"):
        DeathReport(
            m=0,
            rounds_missing=0,
            kills_total=5,
            kills=[KillArea(area="Middle", n=4, m=5)],
        )


def test_every_kill_area_shares_the_same_denominator() -> None:
    with pytest.raises(AggregateError, match="The kill area"):
        DeathReport(
            m=0,
            rounds_missing=0,
            kills_total=3,
            kills=[
                KillArea(area="Middle", n=2, m=3),
                KillArea(area="Long", n=1, m=1),
            ],
        )


def test_the_same_kill_area_may_not_appear_twice() -> None:
    with pytest.raises(ValueError, match="same area twice"):
        DeathReport(
            m=0,
            rounds_missing=0,
            kills_total=2,
            kills=[
                KillArea(area="Middle", n=1, m=2),
                KillArea(area="Middle", n=1, m=2),
            ],
        )


def test_a_kill_area_cannot_exceed_the_kills() -> None:
    with pytest.raises(AggregateError, match="The kill area"):
        KillArea(area="Middle", n=3, m=2)


def test_a_median_without_a_single_death_is_refused() -> None:
    """A median without observations would be a figure out of nothing."""
    with pytest.raises(AggregateError, match="median of the first death"):
        DeathReport(m=0, rounds_missing=4, first_death_seconds_median=24.0)


def test_the_kill_sample_may_exceed_the_round_count() -> None:
    """There are usually more kills than rounds -- that is **not** an error.

    This is the other side of the preceding guards: if ``Σ n = m`` were tied
    to the rounds, real material would fail on every round type.
    """
    entry = DeathReport(
        m=2,
        rounds_missing=0,
        first_death_areas=[FirstDeathArea(area="Cave", n=2, m=2)],
        kills_total=9,
        kills=[KillArea(area="Middle", n=9, m=9)],
    )
    assert entry.kills_total > entry.m


def test_an_empty_death_report_is_a_valid_result() -> None:
    """A round type on which the team neither died nor killed is valid."""
    entry = DeathReport(m=0, rounds_missing=3)
    assert entry.first_death_areas == []
    assert entry.kills == []
    assert entry.first_death_seconds_median is None


def test_the_round_type_report_requires_its_death_block() -> None:
    """No default: an empty default would look like a round type with no deaths.

    That difference is exactly the reason for raising the schema version -- an
    old ``report.json`` must not validate quietly against this model.
    """
    with pytest.raises(ValidationError, match="deaths"):
        RoundTypeReport(
            round_type="pistol",
            sample=sample(unknown=1),
            small_sample=True,
            positions=[],
            utility=[],
            utility_counts=[],
            players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
            players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
            first_contact=[],
            record=RoundRecord(wins=0, losses=1, unknown=0),
            routes=_pistol_routes(1),
            route_patterns=[],
            area_route_patterns=[],
        )


def test_the_round_type_report_requires_its_armored_block() -> None:
    """No default for the armour distribution: empty would look kevlar-less.

    The same grounds as with the deaths, and the same consequence: an old
    ``report.json`` must not validate quietly against this model, so the
    schema version rises.
    """
    with pytest.raises(ValidationError, match="players_armored"):
        RoundTypeReport(
            round_type="pistol",
            sample=sample(unknown=1),
            small_sample=True,
            positions=[],
            utility=[],
            utility_counts=[],
            players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
            first_contact=[],
            deaths=DeathReport(m=0, rounds_missing=1),
            record=RoundRecord(wins=0, losses=1, unknown=0),
            routes=_pistol_routes(1),
            route_patterns=[],
            area_route_patterns=[],
        )


def test_the_armored_distribution_must_add_up_to_its_sample() -> None:
    """``Σ n = m`` in the armour distribution too -- or the sample would lie."""
    with pytest.raises(AggregateError, match="armoured players' distribution"):
        ArmoredPlayers(
            m=3, rounds_unknown=0, counts=[ArmoredCount(armored=5, n=2)]
        )


def test_the_two_player_distributions_use_different_field_names() -> None:
    """``armed`` and ``armored`` are different fields, in the JSON too.

    ``report.json`` is read by hand, and the same field name in two
    distributions with nearly the same name is exactly the confusion this
    story fixes.
    """
    armed = ArmedPlayers(
        m=1, rounds_unknown=0, counts=[ArmedCount(armed=0, n=1)]
    ).model_dump(mode="json")
    armored = ArmoredPlayers(
        m=1, rounds_unknown=0, counts=[ArmoredCount(armored=5, n=1)]
    ).model_dump(mode="json")

    assert armed["counts"][0] == {"armed": 0, "n": 1}
    assert armored["counts"][0] == {"armored": 5, "n": 1}


#: The schema version under which a report **in the shape the test below
#: builds** was last written. Story 4.10 required
#: :attr:`MapReport.played_maps` on every map and dropped ``map_demo_ids``,
#: so that shape is 12.0.0's and no longer validates; the constant is here
#: rather than inline so that the assertion reads as the rule it is.
#:
#: **It moves with every version that breaks the old shape, and the shape the
#: test builds moves with it.** Left at 9.0.0 while the constant said 11.0.0
#: the assertion would still pass -- and it would pass for the wrong reason:
#: the two versions differ, but nothing would have checked that *10.0.0's*
#: file is refused, which is the file the archive actually holds. A stale
#: value here does not go red; it stops guarding in silence.
#:
#: **It was left at 10.0.0 through 11.0.0 and 12.0.0**, which is that failure
#: happening rather than being warned about: the fixture went on building
#: 4.8's difference and the constant went on naming 4.8's version, so two
#: schema rises passed this test without it looking at either of them.
#:
#: **It is now derived and no longer moved by hand.** Story 4.10's review
#: measured that the third silence was one story away: the only assertion
#: touching it was ``!=``, which any two different strings satisfy, so
#: setting it back to ``"10.0.0"`` left all 179 tests in this file passing,
#: and raising the schema to 14.0.0 without touching it left both schema
#: tests passing. A guard that has gone silently wrong twice does not get
#: moved by hand a third time; it gets bound. The major below is exactly one
#: behind :data:`REPORT_SCHEMA_VERSION`'s by construction, and
#: :data:`SCHEMA_CHANGES` is what forces the **fixture** to move with it --
#: the two halves the review showed were independently unguarded.
LAST_SCHEMA_VERSION_THAT_WROTE_IT = (
    f"{_version_numbers(REPORT_SCHEMA_VERSION)[0] - 1}.0.0"
)

#: Per schema version, the field paths that version made **required**, read
#: from ``tests/data/schema_changes.json``.
#:
#: **The machine-readable half is in the repository and the prose explains
#: it** -- CLAUDE.md's rule, and the reason this is a data file rather than a
#: literal here: the fixture below is *built* from it, so a version rise with
#: no entry raises ``KeyError`` instead of quietly going on building some
#: older version's difference.
#:
#: Only newly **required** paths belong in it. A field that kept its name and
#: changed its meaning is the second half of
#: :data:`~pappascout.domain.report.REPORT_SCHEMA_VERSION`'s condition and
#: cannot be tested this way; a field a version **removed** is covered by
#: :func:`test_an_old_report_that_lists_demo_ids_is_refused`, which is why
#: 13.0.0's entry names ``played_maps`` and not ``map_demo_ids``.
_SCHEMA_CHANGES_FILE = json.loads(
    (Path(__file__).parent / "data" / "schema_changes.json").read_text(
        encoding="utf-8"
    )
)
SCHEMA_CHANGES: dict[str, list[str]] = _SCHEMA_CHANGES_FILE["versions"]

#: The versions whose empty entry is deliberate -- a rise that made nothing
#: required -- each with its reason, from the same data file. An empty entry
#: for any other version fails
#: :func:`test_every_recorded_schema_change_is_its_own`.
MEANING_ONLY: dict[str, str] = _SCHEMA_CHANGES_FILE["meaning_only"]


def _with_a_short_round(report: Report) -> Report:
    """``report`` with a short report of one round carrying a replay, so
    the current version's paths are reachable wherever they lie: 23.0.0's
    were under ``maps[].short_rounds[]`` and ``short_report``, which
    ``full_report`` alone does not reach."""
    from test_short_report import RULES, short

    from pappascout.domain.report import ShortReplay

    replay = ShortReplay(
        step_seconds=0.25,
        end_seconds=0.0,
        step_count=1,
        tracks=[],
        deaths=[],
        grenades=[],
    )
    return Report.model_validate(
        report.model_copy(
            update={
                "short_report": RULES,
                # The round's side and type are a block of its map's
                # (Story 5.3: every short round has its summary's block).
                "maps": [
                    m.model_copy(
                        update={
                            "short_rounds": [
                                short(
                                    replay=replay,
                                    side=m.sides[0].side,
                                    round_type=m.sides[0].round_types[0].round_type,
                                )
                            ]
                        }
                    )
                    for m in report.maps
                ],
            }
        ).model_dump()
    )


def _without_paths(document: dict, paths: list[str]) -> int:
    """Delete each path from ``document`` in place; return how many went.

    The path language is two shapes and no more, because the model needs no
    others: ``a.b`` descends one object and ``a[].b`` descends every element
    of a list. A wider language here would be a second schema to get wrong.
    """
    removed = 0
    for path in paths:
        nodes: list = [document]
        segments = path.split(".")
        for segment in segments[:-1]:
            if segment.endswith("[]"):
                nodes = [
                    item
                    for node in nodes
                    # ``or``: a list the model allows to be ``None``
                    # (``MapReport.short_rounds``) holds no element either.
                    for item in node.get(segment[:-2]) or []
                ]
            else:
                nodes = [node[segment] for node in nodes if segment in node]
        last = segments[-1]
        for node in nodes:
            # Present, not truthy: a field holding ``None`` is still a field
            # the model requires, and 16.0.0's ``flag`` is ``None`` on most
            # steps -- counting values would have reported nothing removed.
            if last in node:
                del node[last]
                removed += 1
    return removed


def test_the_version_gate_refuses_every_version_but_its_own(
    tmp_path: Path,
) -> None:
    """The stages' gate is an exact match, whatever the data file records.

    It is the only thing that refuses a previous file whose shape still
    validates -- a version that made nothing required (``MEANING_ONLY``) --
    so it is checked on every version and not only on such a one: the
    previous major, a later version of the **same** major, and a newer one.
    A gate loosened to compare majors only, or to accept any older version,
    fails here.
    """
    major = _version_numbers(REPORT_SCHEMA_VERSION)[0]
    for version in (
        LAST_SCHEMA_VERSION_THAT_WROTE_IT,
        f"{major}.0.1",
        f"{major + 1}.0.0",
    ):
        written = full_report().model_dump(mode="json")
        written["schema_version"] = version
        path = tmp_path / f"{version}.json"
        path.write_text(json.dumps(written), encoding="utf-8")
        with pytest.raises(PappascoutError, match="schema version does not match"):
            read_report(path, written["team"]["key"])


def test_the_schema_version_says_the_structure_changed() -> None:
    """An old report does not validate = the version rises.

    The condition is not "was a new field added" but "does the old file
    validate". Story 2.9 brought no field at all: it removed the value
    ``snapped`` from the ``AreaSource`` enumeration, and that is enough -- an
    old ``report.json`` would otherwise fall over on a pydantic error instead
    of ``render`` saying that aggregation has to be run again.

    Story 2.11 is the same pattern the other way round: ``map_name_source``
    gained the value ``demo_header``, so a **new** file is not valid for the
    old model -- and an old file's maps are grouped by a different rule than
    this version's, because the name is now read from the demo header.

    Story 2.5 widens the condition with a third case: ``anomalies`` is an
    empty list by default, so an old file **would validate** -- and that is
    exactly why the version rises. An empty anomaly section is an observation
    in this model ("no anomalies"), so a report rendered from an old file
    would claim as a measured result that the rules did not exist.

    Story 2.14 hits both branches at once: ``Anomaly.rule`` gained the value
    ``stack``, so a **new** file is not valid for the old model -- and an old
    file would be valid, but its coverage would name stack as not implemented
    and stay silent about how many rounds it can hit.

    Story 4.8 is 9.0.0's pattern again: :attr:`RoundTypeReport.record` is
    required, so every file written before it fails to validate. It is also
    the case the condition exists for at its sharpest -- the only default a
    win-loss record could have carried is ``0-0``, and ``0-0`` does not read
    as absent data, it reads as a round type nobody won.

    **The test pins the rule and not the number.** Until Story 4.4 it asserted
    ``== "9.0.0"``, which is the guard inverted: it went red exactly when
    somebody did the right thing and green while the model rejected the
    archive's own files under an unchanged version. What is asserted now is
    the condition itself -- a file in the previous schema's shape does not
    validate, therefore the constant cannot still be that schema's version.

    Story 4.10 is the same pattern once more and adds a wrinkle: a map's
    ``played_maps`` is required **and** the ``map_demo_ids`` it replaced is
    refused by ``extra="forbid"``, so a 12.0.0 file fails twice over. Only the
    first half is built here; the second is
    :func:`test_an_old_report_that_lists_demo_ids_is_refused`, and keeping
    them apart is what lets each say which difference it measured.

    **The old shape is built by removing what the newest version made
    required**, and *what that is* comes from :data:`SCHEMA_CHANGES` rather
    than from a line in this function. That is the change Story 4.10's
    verification review forced: with the field named here, a later version
    could add its own and leave this fixture building 4.10's difference
    forever, green and measuring nothing -- which is exactly what happened to
    the constant through two rises. Now a rise with no entry in the data file
    raises ``KeyError`` on the line below.

    The fixture stays the current model's own dump, so it cannot drift into a
    hand-written report nobody ever wrote. It is the previous version's shape
    and not the oldest one still around: the gate compares against exactly one
    version, so refusing the previous version's file is what makes every older
    file refused too.
    """
    # Everything as it is written today, minus the paths the current version
    # made required. Nothing else is touched: the round type keeps its
    # ``record`` and the stack row its ``areas``, because those are older
    # versions' differences and removing them would make the assertion below
    # pass on the wrong one.
    required_now = SCHEMA_CHANGES[REPORT_SCHEMA_VERSION]
    if not required_now:
        # A rise that made nothing required (the data file's note; 20.0.0 is
        # the first). The previous version's file has this version's shape,
        # so no model check can refuse it: what does is the stages' version
        # gate, tested for every version by
        # test_the_version_gate_refuses_every_version_but_its_own. Only a
        # version the data file lists as meaning-only may land here.
        assert REPORT_SCHEMA_VERSION in MEANING_ONLY, (
            f"{REPORT_SCHEMA_VERSION} records no required path and is not "
            "listed in meaning_only in tests/data/schema_changes.json."
        )
        return
    # A fixture that reaches the current version's paths: 16.0.0's are on a
    # pistol route's steps, which ``full_report`` carries (15.0.0's were on
    # an anomaly's points, and the fixture here was the anomaly report).
    current = _with_a_short_round(full_report())
    old_shaped = current.model_dump(mode="json")
    removed = _without_paths(old_shaped, required_now)
    assert removed, (
        f"Removing {required_now} changed nothing in the fixture, so the "
        "assertion below would pass over an unchanged file. Either the "
        "fixture no longer reaches those paths or the data file names paths "
        "the model does not have."
    )

    try:
        Report.model_validate(old_shaped)
    except ValidationError as error:
        validates = False
        message = str(error)
    else:
        validates = True
        message = ""

    assert not validates, (
        f"A report in the {LAST_SCHEMA_VERSION_THAT_WROTE_IT} shape "
        "validates against this model. Then either the model no longer "
        "requires what the data file says this version added, or that entry "
        "is stale -- and the version rule cannot be checked from here until "
        "one of the two is put right."
    )
    # The refusal names the field, which is what the user is shown. Without
    # this the fixture could be failing for some unrelated reason.
    assert all(path.split(".")[-1] in message for path in required_now), message
    # THE ASSERTION THAT USED TO CLOSE THIS TEST IS GONE, AND ITS ABSENCE IS
    # THE POINT. It read ``REPORT_SCHEMA_VERSION !=
    # LAST_SCHEMA_VERSION_THAT_WROTE_IT``, which was a real check while that
    # constant was written by hand -- and became a **tautology** the moment
    # Story 4.10 derived it as ``major - 1``. Two different strings are two
    # different strings; the line could not fail, so it measured nothing and
    # read as though it did.
    #
    # What it was for is now structural: the constant IS one major behind by
    # construction, and what still needs checking -- that the previous
    # version's shape is refused -- is the assertion above it. A guard that
    # cannot fail is worse than no guard, because the next reader counts it.


def test_the_change_sentence_names_the_current_version() -> None:
    """``REPORT_SCHEMA_CHANGE`` moves when ``REPORT_SCHEMA_VERSION`` does.

    The sentence is a durable contract with nothing in the type system
    binding it to the constant it describes, and both tests on it were
    tautologies until this one: one asserted that the constant appears in the
    refusal (true whatever the sentence says), the other that the word
    "record" is in it (true for ever, once the word is there). Measured
    2026-09-23: rewriting the sentence to name **10.0.0** -- the very version
    the gate refuses -- left ``test_stage_render.py test_report_model.py
    test_render.py test_stage_aggregate.py`` at 587 passed.

    So the next bump could leave the wording naming Story 4.8 while the gate
    refuses 11.0.0 files, and the reader would be sent to re-run an aggregate
    for something they already have. That is Story 4.4's failure one level
    up: the version *number* is guarded as a rule, and now the *sentence* is
    too.

    One line, because the constant is written to open with the number.
    """
    assert REPORT_SCHEMA_VERSION in REPORT_SCHEMA_CHANGE


def test_the_map_name_source_covers_all_three_sources() -> None:
    """There are three sources, and each is a valid value (Story 2.11).

    The order of precedence is ``demo_header`` -> ``map_demo_id`` ->
    ``unknown``, and both of the old values keep working: the archive holds
    demos whose header has no map in it.
    """
    def _map(source: str) -> MapReport:
        return MapReport(
            map_name="de_ancient",
            places=[],
            map_name_source=source,
            played_maps=hand_imported("Ancient_vs_a"),
            sample=sample(unknown=1),
            sides=[
                SideReport(
                    side="T",
                    sample=sample(unknown=1),
                    round_types=[
                        _round_type_with(
                            DeathReport(m=0, rounds_missing=1), rounds=1
                        )
                    ],
                )
            ],
        )

    for source in ("demo_header", "map_demo_id", "unknown"):
        assert _map(source).map_name_source == source

    with pytest.raises(ValidationError):
        _map("not-a-source")


def _round_type_with(entry: DeathReport, rounds: int) -> RoundTypeReport:
    """A round type with the given death block and sample."""
    return RoundTypeReport(
        round_type="pistol",
        sample=sample(unknown=rounds),
        small_sample=False,
        positions=[],
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
        players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
        first_contact=[],
        deaths=entry,
        record=RoundRecord(wins=0, losses=rounds, unknown=0),
        routes=_pistol_routes(rounds),
        route_patterns=[],
        area_route_patterns=[],
    )


def test_the_deaths_must_cover_the_round_types_whole_sample() -> None:
    """The deaths' rounds are exactly the round type's rounds.

    ``Σ n = m`` holds even when ``m`` has been computed from the **wrong set
    of rounds**: the distribution would be internally consistent and quietly
    wrong. Without this cross-check a wrong ``round_keys`` would produce a
    report every leaf of which looks right.
    """
    covers_three = DeathReport(
        m=1,
        rounds_missing=2,
        first_death_seconds_median=20.0,
        first_death_areas=[FirstDeathArea(area="Cave", n=1, m=1)],
    )
    with pytest.raises(AggregateError, match="cover 3 rounds"):
        _round_type_with(covers_three, rounds=4)


def test_a_death_block_that_covers_the_sample_is_accepted() -> None:
    """The guard's other branch: a correctly computed block passes.

    Without this the preceding test would prove only that something raises an
    exception.
    """
    entry = _round_type_with(
        DeathReport(
            m=1,
            rounds_missing=3,
            first_death_seconds_median=20.0,
            first_death_areas=[FirstDeathArea(area="Cave", n=1, m=1)],
        ),
        rounds=4,
    )
    assert entry.deaths.m + entry.deaths.rounds_missing == entry.sample.rounds


def test_too_many_covered_rounds_is_refused_too() -> None:
    """A difference either way is the same fault, and both must be stopped."""
    with pytest.raises(AggregateError, match="cover 5 rounds"):
        _round_type_with(DeathReport(m=0, rounds_missing=5), rounds=4)


# --- The win-loss record (Story 4.8) --------------------------------------------


def _round_type_with_record(record: RoundRecord, rounds: int) -> RoundTypeReport:
    """A round type with the given record and sample, everything else empty."""
    return RoundTypeReport(
        round_type="pistol",
        sample=sample(unknown=rounds),
        small_sample=False,
        positions=[],
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
        players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
        first_contact=[],
        deaths=DeathReport(m=0, rounds_missing=rounds),
        record=record,
        routes=_pistol_routes(rounds),
        route_patterns=[],
        area_route_patterns=[],
    )


def test_the_round_type_report_requires_its_record() -> None:
    """No default for the record: an empty one would read as a measurement.

    The same grounds as with the deaths and the armour, and one more of its
    own: the only default a record could carry is ``0-0``, and unlike an empty
    distribution ``0-0`` does not look like absent data -- it looks like a
    round type nobody won and nobody lost. An old ``report.json`` must not
    validate quietly against this model, so the schema version rises.
    """
    with pytest.raises(ValidationError, match="record"):
        RoundTypeReport(
            round_type="pistol",
            sample=sample(unknown=1),
            small_sample=True,
            positions=[],
            utility=[],
            utility_counts=[],
            players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
            players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
            first_contact=[],
            deaths=DeathReport(m=0, rounds_missing=1),
            routes=_pistol_routes(1),
            route_patterns=[],
            area_route_patterns=[],
        )


def test_the_record_must_cover_the_round_types_whole_sample() -> None:
    """The record's counterpart of the deaths' cross-check.

    A record is internally consistent whatever rows it was counted from, so
    only the level that holds both it and the sample can see that the two came
    from the same ones. The report prints the record with no rate beside it,
    which leaves the reader nothing to notice a drift against.
    """
    with pytest.raises(AggregateError, match="covers 3 rounds"):
        _round_type_with_record(
            RoundRecord(wins=1, losses=2, unknown=0), rounds=4
        )


def test_too_many_rounds_in_the_record_is_refused_too() -> None:
    """A difference either way is the same fault, and both must be stopped."""
    with pytest.raises(AggregateError, match="covers 5 rounds"):
        _round_type_with_record(
            RoundRecord(wins=3, losses=2, unknown=0), rounds=4
        )


def test_a_record_that_covers_the_sample_is_accepted() -> None:
    """The guard's other branch.

    Without it the two preceding tests would prove only that something raises
    an exception.
    """
    entry = _round_type_with_record(
        RoundRecord(wins=1, losses=2, unknown=1), rounds=4
    )
    assert entry.record.rounds == entry.sample.rounds


def test_an_unknown_outcome_counts_towards_the_sample() -> None:
    """The unknown bucket is part of the total, not a round set aside.

    If it were left out of :attr:`RoundRecord.rounds`, a group with unknown
    outcomes could only satisfy the cross-check by counting those rounds as
    wins or losses -- which is the one thing the bucket exists to prevent.
    """
    entry = _round_type_with_record(
        RoundRecord(wins=0, losses=0, unknown=3), rounds=3
    )
    assert entry.record.rounds == 3
    assert entry.record.losses == 0


def test_a_negative_count_is_refused_in_the_record() -> None:
    """No bucket of the record can be negative."""
    for field in ("wins", "losses", "unknown"):
        values = {"wins": 0, "losses": 0, "unknown": 0}
        values[field] = -1
        with pytest.raises(ValidationError):
            RoundRecord(**values)


def test_the_record_is_three_counts_and_nothing_derived() -> None:
    """No rate, no percentage and no verdict in the model (Story 4.8).

    ``rounds`` is the buckets' sum and exists for the cross-check; anything
    beyond it would be the model deciding what the counts mean, and that is
    the reader's job.
    """
    record = RoundRecord(wins=15, losses=7, unknown=0)
    assert set(record.model_dump()) == {"wins", "losses", "unknown"}
    assert record.rounds == 22


# --- Anomalies (Story 2.5) ------------------------------------------------------


def _point(
    seconds: float = 30.0, players: int = 2, alive=None, areas=(), sources=()
) -> AnomalyPoint:
    """One sample point with its observation.

    ``areas`` is the stack's own field (Story 4.4) and empty on the two other
    rules, exactly as ``alive`` is; ``sources`` is the crunch's (Story 4.5).
    """
    return AnomalyPoint(
        sample_t_s=seconds,
        players=players,
        alive=alive,
        areas=list(areas),
        sources=list(sources),
    )


def _round(**overrides) -> AnomalyRound:
    """A round row whose defaults are the calibration's Ancient round 18.

    ``seconds`` and ``players`` are the helper's own shortcuts for the
    one-sample-point case; a test with several points gives ``points`` itself.
    """
    seconds = overrides.pop("seconds", [30.0])
    players = overrides.pop("players", 2)
    alive = overrides.pop("alive", None)
    areas = overrides.pop("areas", ())
    sources = overrides.pop("sources", ())
    values: dict[str, object] = {
        "map_demo_id": "demo",
        "round_no": 18,
        "round_type": "eco",
        "points": [
            _point(value, players, alive, areas, sources) for value in seconds
        ],
    }
    values.update(overrides)
    return AnomalyRound(**values)


def _anomaly(**overrides) -> Anomaly:
    """An anomaly whose defaults are the calibration's Ancient round 18."""
    values: dict[str, object] = {
        "rule": "ct_advance",
        "map_name": "de_ancient",
        "map_name_source": "demo_header",
        "side": "CT",
        "area": "TSideLower",
        "round_types": ["eco"],
        "rounds": [_round()],
        "orientation": [
            AreaOrientation(map_demo_id="demo", t_share=0.88, observations=24)
        ],
        "players_max": 2,
        "n": 1,
        "m": 3,
    }
    values.update(overrides)
    return Anomaly(**values)


def _crunch(**overrides) -> Anomaly:
    """A crunch row: the source areas are required."""
    values: dict[str, object] = {
        "rule": "crunch",
        "round_types": ["eco"],
        "rounds": [_round(sources=["Ramp", "Squeaky"])],
    }
    values.update(overrides)
    return _anomaly(**values)


def test_an_anomaly_carries_everything_the_report_line_needs() -> None:
    """What, where, when, how often -- and on what grounds."""
    anomaly = _anomaly()
    assert anomaly.area == "TSideLower"
    assert anomaly.rounds[0].seconds == [30.0]
    assert anomaly.rounds[0].round_no == 18
    assert anomaly.orientation[0].t_share == 0.88
    assert (anomaly.n, anomaly.m) == (1, 3)
    assert anomaly.rounds[0].sources == []
    assert anomaly.small_sample is False


def test_an_anomaly_cannot_appear_in_more_rounds_than_exist() -> None:
    with pytest.raises(AggregateError, match="appears on 4 rounds"):
        _anomaly(
            n=4,
            m=3,
            rounds=[_round(round_no=n) for n in (1, 2, 3, 4)],
        )


def test_the_sample_must_be_the_length_of_the_round_list() -> None:
    """The figure and its evidence cannot be of different sizes."""
    with pytest.raises(AggregateError, match="number of round rows is 1"):
        _anomaly(n=2, m=3)


def test_the_same_round_cannot_appear_twice() -> None:
    with pytest.raises(ValidationError, match="same round twice"):
        _anomaly(n=2, m=3, rounds=[_round(), _round()])


def test_a_round_needs_at_least_one_sample_point() -> None:
    """Without a sample point an observation has no "when"."""
    with pytest.raises(ValidationError):
        _round(seconds=[])


def test_a_repeated_sample_point_is_refused() -> None:
    with pytest.raises(ValidationError, match="sample points repeat"):
        _round(seconds=[30.0, 30.0])


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_an_impossible_sample_point_is_refused(value: float) -> None:
    """NaN would pass every comparison and reach the report as 'nan'."""
    with pytest.raises(ValidationError):
        _round(seconds=[value])


def test_unsorted_sample_points_are_refused() -> None:
    """The row is read in time order, so the order is part of the contract."""
    with pytest.raises(ValidationError, match="ascending order"):
        _round(seconds=[30.0, 15.0])


def test_a_repeated_source_area_is_refused() -> None:
    with pytest.raises(ValidationError, match="source areas repeat"):
        _round(sources=["Ramp", "Ramp"])


def test_a_nameless_source_area_is_refused() -> None:
    """A nameless area is not a direction."""
    with pytest.raises(ValidationError, match="nameless area"):
        _round(sources=["Ramp", "  "])


def test_more_sources_than_players_is_refused() -> None:
    """Every direction needs a player of its own -- an impossible observation."""
    with pytest.raises(ValidationError, match="Every direction needs"):
        _round(players=2, sources=["A", "B", "C"])


def test_two_sample_points_keep_their_own_player_counts() -> None:
    """**The maximum must not come back.**

    A round with five players at 15 s and one at 30 s is two observations and
    not one. The structure used to carry one maximum and a list of sample
    points, and the report's row set the maximum against both -- measured,
    this very round is MatureMayhem Inferno round 2.
    """
    entry = _round(points=[_point(15.0, 5), _point(30.0, 1)])
    assert [(p.sample_t_s, p.players) for p in entry.points] == [
        (15.0, 5),
        (30.0, 1),
    ]
    assert entry.players_max == 5
    assert entry.seconds == [15.0, 30.0]


def test_a_point_cannot_have_more_players_than_are_alive() -> None:
    """The crowd on the named areas is a subset of those alive."""
    with pytest.raises(ValidationError, match="subset of those alive"):
        _point(15.0, players=5, alive=4)


def test_the_alive_count_is_on_every_point_or_none() -> None:
    """Half a row would set two different units on the same row."""
    with pytest.raises(ValidationError, match="on all of them or on none"):
        AnomalyRound(
            map_demo_id="demo",
            round_no=4,
            round_type="eco",
            points=[_point(15.0, 4, 5), _point(30.0, 4)],
        )


def test_the_crowds_areas_are_on_every_point_or_none() -> None:
    """The same all-or-none rule on the areas, and for the same reason.

    The round's own area list is the union over its points, so a half-filled
    row would present an observation of part of the round as one of the whole.
    """
    with pytest.raises(ValidationError, match="on all of them or on none"):
        AnomalyRound(
            map_demo_id="demo",
            round_no=4,
            round_type="eco",
            points=[
                _point(15.0, 4, 5, ("BombsiteB",)),
                _point(30.0, 4, 5),
            ],
        )


def _stack(**overrides) -> Anomaly:
    """A stack row: site group, alive and the crowd's areas required.

    The defaults are the archive's Anubis round 4 in shape: four of five on
    two areas of the B group, and the row's area is the one that held most of
    them -- not the group's own site.
    """
    values: dict[str, object] = {
        "rule": "stack",
        "area": "BackofB",
        "site": "B",
        "orientation": [],
        "rounds": [
            _round(
                round_no=13,
                seconds=[15.0],
                players=4,
                alive=5,
                areas=("BackofB", "BombsiteB"),
            )
        ],
        "players_max": 4,
    }
    values.update(overrides)
    return _anomaly(**values)


def test_a_stack_carries_its_site_group_survivors_and_areas() -> None:
    """Four fields that separate stack from the two other rules."""
    stack = _stack()
    assert (stack.site, stack.area) == ("B", "BackofB")
    assert stack.rounds[0].points[0].alive == 5
    assert stack.rounds[0].areas == ["BackofB", "BombsiteB"]
    assert stack.orientation == []


def test_a_stack_whose_area_is_not_among_its_own_areas_is_refused() -> None:
    """The row's area is the one the crowd stood on, so it is in the evidence.

    Since Story 4.4 the area no longer follows from the group -- it is the
    crowd's own -- so the old equality ``SITE_AREAS[site] == area`` is gone.
    What replaces it is membership: a summary row cannot name a place its
    rounds did not see.
    """
    with pytest.raises(ValidationError, match="is not among the areas"):
        _stack(area="Ramp")


def test_a_stack_standing_on_the_other_groups_site_is_refused() -> None:
    """A site's own area is always in its own group, so this contradicts.

    The area -> group mapping is derived per demo and is not in the report, so
    this is the part of "the area belongs to the group" that the model can
    see: ``BombsiteA`` cannot be in the B group on any map.
    """
    with pytest.raises(ValidationError, match="the other group's own site"):
        _stack(
            area="BackofB",
            rounds=[
                _round(
                    round_no=13,
                    seconds=[15.0],
                    players=4,
                    alive=5,
                    areas=("BackofB", "BombsiteA"),
                )
            ],
        )


def test_a_stack_without_a_site_group_is_refused() -> None:
    """The group is the row's anchor, and it cannot be left unnamed."""
    with pytest.raises(ValidationError, match="the allowed ones are"):
        _stack(site=None)


def test_a_stack_without_the_crowds_areas_is_refused() -> None:
    """A concentration without its areas reports a crowd from nowhere."""
    with pytest.raises(ValidationError, match="do not say which areas"):
        _stack(
            area="BombsiteB",
            rounds=[_round(round_no=13, seconds=[15.0], players=4, alive=5)],
        )


def test_a_stack_without_the_alive_count_is_refused() -> None:
    """Four out of five and four out of four are a different observation."""
    with pytest.raises(ValidationError, match="how many players were alive"):
        _stack(
            rounds=[
                _round(
                    round_no=13,
                    seconds=[15.0],
                    players=4,
                    areas=("BackofB", "BombsiteB"),
                )
            ]
        )


def test_a_stack_that_carries_orientation_is_refused() -> None:
    """The rule does not read the T share, so carrying it would be invented."""
    with pytest.raises(ValidationError, match="carries the area's orientation"):
        _stack(
            orientation=[
                AreaOrientation(
                    map_demo_id="demo", t_share=0.88, observations=24
                )
            ]
        )


def test_an_orientation_rule_cannot_carry_a_site_group() -> None:
    """Only stack reads site groups."""
    with pytest.raises(ValidationError, match="only stack reads"):
        _anomaly(site="A")


def test_an_orientation_rule_cannot_carry_the_alive_count() -> None:
    """Neither orientation rule counts the living."""
    with pytest.raises(ValidationError, match="the number of the living"):
        _anomaly(rounds=[_round(alive=5)])


def test_an_orientation_rule_cannot_carry_the_crowds_areas() -> None:
    """Only stack measures a concentration, so only stack names its areas.

    The guard is in both directions for the same reason as the others: the
    report's reader sees a field's value and not its source, so a list here
    would look measured although the rule never asked where the crowd stood.
    """
    with pytest.raises(ValidationError, match="names the areas the crowd"):
        _anomaly(rounds=[_round(areas=("TSideLower", "Ramp"))])


def test_a_crunch_without_source_areas_is_refused() -> None:
    """Crunch is by definition arrival from several directions."""
    with pytest.raises(
        ValidationError, match="sample points without source areas"
    ):
        _anomaly(rule="crunch")


def test_an_advance_with_source_areas_is_refused() -> None:
    """The advance rule does not count directions, so it cannot carry them."""
    with pytest.raises(ValidationError, match="carries source areas"):
        _anomaly(rounds=[_round(sources=["Ramp", "Squeaky"])])


def test_an_anomaly_without_an_area_is_refused() -> None:
    """An area without a name cannot be T territory."""
    with pytest.raises(ValidationError):
        _anomaly(area="")


def test_an_anomaly_needs_an_orientation() -> None:
    """An anomaly always rests on the area's measured T share."""
    with pytest.raises(ValidationError):
        _anomaly(orientation=[])


def test_the_same_demo_cannot_give_an_area_two_shares() -> None:
    with pytest.raises(ValidationError, match="same demo twice"):
        _anomaly(
            orientation=[
                AreaOrientation(map_demo_id="demo", t_share=0.88, observations=24),
                AreaOrientation(map_demo_id="demo", t_share=0.84, observations=37),
            ]
        )


def test_the_orientation_must_cover_exactly_the_observed_demos() -> None:
    """The evidence must cover no more and no less than the observations."""
    with pytest.raises(ValidationError, match="covers the demos"):
        _anomaly(
            orientation=[
                AreaOrientation(map_demo_id="toinen", t_share=0.88, observations=24)
            ]
        )


def test_two_demos_may_give_an_area_two_shares() -> None:
    """The guard's other branch: different demos are different observations."""
    anomaly = _anomaly(
        n=2,
        m=3,
        rounds=[_round(map_demo_id="a"), _round(map_demo_id="b")],
        orientation=[
            AreaOrientation(map_demo_id="a", t_share=0.88, observations=24),
            AreaOrientation(map_demo_id="b", t_share=0.84, observations=37),
        ],
    )
    assert len(anomaly.orientation) == 2


def test_the_round_types_must_match_the_rounds() -> None:
    """A summary cannot name a type that no round is."""
    with pytest.raises(ValidationError, match="round_types of anomaly"):
        _crunch(round_types=["eco", "full"])


def test_the_round_types_cannot_leave_out_a_type_that_is_there() -> None:
    """The guard's other direction."""
    with pytest.raises(ValidationError, match="round_types of anomaly"):
        _crunch(
            n=2,
            m=4,
            round_types=["eco"],
            rounds=[
                _round(round_no=1, sources=["A", "B"]),
                _round(round_no=2, round_type="full", sources=["A", "B"]),
            ],
        )


def test_a_crunch_may_span_two_round_types() -> None:
    """Spec change 2: crunch is not keyed by round type."""
    anomaly = _crunch(
        n=2,
        m=4,
        round_types=["eco", "full"],
        rounds=[
            _round(round_no=1, sources=["A", "B"]),
            _round(round_no=2, round_type="full", sources=["A", "B"]),
        ],
    )
    assert anomaly.round_types == ["eco", "full"]


def test_an_advance_cannot_span_two_round_types() -> None:
    """Advance is grouped by round type, so there is one type."""
    with pytest.raises(ValidationError, match="round types"):
        _anomaly(
            n=2,
            m=4,
            round_types=["eco", "full"],
            rounds=[
                _round(round_no=1),
                _round(round_no=2, round_type="full"),
            ],
        )


def test_the_player_maximum_must_match_the_rounds() -> None:
    """The summary cannot disagree with the rows it was assembled from."""
    with pytest.raises(ValidationError, match="is 5, but the largest"):
        _anomaly(players_max=5)


@pytest.mark.parametrize("share", [-0.01, 1.01])
def test_an_impossible_t_share_is_refused(share: float) -> None:
    with pytest.raises(ValidationError):
        AreaOrientation(map_demo_id="demo", t_share=share, observations=24)


def test_an_orientation_without_observations_is_refused() -> None:
    """Zero observations is not an area but the absence of one."""
    with pytest.raises(ValidationError):
        AreaOrientation(map_demo_id="demo", t_share=0.88, observations=0)


def test_an_unknown_rule_name_is_refused() -> None:
    """The list of rules is contract, not a free string.

    The name was ``stack`` up to Story 2.14. After that it is valid, and the
    test passed for the wrong reason -- the error came from stack's own guards
    and not from the check on the rule name. The name therefore has to be one
    ``ANOMALY_RULES`` does not know and is not going to know.
    """
    with pytest.raises(ValidationError):
        _anomaly(rule="rotate")


def test_an_unknown_map_name_source_is_refused() -> None:
    """The list of sources is shared between two nodes."""
    with pytest.raises(ValidationError):
        _anomaly(map_name_source="not-a-source")


def test_the_map_name_sources_are_the_same_list_for_both_nodes() -> None:
    """Written out twice, a new source would pass in one and fail in the other."""
    assert set(get_args(MapNameSource)) == set(MAP_NAME_SOURCES)


# --- Coverage (AnomalyScan) -----------------------------------------------------


def _scan(**overrides) -> AnomalyScan:
    values: dict[str, object] = {
        "rules": ["ct_advance", "crunch", "stack"],
        "rules_deferred": [],
        "rounds_scanned": 18,
        "crunch_rounds": 9,
        "advance_rounds": 4,
        "stack_rounds": 9,
    }
    values.update(overrides)
    return AnomalyScan(**values)


def test_the_scan_records_what_was_run() -> None:
    scan = _scan()
    assert scan.rules == ["ct_advance", "crunch", "stack"]
    assert scan.rules_deferred == []
    assert scan.demos_without_orientation == []
    assert scan.demos_without_site_groups == []


def test_the_coverage_is_not_optional() -> None:
    """Three figures, and not one of them may be missing.

    A missing key would be read as zero by a pydantic default, that is, a
    blind spot would be read as a measured negative -- exactly what this node
    exists to prevent. ``stack_rounds`` was defaulted for a moment, and this
    test is what keeps it required.
    """
    for missing in ("rounds_scanned", "crunch_rounds", "advance_rounds", "stack_rounds"):
        values = {
            "rules": ["ct_advance", "crunch", "stack"],
            "rounds_scanned": 4,
            "crunch_rounds": 4,
            "advance_rounds": 4,
            "stack_rounds": 4,
        }
        del values[missing]
        with pytest.raises(ValidationError):
            AnomalyScan(**values)


def test_the_stack_coverage_cannot_exceed_the_ct_rounds() -> None:
    """Stack examines CT rounds, so it cannot see more than there are."""
    with pytest.raises(AggregateError, match="larger than the"):
        _scan(crunch_rounds=9, stack_rounds=10)


def test_a_gap_in_the_stack_coverage_must_have_a_named_cause() -> None:
    """The difference comes only from a silenced demo, so it has to be named.

    An unnamed difference would read as a measured negative: the reader would
    see a smaller denominator and nothing would say what fell out of it.
    """
    with pytest.raises(AggregateError, match="recorded as having no site groups"):
        _scan(crunch_rounds=9, stack_rounds=4)
    # The same difference with a named cause is accepted.
    assert (
        _scan(
            crunch_rounds=9,
            stack_rounds=4,
            demos_without_site_groups=["Nuke_vs_a"],
        ).stack_rounds
        == 4
    )


def test_the_scan_refuses_the_same_silenced_demo_twice() -> None:
    """The same demo twice would promise two blind spots out of one."""
    with pytest.raises(ValidationError, match="list of those without site groups"):
        _scan(demos_without_site_groups=["Nuke_vs_a", "Nuke_vs_a"])


def test_the_coverage_numbers_must_be_nested() -> None:
    """CT saving rounds ⊆ CT rounds ⊆ all rounds.

    The wrong order would mean that the coverage promises a rule more rounds
    than the rule can examine.
    """
    with pytest.raises(AggregateError, match="are not nested"):
        _scan(rounds_scanned=4, crunch_rounds=5, advance_rounds=1)
    with pytest.raises(AggregateError, match="are not nested"):
        _scan(rounds_scanned=9, crunch_rounds=4, advance_rounds=5)


def test_the_scan_refuses_an_unknown_rule() -> None:
    """A name ``ANOMALY_RULES`` does not know is not a valid rule to have run.

    Before Story 2.14 the name was ``stack``, which is now implemented. That
    is exactly why the test must not name a rule that **can** one day exist:
    the invalid value here is precisely one that is not in the list and is not
    going to be.
    """
    with pytest.raises(ValidationError):
        _scan(rules=["rotate"])


def test_the_scan_refuses_the_same_rule_twice() -> None:
    with pytest.raises(ValidationError, match="The same rule twice"):
        _scan(rules=["crunch", "crunch"])


def test_the_scan_refuses_the_same_blind_demo_twice() -> None:
    with pytest.raises(
        ValidationError, match="list of those without an orientation"
    ):
        _scan(demos_without_orientation=["a", "a"])


def test_the_scan_needs_at_least_one_rule() -> None:
    """Zero rules is not coverage but the absence of a run."""
    with pytest.raises(ValidationError):
        _scan(rules=[])


# --- Anomalies at the report's level --------------------------------------------


def test_an_anomaly_cannot_name_a_map_that_is_not_in_the_report() -> None:
    """The reader would look for a map section that was never written."""
    with pytest.raises(AggregateError, match="names a map that is not in the report"):
        _report_with_anomalies([_anomaly(map_name="de_train")])


def test_two_anomalies_cannot_share_the_grouping_key() -> None:
    """The same observation twice with different samples is what grouping stops."""
    with pytest.raises(AggregateError, match="same anomaly is in the section twice"):
        _report_with_anomalies([_anomaly(), _anomaly(m=4)])


def test_the_same_area_on_two_rules_is_not_a_duplicate() -> None:
    """The rule is part of the key: advance and crunch are different rows."""
    report = _report_with_anomalies([_anomaly(), _crunch()])
    assert len(report.anomalies) == 2


def test_the_same_area_in_two_site_groups_is_not_a_duplicate() -> None:
    """The group is part of a stack's key since Story 4.4.

    The row's area is the crowd's own now, and a map's two demos can read the
    same area into different groups -- measured, Anubis's ``Middle`` does.
    Those are two observations, and merging them would give one row a group
    that half of its rounds were not in.
    """
    report = _report_with_anomalies(
        [
            _stack(area="Middle", site="A", rounds=[_stack_round("A")]),
            _stack(area="Middle", site="B", rounds=[_stack_round("B")]),
        ]
    )
    assert [(a.area, a.site) for a in report.anomalies] == [
        ("Middle", "A"),
        ("Middle", "B"),
    ]


def test_the_same_area_in_the_same_group_is_still_a_duplicate() -> None:
    """The group widens the key; it does not switch the guard off."""
    with pytest.raises(AggregateError, match="same anomaly is in the section twice"):
        _report_with_anomalies(
            [
                _stack(area="Middle", site="A", rounds=[_stack_round("A")]),
                _stack(area="Middle", site="A", rounds=[_stack_round("A")], m=4),
            ]
        )


def _stack_round(group: str) -> AnomalyRound:
    """One stack round whose crowd stands on ``Middle`` and the group's site."""
    return _round(
        round_no=13 if group == "A" else 14,
        seconds=[15.0],
        players=4,
        alive=5,
        areas=("Middle", SITE_AREAS[group]),
    )


def test_the_same_area_on_two_round_types_is_a_duplicate() -> None:
    """Story 4.5: the round type is no longer part of the advance's key.

    Eco and force into the same area are one habit (the product owner's
    *"sama tapa"*), so two advance rows for one area are the grouping failing
    to do its work -- the same refusal every other rule gets.
    """
    with pytest.raises(AggregateError, match="in the section twice"):
        _report_with_anomalies(
            [
                _anomaly(),
                _anomaly(
                    round_types=["force"],
                    rounds=[_round(round_type="force")],
                ),
            ]
        )


def test_an_advance_may_span_the_save_round_types() -> None:
    """One row, eco and force listed on it."""
    anomaly = _anomaly(
        n=2,
        m=3,
        round_types=["eco", "force"],
        rounds=[_round(round_no=1), _round(round_no=2, round_type="force")],
    )
    assert anomaly.round_types == ["eco", "force"]


def test_an_advance_on_a_full_buy_is_refused() -> None:
    """The advance is a save-round phenomenon; a full buy cannot be on it."""
    with pytest.raises(ValidationError, match="not save rounds"):
        _anomaly(round_types=["full"], rounds=[_round(round_type="full")])


def test_a_stale_report_json_is_validated_the_same_way() -> None:
    """``model_validate`` is a stale file's route, not the constructor.

    Testing the validator only through the constructor would leave open
    exactly the route by which a broken ``report.json`` reaches ``render``.
    """
    report = _report_with_anomalies([_anomaly()])
    data = report.model_dump(mode="json")
    data["anomalies"][0]["n"] = 9
    with pytest.raises(AggregateError, match="number of round rows is 1"):
        Report.model_validate(data)


def test_a_report_without_the_scan_is_refused() -> None:
    """Coverage is required: an empty section must differ from an unrun one."""
    report = _report_with_anomalies([])
    data = report.model_dump(mode="json")
    data.pop("anomaly_scan")
    with pytest.raises(ValidationError):
        Report.model_validate(data)

# --- The match count (Story 4.9) ------------------------------------------------


def _match_position(
    areas: list[AreaDistribution], m: int, matches_m: int
) -> Position:
    return Position(
        sample_kind="time",
        seconds=15.0,
        m=m,
        matches_m=matches_m,
        rounds_missing=0,
        areas=areas,
    )


def _match_round_type(
    positions: list[Position],
    rounds: int,
    matches: int,
    first_contact: list[FirstContactArea] | None = None,
) -> RoundTypeReport:
    """A round type whose only content is its sample points."""
    return RoundTypeReport(
        round_type="pistol",
        sample=_matched_sample(rounds, matches),
        small_sample=True,
        positions=positions,
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(m=0, rounds_unknown=rounds, counts=[]),
        players_armored=ArmoredPlayers(m=0, rounds_unknown=rounds, counts=[]),
        first_contact=first_contact or [],
        deaths=DeathReport(m=0, rounds_missing=rounds),
        record=RoundRecord(wins=0, losses=rounds, unknown=0),
        routes=_pistol_routes(rounds),
        route_patterns=[],
        area_route_patterns=[],
    )


def test_a_sample_cannot_hold_more_matches_than_demos() -> None:
    """A match is counted through its demos, so it cannot outnumber them."""
    with pytest.raises(AggregateError, match="matches from"):
        sample(unknown=4, matches=2).model_copy(update={"matches": 9})
    with pytest.raises(AggregateError, match="matches from"):
        Sample(
            demos=1,
            rounds=4,
            matches=2,
            league=SampleBucket(demos=0, rounds=0),
            other=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=1, rounds=4),
        )


def test_demos_without_a_match_are_refused() -> None:
    """The other direction: every demo is some match's demo."""
    with pytest.raises(AggregateError, match="from no match at all"):
        Sample(
            demos=1,
            rounds=4,
            matches=0,
            league=SampleBucket(demos=0, rounds=0),
            other=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=1, rounds=4),
        )


def test_fewer_demos_than_matches_is_the_ordinary_case() -> None:
    """Two maps of one match: two demos, one match. Not an error."""
    entry = sample(unknown=4, matches=1)
    assert (entry.demos, entry.matches) == (1, 1)
    two_maps = Sample(
        demos=2,
        rounds=4,
        matches=1,
        league=SampleBucket(demos=0, rounds=0),
        other=SampleBucket(demos=0, rounds=0),
        unknown=SampleBucket(demos=2, rounds=4),
    )
    assert (two_maps.demos, two_maps.matches) == (2, 1)


def test_a_bar_cannot_span_more_matches_than_the_sample_point() -> None:
    """An observation cannot be made in more matches than it is measured over."""
    with pytest.raises(AggregateError, match="claims 3 matches"):
        AreaDistribution(
            area="Outside",
            m=4,
            matches_m=2,
            players_dist=[
                PlayersCount(players=1, n=3, matches=3, newest=None),
                PlayersCount(players=0, n=1, matches=1, newest=None),
            ],
        )


def test_a_bar_cannot_span_more_matches_than_its_own_rounds() -> None:
    """Every match in the observation contributes at least one of its rounds."""
    with pytest.raises(AggregateError, match="but claims 3 matches"):
        AreaDistribution(
            area="Outside",
            m=4,
            matches_m=4,
            players_dist=[
                PlayersCount(players=1, n=2, matches=3, newest=None),
                PlayersCount(players=0, n=2, matches=2, newest=None),
            ],
        )


def test_a_sample_point_cannot_hold_more_matches_than_rounds() -> None:
    with pytest.raises(AggregateError, match="matches over"):
        AreaDistribution(
            area="Outside",
            m=2,
            matches_m=3,
            players_dist=[PlayersCount(players=1, n=2, matches=2, newest=None)],
        )


def test_the_areas_of_one_moment_share_the_match_denominator_too() -> None:
    """Two figures from the same moment have to be comparable in both units."""
    with pytest.raises(AggregateError, match="matches, but the sample point"):
        _match_position(
            [
                AreaDistribution(
                    area="Outside",
                    m=2,
                    matches_m=2,
                    players_dist=[
                        PlayersCount(players=1, n=2, matches=2, newest=None)
                    ],
                ),
                AreaDistribution(
                    area="Lobby",
                    m=2,
                    matches_m=1,
                    players_dist=[
                        PlayersCount(players=0, n=2, matches=1, newest=None)
                    ],
                ),
            ],
            m=2,
            matches_m=2,
        )


def _matched_sample(rounds: int, matches: int) -> Sample:
    """One bucket, with the match count stated and enough demos to carry it.

    The demo count follows the matches, because ``Sample`` refuses more
    matches than demos: a fixture about the **row** level must not fail at the
    sample level first.
    """
    return Sample(
        demos=matches,
        rounds=rounds,
        matches=matches,
        league=SampleBucket(demos=0, rounds=0),
        other=SampleBucket(demos=0, rounds=0),
        unknown=SampleBucket(demos=matches, rounds=rounds),
    )


def test_a_line_claiming_more_matches_than_its_group_is_refused() -> None:
    """The acceptance criterion: the heading and the row cannot disagree.

    The round type holds two matches; the sample point claims three. The row
    would print ``3/3 ottelusta`` under a heading saying two, and nothing on
    the page would say which of the two is the measurement.
    """
    position = _match_position(
        [
            AreaDistribution(
                area="Outside",
                m=3,
                matches_m=3,
                players_dist=[PlayersCount(players=1, n=3, matches=3, newest=None)],
            )
        ],
        m=3,
        matches_m=3,
    )
    with pytest.raises(AggregateError, match="the round type holds 2"):
        _match_round_type([position], rounds=3, matches=2)
    # The other direction: the same row under a heading that does hold it.
    assert _match_round_type([position], rounds=3, matches=3).positions


def test_a_first_contact_row_claiming_more_matches_than_its_group_is_refused() -> None:
    """The same rule for the report's other presence list."""
    areas = [
        FirstContactArea(
            area="Banana", n=3, m=3, matches=3, matches_m=3, newest=True
        )
    ]
    with pytest.raises(AggregateError, match="covers 3 matches"):
        _match_round_type([], rounds=3, matches=2, first_contact=areas)
    assert _match_round_type(
        [], rounds=3, matches=3, first_contact=areas
    ).first_contact


def test_a_first_contact_row_cannot_exceed_its_own_match_sample() -> None:
    with pytest.raises(AggregateError, match="appears in 3 matches"):
        FirstContactArea(
            area="Banana", n=3, m=3, matches=3, matches_m=2, newest=None
        )


def test_a_first_contact_denominator_cannot_exceed_its_rounds() -> None:
    """Every match contributes at least one round to the presence list.

    **One of two raises this class carried with no test of its own**, found
    in the Story 4.9 verification review: removing either of them
    individually left the whole suite green, while removing all three at once
    reddened one test -- which made the block look covered. The three are now
    checked one at a time.
    """
    with pytest.raises(AggregateError, match="a sample of 4 matches over 3"):
        FirstContactArea(
            area="Banana", n=3, m=3, matches=3, matches_m=4, newest=None
        )


def test_a_first_contact_row_cannot_span_more_matches_than_rounds() -> None:
    """The other one: a match in the observation brought one of its rounds."""
    with pytest.raises(AggregateError, match="on 2 rounds but in 3 matches"):
        FirstContactArea(
            area="Banana", n=2, m=4, matches=3, matches_m=4, newest=None
        )


def _side_with_matches(rounds: int, matches: int, group: int) -> SideReport:
    """A side claiming ``matches`` over one round type claiming ``group``."""
    return SideReport(
        side="T",
        sample=_matched_sample(rounds, matches),
        round_types=[_match_round_type([], rounds=rounds, matches=group)],
    )


def test_the_match_bounds_are_checked_at_the_side_level_too() -> None:
    """The side's own call site, which nothing reached.

    **Measured in the Story 4.9 verification review**: deleting the
    ``_check_matches_are_bounded`` call from :class:`SideReport` was green,
    and so was deleting it from :class:`MapReport`, because the report-level
    fixtures build maps with ``sides=[]`` and never descend. Both inner call
    sites now have a test of their own.
    """
    with pytest.raises(AggregateError, match="at level side claims 1 matches"):
        SideReport(
            side="T",
            sample=_matched_sample(3, 1),
            round_types=[_match_round_type([], rounds=3, matches=2)],
        )


def test_the_match_bounds_are_checked_at_the_map_level_too() -> None:
    """The map's call site: its sides cannot hold more than it claims."""
    side = _side_with_matches(rounds=3, matches=2, group=2)
    with pytest.raises(AggregateError, match="at level map claims 1 matches"):
        MapReport(
            map_name="de_nuke",
            places=[],
            map_name_source="map_demo_id",
            played_maps=hand_imported("a-0"),
            sample=_matched_sample(3, 1),
            sides=[side],
        )


def _map_with_matches(
    map_name: str, demo_ids: list[str], rounds: int, matches: int
) -> MapReport:
    """A map whose demo and match counts are both stated.

    :func:`_map_with_bucketed_demo` is one demo and one match; the bounds
    between the report and its maps cannot be built from it, because they are
    about a map that holds more than one of either.
    """
    map_sample = Sample(
        demos=len(demo_ids),
        rounds=rounds,
        matches=matches,
        league=SampleBucket(demos=0, rounds=0),
        other=SampleBucket(demos=0, rounds=0),
        unknown=SampleBucket(demos=len(demo_ids), rounds=rounds),
    )
    return MapReport(
        map_name=map_name,
        places=[],
        map_name_source="map_demo_id",
        played_maps=hand_imported(*demo_ids),
        sample=map_sample,
        sides=[],
    )


def _report_with_maps(
    demos: int, rounds: int, matches: int, maps: list[MapReport]
) -> Report:
    summary = Sample(
        demos=demos,
        rounds=rounds,
        matches=matches,
        league=SampleBucket(demos=0, rounds=0),
        other=SampleBucket(demos=0, rounds=0),
        unknown=SampleBucket(demos=demos, rounds=rounds),
    )
    return Report(
        generated_at=datetime(2026, 8, 30, tzinfo=UTC),
        team=team(),
        sample=summary,
        roster_sample=RosterSample(
            demos=demos,
            rounds=rounds,
            full=SampleBucket(demos=0, rounds=0),
            partial=SampleBucket(demos=0, rounds=0),
            unknown=SampleBucket(demos=demos, rounds=rounds),
        ),
        anomaly_scan=scan(),
        maps=maps,
    )


def test_the_report_cannot_hold_fewer_matches_than_its_busiest_map() -> None:
    """Every map's matches are the report's own."""
    maps = [_map_with_matches("de_nuke", ["a-0", "b-0"], 0, 2)]
    with pytest.raises(AggregateError, match="but one map alone holds"):
        _report_with_maps(demos=2, rounds=0, matches=1, maps=maps)


def test_a_hand_edited_report_cannot_invent_a_match_the_maps_do_not_hold() -> None:
    """A match reaches the report only through a map.

    **This pins the bound and not a defence against the demo count**, and the
    difference was measured rather than argued. The obvious reading -- that a
    report whose match count was taken from the demos breaks the upper bound
    -- is false: :func:`_check_demos_add_up` is an equality, so the maps'
    demos always sum to the report's, and applying the substitution to the
    maps as well lands on the bound exactly. Measured 2026-09-24 on this very
    fixture: with the maps at ``matches = 2`` and ``matches = 1`` and the
    report at 3, ``2 <= 3 <= 3`` passes. The earlier version of this test
    applied the mistake to the report only, left the maps correct, and its
    name claimed the catch.

    What the bound really guards is a ``report.json`` edited by hand, and that
    is what this builds: three matches claimed over maps that hold one each.
    """
    maps = [
        _map_with_matches("de_nuke", ["a-0", "a-1"], 0, 1),
        _map_with_matches("de_dust2", ["b-0"], 0, 1),
    ]
    with pytest.raises(AggregateError, match="but the map levels hold"):
        _report_with_maps(demos=3, rounds=0, matches=3, maps=maps)


def test_the_bounds_do_not_see_a_match_count_taken_from_the_demos() -> None:
    """The measured negative, written down so the claim cannot come back.

    Substituting the demo count for the match count **uniformly** -- which is
    what the mistake would look like, because one function fills every level
    -- passes both bounds on the real archive's own numbers: the report's 8
    demos against maps of 4, 3 and 1 demos, where ``4 <= 8 <= 8``. The upper
    bound is an equality there, and it always is, because the demos sum by an
    equality of their own.

    This test exists because two docstrings and a test name once said the
    opposite. It asserts the **acceptance**, so it fails the moment anyone
    makes the bound stronger without re-reading the reason -- at which point
    the honest paragraphs in ``report.py`` have to be rewritten too.
    """
    maps = [
        _map_with_matches("de_nuke", [f"m{n}-1" for n in range(4)], 0, 4),
        _map_with_matches("de_dust2", [f"m{n}-0" for n in range(3)], 0, 3),
        _map_with_matches("de_inferno", ["m3-0"], 0, 1),
    ]
    wrong = _report_with_maps(demos=8, rounds=0, matches=8, maps=maps)
    assert wrong.sample.matches == 8
    assert sum(m.sample.matches for m in wrong.maps) == 8


def test_the_real_archives_shape_is_accepted() -> None:
    """The measured shape passes, and a **sum** written here would refuse it.

    Measured 2026-09-24: the scouted team's report is 8 demos and 4 matches,
    and its maps hold 4, 3 and 1 matches. The maps' matches add up to 8, so
    the rule that works for demos (:func:`_check_demos_add_up`, an equality)
    would reject the real archive on its first run. That is the whole reason
    the match check is two inequalities.

    The lower bound is **touched** here and not cleared: the report holds 4
    and its busiest map holds 4, which is the ordinary case whenever one map
    carries every match. Only the upper bound has slack -- and
    :func:`test_the_bounds_do_not_see_a_match_count_taken_from_the_demos`
    is what that slack costs.
    """
    maps = [
        _map_with_matches("de_nuke", [f"m{n}-1" for n in range(4)], 0, 4),
        _map_with_matches("de_dust2", [f"m{n}-0" for n in range(3)], 0, 3),
        _map_with_matches("de_inferno", ["m3-0"], 0, 1),
    ]
    report = _report_with_maps(demos=8, rounds=0, matches=4, maps=maps)
    assert report.sample.matches == 4
    assert [m.sample.matches for m in report.maps] == [4, 3, 1]
    assert sum(m.sample.matches for m in report.maps) == 8


def test_the_recency_mark_has_three_states_and_not_two() -> None:
    """``null`` is "the order is not known" and not "the newest is absent".

    The difference is the whole reason the field is nullable: a report built
    from hand-imported demos has no match index behind it, and a ``False``
    there would tell the reader that the observation stopped -- which nobody
    measured.
    """
    for mark in (True, False, None):
        bar = PlayersCount(players=1, n=2, matches=1, newest=mark)
        assert bar.newest is mark


# --- Who and when: the map's own demo list (Story 4.10) -------------------------


def _sideless_sample(demos: int) -> Sample:
    """A map-level sample with no rounds, for the map's own list checks.

    ``sample()`` above counts one demo per bucket that has rounds, so it
    cannot state a demo count of its own; and a map with sides would have to
    carry rounds that add up. The checks below are about the played-map list
    and nothing else, so the map is sideless and the rounds are zero.
    """
    return Sample(
        demos=demos,
        rounds=0,
        matches=demos,
        league=SampleBucket(demos=0, rounds=0),
        other=SampleBucket(demos=0, rounds=0),
        unknown=SampleBucket(demos=demos, rounds=0),
    )


def test_a_demo_outside_the_index_cannot_carry_a_date_or_an_opponent() -> None:
    """Both values come from the index, so a row outside it has neither.

    The failure this refuses is the one the story exists to prevent: a file
    name like ``Nuke_vs_imuaijat`` looks as though it held an opponent, and a
    caller that read one out of it would produce exactly this row. The report
    would then state a claim nothing can check.

    Each value is refused on its own, because a guard that only fired when
    both were present would pass the half-done version of the same mistake.
    """
    for kwargs in (
        {"played_on": date(2026, 9, 20), "opponent": None},
        {"played_on": None, "opponent": "Teekkarit"},
        {"played_on": date(2026, 9, 20), "opponent": "Teekkarit"},
    ):
        with pytest.raises(AggregateError, match="match index"):
            PlayedMap(map_demo_id="Nuke_vs_a", indexed=False, **kwargs)


def test_an_indexed_demo_may_carry_neither_value() -> None:
    """The state the guard above must not catch.

    "The index holds this match and says neither when nor against whom" is a
    real reading -- a match with no finish time whose entry is malformed --
    and it is a different statement from "the match is not in the index".
    """
    entry = PlayedMap(
        map_demo_id="Nuke_vs_a", indexed=True, played_on=None, opponent=None
    )
    assert entry.indexed
    assert entry.played_on is None
    assert entry.opponent is None


def test_an_empty_opponent_name_is_no_name_at_all() -> None:
    """A blank is not a team, and rendered it would read as one.

    The same rule as :meth:`RosterEntry._empty_is_not_a_name` one level up,
    and the report leans on it: the row prints the absence in words, and it
    can only do that if the absence is ``None`` and not ``"   "``.
    """
    entry = PlayedMap(
        map_demo_id="a-0", indexed=True, played_on=None, opponent="   "
    )
    assert entry.opponent is None


def test_a_map_cannot_list_the_same_demo_twice() -> None:
    """A repeat is a played map the reader is shown twice.

    The demo count would still be right -- four rows, four demos -- so the
    check beside it passes the file. What the reader sees is one evening
    listed as two, and the map's sample looks wider than it is.
    """
    with pytest.raises(AggregateError, match="more than once"):
        MapReport(
            map_name="de_nuke",
            places=[],
            map_name_source="map_demo_id",
            played_maps=hand_imported("Nuke_vs_a", "Nuke_vs_a"),
            sample=_sideless_sample(2),
            sides=[],
        )


def test_the_demo_ids_are_derived_from_the_played_maps_and_not_stored() -> None:
    """One list in the file, two readings of it.

    ``map_demo_ids`` was a field until Story 4.10 and is now a property. Kept
    as a field beside ``played_maps`` it would be the same ids written twice
    into ``report.json`` with nothing holding them to each other -- the
    two-copies drift this codebase refuses elsewhere. The order is the
    played-map list's, so the traceability chapter and the map chapter cannot
    print the demos in two different orders.
    """
    entry = MapReport(
        map_name="de_nuke",
        places=[],
        map_name_source="map_demo_id",
        played_maps=hand_imported("Nuke_vs_b", "Nuke_vs_a"),
        sample=_sideless_sample(2),
        sides=[],
    )
    written = entry.model_dump(mode="json")
    assert entry.map_demo_ids == ["Nuke_vs_b", "Nuke_vs_a"]
    assert "map_demo_ids" not in written
    assert [row["map_demo_id"] for row in written["played_maps"]] == [
        "Nuke_vs_b",
        "Nuke_vs_a",
    ]


def test_an_old_report_that_lists_demo_ids_is_refused() -> None:
    """The 12.0.0 spelling does not quietly validate as the current one.

    ``extra="forbid"`` is what does it, and the assertion is here rather than
    left to the schema-version test because the two say different things: that
    one asks whether the version rose, this one that the **field name** cannot
    come back without the list coming with it.
    """
    with pytest.raises(ValidationError):
        MapReport.model_validate(
            {
                "map_name": "de_nuke",
                "map_name_source": "map_demo_id",
                "map_demo_ids": ["Nuke_vs_a"],
                "sample": _sideless_sample(1).model_dump(mode="json"),
                "sides": [],
            }
        )


def test_a_map_whose_list_is_short_is_refused_as_before() -> None:
    """The count check survived the field's replacement.

    It was ``sample.demos != len(map_demo_ids)`` and is now the same check
    over ``played_maps``. Without this the replacement could have dropped it
    in silence -- the model would still build, and a map would be free to
    list two of its four demos.
    """
    with pytest.raises(AggregateError, match="claims a sample of"):
        MapReport(
            map_name="de_nuke",
            places=[],
            map_name_source="map_demo_id",
            played_maps=hand_imported("Nuke_vs_a"),
            sample=_sideless_sample(2),
            sides=[],
        )


def test_a_map_states_whether_its_order_is_known() -> None:
    """All or nothing, because one unplaced demo unsettles the rest.

    With a dateless row among them the list is not newest first, and the
    heading the report writes over it must not say that it is. The rule is
    :func:`~pappascout.domain.aggregate.newest_match`'s, and the reason is the
    same: the newest of the placed ones may or may not be the newest of all.
    """
    dated = [
        PlayedMap(
            map_demo_id="a-0",
            indexed=True,
            played_on=date(2026, 9, 20),
            opponent="Teekkarit",
        ),
        PlayedMap(
            map_demo_id="b-0",
            indexed=True,
            played_on=date(2026, 8, 30),
            opponent="Teekkarit",
        ),
    ]
    both = MapReport(
        map_name="de_nuke",
        places=[],
        map_name_source="map_demo_id",
        played_maps=dated,
        sample=_sideless_sample(2),
        sides=[],
    )
    assert both.every_demo_is_placed

    mixed = MapReport(
        map_name="de_nuke",
        places=[],
        map_name_source="map_demo_id",
        played_maps=[*dated, *hand_imported("Nuke_vs_hand")],
        sample=_sideless_sample(3),
        sides=[],
    )
    assert not mixed.every_demo_is_placed


def test_every_recorded_schema_change_is_its_own() -> None:
    """No version's entry repeats another's path.

    An entry may be empty only for a version the data file lists in
    ``meaning_only`` with its reason (:data:`MEANING_ONLY`; 20.0.0 is the
    first): a rise that made nothing required, refused through the stages'
    version gate instead
    (:func:`test_the_version_gate_refuses_every_version_but_its_own`). Any
    other empty entry fails, and that list is the only thing that catches
    an entry emptied by mistake.

    **What this catches**: the realistic drift, which is the next story
    copying the previous version's entry forward and leaving the fixture
    building a difference that is not its own. A repeated path is that
    mistake in its only visible form.

    **What it does not catch, stated because the guard would otherwise read
    as stronger than it is.** Nothing in this repository holds the *previous*
    model, so nothing can check that an entry names the field **that version**
    made required rather than some other required field. Measured
    2026-09-25: changing 13.0.0's entry to ``maps[].sample`` -- an older
    version's field, still required -- leaves
    :func:`test_the_schema_version_says_the_structure_changed` green, because
    removing any required field makes the document invalid.

    Closing that would take a recorded previous-version document to validate
    against, which is a fixture the repository does not have and a decision
    bigger than this story. What the data file does buy is the half that was
    measured broken: a version rise with **no** entry raises ``KeyError``
    instead of leaving the fixture silently building the story-before-last's
    difference.
    """
    entries = SCHEMA_CHANGES
    assert entries, "the data file records no version at all"
    seen: dict[str, str] = {}
    for version, paths in entries.items():
        assert paths or version in MEANING_ONLY, (
            f"{version} records no path, so its fixture removes nothing, and "
            "it is not listed in meaning_only."
        )
        for path in paths:
            assert path not in seen, (
                f"{version} names {path!r}, which {seen[path]} already claims. "
                "A path belongs to the one version that made it required; a "
                "repeat means an entry was copied forward instead of written."
            )
            seen[path] = version
    for version, reason in MEANING_ONLY.items():
        assert entries.get(version) == [] and reason, (
            f"meaning_only lists {version}, which needs an empty entry and a "
            "reason."
        )
    assert REPORT_SCHEMA_VERSION in entries, (
        f"The current schema {REPORT_SCHEMA_VERSION} has no entry in "
        "tests/data/schema_changes.json, so the fixture has nothing to build "
        "the previous version's shape from."
    )


# --- The pistol round's route (Story 4.11) --------------------------------------


def _pistol_block(routes: list[RoundRoute], rounds: int = 1) -> RoundTypeReport:
    """A pistol block carrying exactly the routes given."""
    return RoundTypeReport(
        round_type=ROUTE_ROUND_TYPE,
        sample=sample(unknown=rounds),
        small_sample=True,
        positions=[],
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
        players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
        first_contact=[],
        deaths=DeathReport(m=0, rounds_missing=rounds),
        record=RoundRecord(wins=0, losses=rounds, unknown=0),
        routes=routes,
        route_patterns=[],
        area_route_patterns=[],
    )


def test_the_round_type_report_requires_its_routes() -> None:
    """No default for the route list: empty would read as a measurement.

    The same grounds as the deaths, the armour and the record, with one edge
    of its own. An empty list **is** an observation here -- on the pistol
    type it says "not one of these rounds reached a sample point", which is
    a real state a round settled in five seconds produces -- so a default
    would render every report written before this schema as a block of
    rounds that ended before they began.
    """
    with pytest.raises(ValidationError, match="routes"):
        RoundTypeReport(
            round_type=ROUTE_ROUND_TYPE,
            sample=sample(unknown=1),
            small_sample=True,
            positions=[],
            utility=[],
            utility_counts=[],
            players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
            players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
            first_contact=[],
            deaths=DeathReport(m=0, rounds_missing=1),
            record=RoundRecord(wins=0, losses=1, unknown=0),
            route_patterns=[],
            area_route_patterns=[],
        )


def test_only_the_pistol_type_may_carry_routes() -> None:
    """The story's scope, in the model and not only in the builder.

    The other buy classes hold many rounds per match; a per-round block for
    each would not be a summary of anything, and the aggregation that would
    make one has not been designed.
    """
    with pytest.raises(AggregateError, match="only pistol reports them"):
        RoundTypeReport(
            round_type="eco",
            sample=sample(unknown=1),
            small_sample=True,
            positions=[],
            utility=[],
            utility_counts=[],
            players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
            players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
            first_contact=[],
            deaths=DeathReport(m=0, rounds_missing=1),
            record=RoundRecord(wins=0, losses=1, unknown=0),
            routes=[RoundRoute(map_demo_id="Nuke_vs_a", round_no=1, won=True)],
            route_patterns=[],
            area_route_patterns=[],
        )


def test_a_default_block_has_patterns_and_no_trees() -> None:
    """Story 4.22, decision 3, in the model: the default carries route
    patterns since 21.0.0 and still no per-round routes -- the guard the
    report's layout rests on, as a default block has too many rounds for a
    tree each."""
    block = _save_block([_pattern()], round_type="full").model_dump()
    assert block["route_patterns"]
    block["routes"] = [
        RoundRoute(map_demo_id="d0", round_no=n, won=False).model_dump()
        for n in range(1, block["sample"]["rounds"] + 1)
    ]
    with pytest.raises(AggregateError, match="only pistol reports them"):
        RoundTypeReport.model_validate(block)


def test_a_block_lists_one_route_for_every_round_of_its_sample() -> None:
    """A round missing from the list is a round the reader never sees.

    The heading goes on counting it, so the two would contradict each other
    with nothing on the page to say which is the measurement. Both
    directions are refused, because a list **longer** than the sample is the
    same disagreement the other way up.
    """
    with pytest.raises(AggregateError, match="but its sample is 2 rounds"):
        _pistol_block(_pistol_routes(1), rounds=2)
    with pytest.raises(AggregateError, match="but its sample is 1 rounds"):
        _pistol_block(_pistol_routes(2), rounds=1)


def test_a_block_does_not_list_the_same_round_twice() -> None:
    """The count check passes a list of two rows naming one round.

    Rendered, the reader would see one round played twice against the same
    opponent -- the fault :meth:`MapReport._check_each_demo_is_listed_once`
    refuses one level up, and it matters here for the same reason: the rows
    are printed.
    """
    twice = [
        RoundRoute(map_demo_id="Nuke_vs_a", round_no=1, won=True),
        RoundRoute(map_demo_id="Nuke_vs_a", round_no=1, won=False),
    ]
    with pytest.raises(AggregateError, match="the same round more than once"):
        _pistol_block(twice, rounds=2)


def test_a_route_step_refuses_a_moment_that_is_not_a_number_of_seconds() -> None:
    """``nan``, ``inf`` and a negative second, the three
    :func:`_check_seconds` refuses.

    The report would otherwise print ``nan s`` beside a death, and a reader
    cannot interpret that at all. Negative points into freezetime, where
    nobody has moved yet.
    """
    for value in (float("nan"), float("inf"), -1.0):
        with pytest.raises(ValidationError):
            RouteStep(fate="seen", seconds=value, area="Ramp", flag=None, players=1)


def test_two_branches_of_one_round_may_share_a_moment() -> None:
    """Uniqueness is **not** one of the conditions, and deliberately so.

    A division at 30 s produces parts that all read 30.0. The round type's
    sample point list forbids a repeat because there the same moment is one
    observation; here it is one moment observed of several groups.
    """
    step = RouteStep(
        fate="seen",
        seconds=15.0,
        area="Control",
        flag=None,
        players=2,
        steps=[
            RouteStep(fate="seen", seconds=30.0, area="Ramp", flag=None, players=1),
            RouteStep(fate="seen", seconds=30.0, area="Hell", flag=None, players=1),
        ],
    )
    assert [child.seconds for child in step.steps] == [30.0, 30.0]


def test_a_player_the_sample_lost_is_given_no_place() -> None:
    """``gone`` names no area.

    The step exists **because** the sample holds no position for those
    players at this moment; an area on it would put them somewhere the
    archive does not.
    """
    with pytest.raises(AggregateError, match="holds no position"):
        RouteStep(fate="gone", seconds=30.0, area="Ramp", flag=None, players=1)


def test_a_player_the_sample_lost_may_still_be_observed_again() -> None:
    """``gone`` **may** carry steps: the model states what it forbids and
    this is not among it.

    Story 4.11 needed the permission, because its tree followed a player the
    sample lost and found again. Since Story 4.13 ``aggregate`` builds no
    such step -- a gap in a player's rows is not a step of the compressed
    path -- but a model that forbade it would claim a rule nothing requires.
    ``died`` is the case that really is for ever and stays terminal, which
    is why the two are separate validators rather than one.
    """
    step = RouteStep(
        fate="gone",
        seconds=30.0,
        area=None,
        flag=None,
        players=1,
        steps=[RouteStep(fate="seen", seconds=45.0, area="Ramp", flag=None, players=1)],
    )
    assert [child.area for child in step.steps] == ["Ramp"]


def test_a_player_the_sample_lost_carries_no_flag() -> None:
    """A flag says why a name may not be the product owner's word; a
    ``gone`` step has no name for it to be about (Story 4.13)."""
    with pytest.raises(AggregateError, match="with the flag 'coarse'"):
        RouteStep(fate="gone", seconds=30.0, area=None, flag="coarse", players=1)


def test_a_route_step_must_say_whether_its_name_is_flagged() -> None:
    """The flag is required, for :data:`REPORT_SCHEMA_VERSION`'s 16.0.0
    reason: a 15.0.0 step's ``Control`` is a game area, and a default would
    read it as an unflagged callout -- which on Nuke is a different room."""
    with pytest.raises(ValidationError, match="flag"):
        RouteStep.model_validate(
            {"fate": "seen", "seconds": 6.0, "area": "Control", "players": 1}
        )


@pytest.mark.parametrize(
    "flag",
    ["coarse", "inferred", "coarse_inferred", "no_callout", "no_table", None],
)
def test_every_flag_the_route_knows_is_accepted(flag: str | None) -> None:
    step = RouteStep(fate="seen", seconds=6.0, area="x", flag=flag, players=1)
    assert step.flag == flag


def test_a_flag_the_route_does_not_know_is_refused() -> None:
    with pytest.raises(ValidationError):
        RouteStep(fate="seen", seconds=6.0, area="x", flag="guess", players=1)


def test_an_alternation_names_two_different_places() -> None:
    """``alternates_with`` is the second place of a back-and-forth: it needs
    a ``seen`` step, a place other than the first, and a flag only with a
    place (Story 4.13 review)."""
    ok = RouteStep(
        fate="seen", seconds=6.0, area="main", flag=None,
        alternates_with="outside", alternates_flag="coarse", players=1,
    )
    assert ok.alternates_with == "outside"
    with pytest.raises(AggregateError, match="and itself"):
        RouteStep(
            fate="seen", seconds=6.0, area="main", flag=None,
            alternates_with="main", players=1,
        )
    with pytest.raises(AggregateError, match="alternates although"):
        RouteStep(
            fate="died", seconds=6.0, area="main", flag=None,
            alternates_with="outside", players=1,
        )
    with pytest.raises(AggregateError, match="does not name"):
        RouteStep(
            fate="seen", seconds=6.0, area="main", flag=None,
            alternates_flag="coarse", players=1,
        )


def test_a_death_ends_its_branch() -> None:
    """A step after a death would show the reader a dead player moving."""
    with pytest.raises(AggregateError, match="follows them to another"):
        RouteStep(
            fate="died",
            seconds=27.0,
            area="Mini",
            flag=None,
            players=1,
            steps=[RouteStep(
                fate="seen",
                seconds=45.0,
                area="Ramp",
                flag=None,
                players=1,
            )],
        )


def test_the_parts_of_a_group_are_the_whole_of_it() -> None:
    """The route's only arithmetic, and the one thing that fails in silence.

    A player dropped between two sample points leaves every row internally
    plausible and the chain quietly narrower than the team was -- there is
    no total on the page to notice it against.
    """
    with pytest.raises(AggregateError, match="parts holding 3 between them"):
        RouteStep(
            fate="seen",
            seconds=15.0,
            area="Control",
            flag=None,
            players=4,
            steps=[
                RouteStep(fate="seen", seconds=30.0, area="Ramp", flag=None, players=2),
                RouteStep(fate="seen", seconds=30.0, area="Hell", flag=None, players=1),
            ],
        )


def test_a_group_holds_at_least_one_player() -> None:
    """A part with nobody in it is not a part; it is a row about nothing."""
    with pytest.raises(ValidationError):
        RouteStep(fate="seen", seconds=15.0, area="Control", flag=None, players=0)


def test_a_round_route_carries_its_starts_and_no_total_beside_them() -> None:
    """The deleted property stays deleted.

    A ``players`` property summing :attr:`RoundRoute.steps` was written and
    removed inside the same story: nothing in ``render`` read it, its only
    reference anywhere was the test asserting it, and the docstring
    justifying it was wrong -- it named the archive's nine-row round as the
    case that breaks a five-player assumption, and that round is a ``full``
    buy from which no route is ever built. The total is one ``sum`` away for
    whoever needs it; a value nobody reads is a value whose justification
    nobody re-measures.
    """
    route = RoundRoute(
        map_demo_id="Nuke_vs_a",
        round_no=1,
        won=True,
        steps=[
            RouteStep(fate="seen", seconds=6.0, area="Outside", flag=None, players=3),
            RouteStep(fate="seen", seconds=6.0, area="TSpawn", flag=None, players=1),
        ],
    )
    assert "players" not in route.model_dump()
    assert not hasattr(route, "players")


def test_an_unread_outcome_is_a_state_and_not_a_missing_value() -> None:
    """``won`` is nullable, and ``None`` must not be read as a defeat.

    :func:`record_for`'s rule, at the level of one round: the column is
    nullable in the classified table, so an unread outcome is a gap in the
    recording. The field is **required** all the same -- the absence has to
    be written down, not omitted.
    """
    assert RoundRoute(map_demo_id="d", round_no=1, won=None).won is None
    with pytest.raises(ValidationError, match="won"):
        RoundRoute(map_demo_id="d", round_no=1)


def test_a_14_report_with_round_level_sources_is_refused() -> None:
    """15.0.0's removed field (Story 4.5): the round no longer carries a
    ``sources`` list, and a 14.0.0 file that does is refused by
    ``extra="forbid"`` rather than having its union read as simultaneous."""
    with pytest.raises(ValidationError, match="sources"):
        AnomalyRound(
            map_demo_id="demo",
            round_no=3,
            round_type="eco",
            points=[_point(sources=["A", "B"])],
            sources=["A", "B"],
        )


def test_a_rounds_directions_may_exceed_one_moments_crowd() -> None:
    """The dense-grid state, on the model: two moments of two players each,
    four directions over the round. Valid, because no single moment claims
    more directions than it had players; the round's list is derived."""
    entry = _round(
        points=[
            _point(27.0, 2, sources=["Middle", "OutsideLong"]),
            _point(30.0, 2, sources=["MidDoors", "Ruins"]),
        ]
    )
    assert entry.sources == ["MidDoors", "Middle", "OutsideLong", "Ruins"]
    with pytest.raises(ValidationError, match="Every direction needs"):
        _point(27.0, 2, sources=["A", "B", "C"])


def test_unsorted_point_sources_are_refused() -> None:
    """The fourth case of a point's directions (review round 1): out of
    alphabetical order."""
    with pytest.raises(ValidationError, match="not in alphabetical order"):
        _point(sources=["B", "A"])


# --- The save rounds' route patterns (Story 4.14) ------------------------------


def _pattern(
    demos: Sequence[str] = ("d0", "d0"), *, rounds: Sequence[int] | None = None
) -> RoutePattern:
    numbers = list(rounds) if rounds is not None else list(range(1, len(demos) + 1))
    return RoutePattern(
        path=[RoutePlace(area="outside", flag="coarse")],
        stayed=True,
        rounds=[
            RoutePatternRound(map_demo_id=demo, round_no=no, players=2)
            for demo, no in zip(demos, numbers, strict=True)
        ],
        newest=None,
    )


def _save_block(
    patterns: list[RoutePattern],
    *,
    round_type: str = "force",
    rounds: int = 3,
    matches: int | None = None,
    area: list[RoutePattern] | None = None,
) -> RoundTypeReport:
    return RoundTypeReport(
        round_type=round_type,
        sample=sample(unknown=rounds, matches=matches),
        small_sample=False,
        positions=[],
        utility=[],
        utility_counts=[],
        players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
        players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
        first_contact=[],
        deaths=DeathReport(m=0, rounds_missing=rounds),
        record=RoundRecord(wins=0, losses=rounds, unknown=0),
        routes=(
            [
                RoundRoute(map_demo_id="d0", round_no=n, won=False)
                for n in range(1, rounds + 1)
            ]
            if round_type == ROUTE_ROUND_TYPE
            else []
        ),
        route_patterns=patterns,
        area_route_patterns=area or [],
    )


def test_the_round_type_report_requires_its_route_patterns() -> None:
    """No default: an empty list is an observation (*nothing recurred*), and
    a 16.0.0 file defaulted to it would read as blocks sharing no route.

    The area level's list (Story 4.32) is given, and the match is anchored
    at the line start: ``route_patterns`` is a substring of
    ``area_route_patterns``, so an unanchored match would pass on the other
    field's absence."""
    with pytest.raises(ValidationError, match=r"(?m)^route_patterns$"):
        RoundTypeReport(
            round_type="force",
            sample=sample(unknown=1),
            small_sample=True,
            positions=[],
            utility=[],
            utility_counts=[],
            players_armed=ArmedPlayers(m=0, rounds_unknown=0, counts=[]),
            players_armored=ArmoredPlayers(m=0, rounds_unknown=0, counts=[]),
            first_contact=[],
            deaths=DeathReport(m=0, rounds_missing=1),
            record=RoundRecord(wins=0, losses=1, unknown=0),
            routes=[],
            area_route_patterns=[],
        )


def test_the_round_type_report_requires_its_area_route_patterns() -> None:
    """Story 4.32, schema 24.0.0: the area level's list has no default
    either -- empty says *nothing recurred at the area level*, which a 23.0.0
    file, built before the level existed, never observed."""
    block = _save_block([]).model_dump()
    del block["area_route_patterns"]
    with pytest.raises(ValidationError, match=r"(?m)^area_route_patterns$"):
        RoundTypeReport.model_validate(block)


def test_the_area_levels_patterns_answer_to_the_blocks_rules() -> None:
    """Story 4.32: an area-level pattern is a path over the same rounds, so
    it is refused on a type that reports none and when it is larger than the
    block, as a fine one is -- and the message names the list that broke
    the rule, so a reader is not sent to the fine patterns for it."""
    with pytest.raises(
        AggregateError, match="route patterns in area_route_patterns, but only"
    ):
        _save_block([], round_type="ot", area=[_pattern()])
    with pytest.raises(
        AggregateError, match=r"(?s)pattern in area_route_patterns of .*exceed"
    ):
        _save_block([], rounds=1, area=[_pattern()])
    with pytest.raises(
        AggregateError, match=r"(?s)pattern in route_patterns of .*exceed"
    ):
        _save_block([_pattern()], rounds=1)


def test_only_the_pattern_types_may_carry_route_patterns() -> None:
    """The scope, in the model: eco, force and half (Story 4.14), the
    pistol beside its own rows (Story 4.19) and the default (Story 4.22);
    overtime and an anomaly, refused."""
    for name in ROUTE_PATTERN_ROUND_TYPES:
        assert _save_block([_pattern()], round_type=name).route_patterns
    assert _save_block([_pattern()], round_type=ROUTE_ROUND_TYPE).routes
    for name in ("ot", "anomaly"):
        with pytest.raises(
            AggregateError,
            match="route patterns in route_patterns, but only pistol, .*, full",
        ):
            _save_block([_pattern()], round_type=name)


def test_the_pattern_round_types_are_the_pistol_the_saving_ones_and_full() -> None:
    """Two existing names and the default, and not a second copy of either."""
    assert ROUTE_PATTERN_ROUND_TYPES == (
        ROUTE_ROUND_TYPE,
        *SAVING_ROUND_TYPES,
        "full",
    )


def test_a_pattern_taken_in_more_rounds_than_the_block_is_refused() -> None:
    """``n/m kierroksesta`` with ``n > m`` is a share over one."""
    with pytest.raises(AggregateError, match="taken in 3 rounds"):
        _save_block([_pattern(("d0", "d0", "d0"))], rounds=2)


def test_a_pattern_from_more_matches_than_the_block_is_refused() -> None:
    """The same bound in matches: two matches under a one-match block."""
    with pytest.raises(AggregateError, match="of 2 matches"):
        _save_block([_pattern(("d0", "d1"))], rounds=3, matches=1)


def test_a_pattern_counts_two_maps_of_one_match_as_one() -> None:
    """``matches`` is derived through ``match_of``, as every match count."""
    match = "1-4c98a93e-19da-4baa-8633-f0f8d2e9a809"
    assert _pattern((f"{match}-0", f"{match}-1")).matches == 1
    assert _pattern(("d0", "d1")).matches == 2
    assert _pattern(("d0", "d1")).n == 2


def test_a_pattern_of_one_round_is_refused() -> None:
    """One round is not a recurrence."""
    with pytest.raises(ValidationError, match="rounds"):
        _pattern(("d0",))


def test_a_pattern_listing_a_round_twice_is_refused() -> None:
    """A repeated round would state a recurrence that did not happen."""
    with pytest.raises(AggregateError, match="same round more than once"):
        _pattern(("d0", "d0"), rounds=(3, 3))


def test_a_route_place_alternates_between_two_named_places() -> None:
    """The alternation's two rules, as :class:`RouteStep` holds them."""
    with pytest.raises(AggregateError, match="does not name"):
        RoutePlace(area="a", flag=None, alternates_flag="coarse")
    with pytest.raises(AggregateError, match="and itself"):
        RoutePlace(area="a", flag=None, alternates_with="a")
    assert RoutePlace(area="a", flag=None, alternates_with="b").alternates_with == "b"


def test_a_pattern_naming_a_place_twice_in_a_row_is_refused() -> None:
    """A path's places are compressed, so ``outside -> lobby -> lobby`` is a
    fault and not a route -- refused rather than printed. The same area with
    a different flag or an alternation is a different place and passes."""
    rounds = [
        RoutePatternRound(map_demo_id="d0", round_no=n, players=2) for n in (1, 2)
    ]

    def path(*places: RoutePlace) -> RoutePattern:
        return RoutePattern(path=list(places), stayed=False, rounds=rounds, newest=None)

    with pytest.raises(AggregateError, match="twice in a row"):
        path(
            RoutePlace(area="outside", flag="coarse"),
            RoutePlace(area="lobby", flag=None),
            RoutePlace(area="lobby", flag=None),
        )
    assert path(
        RoutePlace(area="lobby", flag=None),
        RoutePlace(area="lobby", flag=None, alternates_with="outside"),
    ).n == 2


# --- The map's places (Story 4.15) ----------------------------------------------


def _round_type_doc(document: dict) -> dict:
    return document["maps"][0]["sides"][0]["round_types"][0]


def _name_in_positions(document: dict) -> None:
    _round_type_doc(document)["positions"][0]["areas"][0]["area"] = "Nowhere"


def _name_in_first_contact(document: dict) -> None:
    _round_type_doc(document)["first_contact"] = [
        {"area": "Nowhere", "n": 1, "m": 1, "matches": 1, "matches_m": 1,
         "newest": None}
    ]


def _use(throw: str, target: str) -> dict:
    return {
        "grenade_type": "smoke", "throw_area": throw, "detonate_area": target,
        "area_source": "point_cloud", "seconds_bucket": "0-5", "n": 1,
        "throws": 1, "m": 1,
    }


def _name_as_throw(document: dict) -> None:
    _round_type_doc(document)["utility"] = [_use("Nowhere", "BombsiteA")]


def _name_as_target(document: dict) -> None:
    _round_type_doc(document)["utility"] = [_use("BombsiteA", "Nowhere")]


def _deaths(first: str, kill: str) -> dict:
    return {
        "m": 1, "rounds_missing": 0, "first_death_seconds_median": 10.0,
        "first_death_areas": [{"area": first, "n": 1, "m": 1}],
        "kills_total": 1, "kills": [{"area": kill, "n": 1, "m": 1}],
    }


def _name_as_first_death(document: dict) -> None:
    _round_type_doc(document)["deaths"] = _deaths("Nowhere", "BombsiteA")


def _name_as_kill(document: dict) -> None:
    _round_type_doc(document)["deaths"] = _deaths("BombsiteA", "Nowhere")


@pytest.mark.parametrize(
    "rename",
    [
        _name_in_positions,
        _name_in_first_contact,
        _name_as_throw,
        _name_as_target,
        _name_as_first_death,
        _name_as_kill,
    ],
)
def test_every_statistic_names_only_places_the_map_lists(rename) -> None:
    """Each statistic 18.0.0 counts under callouts (``_statistic_places``),
    one at a time: a place ``render`` could not mark would print a guess as a
    certain callout, so the model refuses it -- and accepts the same document
    once the map lists the place, so the refusal is the places' and not the
    edit's."""
    document = full_report().model_dump(mode="json")
    rename(document)
    with pytest.raises(AggregateError, match="counts players under Nowhere"):
        Report.model_validate(document)
    document["maps"][0]["places"].append(
        {"area": "Nowhere", "callout": "Nowhere", "flag": None, "parts": []}
    )
    Report.model_validate(document)


def test_a_map_names_an_area_once() -> None:
    """Two names for one game area would make the report's name depend on
    which row ``render`` read last."""
    document = full_report().model_dump(mode="json")
    document["maps"][0]["places"].append(
        {"area": "BombsiteA", "callout": "a site", "flag": None, "parts": []}
    )
    with pytest.raises(AggregateError, match="names the game area BombsiteA"):
        Report.model_validate(document)


def test_one_callout_is_marked_one_way() -> None:
    """Two areas may share a callout -- that is the merge -- but not with two
    flags: the statistic counted under it has one place and one mark."""
    document = full_report().model_dump(mode="json")
    document["maps"][0]["places"] = [
        {"area": "BombsiteA", "callout": "BombsiteA", "flag": None, "parts": []},
        {"area": "BombsiteB", "callout": "BombsiteB", "flag": None, "parts": []},
        {"area": "Control", "callout": "radio", "flag": None, "parts": []},
        {"area": "Trophy", "callout": "radio", "flag": "inferred", "parts": []},
    ]
    with pytest.raises(AggregateError, match="gives the place radio different"):
        Report.model_validate(document)
    document["maps"][0]["places"][3]["flag"] = None
    Report.model_validate(document)


@pytest.mark.parametrize(
    "anomaly",
    [
        _anomaly(area="Nowhere"),
        _stack(
            rounds=[
                _round(
                    round_no=13,
                    seconds=[15.0],
                    players=4,
                    alive=5,
                    areas=("BackofB", "Nowhere"),
                )
            ]
        ),
        _crunch(rounds=[_round(sources=["Nowhere", "Ramp"])]),
    ],
    ids=["area", "point-areas", "sources"],
)
def test_an_anomaly_names_only_areas_its_map_lists(anomaly: Anomaly) -> None:
    """Each place an anomaly row names -- its area, a point's areas, a
    crunch's directions -- is looked up in its map's places by ``render``,
    so one the map does not list is refused rather than printed as the
    game's name with nothing to say the table was never asked."""
    report = _report_with_anomalies([anomaly])
    document = report.model_dump(mode="json")
    document["maps"][0]["places"] = [
        place
        for place in document["maps"][0]["places"]
        if place["area"] != "Nowhere"
    ]
    with pytest.raises(AggregateError, match="no place for"):
        Report.model_validate(document)


def test_the_merged_callouts_are_those_several_areas_feed() -> None:
    """``MapReport.merged_callouts``: derived from the places, a callout fed
    by two game areas and not one fed by a single area or the game's own
    name."""
    document = full_report().model_dump(mode="json")
    document["maps"][0]["places"] = [
        {"area": "BombsiteA", "callout": "BombsiteA", "flag": None, "parts": []},
        {"area": "BombsiteB", "callout": "BombsiteB", "flag": None, "parts": []},
        {"area": "Control", "callout": "radio", "flag": None, "parts": []},
        {"area": "Trophy", "callout": "radio", "flag": None, "parts": []},
        {"area": "Crane", "callout": "Crane", "flag": "no_callout", "parts": []},
    ]
    report = Report.model_validate(document)
    assert report.maps[0].merged_callouts == frozenset({"radio"})


# -- Story 4.17: a split game area's parts (19.0.0) ---------------------------


def _split_places() -> list[dict]:
    """The places of a map whose ``Outside`` is split into two parts, one of
    which shares its name with a whole area (``Mini`` = *main*)."""
    return [
        {"area": "BombsiteA", "callout": "BombsiteA", "flag": None, "parts": []},
        {"area": "BombsiteB", "callout": "BombsiteB", "flag": None, "parts": []},
        {"area": "Mini", "callout": "main", "flag": None, "parts": []},
        {
            "area": "Outside",
            "callout": "outside",
            "flag": "coarse",
            "parts": [
                {"callout": "kontakti", "flag": None},
                {"callout": "main", "flag": None},
            ],
        },
    ]


def test_a_statistic_may_name_a_part_of_a_split_area() -> None:
    """A statistic counted under a part (*kontakti*) is a place the map
    names, through the part and not through any area's own name -- and the
    same document without the part is refused, so the acceptance is the
    part's."""
    document = full_report().model_dump(mode="json")
    _round_type_doc(document)["positions"][0]["areas"][0]["area"] = "kontakti"
    document["maps"][0]["places"] = _split_places()
    Report.model_validate(document)
    document["maps"][0]["places"][3]["parts"] = [
        {"callout": "main", "flag": None}
    ]
    with pytest.raises(AggregateError, match="counts players under kontakti"):
        Report.model_validate(document)


def test_a_part_and_an_area_of_one_callout_are_marked_one_way() -> None:
    """*main* fed by ``Mini`` and by a yard part is one place: marked two
    ways it is refused, as two areas of one callout are."""
    document = full_report().model_dump(mode="json")
    document["maps"][0]["places"] = _split_places()
    Report.model_validate(document)
    document["maps"][0]["places"][3]["parts"][1]["flag"] = "inferred"
    with pytest.raises(AggregateError, match="different flags"):
        Report.model_validate(document)


def test_a_part_merges_with_the_area_of_its_name() -> None:
    """``merged_callouts`` counts a part as a feeder, so a rule row on
    ``Mini`` says it was ``Mini`` -- the yard's *main* half-cells feed the
    same *main*. The split area's own coarse name and a part fed only by the
    yard are not merged."""
    document = full_report().model_dump(mode="json")
    document["maps"][0]["places"] = _split_places()
    report = Report.model_validate(document)
    assert report.maps[0].merged_callouts == frozenset({"main"})


@pytest.mark.parametrize(
    "parts",
    [
        [
            {"callout": "kontakti", "flag": None},
            {"callout": "kontakti", "flag": None},
        ],
        [{"callout": "outside", "flag": None}],
    ],
)
def test_a_split_area_lists_each_part_once_and_apart_from_its_name(parts) -> None:
    """A part twice, or a part spelled like the area's own coarse name,
    would give one position two readings."""
    with pytest.raises(AggregateError, match="lists a part twice"):
        PlaceName(area="Outside", callout="outside", flag="coarse", parts=parts)


def test_a_part_is_never_coarse_and_never_unnamed() -> None:
    """A part is the split's answer: only ``None`` or ``inferred``."""
    for flag in ("coarse", "coarse_inferred", "no_callout", "no_table"):
        with pytest.raises(ValidationError):
            PlacePart(callout="kontakti", flag=flag)
    assert PlacePart(callout="kontakti", flag="inferred").flag == "inferred"


@pytest.mark.parametrize("flag", ["no_callout", "no_table"])
def test_only_a_place_with_a_callout_has_parts(flag) -> None:
    """The table splits only an area it names (review item 8): a place in
    the game's name cannot carry parts. A coarse place can, and since Story
    4.23 so can one that is not coarse -- Nuke's *lobby*, whose parts are
    finer places inside it -- whether certain or inferred."""
    parts = [PlacePart(callout="hutladder", flag=None)]
    with pytest.raises(AggregateError, match="Only an area the callout table"):
        PlaceName(area="Lobby", callout="Lobby", flag=flag, parts=parts)
    for named in ("coarse", "coarse_inferred", None, "inferred"):
        assert PlaceName(
            area="Lobby", callout="lobby", flag=named, parts=parts
        ).parts == parts
