"""Deck folders: discovery, config, template, registry, locking and git."""

from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

CONFIG_NAME = "keydeck.toml"
SYNC_MESSAGE = "chore(sync): keynote save"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class KeydeckError(Exception):
    """A user error: printed without a traceback, exit code 1."""


def config_dir() -> Path:
    """Folder holding config.toml, decks.json and the default template."""
    return Path(os.environ.get("KEYDECK_CONFIG_DIR", "~/.config/keydeck")).expanduser()


def user_config() -> dict:
    """The parsed config_dir()/config.toml, or {} when it does not exist."""
    path = config_dir() / "config.toml"
    try:
        return tomllib.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise KeydeckError(f"cannot read {path}: {e}") from e


def user_template_dir() -> Path:
    """KEYDECK_TEMPLATE_DIR, else `template` in config.toml, else config_dir()/template."""
    env = os.environ.get("KEYDECK_TEMPLATE_DIR")
    if env:
        return Path(env).expanduser()
    configured = user_config().get("template")
    if configured:
        return Path(str(configured)).expanduser()
    return config_dir() / "template"


def package_template_dir() -> Path:
    return Path(str(resources.files("keydeck") / "template"))


def fallback_base_keyx() -> Path:
    """Apple's Tidal fixture, used as base.keyx until the user exports a theme."""
    import creator_studio_doc_format as csdf

    return Path(csdf.__file__).parent / "examples" / "fixtures" / "Tidal_en.keyx"


def template_files() -> dict[str, Path]:
    """Template file name -> path. Files in the user template folder override the
    package defaults one by one (the user folder may hold only base.keyx)."""
    files: dict[str, Path] = {}
    for d in (package_template_dir(), user_template_dir()):
        if d.is_dir():
            for f in d.iterdir():
                if f.is_file() and not f.name.startswith("__") and f.name != ".DS_Store":
                    files[f.name] = f
    return files


def template_file(name: str) -> Path | None:
    """The effective template file called ``name``, if any."""
    return template_files().get(name)


def cache_dir() -> Path:
    """Compile cache for loose documents."""
    return Path(os.environ.get("KEYDECK_CACHE_DIR", "~/Library/Caches/keydeck")).expanduser()


BASE_NOTE = (
    "note: {path} is Apple's Tidal sample theme; export your own theme from Keynote 16 "
    "(File > Export To > Keynote Interchange) and run `keydeck template set-base FILE.keyx`"
)


def _size(v) -> int | float:
    """A slide dimension: an int when whole, else the float (never truncated)."""
    f = float(v)
    return int(f) if f.is_integer() else f


@dataclass
class Config:
    title: str = ""
    theme: str = "White"
    base: str = ""
    width: int | float = 1920
    height: int | float = 1080
    eq_size: float = 40
    eq_color: str = ""
    eq_mode: str = "display"
    engine: str = "pdflatex"
    palette: dict[str, str] = field(default_factory=dict)
    track_key: bool = True
    max_key_mb: float = 50

    @classmethod
    def load(cls, path: Path) -> Config:
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise KeydeckError(f"cannot read {path}: {e}") from e
        d = data.get("deck", {})
        e = data.get("equations", {})
        s = data.get("sync", {})
        cfg = cls(
            title=str(d.get("title", "")),
            theme=str(d.get("theme", "White")),
            base=str(d.get("base", "")),
            width=_size(d.get("width", 1920)),
            height=_size(d.get("height", 1080)),
            eq_size=float(e.get("size", 40)),
            eq_color=str(e.get("color", "")),
            eq_mode=str(e.get("mode", "display")),
            engine=str(e.get("engine", "pdflatex")),
            palette={str(k): str(v) for k, v in data.get("palette", {}).items()},
            track_key=bool(s.get("track_key", True)),
            max_key_mb=float(s.get("max_key_mb", 50)),
        )
        if cfg.engine not in ("pdflatex", "lualatex", "xelatex"):
            raise KeydeckError(f"unknown engine {cfg.engine!r} in {path}")
        if cfg.eq_mode not in ("display", "inline", "text"):
            raise KeydeckError(f"unknown equation mode {cfg.eq_mode!r} in {path}")
        for name, hexv in cfg.palette.items():
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", name):
                raise KeydeckError(
                    f"palette name {name!r} in {path}: use letters and digits only "
                    "(it becomes an xcolor name)"
                )
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}", hexv):
                raise KeydeckError(f"palette color {name} = {hexv!r} is not #RRGGBB")
        return cfg

    def defaults(self) -> dict:
        size = int(self.eq_size) if float(self.eq_size).is_integer() else self.eq_size
        return {"size": size, "color": self.eq_color, "mode": self.eq_mode}


