"""Tests for the layering rule.

The spine's dependency diagram is ``cli -> stages -> {domain, adapters,
archive, render}``, ``render -> domain`` and ``adapters -> domain``. Every one
of its rules is now machine-enforceable:

* ``domain`` imports nothing from the other pappascout packages,
* ``archive`` does not depend on ``domain`` -- it is a pipe, not a store of
  domain models,
* ``adapters`` knows nothing of the archive, the stages or the command line,
* ``render`` (Story 2.4) sees only ``domain``: it must not touch the archive,
  the adapters or the stages, which makes "render computes nothing" a
  structural promise and not merely a habit,
* ``stages`` does not call back into the command line, and
* ``cli`` **does not call the adapters or the archive directly**.

The last rule was relaxed in Story 1.1: ``info`` needed the archive path, and
there was no ``stages`` package. Story 1.2 removed the relaxation. Paths are
now asked of ``stages.archive_paths`` and the demo port of
``stages.parse.default_parser``, so the command line sees only the ``stages``
and ``domain`` packages.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "pappascout"

#: The packages a package must NOT import.
#:
#: ``render`` (Story 2.4) is the presentation layer: it reads ``domain``'s
#: report model and formats it as Markdown. It must not touch the archive, the
#: adapters or the stages -- otherwise "render computes nothing" would stop
#: being a structural promise and would be merely a habit. The arrow is
#: ``stages -> render -> domain``.
FORBIDDEN = {
    "domain": {"archive", "adapters", "stages", "cli", "render"},
    "archive": {"domain", "adapters", "stages", "cli", "render"},
    "adapters": {"archive", "stages", "cli", "render"},
    "render": {"archive", "adapters", "stages", "cli"},
    "stages": {"cli"},
    "cli": {"adapters", "archive"},
}

#: Only the packages that exist -- the list grows by itself as stages arrive.
EXISTING = sorted(p for p in FORBIDDEN if (SRC / p).is_dir())

#: Every pappascout subpackage, including the ones that do not exist yet. A
#: relative import is recognised only by these names.
PACKAGES = {
    "cli",
    "stages",
    "domain",
    "adapters",
    "archive",
    "render",
    "templates",
}


def _imported_packages(path: Path) -> set[str]:
    """Read the file and collect the pappascout subpackages it imports."""
    own_package = path.relative_to(SRC).parts[0] if path.parent != SRC else ""
    return _scan(path.read_text(encoding="utf-8"), own_package, str(path))


def _scan(source: str, own_package: str, filename: str = "<source>") -> set[str]:
    """Collect the pappascout subpackages a file imports.

    Covers three forms:

    * ``import pappascout.archive``
    * ``from pappascout.archive import x``
    * ``from ..archive import x`` (relative)

    Without handling relative imports the rule would be easy to sidestep
    by accident.
    """
    tree = ast.parse(source, filename=filename)
    found: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "pappascout" and len(parts) > 1:
                    found.add(parts[1])
            continue

        if not isinstance(node, ast.ImportFrom):
            continue

        if node.level == 0:
            if node.module:
                parts = node.module.split(".")
                if parts[0] == "pappascout" and len(parts) > 1:
                    found.add(parts[1])
            continue

        # Relative import. level 1 = own package, level 2 = the pappascout root.
        if node.module:
            top_package = node.module.split(".")[0]
            if node.level >= 2 and top_package in PACKAGES:
                found.add(top_package)
            elif node.level == 1 and own_package in PACKAGES:
                found.add(own_package)
        elif node.level >= 2:
            # from .. import archive
            for alias in node.names:
                if alias.name in PACKAGES:
                    found.add(alias.name)

    found.discard(own_package)
    return found


@pytest.mark.parametrize("package", EXISTING)
def test_package_respects_dependency_arrows(package: str) -> None:
    directory = SRC / package
    forbidden = FORBIDDEN[package]
    for path in directory.rglob("*.py"):
        violations = _imported_packages(path) & forbidden
        assert not violations, (
            f"{path.relative_to(SRC)} imports a forbidden package: "
            f"{', '.join(sorted(violations))}"
        )


@pytest.mark.parametrize(
    "source_code,expected",
    [
        ("from ..archive import manifest", {"archive"}),
        ("from ..stages.parse import run", {"stages"}),
        ("from .. import archive", {"archive"}),
        ("from pappascout.archive import manifest", {"archive"}),
        ("import pappascout.stages.parse", {"stages"}),
        ("from .schemas import ROUNDS", set()),
        ("import polars as pl", set()),
    ],
)
def test_import_forms_are_all_detected(source_code: str, expected: set) -> None:
    """The rule must not be sidestepped with a relative import.

    The source is given as a string, so that the test writes nothing into the
    src tree.
    """
    assert _scan(source_code, "domain") == expected


def test_absolute_imports_are_detected() -> None:
    """The current code imports domain and archive only absolutely."""
    found_imports = _imported_packages(SRC / "archive" / "manifest.py")
    assert "archive" not in found_imports  # own package is not a dependency
    assert "domain" not in found_imports


def test_domain_does_no_file_io_except_settings_loading() -> None:
    """``domain`` is pure: only settings loading touches the disk.

    ``schemas`` holds the rules of the game and the table contracts and must
    not open files; ``models`` loads the settings, which is its only job.
    """
    source_code = (SRC / "domain" / "schemas.py").read_text(encoding="utf-8")
    for forbidden in ("open(", "read_text", "write_text", "read_parquet"):
        assert forbidden not in source_code, forbidden


# --- The opponent is stated and never grouped by (Story 4.10) -----------------


#: Where the opponent's name may be **read**, as ``module -> the functions``.
#:
#: **The property is an absence, and an absence is guarded by reading the
#: source** -- the shape this file already uses for the dependency arrows and
#: ``test_stage_aggregate``'s ``THRESHOLD_READ`` uses for the settings a stage
#: touches. There is no report you can render that demonstrates the absence of
#: a grouping; there is only the fact that nothing in the tree groups.
#:
#: The rule (Story 4.10, "Never"): **the opponent is stated, never grouped or
#: filtered by.** Measured 2026-09-23
#: (``opponent-buy-measured-2026-09-23.md``): a new axis takes rounds away
#: from the groups that have them and gives them to the groups that do not.
#: The reading guide says so to the Finnish reader in one clause, and before
#: this test that clause was held up by the golden document's text alone --
#: the only place in 29 mutations where a golden was carrying work a rule
#: should do.
#:
#: What each permitted reader does, and why neither is a grouping:
#:
#: ``_played_map_line``
#:     prints the name on the map's own row. Stating it is the story.
#: ``build_view``
#:     asks whether it is ``None``, to decide whether the reading guide should
#:     explain the mark that absence prints. It reads the presence and never
#:     the value.
#: ``played_maps_for``
#:     copies it from the match's facts onto the row. A move, not a decision.
#: ``_route_heading``
#:     prints the name on a pistol round's own row (Story 4.11). The same
#:     thing ``_played_map_line`` does, one level in: the row states when the
#:     round was played and against whom, and the value is **looked up** on
#:     the map's own demo list by ``map_demo_id``. The route carries neither
#:     the name nor the date, so nothing is grouped by either -- the rounds'
#:     order is the map's demo order, decided in ``routes_for``, which never
#:     sees an opponent at all.
#:
#: ``_round_meta`` (``render/short.py``, Story 5.1)
#:     prints the name on a short-report round's own header line, looked up
#:     on the map's demo list by the round's ``map_demo_id`` -- what
#:     ``_route_heading`` does for a pistol round. The rounds are chosen and
#:     ordered in ``domain/short_report.py``, which never sees an opponent.
#:
#: Two readers the guard found when it was widened to every module (Story
#: 5.1); both were there before it and neither groups:
#:
#: ``_check_the_index_is_the_source`` (``domain/report.py``)
#:     refuses a demo outside the match index that carries an opponent. It
#:     reads the presence and never the value, as ``build_view`` does.
#: ``_empty_is_not_a_name`` (``domain/report.py``, found when the finder
#:     learned the string forms in Story 5.1's second round)
#:     is ``PlayedMap``'s ``@field_validator("opponent")``: it turns a blank
#:     name into ``None``. It reads the value only to normalise it.
#: ``match_index_input`` (``stages/aggregate.py``)
#:     copies it into the manifest's digest of the match index, so a renamed
#:     opponent re-runs the aggregate. A move into an identity, not a
#:     decision.
#:
#: A further reader is not forbidden on principle -- it is forbidden until
#: somebody names it here and says which of the two things it does. **Every
#: module under ``src/`` is checked** (Story 5.1): until then only the modules
#: listed here were, so a new module reading the opponent passed unseen.
OPPONENT_READERS: dict[str, set[str]] = {
    "render/view.py": {"_played_map_line", "build_view", "_route_heading"},
    "render/short.py": {"_round_meta"},
    "domain/aggregate.py": {"played_maps_for"},
    "domain/report.py": {
        "_check_the_index_is_the_source",
        "_empty_is_not_a_name",
    },
    "stages/aggregate.py": {"match_index_input"},
}

#: Every module of the package, as a path relative to :data:`SRC`.
ALL_MODULES = sorted(
    path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py")
)


#: What a read outside every function reports as: a module-level lambda, a
#: class body, a default argument's expression.
MODULE_LEVEL = "<module>"


def _reads(node: ast.AST, attribute: str) -> bool:
    """A read of ``<attribute>`` in any form the tree could use: ``x.<a>``;
    ``x["<a>"]`` (a ``model_dump()`` or ``vars()`` row); and the name as a
    call's argument -- ``getattr(x, "<a>")``, ``hasattr``,
    ``attrgetter("<a>")``, ``pl.col("<a>")``, ``row.get("<a>")`` (Story 5.1's
    two review rounds)."""
    if isinstance(node, ast.Attribute) and node.attr == attribute:
        return True
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == attribute
    ):
        return True
    return isinstance(node, ast.Call) and any(
        isinstance(arg, ast.Constant) and arg.value == attribute
        for arg in node.args
    )


def _functions_reading(tree: ast.AST, attribute: str) -> set[str]:
    """Every function or method that reads ``<attribute>``, each enclosing
    one named (a nested function reports under its outer one too), and
    :data:`MODULE_LEVEL` for a read in no function at all."""
    found: set[str] = set()

    def visit(node: ast.AST, enclosing: tuple[str, ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            enclosing = (*enclosing, node.name)
        if _reads(node, attribute):
            found.update(enclosing or (MODULE_LEVEL,))
        for child in ast.iter_child_nodes(node):
            visit(child, enclosing)

    visit(tree, ())
    return found


def test_the_guard_runs_over_every_module() -> None:
    """Story 5.1: the guard is parametrized over the whole tree, not over
    the modules it already names -- which is how a new reader passed unseen."""
    (mark,) = test_the_opponent_is_only_read_where_it_is_stated.pytestmark
    assert list(mark.args[1]) == ALL_MODULES
    assert set(OPPONENT_READERS) < set(ALL_MODULES)
    # A top-level module, a package's module and a package's __init__.
    assert {"constants.py", "domain/short_report.py", "cli/__init__.py"} <= set(
        ALL_MODULES
    )


def test_the_reader_finder_sees_the_listed_forms() -> None:
    """The guard's own reach, form by form: the attribute, the subscript,
    ``getattr``, ``hasattr``, ``attrgetter``, ``pl.col``, a nested function
    and a read outside every function -- and not a longer name."""
    source = "\n".join(
        [
            "f = lambda p: p.opponent",
            "def g(p):",
            "    return getattr(p, 'opponent', None)",
            "def h(p):",
            "    def inner():",
            "        return p.opponent",
            "    return inner",
            "def k(p):",
            "    return p.opponents",
            "def m(p):",
            "    return hasattr(p, 'opponent')",
            "def n(rows):",
            "    return [r['opponent'] for r in rows]",
            "def o(p):",
            "    return attrgetter('opponent')(p)",
            "def q(df):",
            "    return df.select(pl.col('opponent'))",
        ]
    )
    assert _functions_reading(ast.parse(source), "opponent") == {
        MODULE_LEVEL,
        "g",
        "h",
        "inner",
        "m",
        "n",
        "o",
        "q",
    }


@pytest.mark.parametrize("module", ALL_MODULES)
def test_the_opponent_is_only_read_where_it_is_stated(module: str) -> None:
    """Nothing in the tree groups, filters or sorts by the opponent.

    A new reader fails this by name, which is the point: the next person to
    add one has to decide, in this list, whether it is stating the opponent
    or splitting by it -- and the second is a spine decision and not an
    implementation detail.

    Nested functions report under their enclosing function, which is right
    here: the claim is about which piece of work touches the value.
    """
    path = SRC / module
    tree = ast.parse(path.read_text(encoding="utf-8"))
    readers = _functions_reading(tree, "opponent")
    allowed = OPPONENT_READERS.get(module, set())
    assert readers == allowed, (
        f"{module} reads .opponent in {sorted(readers)}, but this rule allows "
        f"{sorted(allowed)}. The opponent is stated and "
        "never grouped or filtered by (Story 4.10); a new reader belongs in "
        "OPPONENT_READERS with a sentence saying which of the two it does."
    )


def test_the_reader_list_is_not_vacuous() -> None:
    """Each named function really does read the value.

    Without this the rule could pass because the tree stopped reading the
    opponent at all -- which is what deleting the feature looks like, and it
    must not look like compliance.
    """
    for module, expected in OPPONENT_READERS.items():
        tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
        assert _functions_reading(tree, "opponent") == expected, module
        assert expected, module
