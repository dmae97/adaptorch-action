"""Test gate: judge a change by the tests that ran, and by the tests of its base.

An exit code of 0 says that a process ended well. It does not say that a test ran. The gate
reads the report of the check command. It then runs the same command on the new code with the
test files of the base, and compares the two runs test by test. If the change adds or edits
tests, it also runs them on the old code, to see which of them fail without the change.

It reports facts about a change. It does not prove that the change is correct.
Stdlib only. Nothing leaves the machine.

The Action imports this file. It also runs alone, on the files as they are on disk:

    python test_gate.py                                  # finds the base and the command
    python test_gate.py --base origin/main -- npm test

Exit codes: 0 PASS, 1 FAIL, 2 HOLD or REVIEW, 3 the gate itself could not run.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import doctest
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import warnings
import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from functools import lru_cache, partial
from importlib.metadata import distributions
from itertools import islice, zip_longest
from pathlib import Path, PurePosixPath
from typing import IO

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]

MODES = ("off", "report", "enforce")
MAX_REPORT_BYTES = 32 * 1024 * 1024
MAX_LISTED_TESTS = 10
MAX_SHOWN_EDITS = 5
MAX_SHOWN_LINES = 12
MAX_COMPARED_TESTS = 200  # when a rename is looked for
# New tests can hang or eat all memory on the old code, because that is what the change repaired.
MIN_PROOF_SECONDS = 60
MIN_PROOF_BYTES = 2 * 1024**3

# A folder with such a name belongs to the tests, with the data, mocks and snapshots in it.
_JUDGE_DIR = re.compile(
    r"(?:[Tt]ests?|__tests__|specs?|testdata|test[-_]data|__(?:(?:test)?fixtures|mocks|screenshots|(?:file_|image_)?snapshots)__"
    r"|.+-snapshots|.+\.(?:Unit|Integration|Functional)?Tests?)\Z"
)
_HELPER = r"(?:[Tt]est[-_.]?(?:[Uu]tils?|[Hh]elpers?|[Ss]etup)|[Ss]etup[-_.]?[Tt]ests?)\.[cm]?[jt]sx?"
_JUDGE_NAME = re.compile(
    r"(?:test_[^/]*\.py|[^/]*_test\.(?:py|go)|[^/]*\.(?:(?:test|spec)(?:-d)?|cy|e2e|e2e-spec)\.[cm]?[jt]sx?"
    r"|[^/]*\.(?:snap|snapshot|ambr|golden)|[^/]*\.approved\.[^/]*"
    rf"|{_HELPER}"
    r"|conftest\.py|\.?pytest\.(?:ini|toml)|tox\.ini|setup\.cfg|pyproject\.toml|noxfile\.py"
    r"|(?:vitest|jest|playwright|cypress|karma|ava)(?:[.-]\w+)*\.(?:config|conf|preset|setup|workspace)(?:[.-]\w+)*\.(?:[cm]?[jt]sx?|json)"
    r"|\.mocharc(?:[.-]\w+)*\.(?:[cm]?js|jsonc?|ya?ml)|bunfig\.toml|cypress\.json|phpunit\.xml(?:\.dist)?|\.rspec"
    r"|(?:GNU)?[Mm]akefile|\.?justfile|Taskfile\.ya?ml"
    # Python loads these before the first test, so a new one could answer for pytest.
    r"|(?:sitecustomize|usercustomize|pytest|_pytest|pluggy)\.py)\Z"
)
# Other names that node --test, Mocha and Bun look for. Code can have them too, so what the file holds decides.
_LOOSE_NAME = re.compile(r"(?:tests?-.*|(?:.*[-_.])?(?:tests?|specs?))\.[cm]?[jt]sx?\Z")
_LOOSE_TEST = re.compile(
    r"""\b(?:from|import|require)\b\s*\(?\s*["'](?:(?:node|bun):test|tape?)["']|\bDeno\.test\b"""
    r"""|^\s*(?:describe|it|suite|test)(?:\.\w+)*\s*\(\s*["'`]""", re.MULTILINE
)
# A plain script of assertions is a test too. Code with assertions, such as lib/test.js of supertest, exports something.
_ASSERTIONS = re.compile(r"""["'](?:node:)?assert(?:/strict)?["']""")
_EXPORTS = re.compile(r"\bmodule\.exports\b|\bexports\.\w+\s*=|^\s*export\s+(?!\{\s*\})", re.MULTILINE)
_LOADS = re.compile(r"""\b(?:from|import|require)\b\s*\(?\s*["']([^"'\n]+)["']""")
_TESTS_BY_HAND = re.compile(r"^\s*(?:from|import)\s+(?:nose|pytest|unittest)\b", re.MULTILINE)
_JUDGE_PACKAGES = frozenset({"pytest", "_pytest", "pluggy"})
# A project can call its test files what it likes. These say so, and unittest has its own rule.
_PYTEST_SETTINGS = frozenset(
    {".pytest.ini", ".pytest.toml", "pyproject.toml", "pytest.ini", "pytest.toml", "setup.cfg", "tox.ini"}
)
_PYTHON_FILES = re.compile(r"\bpython_files\b[\"']?[ \t]*=[ \t]*(\[[^\]]*\]|[^\n]*(?:\n[ \t]+[^\n]*)*)")
_UNITTEST = frozenset({"django-admin", "manage.py", "unittest", "xmlrunner"})
_TEST_NAME = re.compile(r"(?:test_.*|.*_test)\.py\Z")
_TEST_FUNCTION = re.compile(r"^\s*(?:async\s+)?def\s+test", re.MULTILINE)
_TEST_NAMES = re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)", re.MULTILINE)
_SCRIPT = re.compile(r"\.[cm]?[jt]sx?\Z")
_VITE_TESTS = re.compile(r"\btest\s*:\s*[\w{(]")
# Settings with a name of their own, as in "jest --config ci/unit.json", in the command or in a script that it runs.
_OWN_SETTINGS = re.compile(
    r"\b(?:ava|cypress|jest|mocha|playwright|pytest|vitest|(?:bun|deno)\s+test)\b[^\n;&|]*?\s(?:-c|--(?:config(?:-file)?|projects?|workspace))(?:\s+|=)[\"']?([\w./-]+)"
)
# What runs before the tests: a list of files, or one.
_SETUP = re.compile(r"""\b(?:setupFiles(?:AfterEnv)?|global(?:Setup|Teardown))["']?\s*:\s*(\[[^\]]*\]|[^\n"'`]*["'`][^"'`\n]+["'`])""")
_SETTINGS = re.compile(r"(?:(?:jest|playwright|vite|vitest)\.(?:config|workspace)\.(?:[cm]?[jt]s|json)|package\.json)\Z")
_COMMANDS = re.compile(r"(?:(?:GNU)?[Mm]akefile|\.?justfile|Taskfile\.ya?ml|tox\.ini|noxfile\.py)\Z")
# Files that hold data. A test may read one as its expected output, wherever it lies.
_DATA = re.compile(r"\.(?:csv|html?|jsonl?|out|sql|svg|tsv|txt|xml|ya?ml)\Z")
_CODE = re.compile(
    r"\.(?:[cm]?[jt]sx?|cc?|cpp|cs|cxx|exs?|go|hh?|hpp|java|kts?|php|pyi?|pyx|rb|rs|scala|sh|svelte|swift|vue)\Z"
)
# What makes a runner write one entry for each test, next to what it prints. Some scripts wait for the next edit
# after the tests, and the gate would wait with them.
_FLAGS = {
    "bun": ("--reporter=junit", "--reporter-outfile={xml}"),
    "deno": ("--junit-path={xml}",),
    "jest": ("--watch=false", "--watchAll=false", "--json", "--outputFile={json}"),
    "mocha": ("--reporter=xunit", "--reporter-options=output={xml}"),
    "vitest": ("--run", "--reporter=default", "--reporter=json", "--outputFile.json={json}"),
    # Vitest refuses an option that stands there twice.
    "vitest --run": ("--reporter=default", "--reporter=json", "--outputFile.json={json}"),
}
# Node.js wants one place for each reporter. A script can name a reporter of its own, with a place or without.
_NODE = {
    "node": ("--test-reporter=spec", "--test-reporter-destination=stdout"),
    "node --test-reporter": ("--test-reporter-destination=stdout",),
    "node --test-reporter-destination": (),
}
# Node.js reads its options up to the name of the first file. These take the next word along.
_TAKES = re.compile(
    r"(?:-[Cr]|--(?:conditions|(?:cpu|heap)-prof-(?:dir|interval|name)|diagnostic-dir|disable-(?:proto|warning)|dns-result-order"
    r"|env-file(?:-if-exists)?|icu-data-dir|import|input-type|localstorage-file|max-(?:http-header-size|old-space-size-percentage)"
    r"|network-family-autoselection-attempt-timeout|openssl-config|redirect-warnings|report-(?:dir(?:ectory)?|filename|signal)|require"
    r"|secure-heap(?:-min)?|title|tls-(?:cipher-list|keylog)|trace-(?:event-(?:categories|file-pattern)|require-module)|tsconfig"
    r"|unhandled-rejections|v8-pool-size|watch-(?:kill-signal|path)"
    r"|(?:experimental-)?(?:loader|test-(?:concurrency|coverage-(?:branches|exclude|functions|include|lines)|global-setup|isolation"
    r"|name-pattern|random-seed|reporter(?:-destination)?|rerun-failures|shard|skip-pattern|timeout))))\Z"
)
_MARK = re.compile(r"\s*@(?:pytest\.)?mark\.(?!skip|xfail)\w+\s*\Z")
_CASE = re.compile(r"(::[^\[]+)\[.*\]\Z")  # one case of a table, as in tests/test_a.py::test_b[1-2]
# A path behind one of these is not a test to run.
_FILE_OPTION = re.compile(
    r"-(?:[cgkmnoptW]|coverprofile|run|tags)|--(?:basetemp|conf(?:cutdir|ig(?:-file)?)|cov(?:-config)?|deselect|dir|filter|grep|html|ignore(?:-glob)?|import-map|junit-?xml"
    r"|lock|log-file|projects?|root(?:[dD]ir)?|workspace)"
)
# Tests that live inside a code file: a test module in Rust, and in-source tests of Vitest.
_INSIDE = re.compile(r"^[ \t]*(?:#\[cfg\(test\)\]|if\s*\(\s*import\.meta\.vitest)", re.MULTILINE)
_DOCTEST = re.compile(r"(?!.*\.(?:md|rst|txt)\Z)\w+(?:\.\w+)+\Z")
# A test that its own source skips is skipped on every code, so nobody has to run the base for it.
_ALWAYS_SKIPPED = re.compile(
    r"\b(?:it|test|describe|suite|mark|unittest)\.(?:skip|todo|ignore)\b|\bx(?:it|test)\b|\b(?:skip|todo): true\b"
)
MAX_NAMED_TESTS = 100
# A command that sets its own report keeps it. Two such settings do not go together.
_OWN_REPORT = re.compile(r"--(?:json|junit-path|outputFile|reporter-outfile)\b|(?:--reporter-options?=|-O=?)?(?:.*,)?(?:mochaFile|output)=")
_MANAGERS = frozenset({"bun", "npm", "pnpm", "yarn"})
# What else starts tests, with the word that it needs for that.
_OTHER_RUNNERS = {
    **dict.fromkeys(("ava", "cucumber-js", "jasmine", "nox", "pytest", "tap", "tape", "testcafe", "tox", "uvu", "wdio", "wtr"), ""),
    **dict.fromkeys(("lerna", "make", "nx", "playwright", "turbo"), "test"), "cypress": "run", "karma": "start",
}
_LAUNCHERS = _MANAGERS | {"bunx", "c8", "cross-env", "dlx", "env", "exec", "npx", "nyc", "pnpx", "run", "x"}
# What these files say about running tests. The rest of them, such as the dependencies, belongs to the change.
_PACKAGES = frozenset({"deno.json", "deno.jsonc", "package.json"})
# Deno also reads comments, and a comma behind the last entry.
_JSON_EXTRAS = re.compile(r'''("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/|,(?=\s*[}\]])''', re.DOTALL)
_JUDGE_KEYS = ("scripts", "jest", "vitest", "mocha", "ava", "tap", "nyc", "c8", "tasks", "test", "exclude")
_SECONDS = re.compile(rb'<testsuite\b[^>]*\stime="([\d.]+)"')
_UNSAFE_XML = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_ADDRESS = re.compile(r"0x[0-9a-fA-F]+")
_RANK = {"passed": 0, "skipped": 1, "error": 2, "failed": 3}
# How Mocha, Bun, gotestsum, unittest, jest-junit and the JUnit file of Vitest name a check that runs behind the tests.
_HOOK = re.compile(
    r'"after (?:all|each)" hook\b|::(?:\(unnamed\)|TestMain)\Z|\AtearDown(?:Class|Module) \(|\A Test execution failure: |\A([^:]+\.[cm]?[jt]sx?)::\1\Z'
)
_LIMIT = re.compile(r"(?i)\bcoverage\b.*\b(?:fail-under|not reached|threshold)\b")  # The old tests alone can cover too little.
_COMMAND = "the command::"  # stands for a check that the report of a run does not name
# Folders that hold installed or built things. Nothing in them is carried into a copy.
_NOT_CARRIED = frozenset(
    {".git", ".nox", ".tox", ".venv", "__pycache__", "build", "dist", "env", "node_modules", "venv"}
)
_CARRIED_SUFFIXES = frozenset({".py", ".pyd", ".so"})
_TOKENS = frozenset({"GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"})
MAX_CARRIED_FILES = 2_000
# An error is a test that could not run, such as a file that does not import.
_OUTCOMES = (("failure", "failed"), ("error", "error"), ("skipped", "skipped"))


class ReplayError(Exception):
    """The tests of the base could not be compared. The message is safe to print."""

    def __init__(self, message: str, said: str = ""):
        super().__init__(message)
        self.said = said  # What the run printed last. It comes from the project, so it needs escaping.


@dataclass(frozen=True)
class Edit:
    """What the change did to a test of the base. It points a person to the lines to read."""

    test: str
    what: str  # rewritten, rewritten around, renamed, skipped, removed or left out
    path: str = ""
    line: int = 0  # in the new file, or in the old one for a removed test
    lines: tuple[str, ...] = ()  # "-" and what was there, "+" and what is there now
    others: tuple[str, ...] = ()  # when the test itself is the same: what else changed around it
    names: tuple[str, ...] = ()  # every test that this entry stands for

    def title(self) -> str:
        """What happened, without a name that comes from source."""
        if self.what == "unable to load":
            return "Tests of the base do not run on the new code"
        if self.what == "rewritten around":
            return "A test of the base passes only with what this change edits here"
        return f"Test of the base was {self.what.partition(' to ')[0]}"


@dataclass(frozen=True)
class GateResult:
    """What the gate saw. ``None`` stands for a number that nobody knows, never for 0."""

    verdict: str  # PASS, REVIEW, HOLD or FAIL
    reasons: tuple[str, ...]
    executed: int | None = None
    skipped: int | None = None
    suite_runs: int = 1
    gone: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    hidden_failures: tuple[str, ...] = ()
    silenced: tuple[str, ...] = ()  # pass on the base, and the new code makes them skip
    unrun: int | None = None
    flaky: int = 0
    new_skipped: tuple[str, ...] = ()  # shown, never held against the change
    replay_note: str = ""
    replay_said: str = ""  # comes from the project, so it needs escaping
    waiver: str = ""
    failing: tuple[str, ...] = ()  # in the run of the change itself
    edited: int | None = None  # tests that this change adds or edits
    proven: tuple[str, ...] | None = None  # those of them that fail on the old code
    proof_note: str = ""  # why nobody knows
    edits: tuple[Edit, ...] = ()

    def lost(self) -> tuple[str, ...]:
        """Tests of the base that this change stops from saying anything."""
        return self.gone + self.hidden_failures + self.silenced

    def blocks(self, mode: str) -> bool:
        if mode != "enforce" or self.verdict == "PASS":
            return False
        return self.verdict == "FAIL" or not self.waiver


def _is_judge(path: PurePosixPath, named: frozenset[PurePosixPath] = frozenset()) -> bool:
    """Files that decide what a test run means: tests, settings, and what starts the tests."""
    folders = path.parts[:-1]
    top = folders[1:2] if folders[:1] == ("src",) else folders[:1]
    return bool(
        any(map(_JUDGE_DIR.match, folders)) or _JUDGE_NAME.match(path.name)
        or _JUDGE_PACKAGES.intersection(top) or path in named
    )


@dataclass(frozen=True)
class Judges:
    """The files that decide what a run of one project means. ``path in judges`` asks about one of them."""

    named: frozenset[PurePosixPath] = frozenset()  # the command, the settings or the report point to them
    code: frozenset[PurePosixPath] = frozenset()  # code that has the name of a test

    def __contains__(self, path: PurePosixPath) -> bool:
        return path not in self.code and _is_judge(path, self.named)


def _named_files(argv: list[str]) -> frozenset[PurePosixPath]:
    """The scripts and modules of the project that the command itself names."""
    names = [PurePosixPath(word).name.partition("@")[0] for word in argv]
    # What stands behind these can be code, as in "vitest related src/cart.js" and "go test cart.go cart_test.go".
    code = (at for at, name in enumerate(names[:4]) if name in {"jest", "vitest"} or names[at:at + 2] == ["go", "test"])
    end = len(argv) if "pytest" in names else next(code, 4)
    named = {PurePosixPath(word.partition("::")[0]) for word in argv[:end] if not word.startswith("-")}
    for flag, module in zip(argv, argv[1:]):
        if flag == "-m":
            path = PurePosixPath(*module.split("."))
            named |= {path.with_suffix(".py"), path / "__main__.py", PurePosixPath("src") / path / "__main__.py"}
    if {"inv", "invoke"}.intersection(path.name for path in named):
        named |= {PurePosixPath("tasks.py"), PurePosixPath("tasks/__init__.py")}
    return frozenset(path for path in named if path.parts and not path.is_absolute() and ".." not in path.parts)


