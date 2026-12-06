"""Module/file loader, deterministic model discovery, and CI drift detection."""

from __future__ import annotations

import difflib
import importlib
import inspect
import os
import pkgutil
import sys
from collections.abc import Iterable, Sequence
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from pydantic_to_ts.compiler import compile_models, emit_typescript
from pydantic_to_ts.zod_gen import emit_zod


def parse_module_spec(spec: str) -> tuple[str, list[str] | None]:
    """Parse ``pkg.mod``, ``pkg.mod:ModelA,ModelB``, or ``path/to/file.py[:ModelA]``."""
    raw = spec.strip()
    if not raw:
        raise ValueError("Module specification must not be empty.")

    if os.path.exists(raw):
        return raw, None

    if ":" in raw:
        head, tail = raw.rsplit(":", 1)
        # Guard against Windows drive letters like "C:\path\models.py" where tail has slashes.
        if len(head) > 1 and "/" not in tail and "\\" not in tail:
            selected = [name.strip() for name in tail.split(",") if name.strip()]
            if not selected:
                raise ValueError(f"Empty model selector after ':' in '{spec}'.")
            return head, selected

    return raw, None


def is_concrete_v2_model(obj: Any) -> bool:
    """Return True if ``obj`` is a concrete Pydantic v2 BaseModel subclass."""
    if not inspect.isclass(obj) or obj is BaseModel:
        return False
    if not issubclass(obj, BaseModel):
        return False
    generic_meta = getattr(obj, "__pydantic_generic_metadata__", {})
    return not generic_meta.get("parameters")


def import_target(target: str) -> ModuleType:
    """Import a Python file path or dotted module path cleanly."""
    path = Path(target)
    if path.exists():
        resolved = path.resolve()
        parent_str = str(resolved.parent)
        added_sys_path = False
        if parent_str not in sys.path:
            sys.path.insert(0, parent_str)
            added_sys_path = True

        mod_name = f"_pydantic_to_ts_{uuid4().hex}"
        search_locs = [parent_str] if resolved.name == "__init__.py" else None
        spec = spec_from_file_location(mod_name, str(resolved), submodule_search_locations=search_locs)
        if spec is None or spec.loader is None:
            if added_sys_path:
                sys.path.remove(parent_str)
            raise ImportError(f"Could not create module spec for file: {target}")

        module = module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(mod_name, None)
            if added_sys_path and parent_str in sys.path:
                sys.path.remove(parent_str)
            raise
        return module

    cwd_str = str(Path.cwd())
    if cwd_str not in sys.path:
        sys.path.insert(0, cwd_str)
    return importlib.import_module(target)


def _discover_submodules(module: ModuleType, visited: set[str]) -> list[ModuleType]:
    found: list[ModuleType] = [module]
    mod_name = module.__name__
    visited.add(mod_name)

    if hasattr(module, "__path__"):
        for mod_info in pkgutil.iter_modules(module.__path__, prefix=f"{mod_name}."):
            if mod_info.name not in visited:
                try:
                    sub = importlib.import_module(mod_info.name)
                except Exception:
                    continue
                found.extend(_discover_submodules(sub, visited))

    for _, attr in inspect.getmembers(module, inspect.ismodule):
        sub_name = getattr(attr, "__name__", "")
        if sub_name.startswith(f"{mod_name}.") and sub_name not in visited:
            found.extend(_discover_submodules(attr, visited))

    return found


def load_models(
    spec: str,
    *,
    exclude: Iterable[str] = (),
) -> list[type[BaseModel]]:
    """Load Pydantic v2 BaseModel classes from ``spec`` in deterministic order."""
    target, selected = parse_module_spec(spec)
    module = import_target(target)
    excluded = set(exclude)

    if selected is not None:
        picked: list[type[BaseModel]] = []
        for name in selected:
            obj = getattr(module, name, None)
            if obj is None or not is_concrete_v2_model(obj):
                raise LookupError(
                    f"Model '{name}' not found as a concrete Pydantic BaseModel in '{target}'."
                )
            if obj.__name__ not in excluded and obj.__qualname__ not in excluded:
                picked.append(obj)
        return picked

    modules = _discover_submodules(module, set())
    discovered: dict[str, type[BaseModel]] = {}
    for mod in modules:
        for _, obj in inspect.getmembers(mod, is_concrete_v2_model):
            if obj.__name__ in excluded or obj.__qualname__ in excluded:
                continue
            # Prefer models defined in the discovered module tree; still include re-exports
            # deterministically keyed by qualname/module.
            key = f"{obj.__module__}.{obj.__qualname__}"
            discovered.setdefault(key, obj)

    return [discovered[k] for k in sorted(discovered, key=lambda k: (discovered[k].__name__, k))]


def generate_code(
    models: Sequence[type[BaseModel]],
    *,
    zod: bool = False,
    readonly: bool = False,
    prefer_type: bool = False,
    include_banner: bool = True,
) -> str:
    """Compile models and render TypeScript interfaces or Zod schemas."""
    ir = compile_models(models)
    if zod:
        return emit_zod(
            ir,
            readonly=readonly,
            prefer_type=prefer_type,
            include_banner=include_banner,
        )
    return emit_typescript(
        ir,
        readonly=readonly,
        prefer_type=prefer_type,
        include_banner=include_banner,
    )


def check_drift(output_path: str | Path, generated: str) -> tuple[bool, str]:
    """Compare existing file at ``output_path`` with ``generated`` content.

    Returns ``(in_sync, unified_diff_or_message)``.
    """
    path = Path(output_path)
    if not path.exists():
        return False, f"Drift detected: '{path}' does not exist."

    existing = path.read_text(encoding="utf-8")
    # Normalize CRLF/CR vs LF when checking across platforms.
    existing_norm = existing.replace("\r\n", "\n").replace("\r", "\n")
    generated_norm = generated.replace("\r\n", "\n").replace("\r", "\n")
    if existing_norm == generated_norm:
        return True, ""

    diff = "".join(
        difflib.unified_diff(
            existing_norm.splitlines(keepends=True),
            generated_norm.splitlines(keepends=True),
            fromfile=f"{path} (existing)",
            tofile=f"{path} (generated)",
        )
    )
    return False, diff


def generate_from_spec(
    spec: str,
    *,
    output: str | Path | None = None,
    exclude: Iterable[str] = (),
    zod: bool = False,
    readonly: bool = False,
    prefer_type: bool = False,
    check: bool = False,
    include_banner: bool = True,
) -> tuple[str, bool]:
    """End-to-end generation pipeline from module spec to rendered code and optional write/check.

    Returns ``(generated_code, in_sync_or_written)``.
    """
    models = load_models(spec, exclude=exclude)
    if not models:
        raise LookupError(f"No Pydantic v2 BaseModel subclasses found in '{spec}'.")

    code = generate_code(
        models,
        zod=zod,
        readonly=readonly,
        prefer_type=prefer_type,
        include_banner=include_banner,
    )

    if check:
        if output is None:
            raise ValueError("--output is required when using --check.")
        in_sync, message = check_drift(output, code)
        if not in_sync:
            return code, False
        return code, True

    if output is not None:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(code, encoding="utf-8")

    return code, True
