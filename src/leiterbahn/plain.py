"""Dataclasses as JSON and back, by their type hints alone.

One description serves three ends: writing (what has its usual value is left out), reading (every
mistake is found at once and named with its place) and the JSON schema for those who write the file
without this library.
"""
import dataclasses
import difflib
import math
import types
from typing import Literal, Union, get_args, get_origin, get_type_hints


def say(text, default=dataclasses.MISSING, make=dataclasses.MISSING):
    """A field with a word on what it is, for the schema."""
    return dataclasses.field(default=default, default_factory=make, metadata={"text": text})


def usual(f):
    """The value a field has where nothing is said; MISSING if something has to be."""
    return f.default if f.default_factory is dataclasses.MISSING else f.default_factory()


def plain(v):
    """Dicts, lists, strings and numbers only."""
    if dataclasses.is_dataclass(v):
        return {f.name: plain(getattr(v, f.name)) for f in dataclasses.fields(v)
                if getattr(v, f.name) != usual(f)}                     # (also () where that is not the usual value)
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [plain(x) for x in v]
    return round(v, 9) + 0.0 if isinstance(v, float) else v


def like(word, words):
    """", did you mean ...?" where a known word is near, for the end of a message."""
    words = [str(w) for w in words]
    near = difflib.get_close_matches(str(word), words, 3, 0.6)
    return ", did you mean %s?" % " or ".join(near) if near else ""


def _fits(hint, v):
    """Is v of this kind, at first sight?"""
    kind = get_origin(hint) or hint
    if hint is type(None):
        return v is None
    if kind is Literal:
        return v in get_args(hint)
    if hint is float:
        return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    if hint is int:
        return isinstance(v, int) and not isinstance(v, bool)
    if dataclasses.is_dataclass(kind) or kind is dict:
        return isinstance(v, dict)
    if kind in (list, tuple):
        return isinstance(v, list | tuple)
    return isinstance(v, hint)


def _name(hint):
    kind = get_origin(hint) or hint
    if kind in (Union, types.UnionType):
        return " or ".join(_name(h) for h in get_args(hint))
    if kind is Literal:
        return " or ".join('"%s"' % w for w in get_args(hint))
    if dataclasses.is_dataclass(kind) or kind is dict:
        return "an object"
    return {float: "a number", int: "a whole number", str: "a text", bool: "true or false", list: "a list",
            tuple: "a list", type(None): "null"}[kind]


def build(hint, v, wrong, where=""):
    """The value v from a JSON file as the type `hint` says. Mistakes go to the list `wrong`; where there are any,
    what is returned is of no use."""
    kind, args = get_origin(hint) or hint, get_args(hint)
    if kind in (Union, types.UnionType):
        hint = next((h for h in args if _fits(h, v)), None)
        if hint is None:
            wrong.append("%s: %s is expected, not %r" % (where, " or ".join(_name(h) for h in args), v))
            return None
        return build(hint, v, wrong, where)
    if not _fits(hint, v):
        wrong.append("%s: %s is expected, not %r%s" % (
            where or "the file", _name(hint), v, like(v, args) if kind is Literal and isinstance(v, str) else ""))
        return None
    inner = where + "." if where else ""
    if dataclasses.is_dataclass(kind):
        hints, known = get_type_hints(kind), {f.name: f for f in dataclasses.fields(kind)}
        for k in v:
            if k not in known:
                near = like(k, known) or "; there are " + ", ".join(known)
                wrong.append("%s%s: there is no such key%s" % (inner, k, near))
        for k, f in known.items():
            if k not in v and usual(f) is dataclasses.MISSING:
                wrong.append("%s%s is missing: %s" % (inner, k, f.metadata.get("text", "")))
        made = {k: build(hints[k], x, wrong, inner + k) for k, x in v.items() if k in known}
        return None if wrong else kind(**made)
    if kind is dict:
        return {k: build(args[1], x, wrong, inner + k) for k, x in v.items()}
    if kind is tuple and args and args[-1] is not Ellipsis:
        if len(v) != len(args):
            wrong.append("%s: %d values are expected, not %d" % (where, len(args), len(v)))
            return None
        return tuple(build(h, x, wrong, "%s[%d]" % (where, i)) for i, (h, x) in enumerate(zip(args, v, strict=True)))
    if kind in (list, tuple):
        return kind(build(args[0], x, wrong, "%s[%d]" % (where, i)) for i, x in enumerate(v)) if args else kind(v)
    return float(v) if hint is float else v


def schema(kind, title=""):
    """The JSON schema of a dataclass."""
    defs = {}

    def of(hint):
        base, args = get_origin(hint) or hint, get_args(hint)
        if base in (Union, types.UnionType):
            return {"anyOf": [of(h) for h in args]}
        if base is Literal:
            return {"enum": list(args)}
        if dataclasses.is_dataclass(base):
            if base.__name__ not in defs:
                defs[base.__name__] = {}
                defs[base.__name__] = whole(base)
            return {"$ref": "#/$defs/" + base.__name__}
        if base is dict:
            return {"type": "object", "additionalProperties": of(args[1])}
        if base is tuple and args[-1] is not Ellipsis:
            return {"type": "array", "prefixItems": [of(h) for h in args], "minItems": len(args), "maxItems": len(args)}
        if base in (list, tuple):
            return {"type": "array", "items": of(args[0])}
        return {"type": {float: "number", int: "integer", str: "string", bool: "boolean", type(None): "null"}[base]}

    def whole(k):
        hints, props, must = get_type_hints(k), {}, []
        for f in dataclasses.fields(k):
            text = {"description": f.metadata["text"]} if "text" in f.metadata else {}
            props[f.name] = {**text, **of(hints[f.name])}
            value = usual(f)
            if value is dataclasses.MISSING:
                must.append(f.name)
            elif not dataclasses.is_dataclass(value) and value not in (None, "", [], {}, ()):
                props[f.name]["default"] = plain(value)
        out = {"type": "object", "description": " ".join((k.__doc__ or "").split()), "properties": props,
               "additionalProperties": False}
        return {**out, "required": must} if must else out

    root = whole(kind)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": title or kind.__name__, **root,
            "$defs": defs}