@dataclass
class Deck:
    root: Path
    config: Config

    @property
    def key_path(self) -> Path:
        return self.root / "deck.key"

    @property
    def yaml_path(self) -> Path:
        return self.root / "deck.yaml"

    @property
    def eq_dir(self) -> Path:
        return self.root / "equations"

    @property
    def images_dir(self) -> Path:
        return self.root / "images"

    @property
    def scratch(self) -> Path:
        p = self.root / ".keydeck"
        p.mkdir(exist_ok=True)
        return p

    @property
    def preamble(self) -> Path:
        return self.root / "preamble.tex"

    def base_path(self) -> Path | None:
        if not self.config.base:
            return None
        p = Path(self.config.base).expanduser()
        if not p.is_absolute():
            cand = self.root / p
            p = cand if cand.exists() else (template_file(p.name) or cand)
        return p

    @classmethod
    def load(cls, root: Path) -> Deck:
        root = root.resolve()
        cfg_path = root / CONFIG_NAME
        if not cfg_path.is_file():
            raise KeydeckError(f"{root} is not a keydeck deck (no {CONFIG_NAME})")
        return cls(root, Config.load(cfg_path))


def find_deck_root(start: Path | None = None) -> Path | None:
    """The nearest folder at or above ``start`` holding keydeck.toml."""
    p = (start or Path.cwd()).resolve()
    for d in (p, *p.parents):
        if (d / CONFIG_NAME).is_file():
            return d
    return None


def resolve_deck(arg: str | None) -> Deck:
    """The deck named by --deck, else the one containing the working directory."""
    if arg:
        p = Path(arg).expanduser()
        root = find_deck_root(p) if p.exists() else None
        if root is None:
            raise KeydeckError(f"no deck at {arg} (no {CONFIG_NAME})")
        return Deck.load(root)
    root = find_deck_root()
    if root is None:
        raise KeydeckError(f"not inside a deck (no {CONFIG_NAME} here or above); pass --deck DIR")
    return Deck.load(root)


def deck_for_document(doc_path: str | None) -> Deck | None:
    """The deck whose deck.key is ``doc_path``, or None for a loose document."""
    if not doc_path:
        return None
    p = Path(doc_path)
    if p.name != "deck.key" or not (p.parent / CONFIG_NAME).is_file():
        return None
    try:
        return Deck.load(p.parent)
    except KeydeckError:
        return None


def loose_config() -> tuple[Config, Path | None]:
    """Config and preamble used for loose documents (from the template folder)."""
    cfg_path = template_file(CONFIG_NAME)
    cfg = Config.load(cfg_path) if cfg_path else Config()
    return cfg, template_file("preamble.tex")


