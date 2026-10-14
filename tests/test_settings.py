"""Tests for the settings and the credentials -- rows 5 and 6 of the I/O
matrix.

The tests also make sure that ``settings.toml``'s numbers are the ones
recorded in the PRD's addendum and in the domain research, and that
contradictions between the sections are caught at load time.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from conftest import REAL_SETTINGS, replace_array, settings_text
from pappascout.archive.paths import (
    ARCHIVE_ROOT_ENV_VAR,
    ArchivePaths,
    _UNEXPANDED_VAR,
)
from pappascout.constants import is_sample_point, seconds_label
from pappascout.domain.models import (
    AggregateSettings,
    CalloutEntry,
    MAX_BUY_WINDOW_SECONDS,
    MAX_SNAPSHOT_SECONDS,
    REMOVED_SETTINGS,
    SETTINGS_ENV_VAR,
    SETTINGS_SECTIONS,
    EconomySettings,
    LeagueSettings,
    ParseSettings,
    ProjectSettings,
    ReportSettings,
    Settings,
    ThresholdSettings,
    load_callouts,
    load_settings,
    secrets_env_path,
    settings_search_paths,
)
from pappascout.errors import PappascoutError, SettingsError

FAKE_KEY = "kokeiluavain-1234567890"
FAKE_TOKEN = "kokeilutoken-abcdefghij"


def _load(settings_file: Path, env: Path | None = None) -> Settings:
    return load_settings(settings_file, env_files=(env,) if env else ())


#: The sample points the **report** prints, which Story 4.5 promised not to
#: change while the parse grid got denser.
#:
#: Not a copy of a measured value but the promise itself: the measurement is
#: which grid the rules read (``[parse].snapshot_seconds``, with its table in
#: ``settings.toml``), and this is the separate commitment that the reader's
#: page stays as it was. The two are tied together by
#: :func:`test_the_report_prints_exactly_the_four_original_sample_points`,
#: which derives ``skip_sample_seconds`` from the grid and this tuple rather
#: than listing it.
PRINTED_SAMPLE_SECONDS = (6.0, 15.0, 30.0, 45.0)


def _write_variant(tmp_path: Path, **replacements: str) -> Path:
    """Write a modified settings.toml and return the path."""
    target = tmp_path / "muunnos.toml"
    target.write_text(
        settings_text(tmp_path / "arkisto", **replacements), encoding="utf-8"
    )
    return target


# --- Row 5: the settings are missing ---------------------------------------


def test_missing_settings_file_names_the_path(tmp_path: Path) -> None:
    """settings.toml is missing -> an error that names the path."""
    missing = tmp_path / "settings.toml"
    with pytest.raises(SettingsError) as exc:
        load_settings(missing)
    message = str(exc.value)
    assert str(missing) in message
    assert "was not found" in message


def test_search_lists_every_path_it_tried(
    isolated_cwd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the file is nowhere, the error lists every path that was tried."""
    # Block the repository's own settings.toml, the last fallback in the
    # search order.
    monkeypatch.setattr(
        "pappascout.domain.models._repo_root", lambda: tmp_path / "ei-repoa"
    )
    with pytest.raises(SettingsError) as exc:
        load_settings()
    message = str(exc.value)
    assert "settings.toml" in message
    assert SETTINGS_ENV_VAR in message
    assert str(isolated_cwd / "settings.toml") in message


def test_repo_root_is_the_last_fallback(isolated_cwd: Path) -> None:
    """The command may be run from any directory -- the repository root is
    the fallback.
    """
    assert REAL_SETTINGS in settings_search_paths()
    assert load_settings().settings_file == REAL_SETTINGS


def test_settings_env_var_has_highest_priority(
    settings_file: Path, monkeypatch: pytest.MonkeyPatch, isolated_cwd: Path
) -> None:
    monkeypatch.setenv(SETTINGS_ENV_VAR, str(settings_file))
    assert settings_search_paths()[0] == settings_file
    assert load_settings().settings_file == settings_file


def test_broken_toml_says_what_to_fix(tmp_path: Path) -> None:
    broken = tmp_path / "settings.toml"
    broken.write_text("[project\nown_team_name = 1", encoding="utf-8")
    with pytest.raises(SettingsError) as exc:
        load_settings(broken)
    assert "TOML" in str(exc.value)


