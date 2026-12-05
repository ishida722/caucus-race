from pathlib import Path
from typing import Protocol


class PullRequests(Protocol):
    """ブランチを push して、プルリクエストを作る（既にあれば、その URL を返す）。"""

    def publish(self, repo: Path, branch: str, base: str, title: str, body: str) -> str: ...
