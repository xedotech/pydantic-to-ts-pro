"""Command-line entry point for ``pydantic-to-ts-pro``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from pydantic_to_ts import __version__
from pydantic_to_ts.loader import check_drift, generate_code, load_models


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pydantic-to-ts-pro",
        description=(
            "Pure-Python Pydantic v2 to TypeScript interfaces, JSDoc, and Zod schema generator "
            "with zero Node.js dependency."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="Python file path or dotted module spec (e.g. 'pkg.models' or 'pkg.models:User,Order').",
    )
    parser.add_argument(
        "-m",
        "--module",
        dest="module_flag",
        help="Alternative flag form for target module or file path.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output TypeScript file path. Prints to stdout if omitted.",
    )
    parser.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=[],
        help="Model name to exclude (repeatable).",
    )
    parser.add_argument(
        "--zod",
        action="store_true",
        help="Emit Zod runtime schemas + z.infer<typeof ...> TypeScript types.",
    )
    parser.add_argument(
        "--readonly",
        action="store_true",
        help="Mark properties, arrays, tuples, and records as readonly.",
    )
    parser.add_argument(
        "--prefer-type",
        action="store_true",
        help="Emit 'export type Name = { ... };' instead of 'export interface Name { ... }'.",
    )
    parser.add_argument(
        "--no-banner",
        action="store_true",
        help="Omit the auto-generated file header banner.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if the existing --output file differs from generated code (CI drift check).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    spec = args.module_flag or args.target
    if not spec:
        parser.error("A target module/file is required (positional or via --module).")

    if args.check and not args.output:
        parser.error("--output is required when using --check.")

    try:
        models = load_models(spec, exclude=args.exclude)
        if not models:
            print(f"Error: No Pydantic v2 BaseModel subclasses found in '{spec}'.", file=sys.stderr)
            return 1
        code = generate_code(
            models,
            zod=args.zod,
            readonly=args.readonly,
            prefer_type=args.prefer_type,
            include_banner=not args.no_banner,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.check:
        in_sync, message = check_drift(args.output, code)
        if not in_sync:
            print(message, file=sys.stderr)
            return 1
        return 0

    if args.output:
        from pathlib import Path

        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(code, encoding="utf-8")
    else:
        sys.stdout.write(code)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
