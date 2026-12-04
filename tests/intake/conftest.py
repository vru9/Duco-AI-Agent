import pytest

from duco import llm


def pytest_configure(config):
    config.addinivalue_line("markers", "live: calls the Claude API (run with -m live)")


def pytest_collection_modifyitems(config, items):
    selected = "live" in (config.getoption("-m") or "")
    for item in items:
        if "live" in item.keywords:
            if not selected:
                item.add_marker(pytest.mark.skip(reason="live test: run with -m live"))
            elif not llm.available():
                item.add_marker(pytest.mark.skip(reason="no Claude API key configured"))
