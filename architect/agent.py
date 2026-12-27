"""Goal planner and grounded EvoCore ability executor."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from architect.llm_router import LLMRouter
from architect.state import read_json, write_json
from architect.tool_bridge import ToolBridge


class ArchitectAgent:
    def __init__(
        self,
        bridge: ToolBridge,
        router: LLMRouter,
    ) -> None:
        self.bridge = bridge
        self.router = router

    def run(self, goal: str) -> dict[str, Any]:
        if not goal.strip():
            raise ValueError("A non-empty goal is required")
        registry = self.bridge.sync_registry()
        schemas = self.bridge.tool_schemas()
        prompt = (
            "Plan a task using only the listed EvoCore tools. Return only JSON with keys "
            "steps (array of {id,tool,input}), answer (string), and optional "
            "missing_capability (string). Use an empty steps array and explain missing input "
            "instead of inventing it. Use references exactly as {\"$ref\":\"steps.<id>.output\"}. "
            "Available tools:\n"
            f"{json.dumps(schemas, ensure_ascii=False)}\nGoal:\n{goal}"
        )
        raw = self.router.complete([{"role": "user", "content": prompt}])
        try:
            plan = json.loads(raw)
        except json.JSONDecodeError:
            plan = {"steps": [], "answer": raw, "missing_capability": "structured goal planning"}
        if not isinstance(plan, dict) or not isinstance(plan.get("steps", []), list):
            raise TypeError("Planner response must be JSON with a steps array")
        steps = plan.get("steps", [])
        valid_names = {item["name"] for item in registry["abilities"]}
        for step in steps:
            if not isinstance(step, dict) or step.get("tool") not in valid_names:
                raise ValueError("Planner selected an unregistered EvoCore ability")
            if not isinstance(step.get("input", {}), dict):
                raise TypeError("Tool inputs must be JSON objects")
        results = self.bridge.execute_plan(steps)
        missing = plan.get("missing_capability")
        if missing or (not results and not plan.get("needs_input")):
            self._log_gap(goal, str(missing or "No suitable existing ability was selected"))
        answer = plan.get("answer", "")
        if results:
            answer = (
                f"{answer}\n\nGrounded tool results:\n"
                + json.dumps(results, ensure_ascii=False, indent=2)
            ).strip()
        if not answer:
            answer = f"Completed {len(results)} EvoCore tool step(s)."
        stats_path = self.bridge.root / "metrics" / "self_use.json"
        stats = read_json(stats_path, {"tool_invocations": 0, "goals": 0})
        stats["tool_invocations"] = stats.get("tool_invocations", 0) + len(results)
        stats["goals"] = stats.get("goals", 0) + 1
        write_json(stats_path, stats)
        return {"goal": goal, "answer": answer, "steps": results, "missing_capability": missing}

    def _log_gap(self, goal: str, missing: str) -> None:
        path = self.bridge.root / "strategy" / "requested_abilities.json"
        requests = read_json(path, [])
        if not isinstance(requests, list):
            raise TypeError(f"{path} must contain a JSON array")
        requests.append({"goal": goal, "missing_capability": missing})
        write_json(path, requests[-500:])


def run_goal(goal: str, config: str | Path = "architect_config.yaml") -> dict[str, Any]:
    return ArchitectAgent(ToolBridge(config), LLMRouter(config)).run(goal)


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute a goal using EvoCore abilities")
    parser.add_argument("goal", nargs="+", help="Natural-language task goal")
    parser.add_argument("--config", default="architect_config.yaml")
    args = parser.parse_args()
    result = run_goal(" ".join(args.goal), args.config)
    print(result["answer"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
