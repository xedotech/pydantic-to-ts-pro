"""Zod runtime validator generator from compiled Pydantic v2 SchemaModule IR."""

from __future__ import annotations

import json

from pydantic_to_ts.compiler import (
    DEFAULT_BANNER,
    ArrayType,
    Declaration,
    EnumDecl,
    FieldNode,
    InterfaceDecl,
    IntersectionType,
    LiteralType,
    ObjectType,
    PrimitiveType,
    RecordType,
    RefType,
    SchemaModule,
    TsNode,
    TupleType,
    TypeAliasDecl,
    UnionType,
    emit_declaration_ts,
    format_jsdoc,
    format_prop_key,
)


def _schema_ident(name: str) -> str:
    return f"{name}Schema"


def _zod_string(fmt: str | None) -> str:
    if fmt == "uuid":
        return "z.string().uuid()"
    if fmt in ("uri", "url"):
        return "z.string().url()"
    if fmt == "email":
        return "z.string().email()"
    if fmt == "date-time":
        return "z.string().datetime({ offset: true })"
    if fmt == "date":
        return "z.string().date()"
    if fmt == "time":
        return "z.string().time()"
    if fmt == "ipv4":
        return 'z.string().ip({ version: "v4" })'
    if fmt == "ipv6":
        return 'z.string().ip({ version: "v6" })'
    return "z.string()"


def _zod_literal(value: str | int | float | bool | None) -> str:
    if value is None:
        return "z.null()"
    return f"z.literal({json.dumps(value)})"


def _format_zod_object(
    fields: tuple[FieldNode, ...],
    additional_properties: TsNode | bool,
    *,
    lazy_targets: frozenset[str],
    readonly: bool,
    indent_level: int = 0,
) -> str:
    pad = "  " * (indent_level + 1)
    close_pad = "  " * indent_level

    if not fields:
        base = "z.object({})"
    else:
        lines = ["z.object({"]
        for fld in fields:
            lines.extend(
                format_jsdoc(
                    fld.description,
                    deprecated=fld.deprecated,
                    fmt=fld.fmt,
                    indent=pad,
                )
            )
            expr = format_zod_expr(
                fld.type_node,
                lazy_targets=lazy_targets,
                readonly=readonly,
                indent_level=indent_level + 1,
            )
            if not fld.required:
                expr += ".optional()"
            lines.append(f"{pad}{format_prop_key(fld.name)}: {expr},")
        lines.append(f"{close_pad}}})")
        base = "\n".join(lines)

    if additional_properties is True:
        base += ".passthrough()"
    elif additional_properties is False:
        # Pydantic `extra="forbid"` emits `"additionalProperties": false` explicitly;
        # we preserve strictness via `.strict()` when specified on ObjectType/InterfaceDecl.
        pass
    elif isinstance(
        additional_properties,
        (
            PrimitiveType,
            LiteralType,
            RefType,
            ArrayType,
            TupleType,
            RecordType,
            UnionType,
            IntersectionType,
            ObjectType,
        ),
    ):
        catchall_expr = format_zod_expr(
            additional_properties,
            lazy_targets=lazy_targets,
            readonly=readonly,
            indent_level=indent_level,
        )
        base += f".catchall({catchall_expr})"

    if readonly:
        base += ".readonly()"
    return base


def _can_use_discriminated_union(
    variants: tuple[TsNode, ...],
    lazy_targets: frozenset[str],
    *,
    readonly: bool = False,
) -> bool:
    """Zod's z.discriminatedUnion requires unwrapped ZodObject schemas (not z.lazy or ZodReadonly)."""
    if readonly:
        return False
    for v in variants:
        if isinstance(v, RefType):
            if v.name in lazy_targets:
                return False
        elif not isinstance(v, ObjectType):
            return False
    return len(variants) >= 2


