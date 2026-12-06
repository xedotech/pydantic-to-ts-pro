# pydantic-to-ts-pro

[![CI](https://github.com/xedotech/pydantic-to-ts-pro/actions/workflows/ci.yml/badge.svg)](https://github.com/xedotech/pydantic-to-ts-pro/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**Pure-Python Pydantic v2 → TypeScript interfaces, JSDoc comments, and Zod runtime validators with zero Node.js dependency.**

`pydantic-to-ts-pro` inspects Pydantic v2 models via `model_json_schema()` and `models_json_schema()`, compiles schemas into a strongly-typed intermediate representation, orders declarations topologically with cycle detection, and emits strict TypeScript types plus optional Zod v3 runtime validators directly from Python.

## Features

- **Zero Node.js Dependency**: Pure-Python AST compiler (`src/pydantic_to_ts/compiler.py`) — no `npm`, `json2ts`, or `npx` required anywhere in local dev or CI.
- **TypeScript Interfaces & Types**: Emits `export interface` (or `export type` via `--prefer-type`), optional/nullable fields (`prop?: T | null`), `readonly` modifiers (`--readonly` for fields, `readonly T[]`, `readonly [A, B]`, `Readonly<Record<K, V>>`), `Record<string, V>`, tuples, sets, `Enum`, `Literal`, `@computed_field`, and `ConfigDict(extra="allow")` index signatures.
- **Zod Schema Generator (`--zod`)**: Emits `z.object(...)`, `z.enum(...)`, `z.literal(...)`, `z.discriminatedUnion(...)`, `z.array(...)`, `z.tuple(...)`, `z.record(...)`, `z.lazy(...)` for recursive/mutually-recursive models, string format validators (`.uuid()`, `.url()`, `.email()`, `.datetime({ offset: true })`, `.date()`, `.time()`), and `export type Foo = z.infer<typeof FooSchema>;`.
- **JSDoc Preservation**: Converts model docstrings and `Field(description=...)` into clean JSDoc comments, annotates semantic formats (`@format uuid`, `@format date-time`, `@format uri`), and marks `@deprecated` fields.
- **Discriminated Unions & Recursion**: Supports `Annotated[Union[A, B], Field(discriminator="kind")]`, self-referential trees, and mutually recursive `$defs` using Tarjan SCC detection.
- **Flexible Loading & CI Drift Guard (`--check`)**: Accepts Python file paths (`models.py`), dotted module paths (`pkg.models`), and explicit model selectors (`pkg.models:User,Order`). Fails CI with a unified diff if generated output drifts from the committed `.ts` file.

## Installation

```bash
pip install pydantic-to-ts-pro
```

Or run directly with `uv`:

```bash
uv run --with pydantic pydantic-to-ts-pro --module app/schemas.py --output frontend/api.ts --zod --readonly
```

## CLI Usage

```bash
# Basic TypeScript interfaces
pydantic-to-ts-pro --module app.schemas --output src/types/api.ts

# Select specific models from a file or dotted module
pydantic-to-ts-pro app/schemas.py:User,Order --output src/types/api.ts

# Emit Zod runtime validators + z.infer<typeof ...> types with readonly modifiers
pydantic-to-ts-pro --module app.schemas --output src/types/schemas.ts --zod --readonly

# Verify in CI that generated TypeScript matches committed file (exits 1 on drift)
pydantic-to-ts-pro --module app.schemas --output src/types/schemas.ts --zod --check
```

### CLI Options

| Flag | Description |
| --- | --- |
| `target` / `-m, --module` | Python file path or dotted module spec (`pkg.mod` or `pkg.mod:ModelA,ModelB`) |
| `-o, --output` | Output `.ts` file path (writes to stdout if omitted) |
| `-e, --exclude` | Model name to omit from generated output (repeatable) |
| `--zod` | Emit Zod schemas + `export type Foo = z.infer<typeof FooSchema>;` |
| `--readonly` | Emit `readonly` modifiers on fields, arrays, tuples, and records |
| `--prefer-type` | Emit `export type Name = { ... };` instead of `export interface` |
| `--no-banner` | Omit the auto-generated header comment |
| `--check` | CI drift detection mode (exits non-zero if `--output` differs or is missing) |
| `--version` | Show package version and exit |

## Example

Given Pydantic v2 models:

```python
from datetime import datetime
from typing import Annotated, Literal, Optional, Union
from uuid import UUID
from pydantic import BaseModel, Field

class Cat(BaseModel):
    kind: Literal["cat"] = "cat"
    meows: int = Field(description="Total meows recorded.")

class Dog(BaseModel):
    kind: Literal["dog"] = "dog"
    barks: int = Field(description="Total barks recorded.")

class TreeNode(BaseModel):
    id: UUID = Field(description="Node identifier.")
    created_at: datetime
    pet: Annotated[Union[Cat, Dog], Field(discriminator="kind")]
    children: list["TreeNode"] = Field(default_factory=list, description="Child nodes.")
```

Running `pydantic-to-ts-pro --module models.py --zod` emits strict TypeScript + Zod:

```ts
import { z } from "zod";

export const CatSchema = z.object({
  kind: z.literal("cat"),
  /** Total meows recorded. */
  meows: z.number().int(),
});
export type Cat = z.infer<typeof CatSchema>;

export const DogSchema = z.object({
  kind: z.literal("dog"),
  /** Total barks recorded. */
  barks: z.number().int(),
});
export type Dog = z.infer<typeof DogSchema>;

export interface TreeNode {
  /**
   * Node identifier.
   * @format uuid
   */
  id: string;
  /** @format date-time */
  created_at: string;
  pet: Cat | Dog;
  /** Child nodes. */
  children?: TreeNode[];
}

export const TreeNodeSchema: z.ZodType<TreeNode> = z.object({
  /**
   * Node identifier.
   * @format uuid
   */
  id: z.string().uuid(),
  /** @format date-time */
  created_at: z.string().datetime({ offset: true }),
  pet: z.discriminatedUnion("kind", [CatSchema, DogSchema]),
  /** Child nodes. */
  children: z.array(z.lazy(() => TreeNodeSchema)).optional(),
});
```

## Architecture

```mermaid
flowchart LR
    A["Python File / Module Spec<br/>(pkg.mod:ModelA,ModelB)"] --> B["loader.py<br/>Model Discovery & Drift Check"]
    B --> C["compiler.py<br/>JSON Schema + $defs -> AST IR<br/>Tarjan SCC & Topo Sort"]
    C --> D["TypeScript Emitter<br/>interface / type + JSDoc + readonly"]
    C --> E["zod_gen.py<br/>z.object / z.discriminatedUnion / z.lazy"]
```

## Development

```bash
uv run --with ruff ruff check src tests
uv run --with pydantic --with pytest pytest -v
```

## Upstream Attribution & Enhancements

`pydantic-to-ts-pro` builds upon the MIT-licensed [`phillipdupuis/pydantic-to-typescript`](https://github.com/phillipdupuis/pydantic-to-typescript) (Copyright (c) 2020 Phillip Dupuis).

Key upgrades in this release:
- Replaced the Node.js / `json-schema-to-typescript` (`json2ts`) subprocess pipeline with a pure-Python AST compiler (`src/pydantic_to_ts/compiler.py`).
- Added Pydantic v2 native `models_json_schema()` compilation (combining `serialization` mode `@computed_field` support with `validation` mode format hints).
- Added a full Zod schema & `z.infer` generator (`src/pydantic_to_ts/zod_gen.py`) with `z.discriminatedUnion`, format validators, and `z.lazy` cycle handling via Tarjan SCC decomposition.
- Added JSDoc generation from docstrings and `Field(description=...)`, `--readonly` mode, `--prefer-type`, `pkg.mod:ModelA,ModelB` selectors, and `--check` CI drift verification.

## License

MIT — see [LICENSE](LICENSE).
