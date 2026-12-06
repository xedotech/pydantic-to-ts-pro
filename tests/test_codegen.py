"""Comprehensive tests for pure-Python pydantic-to-ts-pro codegen."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import date, datetime
from enum import Enum, IntEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import pytest
from pydantic import AnyUrl, BaseModel, ConfigDict, Field, RootModel, computed_field

from pydantic_to_ts import (
    __version__,
    check_drift,
    compile_json_schema,
    compile_models,
    emit_typescript,
    emit_zod,
    generate_code,
    generate_from_spec,
    load_models,
)
from pydantic_to_ts.cli import main
from pydantic_to_ts.loader import parse_module_spec


def _resolve_tsc_and_zod() -> tuple[Path | None, Path | None]:
    tsc_env = os.environ.get("TSC_BIN") or shutil.which("tsc")
    zod_env = os.environ.get("ZOD_DIR")
    tsc_path = Path(tsc_env) if tsc_env else None
    zod_path = Path(zod_env) if zod_env else None
    if tsc_path and not zod_path:
        candidate = tsc_path.parent.parent / "zod"
        if candidate.exists():
            zod_path = candidate
    return tsc_path, zod_path


class Color(str, Enum):
    RED = "red"
    GREEN = "green"
    BLUE = "blue"


class Priority(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3


class Cat(BaseModel):
    kind: Literal["cat"] = "cat"
    meows: int = Field(description="Total meows recorded.")


class Dog(BaseModel):
    kind: Literal["dog"] = "dog"
    barks: int = Field(description="Total barks recorded.")


class Money(BaseModel):
    amount: float
    currency: Literal["USD", "EUR"]


class OrderItem(BaseModel):
    sku: str
    qty: int
    price: Money


class Order(BaseModel):
    id: UUID
    items: list[OrderItem]


class TreeNode(BaseModel):
    value: int
    children: list[TreeNode] = Field(default_factory=list, description="Child nodes.")
    parent: TreeNode | None = None


class ExprB(BaseModel):
    label: str
    back: ExprA | None = None


class ExprA(BaseModel):
    count: int
    next_b: ExprB | None = None


TreeNode.model_rebuild()
ExprA.model_rebuild()
ExprB.model_rebuild()


def test_primitives_and_optional_nullable():
    class Sample(BaseModel):
        name: str
        count: int
        ratio: float
        active: bool
        optional_age: int | None = None
        required_note: str | None
        payload: Any

    ts = generate_code([Sample], include_banner=False)
    assert "name: string;" in ts
    assert "count: number;" in ts
    assert "ratio: number;" in ts
    assert "active: boolean;" in ts
    assert "optional_age?: number | null;" in ts
    assert "required_note: string | null;" in ts
    assert "payload: unknown;" in ts


def test_formats_datetime_uuid_anyurl():
    class Event(BaseModel):
        event_id: UUID = Field(description="Unique event identifier.")
        created_at: datetime
        event_date: date
        homepage: AnyUrl

    ts = generate_code([Event], include_banner=False)
    assert "event_id: string;" in ts
    assert "created_at: string;" in ts
    assert "event_date: string;" in ts
    assert "homepage: string;" in ts
    assert "@format uuid" in ts
    assert "@format date-time" in ts
    assert "@format date" in ts
    assert "@format uri" in ts

    zod = generate_code([Event], zod=True, include_banner=False)
    assert "z.string().uuid()" in zod
    assert "z.string().datetime({ offset: true })" in zod
    assert "z.string().date()" in zod
    assert "z.string().url()" in zod


def test_collections_list_set_tuple_dict():
    class Collections(BaseModel):
        tags: list[str]
        unique_ids: set[int]
        pair: tuple[int, str]
        variadic: tuple[str, ...]
        scores: dict[str, float]
        union_list: list[int | str]

    ts = generate_code([Collections], include_banner=False)
    assert "tags: string[];" in ts
    assert "unique_ids: number[];" in ts
    assert "pair: [number, string];" in ts
    assert "variadic: string[];" in ts
    assert "scores: Record<string, number>;" in ts
    assert "union_list: (number | string)[];" in ts

    zod = generate_code([Collections], zod=True, include_banner=False)
    assert "z.array(z.string())" in zod
    assert "z.array(z.number().int())" in zod
    assert "z.tuple([z.number().int(), z.string()])" in zod
    assert "z.record(z.string(), z.number())" in zod


def test_enums_string_and_int():
    class Ticket(BaseModel):
        color: Color
        priority: Priority

    ts = generate_code([Ticket], include_banner=False)
    assert 'export type Color = "red" | "green" | "blue";' in ts
    assert "export type Priority = 1 | 2 | 3;" in ts

    zod = generate_code([Ticket], zod=True, include_banner=False)
    assert 'export const ColorSchema = z.enum(["red", "green", "blue"]);' in zod
    assert "export type Color = z.infer<typeof ColorSchema>;" in zod
    assert "export const PrioritySchema = z.union([z.literal(1), z.literal(2), z.literal(3)]);" in zod
    assert "export type Priority = z.infer<typeof PrioritySchema>;" in zod


def test_literals_single_and_multi():
    class Config(BaseModel):
        version: Literal["v2"]
        mode: Literal["fast", "accurate"]
        mixed: Literal[1, "two", True]

    ts = generate_code([Config], include_banner=False)
    assert 'version: "v2";' in ts
    assert 'mode: "fast" | "accurate";' in ts
    assert 'mixed: 1 | "two" | true;' in ts

    zod = generate_code([Config], zod=True, include_banner=False)
    assert 'z.literal("v2")' in zod
    assert 'z.enum(["fast", "accurate"])' in zod
    assert 'z.union([z.literal(1), z.literal("two"), z.literal(true)])' in zod


def test_discriminated_union_ts_and_zod():
    class Shelter(BaseModel):
        featured: Annotated[Cat | Dog, Field(discriminator="kind")]

    ts = generate_code([Shelter], include_banner=False)
    assert 'kind: "cat";' in ts
    assert 'kind: "dog";' in ts
    assert "featured: Cat | Dog;" in ts

    zod = generate_code([Shelter], zod=True, include_banner=False)
    assert 'z.discriminatedUnion("kind", [CatSchema, DogSchema])' in zod
    assert "export type Shelter = z.infer<typeof ShelterSchema>;" in zod


def test_optional_discriminated_union_zod():
    class PetWrapper(BaseModel):
        pet: Annotated[Cat | Dog, Field(discriminator="kind")] | None = None

    zod = generate_code([PetWrapper], zod=True, include_banner=False)
    assert 'z.discriminatedUnion("kind", [CatSchema, DogSchema]).nullable().optional()' in zod


def test_nested_models_topological_order():
    ts = generate_code([Order], include_banner=False)
    idx_money = ts.index("export interface Money {")
    idx_item = ts.index("export interface OrderItem {")
    idx_order = ts.index("export interface Order {")
    assert idx_money < idx_item < idx_order


def test_self_recursive_model_ts_and_zod():
    ts = generate_code([TreeNode], include_banner=False)
    assert "export interface TreeNode" in ts
    assert "children?: TreeNode[];" in ts
    assert "parent?: TreeNode | null;" in ts

    zod = generate_code([TreeNode], zod=True, include_banner=False)
    assert "export interface TreeNode" in zod
    assert "export const TreeNodeSchema: z.ZodType<TreeNode> = z.object({" in zod
    assert "z.lazy(() => TreeNodeSchema)" in zod


def test_mutually_recursive_models_ts_and_zod():
    zod = generate_code([ExprA], zod=True, include_banner=False)
    assert "export interface ExprA" in zod
    assert "export interface ExprB" in zod
    assert "export const ExprASchema: z.ZodType<ExprA>" in zod
    assert "export const ExprBSchema: z.ZodType<ExprB>" in zod
    assert "z.lazy(() => ExprBSchema)" in zod
    assert "z.lazy(() => ExprASchema)" in zod


def test_compile_single_model_json_schema_self_ref():
    schema = TreeNode.model_json_schema()
    ir = compile_json_schema(schema)
    ts = emit_typescript(ir, include_banner=False)
    zod = emit_zod(ir, include_banner=False)
    assert "export interface TreeNode" in ts
    assert "z.lazy(() => TreeNodeSchema)" in zod


def test_jsdoc_from_field_description_and_docstring():
    class Documented(BaseModel):
        """A documented model with /* comment */ safety."""

        username: str = Field(description="Public handle.")
        legacy: str = Field(
            default="",
            description="Line one\nLine two with */ terminator.",
            deprecated=True,
        )

    ts = generate_code([Documented], include_banner=False)
    assert "/** A documented model with /* comment *\\/ safety. */" in ts
    assert "/** Public handle. */" in ts
    assert "* Line one" in ts
    assert "* Line two with *\\/ terminator." in ts
    assert "* @deprecated" in ts


def test_readonly_flag_ts():
    class ReadModel(BaseModel):
        tags: list[str]
        pair: tuple[int, str]
        meta: dict[str, int]

    ts = generate_code([ReadModel], readonly=True, include_banner=False)
    assert "readonly tags: readonly string[];" in ts
    assert "readonly pair: readonly [number, string];" in ts
    assert "readonly meta: Readonly<Record<string, number>>;" in ts


def test_readonly_flag_zod():
    class ReadZod(BaseModel):
        tags: list[str]
        pair: tuple[int, str]
        meta: dict[str, int]

    zod = generate_code([ReadZod], zod=True, readonly=True, include_banner=False)
    assert "z.array(z.string()).readonly()" in zod
    assert "z.tuple([z.number().int(), z.string()]).readonly()" in zod
    assert "z.record(z.string(), z.number().int()).readonly()" in zod
    assert "}).readonly();" in zod


def test_prefer_type_flag():
    ts = generate_code([Money], prefer_type=True, include_banner=False)
    assert "export type Money = {" in ts
    assert "export interface Money" not in ts


def test_extra_allow_and_special_property_names():
    class Flexible(BaseModel):
        model_config = ConfigDict(extra="allow", populate_by_name=True)
        request_id: str = Field(alias="x-request-id")

    ts = generate_code([Flexible], include_banner=False)
    assert '"x-request-id": string;' in ts
    assert "[key: string]: unknown;" in ts

    zod = generate_code([Flexible], zod=True, include_banner=False)
    assert '"x-request-id": z.string(),' in zod
    assert ".passthrough();" in zod


def test_computed_field_included():
    class Rectangle(BaseModel):
        width: int
        height: int

        @computed_field
        @property
        def area(self) -> int:
            return self.width * self.height

    ts = generate_code([Rectangle], include_banner=False)
    assert "area: number;" in ts


def test_root_model_alias():
    class PetUnion(RootModel[Annotated[Cat | Dog, Field(discriminator="kind")]]):
        pass

    ts = generate_code([PetUnion], include_banner=False)
    assert "export type PetUnion = Cat | Dog;" in ts
    zod = generate_code([PetUnion], zod=True, include_banner=False)
    assert 'export const PetUnionSchema = z.discriminatedUnion("kind", [CatSchema, DogSchema]);' in zod


def test_load_from_python_filepath(tmp_path: Path):
    mod_file = tmp_path / "models_sample.py"
    mod_file.write_text(
        "from pydantic import BaseModel\n\nclass Alpha(BaseModel):\n    x: int\n\nclass Beta(BaseModel):\n    y: str\n",
        encoding="utf-8",
    )
    models = load_models(str(mod_file))
    assert [m.__name__ for m in models] == ["Alpha", "Beta"]


def test_load_from_filepath_and_windows_spec_parsing(tmp_path: Path):
    mod_file = tmp_path / "picked.py"
    mod_file.write_text(
        "from pydantic import BaseModel\n\nclass KeepMe(BaseModel):\n    x: int\n\nclass SkipMe(BaseModel):\n    y: str\n",
        encoding="utf-8",
    )
    target, selected = parse_module_spec(r"C:\projects\app\models.py:User,Order")
    assert target == r"C:\projects\app\models.py"
    assert selected == ["User", "Order"]

    target_only, selected_none = parse_module_spec(r"C:\projects\app\models.py")
    assert target_only == r"C:\projects\app\models.py"
    assert selected_none is None

    models = load_models(f"{mod_file}:KeepMe")
    assert [m.__name__ for m in models] == ["KeepMe"]


def test_load_from_dotted_module_and_submodules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pkg = tmp_path / "sample_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "users.py").write_text(
        "from pydantic import BaseModel\n\nclass User(BaseModel):\n    name: str\n",
        encoding="utf-8",
    )
    (pkg / "billing.py").write_text(
        "from pydantic import BaseModel\n\nclass Invoice(BaseModel):\n    total: float\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    models = load_models("sample_pkg")
    assert [m.__name__ for m in models] == ["Invoice", "User"]

    selected = load_models("sample_pkg.users:User")
    assert [m.__name__ for m in selected] == ["User"]


def test_exclude_models(tmp_path: Path):
    mod_file = tmp_path / "excl.py"
    mod_file.write_text(
        "from pydantic import BaseModel\n\nclass Keep(BaseModel):\n    a: int\n\nclass Drop(BaseModel):\n    b: str\n",
        encoding="utf-8",
    )
    code, ok = generate_from_spec(str(mod_file), exclude=["Drop"], include_banner=False)
    assert ok
    assert "export interface Keep" in code
    assert "Drop" not in code


def test_deterministic_output_order():
    first = emit_typescript(compile_models([Order, Cat, Dog, Color]))
    second = emit_typescript(compile_models([Dog, Color, Order, Cat]))
    assert first == second


def test_check_drift_in_sync_and_out_of_sync(tmp_path: Path):
    out_file = tmp_path / "types.ts"
    generated = generate_code([Money], include_banner=False)

    ok_missing, msg_missing = check_drift(out_file, generated)
    assert not ok_missing
    assert "does not exist" in msg_missing

    out_file.write_bytes(generated.replace("\n", "\r\n").encode("utf-8"))
    ok_sync, msg_sync = check_drift(out_file, generated)
    assert ok_sync
    assert msg_sync == ""

    out_file.write_text(generated + "// drifted\n", encoding="utf-8")
    ok_diff, msg_diff = check_drift(out_file, generated)
    assert not ok_diff
    assert "+// drifted" in msg_diff or "-// drifted" in msg_diff


def test_cli_stdout_file_and_check_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    mod_file = tmp_path / "cli_models.py"
    mod_file.write_text(
        "from pydantic import BaseModel, Field\n\nclass Item(BaseModel):\n    title: str = Field(description='Title')\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "out.ts"

    rc = main(["--module", str(mod_file), "--zod", "--readonly"])
    assert rc == 0
    captured = capsys.readouterr()
    assert 'import { z } from "zod";' in captured.out
    assert "export const ItemSchema = z.object({" in captured.out

    rc_write = main([str(mod_file), "-o", str(out_file), "--zod", "--readonly"])
    assert rc_write == 0
    assert out_file.exists()

    rc_check_ok = main(["--module", str(mod_file), "-o", str(out_file), "--zod", "--readonly", "--check"])
    assert rc_check_ok == 0

    out_file.write_text("// stale\n", encoding="utf-8")
    rc_check_fail = main(["--module", str(mod_file), "-o", str(out_file), "--zod", "--readonly", "--check"])
    assert rc_check_fail == 1


def test_cli_errors_and_version(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc_ver:
        main(["--version"])
    assert exc_ver.value.code == 0
    assert __version__ in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc_check:
        main(["some_mod", "--check"])
    assert exc_check.value.code != 0

    rc_bad = main(["nonexistent_module_xyz_123"])
    assert rc_bad == 1


def test_tsc_strict_compiles_generated_ts_and_zod(tmp_path: Path):
    tsc_bin, zod_dir = _resolve_tsc_and_zod()
    if not tsc_bin or not tsc_bin.exists() or not zod_dir or not zod_dir.exists():
        pytest.skip("Local tsc/zod toolchain not configured (set TSC_BIN / ZOD_DIR)")

    class FullBundle(BaseModel):
        id: UUID
        created: datetime
        url: AnyUrl
        color: Color
        priority: Priority
        pet: Annotated[Cat | Dog, Field(discriminator="kind")]
        maybe_pet: Annotated[Cat | Dog, Field(discriminator="kind")] | None = None
        pair: tuple[int, str]
        meta: dict[str, int]
        tree: TreeNode
        order: Order

    ts_file = tmp_path / "types_only.ts"
    zod_file = tmp_path / "schemas_zod.ts"
    zod_ro_file = tmp_path / "schemas_zod_readonly.ts"

    ts_file.write_text(generate_code([FullBundle], readonly=True), encoding="utf-8")
    zod_file.write_text(generate_code([FullBundle], zod=True), encoding="utf-8")
    zod_ro_file.write_text(generate_code([FullBundle], zod=True, readonly=True), encoding="utf-8")

    nm_link = tmp_path / "node_modules"
    shutil.copytree(zod_dir, nm_link / "zod")

    tsconfig = tmp_path / "tsconfig.json"
    tsconfig.write_text(
        '{"compilerOptions":{"target":"ES2022","module":"ESNext","moduleResolution":"bundler","strict":true,"noEmit":true,"skipLibCheck":true},"include":["*.ts"]}',
        encoding="utf-8",
    )

    proc = subprocess.run(
        [str(tsc_bin), "-p", str(tsconfig)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"tsc failed:\n{proc.stdout}\n{proc.stderr}"
    assert sys.version_info >= (3, 10)
