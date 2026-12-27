"""Execute labeled agent-goal issues and post grounded results."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from architect.agent import run_goal


def _api(token: str, method: str, url: str, payload: dict[str, Any] | None = None) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method=method,
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode()) if response.status != 204 else None


def process_open_goals(
    repo: str, token: str, *, config: str = "architect_config.yaml"
) -> list[int]:
    base = f"https://api.github.com/repos/{repo}"
    issues = _api(token, "GET", f"{base}/issues?state=open&labels=agent-goal&per_page=100")
    processed: list[int] = []
    for issue in issues:
        if "pull_request" in issue:
            continue
        number = issue["number"]
        try:
            result = run_goal(f"{issue['title']}\n\n{issue.get('body') or ''}", config)
            comment = result["answer"]
        except (ValueError, KeyError, OSError, urllib.error.URLError) as exc:
            comment = f"Architect could not complete this goal: {type(exc).__name__}: {exc}"
        _api(token, "POST", f"{base}/issues/{number}/comments", {"body": comment})
        _api(token, "PATCH", f"{base}/issues/{number}", {"state": "closed"})
        processed.append(number)
    return processed


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required")
    print(json.dumps({"processed_issues": process_open_goals(repo, token)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