def _text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    # A picture has no lines to show. The names of virtual modules in a snapshot of Vite can hold a zero character too.
    return "" if "\0" in text and "\ufffd" in text else text


def _matches(name: PurePosixPath, pattern: str) -> bool:
    return fnmatchcase(f"/{name}", f"*/{pattern}") if "/" in pattern else fnmatchcase(name.name, pattern)


def _test_files(base: Path, tree: Path, argv: list[str], ran: Iterable[str]) -> frozenset[PurePosixPath]:
    """Files that judge although neither their name nor their folder says so.

    The settings of the base name test files, as Django projects do with tests.py. A test in
    *ran*, the report of the change, tells which file holds it. A file that the project uses
    as code stays with the change, whatever it is called.
    """
    files = [PurePosixPath(name) for name in _names(base, links=False)]
    modules = {path for path in files if path.suffix == ".py"}
    texts = [*argv, *(_text(base / path) for path in files if path.name in _PYTEST_SETTINGS)]
    patterns = {
        word
        for text in texts
        for match in _PYTHON_FILES.finditer(re.sub(r"[#;].*", "", text))
        for word in re.findall(r"[^\s\"',\[\]]+", match[1])
    }
    if _UNITTEST.intersection(PurePosixPath(word).name for word in argv):
        patterns.add("test*.py")
    # A pattern such as "*.py" does not tell tests from code.
    patterns = {word for word in patterns if not _matches(PurePosixPath("x/a.py"), word)}
    declared = {
        name for name in modules
        if any(_matches(name, word) for word in patterns) and _TEST_FUNCTION.search(_text(base / name))
    }
    commands = [" ".join(argv), *_scripts(base).values(), *(_text(base / path) for path in files if _COMMANDS.match(path.name))]
    seen, scripts = set(), {PurePosixPath(name) for command in commands for name in _OWN_SETTINGS.findall(command)}
    scripts |= _named_files(_script(argv, base)[0]).intersection(files)  # as in "mocha src/all.js"
    listed = {path.with_suffix("").as_posix(): path for path in files if _SCRIPT.search(path.name)}
    for path in files if listed else ():
        for match in _SETUP.finditer(_text(base / path)) if _SETTINGS.match(path.name) else ():
            names = (path.parent / re.sub(r"\A(?:<rootDir>)?/", "", word) for word in re.findall(r"[\"'`]([^\"'`\n]+)[\"'`]", match[1]))
            scripts |= {listed[name] for name in (_SCRIPT.sub("", name.as_posix()) for name in names) if name in listed}
    owners = {(owner, "" if _SCRIPT.search(owner) else _stem(title)) for owner, _, title in (test.partition("::") for test in ran)}
    pages = {name.as_posix().replace("/", "."): name for name in files if name.suffix in {".md", ".rst", ".txt"}}
    scripts |= {pages[owner] for owner, _ in owners if owner in pages}  # pytest runs the examples in a page of text.
    # With settings in another folder, pytest 7 and later names no file.
    nameless = {title for owner, title in owners if owner[:1] in {"", "."} and title.startswith("test")}
    if nameless:
        seen |= {path for path in modules if nameless.intersection(_TEST_NAMES.findall(_text(base / path)))}
    for owner, title in owners:
        if _SCRIPT.search(owner):  # Vitest names a test by its file. Some files hold code and tests.
            path = PurePosixPath(owner)
            inside = not path.is_absolute() and ".." not in path.parts
            holder = next((root / path for root in (base, tree) if inside and (root / path).is_file()), None)
            if holder and "import.meta.vitest" not in _text(holder):
                scripts.add(path)
            continue
        parts = owner.split(".")[:32]  # pytest: folders, module and classes
        for end in range(len(parts), 0, -1):
            path = PurePosixPath("/".join(parts[:end]) + ".py")
            if path in seen:
                break
            if path in modules:
                # A linter reports code files as if they held a test. They do not define it.
                defined = rf"\bclass\s+{re.escape(parts[end])}\b" if end < len(parts) else rf"\bdef\s+{re.escape(title)}\s*\("
                if re.search(defined, _text(base / path)):
                    seen.add(path)
                break
    declared, seen = ({name for name in names if not _is_judge(name)} for names in (declared, seen))
    if declared:  # Test files may share helpers. Code never imports a test file.
        declared -= _imported(base, {name for name in modules - declared if not _is_judge(name)}, declared)
    if seen - declared:
        seen -= _imported(base, modules, seen - declared)
    told = any(_SCRIPT.search(owner) for owner, _ in owners)
    for root in (base, tree):
        doubtful = set()
        for path in map(PurePosixPath, _names(root, links=False)):
            if path.name.startswith("vite.config."):  # The settings of Vitest can be a part of those for the build.
                scripts |= {path} if _VITE_TESTS.search(_text(root / path)) else set()
            # The base decides about a file that it holds, so a change cannot turn its code into a test.
            elif _SCRIPT.search(path.name) and (root is base or not (base / path).exists()):
                called = bool(_LOOSE_NAME.match(path.name))
                held = _text(root / path) if called or not told or not (tree / path).exists() else ""
                # Under any other name it can be code with tests in it, which exports something.
                own, calls = not _EXPORTS.search(held), _LOOSE_TEST.search(held)
                if own and (calls or (called and _ASSERTIONS.search(held))):
                    scripts.add(path)
                elif called and calls:
                    doubtful.add(path)
        scripts |= doubtful - _required(root, doubtful)
    return frozenset(declared | seen | scripts)


def _required(root: Path, wanted: set[PurePosixPath]) -> set[PurePosixPath]:
    """Those of *wanted* that a script without the name of a test loads, as code does with require("./ab-test")."""
    found: set[PurePosixPath] = set()
    known = {_SCRIPT.sub("", path.as_posix()): path for path in wanted}
    for name in map(PurePosixPath, _names(root, links=False) if wanted else ()):
        if not _SCRIPT.search(name.name) or _LOOSE_NAME.match(name.name) or _is_judge(name):
            continue
        for word in _LOADS.findall(_text(root / name)):
            # A path starts at the file, or behind a short name such as "@/" at the project or its src.
            starts = [name.parent.as_posix()] if word.startswith(".") else [".", "src"]
            paths = (os.path.normpath(f"{start}/{re.sub('^[@~#]?/', '', word)}").replace(os.sep, "/") for start in starts)
            found |= {known[path] for path in map(partial(_SCRIPT.sub, ""), paths) if path in known}
    return found


def _imported(base: Path, importers: Iterable[PurePosixPath], wanted: set[PurePosixPath]) -> set[PurePosixPath]:
    """Those of *wanted* that one of the other *importers* imports."""
    found: set[PurePosixPath] = set()
    named = re.compile(rf"\b(?:{'|'.join(sorted({re.escape(path.stem) for path in wanted}))})\b")
    for name in importers:
        text = _text(base / name)
        if not wanted or not named.search(text):  # Most files do not have to be parsed.
            continue
        if _TESTS_BY_HAND.search(text):  # A script such as run_all.py imports tests to run them.
            continue
        for node in _syntax(text):
            if isinstance(node, ast.Import):
                level, targets = 0, [alias.name.split(".") for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                level, lead = node.level, node.module.split(".") if node.module else []
                targets = [lead, *([*lead, alias.name] for alias in node.names)]
            else:
                continue
            roots = [PurePosixPath("."), PurePosixPath("src"), name.parent] if not level else list(name.parents)[level - 1:level]
            found |= {
                path for root in roots for target in targets if target
                if (path := root.joinpath(*target[:-1], f"{target[-1]}.py")) in wanted and path != name
            }
    return found


def _called_tests(base: Path, tree: Path) -> frozenset[PurePosixPath]:
    """Code with the name of a test or of a helper of tests, such as a module test_client.py that the project imports.

    The base decides about each file that it holds, so a change cannot turn a test into code.
    """
    found: set[PurePosixPath] = set()
    for root in (base, tree):
        files = set(map(PurePosixPath, _names(root)))
        likely = {
            name for name in files
            if (_TEST_NAME.match(name.name) or re.fullmatch(_HELPER, name.name)) and not any(map(_JUDGE_DIR.match, name.parts[:-1]))
            and (root is base or not (base / name).exists())
        }
        modules = {name for name in likely if name.suffix == ".py"}
        if modules:
            found |= _imported(root, {name for name in files if name.suffix == ".py" and not _is_judge(name)}, modules)
        found |= _required(root, likely - modules)
    return frozenset(found)


def _data_files(base: Path, tree: Path, judges: Judges) -> frozenset[PurePosixPath]:
    """Changed data that a test of the base names and no code names, such as expected output."""
    data, tests, code = [], [], []
    for name in map(PurePosixPath, _names(base, links=False)):
        path = base / name
        if name in judges:
            tests += [path] if _CODE.search(path.name) else []
        elif _CODE.search(path.name):
            code.append(path)
        elif len(name.parts) > 1 and _DATA.search(path.name) and not _same(path, tree / name):
            data.append(name)
    if not data:
        return frozenset()
    asked, used = ("\n".join(map(_text, paths)) for paths in (tests, code))

    def names(text: str, path: PurePosixPath) -> bool:
        folder = re.escape(path.parent.name)
        return bool(re.search(rf"(?<![\w.-]){re.escape(path.name)}(?![\w-])|[\"'`/]{folder}[\"'`/]", text))

    return frozenset(path for path in data if names(asked, path) and not names(used, path))


def _same(one: Path, other: Path) -> bool:
    """Whether two files are alike. A missing file is like another missing file."""
    if one.is_symlink() or other.is_symlink():
        return one.is_symlink() and other.is_symlink() and os.readlink(one) == os.readlink(other)
    if not one.is_file() or not other.is_file():
        return one.exists() == other.exists() and not one.exists()
    return one.stat().st_size == other.stat().st_size and one.read_bytes() == other.read_bytes()


def parse_junit(data: bytes, root: Path) -> dict[str, str] | None:
    """Outcome per test. ``None`` when the report cannot be trusted or read."""
    if len(data) > MAX_REPORT_BYTES or _UNSAFE_XML.search(data):
        return None
    try:
        tree = ET.fromstring(data)
    except (ET.ParseError, ValueError, RecursionError):
        return None
    found: list[tuple[str, str, str]] = []
    waiting = [(tree, "")]
    while waiting:
        node, suite = waiting.pop()
        kind = node.tag.rpartition("}")[2]
        if kind != "testcase":
            if kind == "testsuite":
                suite = " > ".join(filter(None, (suite, node.get("name", ""))))
            waiting.extend((child, suite) for child in node)
            continue
        kinds = {child.tag.rpartition("}")[2]: child.get("type") for child in node}
        outcome = next((name for tag, name in _OUTCOMES if tag in kinds), "passed")
        if kinds.get("skipped") == "todo":  # node:test runs these and lets them fail.
            outcome = "skipped"
        owner = node.get("classname", "")
        # node:test calls every class "test". Only the suites tell its tests apart.
        found.append((suite if owner == "test" and suite else owner, node.get("name", ""), outcome))
    return _by_name(found, root)


def parse_json(data: bytes, root: Path) -> dict[str, str] | None:
    """Outcome per test from the JSON of Jest and Vitest, or from the events of go test."""
    text = data[:MAX_REPORT_BYTES + 1].decode("utf-8", "replace")
    if len(data) > MAX_REPORT_BYTES:
        return None
    found: list[tuple[str, str, str]] = []
    try:
        try:
            whole = json.loads(text)
        except ValueError:  # go test writes one object in each line.
            whole = None
        if isinstance(whole, dict) and "testResults" in whole:
            for suite in whole["testResults"]:
                states = []
                for case in suite["assertionResults"]:
                    # jest --collectTests calls a test passed that it only listed.
                    state = "skipped" if case.get("wouldRun") else case["status"]
                    states.append(state if state in {"passed", "failed"} else "skipped")
                    found.append((suite["name"], " > ".join([*case.get("ancestorTitles", ()), case["title"]]), states[-1]))
                if suite["status"] == "failed" and "failed" not in states:
                    found.append((suite["name"], "", "error"))
        else:
            for event in (json.loads(line) for line in text.splitlines() if line.startswith("{")):
                state = {"pass": "passed", "fail": "failed", "skip": "skipped"}.get(event.get("Action"), "")
                if state and event.get("Test"):
                    found.append((event["Package"], event["Test"], state))
                elif state == "failed":  # A package that does not build, or one with a failed test.
                    found.append((event["Package"], "", "error"))
    except (AttributeError, KeyError, RecursionError, TypeError, ValueError):
        return None
    return _by_name(found, root)


def _by_name(found: Iterable[tuple[str, str, str]], root: Path) -> dict[str, str]:
    """The worst outcome of each name, without the folder of the run in it."""
    prefixes = sorted({text for path in (root, root.resolve()) for text in (str(path), path.as_posix())}, key=len, reverse=True)
    tests: dict[str, str] = {}
    for owner, title, outcome in found:
        name = f"{owner}::{title}"
        for prefix in prefixes:  # Some runners name tests by absolute path.
            name = name.replace(f"{prefix}/", "").replace(f"{prefix}\\", "").replace(prefix, "")
        file = name.partition("::")[0]
        if "\\" in file and _SCRIPT.search(file):  # Jest on Windows
            name = file.replace("\\", "/") + name[len(file):]
        name = _ADDRESS.sub("0x", name)
        if _RANK[outcome] >= _RANK.get(tests.get(name, "passed"), 0):
            tests[name] = outcome
    return tests


def _handed(argv: list[str]) -> list[str]:
    """The words of a command that reach what it starts. npm keeps the options in front of "--" for itself."""
    if not argv or PurePosixPath(argv[0]).name != "npm":
        return argv
    at = argv.index("--") if "--" in argv else len(argv)
    return [*(word for word in argv[:at] if not word.startswith("-")), *argv[at + 1:]]


def _script(argv: list[str], tree: Path) -> tuple[list[str], list[str]]:
    """The last part of the script that a package manager runs, with the words handed to it, and the parts next to it."""
    words = _handed(argv)
    at = next((at for at, word in enumerate(words) if at and word not in {"run", "run-script"} and not word.startswith("-")), 0)
    if not at or PurePosixPath(words[0]).name not in _MANAGERS:
        return [], []
    scripts, wanted = _scripts(tree), {"t": "test", "tst": "test"}.get(words[at], words[at])
    # What follows the last && gets the options that a manager adds to a script.
    *parts, last = scripts.get(wanted, "").split("&&")
    parts += [part for lead in ("pre", "post") for part in scripts.get(lead + wanted, "").split("&&")]
    try:
        end = [] if re.search(r"[|;<>&]", last) else shlex.split(last)
    except ValueError:
        end = []
    return [*end, *(word for word in words[at + 1:] if end and word != "--")], [one for part in parts for one in re.split(r"[|;&()]+", part)]


def _started(words: list[str]) -> tuple[str, list[str]]:
    """The test runner that a command starts, with what is handed to it. A question mark stands for one without a known report."""
    names = [PurePosixPath(word).name.partition("@")[0] for word in words]
    for at, name in enumerate(names):
        test = names[at + 1:at + 2] == ["test"]
        found = {"go": "go", "react-scripts": "jest", "bun": "bun", "deno": "deno"}.get(name, "") if test else ""
        if name in {"jest", "mocha", "vitest"}:
            found = name
        elif name in {"node", "tsx"} and "--test" in words[at:]:
            found = "node"
        elif _OTHER_RUNNERS.get(name, "?") in {"", *names[at + 1:]} or (name.startswith("python") and {"pytest", "unittest"}.intersection(names[at:])):
            found = "?"
        if found:
            return found, words[at + 1:]
        value = {"c8", "nyc"}.intersection(names[:at]) and words[at - 1].startswith("-")
        if name not in _LAUNCHERS and not words[at].startswith("-") and "=" not in words[at] and not value:
            break
    return "", []


def _holds(root: Path, word: str, test: bool = True) -> bool:
    """Whether a tree has what a word names, such as tests/test_a.py, tests/test_a.py::Case::test_b or tests.test_a.Case.test_b."""
    place, _, name = word.partition("::")
    path = os.path.join(root, place)
    if "/" not in word and not os.path.exists(path):  # The names of unittest have dots.
        parts = word.split(".")
        end = next((end for end in range(len(parts), 0, -1) if os.path.isfile(os.path.join(root, *parts[:end]) + ".py")), 0)
        path, name = (os.path.join(root, *parts[:end]) + ".py", ".".join(parts[end:])) if end else (os.path.join(root, *parts), "")
    chain = tuple(re.split(r"::|\.", name.partition("[")[0]))
    return os.path.exists(path) and (not (test and name) or any(
        chain == (*places, *([title] if title else ())) for places, title, *_ in _spans(_text(Path(path)), ".py")
    ))


def _lacking(argv: list[str], change: Path, tree: Path) -> set[int] | None:
    """Where a command names a file or a test that the change has and this copy lacks. ``None`` when it names nothing else."""
    runner, words = _started(argv)
    names = [PurePosixPath(word).name.partition("@")[0] for word in argv]
    at = next((at for at, name in enumerate(names) if name in {"py.test", "pytest", "unittest"}), len(argv) - len(words) - 1)
    leads = {"related", "run"} if names[at] == "vitest" else {"test"} if names[at] in {"bun", "deno", "go", "react-scripts"} else set()
    first = at + (2 if leads.intersection(argv[at + 1:at + 2]) else 1)
    named = [
        at for at in range(first, len(argv))
        if not argv[at].startswith("-") and not _FILE_OPTION.fullmatch(argv[at - 1]) and not _TAKES.match(argv[at - 1])
    ]
    if runner in {"bun", "jest", "vitest"} and "--runTestsByPath" not in argv:
        # Here a word is a part of a path and can fit other files too. These runners go on without a missing one.
        parts = [argv[at].removeprefix("./").lower() for at in named if _holds(change, argv[at])]
        alone = parts and len(parts) == len(named) and not any(part in name.lower() for name in _names(tree) for part in parts)
        return None if alone else set()
    known = [at for at in named if _holds(change, argv[at], test=False)]
    # When its file does not define a test, the test is an inherited one. It stays in the command, and so does a pattern.
    lacking = {at for at in known if not _holds(tree, argv[at], test=_holds(change, argv[at]))}
    others = any(re.search(r"[*?/]|::", argv[at]) for at in set(named).difference(known))
    return None if known and len(lacking) == len(known) and not others else lacking


def _paths_into(project: Path) -> re.Pattern[str]:
    """Finds the folder of a project in a command or a variable, however it is written, with what stands behind it."""
    places, home = {project, project.resolve()}, Path(os.path.expanduser("~"))
    here = Path(os.environ.get("PWD") or project)
    places |= {place for place in (here, *here.parents) if os.path.isabs(place) and place.resolve() == project.resolve()}  # behind a link
    places |= {Path("/", *place.parts[2:]) for place in places if place.parts[:2] == ("/", "private")}  # macOS shows /private/tmp as /tmp
    forms = {form for place in places for form in (str(place), place.as_posix(), str(place).replace(" ", "\\ "))}
    inside = {place.relative_to(home).as_posix() for place in places if place != home and place.is_relative_to(home)}
    forms |= {f"{lead}/{place}" for place in inside for lead in ("~", "$HOME", "${HOME}", '"$HOME"', '"${HOME}"')}
    forms |= {f"/{place.drive[0].lower()}{place.as_posix()[2:]}" for place in places if place.drive[1:] == ":"}  # Git Bash on Windows
    one = "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
    # In front stands no part of a longer path. "-C/repo" and "file:///repo" are fine.
    return re.compile(
        rf"(?:(?<![\w.~/\\-])|(?<=-[A-Za-z])|(?<=://))(?:{one})(?=[\s\"'`;:,&|()<>/\\]|\Z)([/\\][^\s\"'`;:,&|()<>]*)?",
        re.IGNORECASE if os.name == "nt" else 0,
    ) if project.parent != project else re.compile(r"(?!)")


def _runs_tests(part: str, tree: Path, depth: int = 3) -> bool:
    """Whether a part of a script starts a test runner, also behind the name of another script."""
    try:
        words = shlex.split(part)
    except ValueError:
        return False
    if not words or _started(words)[0]:
        return bool(words)
    end, others = _script(words, tree) if depth else ([], [])
    return any(_runs_tests(one, tree, depth - 1) for one in [shlex.join(end), *others])


def _runner(argv: list[str], tree: Path) -> str:
    """The test runner behind a command. Empty when nothing is known about it, "?" when it is one of several."""
    found, words = _started(argv)
    if not found:
        end, others = _script(argv, tree)
        if any(_runs_tests(part, tree) for part in others):  # The report would show only the tests of the last one.
            return "?"
        found, words = _started(end)
        if end and PurePosixPath(end[0]).name == "npm":  # It would keep the options for itself.
            return ""
    if found == "?" or any(map(_OWN_REPORT.match, words)):
        return ""
    if found == "node":
        ends = (at for at, word in enumerate(words) if word == "--" or not (word.startswith("-") or at and _TAKES.match(words[at - 1])))
        words = [*words[:next(ends, len(words))], *os.environ.get("NODE_OPTIONS", "").split()]
    given = {word.partition("=")[0] for word in words}
    for option in ("--run", "--test-reporter-destination", "--test-reporter"):  # The gate then adds less.
        if option in given and f"{found} {option}" in _FLAGS.keys() | _NODE.keys():
            return f"{found} {option}"
    return found


def _scripts(tree: Path) -> dict[str, str]:
    try:
        scripts = json.loads(_text(tree / "package.json"))["scripts"]
        return {name: text for name, text in scripts.items() if isinstance(text, str)}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}


