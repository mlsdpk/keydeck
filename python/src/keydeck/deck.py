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
    name: str, title: str | None, parent: Path | None, git: bool = True
) -> tuple[Deck, str | None]:
    """Creates a deck folder from the template; returns the deck and a base-theme note."""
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
    register(root)
    return deck, note


def registry_path() -> Path:
    return config_dir() / "decks.json"


def registry() -> list[str]:
    """Paths of every deck created on this machine."""
    p = registry_path()
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return []
    return [str(x) for x in data if isinstance(x, str)]


def unregister(root: Path) -> None:
    s = str(root.resolve())
    decks = [d for d in registry() if d != s]
    p = registry_path()
    if not p.exists():
        return
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(decks, indent=2) + "\n")
    tmp.replace(p)


def register(root: Path) -> None:
    decks = registry()
    s = str(root.resolve())
    if s not in decks:
        decks.append(s)
    p = registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(decks, indent=2) + "\n")
    tmp.replace(p)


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
    git_run(root, "add", "-A", "--", ".", *[f":(exclude){e}" for e in exclude])
    if exclude:
        git_run(root, "reset", "-q", "--", *exclude, check=False)
    st = git_run(root, "diff", "--cached", "--name-only")
    if not st.stdout.strip():
        return None
    if coalesce and message == SYNC_MESSAGE and _head_is_amendable_sync(root):
        git_run(root, "commit", "-q", "--amend", "--no-edit")
        return "amend"
    git_run(root, "commit", "-q", "-m", message)
    return "commit"
