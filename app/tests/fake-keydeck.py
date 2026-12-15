#!/usr/bin/env python3
"""Fake `keydeck` CLI for testing TeXKey without Keynote.

Implements `serve` with canned responses and the one-shot commands the app uses
(`list --json`, `forget DIR`, `sync --deck DIR`, `eq palette|selection|preview|apply --json`).
`preview` runs the real pdflatex so the editor shows a real PDF. `__exit` (serve)
and `sleep N` (one-shot) are hooks for TeXKey --selftest.

Environment:
  FAKE_KEYDECK_SELECTION  equation (default) | none | other | error | permission
  FAKE_KEYDECK_BODY       body returned by `selection` (default: a Fourier series)
  FAKE_KEYDECK_APPLY      ok (default) | error | gone
  FAKE_KEYDECK_DECKS      os.pathsep-separated deck dirs for `list --json`
  FAKE_KEYDECK_SYNC_LOG   file that `sync` appends "DIR" lines to
  FAKE_KEYDECK_PDFLATEX   pdflatex to run (default: pdflatex on PATH)
  FAKE_KEYDECK_DIR        scratch dir (default: $TMPDIR/fake-keydeck)

Kept compatible with Python 3.8, the oldest python3 a Mac may ship.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

PALETTE = [
    {"name": "accent", "hex": "#1F6FB2"},
    {"name": "highlight", "hex": "#C0392B"},
    {"name": "muted", "hex": "#7F8C8D"},
]
DEFAULTS = {"size": 40, "color": "", "mode": "display"}
STATE_DIR = os.environ.get("FAKE_KEYDECK_DIR") or os.path.join(tempfile.gettempdir(), "fake-keydeck")
DECK_DIR = os.path.join(STATE_DIR, "deck")
EQ_BODY = (r"f(x) = \tfrac{a_0}{2} + \sum_{n=1}^{\infty} "
           r"\textcolor{highlight}{a_n \cos nx} + b_n \sin nx")
PERMISSION_ERROR = ("keydeck is not allowed to control Keynote. Allow it in System Settings > "
                    "Privacy & Security > Automation.")

_preview_n = [0]


def log(msg):
    sys.stderr.write("fake-keydeck: %s\n" % msg)
    sys.stderr.flush()


def palette(req):
    return {"ok": True, "palette": PALETTE, "defaults": dict(DEFAULTS)}


def selection(req):
    mode = os.environ.get("FAKE_KEYDECK_SELECTION", "equation")
    if mode == "error":
        return {"ok": False, "keynote_running": False, "error": "Keynote is not running."}
    if mode == "permission":
        return {"ok": False, "error": PERMISSION_ERROR}
    os.makedirs(DECK_DIR, exist_ok=True)
    base = {"ok": True, "keynote_running": True, "document": os.path.join(DECK_DIR, "deck.key"),
            "deck": DECK_DIR, "slide": 3}
    if mode == "other":
        base.update({"kind": "other", "id": None})
        return base
    if mode == "none":
        base.update({"kind": "none", "id": None, "body": "", "duplicates": 0,
                     "target": {"new": True, "doc_id": "FAKE-DOC", "document": base["document"]}})
        base.update(DEFAULTS)
        return base
    base.update({"kind": "equation", "id": "eq-main",
                 "body": os.environ.get("FAKE_KEYDECK_BODY", EQ_BODY), "size": 40,
                 "color": "accent", "mode": "display", "duplicates": 1, "stale": False,
                 "previous": {"body": "x^2", "size": 40, "color": "", "mode": "display",
                              "sha": "0a0b0c0d"},
                 "message": None,
                 "target": {"doc_id": "FAKE-DOC", "document": base["document"], "slide": 3,
                            "index": 1, "file": "eq-main.1a2b3c4d.texkey.pdf",
                            "tag": "texkey:eq-main sha=1a2b3c4d", "id": "eq-main",
                            "sha": "1a2b3c4d", "x": 200, "y": 400}})
    return base


def _color_tex(color):
    if not color:
        return "", ""
    if color.startswith("#"):
        return "\\definecolor{kdcolor}{HTML}{%s}\n" % color[1:].upper(), "\\color{kdcolor}\n"
    return "", "\\color{%s}\n" % color


def preview(req):
    body = req.get("body") or ""
    size = float(req.get("size") or 40)
    mode = req.get("mode") or "display"
    define, apply_color = _color_tex(req.get("color") or "")
    pal = "".join("\\definecolor{%s}{HTML}{%s}\n" % (p["name"], p["hex"][1:]) for p in PALETTE)
    if mode == "display":
        wrapped = "$\\displaystyle " + body + "$"
    elif mode == "inline":
        wrapped = "$" + body + "$"
    else:
        wrapped = body
    head = ("\\pdfobjcompresslevel=0\n"
            "\\documentclass[10pt,preview,border=0pt]{standalone}\n"
            "\\usepackage{amsmath,amssymb}\n\\usepackage{xcolor}\n" + pal + define +
            "\\begin{document}\n" + apply_color)
    offset = head.count("\n")
    src = head + wrapped + "\n\\end{document}\n"
    build = tempfile.mkdtemp(prefix="build-", dir=_ensure(os.path.join(STATE_DIR, "build")))
    try:
        with open(os.path.join(build, "eq.tex"), "w") as f:
            f.write(src)
        try:
            subprocess.run([os.environ.get("FAKE_KEYDECK_PDFLATEX", "pdflatex"), "-interaction=nonstopmode", "-halt-on-error", "eq.tex"],
                           cwd=build, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "error": "pdflatex failed: %s" % e, "line": None, "log": ""}
        logtext = ""
        if os.path.exists(os.path.join(build, "eq.log")):
            with open(os.path.join(build, "eq.log"), errors="replace") as f:
                logtext = f.read()
        pdf = os.path.join(build, "eq.pdf")
        if not os.path.exists(pdf):
            err = next((l[2:].strip() for l in logtext.splitlines() if l.startswith("! ")),
                       "LaTeX error")
            m = re.search(r"^l\.(\d+)", logtext, re.M)
            line = int(m.group(1)) - offset if m else None
            tail = "\n".join(logtext.splitlines()[-20:])
            return {"ok": False, "error": err, "line": line, "log": tail}
        with open(pdf, "rb") as f:
            data = f.read()
        m = re.search(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", data)
        w, h = (float(m.group(3)) - float(m.group(1)), float(m.group(4)) - float(m.group(2))) if m else (0.0, 0.0)
        outdir = _ensure(os.path.join(STATE_DIR, "preview"))
        _preview_n[0] += 1
        out = os.path.join(outdir, "preview-%d-%d.pdf" % (os.getpid(), _preview_n[0]))
        shutil.copyfile(pdf, out)
        old = os.path.join(outdir, "preview-%d-%d.pdf" % (os.getpid(), _preview_n[0] - 5))
        if os.path.exists(old):
            os.remove(old)
        scale = size / 10.0
        return {"ok": True, "pdf": out, "width": round(w * scale, 2), "height": round(h * scale, 2)}
    finally:
        shutil.rmtree(build, ignore_errors=True)


def apply(req):
    time.sleep(0.3)
    if os.environ.get("FAKE_KEYDECK_APPLY", "ok") == "error":
        return {"ok": False, "error": "The equation changed in Keynote", "detail": {"code": 1011}}
    if os.environ.get("FAKE_KEYDECK_APPLY") == "gone":
        return {"ok": False, "gone": True, "error": "eq-main is no longer in the document",
                "detail": {"id": "eq-main", "slide": 3}}
    target = req.get("target")
    if target != "new" and not isinstance(target, dict) and target != "selection":
        return {"ok": False, "error": "bad target: %r" % (target,)}
    for key in ("body", "size", "color", "mode"):
        if key not in req:
            return {"ok": False, "error": "missing %s" % key}
    return {"ok": True, "id": req.get("id") or "eq-001", "slide": 3, "replaced": target != "new"}


HANDLERS = {"palette": palette, "selection": selection, "preview": preview, "apply": apply}


def _ensure(d):
    os.makedirs(d, exist_ok=True)
    return d


def serve():
    log("serve started (pid %d)" % os.getpid())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError as e:
            sys.stdout.write(json.dumps({"ok": False, "error": "bad json: %s" % e}) + "\n")
            sys.stdout.flush()
            continue
        seq = req.get("seq")
        cmd = req.get("cmd")
        log("request seq=%s cmd=%s" % (seq, cmd))
        if cmd == "__exit":  # test hook: simulate a crash
            sys.exit(3)
        handler = HANDLERS.get(cmd)
        try:
            resp = handler(req) if handler else {"ok": False, "error": "unknown command %r" % cmd}
        except Exception as e:  # keep serving
            resp = {"ok": False, "error": "internal error: %s" % e}
        resp = dict(resp)
        resp["seq"] = seq
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


def main(argv):
    if not argv:
        log("usage: keydeck serve | list --json | sync --deck DIR | eq CMD --json")
        return 1
    if argv[0] == "serve":
        serve()
        return 0
    if argv[0] == "sleep":  # test hook for one-shot timeouts
        time.sleep(float(argv[1]))
        return 0
    if argv[0] == "forget":
        with open(os.path.join(_ensure(STATE_DIR), "forgotten"), "a") as f:
            for d in argv[1:]:
                if not d.startswith("--"):
                    f.write(d + "\n")
        print("no longer watching %s" % " ".join(argv[1:]))
        return 0
    if argv[0] == "list":
        env = os.environ.get("FAKE_KEYDECK_DECKS")
        decks = [d for d in env.split(os.pathsep) if d] if env is not None else [_ensure(DECK_DIR)]
        try:
            with open(os.path.join(STATE_DIR, "forgotten")) as f:
                gone = set(f.read().split("\n"))
        except OSError:
            gone = set()
        decks = [d for d in decks if d not in gone]
        if "--json" in argv:
            print(json.dumps({"ok": True, "decks": [
                {"path": d, "title": os.path.basename(d.rstrip("/"))} for d in decks]}))
        else:
            print("\n".join(decks))
        return 0
    if argv[0] == "sync":
        deck = argv[argv.index("--deck") + 1] if "--deck" in argv else os.getcwd()
        logf = os.environ.get("FAKE_KEYDECK_SYNC_LOG")
        if logf:
            with open(logf, "a") as f:
                f.write(deck + "\n")
        print("synced %s (fake)" % deck)
        return 0
    if argv[0] == "eq" and len(argv) > 1 and argv[1] in HANDLERS:
        req = {}
        if argv[1] in ("preview", "apply"):
            req = json.loads(sys.stdin.read() or "{}")
        resp = HANDLERS[argv[1]](req)
        print(json.dumps(resp))
        return 0 if resp.get("ok") else 1
    log("unknown command: %s" % " ".join(argv))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