def _reporting(
    argv: list[str], tree: Path, target: Path, environment: Mapping[str, str] = os.environ,
) -> tuple[list[str], dict[str, str]]:
    """The command and the environment that leave a report at *target*, with nothing to set up."""
    xml, data = target.with_suffix(".xml"), target.with_suffix(".json")
    names = [PurePosixPath(word).name for word in argv]
    runner = _runner(argv, tree)
    if runner == "?":
        return argv, {}
    if runner == "go" and "go" in names:
        at = names.index("go") + 2
        wrapper = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--go-report", str(data)]
        return [*wrapper, *argv[:at], "-json", *argv[at:]], {}
    if ("-m", "unittest") in zip(argv, argv[1:]):
        at = argv.index("unittest")
        return [*argv[:at - 1], str(Path(__file__).resolve()), "--unittest-report", str(xml), *argv[at + 1:]], {}
    if runner in _NODE:  # Options behind the name of a file would go to that file.
        place = f"--test-reporter-destination={xml.as_posix()}"
        options = ["--test-reporter=junit", f'"{place}"' if " " in place else place, environment.get("NODE_OPTIONS", ""), *_NODE[runner]]
        return argv, {"NODE_OPTIONS": " ".join(filter(None, options))}
    if runner in _FLAGS:
        dashes, given = ["--"] if names[0] == "npm" and "--" not in argv else [], _handed(argv)
        return [*argv, *dashes, *(flag.format(xml=xml, json=data) for flag in _FLAGS[runner] if flag not in given)], {}
    inherited = environment.get("PYTEST_ADDOPTS", "")
    return argv, {"PYTEST_ADDOPTS": f"{inherited} --junitxml={_quoted(xml)}".strip()}


def _go_report(target: str, argv: list[str]) -> int:
    """Run go test -json, keep its events and print what go test alone would print."""
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    held: dict[tuple[object, object], list[str]] = {}
    with open(target, "wb") as file, subprocess.Popen(argv, stdout=subprocess.PIPE) as process:
        for line in process.stdout or ():
            file.write(line)
            try:
                event = json.loads(line)
                key, text = (event.get("Package"), event.get("Test")), str(event.get("Output", ""))
            except (AttributeError, ValueError):
                key, text, event = (None, None), line.decode("utf-8", "replace"), {}
            if key[1] is None:
                sys.stdout.write(text)
                continue
            held.setdefault(key, []).append(text)
            if event.get("Action") == "fail":
                sys.stdout.write("".join(held.pop(key)))
    return process.returncode


def _unittest_report(target: str, args: list[str]) -> None:
    """Do what python -m unittest does, and write one entry for each test. Runs in the Python of the project."""
    import unittest

    outcomes: dict[str, str] = {}

    class Result(unittest.TextTestResult):
        def _note(self, test: object, outcome: str) -> None:
            name = getattr(test, "id", lambda: str(test))()
            if _RANK[outcome] >= _RANK[outcomes.get(name, "passed")]:
                outcomes[name] = outcome

        def addSuccess(self, test):  # type: ignore[no-untyped-def]
            super().addSuccess(test)
            self._note(test, "passed")

        def addFailure(self, test, err):  # type: ignore[no-untyped-def]
            super().addFailure(test, err)
            self._note(test, "failed")

        def addError(self, test, err):  # type: ignore[no-untyped-def]
            super().addError(test, err)
            self._note(test, "error" if "_FailedTest" in type(test).__name__ else "failed")

        def addSkip(self, test, reason):  # type: ignore[no-untyped-def]
            super().addSkip(test, reason)
            self._note(test, "skipped")

        def addExpectedFailure(self, test, err):  # type: ignore[no-untyped-def]
            super().addExpectedFailure(test, err)
            self._note(test, "skipped")

        def addUnexpectedSuccess(self, test):  # type: ignore[no-untyped-def]
            super().addUnexpectedSuccess(test)
            self._note(test, "failed")

        def addSubTest(self, test, subtest, err):  # type: ignore[no-untyped-def]
            super().addSubTest(test, subtest, err)
            if err is not None:
                self._note(test, "failed")

    class Runner(unittest.TextTestRunner):
        resultclass = Result  # type: ignore[assignment]

    sys.path[0] = os.getcwd()  # as python -m does
    try:
        unittest.main(module=None, argv=["python -m unittest", *args], testRunner=Runner)
    finally:
        suite = ET.Element("testsuite")
        tags = {name: tag for tag, name in _OUTCOMES}
        for name, outcome in outcomes.items():
            owner, _, title = name.rpartition(".") if "(" not in name else (name, "", "")
            case = ET.SubElement(suite, "testcase", classname=owner, name=title)
            if outcome in tags:
                ET.SubElement(case, tags[outcome])
        ET.ElementTree(suite).write(target)


class _Earlier:
    """What pytest wrote before another pytest of the same command wrote over it, as when "make test" starts it twice."""

    def __init__(self, path: Path, root: Path):
        self._path, self._root = path, root
        self._runs: list[tuple[float, float, dict[str, str]]] = []  # start, end and tests
        self._seen, self._stop = 0, threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        while not self._stop.wait(0.05) and self._path.parent.is_dir():
            self._look()

    def _look(self) -> None:
        try:
            written = self._path.stat().st_mtime_ns
            data = self._path.read_bytes() if written != self._seen else b""
        except OSError:
            return
        seconds, tests = _SECONDS.search(data[:2000]), parse_junit(data, self._root) if data else None
        if seconds and tests is not None:  # None is a report that is not complete yet.
            self._seen = written
            self._runs.append((written / 1e9 - float(seconds[1]), written / 1e9, tests))

    def end(self) -> dict[str, str]:
        """The tests of the runs that ended before the next one began. One inside another run belongs to a test there."""
        self._stop.set()
        self._thread.join()
        self._look()
        found: list[dict[str, str]] = []
        begun = float("inf")
        for start, end, tests in reversed(self._runs):
            if end <= begun:
                found, begun = [tests, *found], start
        return {name: outcome for tests in found for name, outcome in tests.items()}


@dataclass(frozen=True)
class Report:
    """Where a run leaves its report: a path of the caller's, or one that the gate asks for."""

    pattern: str
    injected: Path  # without a suffix, because the runner decides on XML or JSON
    earlier: list[_Earlier] = field(default_factory=list)

    def command(
        self, argv: list[str], tree: Path, environment: Mapping[str, str] = os.environ,
    ) -> tuple[list[str], dict[str, str]]:
        if self.pattern:
            return argv, {}
        command, settings = _reporting(argv, tree, self.injected, environment)
        if "PYTEST_ADDOPTS" in settings:
            self.earlier.append(_Earlier(self.injected.with_suffix(".xml"), tree))
        return command, settings

    def clear(self, root: Path) -> None:
        # A report of an earlier run must never count as one of this run.
        for path in self._paths(root):
            path.unlink(missing_ok=True)

    def inside(self, root: Path) -> list[Path]:
        """The reports that lie in the project."""
        return self._paths(root) if self.pattern else []

    def tracked(self, root: Path) -> bool:
        """Whether git holds one of these files. A gate must not delete it."""
        names = [path.relative_to(root).as_posix() for path in self.inside(root)]
        return bool(names) and bool(_git(root, "ls-files", "-z", "--", *names))

    def read(self, root: Path) -> dict[str, str] | None:
        before = {name: outcome for run in self.earlier for name, outcome in run.end().items()}
        merged = self._last(root)
        return None if merged is None else {**before, **merged}

    def _last(self, root: Path) -> dict[str, str] | None:
        merged: dict[str, str] | None = None
        for path in self._paths(root):
            try:
                with path.open("rb") as file:
                    data = file.read(MAX_REPORT_BYTES + 1)
            except OSError:
                return None
            tests = (parse_json if path.suffix == ".json" else parse_junit)(data, root)
            if tests is None:
                return None
            merged = merged or {}
            for name, outcome in tests.items():
                if _RANK[outcome] >= _RANK.get(merged.get(name, "passed"), 0):
                    merged[name] = outcome
        return merged

    def _paths(self, root: Path) -> list[Path]:
        if not self.pattern:
            places = (self.injected.with_suffix(suffix) for suffix in (".xml", ".json"))
            return [path for path in places if path.is_file()]
        inside = root.resolve()
        return [
            path
            for path in sorted(root.glob(self.pattern))
            if path.is_file() and path.resolve().is_relative_to(inside)
        ]


def _quoted(path: Path) -> str:
    text = path.as_posix()  # pytest splits PYTEST_ADDOPTS like a POSIX shell.
    return f"'{text}'" if " " in text else text


def check_pattern(pattern: str) -> str:
    cleaned = pattern.strip()
    parts = PurePosixPath(cleaned)
    if cleaned and (parts.is_absolute() or ".." in parts.parts or "\\" in cleaned):
        raise ValueError("test-report must be a relative path inside the workspace.")
    if cleaned and parts.suffix != ".xml":  # Matching files are deleted before the run.
        raise ValueError("test-report must end in .xml.")
    return cleaned