def test_unknown_section_is_not_silently_ignored(tmp_path: Path) -> None:
    """A typing error in a section name is an error, not a silent default."""
    target = tmp_path / "settings.toml"
    target.write_text(
        settings_text(tmp_path / "arkisto") + "\n[treshholds]\nfoo = 1\n",
        encoding="utf-8",
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "treshholds" in str(exc.value)


def test_unknown_key_inside_a_section_is_rejected(tmp_path: Path) -> None:
    """A typing error in a key name inside a section is caught.

    This is the safety net of Story 1.4's calibration workflow: a threshold
    is adjusted by hand, and a misspelled key would otherwise quietly affect
    nothing -- the user would believe they had adjusted a bound while the
    code still uses the old value.
    """
    target = _write_variant(tmp_path, **{"full_equip_min = 4000": "full_equp_min = 4500"})
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    message = str(exc.value)
    assert "full_equp_min" in message
    assert "thresholds" in message


def test_secrets_cannot_be_put_in_settings_toml(tmp_path: Path) -> None:
    """A credential does not belong in a versioned file, so it is rejected."""
    target = tmp_path / "settings.toml"
    target.write_text(
        settings_text(tmp_path / "arkisto") + '\nfaceit_api_key = "salainen"\n',
        encoding="utf-8",
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "faceit_api_key" in str(exc.value)


def test_invalid_value_is_reported_with_field_name(tmp_path: Path) -> None:
    target = _write_variant(tmp_path, **{"full_equip_min = 4000": "full_equip_min = -5"})
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "full_equip_min" in str(exc.value)


# --- Contradictions inside and between the sections -------------------------


def test_the_after_win_anomaly_bar_must_stay_below_a_full_buy(
    tmp_path: Path,
) -> None:
    """Otherwise the anomaly bound would swallow the full buy on the branch
    that follows a win.
    """
    target = _write_variant(
        tmp_path,
        **{"anomaly_equip_max_after_win = 2000": "anomaly_equip_max_after_win = 4000"},
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "anomaly_equip_max_after_win" in str(exc.value)


def test_a_player_counter_above_the_roster_is_refused(tmp_path: Path) -> None:
    """P2: without this ``half`` is unreachable and nothing says so.

    Both of the half-buy's conditions are player counters. If either of them
    wants more players than the lineup has, the condition cannot be met on
    any round -- and every purchase after a loss would be a force or an eco.
    """
    for name in ("armed_players_min", "normal_buy_players_min"):
        target = _write_variant(tmp_path, **{f"{name} = 3": f"{name} = 6"})
        with pytest.raises(SettingsError) as exc:
            load_settings(target)
        assert name in str(exc.value)
        # The comparison is against the players on the server and not against
        # the roster size (Story 2.5's review): a standing roster may hold
        # substitutes, the server may not.
        assert "players on the server" in str(exc.value)


def test_a_threshold_below_the_smallest_loss_bonus_makes_force_unreachable(
    tmp_path: Path,
) -> None:
    """Condition B would pass without a cent of one's own money.

    The retired ``force_money_left_max < force_buy_min`` made sure that a
    half-buy is reachable. What replaces it has to be a guard in both
    directions, and this is one of them: if the threshold is at most the
    smallest loss bonus, every player always meets condition B and no
    purchase after a loss can be a force any more.

    The bound sits between two sections (``[thresholds]`` and
    ``[economy]``), so neither of them can check it alone.
    """
    target = _write_variant(
        tmp_path,
        **{"normal_buy_money_min = 4000": "normal_buy_money_min = 1400"},
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    message = str(exc.value)
    assert "normal_buy_money_min" in message
    assert "force" in message


def test_a_threshold_above_the_money_ceiling_makes_a_half_buy_unreachable(
    tmp_path: Path,
) -> None:
    """The same guard the other way round: nobody can ever meet condition B.

    Buying power is clipped to the money ceiling, so a threshold above the
    ceiling is unreachable -- and the half-buy would vanish silently
    altogether.
    """
    target = _write_variant(
        tmp_path,
        **{"normal_buy_money_min = 4000": "normal_buy_money_min = 20000"},
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    message = str(exc.value)
    assert "normal_buy_money_min" in message
    assert "max_money" in message


def test_force_buy_min_must_stay_below_a_full_buy(tmp_path: Path) -> None:
    """Otherwise neither a force nor a half-buy could ever be reached."""
    target = _write_variant(
        tmp_path, **{"force_buy_min = 1500": "force_buy_min = 4000"}
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "force_buy_min" in str(exc.value)


def test_a_retired_threshold_left_in_settings_is_refused(tmp_path: Path) -> None:
    """I/O matrix: ``force_money_max`` is gone, so leaving it in is an error.

    ``extra="forbid"`` turns a half-finished clean-up into a run-time error
    rather than a silent leftover: otherwise the user would believe they were
    adjusting a bound that no longer has a reader.
    """
    target = _write_variant(
        tmp_path,
        **{"force_buy_min = 1500": "force_buy_min = 1500\nforce_money_max = 2500"},
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    message = str(exc.value)
    assert "force_money_max" in message
    assert "thresholds" in message


def test_loss_count_min_must_be_below_max(tmp_path: Path) -> None:
    target = _write_variant(
        tmp_path, **{"loss_count_min = 0": "loss_count_min = 4"}
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "loss_count_min" in str(exc.value)


def test_roster_min_regulars_cannot_exceed_roster_size(tmp_path: Path) -> None:
    target = _write_variant(
        tmp_path, **{"roster_min_regulars = 4": "roster_min_regulars = 6"}
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "roster_min_regulars" in str(exc.value)


def test_loss_bonus_steps_must_match_loss_count_max(tmp_path: Path) -> None:
    """The counter indexes the step table directly, so the length has to
    match.
    """
    target = _write_variant(
        tmp_path,
        **{
            "loss_bonus_steps = [1400, 1900, 2400, 2900, 3400]": (
                "loss_bonus_steps = [1400, 1900, 2400]"
            )
        },
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "loss_bonus_steps" in str(exc.value)


def test_loss_bonus_steps_must_ascend(tmp_path: Path) -> None:
    target = _write_variant(
        tmp_path,
        **{
            "loss_bonus_steps = [1400, 1900, 2400, 2900, 3400]": (
                "loss_bonus_steps = [1400, 1900, 1900, 2900, 3400]"
            )
        },
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "loss_bonus_steps" in str(exc.value)


def test_regulation_rounds_must_match_mr(tmp_path: Path) -> None:
    """MR12 means 24 regulation rounds -- a contradiction is an error."""
    target = _write_variant(
        tmp_path, **{"regulation_rounds = 24": "regulation_rounds = 30"}
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "regulation_rounds" in str(exc.value)


def test_pistol_rounds_must_match_mr(tmp_path: Path) -> None:
    """In MR12 the pistol rounds are 1 and 13, not just anything."""
    target = _write_variant(
        tmp_path, **{"pistol_rounds = [1, 13]": "pistol_rounds = [1, 16]"}
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "pistol_rounds" in str(exc.value)


def test_changing_mr_consistently_is_accepted(tmp_path: Path) -> None:
    """The contradiction check does not block a change of league format when
    everything is updated.
    """
    target = _write_variant(
        tmp_path,
        **{
            "mr = 12": "mr = 15",
            "regulation_rounds = 24": "regulation_rounds = 30",
            "pistol_rounds = [1, 13]": "pistol_rounds = [1, 16]",
        },
    )
    s = load_settings(target, env_files=())
    assert s.league.mr == 15
    assert s.thresholds.pistol_rounds == [1, 16]


def test_default_ban_outside_map_pool_is_rejected(tmp_path: Path) -> None:
    target = _write_variant(
        tmp_path,
        **{'own_default_bans = ["de_mirage", "de_dust2"]': 'own_default_bans = ["de_overpass"]'},
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    assert "own_default_bans" in str(exc.value)


# --- Row 6: the credential is missing ----------------------------------------


def test_missing_api_key_tells_path_and_required_line(
    settings_file: Path, env_file
) -> None:
    """A .env without FACEIT_API_KEY -> the error names the path and the line
    that is needed.
    """
    env = env_file(FACEIT_DOWNLOADS_TOKEN=FAKE_TOKEN)
    settings = _load(settings_file, env)

    assert settings.secret_status("FACEIT_API_KEY") == "missing"
    with pytest.raises(SettingsError) as exc:
        settings.require_faceit_api_key()

    message = str(exc.value)
    assert "FACEIT_API_KEY" in message
    assert str(env) in message
    assert "FACEIT_API_KEY=" in message
    # Does not reveal the other values.
    assert FAKE_TOKEN not in message


def test_missing_env_file_falls_back_to_machine_path_in_message(
    settings_file: Path,
) -> None:
    """Without a .env file the error points at the machine's own credential
    file.
    """
    settings = load_settings(settings_file, env_files=())
    with pytest.raises(SettingsError) as exc:
        settings.require_faceit_downloads_token()
    assert str(secrets_env_path()) in str(exc.value)


def test_present_key_is_returned_and_never_repr_ed(
    settings_file: Path, env_file
) -> None:
    env = env_file(FACEIT_API_KEY=FAKE_KEY, FACEIT_DOWNLOADS_TOKEN=FAKE_TOKEN)
    settings = _load(settings_file, env)

    assert settings.require_faceit_api_key() == FAKE_KEY
    assert settings.require_faceit_downloads_token() == FAKE_TOKEN
    assert settings.secret_status("FACEIT_API_KEY") == "set"

    # The credential must not leak into the log, the output or the
    # serialisation.
    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings)
    assert FAKE_KEY not in str(settings.model_dump())
    assert FAKE_KEY not in settings.model_dump_json()


def test_blank_key_counts_as_missing(settings_file: Path, env_file) -> None:
    env = env_file(FACEIT_API_KEY="   ")
    settings = _load(settings_file, env)
    assert settings.secret_status("FACEIT_API_KEY") == "missing"
    with pytest.raises(SettingsError):
        settings.require_faceit_api_key()


def test_machine_env_wins_over_project_env(settings_file: Path, tmp_path: Path) -> None:
    """The project's .env is only a fallback; the machine's own file wins."""
    project_env = tmp_path / "project.env"
    project_env.write_text("FACEIT_API_KEY=vanha\n", encoding="utf-8")
    machine_env = tmp_path / "machine.env"
    machine_env.write_text(f"FACEIT_API_KEY={FAKE_KEY}\n", encoding="utf-8")

    settings = load_settings(settings_file, env_files=(project_env, machine_env))
    assert settings.require_faceit_api_key() == FAKE_KEY
    assert settings.secrets_file == machine_env


def test_secrets_path_follows_the_machine_home() -> None:
    """The credential file is looked for in the machine's home directory, not
    under the repository.
    """
    path = secrets_env_path()
    assert path.name == ".env"
    assert path.parent.name == ".pappascout"
    assert path.parent.parent == Path.home()


def test_settings_error_is_a_pappascout_error() -> None:
    assert issubclass(SettingsError, PappascoutError)


# --- settings.toml's content: every number traceable ------------------------


def test_sections_are_separate_typed_models(settings_file: Path) -> None:
    """AD-3: a stage gets only its own part, so the sections are models of
    their own.
    """
    s = _load(settings_file)
    assert isinstance(s.project, ProjectSettings)
    assert isinstance(s.league, LeagueSettings)
    assert isinstance(s.parse, ParseSettings)
    assert isinstance(s.thresholds, ThresholdSettings)
    assert isinstance(s.economy, EconomySettings)
    # A section's settings do not see the other sections.
    assert not hasattr(s.parse, "thresholds")
    assert not hasattr(s.thresholds, "parse")


def test_sections_are_frozen(settings_file: Path) -> None:
    """The settings are not changed during a run -- the parameter hash stays
    true.
    """
    s = _load(settings_file)
    with pytest.raises(ValidationError):
        s.thresholds.full_equip_min = 1  # type: ignore[misc]


def test_project_values(settings_file: Path) -> None:
    s = _load(settings_file)
    assert s.project.own_team_name == "PotkukelkkaPeek"
    assert s.project.language == "fi"
    assert s.project.lock_ttl_seconds == 600


#: Path separators and the home shortcut -- everything that is not a name.
_PATH_NOISE = re.compile(r"[\\/~\s]")


def _literal_residue(line: str) -> str:
    """What is left of the ``archive_root`` line once variables and separators go.

    **The guard must not write the forbidden names down.** A list of employers
    and sync products would be exactly the leak this test prevents: Story
    3.10's own check is a ``git grep`` over those names, and a denylist here
    would put every hit straight back into a versioned file. So this looks at
    *shape* rather than names -- and shape is the stronger claim: a path with
    no literal directory name in it cannot name anyone. The repository-wide
    counterpart, which does use names, reads them from outside the repository
    (:mod:`test_public_repo`).

    The environment-reference pattern is **production's own**
    (:data:`pappascout.archive.paths._UNEXPANDED_VAR`), not a local copy. A
    looser local pattern such as ``%[^%]+%`` would disagree with the loader
    about what a variable reference is, and the disagreement is exploitable:
    ``%Some Employer Oy%`` would strip to nothing and pass here while the
    loader treats it as a literal directory name.
    """
    value = line.split("=", 1)[1].strip().strip("'\"")
    return _PATH_NOISE.sub("", _UNEXPANDED_VAR.sub("", value))


def test_real_archive_root_names_no_one() -> None:
    """The versioned path names no employer, no product and no user.

    The repository is public, and this line was the whole of the leak. It
    carries no literal directory name at all: the real path lives in the
    machine's ``PAPPASCOUT_ARCHIVE_ROOT``.

    **Portability is no longer asserted here, because it is no longer this
    line's job.** The old guard demanded ``%USERPROFILE%`` or ``~`` so that
    one committed line would work on two machines with different user names.
    That premise died with this change: the line does not resolve on either
    machine any more -- it is meant to fail -- and portability now comes from
    the variable. What is left of the concern, "no user name written out", is
    covered strictly harder by the residue check below.
    """
    text = REAL_SETTINGS.read_text(encoding="utf-8")
    line = next(r for r in text.splitlines() if r.startswith("archive_root"))
    assert _literal_residue(line) == "", (
        "the versioned path holds a literal directory name, which could name "
        "an organisation, a sync client or a user"
    )


def test_the_shipped_archive_root_names_the_environment_variable() -> None:
    r"""The versioned value is a placeholder that fails, not a path that works.

    Without this assertion the default could be neutral but usable -- say
    ``%USERPROFILE%\pappascout-archive`` -- and a fresh clone with no
    variable set would quietly create an **empty** archive in the wrong place
    and look like a success.
    """
    text = REAL_SETTINGS.read_text(encoding="utf-8")
    line = next(r for r in text.splitlines() if r.startswith("archive_root"))
    assert f"%{ARCHIVE_ROOT_ENV_VAR}%" in line


def test_the_shipped_settings_fail_loudly_without_the_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Matrix row 2: a fresh clone with no variable stops, in Finnish.

    The message names both the variable and the file the path would otherwise
    live in; without the file the reader would know something is missing but
    not where to fix it.
    """
    monkeypatch.delenv(ARCHIVE_ROOT_ENV_VAR, raising=False)
    settings = load_settings(REAL_SETTINGS, env_files=())

    with pytest.raises(PappascoutError) as exc:
        ArchivePaths.from_settings(settings.project.archive_root)

    message = str(exc.value)
    assert ARCHIVE_ROOT_ENV_VAR in message
    assert "settings.toml" in message


def test_the_environment_variable_reaches_the_shipped_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Matrix row 1: with the variable set, the archive resolves from it.

    The pair to the previous test: an implementation that never finds the
    archive at all would also pass a test that only checks the failure.
    """
    monkeypatch.setenv(ARCHIVE_ROOT_ENV_VAR, str(tmp_path / "arkisto"))
    settings = load_settings(REAL_SETTINGS, env_files=())
    archive = ArchivePaths.from_settings(settings.project.archive_root)
    assert archive.root == tmp_path / "arkisto"


def test_league_values_match_season_13(settings_file: Path) -> None:
    s = _load(settings_file)
    assert s.league.season == 13
    assert s.league.championship_ids == ["94681888-b5da-4ab5-bf50-f44b666b98a3"]
    assert s.league.organizer_id == "1bfc69fa-5a21-4ed9-9ef3-37edbd7210d8"
    assert s.league.map_pool == [
        "de_mirage",
        "de_inferno",
        "de_dust2",
        "de_nuke",
        "de_ancient",
        "de_anubis",
        "de_cache",
    ]
    assert "de_overpass" not in s.league.map_pool  # left Active Duty 2026-07
    assert s.league.own_default_bans == ["de_mirage", "de_dust2"]
    assert s.league.mr == 12
    assert s.league.ot_start_money == 12500


def test_parse_values(settings_file: Path) -> None:
    s = _load(settings_file)
    # A uniform 3 s series since Story 4.5, measured rather than chosen: see
    # test_the_sample_point_grid_is_uniform_and_holds_the_four_printed_points
    # for the two properties the number rests on.
    assert s.parse.snapshot_seconds == [float(v) for v in range(6, 46, 3)]
    assert s.parse.first_contact_fallback_death is True
    assert "hegrenade" in s.parse.first_contact_exclude_weapons
    # Calibrated in Story 2.9 on all six demos (2,544 explosions): 95.4% fall
    # inside the bound of 256. The bound applies to the explosion only -- the
    # throw's area is read from the thrower themselves. The value is a
    # setting and not code.
    assert s.parse.area_snap_units == 256
    # The point cloud's three measures. They are settings and not code, and
    # their values have been measured (see settings.toml's tables). The
    # weight is 1 and not 2: measured, 1 separates the floors perfectly and
    # covers more.
    assert s.parse.callout_grid_units == 32
    assert s.parse.callout_z_weight == 1.0
    assert s.parse.callout_z_tolerance_units == 72.0


def test_armed_counter_has_no_setting(settings_file: Path) -> None:
    """The equipment counter has no threshold setting in any section.

    Story 1.5's ``armed_player_equip_min`` measured an equipment value, which
    is weapon + armour + grenades as one number. Story 1.6 changed the
    measure to the observation "armour and at least one bought weapon", and
    an observation has no threshold. A setting left behind would be worse
    than a removed one: ``extra="forbid"`` would break the load, but only if
    the key is in the file -- this test also fails when the key comes back
    into the code.
    """
    s = _load(settings_file)
    for section in (ParseSettings, ThresholdSettings, EconomySettings):
        assert "armed_player_equip_min" not in section.model_fields
    for loaded in (s.parse, s.thresholds, s.economy):
        assert not hasattr(loaded, "armed_player_equip_min")


def test_settings_file_has_no_armed_threshold(settings_file: Path) -> None:
    """The key is no longer assigned in ``settings.toml``.

    ``extra="forbid"`` would break the load, so this is in practice a repeat
    of ``_load`` -- but it names the reason: a line left behind would be in
    the production settings file, not in a test's variant. The name may
    appear in the comments: there it says what was removed and why.
    """
    lines = settings_file.read_text(encoding="utf-8").splitlines()
    assigned = [
        line
        for line in lines
        if not line.lstrip().startswith("#")
        and "armed_player_equip_min" in line
    ]
    assert assigned == []


def test_old_settings_file_gets_a_migration_message(tmp_path: Path) -> None:
    """An old ``settings.toml`` says what replaced the key, not merely "not
    valid".

    ``extra="forbid"`` rejects the file in any case, but with a generic
    "unknown key" message: the user would see only that their file is not
    valid. With an archive shared by two machines the other machine usually
    holds an old file, so this is an expected situation and not an exception
    -- and the user does not write code.
    """
    target = _write_variant(
        tmp_path,
        **{"area_snap_units = 256": "area_snap_units = 256\narmed_player_equip_min = 950"},
    )
    with pytest.raises(SettingsError) as exc:
        _load(target)

    message = str(exc.value)
    assert "armed_player_equip_min" in message
    # Names the section, what replaced the key and what to do.
    assert "[parse]" in message
    assert "armour" in message
    assert "Remove the line" in message


def test_the_retired_money_left_threshold_names_its_three_replacements(
    tmp_path: Path,
) -> None:
    """Story 1.10 removed ``force_money_left_max``: the advice says what
    replaced it.

    Three new thresholds in place of one is precisely the kind of change a
    user cannot guess. Without the advice they would see only "unknown key".
    """
    target = _write_variant(
        tmp_path,
        **{"force_buy_min = 1500": "force_buy_min = 1500\nforce_money_left_max = 1000"},
    )
    with pytest.raises(SettingsError) as exc:
        _load(target)

    message = str(exc.value)
    assert "force_money_left_max" in message
    assert "[thresholds]" in message
    for replacement in (
        "normal_buy_money_min",
        "normal_buy_players_min",
        "armed_players_min",
    ):
        assert replacement in message


def test_the_renamed_observation_gate_says_what_to_divide_by(
    tmp_path: Path,
) -> None:
    """Story 4.6 renamed the gate **and changed its unit**: both are advice.

    This is the ordinary situation and not the exception. The project runs on
    two machines against one shared archive, so the other machine's
    ``settings.toml`` holds the old key until it is pulled -- and a rename
    alone would let the user put the old 20 behind the new name, which is a
    gate four times too high rather than an error. The advice therefore names
    the arithmetic (``20 / 4 = 5``) and not only the new spelling.
    """
    target = _write_variant(
        tmp_path,
        **{
            "advance_area_min_observations_per_point = 5": (
                "advance_area_min_observations = 20"
            )
        },
    )
    with pytest.raises(SettingsError) as exc:
        _load(target)

    message = str(exc.value)
    assert "advance_area_min_observations" in message
    assert "[thresholds]" in message
    assert "advance_area_min_observations_per_point" in message
    # The unit and the conversion, not merely the new name.
    assert "PER TIME SAMPLE POINT" in message
    assert "20 / 4 = 5" in message


def test_every_removed_setting_has_an_instruction() -> None:
    """Every removed setting says what to do, not merely that it is gone.

    Empty or evasive advice would be the same as no advice at all.
    """
    assert REMOVED_SETTINGS
    for (section, key), advice in REMOVED_SETTINGS.items():
        assert section in SETTINGS_SECTIONS, section
        assert key and advice.strip(), key
        assert len(advice) > 60, key


def test_adapter_needs_no_armed_setting() -> None:
    """The adapter can be built without the equipment counter's parameters.

    The rule and the weapon list are code (``pappascout.constants``), so the
    adapter has no default that could drift away from a setting.
    """
    from pappascout.adapters.demo_parser import Demoparser2Adapter

    adapter = Demoparser2Adapter()
    assert not hasattr(adapter, "armed_player_equip_min")


def test_threshold_values(settings_file: Path) -> None:
    s = _load(settings_file)
    t = s.thresholds
    assert t.pistol_rounds == [1, 13]
    assert t.regulation_rounds == 24
    # Calibrated 2026-08-29 against kalibrointi-kierrostyypit.md's truth
    # table. These four are locked: the rationale for each value is in
    # settings.toml's comment, and changing a value without changing this
    # test would mean the rationale went unread.
    assert t.full_equip_min == 4000
    assert t.anomaly_equip_max_after_win == 2000
    assert t.force_buy_min == 1500
    # The half-buy's two conditions (Story 1.10). Condition A is a bound the
    # product owner stated, condition B is calibrated against
    # inferno_vs_ryhmaraman rounds 6 and 10.
    assert t.armed_players_min == 3
    assert t.normal_buy_money_min == 4000
    assert t.normal_buy_players_min == 3
    assert t.loss_count_half_start == 1
    assert t.loss_count_min == 0
    assert t.loss_count_max == 4
    assert t.team_identity_min_common == 3
    assert t.small_sample_rounds == 3
    # The anomaly thresholds (Story 2.5). These six are locked on the same
    # grounds as the round-type thresholds: each was measured on eight demos
    # and two teams (``kalibrointi-ct-eteneminen.md``), and changing a value
    # without changing this test would mean the rationale went unread.
    assert t.advance_t_share == 0.80
    # PER SAMPLE POINT since Story 4.6, and 5 x 4 = 20 is the raw bound the
    # calibration measured: the value moved into a unit the sampling grid
    # cannot shift, not to a new calibration.
    assert t.advance_area_min_observations_per_point == 5
    assert t.advance_max_sample_s == 30.0
    assert t.advance_min_players == 1
    assert t.crunch_min_players == 2
    assert t.crunch_min_sources == 2
    # Measured against the four-point grid: 15 - 9 = 6 is a sample point and
    # 30 - 9 = 21 is not, so the source falls back to 15 -- the two answers
    # the previous-point rule gave (Story 4.6).
    assert t.crunch_lookback_s == 9.0
    # The stack rule's three thresholds (Story 2.14), on the same grounds:
    # each was measured on eight demos (``kalibrointi-stack.md``). Four is
    # calibrated and three is not; 1.25 produces the same division into areas
    # on Ancient from all three demos; 2.0 separates Nuke (0.47-0.54) from
    # the other maps (3.70-5.04).
    assert t.stack_min_players == 4
    assert t.stack_group_margin == 1.25
    assert t.stack_site_separation_min == 2.0
    # The stack's definition (Story 4.4), measured against 43 rounds the
    # product owner judged blind (``stack-saanto-mitattu-2026-09-18.md``).
    # Both are bounded from BOTH sides by his own answers: at 1 area the rule
    # finds 3 of his 8 stacks, at 3 it fires on 9 rounds he read as normal; at
    # 6 s it measures the walk out of spawn, at 30 s the reaction to the
    # round.
    assert t.stack_max_areas == 2
    assert t.stack_sample_s == 15.0
    # The stacked-map branch (Story 4.3), on the same grounds: each was
    # measured over the archive on 2026-09-12 and changing one without
    # changing this test would mean the rationale went unread.
    #
    # The gap of 0.40 is **a share of the sites' own combined height and not
    # a count of cells**, so the grid size cancels out of it the way it
    # cancels out of the two ratios above. It sits between Nuke's 0.75 --
    # which all three of its demos agree on -- and Anubis's 0.14. The trim of
    # 0.05 is the middle of the plateau 0.02..0.10: below it one of Nuke's
    # three demos stops counting as stacked and the map would divide
    # differently across its own demos, above it Anubis joins. The weight of
    # 3 is where agreement with the product owner's own Nuke grouping stops
    # improving (10/15, 13/15, 14/15, then flat), and it is the one of the
    # four fitted against a human division rather than read from geometry.
    # The share of 0.10 sits between the bridges' 21 % and every other area's
    # 3 %.
    assert t.site_floor_gap_ratio == 0.40
    assert t.site_floor_band_trim == 0.05
    assert t.site_floor_z_weight == 3.0
    assert t.site_bridge_void_share == 0.10


@pytest.mark.parametrize(
    "value",
    [
        # The lower bound is a **majority**: 0.5 and below would make the
        # area both sides'.
        -0.01,
        0.0,
        0.5,
        # The upper bound is the definition of a share.
        1.01,
        # NaN would make every comparison false, infinity the opposite.
        float("nan"),
        float("inf"),
    ],
)
def test_an_impossible_t_share_is_refused(value: float) -> None:
    """The threshold says which side an area **belongs to**, not which side
    visits it.
    """
    with pytest.raises(ValidationError):
        ThresholdSettings(pistol_rounds=[1, 13], advance_t_share=value)


def test_the_t_share_bound_itself_is_allowed() -> None:
    """The guard's other branch: just over half is valid."""
    assert (
        ThresholdSettings(pistol_rounds=[1, 13], advance_t_share=0.51).advance_t_share
        == 0.51
    )


def test_a_crunch_looser_than_an_advance_is_allowed() -> None:
    """**Crunch is not a stricter form of an advance**, so there is no
    ordering.

    Review round 1 removed the guard that required
    ``crunch_min_players >= advance_min_players``. The rationale was untrue:
    crunch is stricter about directions and looser about the round type, so
    neither set of hits contains the other (measured: MatureMayhem Anubis
    round 10 is a full buy on which no advance exists at all). The test is
    here so that the guard does not come back by accident.
    """
    limits = ThresholdSettings(
        pistol_rounds=[1, 13],
        advance_min_players=3,
        crunch_min_players=2,
    )
    assert (limits.advance_min_players, limits.crunch_min_players) == (3, 2)


def test_more_sources_than_players_is_refused() -> None:
    """Every source direction needs a player of its own."""
    with pytest.raises(ValidationError, match="Every source direction"):
        ThresholdSettings(
            pistol_rounds=[1, 13],
            crunch_min_players=2,
            crunch_min_sources=3,
        )


def test_a_single_crunch_source_is_refused() -> None:
    """A crunch is by definition arrival from **several** directions.

    At 1 both the rule and the report's reading guide would claim something
    the code no longer requires.
    """
    with pytest.raises(ValidationError):
        ThresholdSettings(pistol_rounds=[1, 13], crunch_min_sources=1)


@pytest.mark.parametrize(
    "key",
    ["advance_min_players", "crunch_min_players", "stack_min_players"],
)
def test_an_anomaly_player_minimum_above_the_server_is_refused(key: str) -> None:
    """Six players in an area is not a stricter threshold but an impossible
    condition.

    The comparison is against **the players on the server** and not against
    the roster size: a standing roster may hold substitutes (measured: seven
    on one team), but there are always five on the server.
    """
    with pytest.raises(ValidationError, match="players on the server"):
        ThresholdSettings(pistol_rounds=[1, 13], **{key: 6})


def test_an_area_bound_above_the_server_is_refused() -> None:
    """A ceiling above the number of players never binds.

    The direction is the opposite of the player minimums above, which is why
    it is not on that list: five players can stand on five areas at most, so
    from six upwards the concentration bound would exclude nothing.

    **Five is allowed, and the reason is not that it is harmless.** Measured
    against the product owner's 43 judgements, five *is* the rule Story 4.4
    replaced: it fires on 21 of his 33 "not a stack" rounds. What this guard
    stops is the value that cannot bind at all, which is a settings mistake;
    choosing 2 over 5 is calibration, and calibration lives in
    ``settings.toml`` and in the archive tests, not in a range check. A model
    that refused 5 would be deciding the calibration in the wrong layer --
    the same reason ``stack_min_players = 5`` is allowed although 4 is what
    is measured.
    """
    with pytest.raises(ValidationError, match="could never exclude"):
        ThresholdSettings(pistol_rounds=[1, 13], stack_max_areas=6)
    assert (
        ThresholdSettings(pistol_rounds=[1, 13], stack_max_areas=5).stack_max_areas
        == 5
    )


def test_an_area_bound_below_one_is_refused() -> None:
    """Below one the crowd would have nowhere to stand."""
    with pytest.raises(ValidationError, match="stack_max_areas"):
        ThresholdSettings(pistol_rounds=[1, 13], stack_max_areas=0)


def test_five_defenders_is_a_valid_stack_threshold() -> None:
    """Five is the rule's genuine extreme and not an impossible condition.

    Measured, ``stack_min_players = 5`` gives 2 rounds out of 66, so the
    guard must not reject it -- six defenders is a different matter.
    """
    limits = ThresholdSettings(pistol_rounds=[1, 13], stack_min_players=5)
    assert limits.stack_min_players == 5


@pytest.mark.parametrize(
    "value",
    [
        # The lower bound is 1.0: below it the "nearer" site could be the
        # further one.
        0.99,
        0.0,
        -1.0,
        # The upper bound stops a value at which every other area would drop
        # out ungrouped.
        10.01,
        float("inf"),
        float("nan"),
    ],
)
def test_an_impossible_group_margin_is_refused(value: float) -> None:
    """The margin's bounds are **in the model** and not only in the rule.

    The same condition is written twice (pydantic and ``site_groups``'s
    ValueError), because the rule is a public function and does not see the
    settings. Without this test only the domain copy would be proved -- and a
    value coming from the settings file would go through.
    """
    with pytest.raises(ValidationError):
        ThresholdSettings(pistol_rounds=[1, 13], stack_group_margin=value)


@pytest.mark.parametrize(
    "value",
    [
        # The lower bound is above 0: at zero the guard would silence no map.
        0.0,
        -1.0,
        # The upper bound: the measured maximum is 5.04, so above 20 would
        # silence them all.
        20.01,
        float("inf"),
        float("nan"),
    ],
)
def test_an_impossible_site_separation_is_refused(value: float) -> None:
    """The separation threshold has a ceiling for the same reason the margin
    has one.

    Raising the threshold does not tighten the rule but silences it: at too
    large a value every map falls silent, and the report would claim "no
    stacks" as an observation although not one demo was examined.
    """
    with pytest.raises(ValidationError):
        ThresholdSettings(
            pistol_rounds=[1, 13], stack_site_separation_min=value
        )


def test_the_measured_stack_thresholds_are_inside_their_bounds() -> None:
    """The guard's other direction: the measured values are valid."""
    limits = ThresholdSettings(
        pistol_rounds=[1, 13],
        stack_group_margin=1.0,
        stack_site_separation_min=20.0,
    )
    assert (limits.stack_group_margin, limits.stack_site_separation_min) == (
        1.0,
        20.0,
    )


def test_a_player_minimum_is_measured_against_the_server_not_the_roster() -> None:
    """A seven-player roster does not make six armed players possible."""
    with pytest.raises(ValidationError, match="players on the server"):
        ThresholdSettings(
            pistol_rounds=[1, 13], roster_size=7, armed_players_min=6
        )


@pytest.mark.parametrize(
    "value",
    [
        # Zero would silence both rules permanently.
        0.0,
        -1.0,
        # The upper bound: the time bound selects among the sample points, so
        # a value above them bounds nothing -- and 300 is a typing error.
        61.0,
        300.0,
        float("nan"),
        float("inf"),
    ],
)
def test_an_impossible_anomaly_time_bound_is_refused(value: float) -> None:
    with pytest.raises(ValidationError):
        ThresholdSettings(pistol_rounds=[1, 13], advance_max_sample_s=value)


def test_a_time_bound_below_the_first_sample_point_is_refused(
    tmp_path: Path,
) -> None:
    """A cross-check between the sections: the bound would silence both rules.

    The report would then claim "no anomalies" as an observation although not
    one sample point was ever examined. Neither section can check this alone,
    so the check is in ``Settings._check_sections_agree``.
    """
    target = _write_variant(
        tmp_path,
        **{"advance_max_sample_s = 30.0": "advance_max_sample_s = 3.0"},
    )
    with pytest.raises(SettingsError, match="earliest parse.snapshot_seconds"):
        load_settings(target)


def test_a_time_bound_that_admits_only_one_sample_point_is_refused(
    tmp_path: Path,
) -> None:
    """A bound at exactly the earliest point silences the crunch for good.

    **This supersedes an allow-test.** Until Story 4.6's review round this
    value was asserted to be *valid*, on the grounds that the guard above only
    refuses a bound **below** the earliest point. It is not valid: the crunch
    reads a source from an earlier sample point, and with one point inside the
    bound there is no earlier point at any look-back whatever. The rule then
    never fires and the report still counts every CT round as scanned -- the
    blind spot read out as a measured negative that this guard family exists
    to prevent.

    The advance's own branch is tested by
    :func:`test_a_time_bound_at_a_later_sample_point_is_allowed` instead.
    """
    target = _write_variant(
        tmp_path,
        **{"advance_max_sample_s = 30.0": "advance_max_sample_s = 6.0"},
    )
    with pytest.raises(SettingsError, match="crunch can fire on no sample point"):
        load_settings(target)


def test_a_time_bound_at_a_later_sample_point_is_allowed(
    tmp_path: Path,
) -> None:
    """The guard's allow-branch: two points inside the bound is enough.

    15.0 and not the shipped 30.0, so that the test moves if the guard starts
    demanding more than the rule does.
    """
    target = _write_variant(
        tmp_path,
        **{"advance_max_sample_s = 30.0": "advance_max_sample_s = 15.0"},
    )
    assert load_settings(target).thresholds.advance_max_sample_s == 15.0


def test_a_look_back_longer_than_the_grid_reaches_is_refused(
    tmp_path: Path,
) -> None:
    """The look-back's upper end: 25 s cannot be answered by any point.

    The furthest the shipped grid reaches inside the time bound is 30 - 6 =
    24 s, so at 25 the crunch finds no source on any round at all.
    """
    target = _write_variant(
        tmp_path,
        **{"crunch_lookback_s = 9.0": "crunch_lookback_s = 25.0"},
    )
    with pytest.raises(SettingsError, match="crunch can fire on no sample point"):
        load_settings(target)


def test_a_look_back_at_the_grids_furthest_reach_is_allowed(
    tmp_path: Path,
) -> None:
    """The same guard's allow-branch, at the exact bound: 24 s is answerable.

    ``30 - 24 = 6`` is a sample point, so the reach is honoured exactly. A
    guard that refused this would be a calibration opinion and not a proof
    that the rule can fire.
    """
    target = _write_variant(
        tmp_path,
        **{"crunch_lookback_s = 9.0": "crunch_lookback_s = 24.0"},
    )
    assert load_settings(target).thresholds.crunch_lookback_s == 24.0


def test_a_look_back_below_the_sample_point_tolerance_is_refused(
    tmp_path: Path,
) -> None:
    """The look-back's other end, and the one no range check can see.

    A look-back smaller than
    :data:`~pappascout.constants.SAMPLE_POINT_TOLERANCE_S` puts the cutoff at
    or after the target's own sample point, so the selector answers with the
    target itself -- the player was "already there" and every arrival is
    discarded. The value is inside every range the model declares and it
    silences the rule completely, which is why the proof is run with the
    rule's own selector rather than against a bound.
    """
    target = _write_variant(
        tmp_path,
        **{"crunch_lookback_s = 9.0": "crunch_lookback_s = 1e-9"},
    )
    with pytest.raises(SettingsError, match="crunch can fire on no sample point"):
        load_settings(target)


def test_moving_the_sample_points_under_the_crunch_is_refused(
    tmp_path: Path,
) -> None:
    """The guard's third input, and the one furthest from the rule.

    ``[parse].snapshot_seconds`` is in another section altogether, so thinning
    the grid until the look-back can bridge no pair at all would silence the
    crunch with nothing in ``[thresholds]`` looking wrong. The grid kept here
    still holds 15.0, so the stack's own guard stays quiet and this one has to
    be the guard that speaks: 15 is then the only point inside the time bound
    and ``15 - 9 = 6`` is no longer a point, so the rule can fire nowhere.
    """
    target = tmp_path / "muunnos.toml"
    target.write_text(
        replace_array(
            settings_text(tmp_path / "arkisto"),
            "snapshot_seconds",
            "[15.0, 45.0]",
        ),
        encoding="utf-8",
    )
    with pytest.raises(SettingsError, match="crunch can fire on no sample point"):
        load_settings(target)


def test_a_stack_sample_point_that_is_not_a_sample_point_is_refused(
    tmp_path: Path,
) -> None:
    """The stack reads ONE point, so a value between the points reads nothing.

    The hazard is not the same as the time bound's above and that is why it
    needs its own check: a bound that is too small silences the two
    orientation rules, while ``stack_sample_s = 16.0`` selects no row at all
    -- and the coverage would still report every CT round as scanned. A blind
    spot read out as "no stacks".

    16.0 and not 60.0, because the model's own range already stops values
    outside 0..60: the gap this closes is **inside** the range, between two
    sample points, where nothing else looks wrong.
    """
    target = _write_variant(
        tmp_path, **{"stack_sample_s = 15.0": "stack_sample_s = 16.0"}
    )
    with pytest.raises(SettingsError, match="is not one of the parse.snapshot_seconds"):
        load_settings(target)


def test_moving_the_sample_points_under_the_stack_is_refused(
    tmp_path: Path,
) -> None:
    """The other direction, and the one nothing would have shown.

    ``[parse].snapshot_seconds`` is nowhere near the stack block, so changing
    it alone used to silence the rule silently. The guard is between the
    sections precisely because neither of them can see this by itself.
    """
    target = tmp_path / "muunnos.toml"
    target.write_text(
        replace_array(
            settings_text(tmp_path / "arkisto"),
            "snapshot_seconds",
            "[6.0, 20.0, 30.0, 45.0]",
        ),
        encoding="utf-8",
    )
    with pytest.raises(SettingsError) as exc:
        load_settings(target)
    # **Both** settings by name. Only one of the two is wrong, and which one
    # is the reader's decision: 15 s may be the value worth keeping, or the
    # grid may be. A message naming one of them would hand over an answer the
    # settings file cannot have.
    message = str(exc.value)
    assert "stack_sample_s" in message
    assert "parse.snapshot_seconds" in message


def test_the_stack_sample_point_moves_with_the_sample_points(
    tmp_path: Path,
) -> None:
    """The guard's other branch: both moved together is a valid settings file.

    Without this the pair above would be satisfied by a check that refuses
    every value, and the rule's sample point is a **setting** -- 30 s is a
    thing somebody may legitimately want to measure, even though 15 s is what
    is calibrated.
    """
    target = tmp_path / "muunnos.toml"
    target.write_text(
        replace_array(
            replace_array(
                settings_text(
                    tmp_path / "arkisto",
                    **{"stack_sample_s = 15.0": "stack_sample_s = 20.0"},
                ),
                "snapshot_seconds",
                "[6.0, 20.0, 30.0, 45.0]",
            ),
            "skip_sample_seconds",
            "[]",
        ),
        encoding="utf-8",
    )
    assert load_settings(target).thresholds.stack_sample_s == 20.0


#: Thresholds that **select** one sample point: the rule reads that row and
#: no other, so a value off the grid selects nothing at all.
#:
#: The distinction from :data:`SAMPLE_POINT_BOUNDS` is the whole reason this
#: pair of names exists, and it is not cosmetic: a bound that is off the grid
#: still bounds (it just binds at the nearest point below it), while a
#: selector that is off the grid reads no row and reports its silence as a
#: measured negative over a blind spot.
SAMPLE_POINT_SELECTORS = ("stack_sample_s",)

#: Thresholds that **bound** the sample points from one side, selecting every
#: point up to themselves. These need not be on the grid.
SAMPLE_POINT_BOUNDS = ("advance_max_sample_s",)


def test_every_sample_point_threshold_is_classified() -> None:
    """A new ``*_sample_s`` threshold cannot be added without deciding which
    of the two kinds it is.

    Without this the guard below would keep passing while quietly covering
    one setting fewer than the settings file has: the list would still be a
    real list of real names, and nothing counts what it leaves out. The same
    shape as the tranche counts in ``test_translated_prose``.
    """
    named = {
        name
        for name in ThresholdSettings.model_fields
        if name.endswith("_sample_s")
    }
    assert named == set(SAMPLE_POINT_SELECTORS) | set(SAMPLE_POINT_BOUNDS)


def test_the_grid_holds_every_sample_point_a_threshold_selects(
    settings_file: Path,
) -> None:
    """The real settings file's selectors are all on the real grid.

    ``Settings._check_sections_agree`` refuses a file where this is false, so
    this cannot fail on its own -- it fails **together with** the load, and
    that is the point of having it: it says which property the load-time
    check is protecting, in one line, next to the settings it is about.

    The comparison goes through :func:`is_sample_point` and not ``==``,
    because that is what the rule uses: a number that travels through a
    parquet column comes back a fraction of a microsecond off, and a test
    that compared exactly would pass for a reason the rule does not share.
    """
    settings = _load(settings_file)
    grid = settings.parse.snapshot_seconds
    for name in SAMPLE_POINT_SELECTORS:
        value = getattr(settings.thresholds, name)
        assert any(is_sample_point(point, value) for point in grid), (
            f"{name} = {value:g} is not on the grid {grid}"
        )


def test_the_sample_point_grid_is_uniform_and_holds_the_four_printed_points(
    settings_file: Path,
) -> None:
    """The two properties Story 4.5 chose the grid's density on.

    **It holds 6, 15, 30 and 45.** ``stack_sample_s`` selects 15 s and Story
    4.4's calibration was measured there, so a grid that is a superset leaves
    that calibration untouched -- and measured, it did: the same five rounds
    of 93 with the same table.

    **Its spacing is uniform.** The orientation's gate counts observations
    **per sample point** (``advance_area_min_observations_per_point``), which
    treats every point as the same length of round; an uneven grid would
    weight its dense stretch without anybody choosing that. (The crunch's
    old reason -- it read "the previous point" -- is gone: Story 4.6 made
    its look-back a duration.) A uniform step that keeps all four points has
    to divide 15 - 6, 30 - 15 and 45 - 30; among **whole-second** steps that
    leaves 1 s and 3 s, and 1 s fails on this archive, so 3 s is the choice.
    Fractional divisors of 3 would pass the same arithmetic and were not
    considered: the grid is kept to whole seconds.

    Both are asserted as properties rather than against a listed grid,
    because the grid is a measurement and may be re-measured; these two are
    the constraints it has to be measured **within**.
    """
    grid = _load(settings_file).parse.snapshot_seconds
    assert set(PRINTED_SAMPLE_SECONDS) <= set(grid)
    assert grid == sorted(grid)
    steps = {round(later - earlier, 6) for earlier, later in zip(grid, grid[1:])}
    assert len(steps) == 1, f"the grid is not evenly spaced: steps {sorted(steps)}"


def test_the_report_prints_exactly_the_four_original_sample_points(
    settings_file: Path,
) -> None:
    """Story 4.5's promise: a denser grid, the same page.

    The rules read fourteen sample points; the reader sees four, the same
    four as before. ``[report].skip_sample_seconds`` is what makes the
    difference, and this derives the printed set from the two settings rather
    than listing it -- a test that listed ten skipped seconds would pass by
    repeating the settings file instead of checking it, and it would keep
    passing if the grid grew and the skip list did not.

    The match is made with :func:`seconds_label` because that is what
    ``render`` matches with (``view._Pruning.skips``): as an exact float
    comparison this would agree with the report only by luck.
    """
    settings = _load(settings_file)
    skipped = {seconds_label(value) for value in settings.report.skip_sample_seconds}
    printed = [
        value
        for value in settings.parse.snapshot_seconds
        if seconds_label(value) not in skipped
    ]
    assert printed == list(PRINTED_SAMPLE_SECONDS)


@pytest.mark.parametrize(
    "value,message",
    [
        ([10.0, 5.0], "strictly increasing"),
        ([5.0, 5.0], "strictly increasing"),
        ([0.0], "is not positive"),
        ([-1.0], "is not positive"),
        ([float("nan")], "finite"),
        ([float("inf")], "finite"),
        # Two bounds that look the same in the bucket name.
        ([5.000000001, 5.000000002], "look the same in the bucket name"),
    ],
)
def test_utility_seconds_buckets_are_checked_at_load(
    value: list[float], message: str
) -> None:
    """An unordered or impossible bound would otherwise quietly become an
    empty bucket.
    """
    with pytest.raises(ValidationError, match=message):
        AggregateSettings(utility_seconds_buckets=value)


def test_utility_seconds_buckets_may_be_empty() -> None:
    """Removing a time bucket is a valid choice, not a code change."""
    a = AggregateSettings(utility_seconds_buckets=[])
    assert a.utility_seconds_buckets == []


def test_aggregate_section_is_read_from_the_settings_file(
    settings_file: Path,
) -> None:
    """``[aggregate]`` is a section of its own so that classify does not hash
    it.
    """
    s = _load(settings_file)
    assert s.aggregate.utility_seconds_buckets == [5.0, 10.0, 20.0]
    assert not hasattr(s.thresholds, "utility_seconds_buckets")


def test_aggregate_default_matches_the_settings_file() -> None:
    """The code default must not differ from the settings file.

    An empty default would quietly produce a one-bucket report if the key
    were forgotten from the file -- and nothing would say that the time
    buckets had gone.
    """
    assert AggregateSettings().utility_seconds_buckets == [5.0, 10.0, 20.0]


def test_threshold_defaults_match_the_settings_file(settings_file: Path) -> None:
    """The code default must not differ from the settings file.

    ``[report]`` and ``[aggregate]`` have had this guard since Story 2.13;
    ``[thresholds]`` did not, and on 2026-09-11 that cost a review round. The
    margin was changed in ``settings.toml`` while ``ThresholdSettings``'s own
    default stayed behind, and nothing said so -- although
    ``tests/test_aggregate.py`` builds its limits from those defaults at 53
    call sites, so the whole fast suite went on exercising the old value while
    every comment in the tree described the new one.

    ``pistol_rounds`` has no default (it is the one threshold the model
    refuses to guess), so it is taken from the file to build the comparison;
    every other field is compared as it stands.

    **The key sets are compared first, and that is not decoration.** A value
    read through the loader falls back to the model default when the key is
    missing from the file, so a field present in the model and absent from
    ``settings.toml`` would compare equal and pass. ``[faceit]`` and
    ``[parse]`` already have this assertion (``tests/test_faceit.py`` and
    ``tests/test_stage_parse.py``); ``[thresholds]`` did not.
    """
    raw = tomllib.loads(settings_file.read_text(encoding="utf-8"))
    assert set(raw["thresholds"]) == set(ThresholdSettings.model_fields), (
        "Every threshold the model knows must be written in settings.toml, "
        "and nothing else. A key only in the model would silently fall back "
        "to its default; a key only in the file would never be read."
    )
    from_file = _load(settings_file).thresholds
    defaults = ThresholdSettings(pistol_rounds=from_file.pistol_rounds)
    differing = {
        name: (getattr(defaults, name), getattr(from_file, name))
        for name in type(defaults).model_fields
        if getattr(defaults, name) != getattr(from_file, name)
    }
    assert differing == {}


# --- The pruning rules (Story 2.13) -------------------------------------------


def test_report_section_is_read_from_the_settings_file(
    settings_file: Path,
) -> None:
    """``[report]`` is a section of its own so that aggregate does not hash it.

    The split follows the stage that reads the values (AD-3), and ``render``
    reads these. Written into ``[aggregate]``, adjusting a pruning rule would
    invalidate every aggregation -- that is, a presentation choice would
    force report.json to be computed again although its content does not
    change.
    """
    s = _load(settings_file)
    assert s.report.drop_saturated_equipment_lines is True
    assert s.report.merge_equal_equipment_lines is True
    assert s.report.skip_sample_seconds == [
        value
        for value in s.parse.snapshot_seconds
        if value not in PRINTED_SAMPLE_SECONDS
    ]
    assert s.report.max_utility_targets == 2
    assert s.report.max_kill_areas == 3
    assert not hasattr(s.aggregate, "max_kill_areas")
    assert not hasattr(s.thresholds, "max_kill_areas")
    assert "report" in SETTINGS_SECTIONS


def test_report_defaults_match_the_settings_file(settings_file: Path) -> None:
    """The code default must not differ from the settings file -- except for
    the one setting that is now a decision rather than a default.

    If the code default differed from the file, a forgotten key would prune
    differently from what the file says, and nothing would say which of the
    two the report came from. That still holds for four of the five rules,
    and this asserts it by building the defaults with **only**
    ``skip_sample_seconds`` taken from the file: every other field has to
    match on its own.

    ``skip_sample_seconds`` is the exception since Story 4.5, and
    deliberately. Its code default is the empty list, which is the right
    answer for the job the class also does -- typesetting an **old**
    ``report.json`` whose grid was the four points -- and the wrong answer
    for this repository's own settings file, whose grid is dense. A default
    cannot be both, so the file carries the decision and
    :func:`test_the_report_prints_exactly_the_four_original_sample_points`
    is what keeps the file honest.

    ``anomaly_min_matches`` is the second exception, for the same reason: it
    is the product owner's decision of 2026-09-25 (an advance is printed only
    when it recurs across matches), carried by the file. Its code default is
    ``0``, the rule off, so a class built without the file prints every row
    and states nothing it did not decide.
    """
    loaded = _load(settings_file).report
    assert loaded == ReportSettings(
        skip_sample_seconds=loaded.skip_sample_seconds,
        anomaly_min_matches=loaded.anomaly_min_matches,
    )
    assert loaded.skip_sample_seconds != ReportSettings().skip_sample_seconds
    assert loaded.anomaly_min_matches == 2
    assert ReportSettings().anomaly_min_matches == 0


def test_the_late_sample_point_is_kept(settings_file: Path) -> None:
    """Rule 3 is a measurement result: 45 s is not repetition but a thin
    observation.

    Measured on all eight demos: the 45 s point describes 53% of the team and
    exists on 285/354 round halves. It is skewed, but the product owner's
    analyses hold late-round observations, so removing it can cost content --
    the setting exists, and 45 s is not on it.

    The assertion is against the **real settings file** and not against the
    code default, because Story 4.5 filled the setting: the code default is
    now empty for a different reason (an old ``report.json``'s grid), so
    ``ReportSettings().skip_sample_seconds == []`` would pass for a reason
    that has nothing to do with 45 s.
    """
    assert 45.0 not in _load(settings_file).report.skip_sample_seconds


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ([float("nan")], "finite"),
        ([float("inf")], "finite"),
        ([0.0], "positive"),
        ([-45.0], "positive"),
        ([45.0, 45.0], "twice"),
        ([45.000000001, 45.000000002], "twice"),
    ],
)
def test_skip_sample_seconds_are_checked_at_load(
    value: list[float], message: str
) -> None:
    """A value that cannot match a sample point is a typing error.

    Without the check the setting would look as though it removed a row while
    removing nothing, and noticing that from the report is hard: the row is
    where it always was.
    """
    with pytest.raises(ValidationError, match=message):
        ReportSettings(skip_sample_seconds=value)


def test_a_sample_point_outside_the_parse_setting_is_allowed() -> None:
    """The sections do not see each other (AD-3), and this is no
    contradiction.

    The report is also typeset from old report.json files, whose sample
    points are the ones that were in use at the time of parsing. Rejecting it
    would require ``[report]`` to know ``[parse]`` -- and would turn
    rendering an old aggregation into an error.
    """
    assert ReportSettings(skip_sample_seconds=[7.5]).skip_sample_seconds == [7.5]


@pytest.mark.parametrize("key", ["max_utility_targets", "max_kill_areas"])
def test_a_negative_pruning_limit_is_refused(key: str) -> None:
    """``0`` is "no limit"; a negative value means nothing."""
    with pytest.raises(ValidationError):
        ReportSettings(**{key: -1})


@pytest.mark.parametrize("key", ["max_utility_targets", "max_kill_areas"])
def test_a_zero_pruning_limit_means_no_limit(key: str) -> None:
    """Switching a rule off is a valid choice, not a code change."""
    assert getattr(ReportSettings(**{key: 0}), key) == 0


def test_the_sample_point_list_is_ordered_at_load(tmp_path: Path) -> None:
    """Point G1: the order must not change the parameter hash.

    ``render`` hashes its section whole, and ``[45, 15]`` produces a report
    that is character for character the same as ``[15, 45]``. Unsorted, the
    manifest would claim that two identical reports came from different
    parameters -- that is, it would report a difference that does not exist.
    """
    assert ReportSettings(skip_sample_seconds=[45.0, 15.0]).skip_sample_seconds == [
        15.0,
        45.0,
    ]
    target = tmp_path / "muunnos.toml"
    # The shipped skip list, written back to front: the report still prints
    # the same four points, so the route's list still agrees.
    shipped = _load(REAL_SETTINGS).report.skip_sample_seconds
    backwards = "[" + ", ".join(f"{v:g}.0" for v in reversed(shipped)) + "]"
    target.write_text(
        replace_array(
            settings_text(tmp_path / "arkisto"), "skip_sample_seconds", backwards
        ),
        encoding="utf-8",
    )
    assert _load(target).report.skip_sample_seconds == shipped


def test_the_validator_and_the_report_share_one_seconds_format() -> None:
    """Point H9: two layers, one formatting.

    The load-time check "two values would look the same on the row" and the
    row's label are the same function (``constants.seconds_label``). As two
    copies they would agree today only: adding one decimal to the row would
    make two setting values the same row without validation noticing.

    The error text prints the same form as the report, that is, a decimal
    comma.
    """
    assert seconds_label(45.5) == "45,5"
    with pytest.raises(ValidationError, match="45,5"):
        ReportSettings(skip_sample_seconds=[-45.5])
    with pytest.raises(ValidationError, match="twice"):
        ReportSettings(skip_sample_seconds=[45.0, 45.0000001])


def test_a_missing_section_is_a_finnish_error_that_says_what_to_do(
    tmp_path: Path,
) -> None:
    """Point G2: ``report: Field required`` guides the reader nowhere.

    A section being required is the project's decision and not a shortcoming
    -- every setting is written out -- so what has to be fixed is the
    **message**. An archive shared by two machines makes this an ordinary
    situation: the repository's ``settings.toml`` updates from git, and a
    pull that was missed looks exactly like this.
    """
    text = settings_text(tmp_path / "arkisto")
    lines = text.splitlines(keepends=True)
    kept, skip = [], False
    for line in lines:
        if line.startswith("[report]"):
            skip = True
        elif line.startswith("[economy]"):
            skip = False
        if not skip:
            kept.append(line)
    target = tmp_path / "ilman-reporttia.toml"
    target.write_text("".join(kept), encoding="utf-8")

    with pytest.raises(SettingsError) as exc:
        _load(target)
    message = str(exc.value)
    assert "[report]" in message
    assert "is missing a section" in message
    assert "git show HEAD:settings.toml" in message
    assert "Field required" not in message


def test_a_misspelled_pruning_rule_is_not_silently_ignored(
    tmp_path: Path,
) -> None:
    """A typing error in a setting's name must not leave the rule quietly
    on.
    """
    target = _write_variant(tmp_path, **{"max_kill_areas = 3": "max_kill_area = 3"})
    with pytest.raises(SettingsError, match="max_kill_area"):
        _load(target)


def test_economy_values(settings_file: Path) -> None:
    s = _load(settings_file)
    e = s.economy
    assert e.loss_bonus_steps == [1400, 1900, 2400, 2900, 3400]
    assert e.win_reward_elimination == 3250
    assert e.win_reward_bomb == 3500
    # The CS2 value, not CS:GO's 800.
    assert e.plant_bonus_loss == 600
    assert e.ct_kill_bonus == 50
    # Contradiction settled: M4A4 2900, not 3100.
    assert e.prices["m4a4"] == 2900
    assert e.prices["ak47"] == 2700
    assert e.prices["mp9"] == 1250
    assert e.prices["mac10"] == 1050
    assert e.kill_rewards["awp"] == 100


def test_loss_bonus_step_matches_half_start(settings_file: Path) -> None:
    """The second half starts from loss count 1 -> a lost pistol round yields
    $1,900.
    """
    s = _load(settings_file)
    steps = s.economy.loss_bonus_steps
    assert steps[s.thresholds.loss_count_half_start] == 1900
    assert len(steps) == s.thresholds.loss_count_max + 1


def test_settings_env_var_pointing_nowhere_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The environment variable is an order, not a suggestion.

    A silent return to the working directory would read settings other than
    the ones the user asked for -- and in calibration that would mean the
    adjusted value affects nothing.
    """
    missing = tmp_path / "ei-ole.toml"
    monkeypatch.setenv(SETTINGS_ENV_VAR, str(missing))
    with pytest.raises(SettingsError) as exc:
        load_settings()
    message = str(exc.value)
    assert SETTINGS_ENV_VAR in message
    assert str(missing) in message


# --- The buy window (Story 1.9) -----------------------------------------------


def test_buy_window_is_the_games_own_rule(settings_file: Path) -> None:
    """The buy window is 20 s, that is, CS2's own buy time from the start of
    the round.

    The value is **a decision that measurement supports**, not a calibrated
    threshold, so it must not drift with the data. Measured on five league
    demos (106 rounds), buying stopped by 19.4 s at the latest, which is
    consistent with a 20-second buy time -- but 19.4 is not the number that
    belongs here, and the measurement cannot say what would have happened at
    20.5 s.
    """
    s = _load(settings_file)
    assert s.parse.buy_window_seconds == 20.0


def test_a_negative_buy_window_is_refused(tmp_path: Path) -> None:
    """A negative window would move the measuring point into freezetime.

    The economy would then be read from a moment at which the team has not
    even bought yet, and nothing would break -- the numbers would simply be
    quietly too small.
    """
    path = _write_variant(
        tmp_path, **{"buy_window_seconds = 20.0": "buy_window_seconds = -1.0"}
    )
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert "buy_window_seconds" in str(exc.value)


def test_a_buy_window_longer_than_a_round_is_refused(tmp_path: Path) -> None:
    """A window longer than a round is a typing error, not a choice.

    The measuring point is bounded by the end of the round in any case, so
    the value would measure nothing new -- it would merely make the settings
    file look as though the buy time lasted the whole round.
    """
    path = _write_variant(
        tmp_path, **{"buy_window_seconds = 20.0": "buy_window_seconds = 200.0"}
    )
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert "buy_window_seconds" in str(exc.value)


def test_a_zero_buy_window_is_allowed(tmp_path: Path) -> None:
    """Zero is valid: it means "measure from the end of freezetime".

    It is the behaviour that preceded Story 1.9 and the only way to reproduce
    the old measurement without a code change.
    """
    path = _write_variant(
        tmp_path, **{"buy_window_seconds = 20.0": "buy_window_seconds = 0.0"}
    )
    assert _load(path).parse.buy_window_seconds == 0.0


@pytest.mark.parametrize("literal", ["nan", "inf", "-inf"])
def test_a_non_finite_buy_window_is_refused(tmp_path: Path, literal: str) -> None:
    """``nan`` and infinity must not slip between the comparisons.

    TOML understands these literals, and ``nan`` passes every comparison:
    ``nan < 0`` is false and ``nan > bound`` is false. A check made only of
    comparisons would let the value through, and ``round(nan * tick_rate)``
    would break only inside the parsing -- after the 400 MB demo has already
    been decompressed and read. Infinity would break at the same place.
    """
    path = _write_variant(
        tmp_path,
        **{"buy_window_seconds = 20.0": f"buy_window_seconds = {literal}"},
    )
    with pytest.raises(SettingsError) as exc:
        _load(path)
    message = str(exc.value)
    assert "buy_window_seconds" in message
    assert "finite" in message


def test_the_buy_window_bound_is_its_own_not_the_snapshot_bound() -> None:
    """The buy window's upper bound is a constant of its own, not the sample
    points' bound.

    A shared constant would couple two independent settings: adjusting either
    would move the other's bound unnoticed. The sample points' bound is the
    length of a round (115 s), under which, for example, 100 s would go
    through -- a value at which the measuring point would no longer be the
    buy time but an arbitrary moment in the middle of the round.
    """
    assert MAX_BUY_WINDOW_SECONDS < MAX_SNAPSHOT_SECONDS


def test_a_window_below_the_round_length_but_above_the_bound_is_refused(
    tmp_path: Path,
) -> None:
    """100 s is shorter than a round but still too much -- and it does not go
    through silently.
    """
    path = _write_variant(
        tmp_path, **{"buy_window_seconds = 20.0": "buy_window_seconds = 100.0"}
    )
    assert 100.0 < MAX_SNAPSHOT_SECONDS
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert "buy_window_seconds" in str(exc.value)


# --- The point cloud's measures (Story 2.9) --------------------------------


@pytest.mark.parametrize("literal", ["0", "-32"])
def test_a_non_positive_grid_size_is_refused(tmp_path: Path, literal: str) -> None:
    """A cell of size zero is not a grid but a division by zero.

    A cell's index is ``floor(x / edge)``, so zero would break in the middle
    of parsing a 400 MB demo -- and a negative value would turn the grid
    inside out without anything breaking.
    """
    path = _write_variant(
        tmp_path, **{"callout_grid_units = 32": f"callout_grid_units = {literal}"}
    )
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert "callout_grid_units" in str(exc.value)


@pytest.mark.parametrize(
    "key", ["callout_z_weight", "callout_z_tolerance_units"]
)
def test_a_negative_weighting_parameter_is_refused(tmp_path: Path, key: str) -> None:
    """A negative weight or tolerance would turn the distance inside out.

    The weighting is ``max(0, |dz| - tolerance) * weight``: a negative weight
    would make the vertical difference a reward, and a negative tolerance
    would penalise a vertical difference that does not exist. Neither would
    break -- the area would simply be quietly wrong.
    """
    current = {"callout_z_weight": "1.0", "callout_z_tolerance_units": "72"}[key]
    path = _write_variant(
        tmp_path, **{f"{key} = {current}": f"{key} = -1.0"}
    )
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert key in str(exc.value)


@pytest.mark.parametrize(
    "key", ["callout_z_weight", "callout_z_tolerance_units"]
)
@pytest.mark.parametrize("literal", ["nan", "inf"])
def test_a_non_finite_weighting_parameter_is_refused(
    tmp_path: Path, key: str, literal: str
) -> None:
    """``nan`` and infinity must not slip between the comparisons.

    The distance is multiplied by the weight and compared against a
    threshold. ``nan`` would make every comparison false, so **not one**
    explosion would get an area -- and the result would look exactly like a
    demo whose point cloud stayed empty. Infinity would do the same the other
    way round.
    """
    current = {"callout_z_weight": "1.0", "callout_z_tolerance_units": "72"}[key]
    path = _write_variant(tmp_path, **{f"{key} = {current}": f"{key} = {literal}"})
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert key in str(exc.value)


def test_the_threshold_is_a_required_setting(tmp_path: Path) -> None:
    """The threshold is not optional: without it coverage would always be
    100%.

    The nearest cell in the point cloud is ALWAYS found, so a run without a
    threshold would give every explosion an area regardless of distance. The
    spec's Always rule is "the distance threshold stays", and a required
    field makes that structural -- not something a deleted line could quietly
    undo.
    """
    text = settings_text(tmp_path / "arkisto")
    without = "\n".join(
        line for line in text.splitlines()
        if not line.startswith("area_snap_units")
    )
    target = tmp_path / "ilman.toml"
    target.write_text(without, encoding="utf-8")
    with pytest.raises(SettingsError) as exc:
        _load(target)
    assert "area_snap_units" in str(exc.value)


@pytest.mark.parametrize("literal", ["1", "4", "2048"])
def test_a_grid_size_outside_the_bounds_is_refused(
    tmp_path: Path, literal: str
) -> None:
    """The bounds are performance, not a matter of taste.

    The nearest-cell search is a cross product between the points and the
    cells: an edge of 1 would produce of the order of a million cells from
    one demo. The upper bound in turn is the point at which the grid no
    longer tells the map's areas apart.
    """
    path = _write_variant(
        tmp_path, **{"callout_grid_units = 32": f"callout_grid_units = {literal}"}
    )
    with pytest.raises(SettingsError) as exc:
        _load(path)
    assert "callout_grid_units" in str(exc.value)


def test_the_grid_bounds_themselves_are_allowed(tmp_path: Path) -> None:
    """The bounds are inclusive: 8 and 1024 are valid, 4 and 2048 are not."""
    for literal in ("8", "1024"):
        path = _write_variant(
            tmp_path,
            **{"callout_grid_units = 32": f"callout_grid_units = {literal}"},
        )
        assert _load(path).parse.callout_grid_units == int(literal)


def test_a_zero_z_weight_is_allowed(tmp_path: Path) -> None:
    """Zero is a valid choice: it means "do not look at height".

    On a flat map it is the right answer, and it is the only way to reproduce
    the unweighted measurement without a code change.
    """
    path = _write_variant(
        tmp_path, **{"callout_z_weight = 1.0": "callout_z_weight = 0.0"}
    )
    assert _load(path).parse.callout_z_weight == 0.0


def test_the_shipped_settings_keep_demos_in_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run configured the normal way puts the demos in the archive.

    Decided 2026-09-05 after new information. Two grounds:

    1. **The archive follows from one machine to the other**, because it is
       in a synchronised folder. Demos in a local folder do not follow, and
       on the other machine they would be fetched from FACEIT again -- which
       works for about 30 days only.
    2. **A synchronised folder frees a parsed demo's space without deleting
       the file.** In a local folder freeing that space is a final deletion.

    **This test used to pass vacuously and now does not** (2026-09-10). It
    asserted that the shipped ``[project].demos_root`` was unset and that the
    demos therefore went into the archive -- but the archive override ignored
    that setting whatever its value, so the second claim followed from the
    first not at all. The setting is gone; what is left is the claim that
    actually needs proving, and the only one this configuration can break:
    the demos land inside the archive **this run resolved**, not inside some
    other one. That is what makes ``PAPPASCOUT_ARCHIVE_ROOT`` real isolation,
    and its counterpart is
    ``test_the_demos_root_variable_wins_over_the_redirected_archive``.
    """
    # The versioned ``archive_root`` is a placeholder that fails without the
    # environment variable (Story 3.10), so point the archive at tmp_path --
    # never at the machine's own.
    monkeypatch.setenv(ARCHIVE_ROOT_ENV_VAR, str(tmp_path / "arkisto"))

    settings = load_settings(REAL_SETTINGS)
    archive = ArchivePaths.from_settings(settings.project.archive_root)

    assert archive.root == tmp_path / "arkisto"
    assert archive.demos_root is None
    assert archive.demos_dir() == tmp_path / "arkisto" / "demos"
    assert archive.demos_dir() == archive.archive_demos_dir()


def test_the_demo_directory_escape_hatch_stays_documented_in_the_shipped_file() -> None:
    """The comment is guidance, not a leftover.

    Moving the demos out is a supported mode for when disk space runs out on
    a machine where the cloud is not an option, and since 2026-09-10 the only
    way to do it is ``PAPPASCOUT_DEMOS_ROOT``. The setting that used to be
    here was removed because the archive override had made it dead on every
    real run -- but the file is where the user looks, so the capability is
    named here even though it is not configured here. If it vanished from the
    file, the only way to find it would be to read the source.
    """
    text = REAL_SETTINGS.read_text(encoding="utf-8")
    assert "PAPPASCOUT_DEMOS_ROOT" in text
    # The removed setting must not linger as a line the user could uncomment:
    # it would read as a supported mode, and pydantic refuses the key.
    assert not [
        row for row in text.splitlines() if row.lstrip("# ").startswith("demos_root")
    ]
    # The rationale is beside the line and not in someone's memory -- and it
    # is described as a property rather than as a product name, because the
    # repository is public. Keeping the product name out of the file is the
    # repository-wide guard's business (tests/test_public_repo.py): the name
    # does not belong in this file either.
    assert "POISTAMATTA tiedostoa" in text


# --- The route reads what the report prints (Story 4.5) -------------------------


def _with_arrays(tmp_path: Path, **arrays: str) -> Path:
    """The real settings with the named arrays rewritten."""
    text = settings_text(tmp_path / "arkisto")
    for key, value in arrays.items():
        text = replace_array(text, key, value)
    target = tmp_path / "muunnos.toml"
    target.write_text(text, encoding="utf-8")
    return target


def test_the_route_points_setting_is_gone_and_says_where(tmp_path: Path) -> None:
    """Story 4.13 removed ``[aggregate].route_sample_seconds``: the route reads
    every point now. An old file holding it is refused with the advice, not
    with pydantic's bare "extra inputs" -- an archive shared by two machines
    makes an old file the ordinary case."""
    line = "utility_seconds_buckets = [5.0, 10.0, 20.0]"
    text = settings_text(tmp_path / "arkisto")
    assert line in text, "precondition: the anchor line is in [aggregate]"
    text = text.replace(
        line, line + "\nroute_sample_seconds = [6.0, 15.0, 30.0, 45.0]", 1
    )
    target = tmp_path / "vanha.toml"
    target.write_text(text, encoding="utf-8")
    with pytest.raises(SettingsError, match="Removed in Story 4.13") as exc:
        load_settings(target)
    assert "callouts.toml" in str(exc.value)


# --- The callout table (Story 4.13, AD-13) ------------------------------------


def _table(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "callouts.toml"
    path.write_text(text, encoding="utf-8")
    return path


_ENTRY = (
    'callout = "lobby"\njunction = true\njunction_source = "his words"\n'
    'neighbours = 3\nconfidence = "stated"\nsource = "a document"\n'
)


def test_the_shipped_callout_table_loads_against_the_shipped_pool() -> None:
    """The file in the repository is valid against the settings in the
    repository -- the check every other test here assumes."""
    table = load_callouts(load_settings(REAL_SETTINGS, env_files=()).league.map_pool)
    assert set(table) == {
        "de_nuke", "de_dust2", "de_inferno", "de_ancient", "de_anubis"
    }


def test_the_shipped_table_carries_the_crossed_nuke_names() -> None:
    """The one mapping the project has had to write down twice because it
    was read wrongly (project memory ``nuken-aluenimet``): his *radio* is the
    game's ``Control`` and ``Trophy``, his *trophy* the game's ``Vending``,
    his *control* the game's ``Observation`` -- read from the file, so a
    table that uncrossed them fails here."""
    nuke = load_callouts(
        load_settings(REAL_SETTINGS, env_files=()).league.map_pool
    )["de_nuke"]
    assert {area: nuke[area].callout for area in (
        "Control", "Trophy", "Vending", "Observation"
    )} == {
        "Control": "radio",
        "Trophy": "radio",
        "Vending": "trophy",
        "Observation": "control",
    }
    assert nuke["Vending"].junction is False
    assert nuke["Outside"].coarse is True


def test_every_shipped_entry_names_a_source() -> None:
    """AD-13: an entry without the measurement or the words behind it does
    not belong in the table. ``min_length`` refuses an empty one; this
    refuses one that is only whitespace, and requires a junction to say
    whose words made it one."""
    table = load_callouts(load_settings(REAL_SETTINGS, env_files=()).league.map_pool)
    for map_name, areas in table.items():
        for area, entry in areas.items():
            assert entry.source.strip(), (map_name, area)
            if entry.junction:
                assert (entry.junction_source or "").strip(), (map_name, area)


def test_a_map_outside_the_pool_is_refused(tmp_path: Path) -> None:
    """AD-13: an unknown section is an error and not a skip."""
    path = _table(tmp_path, "[de_nukee.Lobby]\n" + _ENTRY)
    with pytest.raises(SettingsError, match="de_nukee"):
        load_callouts(["de_nuke"], path)


def test_an_unknown_key_in_an_entry_is_refused(tmp_path: Path) -> None:
    path = _table(tmp_path, "[de_nuke.Lobby]\n" + _ENTRY + "junktion = true\n")
    with pytest.raises(SettingsError, match="junktion"):
        load_callouts(["de_nuke"], path)


def test_a_junction_without_its_words_is_refused(tmp_path: Path) -> None:
    entry = _ENTRY.replace('junction_source = "his words"\n', "")
    with pytest.raises(SettingsError, match="junction and junction_source"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke.Lobby]\n" + entry))


def test_transit_with_a_junction_source_is_refused(tmp_path: Path) -> None:
    entry = _ENTRY.replace("junction = true", "junction = false")
    with pytest.raises(SettingsError, match="junction and junction_source"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke.Lobby]\n" + entry))


def test_a_coarse_area_without_a_callout_is_refused(tmp_path: Path) -> None:
    entry = _ENTRY.replace('callout = "lobby"\n', "coarse = true\n")
    with pytest.raises(SettingsError, match="coarse is set"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke.Lobby]\n" + entry))


def test_two_areas_of_one_callout_must_agree(tmp_path: Path) -> None:
    """One callout is one place; a junction on one side of the room and
    transit on the other would split what he calls one place."""
    transit = _ENTRY.replace("junction = true", "junction = false").replace(
        'junction_source = "his words"\n', ""
    )
    text = "[de_nuke.Lobby]\n" + _ENTRY + "[de_nuke.Hall]\n" + transit
    with pytest.raises(SettingsError, match="disagree on junction or coarse"):
        load_callouts(["de_nuke"], _table(tmp_path, text))


def test_a_map_section_holding_a_plain_value_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="one \\[de_nuke.<game area>\\] table"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke]\nLobby = 1\n"))


def test_a_missing_callout_table_is_named(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="could not be read"):
        load_callouts(["de_nuke"], tmp_path / "nowhere.toml")


def test_a_callout_table_that_is_not_toml_is_named(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="not valid TOML"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke.Lobby\n"))


def test_an_area_without_a_callout_is_kept_whatever_its_junction_says() -> None:
    """``CalloutEntry.kept``: a place with no callout is always kept, so the
    flag asking for its callout is seen; otherwise a junction is kept and
    transit is not."""
    base = {"neighbours": 0, "source": "s"}
    assert CalloutEntry(junction=False, confidence="unnamed", **base).kept
    assert CalloutEntry(
        callout="x", junction=True, junction_source="w", confidence="stated",
        **base,
    ).kept
    assert not CalloutEntry(
        callout="x", junction=False, confidence="stated", **base
    ).kept


def test_an_unnamed_place_says_so_and_a_named_one_does_not() -> None:
    """``confidence = "unnamed"`` exactly when there is no callout: a place
    with no name has no mapping to be sure of."""
    base = {"neighbours": 0, "source": "s", "junction": False}
    with pytest.raises(ValidationError, match="unnamed"):
        CalloutEntry(confidence="stated", **base)
    with pytest.raises(ValidationError, match="unnamed"):
        CalloutEntry(callout="x", confidence="unnamed", **base)


@pytest.mark.parametrize(
    ("confidence", "certain"),
    [
        ("stated", True), ("guide", True), ("measured", True),
        ("inferred", False), ("guess", False),
    ],
)
def test_only_stated_guide_and_measured_are_certain(
    confidence: str, certain: bool
) -> None:
    entry = CalloutEntry(
        callout="x", junction=False, neighbours=0, source="s",
        confidence=confidence,
    )
    assert entry.certain is certain


def test_a_callout_is_normalised_so_one_name_is_one_place() -> None:
    """``"radio"`` and ``"Radio "`` must not become two callouts."""
    entry = CalloutEntry(
        callout="  Radio  Room ", junction=False, neighbours=0, source="s",
        confidence="stated",
    )
    assert entry.callout == "radio room"


def test_an_empty_map_section_is_refused(tmp_path: Path) -> None:
    """A map that is described but describes nothing would hide the
    ``no_table`` note."""
    with pytest.raises(SettingsError, match="at least one"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke]\n"))


def test_two_areas_of_one_callout_must_agree_on_coarse(tmp_path: Path) -> None:
    coarse = _ENTRY + "coarse = true\n"
    text = "[de_nuke.Lobby]\n" + _ENTRY + "[de_nuke.Hall]\n" + coarse
    with pytest.raises(SettingsError, match="disagree on junction or coarse"):
        load_callouts(["de_nuke"], _table(tmp_path, text))


def _shipped_entries():
    table = load_callouts(load_settings(REAL_SETTINGS, env_files=()).league.map_pool)
    return [
        (map_name, area, entry)
        for map_name, areas in table.items()
        for area, entry in areas.items()
    ]


def test_every_shipped_callout_appears_in_its_own_source() -> None:
    """A callout is quoted from its source, so each of its parts appears in
    the entry's own source, junction source or note. Replacing ``long box``
    with ``long corner`` fails here; nothing else would notice."""
    for map_name, area, entry in _shipped_entries():
        if entry.callout is None:
            continue
        text = " ".join(
            filter(None, (entry.source, entry.junction_source, entry.note))
        ).lower()
        for part in entry.callout.split("/"):
            assert part in text, (map_name, area, part)


#: The words by which a source marks its own reading as uncertain.
_GUESS_WORDS = ("guess", "arvaus", "veikkaan", "todennäköisesti")
_INFERRED_WORDS = ("inferred", "unconfirmed", "match of names", "match of the place")


#: The document the coordinates check of 2026-09-27 is recorded in (Story
#: 4.16); a ``measured`` entry cites it.
_COORDINATES = "koordinaatit-mitattu-2026-09-27.md"


def test_every_shipped_confidence_matches_its_sources_hedging() -> None:
    """Where the source hedges, the entry says so, and an entry that claims
    less than certainty has a hedge to show for it -- the review's finding
    was 28 hedged mappings printing like his words."""
    from test_cell_split import _areas_his_words_give, _his_cells_clause

    word, _ = _his_cells_clause()
    table = load_callouts(load_settings(REAL_SETTINGS, env_files=()).league.map_pool)
    his = {(m, a) for m, areas in table.items() for a in _areas_his_words_give(areas)}
    for map_name, area, entry in _shipped_entries():
        source = entry.source.lower()
        guessed = any(word in source for word in _GUESS_WORDS)
        inferred = any(word in source for word in _INFERRED_WORDS)
        if entry.confidence == "measured":
            # The measurement settles the hedge the older source still
            # quotes; which entries are measured is held to the claims in
            # tests/data/guide_fit.json, not to their wording
            # (test_the_measured_entries_are_exactly_the_confirmed_claims).
            continue
        if (map_name, area) in his and entry.confidence == word:
            # Story 4.31: his cells settle it the same way, before a hedge
            # the source records from an earlier reading (the header's AN
            # AREA WHOSE CELLS HIS WORDS GIVE), held to his cells by
            # test_cell_split.py and not to the wording.
            continue
        if guessed:
            assert entry.confidence == "guess", (map_name, area)
        elif inferred:
            assert entry.confidence == "inferred", (map_name, area)
        else:
            assert entry.confidence not in ("guess", "inferred"), (map_name, area)


def test_one_match_as_the_threshold_is_refused() -> None:
    """``0`` is the rule's only off: ``1`` would print everything while the
    summary named the rule as set (review round 1)."""
    with pytest.raises(ValidationError, match="anomaly_min_matches is 1"):
        ReportSettings(anomaly_min_matches=1)
    assert ReportSettings(anomaly_min_matches=0).anomaly_min_matches == 0
    assert ReportSettings(anomaly_min_matches=2).anomaly_min_matches == 2


def test_a_callout_spelled_like_an_unnamed_area_is_refused(tmp_path: Path) -> None:
    """An area the table leaves unnamed prints the game's name; a callout
    spelled exactly like it would be read as the same place with two flags,
    so the loader refuses it at the edge (Story 4.15 review). One letter
    apart it loads."""
    base = (
        '[de_nuke.crane]\njunction = false\nneighbours = 0\n'
        'confidence = "unnamed"\nsource = "a test"\n\n'
        '[de_nuke.Lobby]\ncallout = "{name}"\njunction = false\n'
        'neighbours = 0\nconfidence = "stated"\nsource = "a test"\n'
    )
    path = tmp_path / "callouts.toml"
    path.write_text(base.format(name="crane"), encoding="utf-8")
    with pytest.raises(SettingsError, match="spelled exactly like an area"):
        load_callouts(["de_nuke"], path)
    path.write_text(base.format(name="cranes"), encoding="utf-8")
    assert load_callouts(["de_nuke"], path)["de_nuke"]["Lobby"].callout == "cranes"


def test_the_loader_accepts_measured_as_certain(tmp_path: Path) -> None:
    """``measured`` (Story 4.16) loads from the file and prints unmarked;
    a confidence outside the vocabulary is still refused."""
    entry = _ENTRY.replace('"stated"', '"measured"')
    table = load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke.Lobby]\n" + entry))
    assert table["de_nuke"]["Lobby"].certain is True
    unknown = _ENTRY.replace('"stated"', '"measurd"')
    with pytest.raises(SettingsError, match="confidence"):
        load_callouts(["de_nuke"], _table(tmp_path, "[de_nuke.Lobby]\n" + unknown))


def test_the_game_s_ancient_ruins_is_b_doors_by_coordinates() -> None:
    """A name match is not a place match (Story 4.16): the game's ``Ruins``
    on de_ancient lies on the guide's B DOORS, so the table names it that,
    marked, and cites the measurement. Before it printed *ruins*, the same
    word his ruins/dig -- the game's ``SideEntrance`` -- prints."""
    ruins = load_callouts(
        load_settings(REAL_SETTINGS, env_files=()).league.map_pool
    )["de_ancient"]["Ruins"]
    assert (ruins.callout, ruins.confidence) == ("b doors", "inferred")
    assert _COORDINATES in ruins.source


def test_no_part_of_a_shipped_split_callout_is_another_area_s_callout() -> None:
    """A callout written ``a/b`` names two of his places in one game area;
    another area of the map printing ``a`` alone would give one of his
    places to two different grounds. That is exactly what de_ancient's
    ``Ruins`` (*ruins*) and ``SideEntrance`` (*ruins/dig*) did until the
    coordinates check of 2026-09-27. For the same reason no part may be
    shared by two split callouts, nor be spelled like an area the table
    leaves unnamed (that area prints the game's name).

    **The limit, stated:** only a callout written with ``/`` shows its
    parts. A coarse callout written as one word (Nuke's *outside*, Inferno's
    *banana*) holds several of his places under a single name, and nothing
    here can see which, so a second area printing one of them passes."""
    table = load_callouts(load_settings(REAL_SETTINGS, env_files=()).league.map_pool)
    for map_name, areas in table.items():
        callouts = {area: entry.callout for area, entry in areas.items()}
        unnamed = {area.lower() for area, c in callouts.items() if c is None}
        owner: dict[str, str] = {}
        for area, callout in callouts.items():
            if callout is None or "/" not in callout:
                continue
            for part in (part.strip() for part in callout.split("/")):
                clash = [a for a, c in callouts.items() if c == part]
                assert not clash, (map_name, area, part, clash)
                assert part not in unnamed, (map_name, area, part)
                assert owner.setdefault(part, area) == area, (
                    map_name, area, part, owner[part]
                )


def test_the_measured_entries_are_exactly_the_confirmed_claims() -> None:
    """``measured`` is derived from repository data, not from an entry's
    wording (Story 4.16): an entry is measured exactly when
    ``tests/data/guide_fit.json`` holds a claim for its area whose callout
    another source proposed first. A claim only the coordinates propose
    (de_ancient ``Ruins``) stays ``inferred``. Each claim's labels, lower-cased
    and joined with ``/``, are the entry's callout, so a claim cannot confirm
    one name while the table prints another. Whether the claims hold on the
    archive is ``tests/test_calibration.py``'s ``-m archive`` check."""
    fit = json.loads(
        (Path(__file__).parent / "data" / "guide_fit.json").read_text(
            encoding="utf-8"
        )
    )
    table = load_callouts(load_settings(REAL_SETTINGS, env_files=()).league.map_pool)
    measured = {
        (map_name, area)
        for map_name, areas in table.items()
        for area, entry in areas.items()
        if entry.confidence == "measured"
    }
    confirmed = {
        (claim["map"], claim["area"])
        for claim in fit["claims"]
        if claim["proposed_by"] != "coordinates"
    }
    # Story 4.31: an area whose cells his words give is stated before
    # measured (the header's AN AREA WHOSE CELLS HIS WORDS GIVE); the
    # coordinates still confirm it, and its source says which words.
    from test_cell_split import _areas_his_words_give, _his_cells_clause

    word, says = _his_cells_clause()
    his = {
        (map_name, area)
        for map_name, areas in table.items()
        for area in _areas_his_words_give(areas)
    }
    assert measured == confirmed - his
    for map_name, area in confirmed & his:
        entry = table[map_name][area]
        assert entry.confidence == word, area
        assert says in entry.source, area
    for claim in fit["claims"]:
        entry = table[claim["map"]][claim["area"]]
        assert entry.callout == "/".join(claim["meets"]).lower(), claim["area"]
        if claim["proposed_by"] == "coordinates":
            assert entry.confidence == "inferred", claim["area"]
