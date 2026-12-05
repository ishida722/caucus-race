import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from injector import Injector

from caucus_race.adapter.executor.fake import FakeExecutor
from caucus_race.adapter.notifier.console import RecordingNotifier
from caucus_race.container import AppModule
from caucus_race.settings import Settings
from tests.fakes import FakeAdaptersModule  # 既存のテストは tests.conftest から import している
from tests.mcp_planning_support import Env, GatedPlanner, P


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "tester")
    git(repo, "config", "user.email", "tester@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "README.md").write_text("target\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "init")
    return repo


@pytest.fixture
def notifier() -> RecordingNotifier:
    return RecordingNotifier()


@pytest.fixture
def executor() -> FakeExecutor:
    return FakeExecutor()


@pytest.fixture
def make_injector(tmp_path: Path, notifier: RecordingNotifier) -> Callable[[FakeExecutor], Injector]:
    settings = Settings(repo_root=tmp_path / "target", local_dir=tmp_path / "data")

    def make(executor: FakeExecutor) -> Injector:
        return Injector([AppModule(settings), FakeAdaptersModule(executor, notifier)])

    return make


@pytest.fixture
def injector(make_injector: Callable[[FakeExecutor], Injector], executor: FakeExecutor) -> Injector:
    return make_injector(executor)


# --- MCP の計画ツールのテスト（test_mcp_planning・test_mcp_server）で共有するフィクスチャ ---
# 同じ名前のフィクスチャを定義しているテストモジュールでは、そちらが優先される


@pytest.fixture
def planner() -> GatedPlanner:
    return GatedPlanner()


@pytest.fixture
def env(tmp_path: Path, git_repo: Path, planner: GatedPlanner) -> Iterator[Env]:
    e = Env(tmp_path, planner)
    e.projects.register(P, git_repo, max_stories_per_sprint=2, planner_config={"type": "claude"})
    yield e
    # 計画ジョブのスレッドとロックを残さない
    e.launcher.release()
    planner.gate.set()
    e.launcher.join()