def toml_string(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def template_init(force: bool = False) -> tuple[Path, list[str], list[str], str | None]:
    """Writes the package defaults into the user template folder.

    Existing files are kept unless ``force``; an existing base.keyx is never replaced
    (use ``template set-base``)."""
    dest = user_template_dir()
    dest.mkdir(parents=True, exist_ok=True)
    src = package_template_dir()
    written, kept = [], []
    for f in sorted(src.iterdir()):
        if f.name.startswith("__") or f.is_dir():
            continue
        target = dest / f.name
        if target.exists() and not force:
            kept.append(f.name)
            continue
        shutil.copy2(f, target)
        written.append(f.name)
    note = None
    if not (dest / "base.keyx").exists():
        shutil.copy2(fallback_base_keyx(), dest / "base.keyx")
        written.append("base.keyx")
        note = BASE_NOTE.format(path=dest / "base.keyx")
    return dest, written, kept, note


def new_deck(
    name: str, title: str | None, parent: Path | None, git: bool = True, watch: bool = True
) -> tuple[Deck, str | None]:
    """Creates a deck folder from the template; returns the deck and a base-theme note.
    With ``watch``, adds it to the decks TeXKey watches (register)."""
    root = ((parent or Path.cwd()) / name).resolve()
    if root.exists() and any(root.iterdir()):
        raise KeydeckError(f"{root} already exists and is not empty")
    tfiles = template_files()
    title = title or name
    today = _dt.date.today().isoformat()
    root.mkdir(parents=True, exist_ok=True)
    for sub in ("equations", "images", "renders", ".keydeck"):
        (root / sub).mkdir(exist_ok=True)
    note = None
    for f in sorted(tfiles.values(), key=lambda p: p.name):
        if f.name == "base.keyx":
            continue
        if f.name in ("CLAUDE.md", CONFIG_NAME, "deck.yaml"):
            text = f.read_text()
            if f.name != "CLAUDE.md":  # TOML and YAML both accept a JSON string
                text = text.replace('"{{title}}"', toml_string(title))
            text = text.replace("{{title}}", title).replace("{{date}}", today)
            (root / f.name).write_text(text)
        else:
            shutil.copy2(f, root / f.name)
    # Package templates ship dotfiles without the dot (wheel-safe names).
    for plain, dot in (("gitignore", ".gitignore"), ("gitattributes", ".gitattributes")):
        if (root / plain).exists():
            (root / plain).rename(root / dot)
    base = tfiles.get("base.keyx")
    if base is None:
        base = fallback_base_keyx()
        note = BASE_NOTE.format(path=user_template_dir() / "base.keyx")
    shutil.copy2(base, root / ".keydeck" / "base.keyx")
    for sub in ("equations", "images"):
        keep = root / sub / ".gitkeep"
        if not any((root / sub).iterdir()):
            keep.touch()
    deck = Deck.load(root)
    if git:
        git_run(root, "init", "-q", "-b", "main")
        git_run(root, "add", "-A")
        git_run(root, "commit", "-q", "-m", "chore: create deck")
    if watch:
        try:
            register(root)
        except OSError as e:  # the deck exists: a registry that cannot be written is not fatal
            print(f"keydeck: could not add {root} to {registry_path()}: {e}", file=sys.stderr)
    return deck, note


def registry_path() -> Path:
    return config_dir() / "decks.json"


def _default_registry() -> Path:
    return Path("~/.config/keydeck/decks.json").expanduser()


def _guard_registry_write() -> None:
    """Tests must never write the user's registry (TeXKey watches every deck in it)."""
    if "PYTEST_CURRENT_TEST" not in os.environ:
        return
    p, real = registry_path(), _default_registry()
    if p.resolve() == real.resolve() or os.path.realpath(p) == os.path.realpath(real):
        raise RuntimeError(
            f"a test tried to write the real deck registry {real}; set KEYDECK_CONFIG_DIR"
        )


def _temp_roots() -> list[str]:
    import tempfile

    roots = {"/tmp", "/private/tmp", "/var/folders", "/private/var/folders"}
    roots.add(os.path.realpath(tempfile.gettempdir()))
    for var in ("TMPDIR", "KEYDECK_TEST_DIR"):
        if os.environ.get(var):
            roots.add(os.path.realpath(os.environ[var]))
    return sorted(roots)


def is_temporary(root: Path | str) -> bool:
    """Whether ``root`` is in a temporary or scratch folder (/tmp, $TMPDIR,
    /var/folders, KEYDECK_TEST_DIR)."""
    r = os.path.realpath(str(root))
    return any(r == t or r.startswith(t.rstrip("/") + "/") for t in _temp_roots())


def _gone(path: str) -> bool:
    """The deck folder is definitively gone: the folder itself no longer exists while
    the folder that held it does. A missing keydeck.toml (a git checkout in progress),
    a renamed or missing parent folder, or a volume that is not mounted is not proof,
    so those decks are kept."""
    if os.path.isdir(path):
        return False
    parts = Path(path).parts
    if len(parts) > 2 and parts[1] == "Volumes" and not os.path.ismount(os.path.join(*parts[:3])):
        return False
    return os.path.isdir(os.path.dirname(path.rstrip("/")))


def _missing(path: str) -> bool:
    """The deck is not there now: no folder or no keydeck.toml (for `forget --missing`,
    which the user asks for; volumes that are not mounted are still kept)."""
    if os.path.isfile(os.path.join(path, CONFIG_NAME)):
        return False
    parts = Path(path).parts
    return not (
        len(parts) > 2 and parts[1] == "Volumes" and not os.path.ismount(os.path.join(*parts[:3]))
    )


def _read_registry() -> list[str]:
    try:
        data = json.loads(registry_path().read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(x) for x in data if isinstance(x, str)]


def _write_registry(decks: list[str]) -> None:
    _guard_registry_write()
    p = registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(decks, indent=2) + "\n")
        tmp.replace(p)
    finally:
        tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def file_lock(path: Path):
    """An exclusive flock on ``path`` + ".lock", for read-modify-write of a small JSON
    file. Where the file system has no locks (some SMB and NFS mounts), it goes on
    without one; the writes themselves stay atomic. Not reentrant."""
    fd = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            os.close(fd)
        fd = None
    try:
        yield
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def registry_lock():
    """Serialises changes to the registry between keydeck processes."""
    return file_lock(registry_path())


