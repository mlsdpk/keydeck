"""Local fidelity checks for keydeck's exact-deck round trip.

    fidelity.py semdiff A.keyx B.keyx [--slides 1,3-5] [--max N]
    fidelity.py selfcheck FILE.keyx [--max N]

``semdiff`` wraps ``keydeck.fmt.semdiff``. ``selfcheck`` normalizes FILE directly and
again after opening and saving it through ``KeyxDocument``, and reports any difference,
which would mean the normalizer is not stable under the library's own round trip.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

from creator_studio_doc_format.core import KeyxDocument

from keydeck.fmt import semdiff


def _summary(label: str, doc: list[dict], seconds: float) -> str:
    c = semdiff.summarize(doc)
    return (
        f"{label}: {c['slides']} slides, {c['objects']} objects, "
        f"{c['paragraphs']} paragraphs, {c['runs']} runs ({seconds:.1f} s)"
    )


def cmd_semdiff(args: argparse.Namespace) -> int:
    t = time.perf_counter()
    a = semdiff.normalize(args.a)
    ta = time.perf_counter() - t
    t = time.perf_counter()
    b = semdiff.normalize(args.b)
    tb = time.perf_counter() - t
    print(_summary("A", a, ta))
    print(_summary("B", b, tb))
    diffs = []
    # ``diff`` reports a slide count mismatch itself unless slides are selected.
    if args.slides and len(a) != len(b):
        diffs.append(f"slide count: {len(a)} != {len(b)}")
    diffs += semdiff.diff(
        semdiff.select_slides(a, args.slides),
        semdiff.select_slides(b, args.slides),
        limit=args.max,
    )
    for line in diffs:
        print(line)
    print(f"{len(diffs)} difference(s)" if diffs else "no differences")
    return 1 if diffs else 0


def cmd_selfcheck(args: argparse.Namespace) -> int:
    t = time.perf_counter()
    direct = semdiff.normalize(args.file)
    td = time.perf_counter() - t
    print(_summary("direct", direct, td))
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "resaved.keyx"
        t = time.perf_counter()
        with KeyxDocument.open(args.file) as doc:
            doc.save(out)
        print(f"library open and save: {time.perf_counter() - t:.1f} s")
        t = time.perf_counter()
        resaved = semdiff.normalize(out)
        tr = time.perf_counter() - t
    print(_summary("resaved", resaved, tr))
    diffs = semdiff.diff(direct, resaved, limit=args.max)
    for line in diffs:
        print(line)
    print(f"{len(diffs)} difference(s)" if diffs else "selfcheck passed: no differences")
    return 1 if diffs else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fidelity.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("semdiff", help="diff two .keyx files semantically")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.add_argument("--slides", help="1-based slides to compare, such as 1,3-5")
    p.add_argument("--max", type=int, default=None, help="stop after N differences")
    p.set_defaults(func=cmd_semdiff)
    p = sub.add_parser("selfcheck", help="check normalization is stable under a library save")
    p.add_argument("file", type=Path)
    p.add_argument("--max", type=int, default=50, help="stop after N differences")
    p.set_defaults(func=cmd_selfcheck)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
