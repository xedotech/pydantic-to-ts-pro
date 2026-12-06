"""AST compiler translating Pydantic v2 JSON Schemas into TypeScript definitions."""

from __future__ import annotations

import copy
import heapq
import inspect
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, TypeAdapter
from pydantic.json_schema import models_json_schema

_NOISE_DESCRIPTIONS = {
    "An enumeration.",
    inspect.getdoc(str),
}

_FORMAT_DOC_ALLOWLIST = {
    "date-time",
    "date",
    "time",
    "duration",
    "uuid",
    "uri",
    "url",
    "email",
    "ipv4",
    "ipv6",
}

_TS_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")

JsonScalar = str | int | float | bool | None


@dataclass(frozen=True)
class PrimitiveType:
    """Built-in TypeScript primitive or unknown type."""

    kind: Literal["string", "number", "boolean", "null", "unknown"]
    fmt: str | None = None


@dataclass(frozen=True)
class LiteralType:
    """TypeScript literal type (e.g. ``"cat"``, ``42``, ``true``)."""

    value: JsonScalar


@dataclass(frozen=True)
class RefType:
    """Reference to another top-level declaration in ``$defs``."""

    name: str


@dataclass(frozen=True)
class ArrayType:
    """Homogeneous array type (``T[]`` or ``readonly T[]``)."""

    item: TsNode
    unique_items: bool = False


@dataclass(frozen=True)
class TupleType:
    """Fixed-length or variadic tuple type (``[A, B]`` or ``[A, ...B[]]``)."""

    items: tuple[TsNode, ...]
    rest: TsNode | None = None


@dataclass(frozen=True)
class RecordType:
    """Dictionary/mapping type (``Record<K, V>``)."""

    value: TsNode
    key: TsNode = field(default_factory=lambda: PrimitiveType("string"))


@dataclass(frozen=True)
class UnionType:
    """Union type, optionally tagged with a Pydantic discriminator field."""

    variants: tuple[TsNode, ...]
    discriminator: str | None = None


@dataclass(frozen=True)
class IntersectionType:
    """Intersection type (``A & B``)."""

    members: tuple[TsNode, ...]


@dataclass(frozen=True)
class ObjectType:
    """Inline object type with known properties and optional index signature."""

    fields: tuple[FieldNode, ...]
    additional_properties: TsNode | bool = False


@dataclass(frozen=True)
class FieldNode:
    """Single property inside an interface or inline object."""

    name: str
    type_node: TsNode
    required: bool
    description: str | None = None
    deprecated: bool = False
    fmt: str | None = None


TsNode = (
    PrimitiveType
    | LiteralType
    | RefType
    | ArrayType
    | TupleType
    | RecordType
    | UnionType
    | IntersectionType
    | ObjectType
)


@dataclass(frozen=True)
class EnumDecl:
    """Top-level union type representing a Python Enum."""

    name: str
    values: tuple[JsonScalar, ...]
    description: str | None = None
    deps: tuple[str, ...] = ()
    is_recursive: bool = False


@dataclass(frozen=True)
class TypeAliasDecl:
    """Top-level ``export type Name = ...;`` declaration."""

    name: str
    type_node: TsNode
    description: str | None = None
    deps: tuple[str, ...] = ()
    is_recursive: bool = False


@dataclass(frozen=True)
class InterfaceDecl:
    """Top-level ``export interface Name { ... }`` or object type declaration."""

    name: str
    fields: tuple[FieldNode, ...]
    additional_properties: TsNode | bool = False
    description: str | None = None
    deps: tuple[str, ...] = ()
    is_recursive: bool = False


Declaration = EnumDecl | TypeAliasDecl | InterfaceDecl


@dataclass(frozen=True)
class SchemaModule:
    """Compiled module IR sorted topologically with SCC cycle metadata."""

    declarations: tuple[Declaration, ...]
    root_names: tuple[str, ...]
    recursive_names: frozenset[str]
    sccs: tuple[tuple[str, ...], ...]