def _update_registry(change) -> tuple[list[str], list[str]]:
    """Applies ``change`` (list -> new list) under the lock, dropping folders that are
    definitively gone. Writes only when the list changes. Returns (before, after)."""
    _guard_registry_write()
    with registry_lock():
        before = _read_registry()
        after = [d for d in change(list(before)) if not _gone(d)]
        if after != before:
            _write_registry(after)
        return before, after


def registry(prune: bool = True) -> list[str]:
    """Paths of the decks TeXKey watches. Reading never writes the file; with
    ``prune``, folders that are definitively gone are left out of the answer (they
    are dropped from the file at the next change)."""
    decks = _read_registry()
    return [d for d in decks if not _gone(d)] if prune else decks


def unregister(root: Path | str) -> bool:
    """Removes a deck from the registry (the folder is kept). True when it was listed."""
    s = str(Path(root).expanduser().resolve())
    raw = str(Path(root).expanduser())
    listed = []

    def drop(decks):
        keep = [d for d in decks if d not in (s, raw) and os.path.realpath(d) != s]
        listed.append(len(keep) != len(decks))
        return keep

    _update_registry(drop)
    return listed[0]


def forget_where(test) -> list[str]:
    """Removes every listed deck for which ``test(path)`` holds; returns them."""
    removed: list[str] = []

    def drop(decks):
        removed.extend(d for d in decks if test(d))
        return [d for d in decks if d not in removed]

    _update_registry(drop)
    return removed


def forget_missing() -> list[str]:
    return forget_where(lambda d: _gone(d) or _missing(d))


def forget_temporary() -> list[str]:
    return forget_where(is_temporary)


