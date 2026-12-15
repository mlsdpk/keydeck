"""Preset index: chain resolution, theme roots, style names and overrides.

A reference to a preset is flattened to its root theme style plus overrides. The root
is the nearest preset in the ``parent_identifier`` chain that has a display name or no
parent (anonymous presets that Keynote creates on every edit have neither). Overrides
are the flattened properties (chain merged, property bags merged key by key, inline
properties applied) minus every value equal to the root's.
"""

from __future__ import annotations

import hashlib
import json
import re
import types
import typing
from typing import Any, Union

from creator_studio_doc_format.core import _MODEL_FOR as MODEL_FOR
from creator_studio_doc_format.core import Preset, PresetRegistry

from .values import ENVELOPE, FmtError, error_text, same, strip

# Dict values under these keys merge key by key along a chain instead of replacing.
BAGS = frozenset({"character_properties", "borders", "layout_properties", "paragraph_properties"})
META = ENVELOPE | {"preset_identifier"}
_MISSING = object()

# Object style kinds and the id suffix their theme roots use.
OBJECT_KINDS = ("textbox", "shape", "line", "image", "movie", "table", "equation")
TEXT_KINDS = ("paragraph", "character", "list")


def model_class(d: Any):
    if isinstance(d, dict):
        return MODEL_FOR.get(d.get("type_identifier", ""))
    return None


def default_json(cls, key: str) -> Any:
    """The JSON of a field's library default, or _MISSING when it has none."""
    f = cls.model_fields.get(key) if cls is not None else None
    if f is None:
        return _MISSING
    try:
        d = f.get_default(call_default_factory=True)
    except Exception:  # required field
        return _MISSING
    if d is None:
        return _MISSING
    from creator_studio_doc_format.core import Override

    if isinstance(d, Override):
        if not d.is_value:
            return _MISSING
        d = d.get()
    if hasattr(d, "model_dump"):
        return strip(d.model_dump(mode="json"))
    if hasattr(d, "value") and not isinstance(d, (int, float, str, bool)):
        return d.value
    return d


# A paragraph_properties bag in a child shape preset replaces the parent's whole
# (Keynote rule 3); the other bags merge key by key.
REPLACE_BAGS = frozenset({"paragraph_properties"})


def clearable(key: str) -> bool:
    """Keys where null clears the inherited value (fills, colours, shadows, levels);
    for every other key Keynote treats null as absent (rule 8)."""
    return (
        key in ("fill", "shadow", "levels", "reflection")
        or key.endswith("_fill")
        or key.endswith("color")
    )


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        if v is None and not clearable(k):
            if k == "opacity":
                out[k] = 1.0  # Keynote reads a null opacity as fully opaque
            continue
        if k in BAGS and k not in REPLACE_BAGS and isinstance(v, dict):
            out[k] = _merge(out[k], v) if isinstance(out.get(k), dict) else v
        else:
            out[k] = v
    return out