def clean_description(raw: Any) -> str | None:
    """Normalize schema descriptions and drop noisy auto-generated boilerplate."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text in _NOISE_DESCRIPTIONS:
        return None
    return text


def format_prop_key(name: str) -> str:
    """Return an identifier as-is or quoted if not a valid TS property identifier."""
    if _TS_IDENTIFIER_RE.match(name):
        return name
    return json.dumps(name)


def format_jsdoc(
    description: str | None = None,
    *,
    deprecated: bool = False,
    fmt: str | None = None,
    indent: str = "",
) -> list[str]:
    """Render JSDoc lines for a declaration or property."""
    tags: list[str] = []
    if fmt and fmt in _FORMAT_DOC_ALLOWLIST:
        tags.append(f"@format {fmt}")
    if deprecated:
        tags.append("@deprecated")

    cleaned = clean_description(description)
    if not cleaned and not tags:
        return []

    escaped = cleaned.replace("*/", "*\\/") if cleaned else ""
    body_lines: list[str] = escaped.splitlines() if escaped else []
    body_lines.extend(tags)

    if len(body_lines) == 1 and len(body_lines[0]) <= 88:
        return [f"{indent}/** {body_lines[0]} */"]

    lines = [f"{indent}/**"]
    for line in body_lines:
        lines.append(f"{indent} * {line}".rstrip())
    lines.append(f"{indent} */")
    return lines


def _extract_ref_name(ref: str, root_name: str | None = None) -> str:
    if ref == "#":
        if root_name is None:
            raise ValueError("Self-reference '#' encountered without a known root model name")
        return root_name
    for prefix in ("#/$defs/", "#/definitions/"):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref.rsplit("/", 1)[-1]


def _rewrite_root_refs(node: Any, root_name: str) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "$ref" and v == "#":
                out[k] = f"#/$defs/{root_name}"
            else:
                out[k] = _rewrite_root_refs(v, root_name)
        return out
    if isinstance(node, list):
        return [_rewrite_root_refs(item, root_name) for item in node]
    return node


def _merge_validation_hints(ser_node: Any, val_node: Any) -> None:
    """Copy format/constraint hints from validation schema when omitted in serialization."""
    if not isinstance(ser_node, dict) or not isinstance(val_node, dict):
        return

    for key in ("format", "pattern", "minLength", "maxLength"):
        if key in val_node and key not in ser_node:
            ser_node[key] = val_node[key]

    for key in ("$defs", "definitions", "properties"):
        if isinstance(ser_node.get(key), dict) and isinstance(val_node.get(key), dict):
            for sub_k, sub_ser in ser_node[key].items():
                if sub_k in val_node[key]:
                    _merge_validation_hints(sub_ser, val_node[key][sub_k])

    for key in ("items", "additionalProperties"):
        if isinstance(ser_node.get(key), dict) and isinstance(val_node.get(key), dict):
            _merge_validation_hints(ser_node[key], val_node[key])

    for key in ("prefixItems", "anyOf", "oneOf", "allOf"):
        if isinstance(ser_node.get(key), list) and isinstance(val_node.get(key), list):
            for sub_ser, sub_val in zip(ser_node[key], val_node[key], strict=False):
                _merge_validation_hints(sub_ser, sub_val)


def _extract_discriminator_fields(node: Any, root_name: str | None = None) -> dict[str, set[str]]:
    """Collect (def_name -> set of discriminator property names) across schema nodes."""
    found: dict[str, set[str]] = defaultdict(set)

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            disc = obj.get("discriminator")
            if isinstance(disc, dict) and isinstance(disc.get("propertyName"), str):
                prop = disc["propertyName"]
                mapping = disc.get("mapping")
                if isinstance(mapping, dict):
                    for target in mapping.values():
                        if isinstance(target, str):
                            found[_extract_ref_name(target, root_name)].add(prop)
                for key in ("oneOf", "anyOf"):
                    variants = obj.get(key)
                    if isinstance(variants, list):
                        for variant in variants:
                            if isinstance(variant, dict) and "$ref" in variant:
                                found[_extract_ref_name(variant["$ref"], root_name)].add(prop)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(node)
    return found


def _collect_refs(node: TsNode) -> set[str]:
    refs: set[str] = set()
    if isinstance(node, RefType):
        refs.add(node.name)
    elif isinstance(node, ArrayType):
        refs |= _collect_refs(node.item)
    elif isinstance(node, TupleType):
        for item in node.items:
            refs |= _collect_refs(item)
        if node.rest is not None:
            refs |= _collect_refs(node.rest)
    elif isinstance(node, RecordType):
        refs |= _collect_refs(node.key)
        refs |= _collect_refs(node.value)
    elif isinstance(node, UnionType):
        for v in node.variants:
            refs |= _collect_refs(v)
    elif isinstance(node, IntersectionType):
        for m in node.members:
            refs |= _collect_refs(m)
    elif isinstance(node, ObjectType):
        for f in node.fields:
            refs |= _collect_refs(f.type_node)
        if isinstance(node.additional_properties, (PrimitiveType, LiteralType, RefType, ArrayType, TupleType, RecordType, UnionType, IntersectionType, ObjectType)):
            refs |= _collect_refs(node.additional_properties)
    return refs


def _tarjan_sccs(nodes: list[str], edges: dict[str, set[str]]) -> list[list[str]]:
    """Return strongly connected components via Tarjan's algorithm."""
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)

        for w in sorted(edges.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])

        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(sorted(comp))

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)

    return sccs


