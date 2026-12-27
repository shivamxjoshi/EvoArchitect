"""Audit EvoCore capabilities and produce actionable growth directives."""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from architect.llm_router import LLMRouter
from architect.state import read_json, write_json
from architect.tool_bridge import ToolBridge


def _dispatch_workflow(
    repo: str, workflow: str, target: str, token: str, *, api_url: str = "https://api.github.com"
) -> None:
    owner, name = repo.split("/", maxsplit=1)
    url = f"{api_url}/repos/{owner}/{name}/actions/workflows/{workflow}/dispatches"
    payload = json.dumps({"ref": "main", "inputs": {"target_ability": target}}).encode()
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20):
        pass


def _open_directive_issue(repo: str, directive: dict[str, Any], token: str) -> None:
    owner, name = repo.split("/", maxsplit=1)
    url = f"https://api.github.com/repos/{owner}/{name}/issues"
    body = (
        f"## Architect directive\n\n{directive.get('rationale', 'Capability gap identified.')}\n\n"
        f"**Domain lobe:** `{directive.get('domain_lobe', 'general')}`\n\n"
        f"**Inputs:** `{json.dumps(directive.get('inputs', []))}`\n\n"
        f"**Expected outputs:** `{json.dumps(directive.get('expected_outputs', []))}`\n\n"
        f"**Edge cases:** `{json.dumps(directive.get('edge_cases', []))}`"
    )
    request = urllib.request.Request(
        url,
        data=json.dumps(
            {
                "title": f"Architect directive: {directive['name']}",
                "body": body,
                "labels": ["architect-directive"],
            }
        ).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20):
        pass


def _core_metric(bridge: ToolBridge, filename: str, default: Any) -> Any:
    relative = Path("metrics") / filename
    if bridge.local_path and bridge.local_path.is_dir():
        return read_json(bridge.local_path / relative, default)
    try:
        return bridge.fetch_json(f"{bridge.raw_base}/{relative.as_posix()}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return default
        raise


def create_roadmap(
    bridge: ToolBridge,
    router: LLMRouter,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    registry = bridge.sync_registry()
    root = bridge.root
    metrics = _core_metric(bridge, "self_use.json", None)
    if metrics is None:
        metrics = read_json(root / "metrics" / "self_use.json", {})
    healed_errors = _core_metric(bridge, "healed_errors.json", [])
    audit = {
        "abilities": [
            {
                "name": item.get("name"),
                "domain": item.get("domain"),
                "description": item.get("description"),
                "invocation_count": item.get("invocation_count", 0),
                "test_status": item.get("test_status"),
            }
            for item in registry["abilities"]
        ],
        "self_use_stats": metrics,
        "healed_errors": healed_errors,
    }
    prompt = (
        "Create an Architectural Growth Plan. Return only JSON with summary and directives. "
        "Include exactly 3 concrete new abilities/composite upgrades. Each directive must have "
        "name, domain_lobe, inputs, expected_outputs, edge_cases, rationale. Do not copy "
        "existing abilities. Audit:\n" + json.dumps(audit, ensure_ascii=False)
    )
    raw = router.complete([{"role": "user", "content": prompt}])
    try:
        plan = json.loads(raw)
    except json.JSONDecodeError:
        plan = {"summary": "Fallback roadmap: model response was not structured JSON.", "directives": []}
    directives = plan.get("directives", []) if isinstance(plan, dict) else []
    existing = {item["name"] for item in audit["abilities"]}
    valid: list[dict[str, Any]] = []
    for item in directives:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        if item["name"] in existing:
            continue
        if all(key in item for key in ("domain_lobe", "inputs", "expected_outputs", "edge_cases")):
            valid.append(item)
    if len(valid) != 3:
        fallback = json.loads(router._fallback([{"role": "user", "content": "Architectural Growth Plan"}]))
        for item in fallback["directives"]:
            if item["name"] not in existing and item["name"] not in {x["name"] for x in valid}:
                valid.append(item)
            if len(valid) == 3:
                break
    roadmap = {
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat(),
        "summary": plan.get("summary", "Coverage-led EvoCore ability roadmap")
        if isinstance(plan, dict) else "Coverage-led EvoCore ability roadmap",
        "abilities_audited": len(audit["abilities"]),
        "active_provider": _active_provider(root),
        "directives": valid[:3],
        "audit": {
            "self_use_stats": metrics,
            "healed_errors_count": len(healed_errors) if isinstance(healed_errors, list) else 0,
        },
    }
    strategy_dir = root / bridge.config.get("strategy_path", "strategy")
    write_json(strategy_dir / "roadmap.json", roadmap)
    if token:
        for directive in roadmap["directives"]:
            try:
                _dispatch_workflow(bridge.config["evocore_repo"], "parallel_evolution.yml",
                                   directive["name"], token)
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
                _open_directive_issue(bridge.config["evocore_repo"], directive, token)
        write_json(strategy_dir / "pending_directives.json", [])
    else:
        write_json(strategy_dir / "pending_directives.json", roadmap["directives"])
    return roadmap


def _active_provider(root: Path) -> str:
    data = read_json(root / "metrics" / "router_telemetry.json", {"requests": []})
    for item in reversed(data.get("requests", [])):
        if item.get("outcome") in {"ok", "ok_after_failover"}:
            return item.get("provider", "unknown")
    return "not yet used"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="architect_config.yaml")
    args = parser.parse_args()
    bridge = ToolBridge(args.config)
    roadmap = create_roadmap(bridge, LLMRouter(args.config), token=os.environ.get("EVOCORE_PAT"))
    print(json.dumps({"directives": len(roadmap["directives"]), "pending": not bool(
        os.environ.get("EVOCORE_PAT")
    )}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