class StyleIndex:
    """Presets of one document with name lookup from its stylesheet."""

    def __init__(self, presets: list[Preset], stylesheet: dict | None = None):
        self._style_keys: frozenset | None = None
        self.doc_presets = presets  # new presets (kept clears) are appended here
        self.presets: dict[str, Preset] = {p.identifier: p for p in presets}
        self.registry = PresetRegistry(presets)
        self._flat: dict[str, dict] = {}
        # kind -> name -> id, from the stylesheet first, then display names.
        self.by_name: dict[str, dict[str, str]] = {k: {} for k in TEXT_KINDS}
        self.name_of: dict[str, dict[str, str]] = {k: {} for k in TEXT_KINDS}
        ss = stylesheet or {}
        # Table style collections (one per table style slot), as stylesheet JSON.
        self.table_styles: list[dict] = list(ss.get("table_style_collections") or [])
        for kind, key in (
            ("paragraph", "paragraph_styles"),
            ("character", "character_styles"),
            ("list", "list_styles"),
        ):
            for e in ss.get(key) or []:
                pid = (e.get("properties") or {}).get("preset_identifier")
                name = e.get("name")
                if pid and name:
                    self.by_name[kind].setdefault(name, pid)
        for kind in TEXT_KINDS:
            for name, pid in self.by_name[kind].items():
                if self.by_name[kind][name] == pid:
                    self.name_of[kind].setdefault(pid, name)
        pat = {"paragraph": "paragraphstyle", "character": "character-style", "list": "liststyle"}
        counts: dict[tuple[str, str], int] = {}
        for p in presets:
            if not p.display_name:
                continue
            for kind in TEXT_KINDS:
                if pat[kind] in p.identifier.lower() or self._kind_by_props(p) == kind:
                    counts[(kind, p.display_name)] = counts.get((kind, p.display_name), 0) + 1
        for p in presets:
            if not p.display_name:
                continue
            for kind in TEXT_KINDS:
                if (
                    (pat[kind] in p.identifier.lower() or self._kind_by_props(p) == kind)
                    and counts.get((kind, p.display_name)) == 1
                    and p.display_name not in self.by_name[kind]
                ):
                    self.by_name[kind][p.display_name] = p.identifier
                    self.name_of[kind].setdefault(p.identifier, p.display_name)

    @staticmethod
    def _kind_by_props(p: Preset) -> str | None:
        props = p.properties or {}
        tid = props.get("type_identifier", "")
        if tid.endswith(".paragraph-properties"):
            return "paragraph"
        if tid.endswith(".character-properties"):
            return "character"
        if tid.endswith(".list-properties"):
            return "list"
        return None

    @classmethod
    def from_doc(cls, doc) -> StyleIndex:
        pres = doc.presentation
        ss = None
        if pres.stylesheet is not None:
            ss = pres.stylesheet.model_dump(
                mode="json", context={"wire_presets": PresetRegistry(doc.presets)}
            )
        return cls(doc.presets, ss)

    @property
    def context(self) -> dict:
        return {"wire_presets": self.registry}

    # --- chains ---------------------------------------------------------------------

    def is_root(self, pid: str) -> bool:
        p = self.presets.get(pid)
        return p is None or not p.parent_identifier or bool(p.display_name)

    def root(self, pid: str) -> str:
        seen = set()
        while not self.is_root(pid) and pid not in seen:
            seen.add(pid)
            pid = self.presets[pid].parent_identifier
        return pid

    def flat_preset(self, pid: str, seen: frozenset = frozenset()) -> dict:
        """A preset's properties with its chain and nested bags merged."""
        if pid in self._flat:
            return self._flat[pid]
        p = self.presets.get(pid)
        if p is None or pid in seen:
            return {}
        seen = seen | {pid}
        parent = self.flat_preset(p.parent_identifier, seen) if p.parent_identifier else {}
        out = _merge(parent, self._own(p.properties or {}, seen))
        self._flat[pid] = out
        return out

    def _own(self, d: dict, seen: frozenset = frozenset()) -> dict:
        return {
            k: (self.flat(v, seen) if k in BAGS and isinstance(v, dict) else v)
            for k, v in d.items()
            if k not in META
        }

    def flat(self, d: dict, seen: frozenset = frozenset()) -> dict:
        """A dict that may adopt a preset, with that preset and nested bags merged in."""
        pid = d.get("preset_identifier")
        base = self.flat_preset(pid, seen) if pid else {}
        return _merge(base, self._own(d, seen))

    def diff(self, full: dict, base: dict, cls=None) -> dict:
        """Keys of ``full`` that differ from ``base`` (bags compared key by key, a null
        equal to an absent value, a value equal to the library default dropped when
        ``base`` lacks it)."""
        out: dict[str, Any] = {}
        for k, v in full.items():
            if k in META:
                continue
            if cls is not None and k not in cls.model_fields:
                continue
            if k in base:
                b = base[k]
                if k in BAGS and isinstance(v, dict) and isinstance(b, dict):
                    sub = self.diff(v, b, model_class(v) or model_class(b))
                    if sub:
                        out[k] = sub
                    continue
                if same(strip(v), strip(b)):
                    continue
            else:
                if v is None:
                    continue
                d = default_json(cls, k)
                if d is not _MISSING and same(strip(v), d):
                    continue
            out[k] = v
        return out

    def canon(self, v: Any) -> Any:
        """A JSON value with every preset reference rewritten to root + overrides and
        the envelope stripped."""
        if isinstance(v, list):
            return [self.canon(x) for x in v]
        if not isinstance(v, dict):
            return v
        pid = v.get("preset_identifier")
        if not pid:
            return {k: self.canon(x) for k, x in v.items() if k not in ENVELOPE}
        cls = model_class(v)
        root = self.root(pid)
        ov = self.diff(self.flat(v), self.flat_preset(root), cls)
        return {"preset_identifier": root, **{k: self.canon(x) for k, x in ov.items()}}

    # --- clears -------------------------------------------------------------------

    def keep_clears(self, v: Any, cls: Any) -> Any:
        """Canonical JSON (root preset + inline overrides) of model ``cls`` -> the form
        Keynote writes itself: every override lives in an anonymous preset parented to
        the root, paragraph, character and list styles are bare preset references, and
        an object's paragraph properties always carry a preset."""
        if isinstance(v, list):
            return [self.keep_clears(x, cls) for x in v]
        if not isinstance(v, dict):
            return v
        cls = _model(cls)
        if cls is None:
            return v
        if _is_union(cls):
            return {k: self.keep_clears(x, _field_ann(cls, k)) for k, x in v.items()}
        name = cls.__name__
        pid = v.get("preset_identifier")
        v = dict(v)
        style: dict[str, Any] = {}
        if pid and name in OBJECT_STYLE_MODELS:
            keys = self.style_keys()
            style = {k: v.pop(k) for k in list(v) if k in keys}
        kinds = {w[0] for w in getattr(cls, "__wire_fields__", ())}
        out = {
            k: (self.keep_clears(x, _field_ann(cls, k)) if k in kinds else x) for k, x in v.items()
        }
        if pid and name in OBJECT_STYLE_MODELS:
            props = self._object_props(pid, style)
            self._check(cls, props)
            out["preset_identifier"] = self.anon_preset(pid, props) if props else pid
        elif pid and name in TEXT_STYLE_MODELS:
            props = _preset_props({k: x for k, x in out.items() if k not in META})
            self._check(cls, props)
            return {"preset_identifier": self.anon_preset(pid, props) if props else pid}
        return out

    def _check(self, cls: Any, props: dict) -> None:
        """Validates preset properties now, so a bad value is reported where it is
        written (ValueError) rather than when the document is saved."""
        for k, v in props.items():
            f = cls.model_fields.get(k)
            if f is None or v is None:
                continue
            try:
                _adapter(cls, k).validate_python(v, context=self.context)
            except ValueError as e:
                raise ValueError(f"{k}: {error_text(e)}") from None

    def style_keys(self) -> frozenset:
        """Object fields that live in presets (any key a preset of this document sets)."""
        if self._style_keys is None:
            keys = set(BASE_STYLE_KEYS)
            for p in self.presets.values():
                keys |= set(p.properties or {})
            self._style_keys = frozenset(keys - META - NEVER_STYLE)
        return self._style_keys

    def _pp_bag(self, pid: str) -> dict:
        """The nearest paragraph_properties bag along a shape preset chain (it replaces
        the bags above it)."""
        seen = set()
        while pid and pid not in seen:
            seen.add(pid)
            p = self.presets.get(pid)
            if p is None:
                break
            bag = (p.properties or {}).get("paragraph_properties")
            if isinstance(bag, dict):
                return bag
            pid = p.parent_identifier
        return {}

    def _object_props(self, root: str, style: dict) -> dict:
        props: dict[str, Any] = {}
        for k, x in style.items():
            if k == "paragraph_properties" and isinstance(x, dict):
                base = {kk: vv for kk, vv in self._pp_bag(root).items() if kk not in ENVELOPE}
                props[k] = _wrap(_merge_keep_nulls(base, x), "paragraph-properties")
            elif k == "layout_properties" and isinstance(x, dict):
                props[k] = _wrap(x, "layout-properties")
            elif x is None and not clearable(k):
                continue
            else:
                props[k] = x
        return props

    def clear_preset(self, parent: str, props: dict) -> str:
        """An anonymous preset that clears ``props`` under ``parent``; one per pair."""
        return self.anon_preset(parent, props, "clear")

    def anon_preset(self, parent: str, props: dict, tag: str = "style") -> str:
        """An anonymous preset holding ``props`` under ``parent``, reused when equal."""
        key = json.dumps([parent, props], sort_keys=True, default=str)
        pid = f"keydeck-{tag}-{hashlib.sha256(key.encode()).hexdigest()[:16]}"
        if pid not in self.presets:
            p = Preset(pid, dict(props), parent_identifier=parent)
            self.presets[pid] = p
            self.doc_presets.append(p)
            self.registry._by_id[pid] = p
            self.registry._cache.clear()
        return pid

    def root_props(self, root: str) -> dict:
        """Canonical flattened properties of a root (for defaults such as a text box's
        paragraph style)."""
        return {k: self.canon(x) for k, x in self.flat_preset(root).items()}

    # --- names ------------------------------------------------------------------------

    def text_style_name(self, kind: str, pid: str) -> str:
        """Display name of a paragraph, character or list style root, else its id."""
        return self.name_of[kind].get(pid, pid)

    def text_style_id(self, kind: str, name: str) -> str:
        if name in self.by_name[kind]:
            return self.by_name[kind][name]
        if name in self.presets:
            return name
        raise FmtError(
            f"no {kind} style {name!r} in the base theme (has "
            + ", ".join(sorted(self.by_name[kind]))
            + ")"
        )

    def object_roots(self, kind: str) -> list[str]:
        return [
            pid
            for pid, p in self.presets.items()
            if not p.parent_identifier and pid.startswith(f"{kind}-")
        ]

    def default_object_root(self, kind: str) -> str | None:
        for pid in self.object_roots(kind):
            if re.match(rf"^{re.escape(kind)}-0-", pid):
                return pid
        return None

    def object_style_name(self, kind: str, pid: str) -> str:
        """``line-2`` for ``line-2-shapestyle`` when that prefix is unambiguous."""
        m = re.match(r"^([A-Za-z]+-\d+)-", pid)
        if m:
            short = m.group(1)
            if [r for r in self.presets if r.startswith(short + "-") and self.is_root(r)] == [pid]:
                return short
        return pid

    def object_style_id(self, name: str) -> str:
        if name in self.presets:
            return name
        hits = [r for r in self.presets if r.startswith(name + "-") and self.is_root(r)]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise FmtError(f"no object style {name!r} in the base theme")
        raise FmtError(f"object style {name!r} is ambiguous ({', '.join(sorted(hits))})")

    def is_object_style(self, name: str, kind: str) -> bool:
        """True when ``name`` names an object style rather than a paragraph style."""
        if name in self.by_name["paragraph"]:
            return False
        try:
            pid = self.object_style_id(name)
        except FmtError:
            return False
        p = self.presets[pid]
        return not (
            pid in self.name_of["paragraph"]
            or "paragraphstyle" in pid.lower()
            or "paragraph-style" in pid.lower()
            or "liststyle" in pid.lower()
            or "character-style" in pid.lower()
            or self._kind_by_props(p) in TEXT_KINDS
        )