def _topological_sort_decls(
    raw_decls: dict[str, Declaration],
) -> tuple[tuple[Declaration, ...], frozenset[str], tuple[tuple[str, ...], ...]]:
    """Order declarations deterministically with dependencies preceding dependents."""
    known = set(raw_decls)
    edges: dict[str, set[str]] = {
        name: {d for d in decl.deps if d in known}
        for name, decl in raw_decls.items()
    }
    sccs = _tarjan_sccs(list(known), edges)

    node_to_scc: dict[str, int] = {}
    for idx, comp in enumerate(sccs):
        for name in comp:
            node_to_scc[name] = idx

    recursive_names = {
        name
        for name in known
        if name in edges[name] or len(sccs[node_to_scc[name]]) > 1
    }

    # Build condensation DAG: dependency_scc -> dependent_sccs
    dependents: dict[int, set[int]] = defaultdict(set)
    in_degree: dict[int, int] = {i: 0 for i in range(len(sccs))}
    for src, deps in edges.items():
        src_scc = node_to_scc[src]
        for dep in deps:
            dep_scc = node_to_scc[dep]
            if src_scc != dep_scc and src_scc not in dependents[dep_scc]:
                dependents[dep_scc].add(src_scc)
                in_degree[src_scc] += 1

    # Kahn's topological sort breaking ties alphabetically by SCC's first name.
    heap: list[tuple[str, int]] = [
        (sccs[i][0], i) for i, deg in in_degree.items() if deg == 0
    ]
    heapq.heapify(heap)

    ordered_sccs: list[tuple[str, ...]] = []
    ordered_decls: list[Declaration] = []
    while heap:
        _, scc_idx = heapq.heappop(heap)
        comp = tuple(sccs[scc_idx])
        ordered_sccs.append(comp)
        for name in comp:
            decl = raw_decls[name]
            is_rec = name in recursive_names
            if isinstance(decl, InterfaceDecl):
                ordered_decls.append(
                    InterfaceDecl(
                        name=decl.name,
                        fields=decl.fields,
                        additional_properties=decl.additional_properties,
                        description=decl.description,
                        deps=decl.deps,
                        is_recursive=is_rec,
                    )
                )
            elif isinstance(decl, TypeAliasDecl):
                ordered_decls.append(
                    TypeAliasDecl(
                        name=decl.name,
                        type_node=decl.type_node,
                        description=decl.description,
                        deps=decl.deps,
                        is_recursive=is_rec,
                    )
                )
            else:
                ordered_decls.append(
                    EnumDecl(
                        name=decl.name,
                        values=decl.values,
                        description=decl.description,
                        deps=decl.deps,
                        is_recursive=is_rec,
                    )
                )

        for next_scc in dependents[scc_idx]:
            in_degree[next_scc] -= 1
            if in_degree[next_scc] == 0:
                heapq.heappush(heap, (sccs[next_scc][0], next_scc))

    return tuple(ordered_decls), frozenset(recursive_names), tuple(ordered_sccs)


