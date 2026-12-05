"""caucus-race の設定と、データの置き場所。

- 共有するデータ（プロジェクト・スプリント・ストーリーなど）は、対象リポジトリの `.caucus/` に置き、
  git で管理する（store_dir）
- マシンごとの実行時の状態（ロック・ログ・計画ジョブ・通知の履歴・操作の記録）は、
  git で追跡されない `<git-dir>/caucus/` に置く（local_dir）
- 個人の設定（通知の送り先）は `~/.config/caucus/config.toml`（環境変数 CAUCUS_CONFIG で変更）に置く
"""

import os
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from caucus_race.domain.errors import DomainError

STORE_DIRNAME = ".caucus"


@dataclass(frozen=True)
class NotifyConfig:
    """`config.toml` の `[notify]`。"""

    # macOS のデスクトップ通知
    desktop: bool = False
    # 通知ごとに実行するコマンド。通知の内容を JSON で標準入力に渡す
    command: list[str] = field(default_factory=list)
    # Slack の Incoming Webhook の URL を入れた環境変数の名前（URL 自体はファイルに書かない）
    slack_webhook_env: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NotifyConfig:
        command = data.get("command", [])
        return cls(
            desktop=bool(data.get("desktop", False)),
            command=[command] if isinstance(command, str) else list(command),
            slack_webhook_env=data.get("slack_webhook_env"),
        )


def user_config_path() -> Path:
    default = Path.home() / ".config" / "caucus" / "config.toml"
    return Path(os.environ.get("CAUCUS_CONFIG", default)).expanduser()


def load_notify_config(path: Path) -> NotifyConfig:
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return NotifyConfig.from_dict(data.get("notify", {}))


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise DomainError(f"{cwd} は git リポジトリではありません。リポジトリの中で実行してください")
    return proc.stdout.strip()


@dataclass(frozen=True)
class Settings:
    # 対象リポジトリの作業ツリーのルート
    repo_root: Path
    # マシンごとの実行時の状態の置き場所（通常は <git-dir>/caucus）
    local_dir: Path
    notify: NotifyConfig = field(default_factory=NotifyConfig)

    @property
    def store_dir(self) -> Path:
        return self.repo_root / STORE_DIRNAME

    @property
    def log_dir(self) -> Path:
        return self.local_dir / "logs"

    @property
    def run_dir(self) -> Path:
        return self.local_dir / "run"

    @property
    def review_dir(self) -> Path:
        return self.local_dir / "reviews"

    @property
    def history_path(self) -> Path:
        return self.local_dir / "notifications.jsonl"

    @classmethod
    def discover(cls, cwd: Path | None = None) -> Settings:
        """カレントディレクトリを含む git リポジトリの設定を作る。"""
        here = (cwd or Path.cwd()).resolve()
        root = Path(_git(here, "rev-parse", "--show-toplevel"))
        git_dir = Path(_git(here, "rev-parse", "--absolute-git-dir"))
        return cls(
            repo_root=root, local_dir=git_dir / "caucus", notify=load_notify_config(user_config_path())
        )
