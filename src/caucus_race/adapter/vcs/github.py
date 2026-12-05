"""GitHub のプルリクエスト（git push と gh コマンド）。"""

import subprocess
from pathlib import Path

from caucus_race.port.workspace import WorkspaceError


def _run(cwd: Path, *argv: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv), cwd=cwd, input=input_text, capture_output=True, text=True, check=False
        )
    except FileNotFoundError as e:
        raise WorkspaceError(f"{argv[0]} が見つかりません") from e


class GitHubPullRequests:
    def __init__(self, remote: str = "origin") -> None:
        self.remote = remote

    def publish(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        push = _run(repo, "git", "push", self.remote, f"{branch}:{branch}")
        if push.returncode != 0:
            raise WorkspaceError(f"{branch} を push できませんでした: {push.stderr.strip()}")
        existing = _run(
            repo, "gh", "pr", "view", branch, "--json", "url,state", "--jq", 'select(.state == "OPEN") | .url'
        )
        if existing.returncode == 0 and existing.stdout.strip():
            return existing.stdout.strip()
        created = _run(
            repo,
            "gh",
            "pr",
            "create",
            "--base",
            base,
            "--head",
            branch,
            "--title",
            title,
            "--body-file",
            "-",
            input_text=body,
        )
        if created.returncode != 0:
            raise WorkspaceError(f"プルリクエストを作成できませんでした: {created.stderr.strip()}")
        return created.stdout.strip().splitlines()[-1]
