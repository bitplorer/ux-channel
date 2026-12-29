"""Shared fixtures for monorepo Python gate tests."""
from __future__ import annotations

import functools
import os
import re
from pathlib import Path
from types import CodeType, FunctionType, ModuleType

import pytest

DEV_SECRET = "dev-secret-key-32chars-minimum!!!!"
ORACLE_SECRET = "conformance-oracle-secret-32chars!!"


@pytest.fixture
def secret() -> str:
    return DEV_SECRET


@pytest.fixture
def oracle_secret() -> str:
    return ORACLE_SECRET


# CI runs the browser tests with ``-m browser``. A test that starts one without the marker stops every run.

_BROWSER = re.compile(r"google-chrome|chromium|msedge|CHROME_PATH|\.mjs$")


def pytest_configure(config):
    config.addinivalue_line("markers", "browser: starts a real browser; CI runs these in a job of their own")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    here = Path(__file__).parent  # pytest passes the tests of every folder in the run
    missed = {
        item.nodeid.split("[")[0]
        for item in items
        if here in item.path.parents and not item.get_closest_marker("browser") and _starts_a_browser(item)
    }
    if missed:
        raise pytest.UsageError("needs @pytest.mark.browser, or CI does not run it: " + ", ".join(sorted(missed)))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.skipped and item.get_closest_marker("browser") and os.environ.get("UX_KEEP_VALUE_REQUIRE_BROWSER") == "1":
        report.outcome = "failed"
        report.longrepr = f"a browser test must not skip here: {report.longrepr}"
    return report


def _starts_a_browser(item) -> bool:
    fixtures = [d.func for defs in item._fixtureinfo.name2fixturedefs.values() for d in defs]
    return any(_leads_to_a_browser(f, set()) for f in [getattr(item, "function", None), *fixtures])


def _leads_to_a_browser(value, seen: set) -> bool:
    """If ``value``, or a function of the tests that it names, holds the name of a browser or of a node script."""
    if isinstance(value, str):
        return bool(_BROWSER.search(value))
    if isinstance(value, (tuple, list, frozenset)):
        return any(_leads_to_a_browser(one, seen) for one in value)
    if isinstance(value, functools._lru_cache_wrapper):
        value = value.__wrapped__
    if not isinstance(value, FunctionType) or value in seen or value.__module__.startswith(("ux_channel", "_pytest")):
        return False
    seen.add(value)
    names, constants = _parts(value.__code__)
    known = value.__globals__
    spaces = [known, *(vars(known[n]) for n in names if isinstance(known.get(n), ModuleType))]
    named = [space[n] for space in spaces for n in names if n in space]
    return any(_leads_to_a_browser(one, seen) for one in [*constants, *named, vars(value).get("__wrapped__")])


def _parts(code: CodeType) -> tuple[set, list]:
    names, constants = set(code.co_names), []
    for one in code.co_consts:
        if isinstance(one, CodeType):
            inner = _parts(one)
            names |= inner[0]
            constants += inner[1]
        else:
            constants.append(one)
    return names, constants
