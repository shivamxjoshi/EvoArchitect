"""Ordered free-provider router with telemetry and a deterministic offline mode."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from architect.state import read_json, write_json

JsonRequest = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


def _http_json(
    url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class LLMRouter:
    """Call configured providers in order, failing over on transient errors."""

    def __init__(
        self,
        config_path: str | Path = "architect_config.yaml",
        *,
        environ: dict[str, str] | None = None,
        request_json: JsonRequest = _http_json,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config_path = Path(config_path)
        self.root = self.config_path.resolve().parent
        self.config = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        self.environ = os.environ if environ is None else environ
        self.request_json = request_json
        self.sleep = sleep
        self.timeout = float(self.config.get("request_timeout_seconds", 20))
        retry = self.config.get("retry", {})
        self.attempts = max(1, int(retry.get("attempts", 2)))
        self.base_delay = max(0.0, float(retry.get("base_delay_seconds", 0.25)))
        metrics_path = Path(self.config.get("metrics_path", "metrics/router_telemetry.json"))
        self.metrics_path = metrics_path if metrics_path.is_absolute() else self.root / metrics_path
        self._free_model: str | None = None

    def available_providers(self) -> list[str]:
        available = []
        for provider in self.config["llm_providers"]:
            name = provider["name"]
            env_key = provider.get("base_url_env") if name == "ollama" else provider.get("env_key")
            if (
                name == "deterministic_fallback"
                or (name == "ollama" and provider.get("endpoint"))
                or (env_key and self.environ.get(env_key))
            ):
                available.append(name)
        return available

    def complete(self, messages: list[dict[str, str]]) -> str:
        for provider in self.config["llm_providers"]:
            name = provider["name"]
            if name == "deterministic_fallback":
                result = self._fallback(messages)
                self._record(name, "ok", 1, None)
                return result
            api_key = self.environ.get(provider.get("env_key", ""), "")
            if name == "ollama":
                api_key = self.environ.get("OLLAMA_API_KEY", "ollama")
                if (
                    (not provider.get("base_url_env") or not self.environ.get(provider["base_url_env"]))
                    and not provider.get("endpoint")
                ):
                    continue
            elif not api_key:
                continue

            endpoint = provider["endpoint"]
            if name == "ollama" and self.environ.get("OLLAMA_BASE_URL"):
                base_url = self.environ["OLLAMA_BASE_URL"].rstrip("/")
                endpoint = base_url if base_url.endswith("/chat/completions") else (
                    f"{base_url}/chat/completions"
                )
            model = self._select_model(provider)
            payload = {"model": model, "messages": messages, "temperature": 0.2}
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            for attempt in range(1, self.attempts + 1):
                started = time.monotonic()
                try:
                    response = self.request_json(endpoint, headers, payload, self.timeout)
                    answer = response["choices"][0]["message"]["content"]
                    if not isinstance(answer, str) or not answer.strip():
                        raise ValueError("provider returned an empty completion")
                    self._record(name, "ok", attempt, time.monotonic() - started)
                    return answer
                except (
                    urllib.error.HTTPError,
                    urllib.error.URLError,
                    TimeoutError,
                    OSError,
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                ) as exc:
                    status = getattr(exc, "code", None)
                    if attempt < self.attempts:
                        self.sleep(self.base_delay * (2 ** (attempt - 1)))
                    else:
                        self._record(name, "error", attempt, time.monotonic() - started, status)
        result = self._fallback(messages)
        self._record("deterministic_fallback", "ok_after_failover", 1, None)
        return result

    def _select_model(self, provider: dict[str, Any]) -> str:
        if not provider.get("discover_free_models"):
            return provider["model"]
        if self._free_model:
            return self._free_model
        model_endpoint = "https://openrouter.ai/api/v1/models"
        try:
            request = urllib.request.Request(
                model_endpoint,
                headers={"Authorization": f"Bearer {self.environ['OPENROUTER_API_KEY']}"},
            )
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                models = json.loads(response.read().decode("utf-8")).get("data", [])
            candidates = sorted(
                model["id"] for model in models if model.get("id", "").endswith(":free")
            )
            if candidates:
                self._free_model = candidates[0]
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
            pass
        return self._free_model or provider["model"]

    def _record(
        self,
        provider: str,
        outcome: str,
        attempts: int,
        elapsed: float | None,
        status: int | None = None,
    ) -> None:
        data = read_json(self.metrics_path, {"requests": []})
        if not isinstance(data, dict) or not isinstance(data.get("requests"), list):
            data = {"requests": []}
        record: dict[str, Any] = {
            "provider": provider,
            "outcome": outcome,
            "attempts": attempts,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if elapsed is not None:
            record["elapsed_seconds"] = round(elapsed, 4)
        if status is not None:
            record["http_status"] = status
        data["requests"].append(record)
        data["requests"] = data["requests"][-200:]
        write_json(self.metrics_path, data)

    @staticmethod
    def _fallback(messages: list[dict[str, str]]) -> str:
        prompt = "\n".join(message.get("content", "") for message in messages)
        if "Architectural Growth Plan" in prompt:
            return json.dumps(
                {
                    "summary": "Offline coverage-led roadmap",
                    "directives": [
                        {
                            "name": name,
                            "domain_lobe": domain,
                            "inputs": inputs,
                            "expected_outputs": outputs,
                            "edge_cases": edges,
                            "rationale": rationale,
                        }
                        for name, domain, inputs, outputs, edges, rationale in (
                            (
                                "markdown_outline",
                                "text",
                                ["markdown"],
                                ["heading hierarchy and section summary"],
                                ["empty document", "malformed heading syntax"],
                                "Adds structured document navigation.",
                            ),
                            (
                                "csv_profile",
                                "data_science",
                                ["rows"],
                                ["column types, missing counts, row count"],
                                ["empty input", "ragged rows"],
                                "Makes tabular data inspection reusable.",
                            ),
                            (
                                "config_validate",
                                "automation",
                                ["config", "required_keys"],
                                ["valid flag", "missing keys"],
                                ["non-object input", "empty requirements"],
                                "Reduces configuration integration errors.",
                            ),
                        )
                    ],
                }
            )
        tools_text = prompt.partition("Available tools:\n")[2].partition("\nGoal:\n")
        try:
            tools = json.loads(tools_text[0])
        except (json.JSONDecodeError, IndexError):
            tools = []
        goal = tools_text[2]
        normalized = goal.lower()
        objects = LLMRouter._json_objects(goal)
        planned: list[dict[str, Any]] = []
        needs: list[str] = []
        for tool in tools if isinstance(tools, list) else []:
            name = tool.get("name", "")
            if name == "text_analyzer" and (
                ("analy" in normalized and "text" in normalized) or "word count" in normalized
            ):
                match = re.search(
                    r"\btext\s*[:=]\s*(?:'([^']*)'|\"([^\"]*)\"|([^\n]+))",
                    goal,
                    re.IGNORECASE,
                )
                text = next((value for value in match.groups() if value is not None), None) if match else None
                if text is not None:
                    planned.append(
                        {"id": name, "tool": name, "input": {"text": text.strip()}}
                    )
                else:
                    needs.append("text_analyzer needs the actual text after `text:`.")
            if name == "json_diff" and (
                "diff" in normalized or ("compare" in normalized and "json" in normalized)
            ):
                if len(objects) >= 2:
                    planned.append(
                        {
                            "id": name,
                            "tool": name,
                            "input": {"before": objects[0], "after": objects[1]},
                        }
                    )
                else:
                    needs.append("json_diff needs two JSON objects, before and after.")
        if planned:
            return json.dumps(
                {
                    "steps": planned,
                    "answer": "Executed the matching deterministic EvoCore tool(s).",
                }
            )
        if needs:
            return json.dumps(
                {
                    "steps": [],
                    "answer": "I matched existing abilities but need more input: " + " ".join(needs),
                    "needs_input": True,
                }
            )
        return json.dumps(
            {
                "steps": [],
                "answer": "No existing EvoCore ability matched this goal deterministically.",
                "missing_capability": "goal-specific ability coverage",
            }
        )

    @staticmethod
    def _json_objects(text: str) -> list[dict[str, Any]]:
        decoder = json.JSONDecoder()
        objects = []
        offset = 0
        while (start := text.find("{", offset)) >= 0:
            try:
                item, end = decoder.raw_decode(text[start:])
            except json.JSONDecodeError:
                offset = start + 1
                continue
            if isinstance(item, dict):
                objects.append(item)
            offset = start + end
        return objects
