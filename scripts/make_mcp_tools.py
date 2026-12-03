"""Generate ``src/pdfeditor/data/mcp/tools.json``: the MCP tool catalogue (design m1.md 2.5).

Every tool in ``catalogue.ALLOWED`` and ``catalogue.TOOLS`` is written as the ``tools/list`` entry
the server answers, sorted by name, with keys sorted. An action tool's input schema is generated
from its argument dataclass through ``model/typeshape.py``: a ``bytes`` field becomes its
``<name>_path`` string, a fixed field is dropped, and a field's trailing comment becomes its
description. A dotted ``path_fields`` key (D38) reaches a ``bytes`` field in a nested dataclass; the
nested dataclass gets a tool-local copy under ``$defs`` named ``<tool>_<Class>``, so a shared
definition is never altered. A map keyed by a str-valued enum (D37) lists each member as a property.
Nothing is hand-edited; run:

    uv run python scripts/make_mcp_tools.py          # rewrite the file
    uv run python scripts/make_mcp_tools.py --check  # exit 1 when it is out of date
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import inspect
import io
import json
import sys
import tokenize
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from pdfeditor.actions import REGISTRY  # noqa: E402
from pdfeditor.mcp.catalogue import _DOC, ALLOWED, TOOLS, ToolDef  # noqa: E402
from pdfeditor.mcp.core import _describe  # noqa: E402
from pdfeditor.model.typeshape import (  # noqa: E402
    DataclassRef,
    EnumRef,
    ListOf,
    Nullable,
    RecordOf,
    Scalar,
    Shape,
    TypeWalk,
)
from pdfeditor.webapi import dto  # noqa: E402

OUTPUT = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "tools.json"
SCHEMA = "https://json-schema.org/draft/2020-12/schema"
PATH_DESCRIPTION = "Absolute path to a file inside an allowed folder. Folders are set by the host."

_SCALARS: dict[str, dict[str, Any]] = {
    "none": {"type": "null"},
    "bool": {"type": "boolean"},
    "int": {"type": "integer"},
    "float": {"type": "number"},
    "str": {"type": "string"},
    "any": {},
    "json_object": {"type": "object"},
}


def _field_docs(cls: type) -> dict[str, str]:
    """The trailing ``#`` comment of each field, read from the class's source file."""
    text = Path(inspect.getsourcefile(cls) or "").read_text(encoding="utf-8")
    comments = {
        token.start[0]: token.string.lstrip("#").strip()
        for token in tokenize.generate_tokens(io.StringIO(text).readline)
        if token.type == tokenize.COMMENT
    }
    docs: dict[str, str] = {}
    for node in ast.parse(text).body:
        if not (isinstance(node, ast.ClassDef) and node.name == cls.__name__):
            continue
        for stmt in node.body:
            is_field = isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
            if is_field and stmt.lineno in comments:
                docs[stmt.target.id] = comments[stmt.lineno]
    return docs


def _shape_schema(shape: Shape, walk: TypeWalk, defs: dict[str, Any], tool: str) -> dict[str, Any]:
    """The JSON Schema of one shape. Named types go to ``defs`` and are referenced by name."""
    if isinstance(shape, Scalar):
        if shape.kind == "bytes":  # a bytes field must have a path field (m0.md 2.3)
            raise TypeError(f"{tool}: a bytes field needs a path_fields entry")
        return dict(_SCALARS[shape.kind])
    if isinstance(shape, Nullable):
        return {"anyOf": [_shape_schema(shape.item, walk, defs, tool), {"type": "null"}]}
    if isinstance(shape, ListOf):
        return {"type": "array", "items": _shape_schema(shape.item, walk, defs, tool)}
    if isinstance(shape, RecordOf):
        item = _shape_schema(shape.item, walk, defs, tool)
        if shape.key is None:
            return {"type": "object", "additionalProperties": item}
        # D37: one optional property per member, so a model sees the valid keys.
        return {
            "type": "object",
            "properties": {member.value: dict(item) for member in shape.key},
            "additionalProperties": False,
        }
    if isinstance(shape, EnumRef):
        defs[shape.cls.__name__] = {"type": "string", "enum": [m.value for m in shape.cls]}
        return {"$ref": f"#/$defs/{shape.cls.__name__}"}
    if isinstance(shape, DataclassRef):
        name = shape.cls.__name__
        if name not in defs:
            defs[name] = {}  # placeholder first, so a recursive type cannot loop
            defs[name] = _object(shape.cls, walk, defs, tool, paths={}, fixed=())
        return {"$ref": f"#/$defs/{name}"}
    raise TypeError(f"no JSON Schema for {shape!r}")


