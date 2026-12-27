# EvoArchitect

EvoArchitect is an offline-capable Scientist-Architect wrapper for
[EvoCore](https://github.com/shivamxjoshi/EvoCore). It syncs EvoCore's public
ability registry, plans tool-based tasks, records capability gaps, and produces
a three-item architectural roadmap. It does not modify EvoCore directly.

## Quick start

```bash
python -m pip install -r requirements.txt
python evo_agent.py "Compare these JSON objects: before {\"color\":\"blue\"}; after {\"color\":\"green\"}"
python -m architect.scientist
```

Without provider keys, the router uses deterministic offline behavior and
continues to record gaps and roadmap directives. Set any of these environment
variables to enable the ordered cloud failover chain:

1. `GEMINI_API_KEY` — Google AI Studio OpenAI-compatible endpoint.
2. `OPENROUTER_API_KEY` — OpenRouter, choosing a model marked `:free` when its
   model catalog is reachable.
3. `GROQ_API_KEY` — Groq's OpenAI-compatible endpoint.
4. `OLLAMA_BASE_URL` — optional OpenAI-compatible Ollama endpoint; defaults to
   `http://localhost:11434/v1/chat/completions`.
5. Deterministic local planner — no key or network required.

Provider responses are recorded in `metrics/router_telemetry.json`; secrets and
prompts are not recorded. Retry count and timeout are configurable in
`architect_config.yaml`.

## EvoCore abilities

`architect.tool_bridge.ToolBridge` reads `abilities/registry.json` from a local
checkout (`EVOCORE_PATH` or the configured sibling path) or the configured raw
GitHub base. It reads a same-named Python module for each registered ability,
derives a JSON input schema from its registry example, and supports the
EvoCore `run(payload)` convention. Plans can chain steps using references such
as `{"$ref":"steps.first.output"}`.

Module loading applies a strict import allowlist, rejects dynamic execution and
file/process/network-oriented builtins, and evaluates source with a reduced
builtin set. This is a risk-reduction guard, **not a hardened Python sandbox**:
only point EvoArchitect at EvoCore source you trust. Registry/module updates are
remote code changes and should be reviewed in EvoCore before use.

Agent goal gaps are appended to `strategy/requested_abilities.json`; local
invocation counters are stored in `metrics/self_use.json`. The Scientist reads
the registry, self-use counters, and EvoCore's `metrics/healed_errors.json`
when available, then writes `strategy/roadmap.json`.

## Autonomous dispatch

Without `EVOCORE_PAT`, roadmap items are saved to
`strategy/pending_directives.json`. With a fine-grained token that can dispatch
the EvoCore workflow (and create issues for fallback), the Scientist tries
`parallel_evolution.yml` with each `target_ability`; if dispatch fails, it
opens a labeled `architect-directive` issue instead. Store this as a repository
Actions secret named `EVOCORE_PAT`; never put tokens in configuration files.

The `architect_loop.yml` workflow runs every two hours, on manual dispatch, and
for issue-open/label events. It syncs state, runs the Scientist, processes open
issues labeled `agent-goal`, posts the executed result, closes those issues,
commits changed state to `main`, and deploys `web/` to GitHub Pages. Configure
GitHub Pages to use **GitHub Actions**. Add optional model keys as repository
Actions secrets; configure Ollama with the `OLLAMA_BASE_URL` Actions variable
if a runner can reach the endpoint.

The control room's browser planner sends its goal directly to Google AI Studio
only when the user supplies a key. The key stays in that browser's
`localStorage` and is not sent to EvoArchitect. The issue-directive button
opens a prefilled `agent-goal` issue for cloud execution.

## Verification

```bash
ruff check .
pytest
node --check web/app.js
```

All unit tests use local fixtures and stubbed provider responses; they do not
call GitHub, EvoCore, or model APIs.
