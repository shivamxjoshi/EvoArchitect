from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest
import yaml

from architect.agent import ArchitectAgent
from architect.llm_router import LLMRouter
from architect.scientist import create_roadmap
from architect.tool_bridge import ToolBridge


def write_config(root: Path, local_core: Path, providers: list[dict[str, Any]] | None = None) -> Path:
    config = {
        "evocore_repo": "example/EvoCore",
        "evocore_raw_base": "https://example.invalid/raw",
        "evocore_local_path": str(local_core),
        "request_timeout_seconds": 0.1,
        "retry": {"attempts": 2, "base_delay_seconds": 0},
        "llm_providers": providers
        or [{"name": "deterministic_fallback", "model": "offline-rules"}],
        "metrics_path": "metrics/router_telemetry.json",
        "strategy_path": "strategy",
    }
    path = root / "architect_config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def make_core(root: Path, modules: dict[str, str]) -> Path:
    abilities = root / "abilities"
    abilities.mkdir(parents=True)
    entries = []
    for name, source in modules.items():
        (abilities / f"{name}.py").write_text(source, encoding="utf-8")
        entries.append(
            {
                "name": name,
                "domain": "tests",
                "description": f"Test ability {name}",
                "input_example": {"value": 1},
            }
        )
    (abilities / "registry.json").write_text(
        json.dumps({"generation": 1, "abilities": entries}), encoding="utf-8"
    )
    return root


def test_router_retries_and_fails_over_in_priority_order(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        tmp_path / "core",
        [
            {"name": "gemini", "env_key": "GEMINI_API_KEY", "endpoint": "https://gemini.test", "model": "g"},
            {"name": "groq", "env_key": "GROQ_API_KEY", "endpoint": "https://groq.test", "model": "q"},
            {"name": "deterministic_fallback", "model": "offline-rules"},
        ],
    )
    calls: list[str] = []

    def request(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        calls.append(url)
        if url == "https://gemini.test":
            raise urllib.error.HTTPError(url, 429, "rate limited", {}, None)
        return {"choices": [{"message": {"content": "answered by groq"}}]}

    router = LLMRouter(
        config,
        environ={"GEMINI_API_KEY": "test-key", "GROQ_API_KEY": "test-key"},
        request_json=request,
        sleep=lambda _: None,
    )
    answer = router.complete([{"role": "user", "content": "hello"}])

    assert answer == "answered by groq"
    assert calls == ["https://gemini.test", "https://gemini.test", "https://groq.test"]
    telemetry = json.loads((tmp_path / "metrics/router_telemetry.json").read_text())
    assert [entry["provider"] for entry in telemetry["requests"]] == ["gemini", "groq"]
    assert telemetry["requests"][0]["http_status"] == 429


def test_tool_bridge_executes_ability_chain_with_reference(tmp_path: Path) -> None:
    core = make_core(
        tmp_path / "core",
        {
            "count_value": """
def run(payload):
    return {"count": len(payload["text"])}
""",
            "echo_value": """
def run(payload):
    return {"received": payload["value"]}
""",
        },
    )
    config = write_config(tmp_path, core)
    bridge = ToolBridge(config)
    bridge.sync_registry()

    result = bridge.execute_plan(
        [
            {"id": "count", "tool": "count_value", "input": {"text": "four"}},
            {
                "id": "echo",
                "tool": "echo_value",
                "input": {"value": {"$ref": "steps.count.output"}},
            },
        ]
    )

    assert result[1]["output"] == {"received": {"count": 4}}


def test_bridge_rejects_ability_with_unsafe_import(tmp_path: Path) -> None:
    core = make_core(
        tmp_path / "core",
        {"unsafe_tool": "import subprocess\n\ndef run(payload):\n    return {}\n"},
    )
    bridge = ToolBridge(write_config(tmp_path, core))

    with pytest.raises(ValueError, match="disallowed module"):
        bridge.sync_registry()


def test_agent_records_goal_when_no_ability_was_selected(tmp_path: Path) -> None:
    core = make_core(
        tmp_path / "core",
        {"simple_tool": "def run(payload):\n    return payload\n"},
    )
    config = write_config(tmp_path, core)

    class NoPlanRouter:
        def complete(self, messages: list[dict[str, str]]) -> str:
            return json.dumps(
                {"steps": [], "answer": "No matching ability.", "missing_capability": "PDF extraction"}
            )

    agent = ArchitectAgent(ToolBridge(config), NoPlanRouter())  # type: ignore[arg-type]
    result = agent.run("Extract tables from a PDF")

    assert result["steps"] == []
    gaps = json.loads((tmp_path / "strategy/requested_abilities.json").read_text())
    assert gaps == [
        {
            "goal": "Extract tables from a PDF",
            "missing_capability": "PDF extraction",
        }
    ]


def test_offline_planner_executes_tools_when_goal_contains_inputs(tmp_path: Path) -> None:
    core = make_core(
        tmp_path / "core",
        {
            "text_analyzer": """
def run(payload):
    return {"characters": len(payload["text"])}
""",
            "json_diff": """
def run(payload):
    return {"added": sorted(set(payload["after"]) - set(payload["before"]))}
""",
        },
    )
    config = write_config(tmp_path, core)
    agent = ArchitectAgent(ToolBridge(config), LLMRouter(config))

    result = agent.run(
        "Analyze this text: 'abc'. Diff these JSON configs: before {\"a\": 1} "
        "and after {\"a\": 1, \"b\": 2}."
    )

    assert [step["tool"] for step in result["steps"]] == ["text_analyzer", "json_diff"]
    assert result["steps"][0]["output"] == {"characters": 3}
    assert result["steps"][1]["output"] == {"added": ["b"]}


def test_scientist_creates_three_offline_directives(tmp_path: Path) -> None:
    core = make_core(
        tmp_path / "core",
        {"existing_tool": "def run(payload):\n    return payload\n"},
    )
    config = write_config(tmp_path, core)

    class OfflineRouter:
        @staticmethod
        def _fallback(messages: list[dict[str, str]]) -> str:
            return LLMRouter._fallback(messages)

        def complete(self, messages: list[dict[str, str]]) -> str:
            return self._fallback(messages)

    roadmap = create_roadmap(ToolBridge(config), OfflineRouter())  # type: ignore[arg-type]

    assert len(roadmap["directives"]) == 3
    assert json.loads((tmp_path / "strategy/pending_directives.json").read_text()) == roadmap[
        "directives"
    ]
    assert roadmap["abilities_audited"] == 1
