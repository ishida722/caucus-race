"""`.caucus/` の変更をコミットする。"""

import subprocess
from pathlib import Path

from caucus_race.port.workspace import WorkspaceError


class GitStoreCommitter:
    """`.caucus/` 配下の変更だけをコミットする。作業ツリーの他の変更（実装中のコードなど）には触れない。

    caucus-race のデータの記録なので、利用者のリポジトリのコミットフック（lint など）は実行しない。
    """

    def __init__(self, repo_root: Path, store_dir: Path) -> None:
        self.repo_root = repo_root
        self.pathspec = str(store_dir.relative_to(repo_root))

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            ["git", "-C", str(self.repo_root), *args], capture_output=True, text=True, check=False
        )
        if check and proc.returncode != 0:
            raise WorkspaceError(f"git {' '.join(args)} に失敗しました: {proc.stderr.strip()}")
        return proc

    def __call__(self, message: str) -> None:
        self._git("add", "-A", "--", self.pathspec)
        if self._git("diff", "--cached", "--quiet", "--", self.pathspec, check=False).returncode == 0:
            return  # 内容が同じで差分がない
        self._git("commit", "-q", "--no-verify", "-m", message, "--", self.pathspec)
