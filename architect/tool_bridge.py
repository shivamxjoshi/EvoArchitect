"""Registry sync, restricted ability loading, and multi-step tool execution."""

from __future__ import annotations

import ast
import builtins
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from architect.state import read_json

ABILITY_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SAFE_IMPORTS = {
    "collections",
    "datetime",
    "json",
    "math",
    "re",
    "statistics",
    "typing",
}
SAFE_BUILTINS = {
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "float",
    "int",
    "isinstance",
    "len",
    "list",
    "max",
    "min",
    "range",
    "round",
    "set",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
    "ValueError",
    "TypeError",
}


def _fetch_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "EvoArchitect/0.1"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def _fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "EvoArchitect/0.1"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8")


class ToolBridge:
    """Read EvoCore metadata and execute only statically restricted Python abilities."""

    def __init__(
        self,
        config_path: str | Path = "architect_config.yaml",
        *,
        environ: dict[str, str] | None = None,
        fetch_json: Callable[[str], Any] = _fetch_json,
        fetch_text: Callable[[str], str] = _fetch_text,
    ) -> None:
        self.config_path = Path(config_path)
        self.root = self.config_path.resolve().parent
        self.config = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        self.environ = os.environ if environ is None else environ
        self.fetch_json = fetch_json
        self.fetch_text = fetch_text
        local = self.environ.get("EVOCORE_PATH") or self.config.get("evocore_local_path")
        local_path = Path(local) if local else None
        self.local_path = (
            (self.root / local_path).resolve() if local_path and not local_path.is_absolute()
            else local_path
        )
        self.raw_base = self.config["evocore_raw_base"].rstrip("/")
        self.abilities: list[dict[str, Any]] = []

    def sync_registry(self) -> dict[str, Any]:
        registry_path = self.local_path / "abilities/registry.json" if self.local_path else None
        if registry_path and registry_path.is_file():
            registry = read_json(registry_path, {})
        else:
            registry = self.fetch_json(f"{self.raw_base}/abilities/registry.json")
        if not isinstance(registry, dict) or not isinstance(registry.get("abilities"), list):
            raise TypeError("EvoCore registry must contain an abilities list")
        self.abilities = []
        for item in registry["abilities"]:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if isinstance(name, str) and ABILITY_NAME.fullmatch(name):
                ability = {**item, "input_schema": self._schema_from_example(item.get("input_example"))}
                ability["execute"] = self._load_executor(name)
                self.abilities.append(ability)
        return {**registry, "abilities": [{k: v for k, v in a.items() if k != "execute"} for a in self.abilities]}

    @staticmethod
    def _schema_from_example(example: Any) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        if isinstance(example, dict):
            for key, value in example.items():
                if isinstance(value, bool):
                    kind = "boolean"
                elif isinstance(value, int | float):
                    kind = "number"
                elif isinstance(value, str):
                    kind = "string"
                elif isinstance(value, list):
                    kind = "array"
                elif isinstance(value, dict):
                    kind = "object"
                else:
                    kind = "null"
                properties[key] = {"type": kind}
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    def tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "name": item["name"],
                "description": item.get("description", ""),
                "input_schema": item["input_schema"],
            }
            for item in self.abilities
        ]

    def _load_executor(self, name: str) -> Callable[[dict[str, Any]], Any]:
        relpath = Path("abilities") / f"{name}.py"
        source: str | None = None
        if self.local_path:
            local_file = self.local_path / relpath
            if local_file.is_file():
                source = local_file.read_text(encoding="utf-8")
        if source is None:
            try:
                source = self.fetch_text(f"{self.raw_base}/{relpath.as_posix()}")
            except (urllib.error.URLError, TimeoutError, OSError):
                source = None
        if source is None:
            return lambda payload: {
                "error": f"Ability source unavailable: {name}",
                "available": False,
            }
        code = self._validate_module(source, name)
        safe_builtins = {key: getattr(builtins, key) for key in SAFE_BUILTINS}
        safe_builtins["__import__"] = self._safe_import
        scope: dict[str, Any] = {
            "__builtins__": safe_builtins,
            "__name__": f"evocore_ability_{name}",
        }
        exec(code, scope)  # noqa: S102 - statically restricted source, isolated globals.
        executor = scope.get("run") or scope.get("execute")
        if not callable(executor):
            raise TypeError(f"Ability {name} has no execute(payload) function")
        return executor

    @staticmethod
    def _safe_import(
        name: str,
        globals_: dict[str, Any] | None = None,
        locals_: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        if level or name.split(".", maxsplit=1)[0] not in SAFE_IMPORTS:
            raise ImportError(f"Ability import not allowed: {name}")
        return __import__(name, globals_, locals_, fromlist, level)

    @staticmethod
    def _validate_module(source: str, name: str) -> Any:
        try:
            tree = ast.parse(source, filename=f"{name}.py")
        except SyntaxError as exc:
            raise ValueError(f"Invalid Python source for ability {name}: {exc}") from exc
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [
                    node.module or ""
                ]
                if any(module.split(".", maxsplit=1)[0] not in SAFE_IMPORTS for module in modules):
                    raise ValueError(f"Ability {name} imports a disallowed module")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"eval", "exec", "compile", "open", "input", "__import__"}
            ):
                raise ValueError(f"Ability {name} uses a disallowed builtin")
            if (
                isinstance(node, ast.Name)
                and node.id.startswith("__")
                and node.id.endswith("__")
                and node.id not in {"__name__"}
            ):
                raise ValueError(f"Ability {name} references a disallowed dunder")
            if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
                raise ValueError(f"Ability {name} uses a dunder attribute")
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in {"run", "execute"}
                and (not node.args.args or node.args.args[0].arg != "payload")
            ):
                raise ValueError(f"Ability {name} must define run(payload)")
        if not any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in {"run", "execute"}
            for node in tree.body
        ):
            raise ValueError(f"Ability {name} has no top-level run(payload) function")
        if any(not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Import,
                                     ast.ImportFrom, ast.Assign, ast.AnnAssign, ast.Expr))
               for node in tree.body):
            raise ValueError(f"Ability {name} has disallowed module-level statements")
        return compile(tree, f"{name}.py", "exec")

    def execute(self, name: str, payload: dict[str, Any]) -> Any:
        ability = next((item for item in self.abilities if item["name"] == name), None)
        if ability is None:
            raise KeyError(f"Unknown EvoCore ability: {name}")
        if not isinstance(payload, dict):
            raise TypeError("Ability payload must be a JSON object")
        return ability["execute"](payload)

    def execute_plan(self, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        outputs: dict[str, Any] = {}
        results = []
        for index, step in enumerate(steps):
            step_id = step.get("id", f"step_{index + 1}")
            if not isinstance(step_id, str) or step_id in outputs:
                raise ValueError("Plan step IDs must be unique strings")
            payload = self._resolve_refs(step.get("input", {}), outputs)
            output = self.execute(step["tool"], payload)
            outputs[step_id] = output
            results.append({"id": step_id, "tool": step["tool"], "output": output})
        return results

    @classmethod
    def _resolve_refs(cls, value: Any, outputs: dict[str, Any]) -> Any:
        if isinstance(value, dict) and set(value) == {"$ref"}:
            ref = value["$ref"]
            if not isinstance(ref, str) or not ref.startswith("steps."):
                raise ValueError("References must use steps.<step_id>.output")
            parts = ref.split(".")
            if len(parts) != 3 or parts[2] != "output" or parts[1] not in outputs:
                raise ValueError(f"Unresolved plan reference: {ref}")
            return outputs[parts[1]]
        if isinstance(value, dict):
            return {key: cls._resolve_refs(item, outputs) for key, item in value.items()}
        if isinstance(value, list):
            return [cls._resolve_refs(item, outputs) for item in value]
        return value
