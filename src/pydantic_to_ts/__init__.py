"""Pure-Python Pydantic v2 to TypeScript, JSDoc, and Zod schema generator."""

from __future__ import annotations

from pydantic_to_ts.compiler import (
    Declaration,
    EnumDecl,
    FieldNode,
    InterfaceDecl,
    SchemaModule,
    TypeAliasDecl,
    compile_json_schema,
    compile_models,
    emit_typescript,
)
from pydantic_to_ts.loader import (
    check_drift,
    generate_code,
    generate_from_spec,
    load_models,
)
from pydantic_to_ts.zod_gen import emit_zod

__version__ = "3.0.0"

__all__ = [
    "Declaration",
    "EnumDecl",
    "FieldNode",
    "InterfaceDecl",
    "SchemaModule",
    "TypeAliasDecl",
    "__version__",
    "check_drift",
    "compile_json_schema",
    "compile_models",
    "emit_typescript",
    "emit_zod",
    "generate_code",
    "generate_from_spec",
    "load_models",
]
