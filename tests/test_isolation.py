"""The tests do not depend on the machine.

These tests watch conftest's autouse fixture. If it stopped working, the
other tests would read this machine's real credentials file and rglob
through a synchronised folder holding hundreds of megabytes of archive --
and their result would depend on whose machine they were run on.
"""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path

import pytest

from conftest import (
    ARCHIVE_ROOT,
    CALIBRATION_SET,
    CALIBRATION_SET_FILE,
    LEAKY_ENV_VARS,
    REAL_SETTINGS,
    REQUIRED_PARSED_TABLES,
    _MACHINE_ROOT_SET,
    calibration_demos,
    load_calibration_set,
)
from pappascout.archive.paths import ARCHIVE_ROOT_ENV_VAR, ArchivePaths
from pappascout.domain.models import load_settings, secrets_env_path
from pappascout.errors import PappascoutError


def test_home_is_redirected_to_tmp(tmp_path: Path) -> None:
    """Path.home() points at a temporary directory, not at the real profile."""
    assert Path.home() == tmp_path / "koti"
    assert "AppData" in str(Path.home()) or "Temp" in str(Path.home())


def test_real_secrets_file_is_out_of_reach() -> None:
    """secrets_env_path() does not hit this machine's real credentials file."""
    path = secrets_env_path()
    assert not path.exists()
    assert ".pappascout" in str(path)


def test_leaky_env_vars_are_cleared() -> None:
    for name in LEAKY_ENV_VARS:
        assert name not in os.environ, name


def test_settings_fixture_points_away_from_the_real_archive(
    settings_file: Path, tmp_path: Path
) -> None:
    """The fixture's archive is this test's own directory, not the machine's.

    **The claim is an identity, so it is asserted as an identity.** Until
    2026-09-10 the second assertion here spelled out the sync product's name
    and checked that the resolved path did not contain it. That was wrong
    twice over.

    It breached AD-12, which allows the product name only where the code
    depends on the product's **observable convention** -- AD-7's
    conflict-copy naming pattern, which ``pipeline`` really does check --
    and never where it depends on the author's environment. "The archive is
    in that product's folder" is the author's environment, and this
    assertion depended on nothing else.

    And it was a weak guard. Move the archive to another sync product, or
    to a plain local disk, and the assertion goes on passing while checking
    nothing: green would mean "not checked", which is the shape this
    repository has found four times in three days. What the test means is
    that the fixture's archive is **not the machine's archive**, and the
    machine's archive is a path conftest already resolves -- with the same
    resolver the commands use -- so the assertion compares against that.

    Neither path may contain the other, either. A fixture root above the
    real archive would have the tests rglob straight through it, which is
    the whole cost the isolation exists to avoid.

    The comparison against the real root is conditional, because
    ``ARCHIVE_ROOT`` is ``None`` on a machine that has no archive (CI, or
    this one with the variable unset). That is not a silent skip: the first
    assertion is unconditional and is by itself the isolation proof, and
    where no real archive exists there is nothing for the fixture to be
    confused with. Whether a machine that *has* an archive fails to resolve
    it is a separate defect, and
    ``test_the_marked_tests_are_not_silently_skipped_on_this_machine``
    below is the test for it.
    """
    s = load_settings(settings_file, env_files=())
    root = ArchivePaths.from_settings(s.project.archive_root).root
    assert root == tmp_path / "arkisto", root
    if ARCHIVE_ROOT is not None:
        assert root != ARCHIVE_ROOT, root
        assert ARCHIVE_ROOT not in root.parents, root
        assert root not in ARCHIVE_ROOT.parents, root


def test_even_the_real_settings_cannot_reach_the_real_archive() -> None:
    """The real settings.toml resolves to no archive without the variable.

    This is what makes the archive path absent from the versioned file (Story
    3.10): the real path lives in the machine's PAPPASCOUT_ARCHIVE_ROOT, which
    the autouse fixture deletes. The versioned value is a placeholder, so the
    load fails -- stronger isolation than the previous claim (a path under the
    patched home), because no directory is created anywhere at all.
    """
    s = load_settings(REAL_SETTINGS, env_files=())
    with pytest.raises(PappascoutError) as exc:
        ArchivePaths.from_settings(s.project.archive_root)
    assert ARCHIVE_ROOT_ENV_VAR in str(exc.value)


def test_the_marked_tests_are_not_silently_skipped_on_this_machine() -> None:
    """On a machine with an archive, the marked tests must actually run.

    **This is the one guard against the whole marked suite evaporating.**
    ``conftest._real_archive_root`` turns a resolution failure into ``None``,
    and ``None`` makes ``require_demo`` and ``require_parsed`` skip. A skip is
    not a failure, so 103 marker sites across four files could all stop
    running and pytest would still exit zero -- nothing else in the suite
    would notice.

    The condition is deliberately machine-local: it fires only when
    PAPPASCOUT_ARCHIVE_ROOT was set at import time, which is exactly the case
    where a skip would be wrong. CI has no variable and no archive, so it
    skips this test instead of failing it.

    The other Story 3.10 tests call ``ArchivePaths.from_settings`` directly and
    therefore never touch conftest's module-level resolution -- which is the
    new part, and the part that can break this way.
    """
    if not _MACHINE_ROOT_SET:
        pytest.skip(
            "PAPPASCOUT_ARCHIVE_ROOT was not set at import time, so this "
            "machine has no archive to skip over."
        )
    assert ARCHIVE_ROOT is not None, (
        "PAPPASCOUT_ARCHIVE_ROOT is set, but conftest could not resolve the "
        "archive root -- every marked test would skip silently"
    )
    assert ARCHIVE_ROOT.is_dir(), (
        f"The archive root {ARCHIVE_ROOT} is not a directory, so the "
        "archive-dependent tests would skip even though the variable is set"
    )