def _compile_type(schema: dict[str, Any], root_name: str | None = None) -> TsNode:
    """Compile a JSON Schema node into a TsNode AST expression."""
    if not schema:
        return PrimitiveType("unknown")

    if "$ref" in schema:
        return RefType(_extract_ref_name(schema["$ref"], root_name))

    if "const" in schema:
        return LiteralType(schema["const"])

    if "enum" in schema:
        values = schema["enum"]
        if len(values) == 1:
            return LiteralType(values[0])
        return UnionType(tuple(LiteralType(v) for v in values))

    discriminator_prop: str | None = None
    disc = schema.get("discriminator")
    if isinstance(disc, dict) and isinstance(disc.get("propertyName"), str):
        discriminator_prop = disc["propertyName"]

    for union_key in ("oneOf", "anyOf"):
        if union_key in schema and isinstance(schema[union_key], list):
            compiled_variants: list[TsNode] = []
            for item in schema[union_key]:
                node = _compile_type(item, root_name)
                if isinstance(node, UnionType) and node.discriminator is None:
                    compiled_variants.extend(node.variants)
                else:
                    compiled_variants.append(node)
            deduped = _dedupe_nodes(compiled_variants)
            if len(deduped) == 1:
                return deduped[0]
            return UnionType(tuple(deduped), discriminator=discriminator_prop)

    if "allOf" in schema and isinstance(schema["allOf"], list):
        members = [_compile_type(item, root_name) for item in schema["allOf"]]
        if len(members) == 1:
            return members[0]
        return IntersectionType(tuple(members))

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        variants = [_compile_type({**schema, "type": t}, root_name) for t in schema_type]
        deduped = _dedupe_nodes(variants)
        if len(deduped) == 1:
            return deduped[0]
        return UnionType(tuple(deduped))

    if schema_type == "array" or "prefixItems" in schema or "items" in schema:
        if "prefixItems" in schema and isinstance(schema["prefixItems"], list):
            prefix = tuple(_compile_type(item, root_name) for item in schema["prefixItems"])
            rest_schema = schema.get("items")
            rest = _compile_type(rest_schema, root_name) if isinstance(rest_schema, dict) else None
            return TupleType(items=prefix, rest=rest)
        if schema.get("maxItems") == 0:
            return TupleType(items=())
        items_schema = schema.get("items")
        item_node = (
            _compile_type(items_schema, root_name)
            if isinstance(items_schema, dict)
            else PrimitiveType("unknown")
        )
        return ArrayType(item=item_node, unique_items=bool(schema.get("uniqueItems", False)))

    if schema_type == "object" or "properties" in schema or "additionalProperties" in schema:
        if "properties" in schema and isinstance(schema["properties"], dict):
            fields = _compile_fields(schema, root_name=root_name)
            ap = schema.get("additionalProperties", False)
            additional: TsNode | bool
            if isinstance(ap, dict):
                additional = _compile_type(ap, root_name)
            else:
                additional = bool(ap)
            return ObjectType(fields=fields, additional_properties=additional)

        ap = schema.get("additionalProperties", True)
        val_node = _compile_type(ap, root_name) if isinstance(ap, dict) else PrimitiveType("unknown")
        prop_names = schema.get("propertyNames")
        key_node = (
            _compile_type(prop_names, root_name)
            if isinstance(prop_names, dict)
            else PrimitiveType("string")
        )
        return RecordType(value=val_node, key=key_node)

    if schema_type == "string":
        fmt = schema.get("format")
        return PrimitiveType("string", fmt=fmt if isinstance(fmt, str) else None)
    if schema_type == "integer":
        return PrimitiveType("number", fmt="integer")
    if schema_type == "number":
        fmt = schema.get("format")
        return PrimitiveType("number", fmt=fmt if isinstance(fmt, str) else None)
    if schema_type == "boolean":
        return PrimitiveType("boolean")
    if schema_type == "null":
        return PrimitiveType("null")

    return PrimitiveType("unknown")