OBJECT_STYLE_MODELS = frozenset({"Textbox", "Shape", "Image", "Movie"})
TEXT_STYLE_MODELS = frozenset({"ParagraphProperties", "CharacterProperties", "ListProperties"})
BASE_STYLE_KEYS = frozenset(
    {
        "fill",
        "stroke",
        "shadow",
        "reflection",
        "opacity",
        "paragraph_properties",
        "layout_properties",
    }
)
NEVER_STYLE = frozenset(
    {"geometry", "text", "identifier", "resource", "description", "title", "caption", "path"}
)
_TYPE_PREFIX = "com.apple.apps.content-language."


_ADAPTERS: dict = {}


def _adapter(cls: Any, key: str):
    from pydantic import TypeAdapter

    a = _ADAPTERS.get((cls, key))
    if a is None:
        a = _ADAPTERS[(cls, key)] = TypeAdapter(cls.model_fields[key].annotation)
    return a


def _wrap(d: dict, typ: str) -> dict:
    """A nested bag written into a preset carries its type, as Keynote writes it."""
    out = {"type_identifier": _TYPE_PREFIX + typ, "version": "1.0", **d}
    if isinstance(out.get("character_properties"), dict):
        out["character_properties"] = _wrap(out["character_properties"], "character-properties")
    return out