#: Calls that list a directory, whatever the receiver: pathlib's, ``os``'s
#: and ``glob``'s.
_LISTING_CALLS = {"glob", "rglob", "iglob", "iterdir", "listdir", "scandir", "walk"}

#: A path string carrying a wildcard component -- the form a glob takes when
#: polars or pyarrow expands it and no Python listing call is made.
_WILDCARD = re.compile(r"(^|/)\*\*?(/|\.|$)")

#: The gateways to the real archive by name: a module calling one reads it.
#: ``calibration_demos`` counts only bare, the call that reads the real
#: archive; given a root it reads that root.
_ARCHIVE_GATEWAYS = {"require_parsed", "require_replay"}

#: The listings the guard lets stand, by module and enclosing function, each
#: with its reason. An exemption that covers no listing fails, so one cannot
#: outlive what it excused.
_EXEMPT = {
    ("conftest.py", "require_parsed"): (
        "finds the classified/ team directory of one named demo; it lists no "
        "parsed/ demo and adds none to what a test reads"
    ),
    ("conftest.py", "has_temp_leftovers"): (
        "lists a test's own temporary directory, never the archive"
    ),
}


def _call_name(call: ast.Call) -> str | None:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _reads_the_archive(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.Call)
        and (
            _call_name(node) in _ARCHIVE_GATEWAYS
            or (
                _call_name(node) == "calibration_demos"
                and not node.args
                and not node.keywords
            )
        )
        for node in ast.walk(tree)
    )