def _dedupe_nodes(nodes: Sequence[TsNode]) -> list[TsNode]:
    """Deduplicate union variants while preserving order and placing null last."""
    seen: list[TsNode] = []
    null_node: TsNode | None = None
    for node in nodes:
        if isinstance(node, PrimitiveType) and node.kind == "null":
            null_node = node
            continue
        if node not in seen:
            seen.append(node)
    if null_node is not None:
        seen.append(null_node)
    return seen


def _extract_fmt(schema: dict[str, Any], node: TsNode) -> str | None:
    fmt = schema.get("format")
    if isinstance(fmt, str):
        return fmt
    if isinstance(node, PrimitiveType) and node.fmt in _FORMAT_DOC_ALLOWLIST:
        return node.fmt
    if isinstance(node, UnionType):
        for v in node.variants:
            if isinstance(v, PrimitiveType) and v.fmt in _FORMAT_DOC_ALLOWLIST:
                return v.fmt
    return None


def _is_literal_or_const(schema: dict[str, Any]) -> bool:
    return "const" in schema or ("enum" in schema and len(schema["enum"]) == 1)


def _compile_fields(
    schema: dict[str, Any],
    *,
    root_name: str | None = None,
    discriminator_props: set[str] | None = None,
) -> tuple[FieldNode, ...]:
    props = schema.get("properties", {})
    required_set = set(schema.get("required", []))
    disc_props = discriminator_props or set()
    compiled: list[FieldNode] = []

    for prop_name, prop_schema in props.items():
        if not isinstance(prop_schema, dict):
            compiled.append(FieldNode(name=prop_name, type_node=PrimitiveType("unknown"), required=prop_name in required_set))
            continue
        type_node = _compile_type(prop_schema, root_name)
        is_required = prop_name in required_set or (
            prop_name in disc_props and _is_literal_or_const(prop_schema)
        )
        compiled.append(
            FieldNode(
                name=prop_name,
                type_node=type_node,
                required=is_required,
                description=clean_description(prop_schema.get("description")),
                deprecated=bool(prop_schema.get("deprecated", False)),
                fmt=_extract_fmt(prop_schema, type_node),
            )
        )
    return tuple(compiled)


def compile_json_schema(
    schema: dict[str, Any],
    *,
    root_name: str | None = None,
    root_names: Sequence[str] | None = None,
) -> SchemaModule:
    """Compile a JSON Schema document (with optional ``$defs``) into a SchemaModule."""
    defs_raw = schema.get("$defs") or schema.get("definitions") or {}
    defs: dict[str, dict[str, Any]] = copy.deepcopy(defs_raw)

    resolved_root = root_name or schema.get("title")
    has_root_body = any(
        key in schema for key in ("properties", "enum", "anyOf", "oneOf", "allOf", "type")
    )

    if has_root_body:
        rname = str(resolved_root or "Root")
        root_def = copy.deepcopy(
            {k: v for k, v in schema.items() if k not in ("$defs", "definitions", "$schema")}
        )
        root_def = _rewrite_root_refs(root_def, rname)
        defs = {k: _rewrite_root_refs(v, rname) for k, v in defs.items()}
        defs.setdefault(rname, root_def)
        roots = tuple(root_names) if root_names is not None else (rname,)
    else:
        roots = tuple(root_names) if root_names is not None else tuple(sorted(defs))

    disc_map = _extract_discriminator_fields(defs, resolved_root)
    raw_decls: dict[str, Declaration] = {}

    for name, def_schema in defs.items():
        desc = clean_description(def_schema.get("description"))
        if "enum" in def_schema and "properties" not in def_schema:
            raw_decls[name] = EnumDecl(
                name=name,
                values=tuple(def_schema["enum"]),
                description=desc,
            )
        elif "properties" in def_schema:
            fields = _compile_fields(
                def_schema,
                root_name=resolved_root,
                discriminator_props=disc_map.get(name),
            )
            ap = def_schema.get("additionalProperties", False)
            additional: TsNode | bool
            if isinstance(ap, dict):
                additional = _compile_type(ap, resolved_root)
            else:
                additional = bool(ap)
            deps: set[str] = set()
            for fld in fields:
                deps |= _collect_refs(fld.type_node)
            if isinstance(additional, (PrimitiveType, LiteralType, RefType, ArrayType, TupleType, RecordType, UnionType, IntersectionType, ObjectType)):
                deps |= _collect_refs(additional)
            raw_decls[name] = InterfaceDecl(
                name=name,
                fields=fields,
                additional_properties=additional,
                description=desc,
                deps=tuple(sorted(deps)),
            )
        else:
            type_node = _compile_type(def_schema, resolved_root)
            raw_decls[name] = TypeAliasDecl(
                name=name,
                type_node=type_node,
                description=desc,
                deps=tuple(sorted(_collect_refs(type_node))),
            )

    ordered_decls, recursive_names, sccs = _topological_sort_decls(raw_decls)
    return SchemaModule(
        declarations=ordered_decls,
        root_names=roots,
        recursive_names=recursive_names,
        sccs=sccs,
    )


