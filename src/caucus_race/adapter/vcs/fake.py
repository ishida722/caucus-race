"""テスト用。push も PR の作成も行わず、呼び出しを記録する。"""

from dataclasses import dataclass
from pathlib import Path

from caucus_race.port.workspace import WorkspaceError


@dataclass
class PublishedPullRequest:
    branch: str
    base: str
    title: str
    body: str


class RecordingPullRequests:
    def __init__(self, fail: bool = False) -> None:
        self.published: list[PublishedPullRequest] = []
        self.fail = fail

    def publish(self, repo: Path, branch: str, base: str, title: str, body: str) -> str:
        if self.fail:
            raise WorkspaceError("push できませんでした（テスト用の失敗）")
        self.published.append(PublishedPullRequest(branch, base, title, body))
        return f"https://example.com/pull/{branch}"