def _preset_props(d: dict) -> dict:
    """Overrides as preset properties: scalar nulls dropped (they mean inherit)."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if v is None and not clearable(k):
            continue
        if k == "character_properties" and isinstance(v, dict):
            v = _wrap(_preset_props(v), "character-properties")
        out[k] = v
    return out


def _merge_keep_nulls(a: dict, b: dict) -> dict:
    """``b`` over ``a`` for writing: nested bags merge, clearing nulls stay."""
    out = dict(a)
    for k, v in b.items():
        if v is None and not clearable(k):
            continue
        if k in BAGS and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_keep_nulls(
                {kk: vv for kk, vv in out[k].items() if kk not in ENVELOPE}, v
            )
        else:
            out[k] = v
    return out


def _model(ann: Any) -> Any:
    """The model class inside an annotation (Optional, Override, list unwrapped)."""
    for _ in range(6):
        if isinstance(ann, type):
            return ann if hasattr(ann, "model_fields") else None
        origin = typing.get_origin(ann)
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        if origin in (Union, types.UnionType, list) or (args and origin is not None):
            models = [a for a in args if _model(a) is not None]
            if len(models) != 1:
                return None
            ann = models[0]
            continue
        return None
    return None


def _field_ann(cls: Any, key: str) -> Any:
    f = cls.model_fields.get(key) if cls is not None else None
    return f.annotation if f is not None else None


def _is_union(cls: Any) -> bool:
    from creator_studio_doc_format.core.models import TaggedUnionModel

    return isinstance(cls, type) and issubclass(cls, TaggedUnionModel)