def compile_models(models: Sequence[type[Any]]) -> SchemaModule:
    """Compile one or more Pydantic v2 BaseModels (or Enums/types) into a unified SchemaModule."""
    if not models:
        return SchemaModule(declarations=(), root_names=(), recursive_names=frozenset(), sccs=())

    base_models = [m for m in models if isinstance(m, type) and issubclass(m, BaseModel)]

    if base_models:
        ser_map, ser_schema = models_json_schema([(m, "serialization") for m in base_models])
        _, val_schema = models_json_schema([(m, "validation") for m in base_models])
        _merge_validation_hints(ser_schema, val_schema)
    else:
        ser_map = {}
        ser_schema = {"$defs": {}}

    defs = ser_schema.setdefault("$defs", {})
    root_names: list[str] = []
    for m in models:
        if isinstance(m, type) and issubclass(m, BaseModel):
            ref_info = ser_map.get((m, "serialization"), {})
            if "$ref" in ref_info:
                root_names.append(_extract_ref_name(ref_info["$ref"]))
            else:
                root_names.append(m.__name__)
        else:
            name = getattr(m, "__name__", None) or getattr(m, "__qualname__", str(m))
            adapter_schema = TypeAdapter(m).json_schema(mode="serialization")
            sub_defs = adapter_schema.pop("$defs", {})
            for k, v in sub_defs.items():
                defs.setdefault(k, v)
            defs.setdefault(name, adapter_schema)
            root_names.append(name)

    return compile_json_schema(ser_schema, root_names=root_names)


def format_ts_type(node: TsNode, *, readonly: bool = False, indent_level: int = 0) -> str:
    """Render a TsNode AST expression into TypeScript type syntax."""
    if isinstance(node, PrimitiveType):
        return node.kind
    if isinstance(node, LiteralType):
        if node.value is None:
            return "null"
        return json.dumps(node.value)
    if isinstance(node, RefType):
        return node.name
    if isinstance(node, ArrayType):
        inner = format_ts_type(node.item, readonly=readonly, indent_level=indent_level)
        needs_parens = isinstance(node.item, (UnionType, IntersectionType)) and (
            not isinstance(node.item, UnionType) or len(node.item.variants) > 1
        )
        base = f"({inner})[]" if needs_parens else f"{inner}[]"
        return f"readonly {base}" if readonly else base
    if isinstance(node, TupleType):
        parts = [format_ts_type(item, readonly=readonly, indent_level=indent_level) for item in node.items]
        if node.rest is not None:
            rest_str = format_ts_type(node.rest, readonly=readonly, indent_level=indent_level)
            if isinstance(node.rest, (UnionType, IntersectionType)):
                rest_str = f"({rest_str})"
            parts.append(f"...{rest_str}[]")
        tuple_str = f"[{', '.join(parts)}]"
        return f"readonly {tuple_str}" if readonly else tuple_str
    if isinstance(node, RecordType):
        key_str = format_ts_type(node.key, readonly=readonly, indent_level=indent_level)
        val_str = format_ts_type(node.value, readonly=readonly, indent_level=indent_level)
        rec = f"Record<{key_str}, {val_str}>"
        return f"Readonly<{rec}>" if readonly else rec
    if isinstance(node, UnionType):
        rendered = [
            format_ts_type(v, readonly=readonly, indent_level=indent_level) for v in node.variants
        ]
        return " | ".join(rendered)
    if isinstance(node, IntersectionType):
        rendered = [
            f"({format_ts_type(m, readonly=readonly, indent_level=indent_level)})"
            if isinstance(m, UnionType)
            else format_ts_type(m, readonly=readonly, indent_level=indent_level)
            for m in node.members
        ]
        return " & ".join(rendered)
    if isinstance(node, ObjectType):
        return _format_object_literal(
            node.fields,
            node.additional_properties,
            readonly=readonly,
            indent_level=indent_level,
        )
    raise TypeError(f"Unsupported AST node: {type(node)!r}")


