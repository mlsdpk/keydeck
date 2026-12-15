"""``keydeck serve``: a JSON-lines server on stdin/stdout for the TeXKey app.

Request:  {"seq": n, "cmd": "preview"|"palette"|"selection"|"apply", ...args}
Response: {"seq": n, ...same payload as the one-shot CLI command}

Previews and Keynote requests (selection, apply, palette) run on separate workers, so
a slow apply never blocks previews. A preview that is already superseded by a newer
queued preview is answered with {"seq": n, "ok": false, "superseded": true} without
compiling (the app drops stale seqs anyway). Preview never touches AppleScript. Apply
waits at most 10 s for the deck lock and then answers "deck busy, try again".
"""

from __future__ import annotations

import json
import queue
import threading
from typing import IO

from . import ops
from .deck import KeydeckError, resolve_deck

_EOF = object()


def handle(req: dict) -> dict:
    cmd = req.get("cmd")
    args = {k: v for k, v in req.items() if k not in ("seq", "cmd")}
    try:
        if cmd == "preview":
            return ops.eq_preview(args)
        if cmd == "palette":
            deck = resolve_deck(args["deck"]) if args.get("deck") else None
            return ops.eq_palette(deck)
        if cmd == "selection":
            deck = resolve_deck(args["deck"]) if args.get("deck") else None
            return ops.eq_selection(deck)
        if cmd == "apply":
            return ops.eq_apply(args)
        if cmd == "ping":
            return {"ok": True}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}
    except KeydeckError as e:
        return e.to_json() if hasattr(e, "to_json") else {"ok": False, "error": str(e)}
    except Exception as e:  # the server must keep running
        return {"ok": False, "error": f"internal error: {type(e).__name__}: {e}"}


def serve(inp: IO[str], out: IO[str]) -> None:
    """Two workers: previews (LaTeX only) and Keynote requests (selection, apply,
    palette). A slow apply therefore never delays a preview. Within each worker,
    requests run in arrival order; responses carry their request's seq and may
    interleave between the workers."""
    previews: queue.Queue = queue.Queue()
    others: queue.Queue = queue.Queue()
    write_lock = threading.Lock()

    def send(resp: dict) -> None:
        with write_lock:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()

    def reader():
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("request must be an object")
            except ValueError as e:
                send({"seq": None, "ok": False, "error": f"bad request: {e}"})
                continue
            (previews if req.get("cmd") == "preview" else others).put(req)
        previews.put(_EOF)
        others.put(_EOF)

    def preview_worker():
        pending: list = []
        while True:
            req = pending.pop(0) if pending else previews.get()
            if req is _EOF:
                return
            while True:  # drain, to detect superseded previews
                try:
                    pending.append(previews.get_nowait())
                except queue.Empty:
                    break
            if any(isinstance(r, dict) for r in pending):
                send(
                    {"seq": req.get("seq"), "ok": False, "superseded": True, "error": "superseded"}
                )
                continue
            send({"seq": req.get("seq"), **handle(req)})

    def other_worker():
        while True:
            req = others.get()
            if req is _EOF:
                return
            send({"seq": req.get("seq"), **handle(req)})

    threads = [threading.Thread(target=f, daemon=True) for f in (preview_worker, other_worker)]
    for t in threads:
        t.start()
    reader()
    for t in threads:
        t.join()
