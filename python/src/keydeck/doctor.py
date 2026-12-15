"""`keydeck doctor`: checks the tools and permissions keydeck relies on."""

from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import keynote
from .deck import KeydeckError, config_dir, fallback_base_keyx, user_template_dir

LATEX_FILES = ("standalone.cls", "varwidth.sty", "xcolor.sty", "amsmath.sty")
KEYNOTE_APP_NAMES = ("Keynote Creator Studio.app", "Keynote.app")


@dataclass
class Check:
    name: str
    status: str  # "ok", "warn" or "fail"
    detail: str
    hint: str = ""

    def to_json(self) -> dict:
        return {"name": self.name, "status": self.status, "detail": self.detail, "hint": self.hint}


def _keynote_apps() -> list[Path]:
    """Installed apps with Keynote 16's bundle id."""
    found: list[Path] = []
    if shutil.which("mdfind"):
        r = subprocess.run(
            ["mdfind", f"kMDItemCFBundleIdentifier == '{keynote.BUNDLE_ID}'"],
            capture_output=True,
            text=True,
        )
        found = [Path(line) for line in r.stdout.splitlines() if line.endswith(".app")]
    for name in KEYNOTE_APP_NAMES:
        app = Path("/Applications") / name
        if app not in found and _bundle_info(app).get("CFBundleIdentifier") == keynote.BUNDLE_ID:
            found.append(app)
    return found


def _bundle_info(app: Path) -> dict:
    try:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            return plistlib.load(f)
    except (OSError, plistlib.InvalidFileException):
        return {}


def check_keynote() -> Check:
    if sys.platform != "darwin":
        return Check("Keynote 16", "fail", f"not available on {sys.platform}", "use macOS")
    for app in _keynote_apps():
        version = str(_bundle_info(app).get("CFBundleShortVersionString", ""))
        major = version.split(".")[0]
        if major.isdigit() and int(major) >= 16:
            return Check("Keynote 16", "ok", f"{app} ({version})")
    return Check(
        "Keynote 16",
        "fail",
        "not installed",
        "install Keynote 16 from the App Store (bundle id com.apple.Keynote)",
    )


def check_latex() -> list[Check]:
    pdflatex = shutil.which("pdflatex")
    if pdflatex is None:
        return [Check("pdflatex", "fail", "not on PATH", "install MacTeX or BasicTeX")]
    checks = [Check("pdflatex", "ok", pdflatex)]
    kpsewhich = shutil.which("kpsewhich")
    if kpsewhich is None:
        checks.append(
            Check(
                "LaTeX packages", "fail", "kpsewhich not on PATH", "add the TeX bin folder to PATH"
            )
        )
        return checks
    missing = []
    for name in LATEX_FILES:
        r = subprocess.run([kpsewhich, name], capture_output=True, text=True)
        if r.returncode != 0 or not r.stdout.strip():
            missing.append(name)
    if missing:
        packages = " ".join(Path(m).stem for m in missing)
        checks.append(
            Check(
                "LaTeX packages",
                "fail",
                f"missing {', '.join(missing)}",
                f"sudo tlmgr install {packages}",
            )
        )
    else:
        checks.append(Check("LaTeX packages", "ok", ", ".join(LATEX_FILES)))
    return checks


def check_git() -> Check:
    git = shutil.which("git")
    if git is None:
        return Check("git", "fail", "not on PATH", "xcode-select --install")
    return Check("git", "ok", git)


def check_template() -> Check:
    try:
        base = user_template_dir() / "base.keyx"
    except KeydeckError as e:
        return Check("template", "fail", str(e), f"fix {config_dir() / 'config.toml'}")
    if not base.is_file():
        return Check("template", "fail", f"{base} missing", "keydeck template init")
    try:
        fallback = fallback_base_keyx()
        is_sample = fallback.is_file() and base.read_bytes() == fallback.read_bytes()
    except OSError:
        is_sample = False
    if is_sample:
        return Check(
            "template",
            "warn",
            f"{base} is Apple's Tidal sample theme",
            "export your theme (File > Export To > Keynote Interchange) and run "
            "keydeck template set-base FILE.keyx",
        )
    return Check("template", "ok", str(base))


def check_registry() -> Check:
    """The decks TeXKey watches. Decks in temporary folders are reported, since test
    and scratch decks do not belong there."""
    from .deck import is_temporary, registry, registry_path

    try:
        decks = registry()
    except (OSError, RuntimeError) as e:
        return Check("watched decks", "warn", str(e))
    temp = [d for d in decks if is_temporary(d)]
    detail = f"{len(decks)} deck{'' if len(decks) == 1 else 's'} in {registry_path()}"
    if temp:
        shown = ", ".join(temp[:3]) + (" and more" if len(temp) > 3 else "")
        return Check(
            "watched decks",
            "warn",
            f"{detail}, {len(temp)} of them in temporary folders ({shown})",
            "keydeck forget --temp (or Stop Watching in the TeXKey menu)",
        )
    return Check("watched decks", "ok", detail)


def check_automation() -> Check:
    if not keynote.is_running():
        return Check(
            "Automation",
            "warn",
            "Keynote is not running, not checked",
            "open Keynote and run keydeck doctor again",
        )
    try:
        n = keynote.document_count()
    except keynote.KeynoteError as e:
        hint = (
            "System Settings > Privacy & Security > Automation, allow your terminal "
            "to control Keynote"
        )
        return Check("Automation", "fail", str(e), hint)
    return Check("Automation", "ok", f"Keynote answered ({n} open document{'' if n == 1 else 's'})")


def run_checks() -> list[Check]:
    """All checks in display order."""
    checks = [check_keynote(), *check_latex(), check_git(), check_template(), check_registry()]
    if sys.platform == "darwin":
        checks.append(check_automation())
    return checks