def _format_object_literal(
    fields: tuple[FieldNode, ...],
    additional_properties: TsNode | bool,
    *,
    readonly: bool,
    indent_level: int = 0,
) -> str:
    pad = "  " * (indent_level + 1)
    close_pad = "  " * indent_level
    ro_prefix = "readonly " if readonly else ""
    lines = ["{"]

    for fld in fields:
        lines.extend(
            format_jsdoc(
                fld.description,
                deprecated=fld.deprecated,
                fmt=fld.fmt,
                indent=pad,
            )
        )
        opt = "" if fld.required else "?"
        type_str = format_ts_type(fld.type_node, readonly=readonly, indent_level=indent_level + 1)
        lines.append(f"{pad}{ro_prefix}{format_prop_key(fld.name)}{opt}: {type_str};")

    if additional_properties is True:
        lines.append(f"{pad}{ro_prefix}[key: string]: unknown;")
    elif not isinstance(additional_properties, bool):
        ap_type = format_ts_type(
            additional_properties, readonly=readonly, indent_level=indent_level + 1
        )
        lines.append(f"{pad}{ro_prefix}[key: string]: {ap_type};")

    if len(lines) == 1:
        return "{}"
    lines.append(f"{close_pad}}}")
    return "\n".join(lines)


def emit_declaration_ts(
    decl: Declaration,
    *,
    readonly: bool = False,
    prefer_type: bool = False,
) -> str:
    """Emit a single TypeScript declaration (with JSDoc if present)."""
    lines = format_jsdoc(decl.description)
    if isinstance(decl, EnumDecl):
        union_rhs = " | ".join("null" if v is None else json.dumps(v) for v in decl.values)
        lines.append(f"export type {decl.name} = {union_rhs};")
        return "\n".join(lines)

    if isinstance(decl, TypeAliasDecl):
        rhs = format_ts_type(decl.type_node, readonly=readonly)
        lines.append(f"export type {decl.name} = {rhs};")
        return "\n".join(lines)

    body = _format_object_literal(
        decl.fields,
        decl.additional_properties,
        readonly=readonly,
        indent_level=0,
    )
    if prefer_type:
        lines.append(f"export type {decl.name} = {body};")
    else:
        lines.append(f"export interface {decl.name} {body}")
    return "\n".join(lines)


DEFAULT_BANNER = (
    "/* eslint-disable */\n"
    "/**\n"
    " * Automatically generated by pydantic-to-ts-pro (pure-Python Pydantic v2 codegen).\n"
    " * Do not edit manually — update your Pydantic models and re-run the generator.\n"
    " */"
)


def emit_typescript(
    module: SchemaModule,
    *,
    readonly: bool = False,
    prefer_type: bool = False,
    include_banner: bool = True,
) -> str:
    """Render an entire SchemaModule as a formatted TypeScript file."""
    blocks: list[str] = []
    if include_banner:
        blocks.append(DEFAULT_BANNER)
    for decl in module.declarations:
        blocks.append(emit_declaration_ts(decl, readonly=readonly, prefer_type=prefer_type))
    return "\n\n".join(blocks) + "\n"