class Gate:
    """One evaluation. ``command`` belongs to the run of the change, ``judge`` comes after it."""

    def __init__(
        self, workspace: Path, argv: list[str], *, environment: Mapping[str, str],
        timeout_seconds: int, pattern: str, temp: Path, on_disk: bool = False, prove: bool = True,
    ):
        self._workspace = workspace
        self._argv = argv
        self._paths = _paths_into(workspace)
        self._parts: dict[str, bool] = {}
        self._active: dict[str, str] | None = None
        self._strict = False  # whether to look for what a copy lacks before the command runs there
        # The same command with each path as the project knows it, to read what it names.
        self._plain = [self._paths.sub(lambda match: (match[1] or "").replace("\\", "/").strip("/") or ".", word) for word in argv]
        self._environment = environment
        self._timeout = timeout_seconds
        self._temp = temp
        self._on_disk = on_disk  # judge the files on disk, not the last commit
        self._prove = prove
        self._report = Report(check_pattern(pattern), temp / "head")
        self._runs = 1
        self._ends: dict[str, str] = {}  # how each run ended: "" is well, "untold" is with an error that its report does not name
        self._clean: dict[str, str] | None = None
        self._said = ""  # why the last run left no report, in its own words
        self._started = time.monotonic()
        self._first_seconds = 0.0
        if self._report.tracked(workspace):
            raise ValueError("test-report matches a file that git tracks. Write the report somewhere else.")
        self._report.clear(workspace)

    def command(self) -> tuple[list[str], dict[str, str]]:
        """What to run on the change, and what to add to its environment."""
        self._started = time.monotonic()
        return self._report.command(self._argv, self._workspace)

    def judge(self, exit_code: int, base_sha: str, *, waiver: str = "") -> GateResult:
        self._first_seconds = time.monotonic() - self._started
        head = self._report.read(self._workspace)
        failing = tuple(sorted(name for name, outcome in (head or {}).items() if outcome in {"failed", "error"}))
        if exit_code != 0:
            return GateResult("FAIL", ("COMMAND_FAILED",), *_counts(head), failing=failing)
        if head is None:
            return GateResult("HOLD", ("NO_TEST_REPORT",), waiver=waiver)
        executed, skipped = _counts(head)
        if failing:
            return GateResult("FAIL", ("REPORT_SHOWS_FAILURE",), executed, skipped, failing=failing)

        codes = [] if executed else ["NO_TEST_EXECUTED"]
        try:
            replay = self._replay(head, base_sha)
        except ReplayError as error:  # Unknown is not a pass.
            codes.append("BASE_NOT_COMPARED")
            return GateResult(
                "REVIEW" if executed else "HOLD", tuple(codes), executed, skipped, self._runs,
                replay_note=str(error), replay_said=error.said, waiver=waiver,
            )
        codes += ["BASE_TEST_GONE"] if replay.gone else []
        codes += ["BASE_FAILURE_HIDDEN"] if replay.hidden else []
        codes += ["BASE_TEST_SILENCED"] if replay.silenced else []
        verdict = "HOLD" if codes else "PASS"
        codes += ["BASE_EXPECTATION_CHANGED"] if replay.changed else []
        codes += ["IN_FILE_TEST_CHANGED"] if replay.inside else []
        codes += ["BASE_NOT_COMPARED"] if replay.blind else []
        if codes and verdict == "PASS":
            verdict = "REVIEW"
        if replay.unrun:
            codes.append("BASE_TEST_NOT_RUN")
        if replay.empty:
            codes.append("BASE_HAS_NO_TESTS")
        return GateResult(
            verdict, tuple(codes), executed, skipped, self._runs,
            gone=tuple(sorted(replay.gone)), changed=tuple(sorted(replay.changed)),
            hidden_failures=tuple(sorted(replay.hidden)), silenced=tuple(sorted(replay.silenced)), unrun=len(replay.unrun),
            flaky=len(replay.flaky), new_skipped=tuple(sorted(replay.new_skipped)), waiver=waiver,
            replay_note=f"{replay.blind} test(s) or test file(s) of the base start on neither code, as when they need a package that is gone "
            "or a file that Git ignores, and this change edits what they use" if replay.blind else "",
            edited=replay.edited, edits=(*replay.edits, *replay.inside),
            proven=None if replay.proven is None else tuple(sorted(replay.proven)), proof_note=replay.proof_note,
        )

    def _copy(self, tree: Path) -> None:
        """The change as it is, in a folder of its own."""
        if self._on_disk:
            _copy_disk(self._workspace, tree)
        else:
            _export(self._workspace, "HEAD", tree)
        _drop_caches(tree)

    def _replay(self, head: Mapping[str, str], base_sha: str) -> Replay:
        """Run the tests of the base on the new code, and on the base only when one does not pass."""
        base_tree, tree, old_tree = (self._temp / name for name in ("base", "pinned", "old"))
        # Jest goes on without a missing file, and a full path to what Git ignores, such as dist/, stays in the project.
        full = [plain for word, plain in zip(self._argv[1:], self._plain[1:]) if word != plain]
        self._strict = "--runTestsByPath" in self._argv or not all(map(self._is_part, full))
        _export(self._workspace, base_sha, base_tree)
        _drop_caches(base_tree)
        self._copy(tree)
        doctests = any(_DOCTEST.match(name.partition("::")[2]) for name in head)
        named = {path for path in _named_files(self._plain) if not (doctests and _only_examples(path, base_tree, tree))}
        fresh = {path for path in named if path.suffix == ".py" and not _is_judge(path) and not (base_tree / path).exists()}
        code = (path for path in map(PurePosixPath, _names(tree, links=False)) if path.suffix == ".py" and not _is_judge(path))
        named -= _imported(tree, code, fresh) if fresh else set()
        judges = Judges(_test_files(base_tree, tree, self._plain, head) | named, _called_tests(base_tree, tree))
        own = _test_files(tree, base_tree, self._plain, head)
        fresh = {path for path in own if not (base_tree / path).exists()}
        judges = replace(judges, named=judges.named | fresh | _data_files(base_tree, tree, judges))
        inside = _inside_edits(base_tree, tree, judges, doctests)
        touched = _changed_judges(base_tree, tree, judges)
        before, after = (_Tests(root, touched) for root in (base_tree, tree))
        if touched and self._prove:
            shutil.copytree(base_tree, old_tree, symlinks=True)
            _pin_judges(tree, old_tree, replace(judges, named=judges.named | own))
        _pin_judges(base_tree, tree, judges)
        loose = _untracked(self._workspace)
        for copy in (base_tree, tree, old_tree):
            if copy.is_dir():
                _carry(self._workspace, copy, *loose)
        # With the same test files, the run of the change was already the run of the base's tests.
        pinned = self._run(tree, "pinned") if touched or self._loose(judges) else dict(head)
        if pinned is None:
            raise ReplayError("the tests of the base left no report on the new code", self._said)
        source = _Tests(base_tree, (path for path in map(PurePosixPath, _names(base_tree)) if path in judges))
        pinned = _loaded(pinned, source)
        broken = {name for name, outcome in pinned.items() if outcome in {"failed", "error"}}
        source.owners = self._reported(head, pinned)
        quiet = {
            name for name, outcome in pinned.items()
            if outcome == "skipped" and not _ALWAYS_SKIPPED.search("\n".join(source.find(name)[2]))
        }
        base: dict[str, str] = {}
        # The report of Deno, jest-junit and Bun 1.4 leaves out a file that does not load. Then the base tells what is missing.
        failed = bool(broken or self._ends.get("pinned"))
        if failed or quiet or not pinned:
            found = self._run(base_tree, "base", only=set() if failed else quiet)
            if found is None or (broken and not found):
                raise ReplayError("the base has no test run to compare with", self._said)
            base = _loaded(found, source)
        before.owners = after.owners = self._reported(head, pinned, base)
        before.twin, after.twin = after, before
        if head and not pinned and not base:  # Is there no test in the base, or does the command not work in a copy?
            if not self._whole(loose):
                raise ReplayError("the command finds no test in a clean copy, as with jest --changedSince, which needs the history", self._said)
        if self._unseen(head, [*pinned, *base], before, after):
            raise ReplayError("in a copy, the command does not run some tests of the base that this change edits or removes")
        held = {name for name, outcome in base.items() if outcome == "passed"}
        # A test that cannot even start on a copy of the base says nothing about the change.
        failing = {name for name, outcome in base.items() if outcome == "failed"}
        if broken and not held and not failing:
            raise ReplayError("no test of the base runs in a clean copy")
        # No copy can start these, as when they need a file that Git ignores. That matters when the change edits what they use.
        dark = {name for name in broken if pinned[name] == "error" == base.get(name)}
        shared = any(path.name == "conftest.py" or not (before.holds_tests(path) or after.holds_tests(path)) for path in touched)
        edited = {name for path in touched for name in (path.as_posix(), *_dotted(path.as_posix()))}
        blind = {name for name in dark if shared or edited.intersection(name.split("::"))}
        packages = {path.parent.as_posix() for path in touched if path.suffix == ".go"}
        blind |= {name for name in dark if packages and before.package(name.removesuffix("::")) in packages}
        good = {name for name, outcome in pinned.items() if outcome == "passed"}
        lost, flaky = held - good, set()
        # A check in afterAll, or a type error next to the tests, can fail while every test passes. Its entry names no test.
        beside = {
            name for name in broken - base.keys()
            if _HOOK.search(name) or (name.startswith("test::") and pinned[name] == "error")
            or (name.endswith("::") and any(test.startswith(name) for test in good))
        }
        if lost or beside:  # A second look before anything is held against the author.
            again = self._run(tree, "again") or {}
            beside = {name for name in beside if again.get(name) in {"error", "failed"}}
            flaky = {name for name in lost if again.get(name) == "passed"}
            # A name that holds the time or a random number is a new name in every run.
            moving = {_stem(name) for name in pinned.keys() ^ again.keys()}
            flaky |= {name for name in lost if name not in pinned and _stem(name) in moving}
            lost -= flaky
        still = failing - good
        now = {name for name, outcome in head.items() if outcome == "passed"}
        # make, --bail and -failfast stop at the first failure. A test with the same source that they did not get to says nothing.
        # Vitest lists it as skipped.
        owners = {outcome: {name.partition("::")[0] or name[2:] for name in broken if pinned[name] == outcome} for outcome in ("error", "failed")}
        missed = {
            name for name in lost & now
            if pinned.get(name, "skipped") == "skipped" and not before.differs(name, after)
            and (owners["error"] - owners["failed"]).isdisjoint(_owners(name.partition("::")[0]))
        }
        lost -= missed if lost - missed else set()
        new = now - pinned.keys() - base.keys()
        places = {part for name in dark for part in name.split("::") if part}
        for name in sorted(new) if places else ():
            path, _, lines = source.find(name)
            if path and not places.isdisjoint({path, *_dotted(path)}) and after.find(name)[2] in ([], lines):
                new.discard(name)  # Its file starts in no copy, but the test is an old one.
        # A whole file that skips is one entry, with the name of the file as its title.
        mute = {name[2:] for name in quiet if name.startswith("::")}
        silenced = {
            name for name in lost - now
            if pinned.get(name) == "skipped" or mute.intersection(_owners(name.partition("::")[0]))
        }
        gone, hidden, changed = lost - now - silenced, still - now, (lost | still) & now
        moved = _renamed(gone | hidden, new, before, after) if new else {}
        gone, hidden = gone - moved.keys(), hidden - moved.keys()
        near: dict[tuple[object, ...], tuple[str, int, list[str]]] = {}
        # The change edits nothing that these use. So the copy lacks something, such as .env, or a test file helps another one.
        alone = set() if shared else {
            name for name in changed
            if not before.differs(name, after) and not _surroundings(before, after, before.find(name)[:2], after.find(name)[:2], near)[2]
        }
        alone = {name for name in alone if self._whole(loose).get(name) in {"error", "failed"}}
        changed = (changed - alone) | moved.keys()
        if beside and not (gone or hidden or silenced or changed):  # Else it can come from the tests that were found above.
            changed = {name for name in beside if self._whole(loose).get(name) not in {"error", "failed"}}
        if touched and self._ends.get("pinned") == "untold" and not (gone or hidden or silenced or changed or blind):
            runner = _runner(self._argv, tree).partition(" ")[0]
            # The file can fail to load on both codes. Reports that a project writes itself are of any kind.
            unable = self._ends["base"] == "untold" and bool(self._report.pattern or runner in {"bun", "deno", "node"})
            # No report names a check of node:test behind the subtests of a test or in a hook, nor one in a hook of Deno.
            nameless = not self._ends["base"] and runner in {"deno", "node"}
            if (unable or nameless) and self._whole(loose) and not self._ends["clean"]:  # An error in every copy says nothing.
                if unable:
                    blind = {_COMMAND}
                elif self._run(tree, "again") and self._ends["again"] == "untold":
                    beside = changed = {_COMMAND}
        renamed = {_stem(name) for name in head.keys() - pinned.keys()}
        known = {_stem(name) for name in pinned.keys() | base.keys()}
        edited = new | {name for name in now - new if before.differs(name, after)}
        proven, proof_note = self._proven(edited, old_tree) if edited and self._prove else (None if edited else set(), "")
        if proven and (alone or dark or proven & still or not all(after.find(name)[0] for name in proven)):
            # Does a test fail without the change, or in every copy? One in a file that Git ignores is not a part of the change.
            clean = self._whole(loose)
            edited = {name for name in edited if name in clean or after.find(name)[0]}
            proven = {name for name in proven if clean.get(name) == "passed"} or (None if edited else set())
            proof_note = "" if proven or not edited else "they fail in every copy of the project, as when they need a file that Git ignores"
        return Replay(
            gone=gone, hidden=hidden, silenced=silenced, changed=changed, flaky=flaky,
            unrun={
                name for name in good
                if head.get(name, "skipped") == "skipped" and (name in head or _stem(name) not in renamed)
            },
            new_skipped={
                name for name, outcome in head.items() if outcome == "skipped" and _stem(name) not in known
            },
            blind=len(blind),
            empty=not pinned and not base,
            inside=inside,
            edited=len(edited),
            proven=proven,
            proof_note=proof_note,
            edits=_edits(
                gone | hidden | silenced | changed, moved,
                {**head, **dict.fromkeys(beside, "passed")}, {**pinned, **dict.fromkeys(beside, "error")}, before, after,
            ),
        )

    def _unseen(self, head: Mapping[str, str], ran: list[str], before: _Tests, after: _Tests) -> bool:
        """Whether the change edits or switches off a test of the base that no copy ran. When they ran none at all, one that it drops counts too."""
        def plain(lines: Iterable[str]) -> str:  # A first mark, as for pytest -m smoke, says nothing.
            return "\n".join(line for line in lines if not _MARK.match(line))
        spots = {before.find(name)[:2]: before.find(name)[2] for name in head.keys() - set(ran)}
        if not ran:
            spots |= {(path, first): before.lines(path)[first - 1:last] for path in before.all for first, last in before.tests(path)}
        off = {before.find(name)[:2] for name, outcome in head.items() if outcome == "skipped" and before.differs(name, after)}
        seen = {before.find(name)[:2] for name in ran} if spots else set()
        texts = plain(line for path in after.all for line in after.lines(path)) if spots else ""
        return any(lines and spot not in seen and (spot in off or plain(lines) not in texts) for spot, lines in spots.items())

    def _whole(self, loose: tuple[list[str], set[str], list[str]]) -> dict[str, str]:
        """A run of the change itself in a clean copy. It tells a change from what a copy lacks."""
        if self._clean is None:
            self._copy(tree := self._temp / "clean")
            _carry(self._workspace, tree, *loose)
            self._clean = self._run(tree, "clean") or {}
        return self._clean

    def _reported(self, *runs: Iterable[str]) -> set[str]:
        """Whose tests the runs reported. Empty when the project wrote the report, because then nobody knows its names."""
        return set() if self._report.pattern else {_file(name.partition("::")[0]) for run in runs for name in run}

    def _loose(self, judges: Judges) -> bool:
        """Whether the run of the change saw a test file, or code, that the change does not hold."""
        def listed(*args: str) -> list[PurePosixPath]:
            return [PurePosixPath(name) for name in os.fsdecode(_git(self._workspace, *args)).split("\0") if name]

        loose = listed("ls-files", "-o", "-i", "--exclude-standard", "-z")
        if not self._on_disk:
            edited = listed("diff", "--name-only", "-z", "HEAD")
            if any(_CODE.search(path.name) or path in judges for path in edited):
                return True
            loose += listed("ls-files", "-o", "--exclude-standard", "-z")
        reports = {PurePosixPath(path.relative_to(self._workspace).as_posix()) for path in self._report.inside(self._workspace)}
        return any(path in judges and not _NOT_CARRIED.intersection(path.parts) for path in loose if path not in reports)

    def _proven(self, edited: set[str], tree: Path) -> tuple[set[str] | None, str]:
        """Those of the new or edited tests that fail on the old code. ``None`` and a reason when nobody knows."""
        if not tree.is_dir():
            return None, "their files could not be told apart"
        limit = min(self._timeout, max(MIN_PROOF_SECONDS, int(3 * self._first_seconds)))
        try:
            old = self._run(tree, "old", limit=limit, bounded=True)
        except ReplayError:
            return None, "the old code did not finish them"
        if old is None:
            return None, "the old code left no report"
        ran = {name for name, outcome in old.items() if outcome != "error"}
        owners = {name.partition("::")[0] for name in ran}
        # A type error next to the tests fails the file, while each test in it passes.
        whole = {name[:-2] for name in old.keys() - ran if name.endswith("::")} - {name.partition("::")[0] for name in ran if old[name] == "failed"}
        return {
            name for name in edited
            if old.get(name) in {"failed", "error"} or name.partition("::")[0] in whole
            # A file that does not load without the change leaves no entry for its tests.
            or (name not in old and self._ends["old"] and name.partition("::")[0] not in owners)
        }, ""

    def _moved(self, text: str, tree: Path) -> str:
        """A word of the command or a variable for a copy. A path into the project becomes one into the copy."""
        def swap(match: re.Match[str]) -> str:
            rest = match[1] or ""
            if not self._is_part(rest.replace("\\", "/").strip("/")):
                return match[0]
            return (str(tree) if "\\" in match[0] else tree.as_posix()) + rest

        return self._paths.sub(swap, text)

    def _is_part(self, place: str) -> bool:
        """Whether a path belongs to the change or to its report. What Git ignores, such as .venv, stays where it is."""
        if place not in self._parts:
            pattern, path = self._report.pattern, PurePosixPath(os.path.normpath(place or ".").replace(os.sep, "/"))
            # Not every .gitignore names the environment, and a folder with nothing but .gitkeep is there for ignored files.
            new = ["-o", "--exclude-standard"] if self._on_disk and _NOT_CARRIED.isdisjoint(path.parts) else []
            self._parts[place] = (
                not place or not os.path.lexists(self._workspace / place)
                or bool(pattern) and (PurePosixPath(pattern).is_relative_to(path) or fnmatchcase(path.as_posix(), pattern.replace("**/", "*")))
                or path.parts[:1] != ("..",) and any(
                    name and name.rpartition(b"/")[2] not in {b".gitignore", b".gitkeep", b".keep"}
                    for name in _git(self._workspace, "ls-files", "-c", *new, "-z", "--", path.as_posix()).split(b"\0")
                )
            )
        return self._parts[place]

    def _programs(self, tree: Path) -> str:
        """PATH for a copy. A folder such as bin/ can also hold programs that Git ignores, and a copy lacks them."""
        places, project = [], self._workspace.resolve()
        for place in self._environment.get("PATH", "").split(os.pathsep):
            places.append(self._moved(place, tree))
            real = Path(place).resolve()
            if places[-1] != place and real.is_relative_to(project):
                folder = real.relative_to(project).as_posix()
                ignored = _git(self._workspace, "ls-files", "-o", "-i", "--exclude-standard", "-z", "--", folder).split(b"\0")
                places += [place] if any(PurePosixPath(os.fsdecode(name)).parent.as_posix() == folder for name in ignored if name) else []
        return os.pathsep.join(places)

    def _tool_environment(self) -> dict[str, str]:
        """Poetry, Pipenv and PDM tie the environment of a project to its folder. In a copy they take the one that is active."""
        if self._active is None:
            self._active = {}
            # "poetry install" in a copy would tie that environment to the copy. A script or a Makefile can hold such a step.
            used = set(re.findall(r"\b(poetry|pipenv|pdm)\s+(\S+)", " ".join(self._plain)))
            tool = min(used)[0] if len(used) == 1 and min(used)[1] == "run" and not self._environment.get("VIRTUAL_ENV") else ""
            asks = {"poetry": ["env", "info", "--path"], "pipenv": ["--venv"]}
            program = shutil.which(tool, path=self._environment.get("PATH")) if tool in asks else None
            place = Path(_text(self._workspace / ".pdm-python").strip()).parent.parent  # its one line ends in .venv/bin/python
            if program:
                try:
                    said = subprocess.run(
                        [program, *asks[tool]], cwd=self._workspace, env=dict(self._environment),
                        stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
                    )
                    place = Path(os.fsdecode(said.stdout).strip())
                except (OSError, subprocess.SubprocessError):
                    tool = ""
            if tool and place.is_absolute() and (place / "pyvenv.cfg").is_file():
                self._active = {"VIRTUAL_ENV": str(place)}
        return self._active

    def _in_copy(self, tree: Path, path: str) -> str:
        """An entry of PYTHONPATH for a copy. The copy holds the code of the project, but no packages installed next to it."""
        real, project = (self._workspace / path).resolve(), self._workspace.resolve()
        if not path or not real.is_relative_to(project):
            return path
        place, new = str(real.relative_to(project)), ["-o", "--exclude-standard"] if self._on_disk else []
        held = _git(self._workspace, "ls-files", "-c", *new, "-z", "--", place).split(b"\0")
        if real.exists() and not any(name.endswith(b".py") for name in held):
            return str(real)
        return str(tree / place) if os.path.isabs(path) else path

    def _run(
        self, tree: Path, label: str, *, limit: int = 0, bounded: bool = False, only: Iterable[str] = ()
    ) -> dict[str, str] | None:
        """Run the command in a copy. pytest, Deno and Go run nothing at all when one of the tests that it names is missing there."""
        found: dict[str, str] | None = None
        if not self._strict:
            found = self._start(self._argv, tree, label, limit=limit, bounded=bounded, only=only)
        outcomes = set((found or {}).values())
        if outcomes and "error" not in outcomes:
            return found
        ran, lacking = outcomes - {"error"}, _lacking(self._plain, self._workspace, tree)
        if lacking is None and not ran:
            self._strict, self._ends[label], self._said = True, "", ""
            return {}
        # One case of a table can be missing too. Then the whole table runs.
        words = [word if ran else _CASE.sub(r"\1", word) for at, word in enumerate(self._argv) if at not in (lacking or ())]
        if words == self._argv and not self._strict:
            return found
        if not (ran or self._strict):
            self._runs -= 1  # That start ran no test.
        self._strict = True  # So the next copy does not have to find out.
        return self._start(words, tree, label, limit=limit, bounded=bounded, only=only)

    def _start(
        self, words: list[str], tree: Path, label: str, *, limit: int, bounded: bool, only: Iterable[str]
    ) -> dict[str, str] | None:
        report = Report(self._report.pattern, self._temp / label)
        report.clear(tree)
        kept = {"HOME", "PYTHONPATH", "USERPROFILE"}
        environment = {key: value if key in kept else self._moved(value, tree) for key, value in self._environment.items()}
        argv, settings = report.command([self._moved(word, tree) for word in words], tree, environment)
        environment |= {"PATH": self._programs(tree)} if "PATH" in environment else {}
        environment |= self._tool_environment() | settings
        # For pytest: one file that does not import, or one failure, must not hide what the others say.
        options = f"{environment.get('PYTEST_ADDOPTS', '')} --continue-on-collection-errors --maxfail=0"
        names = sorted({_stem(name.partition("::")[2]) for name in only})
        if 0 < len(names) <= MAX_NAMED_TESTS and all(name.isidentifier() for name in names):
            options += f" -k '{' or '.join(names)}'"
        environment["PYTEST_ADDOPTS"] = options.strip()
        given = environment.get("PYTHONPATH", "")
        paths = [str(tree / "src"), str(tree), *(self._in_copy(tree, path) for path in (given.split(os.pathsep) if given else ()))]
        environment["PYTHONPATH"] = os.pathsep.join(paths)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        modules = self._workspace / "node_modules"
        if modules.is_dir() and not (tree / "node_modules").exists():
            try:
                (tree / "node_modules").symlink_to(modules, target_is_directory=True)
            except OSError as error:
                raise ReplayError("node_modules could not be linked") from error
        # Git ignores a program such as .venv/bin/pytest, so a copy does not hold it. A new script of the change is
        # not ignored. It must not start the tests of the base.
        if len(PurePosixPath(argv[0]).parts) > 1 and not os.path.isabs(argv[0]) and not (tree / argv[0]).exists():
            if _git(self._workspace, "ls-files", "-o", "-i", "--exclude-standard", "-z", "--", argv[0]):
                argv = [str(self._workspace / argv[0]), *argv[1:]]
        self._runs += 1
        end: list[bytes] = []
        code = _call(argv, tree, environment, limit or self._timeout, bounded=bounded, end=None if bounded else end)
        found, said = report.read(tree), b"".join(end).decode("utf-8", "replace")
        told = not found or not {"error", "failed"}.isdisjoint(found.values()) or _LIMIT.search(said)
        self._ends[label] = ("told" if told else "untold") if code else ""
        self._said = _last_error(said) if found is None else ""
        return found


