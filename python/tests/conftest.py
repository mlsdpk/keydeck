import os
import tempfile
import uuid
from pathlib import Path

import pytest

# Before any fixture or import-time code runs: no test, and no CLI process a test starts,
# may touch the user's config (TeXKey watches every deck in its decks.json). The autouse
# fixture below gives each test its own folders; this covers everything else.
_SESSION_CONFIG = tempfile.mkdtemp(prefix="keydeck-test-config-")
os.environ["KEYDECK_CONFIG_DIR"] = _SESSION_CONFIG
os.environ["KEYDECK_TEMPLATE_DIR"] = os.path.join(_SESSION_CONFIG, "template")
os.environ["KEYDECK_CACHE_DIR"] = os.path.join(_SESSION_CONFIG, "cache")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Keep tests away from ~/.config/keydeck, the user's template and caches."""
    monkeypatch.setenv("KEYDECK_CONFIG_DIR", str(tmp_path / "config"))
    # test decks live in temporary folders, which register() leaves out: tests run as
    # users do (the register_temp fixture lists them for tests of the registry)
    monkeypatch.delenv("KEYDECK_REGISTER_TEMP", raising=False)
    monkeypatch.setenv("KEYDECK_TEMPLATE_DIR", str(tmp_path / "template"))
    monkeypatch.setenv("KEYDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "keydeck test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "keydeck test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.invalid")
    yield


@pytest.fixture
def register_temp(monkeypatch):
    """new_deck and import list decks in temporary folders too (in the test's registry)."""
    monkeypatch.setenv("KEYDECK_REGISTER_TEMP", "1")


@pytest.fixture
def scratch(tmp_path):
    """A fresh directory for Keynote documents, under KEYDECK_TEST_DIR when it is set."""
    base = os.environ.get("KEYDECK_TEST_DIR")
    if not base:
        return tmp_path
    d = Path(base) / f"run-{uuid.uuid4().hex[:8]}"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def fixtures_dir():
    import creator_studio_doc_format as m

    return Path(m.__file__).parent / "examples" / "fixtures"


@pytest.fixture
def deck(tmp_path):
    from keydeck.deck import new_deck

    d, _ = new_deck("talk", "Test Talk", tmp_path)
    return d