def _listings(tree: ast.AST) -> list[tuple[int, str]]:
    """Where the module lists a directory or names a wildcard path: the line
    and the enclosing function (``<module>`` outside one). A docstring is
    prose, not a path, and is passed."""
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    found: list[tuple[int, str]] = []

    def visit(node: ast.AST, where: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            where = node.name
        if (isinstance(node, ast.Call) and _call_name(node) in _LISTING_CALLS) or (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and _WILDCARD.search(node.value)
        ):
            found.append((node.lineno, where))
        for child in ast.iter_child_nodes(node):
            visit(child, where)

    visit(tree, "<module>")
    return sorted(found)


@pytest.mark.parametrize(
    "line",
    [
        'sorted((root / "parsed").glob("*/ticks.parquet"))',
        "list(root.iterdir())",
        "os.listdir(root)",
        "os.walk(root)",
        'root.rglob("ticks.parquet")',
        "os.scandir(root)",
        'glob.iglob(str(root) + "/x")',
        'pl.scan_parquet(root / "parsed" / "*" / "ticks.parquet")',
        'pl.scan_parquet(root / "parsed" / demo / "*.parquet")',
    ],
)
def test_the_listing_finder_sees_each_form(line: str) -> None:
    """Every form the guard below claims to see, seen: the glob that turned
    the gate red on 2026-10-23, each listing call, and both wildcards."""
    assert _listings(ast.parse(line)), line


def test_the_listing_finder_passes_a_demos_own_path_and_a_docstring() -> None:
    source = "\n".join(
        (
            'root / "parsed" / demo / "ticks.parquet"',
            "def f():",
            '    """The old code read parsed/*/ticks.parquet; no longer."""',
        )
    )
    assert _listings(ast.parse(source)) == []


def test_the_gateways_are_found_by_name() -> None:
    """A bare ``calibration_demos()`` reads the real archive; one given a
    root reads that root, as this module's own tests do."""
    for call, reads in (
        ("require_parsed()", True),
        ("require_replay('x')", True),
        ("calibration_demos()", True),
        ("calibration_demos(tmp_path)", False),
    ):
        assert _reads_the_archive(ast.parse(call)) is reads, call


def test_no_archive_test_lists_the_archive_past_the_calibration_set() -> None:
    """A test module that reads the real archive lists no directory itself:
    it reads the archive's demos through ``conftest.calibration_demos``
    (Story 4.33). ``conftest.py`` is scanned whatever it calls.

    A glob over ``parsed/`` reads whatever was scouted last: on 2026-10-23 a
    new opponent's five demos turned 30 archive tests red by moving figures
    measured on the demos before them. The modules are found by their call
    to a gateway, not listed, so a new archive test module is covered
    without an edit here; the last assertion keeps that finding from going
    vacuous.

    **A tripwire, not a sandbox.** It sees the plain forms: a named listing
    call, a wildcard path string, a gateway called by name. It does not see
    a listing through an alias (``g = Path.glob``, ``getattr(p, "glob")``,
    ``from os import walk as w``), a gateway imported under another name
    (``require_parsed as rp``), a partial wildcard (``"1-?*"``), polars or
    pyarrow given a directory to read whole, a module that reaches
    ``conftest.ARCHIVE_ROOT`` or ``require_demo``'s demo directory without
    a gateway, or a listing in production code --
    ``stages.aggregate.collect_team`` lists every ``classified/`` lineup,
    which is what the set does not bound (``calibration_set.json``'s note).
    """
    here = Path(__file__).parent
    found: dict[tuple[str, str], list[int]] = {}
    readers = set()
    for path in sorted(here.glob("test_*.py")) + [here / "conftest.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if path.name == "conftest.py" or _reads_the_archive(tree):
            readers.add(path.name)
            for line, where in _listings(tree):
                found.setdefault((path.name, where), []).append(line)
    assert {k: v for k, v in found.items() if k not in _EXEMPT} == {}
    assert set(_EXEMPT) <= set(found), set(_EXEMPT) - set(found)
    assert {
        "conftest.py",
        "test_calibration.py",
        "test_finer_than_a_half_cell.py",
        "test_replay.py",
    } <= readers


def test_no_calibration_demo_is_listed_twice() -> None:
    assert len(CALIBRATION_SET) == len(set(CALIBRATION_SET)), CALIBRATION_SET


@pytest.mark.parametrize(
    "demos",
    [
        [],
        "Nuke_vs_imuaijat",
        ["Nuke_vs_imuaijat", "Nuke_vs_imuaijat"],
        ["../parsed"],
        None,
    ],
)
def test_a_malformed_calibration_set_file_is_refused(
    tmp_path: Path, demos: object
) -> None:
    """The set is read at import, so a file that is not a non-empty list of
    unique demo ids stops the run, naming the file, instead of emptying or
    blurring the set."""
    path = tmp_path / "set.json"
    path.write_text(json.dumps({"demos": demos}), encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(str(path))):
        load_calibration_set(path)


def test_the_shipped_set_is_the_files_own() -> None:
    listed = json.loads(CALIBRATION_SET_FILE.read_text(encoding="utf-8"))["demos"]
    assert CALIBRATION_SET == tuple(listed)


def _fake_root(tmp_path: Path, demos, *, without: tuple[str, str] = ("", "")) -> Path:
    """An archive root whose ``parsed/`` holds ``demos`` with every required
    table, an empty file each -- the check reads presence only -- except the
    one table ``without`` names as ``(demo, table)``."""
    for demo in demos:
        for name in REQUIRED_PARSED_TABLES:
            if (demo, name) != without:
                table = tmp_path / "parsed" / demo / f"{name}.parquet"
                table.parent.mkdir(parents=True, exist_ok=True)
                table.touch()
    return tmp_path


def _outcome(root: Path) -> tuple[str, str]:
    """How :func:`calibration_demos` ends on ``root``: ``fail``, ``skip`` or
    ``returned``, with the message -- so a skip reads as a wrong outcome,
    not as a skipped test."""
    try:
        calibration_demos(root)
    except pytest.fail.Exception as exc:
        return "fail", str(exc)
    except pytest.skip.Exception as exc:
        return "skip", str(exc)
    return "returned", ""


def test_only_the_listed_demos_are_returned(tmp_path: Path) -> None:
    """A demo in ``parsed/`` that the file does not list is not read, and the
    listed ones are read in the file's order -- whatever else the real archive
    holds. The list is read from the file here, not from ``conftest``."""
    listed = json.loads(CALIBRATION_SET_FILE.read_text(encoding="utf-8"))["demos"]
    outside = "1-00000000-0000-0000-0000-000000000000-0"
    root = _fake_root(tmp_path, [*listed, outside])
    assert [demo.name for demo in calibration_demos(root)] == listed


def test_an_absent_listed_demo_fails_as_absent(tmp_path: Path) -> None:
    """Every listed demo, each gone in turn: the read fails -- not skips --
    naming it as not in the archive, so the set cannot shrink in silence."""
    for i, gone in enumerate(CALIBRATION_SET):
        root = _fake_root(tmp_path / str(i), [d for d in CALIBRATION_SET if d != gone])
        kind, message = _outcome(root)
        assert kind == "fail", (gone, kind)
        assert gone in message and "not in the archive" in message, message


def test_a_partly_parsed_listed_demo_fails(tmp_path: Path) -> None:
    """Every listed demo, each missing one table in turn (the tables taken
    round), fails naming the demo and the table."""
    for i, demo in enumerate(CALIBRATION_SET):
        name = REQUIRED_PARSED_TABLES[i % len(REQUIRED_PARSED_TABLES)]
        root = _fake_root(tmp_path / str(i), CALIBRATION_SET, without=(demo, name))
        kind, message = _outcome(root)
        assert kind == "fail", (demo, name, kind)
        assert demo in message and f"{name}.parquet" in message, message