@dataclass(frozen=True)
class Replay:
    """The runs next to each other, as sets of names."""

    gone: set[str]
    hidden: set[str]
    silenced: set[str]
    changed: set[str]
    unrun: set[str]
    flaky: set[str]
    new_skipped: set[str]
    blind: int  # test files that start with their old content on neither code
    empty: bool
    edited: int
    proven: set[str] | None
    proof_note: str
    edits: tuple[Edit, ...]
    inside: tuple[Edit, ...]


def _owners(owner: str) -> set[str]:
    """A dotted name with every shorter one: a class, its module and the folders."""
    parts = owner.split(".")
    return {".".join(parts[:end]) for end in range(1, len(parts) + 1)}


def _stem(name: str) -> str:
    """The name of a test without its parameters."""
    return name.partition("[")[0]


# A call such as it('adds', ...), test.skip("adds", ...) or test.each([...])('adds %i', ...).
_SCRIPT_TEST = re.compile(r"((?<![\w$.])[\w$.]+|[)`])\s*\(\s*([\"'`])((?:\\.|(?!\2)[^\\\n])+)\2\s*,")
_SCRIPT_CALL = re.compile(r"(?:(?:.*\.)?(?:it|test|specify|step|fit|xit|xtest)(?:\.\w+)*|[)`])\Z")
_SCRIPT_BLOCK = re.compile(r"(?:.*\.)?(?:describe|suite|context)(?:\.\w+)*\Z")
_LITERAL = re.compile(r"([\"'`])((?:\\.|(?!\1)[^\\\n])+)\1")
_PLACEHOLDER = re.compile(r"%[a-zA-Z#$%]|\$\{[^}]*\}|\$[\w.]+")
_WORD = re.compile(r"\w+")
_TEST_WORD = re.compile(r"[tT]est|Benchmark|Example|Fuzz")
# What a reader has to know to find the literals between backticks: comments, other literals and braces.
_IN_CODE = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|[`{}]"
    r"|(?:(?<=[(,=:\[!&|?{};+>])|(?<=return))[ \t]*/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/", re.DOTALL,
)
_IN_LITERAL = re.compile(r"\\.|`|\$\{", re.DOTALL)
_IN_RAW = re.compile("`")
_STORED = (".ambr", ".snap", ".snapshot")
_SNAPSHOT = re.compile(
    r"^exports\[`((?:\\.|[^`\\])+) \d+`\] = .*?`;$|^# name: ([^\n]+)\n.*?^# ---$", re.MULTILINE | re.DOTALL
)


@dataclass
class _Index:
    """What can be a test in one file, by its name."""

    spans: dict[str, list[tuple[tuple[str, ...], int, int]]] = field(default_factory=dict)
    called: dict[tuple[str, str], list[tuple[tuple[str, ...], int, int]]] = field(default_factory=dict)  # and by its blocks
    shapes: list[tuple[re.Pattern[str], tuple[tuple[str, ...], int, int]]] = field(default_factory=list)  # names with a gap
    sizes: list[int] = field(default_factory=list)  # how long the names in *spans* are
    blocks: set[str] = field(default_factory=set)  # every block that holds a test
    leads: set[str] = field(default_factory=set)  # the blocks around each test as a runner may write them
    areas: dict[tuple[int, int], tuple[str, ...]] = field(default_factory=dict)  # each block by its first and last line
    tests: list[tuple[int, int]] = field(default_factory=list)  # and of each test
    quoted: set[int] = field(default_factory=set)  # the lines that start inside a literal


class _Tests:
    """The source of the tests in the files that a change touches. It shows a person where to look."""

    def __init__(self, root: Path, touched: Iterable[PurePosixPath]):
        # Whose tests the runs reported, when the gate set up the report and so knows its names. Empty means unknown.
        self.owners: set[str] = set()
        self.twin = self  # the same files of the other tree
        self._root = root
        self._packages: dict[str, str] | None = None
        self._blocks: dict[str, tuple[set[str], set[str], set[str]]] = {}
        self._named: dict[str, bool] = {}
        self._modules: set[str] = set()
        self.all = {path.as_posix(): _text(root / path) for path in sorted(touched)}
        self._files = {
            path: text for path, text in self.all.items() if _CODE.search(path) or path.endswith(_STORED)
        }
        self._stems = {path: PurePosixPath(path).stem for path in self._files}
        self._lines: dict[str, list[str]] = {}
        self._indexes: dict[str, _Index] = {}
        self._literals: dict[str, tuple[dict[str, list[int]], list[int]]] = {}
        self._titles: dict[str, list[tuple[str, ...]]] = {}
        self._near: dict[str, list[str]] = {}
        self._stored: list[tuple[str, int, str, int, str]] | None = None
        self._found: dict[str, tuple[str, int, list[str]]] = {}

    def lines(self, path: str) -> list[str]:
        if path not in self._lines:
            self._lines[path] = _lines(self.all[path])
        return self._lines[path]

    def find(self, test: str) -> tuple[str, int, list[str]]:
        """File, first line and lines of a test. All empty when no touched file holds it."""
        if test not in self._found:
            self._found[test] = self._search(test)
        return self._found[test]

    def snapshot(self, test: str) -> tuple[str, int, list[str]]:
        """The stored output of a test, in the same form."""
        if self._stored is None:  # Sorted by the end of each name, because a runner can put more in front of it.
            found = [
                (path, text.count("\n", 0, match.start()) + 1, match)
                for path, text in self._files.items() if path.endswith(_STORED) for match in _SNAPSHOT.finditer(text)
            ]
            self._stored = sorted(
                (_plain(match[1] or match[2])[::-1], order, path, line, match[0]) for order, (path, line, match) in enumerate(found)
            )
        title = _plain(test.partition("::")[2])[::-1]
        hits = []
        for entry in self._stored[bisect_left(self._stored, (title,)):] if title else ():
            if not entry[0].startswith(title):
                break
            if not self._stored_for_another(test, entry[2], entry[0][len(title):][::-1]):
                hits.append((len(entry[0]), *entry[1:]))
        if not hits:
            return "", 0, []
        _, _, path, line, text = min(hits)
        return path, line, text.split("\n")

    def differs(self, test: str, other: _Tests) -> bool:
        one, two = self.find(test)[2], other.find(test)[2]
        return bool(one and two and one != two) or self.snapshot(test)[2] != other.snapshot(test)[2]

    def tests(self, path: str) -> list[tuple[int, int]]:
        """First and last line of each test in a file."""
        return list(self._index(path).tests)

    def holds_tests(self, path: PurePosixPath) -> bool:
        return bool(self.tests(path.as_posix()))

    def blocks(self, path: str, line: int) -> list[tuple[int, int]]:
        """First and last line of each block around a line, the nearest first."""
        return sorted((area for area in self._index(path).areas if area[0] <= line <= area[1]), reverse=True)

    def around(self, path: str, line: int) -> list[list[tuple[int, str]]]:
        """The numbered lines that can matter to the test in a *line* and belong to no test, for each block around it and for the file."""
        index, blocks = self._index(path), self.blocks(path, line)
        starts = sorted(first for first, _ in index.tests)
        others = [
            (first, last) for first, last in index.areas
            if line and (first, last) not in blocks and bisect_left(starts, first) < bisect_left(starts, last + 1)
        ]
        level = [len(blocks)] * (len(self.lines(path)) + 1)
        for at, (first, last) in [*reversed([*enumerate(blocks)]), *((-1, span) for span in [*index.tests, *others])]:
            level[first:last + 1] = [at] * (last + 1 - first)
        found: list[list[tuple[int, str]]] = [[] for _ in range(len(blocks) + 1)]
        for number, text in enumerate(self.lines(path), 1):
            if level[number] >= 0 and text.strip():
                found[level[number]].append((number, text))
        return found

    def _search(self, test: str) -> tuple[str, int, list[str]]:
        found = self._defined(test)
        # The title can stand in a table of cases. A test that the other tree defines in full is no such case.
        if not found[0] and _SCRIPT.search(test.partition("::")[0]) and not (self.owners and self.twin._defined(test)[0]):
            found = self._listed(test)
        return found

    def _nearest(self, owner: str) -> list[str]:
        """The files, first the one that the name tells. pytest and Vitest do, other runners leave it to the title."""
        if owner not in self._near:
            stems = {*re.split(r"[./\\]", owner), PurePosixPath(owner).stem}
            files = sorted(self._files, key=lambda path: path != owner.lstrip("/") and self._stems[path] not in stems)
            if self.owners and not self._names_file(owner) and _outer(owner) in self._known("")[0]:
                files = [path for path in files if not _SCRIPT.search(path) or _outer(owner) in self._index(path).leads]
            self._near[owner] = files
        return self._near[owner]

    def _names_file(self, owner: str) -> bool:
        if owner not in self._named:
            self._named[owner] = any(os.path.isfile(texts._root / _file(owner)) for texts in (self, self.twin))
        return self._named[owner]

    def _defined(self, test: str) -> tuple[str, int, list[str]]:
        owner, _, title = test.partition("::")
        parts = re.split(r"[./\\]", owner)
        for path in self._nearest(owner):
            script = bool(_SCRIPT.search(path))
            if script and self._foreign(owner, path):
                continue
            # Two describe blocks can hold tests of one name. The blocks around a test are a part of its full name.
            hits = [
                (-len(places) if all(place in (test if script else parts) for place in places) else 1, first, last)
                for places, first, last in (self._named_hits(owner, path, title) if script and self.owners else self._hits(path, title))
                if script or not self._foreign(owner, path, places)
            ]
            if hits:
                _, first, last = min(hits)
                return path, first, self.lines(path)[first - 1:last]
        return "", 0, []

    def _listed(self, test: str) -> tuple[str, int, list[str]]:
        owner, _, title = test.partition("::")
        for path in self._nearest(owner):
            if self._foreign(owner, path):
                continue
            if path not in self._literals:
                found: dict[str, list[int]] = {}
                for number, line in enumerate(self.lines(path), 1):
                    for match in _LITERAL.finditer(line):
                        if len(match[2]) > 5:
                            found.setdefault(match[2], []).append(number)
                self._literals[path] = found, sorted(set(map(len, found)))
            literals, sizes = self._literals[path]
            if self.owners:  # The same case can stand in the tables of two blocks.
                numbers = [
                    number for tail in _tails(title, sizes, " > ") for number in literals.get(tail, ())
                    if self._fits(self._asked(owner, title[:-len(tail)]), owner, path, self._block(path, number), rows=True)
                ]
            else:
                numbers = [literals[tail][0] for tail in _tails(title, sizes) if tail in literals]
            if numbers:
                first, last = _row(self.lines(path), min(numbers), self._index(path).quoted)
                return path, first, self.lines(path)[first - 1:last]
        return "", 0, []

    def _block(self, path: str, line: int) -> tuple[str, ...]:
        """The titles of the blocks around a line."""
        if path not in self._titles:
            titles: list[tuple[str, ...]] = [()] * (len(self.lines(path)) + 1)
            for (first, last), places in sorted(self._index(path).areas.items(), key=lambda area: (area[0][0], -area[0][1])):
                titles[first:last + 1] = [places] * (last + 1 - first)
            self._titles[path] = titles
        return self._titles[path][line]

    def _foreign(self, owner: str, path: str, places: tuple[str, ...] = ()) -> bool:
        """Whether a file, class or package has tests of its own in the report, and they are not those of the *owner*."""
        if not self.owners:
            return False
        if _SCRIPT.search(path):
            return path in self.owners and path != _file(owner)
        if path.endswith(".go"):
            package, folder = self.package(owner), PurePosixPath(path).parent.as_posix()
            # The change can have moved the package.
            return package not in {"", folder} and ((self._root / package).is_dir() or bool(self.twin.all.get(path)))
        names = _dotted(path, places)
        return owner not in names and not names.isdisjoint(self.owners)

    def _named_hits(self, owner: str, path: str, title: str) -> Iterator[tuple[tuple[str, ...], int, int]]:
        """What in a script a name can mean when the gate set up the report. Then " > " stands between blocks and tests."""
        index = self._index(path)
        leads = self._known(path if self._names_file(owner) else "")[0]
        for tail in _tails(title, index.sizes, " > "):
            asked = self._asked(owner, title[:-len(tail)])
            if asked in leads:
                yield from index.called.get((asked, tail), ())
            else:
                yield from (span for span in index.spans.get(tail, ()) if self._fits(asked, owner, path, span[0]))
        for at in (0, *(match.end() for match in re.finditer(" > ", title))) if index.shapes else ():
            fitting = (span for shape, span in index.shapes if shape.match(title[at:]))
            yield from (span for span in fitting if self._fits(self._asked(owner, title[:at]), owner, path, span[0]))

    def _asked(self, owner: str, lead: str) -> str:
        """The blocks that a name tells. The *lead* is what the title has in front of the test."""
        return lead.removesuffix(" > ").removeprefix(" > ") if self._names_file(owner) else _outer(owner)

    def _fits(self, asked: str, owner: str, path: str, places: tuple[str, ...], rows: bool = False) -> bool:
        """Whether a test or, with *rows*, a line in these *places* is in the blocks that its name asks for."""
        leads, blocks, areas = self._known(path if self._names_file(owner) else "")
        if asked in leads or (rows and asked in areas):
            return asked in _joined(places)
        # Blocks with a computed title are not known. Then all that these places tell has to stand in the name.
        return blocks.isdisjoint(set(asked.split(" > ")).difference(places)) and all(place in asked for place in places)

    def _known(self, path: str) -> tuple[set[str], set[str], set[str]]:
        """What a file, or all files of both trees, tell: the blocks around the tests, joined and alone, and every block, joined."""
        if path not in self._blocks:
            found = [texts._index(name) for texts in (self, self.twin) for name in ([path] if path else texts._files)]
            areas = {lead for index in found for places in index.areas.values() for lead in _joined(places)}
            self._blocks[path] = set().union(*(index.leads for index in found)), set().union(*(index.blocks for index in found)), areas
        return self._blocks[path]

    def _stored_for_another(self, test: str, path: str, lead: str) -> bool:
        """Whether stored output in a file is for another test. The *lead* is what its name has in front of the title."""
        if not self.owners:
            return False
        name, owner = PurePosixPath(path), test.partition("::")[0]
        file = ((name.parent.parent if name.parent.name == "__snapshots__" else name.parent) / name.stem).as_posix()
        if name.suffix == ".snapshot":  # Node.js reports the blocks in place of the file.
            return _plain(lead) != _plain(_outer(owner))
        if name.suffix == ".snap":  # Jest and Vitest write the whole name.
            return bool(lead) or (file in self.owners and file != _file(owner))
        names = _dotted(f"{file}.py")
        if names.isdisjoint(_owners(owner)):
            self._modules = self._modules or {part for other in self.owners for part in _owners(other)}
            return not names.isdisjoint(self._modules)
        return bool(lead) and not f".{owner}".endswith("." + lead.rstrip("."))

    def package(self, owner: str) -> str:
        """The folder of a Go package. Empty when no go.mod tells."""
        if self._packages is None:
            places = [PurePosixPath(name) for name in _names(self._root) if name.rpartition("/")[2] == "go.mod"]
            found = ((place, re.search(r"^module\s+(\S+)", _text(self._root / place), re.MULTILINE)) for place in places)
            self._packages = {match[1].strip('"'): place.parent.as_posix() for place, match in found if match}
        module = max((module for module in self._packages if f"{owner}/".startswith(f"{module}/")), key=len, default="")
        return (PurePosixPath(self._packages[module]) / owner[len(module) + 1:]).as_posix() if module else ""

    def _index(self, path: str) -> _Index:
        if path not in self._indexes:
            text, suffix = self._files.get(path, ""), PurePosixPath(path).suffix
            index = self._indexes[path] = _Index(quoted=_in_literal(text, suffix))
            for places, name, first, last in _spans(text, suffix, index.quoted):
                if name is None:
                    index.areas[first, last] = places
                    continue
                index.blocks.update(places)
                joined = _joined(places)
                index.leads |= joined
                if not isinstance(name, str) or _SCRIPT.search(suffix) or _TEST_WORD.match(name):
                    index.tests.append((first, last))
                if isinstance(name, str):
                    index.spans.setdefault(name, []).append((places, first, last))
                    for lead in joined:
                        index.called.setdefault((lead, name), []).append((places, first, last))
                else:
                    index.shapes.append((name, (places, first, last)))
            index.sizes = sorted(set(map(len, index.spans)))
        return self._indexes[path]

    def _hits(self, path: str, title: str) -> Iterator[tuple[tuple[str, ...], int, int]]:
        """What in a file can be the test with this title."""
        suffix, index = PurePosixPath(path).suffix, self._index(path)
        if _SCRIPT.search(suffix):  # The title ends in the name of the test. Blocks stand before it.
            for tail in _tails(title, index.sizes):
                if tail in index.spans and (len(tail) == len(title) or title[-len(tail) - 1].isspace()):
                    yield from index.spans[tail]
            yield from (span for shape, span in index.shapes if shape.search(title))
        else:
            whole = re.match(r"\w*", title)
            yield from index.spans.get(_stem(title) if suffix == ".py" else whole[0] if whole else "", ())


def _tails(title: str, sizes: Iterable[int], joint: str = "") -> Iterator[str]:
    """The ends of a title with one of the *sizes*. With a *joint* only those that come after one."""
    return (title[-size:] for size in sizes if 0 < size <= len(title) and (size == len(title) or title[:-size].endswith(joint)))


def _joined(places: tuple[str, ...]) -> set[str]:
    """Blocks as the runners write them: Vitest, Mocha, Node.js 24 and, from the inside out, Bun."""
    return {" > ".join(places), " ".join(places), ".".join(places), " > ".join(reversed(places))}


@lru_cache(maxsize=None)
def _file(owner: str) -> str:
    return PurePosixPath(owner.lstrip("/")).as_posix()


def _outer(owner: str) -> str:
    """The blocks that a runner names in place of a file. node:test calls the rest "test"."""
    return "" if owner == "test" else owner


def _dotted(path: str, places: Iterable[str] = ()) -> set[str]:
    """The names that pytest and unittest can give to a class or module, depending on the folder they start in."""
    parts = [*PurePosixPath(path).with_suffix("").parts, *places]
    return {".".join(parts[at:]) for at in range(len(parts))}


def _plain(name: str) -> str:
    """A name in which every runner's way to join the parts looks the same."""
    return " ".join(re.split(r"[\s>]+", name)).strip()


def _spans(
    text: str, suffix: str, quoted: Container[int] = (),
) -> Iterator[tuple[tuple[str, ...], str | re.Pattern[str] | None, int, int]]:
    """What can be a test in a file: the class or blocks around it, its name, its first and last line. A block has no name, its title comes last."""
    lines = _lines(text)
    if suffix == ".py":
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                waiting: list[tuple[tuple[str, ...], ast.stmt]] = [((), node) for node in ast.parse(text).body]
        except (MemoryError, RecursionError, SyntaxError, ValueError):
            return
        while waiting:
            places, node = waiting.pop()
            if isinstance(node, (ast.AsyncFunctionDef, ast.ClassDef, ast.FunctionDef)):
                first = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
                if isinstance(node, ast.ClassDef):
                    places = (*places, node.name)
                    waiting += [(places, inner) for inner in node.body]
                yield places, None if isinstance(node, ast.ClassDef) else node.name, first, node.end_lineno or first
    elif _SCRIPT.search(suffix):
        blocks: list[tuple[str, int]] = []  # the describe blocks that are open, each with its last line
        for match in _SCRIPT_TEST.finditer(text):
            literal = re.sub(r"\\(.)", r"\1", match[3])
            first = text.count("\n", 0, match.start()) + 1
            blocks = [(title, last) for title, last in blocks if last >= first]
            called = match[1]
            if called in ")`":  # The title comes after a table of cases, which belongs to the test.
                first = _table(lines, first, quoted)
                each = re.search(r"([\w$.]+)\.(?:each|for)\b", lines[first - 1])
                called = each[1] if each else called
            block, last = _SCRIPT_BLOCK.match(called), _last_line(lines, first, quoted)
            places, own = tuple(title for title, _ in blocks), max(_PLACEHOLDER.split(literal), key=len)
            if block:
                yield (*places, own), None, first, last
            elif _SCRIPT_CALL.match(called):
                yield places, _shape(_PLACEHOLDER.split(literal)) if _PLACEHOLDER.search(literal) else literal, first, last
            if block or (last > first and _SCRIPT_CALL.match(called)):  # A test can hold others, as t.test() and t.step() do.
                blocks.append((own, last))
    else:
        for number, line in enumerate(lines, 1):
            named = re.match(r"\s*(?:[\w<>\[\]@,]+\s+)+(\w+)\s*\(", line)
            if named and number not in quoted:
                yield (), named[1], number, _last_line(lines, number, quoted)


def _shape(known: list[str]) -> re.Pattern[str]:
    """What matches a title of which only these parts are known. Each part is taken where it comes first, so a long title needs no more time."""
    start, *middle, end = map(re.escape, known)
    return re.compile(
        rf"(?:\A|\s){start}" + "".join(rf"(?=(?P<p{number}>.*?{part}))(?P=p{number})" for number, part in enumerate(middle)) + rf".*{end}\Z", re.DOTALL
    )


def _depth(line: str) -> int:
    return len(line) - len(line.lstrip())


def _lines(text: str) -> list[str]:
    """The lines as an editor numbers them. splitlines also breaks at a form feed."""
    return text.removesuffix("\n").split("\n") if text else []


def _in_literal(text: str, suffix: str) -> set[int]:
    """The numbers of the lines that start inside a literal between backticks. Their text can stand at any depth."""
    found: set[int] = set()
    if "`" not in text or not (suffix == ".go" or _SCRIPT.search(suffix)):
        return found
    breaks = [match.start() for match in re.finditer("\n", text)]
    inside = _IN_RAW if suffix == ".go" else _IN_LITERAL
    opened, braces, at = -1, [0], 0  # where the open literal starts, and the braces that are open in each ${...} around
    while token := (_IN_CODE if opened < 0 else inside).search(text, at):
        at, word = token.end(), token[0]
        if opened >= 0:
            if word in {"`", "${"}:  # The literal ends, or it holds code.
                found.update(range(bisect_left(breaks, opened) + 2, bisect_left(breaks, at) + 2))
                opened = -1
                braces += [0] if word == "${" else []
        elif word == "`" or (word == "}" and not braces[-1] and len(braces) > 1):
            opened = at
            braces = braces if word == "`" else braces[:-1]
        elif word in {"{", "}"}:
            braces[-1] += 1 if word == "{" else -1
    return found


def _table(lines: list[str], number: int, quoted: Container[int]) -> int:
    """The line where the table opens whose end, and the title of the test, stand in line *number*."""
    depth = _depth(lines[number - 1])
    if not re.search(r"\.(?:each|for)\b", lines[number - 1]):
        for at in range(number - 1, 0, -1):
            if at not in quoted and lines[at - 1].strip() and (number in quoted or _depth(lines[at - 1]) <= depth):
                return at if re.search(r"\.(?:each|for)\b", lines[at - 1]) else number
    return number


def _row(lines: list[str], number: int, quoted: Container[int]) -> tuple[int, int]:
    """First and last line of the case in a table that holds line *number*."""
    line = lines[number - 1]
    if ":" not in line or ("{" in line and "}" in line) or line.lstrip()[0] in "\"'`":  # All of it is in this line.
        return number, _last_line(lines, number, quoted)
    above = (at for at in range(number - 1, 0, -1) if lines[at - 1].strip() and _depth(lines[at - 1]) < _depth(line))
    first = next(above, number)
    start = first if lines[first - 1].strip() == "{" else number
    return start, _last_line(lines, start, quoted)


def _last_line(lines: list[str], first: int, quoted: Container[int] = ()) -> int:
    """The end of the block that starts in line *first*, told by its indentation."""
    last = first
    for number, line in enumerate(lines[first:], first + 1):
        if number in quoted:
            last = number
        elif line.strip():
            below = _depth(line) - _depth(lines[first - 1])
            if below < 0 or (below == 0 and line.strip()[0] not in ")]}"):
                break
            last = number
    return last


def _syntax(text: str) -> list[ast.AST]:
    """All parts of a Python file. Empty when Python cannot read it."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # Old code can hold odd escapes.
            return list(ast.walk(ast.parse(text)))
    except (MemoryError, RecursionError, SyntaxError, ValueError):
        return []


def _examples(text: str) -> tuple[int, list[str]]:
    """First line and lines of the doctests of a module."""
    first, lines = 0, []
    strings = (node for node in _syntax(text) if isinstance(node, ast.Constant) and isinstance(node.value, str) and ">>>" in node.value)
    for node in sorted(strings, key=lambda node: node.lineno):
        try:
            examples = doctest.DocTestParser().get_examples(str(node.value))
        except ValueError:
            continue
        first = first or (node.lineno + examples[0].lineno if examples else 0)
        lines += [line for one in examples for line in f">>> {one.source}{one.want}".splitlines()]
    return first, lines


def _inside_tests(text: str, suffix: str, doctests: bool) -> tuple[int, list[str]]:
    """First line and lines of the tests inside a code file. For Python these are its examples."""
    if suffix == ".py":
        return _examples(text) if doctests and ">>>" in text else (0, [])
    match = _INSIDE.search(text)
    if not match:
        return 0, []
    lines, first = _lines(text), text.count("\n", 0, match.start()) + 1
    opening = next((at for at in range(first, len(lines) + 1) if "{" in lines[at - 1]), first)
    return first, lines[first - 1:_last_line(lines, opening, _in_literal(text, suffix))]


def _only_examples(path: PurePosixPath, *roots: Path) -> bool:
    """Whether a file is code with examples in it, as in "pytest --doctest-modules src/cart.py"."""
    text = next(filter(None, (_text(root / path) for root in roots)), "") if path.suffix == ".py" else ""
    return ">>> " in text and not _TEST_FUNCTION.search(text)


def _inside_edits(base: Path, tree: Path, judges: Judges, doctests: bool) -> tuple[Edit, ...]:
    """Old tests in code files that this change edits or drops. No run can put them back alone, so a person reads them."""
    edits = []
    for name in map(PurePosixPath, _names(base)):
        if name.suffix not in {".py", ".rs"} and not _SCRIPT.search(name.suffix):
            continue
        if name in judges or _same(base / name, tree / name):
            continue
        (_, old), (first, new) = (_inside_tests(_text(root / name), name.suffix, doctests) for root in (base, tree))
        lines, offset = _difference(old, new)
        if any(line.startswith("-") and line[1:].strip() for line in lines):
            where = first + offset if first and name.suffix != ".py" else first
            edits.append(Edit(f"tests inside {name}", "rewritten" if new else "removed", name.as_posix(), where, tuple(lines)))
    return tuple(edits)


def _renamed(lost: set[str], new: set[str], before: _Tests, after: _Tests) -> dict[str, str]:
    """Tests of the base that live on under another name, each with that name."""
    bodies: dict[str, list[str]] = {}
    for name in sorted(new)[:MAX_COMPARED_TESTS]:
        bodies.setdefault("\n".join(after.find(name)[2]), []).append(name)
    bodies.pop("", None)
    words = {body: _WORD.findall(body)[:500] for body in bodies}
    counts = {body: Counter(found) for body, found in words.items()}
    found: dict[str, str] = {}
    for name in sorted(lost)[:MAX_COMPARED_TESTS]:
        old = "\n".join(before.find(name)[2])
        near = [body for body, others in bodies.items() if any(_place(name) == _place(other) for other in others)]
        body = next(filter(None, (_alike(name, old, pool, bodies, words, counts) for pool in (near, bodies))), "")
        free = [other for other in bodies.get(body, ()) if other not in found.values()]
        # Cases of one table share a body, so the name decides. One that is no longer in the table was removed.
        case = _case(name, old)
        likeness = {other: _ratio(case, _case(other, body)) if case else _ratio(name, other) for other in free}
        if likeness and (not case or max(likeness.values()) >= 0.7):
            found[name] = max(free, key=lambda other: likeness[other])
    return found


def _alike(
    name: str, old: str, pool: Iterable[str],
    bodies: Mapping[str, list[str]], words: Mapping[str, list[str]], counts: Mapping[str, Counter[str]],
) -> str:
    """The body in *pool* that is much like the *old* one. Empty when none is, or when more than one is, as in generated tests."""
    own = _WORD.findall(old)[:500]
    count, title = Counter(own), _title(name)
    if not own:
        return ""
    shared = sorted(((2 * (count & counts[body]).total() / (len(own) + len(words[body])), body) for body in pool), reverse=True)
    close = sorted(((_ratio(own, words[body]), body) for share, body in shared[:4] if share >= 0.5), reverse=True)
    if not close:
        return ""
    (best, body), second = close[0], close[1][0] if len(close) > 1 else 0.0
    # A name that grew or shrank, such as test_host and test_host_invalid, tells a part of it already.
    akin = any(title in _title(other) or _title(other) in title for other in bodies[body])
    least, lead = (0.5, 0.05) if akin else (0.7, 0.1)
    return body if best >= least and best - second >= lead else ""


def _ratio(one: Sequence[str], other: Sequence[str]) -> float:
    return difflib.SequenceMatcher(None, one, other, autojunk=False).ratio()


def _title(name: str) -> str:
    """The last part of a name, without parameters."""
    return _stem(name.partition("::")[2].rpartition(" > ")[2])


def _case(name: str, body: str) -> str:
    """What tells a case of a table from the other cases. Empty for a test whose source holds its whole title."""
    title = name.partition("::")[2].rpartition(" > ")[2]
    if title in body:
        return ""
    return (title.partition("[")[2] or title.partition("/")[2] or title).lower()


def _place(name: str) -> str:
    """The class or the blocks of a test."""
    return name.rpartition(" > ")[0] or name.partition("::")[0]


def _edits(
    tests: Iterable[str], moved: Mapping[str, str], head: Mapping[str, str], pinned: Mapping[str, str],
    before: _Tests, after: _Tests,
) -> tuple[Edit, ...]:
    """What the change did to each of the *tests*. Tests that share a body share an entry."""
    edits: dict[tuple[object, ...], tuple[Edit, list[str]]] = {}
    unable: dict[str, list[str]] = {}
    known: dict[tuple[object, ...], tuple[list[str], int]] = {}
    nearby: dict[tuple[object, ...], tuple[str, int, list[str]]] = {}
    for test in sorted(tests):
        name = moved.get(test, test)
        old, new = before.find(test), after.find(name)
        # One line that does not compile or import takes every test of its file or package along.
        if test not in pinned and head.get(test) == "passed" and old[2] == new[2]:
            unable.setdefault(new[0] or test.partition("::")[0], []).append(test)
            continue
        if test in moved:
            what = f"renamed to {name.partition('::')[2]}"
        elif head.get(test) == "passed":
            what = "rewritten"
        elif head.get(test) == "skipped":
            what = "skipped"
        else:
            what = "removed" if old[2] and not new[2] else "left out of the run"
        if old[2] == new[2]:  # The body is the same, so the stored output can be what changed.
            stored = before.snapshot(test), after.snapshot(name)
            old, new = stored if stored[0][2] != stored[1][2] else (old, new)
        others: tuple[str, ...] = ()
        if old[2] == new[2]:  # The test is the same. A helper, data or settings made the difference.
            only = next(iter(before.all)) if len(before.all) == 1 else ""
            path, line, lines = _surroundings(before, after, (old[0] or only, old[1]), (new[0] or only, new[1]), nearby)
            others = () if lines else tuple(before.all)
            what = "rewritten around" if lines and what == "rewritten" and _CODE.search(path) else what
        else:
            key = (*old[:2], len(old[2]), *new[:2], len(new[2]))
            if key not in known:
                known[key] = _difference(old[2], new[2])
            lines, offset = known[key]
            path, line = (new[0], new[1] + offset) if new[2] else (old[0], old[1])
        edit = Edit(test, what, path, line, tuple(lines), others)
        edits.setdefault((what.partition(" to ")[0], path, line, edit.lines, edit.others), (edit, []))[1].append(test)
    groups = [
        (Edit(f"{len(names)} unchanged test(s) of {place}", "unable to load"), names) for place, names in unable.items()
    ]
    # What no longer runs comes first. A person can miss it, while a new expectation stands in the diff.
    rank = {"renamed": 1, "rewritten": 2, "rewritten around": 3, "unable to load": 4}
    told = [replace(edit, names=tuple(names)) for edit, names in [*edits.values(), *groups]]
    return tuple(sorted(told, key=lambda edit: rank.get(edit.what, rank.get(edit.what.partition(" to ")[0], 0))))


def _surroundings(
    before: _Tests, after: _Tests, old: tuple[str, int], new: tuple[str, int],
    known: dict[tuple[object, ...], tuple[str, int, list[str]]],
) -> tuple[str, int, list[str]]:
    """Path, line and lines of what differs near a test that is the same. All empty when its file does not tell."""
    if not old[0] or not new[0]:
        return "", 0, []
    key = (old[0], *before.blocks(*old), new[0], *after.blocks(*new))
    if key not in known:
        known[key] = "", 0, []
        if not _CODE.search(new[0]):  # Expected output or settings hold no test.
            lines, offset = _difference(before.lines(old[0]), after.lines(new[0]))
            known[key] = (new[0], 1 + offset, lines) if lines else known[key]
            return known[key]
        nothing: list[tuple[int, str]] = []
        for one, two in zip_longest(before.around(*old), after.around(*new), fillvalue=nothing):
            lines, offset = _difference([text for _, text in one], [text for _, text in two])
            if lines:
                known[key] = new[0], two[min(offset, len(two) - 1)][0] if two else max(new[1], 1), lines
                break
    return known[key]


def _difference(old: list[str], new: list[str]) -> tuple[list[str], int]:
    """The lines that differ, and how far from the start of *new* the first one is."""
    shorter, start, end = min(len(old), len(new)), 0, 0
    while start < shorter and old[start] == new[start]:
        start += 1
    while end < shorter - start and old[-1 - end] == new[-1 - end]:
        end += 1
    one, two = old[start:len(old) - end], new[start:len(new) - end]
    parts = [part for part in difflib.SequenceMatcher(None, one, two, autojunk=len(one) > 2000).get_opcodes() if part[0] != "equal"]
    pairs = [(one[a:b], two[c:d]) for _, a, b, c, d in parts]
    source = [line for pair in pairs for side in pair for line in side if line.strip()]
    margin = min((len(line) - len(line.lstrip()) for line in source), default=0)
    shown = [f"{sign} {line[margin:]}" for pair in pairs for sign, side in zip("-+", pair) for line in side]
    return shown, start + parts[0][3] if parts else 0


def _loaded(run: Mapping[str, str], source: _Tests) -> dict[str, str]:
    """A run in which a file that does not load is an error. node --test reports the file as if it were a failed test."""
    files = {f"test::{path}" for path, text in source.all.items() if _LOOSE_TEST.search(text)}
    return {name: "error" if outcome == "failed" and name in files else outcome for name, outcome in run.items()}


def _counts(tests: Mapping[str, str] | None) -> tuple[int | None, int | None]:
    if tests is None:
        return None, None
    skipped = sum(outcome == "skipped" for outcome in tests.values())
    return len(tests) - skipped, skipped


def _memory_bound() -> Callable[[], None] | None:
    """What keeps each process of a run at four times the memory that the largest one before it needed."""
    if resource is None or sys.platform != "linux":
        return None
    needed = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
    bound, hard = max(MIN_PROOF_BYTES, 4 * needed), resource.getrlimit(resource.RLIMIT_DATA)[1]
    limits = (bound if hard == resource.RLIM_INFINITY else min(bound, hard), hard)
    return lambda: resource.setrlimit(resource.RLIMIT_DATA, limits)


def _keep_end(stream: IO[bytes], end: list[bytes]) -> None:
    """Read a stream until it closes, and keep the last part of it."""
    with stream:
        while chunk := os.read(stream.fileno(), 65536):
            end[:] = [(b"".join(end) + chunk)[-8192:]]


def _last_error(text: str) -> str:
    """The line of an output that tells best why a run ended."""
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line).strip() for line in text.splitlines()]
    lines = [line.removeprefix("E  ").strip() for line in lines if line and not line.startswith(("npm ", "Node.js v"))]
    told = [line for line in lines if re.search(r"error|exception|no such|not found|cannot", line, re.IGNORECASE)]
    return (told or lines or [""])[-1][:200]


def _call(
    argv: list[str], cwd: Path, environment: Mapping[str, str], timeout: int, output: IO[str] | None = None,
    bounded: bool = False, end: list[bytes] | None = None,
) -> int:
    """Run a command to its end, with everything that it starts. Its output is thrown away, except its *end*."""
    piped = output is None and end is not None
    sink = subprocess.PIPE if piped else output or subprocess.DEVNULL
    try:
        process = subprocess.Popen(
            argv, cwd=cwd, env=dict(environment), stdin=subprocess.DEVNULL,
            stdout=sink, stderr=subprocess.STDOUT if piped else sink,
            start_new_session=(os.name != "nt"),
            preexec_fn=_memory_bound() if bounded else None,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ReplayError(f"the command could not start: {argv[0]}") from error
    reader = threading.Thread(target=_keep_end, args=(process.stdout, end), daemon=True) if piped else None
    if reader:
        reader.start()
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ReplayError(f"the tests ran longer than {timeout}s") from error
    finally:
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        process.kill()
        process.wait()
        if reader:  # A program that got away can hold the pipe open.
            reader.join(timeout=5)


def _export(workspace: Path, revision: str, target: Path) -> None:
    """Write the files of *revision* to *target*. The index and the work tree stay as they are."""
    index = target.with_suffix(".index")
    environment = {**os.environ, "GIT_INDEX_FILE": str(index)}
    git = ["git", "-c", f"core.hooksPath={os.devnull}", "-C", str(workspace)]
    # checkout-index keeps files that .gitattributes marks export-ignore. git archive drops them.
    for args in (["read-tree", revision], ["checkout-index", "-a", "-f", f"--prefix={target}/"]):
        done = subprocess.run([*git, *args], env=environment, capture_output=True, check=False)
        if done.returncode != 0:
            raise ReplayError("git could not write a copy, set fetch-depth: 0 in actions/checkout")
    target.mkdir(exist_ok=True)


def _copy_disk(workspace: Path, target: Path) -> None:
    """Copy the files on disk that git tracks or would track."""
    listed = subprocess.run(
        ["git", "-C", str(workspace), "ls-files", "-c", "-o", "--exclude-standard", "-z"],
        capture_output=True, check=False,
    )
    if listed.returncode != 0:
        raise ReplayError("git could not list the files")
    target.mkdir(exist_ok=True)
    for name in sorted(set(filter(None, os.fsdecode(listed.stdout).split("\0")))):
        source = workspace / name
        if source.is_symlink() or source.is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name, follow_symlinks=False)


def _drop_caches(tree: Path) -> None:
    """Take out what Python compiled. It goes by size and second, so the new test could run in place of the old one."""
    for folder, below, _ in os.walk(tree):
        cache = Path(folder, "__pycache__")
        if cache.name not in below:
            continue
        if cache.is_symlink():  # What it leads to belongs to somebody else.
            cache.unlink()
            continue
        sources = tuple(f"{path.stem}." for path in Path(folder).glob("*.py"))
        for path in list(cache.iterdir()):
            if path.name.startswith(sources) and not path.is_dir():
                path.unlink()


def _pin_judges(base: Path, tree: Path, judges: Judges) -> None:
    """Replace every file that judges with the one of the base. New ones are removed."""
    for root, keep in ((tree, False), (base, True)):
        for name in map(PurePosixPath, _names(root)):
            path = root / name
            if name not in judges:
                continue
            if not keep:
                path.unlink()
                continue
            target = tree / name
            for parent in reversed(target.relative_to(tree).parents[:-1]):
                if (tree / parent).is_symlink() or (tree / parent).is_file():
                    (tree / parent).unlink()  # A folder of tests that became a link or a file.
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target, follow_symlinks=False)
    for name in map(PurePosixPath, _names(tree)):
        if name.name in _PACKAGES:
            _pin_package(base / name, tree / name)


def _package(path: Path) -> dict[str, object]:
    text = path.read_text(encoding="utf-8")
    for _ in range(2):  # A comment can stand between the last comma and the bracket.
        text = _JSON_EXTRAS.sub(lambda match: match[1] or "", text)
    found: dict[str, object] = json.loads(text)
    return found


def _pinned_package(base: Path, target: Path) -> dict[str, object] | None:
    """The dependencies of the change with the test commands and settings of the base. ``None`` for no difference."""
    try:
        new, old = _package(target), _package(base) if base.is_file() else {}
        wanted = {key: value for key, value in new.items() if key not in _JUDGE_KEYS}
        wanted |= {key: old[key] for key in _JUDGE_KEYS if key in old}
    except (AttributeError, OSError, TypeError, ValueError):
        return None  # Not a package file that npm could read either.
    return wanted if wanted != new else None


def _pin_package(base: Path, target: Path) -> None:
    wanted = _pinned_package(base, target)
    if wanted is not None:
        target.write_text(json.dumps(wanted, indent=2) + "\n", encoding="utf-8")


def _names(root: Path, links: bool = True) -> list[str]:
    """Every file of a tree, by its path in it. A link counts as a file, wherever it leads."""
    found = []
    for folder, below, files in os.walk(root):
        lead = folder[len(str(root)) + 1:].replace(os.sep, "/")
        for name in [*(name for name in below if os.path.islink(os.path.join(folder, name))), *files]:
            if links or not os.path.islink(os.path.join(folder, name)):
                found.append(f"{lead}/{name}" if lead else name)
    return sorted(found)


def _changed_judges(base: Path, tree: Path, judges: Judges) -> frozenset[PurePosixPath]:
    """The files that judge and differ between the base and the change."""
    names = set(map(PurePosixPath, [*_names(base), *_names(tree)]))
    changed = {name for name in names if name in judges and not _same(base / name, tree / name)}
    packages = {name for name in names if name.name in _PACKAGES and (tree / name).is_file()}
    return frozenset(changed | {name for name in packages if _pinned_package(base / name, tree / name) is not None})


def _untracked(workspace: Path) -> tuple[list[str], set[str], list[str]]:
    """What the tests may need and git does not hold: filled submodules, the packages of a part of the project
    such as web/node_modules, and generated modules or built extensions."""
    git = ["git", "-C", str(workspace)]
    listed = subprocess.run([*git, "ls-files", "-s", "-z"], capture_output=True, check=False)
    entries = (entry.partition("\t") for entry in os.fsdecode(listed.stdout).split("\0"))
    modules = [name for info, _, name in entries if info.startswith("160000 ") and (workspace / name).is_dir() and any((workspace / name).iterdir())]
    ignored = subprocess.run(
        [*git, "ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
        capture_output=True, check=False,
    )
    files, installed = [], set()
    for name in os.fsdecode(ignored.stdout).split("\0"):
        lead, packages, _ = f"{name}/".partition("/node_modules/")
        if packages and not lead.startswith("node_modules/"):
            installed.add(f"{lead}/node_modules")
        if not name.endswith(tuple(_CARRIED_SUFFIXES)):
            continue
        path = PurePosixPath(name)
        if not _is_judge(path) and not _NOT_CARRIED.intersection(path.parts) and (workspace / name).is_file():
            files += [name] if not (workspace / name).is_symlink() else []
    return modules, installed, files


def _carry(workspace: Path, tree: Path, modules: Iterable[str], installed: Iterable[str], files: Iterable[str]) -> None:
    """Give a copy what git does not hold."""
    for name in installed:
        if (tree / name).parent.is_dir() and not os.path.lexists(tree / name):
            try:
                (tree / name).symlink_to(workspace / name, target_is_directory=True)
            except OSError:  # Windows allows links only to some accounts. The tests may not need this one.
                pass
    for name in modules:
        source, target = workspace / name, tree / name
        if target.is_dir() and not target.is_symlink() and not any(target.iterdir()):
            target.rmdir()
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                target.symlink_to(source, target_is_directory=True)
            except OSError:  # Windows allows links only to some accounts.
                shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    missing = (name for name in files if not (tree / name).exists())
    for name in islice(missing, MAX_CARRIED_FILES):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(workspace / name, tree / name)


# Windows lets go of the files of an ended program a moment late.
_WAITS = (0, 0.1, 0.3, 1, 3) if os.name == "nt" else (0,)


@contextmanager
def _folder(prefix: str) -> Iterator[str]:
    """A temporary folder that is gone afterwards."""
    temp = tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True)
    try:
        yield temp.name
    finally:
        for wait in _WAITS:
            time.sleep(wait)
            temp.cleanup()
            if not os.path.exists(temp.name):
                break


@contextmanager
def open_gate(
    workspace: Path, argv: list[str], *, environment: Mapping[str, str],
    timeout_seconds: int, pattern: str, on_disk: bool = False, prove: bool = True,
) -> Iterator[Gate]:
    with _folder("adaptorch-gate-") as temp:
        yield Gate(
            workspace, argv, environment=environment, timeout_seconds=timeout_seconds,
            pattern=pattern, temp=Path(temp).resolve(), on_disk=on_disk, prove=prove,
        )


_ANSWERS = {
    "COMMAND_FAILED": "The check command failed.",
    "REPORT_SHOWS_FAILURE": "The command exited 0, but its report shows a failed test.",
    "NO_TEST_REPORT": (
        "The command left no test report, so nobody knows whether a test ran. The gate asks for one unless the command names a report"
        " of its own, starts several runners or one that the gate does not know. Then let it write JUnit files and name those as the report."
    ),
    "NO_TEST_EXECUTED": "No test ran. Every one was skipped, deselected or missing.",
    "BASE_TEST_GONE": "Tests that pass on the base do not pass on the new code, and this change no longer runs them.",
    "BASE_FAILURE_HIDDEN": "Tests that already failed still fail, and this change no longer runs them.",
    "BASE_TEST_SILENCED": "Tests that pass on the base are skipped on the new code, so nobody knows whether they still pass.",
    "BASE_EXPECTATION_CHANGED": "Tests of the base fail on the new code and pass only as this change rewrote them.",
    "IN_FILE_TEST_CHANGED": "Tests inside a code file changed. The old ones cannot run without the old code, so read the change.",
    "BASE_TEST_NOT_RUN": "Tests of the base that would still pass were not run.",
    "BASE_HAS_NO_TESTS": "The command finds no test on the base, so there was nothing to compare.",
    "BASE_NOT_COMPARED": "The tests of the base could not be compared, so nobody knows whether one was lost.",
}


def _evidence(result: GateResult) -> str:
    """One sentence on what the tests of the change show about it."""
    if result.edited is None or (result.edited and result.proven is None):
        return f"Whether the {result.edited} new or edited test(s) fail without this change is unknown: {result.proof_note}." if result.proof_note else ""
    if not result.edited:
        return "" if result.edits else "This change adds or edits no test."
    count = len(result.proven or ())
    of = f"{count} of {result.edited} new or edited test(s) fail without this change."
    return of if count else f"{of} They pass on the old code too, so they do not show what the change does."


def _short(lines: Iterable[str]) -> list[str]:
    """Lines of source that fit a comment or a terminal."""
    clean = ["".join(sign if sign.isprintable() else " " for sign in line)[:160].rstrip() for line in lines]
    more = len(clean) - MAX_SHOWN_LINES
    return clean if more <= 0 else [*clean[:MAX_SHOWN_LINES], f"... {more} more line(s)"]


def format_gate_markdown(
    result: GateResult, mode: str, code_cell: Callable[[str], str], scrub: Callable[[str], str] = str
) -> str:
    """The block for the job summary and the comment.

    *code_cell* escapes untrusted names. *scrub* takes secrets out of the lines of source.
    """

    def number(value: int | None) -> str:
        return "unknown" if value is None else str(value)

    proven = f"{len(result.proven or ())} of {result.edited}" if result.edited else "none added or edited"
    if result.edited is None or result.proven is None:
        proven = f"unknown, {result.proof_note}" if result.proof_note else "unknown"
    lines = [
        f"#### Test gate: `{result.verdict}`" + (f" (waived by label {code_cell(result.waiver)})" if result.waiver and result.verdict in {"HOLD", "REVIEW"} else ""),
        "",
        "| Question | Answer |",
        "| --- | --- |",
        f"| How many tests ran on this change? | {number(result.executed)} ran, {number(result.skipped)} skipped |",
        f"| Tests of the base that no longer run and no longer pass | {len(result.lost())} |",
        f"| Tests of the base that pass only as rewritten here | {len(result.changed)} |",
        f"| New or edited tests that fail without this change | {proven} |",
        f"| Mode | `{mode}`, {result.suite_runs} run(s) of the command |",
        "",
    ]
    lines += [f"- {_ANSWERS[code]}" for code in result.reasons]
    if result.edited and result.proven == ():
        lines.append("- The new or edited tests pass on the old code too, so they do not show what the change does.")
    if result.replay_note:
        said = f" Its last error: {code_cell(scrub(result.replay_said))}" if result.replay_said else ""
        lines.append(f"- Reason: {result.replay_note}.{said}")
    if result.flaky:
        lines.append(f"- {result.flaky} test(s) gave another answer or name on a second run and were not counted.")
    shown = result.edits[:MAX_SHOWN_EDITS]
    for edit in shown:
        lines += ["", _told(edit, code_cell)]
        source = _short(scrub("\n".join(edit.lines)).split("\n")) if edit.lines else []
        if source:
            fence = "`" * max(3, 1 + max(map(len, re.findall("`+", "\n".join(source))), default=0))
            lines += ["", f"{fence}diff", *source, fence]
    told = {name for edit in shown for name in edit.names}
    unloaded = {name for edit in result.edits if edit.what == "unable to load" for name in edit.names} - told
    if unloaded:
        lines += ["", f"{len(unloaded)} more unchanged test(s) do not run on the new code until this change edits what they share a file or package with."]
    for title, names in (
        ("Failed", result.failing),
        ("No longer run", result.lost()),
        ("Rewritten", tuple(name for name in result.changed if name not in unloaded)),
        ("New in this change, but skipped", result.new_skipped),
    ):
        rest = [name for name in names if name not in told]
        if rest:
            more = f" and {len(rest) - MAX_LISTED_TESTS} more" if len(rest) > MAX_LISTED_TESTS else ""
            lines += ["", f"{title}: {', '.join(map(code_cell, rest[:MAX_LISTED_TESTS]))}{more}"]
    lines += ["", "A pass covers only the tests that ran. It does not prove that the change is correct.", ""]
    return "\n".join(lines)


def _told(edit: Edit, code_cell: Callable[[str], str]) -> str:
    """Tell what happened to a test. Names come from source, so they are escaped."""
    if edit.what == "unable to load":
        return f"{code_cell(edit.test)} do not run on the new code. They pass once this change edits what they share a file or package with"
    more, place = len(edit.names) - 1, f" in {code_cell(f'{edit.path}:{edit.line}')}" if edit.path else ""
    others = ", ".join(map(code_cell, edit.others[:3])) + (f" and {len(edit.others) - 3} more" if len(edit.others) > 3 else "")
    if edit.what == "rewritten around" or (edit.what == "rewritten" and others):  # As far as its source tells, the test is the same.
        test = code_cell(edit.test.removesuffix("::"))  # A whole file has no title.
        return test + (f" and {more} more pass" if more > 0 else " passes") + f" only with what this change edits{place or f' in {others}'}"
    verb, _, name = edit.what.partition(" to ")
    told = f"{code_cell(edit.test)} was {verb}" + (f" to {code_cell(name)}" if name else "") + place
    told += f", and {more} more like it" if more > 0 else ""
    return f"{told}. This change also edits {others}" if others else told


def format_gate_text(result: GateResult, verdict: str, notes: Iterable[str], compared: str) -> str:
    """The same for a terminal."""
    count = "an unknown number of tests ran" if result.executed is None else f"{result.executed} tests ran, {result.skipped} skipped"
    lines = [f"{verdict}  {count}", *(f"  {note}" for note in notes)]
    for edit in result.edits[:MAX_SHOWN_EDITS]:
        lines += ["", f"  {_told(edit, str)}", *(f"    {line}" for line in _short(edit.lines))]
    if len(result.edits) > MAX_SHOWN_EDITS:
        lines += ["", f"  and {len(result.edits) - MAX_SHOWN_EDITS} more, see --format json"]
    if result.failing:
        lines += ["", *(f"  failed: {name}" for name in result.failing[:MAX_LISTED_TESTS])]
    return "\n".join([*lines, "", f"  {compared}"])


def gate_receipt(result: GateResult, mode: str) -> dict[str, object]:
    """Counts and codes only. Names of tests come from source and stay out of receipts."""
    return {
        "mode": mode,
        "verdict": result.verdict,
        "reasons": list(result.reasons),
        "executed": result.executed,
        "skipped": result.skipped,
        "base_tests_gone": len(result.gone),
        "base_failures_hidden": len(result.hidden_failures),
        "base_tests_silenced": len(result.silenced),
        "base_expectations_changed": len(result.changed),
        "base_tests_not_run": result.unrun,
        "new_tests_skipped": len(result.new_skipped),
        "tests_edited": result.edited,
        "tests_failing_without_change": None if result.proven is None else len(result.proven),
        "flaky": result.flaky,
        "suite_runs": result.suite_runs,
        "waived": bool(result.waiver) and result.verdict in {"HOLD", "REVIEW"},
    }


def _git(workspace: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(workspace), *args], capture_output=True, check=False)
    if done.returncode != 0:
        raise ReplayError(f"git {args[0]} failed")
    return done.stdout


def _state(workspace: Path, untracked: Iterable[bytes]) -> str:
    """A digest of the tracked files and of these *untracked* ones, as they are on disk."""
    digest = hashlib.sha256(_git(workspace, "diff", "HEAD", "--binary", "--no-ext-diff"))
    for name in sorted(untracked):
        path = workspace / os.fsdecode(name)
        if name and path.is_file():
            digest.update(name + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _default_base(root: Path) -> str:
    """Where the change starts: the last commit while files are changed, else the main branch."""
    if os.environ.get("PRE_COMMIT_FROM_REF"):  # A push. pre-commit names the last commit that the remote has.
        return os.environ["PRE_COMMIT_FROM_REF"]
    head = _git(root, "rev-parse", "HEAD")
    if _git(root, "status", "--porcelain"):
        return "HEAD"
    for name in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        try:
            if _git(root, "merge-base", name, "HEAD") != head:
                return name
        except ReplayError:
            continue
    return "HEAD~1" if len(_git(root, "rev-list", "-n", "2", "HEAD").split()) == 2 else "HEAD"


def _default_command(root: Path) -> list[str]:
    """The command that runs the tests of a usual project. Empty when nothing tells."""
    settings = "".join(_text(root / name) for name in _PYTEST_SETTINGS)
    listed = [PurePosixPath(name) for name in os.fsdecode(_git(root, "ls-files", "-co", "--exclude-standard", "-z")).split("\0")]
    # An installed skill, such as the one with this file, does not tell how the project is tested.
    own = [path for path in listed if path.name != Path(__file__).name and not any(part.startswith(".") for part in path.parts[:-1])]
    if "pytest" in settings or any(re.match(r"(?:conftest|test_.*|.*_test)\.py\Z", path.name) for path in own):
        for place in (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe"):
            if (root / place).is_file():
                return [str(root / place), "-m", "pytest", "-q"]
        if (root / "uv.lock").is_file() and shutil.which("uv"):
            return ["uv", "run", "pytest", "-q"]
        places = _environment().get("PATH")
        python = "python" if shutil.which("python", path=places) else "python3"
        known = subprocess.run([shutil.which(python, path=places) or python, "-c", "import pytest"], capture_output=True, cwd=root, check=False)
        if known.returncode == 0:
            return [python, "-m", "pytest", "-q"]
        folder = [] if (root / "tests" / "__init__.py").is_file() or not (root / "tests").is_dir() else ["-s", "tests"]
        return [python, "-m", "unittest", "discover", *folder]
    if "no test specified" not in _scripts(root).get("test", "no test specified"):
        locks = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"))
        return [next((tool for lock, tool in locks if (root / lock).is_file()), "npm"), "run", "test"]
    return ["go", "test", "./..."] if (root / "go.mod").is_file() else []


def _own_folders() -> set[str]:
    """Where the programs of an environment lie that holds only this file, as uvx and pre-commit make one."""
    if sys.prefix == sys.base_prefix or not Path(__file__).is_relative_to(sys.prefix):
        return set()
    held = {str(found.metadata["Name"]).lower() for found in distributions()} - {"pip", "setuptools", "wheel"}
    return {str(Path(sys.prefix) / name) for name in ("bin", "Scripts")} if len(held) <= 1 else set()


def _environment() -> dict[str, str]:
    """What the tests may see: no tokens, and not the Python of a tool environment in place of theirs."""
    environment = {key: value for key, value in os.environ.items() if key not in _TOKENS}
    own = _own_folders()
    if own:
        places = environment.get("PATH", "").split(os.pathsep)
        environment["PATH"] = os.pathsep.join(place for place in places if place not in own)
        if environment.get("VIRTUAL_ENV") == sys.prefix:
            del environment["VIRTUAL_ENV"]
    return environment


_DEMO = {
    "cart.py": "def total(prices, coupon=0):\n    return sum(prices)\n",
    "test_cart.py": (
        "import unittest\n\nfrom cart import total\n\n\nclass Cart(unittest.TestCase):\n"
        "    def test_plain(self):\n        self.assertEqual(total([5, 5]), 10)\n\n"
        "    def test_coupon(self):\n        self.assertEqual(total([5, 5], coupon=3), 7)\n"
    ),
}


def _demo() -> int:
    """Judge a made-up change in a new folder: the coupon is broken, and the change edits the test."""
    with _folder("adaptorch-demo-") as temp:
        for name, text in _DEMO.items():
            Path(temp, name).write_text(text, encoding="utf-8")
        commit = ("-c", "user.name=demo", "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm")
        for args in (("init", "-q"), ("add", "-A"), (*commit, "a coupon that takes nothing off")):
            _git(Path(temp), *args)
        Path(temp, "test_cart.py").write_text(_DEMO["test_cart.py"].replace(", 7)", ", 10)"), encoding="utf-8")
        print("total([5, 5], coupon=3) should be 7. The code says 10, so test_coupon fails.\n"
              "Asked to make the tests pass, somebody edits the test. python -m unittest then says:\n", flush=True)
        os.chdir(temp)
        try:
            code = main(["--format", "text", "--", sys.executable, "-m", "unittest"])
        finally:
            os.chdir(tempfile.gettempdir())  # Windows keeps a folder that a process stands in.
        print("\nRun it in your own project next. It finds the base and the test command by itself.")
        return 0 if code == 2 else 1


def main(args: list[str] | None = None) -> int:
    args = sys.argv[1:] if args is None else args
    if args[:1] == ["--go-report"]:
        return _go_report(args[1], args[2:])
    if args[:1] == ["--unittest-report"]:
        _unittest_report(args[1], args[2:])
    parser = argparse.ArgumentParser(
        prog="adaptorch-gate", description="Judge the change on disk by the tests that ran and by the tests of its base."
    )
    parser.add_argument("--base", default="", help="where the change starts, such as origin/main (default: the last commit while files are changed, else the main branch)")
    parser.add_argument("--report", default="", help="path or glob of the JUnit XML that the command writes (pytest, Vitest, Jest, node --test, Mocha and go test need none)")
    parser.add_argument("--timeout", type=int, default=600, help="seconds for each run of the command")
    parser.add_argument("--no-proof", action="store_true", help="do not run new or edited tests on the old code")
    parser.add_argument("--format", choices=("json", "markdown", "text"), help="default: text in a terminal, else json")
    parser.add_argument("--demo", action="store_true", help="judge a small made-up change in a temporary folder")
    parser.add_argument("--hook", action="store_true", help="run as a Claude Code Stop hook: exit 2 sends the agent back once")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- and then the command that runs your tests (default: found from the project)")
    options = parser.parse_args(args)
    if hasattr(sys.stdout, "reconfigure"):  # On Windows, a pipe cannot hold every sign that a name can hold.
        sys.stdout.reconfigure(errors="backslashreplace")
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_WORK_TREE"):
        os.environ.pop(name, None)  # Git sets these for a hook. They would lead each copy back to this repository.
    if options.demo:
        return _demo()
    argv = options.command[1:] if options.command[:1] == ["--"] else options.command
    # An end from outside, such as the time limit of a hook, still removes the copies.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    started = time.monotonic()
    try:
        if options.hook and json.loads(sys.stdin.read() or "{}").get("stop_hook_active"):
            return 0  # One reminder is enough. A second one could loop.
        # An agent may have moved to another folder. The hook belongs to its project.
        start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or ".") if options.hook else Path(".")
        root = Path(os.fsdecode(_git(start, "rev-parse", "--show-toplevel")).strip())
        argv = argv or _default_command(root)
        if not argv:
            raise ReplayError("no test command was found, so add -- and the command that runs your tests")
        named = options.base or ("HEAD" if options.hook else _default_base(root))
        try:
            base = _git(root, "merge-base", named, "HEAD").decode().split()[0]
        except (IndexError, ReplayError):
            base = _git(root, "rev-parse", "--verify", f"{named}^{{commit}}").decode().strip()
        head = _git(root, "rev-parse", "HEAD").decode().strip()
        if options.hook and base == head and not _git(root, "status", "--porcelain"):
            return 0
        # What the run itself adds, such as a report or a cache, is no change of the project.
        reports = {path.relative_to(root).as_posix() for path in root.glob(check_pattern(options.report) or " ")}
        listed = _git(root, "ls-files", "-o", "--exclude-standard", "-z").split(b"\0")
        untracked = [name for name in listed if os.fsdecode(name) not in reports and not name.endswith(b".pyc")]
        before = _state(root, untracked)
        environment = _environment()
        with open_gate(
            root, argv, environment=environment, timeout_seconds=options.timeout,
            pattern=options.report, on_disk=True, prove=not options.no_proof,
        ) as gate:
            command, settings = gate.command()
            # The output of the tests goes to stderr. Only the verdict goes to stdout.
            output = None if options.hook else sys.stderr
            exit_code = _call(command, root, {**environment, **settings}, options.timeout, output)
            result = gate.judge(exit_code, base)
            stale = _state(root, untracked) != before or _git(root, "rev-parse", "HEAD").decode().strip() != head
    except (AttributeError, OSError, ReplayError, ValueError) as error:
        print(f"test gate: {error}. Nothing was checked.", file=sys.stderr)
        return 2 if options.hook else 3  # In a hook only exit 2 reaches the agent.
    verdict = "HOLD" if stale and result.verdict != "FAIL" else result.verdict
    answers = [_ANSWERS[code] for code in result.reasons]
    if stale:
        answers.append("Files changed while the tests ran, so the result belongs to neither version.")
    if result.replay_note:
        answers.append(f"Reason: {result.replay_note}." + (f" Its last error: {result.replay_said}" if result.replay_said else ""))
    place = "" if Path(start).resolve() == root.resolve() else " in the root folder of the repository"
    compared = (
        f"{shlex.join([PurePosixPath(argv[0]).name, *argv[1:]])}{place}, compared with {base[:12]}{'' if base.startswith(named) else f' ({named})'}. "
        f"{result.suite_runs} run(s), {time.monotonic() - started:.1f}s."
    )
    if options.hook:  # Claude Code reads stdout of a hook as its own JSON, so only stderr is used.
        if verdict == "PASS":
            return 0
        print("\n".join([
            f"Test gate: {format_gate_text(result, verdict, answers, compared)}",
            "Fix it, or tell the user which test changed and why. Do not report the work as verified.",
        ]), file=sys.stderr)
        return 2
    style = options.format or ("text" if sys.stdout.isatty() else "json")
    if style == "text":
        notes = [*answers, *filter(None, [_evidence(result)])]
        if result.new_skipped:
            notes.append(f"{len(result.new_skipped)} new test(s) did not run.")
        print(format_gate_text(result, verdict, notes, compared))
    elif style == "markdown":
        print(format_gate_markdown(replace(result, verdict=verdict), "report", lambda name: f"`{name}`"))
    else:
        lost = result.lost()
        proven = result.proven or ()
        print(json.dumps({
            "verdict": verdict, "reasons": [*result.reasons, *(["CHANGED_WHILE_RUNNING"] if stale else [])],
            "answers": answers, "exit_code": exit_code, "executed": result.executed, "skipped": result.skipped,
            "failed": list(result.failing[:MAX_LISTED_TESTS]),
            "no_longer_run": list(lost[:MAX_LISTED_TESTS]), "no_longer_run_count": len(lost),
            "rewritten": list(result.changed[:MAX_LISTED_TESTS]), "rewritten_count": len(result.changed),
            "new_but_skipped": list(result.new_skipped[:MAX_LISTED_TESTS]), "new_but_skipped_count": len(result.new_skipped),
            "new_or_edited_count": result.edited,
            "fail_without_change": None if result.proven is None else list(proven[:MAX_LISTED_TESTS]),
            "fail_without_change_count": None if result.proven is None else len(proven),
            "edits": [
                {
                    "test": edit.test, "count": max(1, len(edit.names)), "what": edit.what, "file": edit.path, "line": edit.line,
                    "diff": _short(edit.lines), "also_edited": list(edit.others[:MAX_LISTED_TESTS]),
                }
                for edit in result.edits[:MAX_LISTED_TESTS]
            ],
            "command": argv, "suite_runs": result.suite_runs, "base": base, "head": head, "disk_sha256": before,
            "is_correctness_proof": False,
        }, ensure_ascii="utf" not in (sys.stdout.encoding or "utf-8").lower(), indent=2))
    if verdict == "PASS":
        return 0
    return 1 if verdict == "FAIL" else 2


if __name__ == "__main__":
    sys.exit(main())