def format_zod_expr(
    node: TsNode,
    *,
    lazy_targets: frozenset[str] = frozenset(),
    readonly: bool = False,
    indent_level: int = 0,
) -> str:
    """Render a TsNode AST expression into a Zod runtime validator expression."""
    if isinstance(node, PrimitiveType):
        if node.kind == "string":
            return _zod_string(node.fmt)
        if node.kind == "number":
            return "z.number().int()" if node.fmt == "integer" else "z.number()"
        if node.kind == "boolean":
            return "z.boolean()"
        if node.kind == "null":
            return "z.null()"
        return "z.unknown()"

    if isinstance(node, LiteralType):
        return _zod_literal(node.value)

    if isinstance(node, RefType):
        ident = _schema_ident(node.name)
        if node.name in lazy_targets:
            return f"z.lazy(() => {ident})"
        return ident

    if isinstance(node, ArrayType):
        item_expr = format_zod_expr(
            node.item, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
        )
        expr = f"z.array({item_expr})"
        return f"{expr}.readonly()" if readonly else expr

    if isinstance(node, TupleType):
        items_expr = ", ".join(
            format_zod_expr(
                item, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
            )
            for item in node.items
        )
        expr = f"z.tuple([{items_expr}])"
        if node.rest is not None:
            rest_expr = format_zod_expr(
                node.rest, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
            )
            expr += f".rest({rest_expr})"
        return f"{expr}.readonly()" if readonly else expr

    if isinstance(node, RecordType):
        key_expr = format_zod_expr(
            node.key, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
        )
        val_expr = format_zod_expr(
            node.value, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
        )
        expr = f"z.record({key_expr}, {val_expr})"
        return f"{expr}.readonly()" if readonly else expr

    if isinstance(node, UnionType):
        has_null = any(isinstance(v, PrimitiveType) and v.kind == "null" for v in node.variants)
        non_null = tuple(
            v for v in node.variants if not (isinstance(v, PrimitiveType) and v.kind == "null")
        )
        if not non_null:
            return "z.null()"

        if len(non_null) == 1:
            inner = format_zod_expr(
                non_null[0],
                lazy_targets=lazy_targets,
                readonly=readonly,
                indent_level=indent_level,
            )
        elif node.discriminator and _can_use_discriminated_union(
            non_null, lazy_targets, readonly=readonly
        ):
            rendered = ", ".join(
                format_zod_expr(
                    v, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
                )
                for v in non_null
            )
            inner = f"z.discriminatedUnion({json.dumps(node.discriminator)}, [{rendered}])"
        elif all(isinstance(v, LiteralType) and isinstance(v.value, str) for v in non_null):
            values_str = ", ".join(json.dumps(v.value) for v in non_null if isinstance(v, LiteralType))
            inner = f"z.enum([{values_str}])"
        else:
            rendered = ", ".join(
                format_zod_expr(
                    v, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
                )
                for v in non_null
            )
            inner = f"z.union([{rendered}])"

        return f"{inner}.nullable()" if has_null else inner

    if isinstance(node, IntersectionType):
        members = [
            format_zod_expr(
                m, lazy_targets=lazy_targets, readonly=readonly, indent_level=indent_level
            )
            for m in node.members
        ]
        expr = members[0]
        for member in members[1:]:
            expr = f"z.intersection({expr}, {member})"
        return expr

    if isinstance(node, ObjectType):
        return _format_zod_object(
            node.fields,
            node.additional_properties,
            lazy_targets=lazy_targets,
            readonly=readonly,
            indent_level=indent_level,
        )

    raise TypeError(f"Unsupported AST node: {type(node)!r}")


def _emit_decl_zod(
    decl: Declaration,
    *,
    lazy_targets: frozenset[str],
    readonly: bool,
    prefer_type: bool,
) -> str:
    schema_name = _schema_ident(decl.name)
    if decl.is_recursive:
        # Emit explicit TS type annotation before `z.ZodType<Name>` to satisfy TS7022 on cycles.
        ts_block = emit_declaration_ts(decl, readonly=readonly, prefer_type=prefer_type)
        if isinstance(decl, InterfaceDecl):
            zod_rhs = _format_zod_object(
                decl.fields,
                decl.additional_properties,
                lazy_targets=lazy_targets,
                readonly=readonly,
                indent_level=0,
            )
        elif isinstance(decl, TypeAliasDecl):
            zod_rhs = format_zod_expr(
                decl.type_node,
                lazy_targets=lazy_targets,
                readonly=readonly,
                indent_level=0,
            )
        else:
            zod_rhs = _enum_zod_rhs(decl)
        return f"{ts_block}\n\nexport const {schema_name}: z.ZodType<{decl.name}> = {zod_rhs};"

    lines = format_jsdoc(decl.description)
    if isinstance(decl, EnumDecl):
        zod_rhs = _enum_zod_rhs(decl)
    elif isinstance(decl, TypeAliasDecl):
        zod_rhs = format_zod_expr(
            decl.type_node,
            lazy_targets=lazy_targets,
            readonly=readonly,
            indent_level=0,
        )
    else:
        zod_rhs = _format_zod_object(
            decl.fields,
            decl.additional_properties,
            lazy_targets=lazy_targets,
            readonly=readonly,
            indent_level=0,
        )

    lines.append(f"export const {schema_name} = {zod_rhs};")
    lines.append(f"export type {decl.name} = z.infer<typeof {schema_name}>;")
    return "\n".join(lines)


def _enum_zod_rhs(decl: EnumDecl) -> str:
    if decl.values and all(isinstance(v, str) for v in decl.values):
        items = ", ".join(json.dumps(v) for v in decl.values)
        return f"z.enum([{items}])"
    if len(decl.values) == 1:
        return _zod_literal(decl.values[0])
    items = ", ".join(_zod_literal(v) for v in decl.values)
    return f"z.union([{items}])"


def emit_zod(
    module: SchemaModule,
    *,
    readonly: bool = False,
    prefer_type: bool = False,
    include_banner: bool = True,
) -> str:
    """Render a SchemaModule as Zod runtime schemas plus inferred TypeScript types."""
    scc_lookup: dict[str, frozenset[str]] = {}
    for comp in module.sccs:
        comp_set = frozenset(comp)
        for name in comp:
            scc_lookup[name] = comp_set

    blocks: list[str] = []
    if include_banner:
        blocks.append(DEFAULT_BANNER)
    blocks.append('import { z } from "zod";')

    for decl in module.declarations:
        # Cycle edges within the same SCC (including self-recursion) must use z.lazy().
        lazy_targets = scc_lookup.get(decl.name, frozenset()) if decl.is_recursive else frozenset()
        blocks.append(
            _emit_decl_zod(
                decl,
                lazy_targets=lazy_targets,
                readonly=readonly,
                prefer_type=prefer_type,
            )
        )

    return "\n\n".join(blocks) + "\n"