def _object(
    cls: type,
    walk: TypeWalk,
    defs: dict[str, Any],
    tool: str,
    *,
    paths: Mapping[str, str],
    fixed: Collection[str],
) -> dict[str, Any]:
    """An object schema for a dataclass, without ``$defs`` (the caller adds them).

    ``paths`` maps a bytes field to the argument that replaces it. A dotted key reaches into a
    nested dataclass (D38): its value keeps the same prefix, and the nested object is a copy.
    ``fixed`` names the fields the server sets, which are left out.
    """
    names = {field.name for field in dataclasses.fields(cls)}
    direct: dict[str, str] = {}
    nested: dict[str, dict[str, str]] = {}
    for key, value in paths.items():
        head, dot, rest = key.partition(".")
        if not dot:
            direct[key] = value
            continue
        value_head, value_dot, value_rest = value.partition(".")
        if value_head != head or not value_dot or not rest or not value_rest:
            raise ValueError(f"{tool}: {key!r} must map to {head}.<name>, not {value!r}")
        nested.setdefault(head, {})[rest] = value_rest
    unknown = sorted((set(direct) | set(nested) | set(fixed)) - names)
    if unknown:  # a typo in the catalogue would otherwise drop a field silently
        raise ValueError(f"{tool}: {', '.join(unknown)} not a field of {cls.__name__}")
    # A path argument takes the place of a field of the same name (Watermark.image_path, D38).
    taken = set(direct.values())
    docs = _field_docs(cls)
    properties: dict[str, Any] = {}
    required: list[str] = []
    for field in walk.fields(cls):
        if field.name in fixed:
            continue
        if field.name in direct:  # the file is read through the policy (2.6)
            key = direct[field.name]
            schema: dict[str, Any] = {
                "type": "string",
                "description": docs.get(field.name, PATH_DESCRIPTION),
            }
            properties[key] = schema
            if field.required:
                required.append(key)
            continue
        if field.name in taken:
            continue
        if field.name in nested:
            if not isinstance(field.shape, DataclassRef):
                raise ValueError(f"{tool}: {field.name} is not a dataclass")
            ref = f"{tool}_{field.shape.cls.__name__}"
            if ref not in defs:
                defs[ref] = {}  # placeholder, as in _shape_schema
                defs[ref] = _object(
                    field.shape.cls, walk, defs, tool, paths=nested[field.name], fixed=()
                )
            schema = {"$ref": f"#/$defs/{ref}"}
        else:
            schema = _shape_schema(field.shape, walk, defs, tool)
        if field.name in docs:
            schema = {**schema, "description": docs[field.name]}
        properties[field.name] = schema
        if field.required:
            required.append(field.name)
    result: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        result["required"] = required
    result["additionalProperties"] = False
    return result


def input_schema(tool: ToolDef) -> dict[str, Any]:
    """The input schema of an action tool, generated from its argument dataclass (D5)."""
    assert tool.action is not None
    args = REGISTRY[tool.action].args
    walk = TypeWalk(markers={dto.JsonObject: "json_object"})
    defs: dict[str, Any] = {}
    schema = _object(
        args, walk, defs, tool.name, paths=tool.path_fields, fixed=tuple(tool.fixed_fields)
    )
    # Every action but open_document takes the doc handle (design m1.md 2.3 step 4).
    schema["properties"] = {"doc": _DOC, **schema["properties"]}
    schema["required"] = ["doc", *schema.get("required", [])]
    if defs:
        schema["$defs"] = dict(sorted(defs.items()))
    return schema


def entries() -> list[dict[str, Any]]:
    """Every tool's ``tools/list`` entry, sorted by name (design 2.5)."""
    tools = [
        dataclasses.replace(tool, input_schema=input_schema(tool)) if tool.action else tool
        for tool in (*ALLOWED, *TOOLS)
    ]
    names = [tool.name for tool in tools]
    if len(set(names)) != len(names):
        raise ValueError("duplicate tool names")
    return [_describe(tool) for tool in sorted(tools, key=lambda tool: tool.name)]


def render() -> str:
    document = {"$schema": SCHEMA, "tools": entries()}
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _read_text(path: Path) -> str:
    # Git may check the file out with CRLF on Windows; the comparison ignores line endings.
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def check(output: Path = OUTPUT) -> int:
    fresh = render()
    if not output.exists():
        print(f"{output} is missing; run scripts/make_mcp_tools.py", file=sys.stderr)
        return 1
    if _read_text(output) != fresh:
        print(
            f"{output} is out of date with src/pdfeditor/mcp/catalogue.py; "
            "run `uv run python scripts/make_mcp_tools.py`",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the file is out of date")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="file to write or check")
    args = parser.parse_args(argv)
    if args.check:
        return check(args.output)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(render().encode("utf-8"))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
