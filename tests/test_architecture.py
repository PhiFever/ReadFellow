import ast
import hashlib
import inspect
import json
from importlib import import_module
from pathlib import Path

from pydantic import BaseModel

from readfellow import analysis, app, models

PACKAGE = Path(app.__file__).parent
ALLOWED_IMPORTS = {
    "__init__": set(),
    "cli": {"app", "config", "models"},
    "app": {
        "analysis",
        "chunking",
        "config",
        "derivation",
        "library",
        "models",
        "ollama",
        "openai_compat",
        "progress",
    },
    "analysis": {"extraction", "models"},
    "openai_compat": {"config", "models"},
    "extraction": {"models"},
    "library": {"models"},
    "chunking": {"models"},
    "derivation": {"models"},
    "config": {"models"},
    "ollama": {"models"},
    "progress": {"models"},
    "models": set(),
}


def internal_imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.name.startswith("readfellow."):
                    yield name.name.split(".")[1]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 1 and module:
                yield module.split(".")[0]
            elif module == "readfellow" or (node.level == 1 and not module):
                yield from (name.name for name in node.names)
            elif module.startswith("readfellow."):
                yield module.split(".")[1]


def test_module_dependencies():
    for path in PACKAGE.glob("*.py"):
        assert path.stem in ALLOWED_IMPORTS, f"请明确 {path.name} 的依赖范围"
        imports = set(internal_imports(ast.parse(path.read_text(encoding="utf-8"))))
        unexpected = imports - ALLOWED_IMPORTS[path.stem]
        assert not unexpected, (
            f"{path.name} 引入了 {sorted(unexpected)}；cli 只调 app 工作流，"
            "领域工具不反向依赖 analysis"
        )


def test_model_location_and_extra():
    allow_extra = {
        models.ProgressFields,
        models.OllamaEmbedResponse,
        models.OllamaGenerateResponse,
    }
    for path in PACKAGE.glob("*.py"):
        module = import_module(
            "readfellow" if path.stem == "__init__" else f"readfellow.{path.stem}"
        )
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__ or not issubclass(cls, BaseModel):
                continue
            assert module.__name__ in {"readfellow.models", "readfellow.config"}, (
                f"{name} 应定义在 models 或 config 中"
            )
            expected = "allow" if cls in allow_extra else "forbid"
            assert cls.model_config.get("extra") == expected, (
                f"{name} 应设置 extra={expected!r}"
            )


def test_app_workflow_signatures_and_progress():
    for name, workflow in inspect.getmembers(app, inspect.isfunction):
        if name.startswith("_") or workflow.__module__ != app.__name__:
            continue
        params = inspect.signature(workflow).parameters
        assert next(iter(params), None) == "config" and "collection" in params, (
            f"{name} 的首个参数应为 config，且必须接受 collection"
        )
        for key in params.keys() & {"progress", "options", "on_progress", "chapters"}:
            assert params[key].kind == inspect.Parameter.KEYWORD_ONLY, (
                f"{name} 的 {key} 必须是关键字专用参数"
            )
        if "progress" in params:
            body = ast.parse(inspect.getsource(workflow)).body[0].body
            assert any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_read_collection"
                for statement in body
                for node in ast.walk(statement)
            ), f"{name}：带进度的读取入口必须经 `_read_collection` 校验源文件和进度"


def test_analysis_prompt_and_schema_versions():
    fingerprints = {
        ("chapter-summary-v1", 1): ("82bba232d165daff", "17409f67e74c7d30"),
        ("chapter-moments-v2", 1): ("5b6b4455b7cd6057", "8c3553f2f2d2b201"),
        ("identity-links-v1", 1): ("b4555f5ae0735f01", "56604b71f40486cf"),
    }
    for group in ("SUMMARY", "MOMENTS", "LINKS"):
        versions = (
            getattr(analysis, f"{group}_PROMPT_VERSION"),
            getattr(analysis, f"{group}_SCHEMA_VERSION"),
        )
        prompt = getattr(analysis, f"{group}_PROMPT")
        schema = json.dumps(
            getattr(analysis, f"{group}_SCHEMA"), sort_keys=True, ensure_ascii=False
        )
        hashes = tuple(
            hashlib.sha256(value.encode()).hexdigest()[:16]
            for value in (prompt, schema)
        )
        assert fingerprints.get(versions) == hashes, (
            f"{group}：改了提示词就 bump `*_PROMPT_VERSION`，改了结构就 bump `*_SCHEMA_VERSION`，"
            "再更新这里的哈希；只加带默认值的可选字段、抽取行为不变时只更新哈希"
        )