def register(root: Path, force: bool = False) -> bool:
    """Adds a deck to the registry. Decks in temporary folders are left out unless
    ``force`` or KEYDECK_REGISTER_TEMP=1: they are test and scratch decks, and TeXKey
    would watch them. Returns whether the deck is listed now."""
    s = str(root.resolve())
    if not force and os.environ.get("KEYDECK_REGISTER_TEMP") != "1" and is_temporary(s):
        return False
    _update_registry(lambda decks: decks if s in decks else [*decks, s])
    return True


@contextlib.contextmanager
def deck_lock(deck: Deck, timeout: float | None = None):
    """Exclusive flock on DIR/.keydeck/lock. ``timeout=None`` waits forever.

    Raises TimeoutError when the lock is not acquired within ``timeout`` seconds.
    """
    path = deck.scratch / "lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        start = time.monotonic()
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if timeout is not None and time.monotonic() - start >= timeout:
                    raise TimeoutError(f"deck is locked: {path}") from None
                time.sleep(0.1)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def git_run(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if check and r.returncode != 0:
        raise KeydeckError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r


def is_git_repo(root: Path) -> bool:
    return (root / ".git").exists()


def _head_is_amendable_sync(root: Path, now: float | None = None) -> bool:
    """HEAD is a sync commit first authored < 10 min ago that no remote branch holds.

    Uses the author date (%at): ``commit --amend`` keeps it but refreshes the committer
    date, so the 10-minute window does not slide with every amend."""
    r = git_run(root, "log", "-1", "--format=%s%x00%at", check=False)
    if r.returncode != 0 or "\x00" not in r.stdout:
        return False
    subject, ts = r.stdout.strip().split("\x00")
    if subject != SYNC_MESSAGE:
        return False
    if (now or time.time()) - int(ts) >= 600:
        return False
    # Pushed (with or without an upstream configured): some remote branch contains HEAD.
    remote = git_run(root, "branch", "-r", "--contains", "HEAD", check=False)
    return not (remote.returncode != 0 or remote.stdout.strip())


# keydeck's lock files and half-written temporary files: never committed
SCRATCH_GLOBS = ("**/*.lock", "**/.*.tmp", "**/.*.tmp.pdf")


def commit_all(
    deck: Deck,
    message: str,
    *,
    coalesce: bool = False,
    warn: Callable[[str], None] | None = None,
) -> str | None:
    """Stage everything and commit. Returns "commit", "amend" or None (no change).

    ``coalesce``: amend HEAD when it is a recent, unpushed sync commit.
    """
    root = deck.root
    if not is_git_repo(root):
        return None
    exclude: list[str] = []
    key = deck.key_path
    if key.exists():
        size_mb = key.stat().st_size / 1e6
        if not deck.config.track_key:
            exclude.append("deck.key")
        elif size_mb > deck.config.max_key_mb:
            exclude.append("deck.key")
            if warn:
                warn(
                    f"deck.key is {size_mb:.0f} MB (> max_key_mb "
                    f"{deck.config.max_key_mb:g}); not staged"
                )
    specs = [f":(exclude){e}" for e in exclude]
    specs += [f":(exclude,glob){g}" for g in SCRATCH_GLOBS]
    git_run(root, "add", "-A", "--", ".", *specs)
    if exclude:
        git_run(root, "reset", "-q", "--", *exclude, check=False)
    # lock and temp files that an older keydeck committed: stop tracking them
    git_run(
        root,
        "rm",
        "-r",
        "-q",
        "--cached",
        "--ignore-unmatch",
        "--",
        *[f":(glob){g}" for g in SCRATCH_GLOBS],
        check=False,
    )
    st = git_run(root, "diff", "--cached", "--name-only")
    if not st.stdout.strip():
        return None
    if coalesce and message == SYNC_MESSAGE and _head_is_amendable_sync(root):
        git_run(root, "commit", "-q", "--amend", "--no-edit")
        return "amend"
    git_run(root, "commit", "-q", "-m", message)
    return "commit"
