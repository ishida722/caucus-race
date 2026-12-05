"""CLI のテスト。対象リポジトリの中で caucus を実行する。"""

import json
from pathlib import Path

import pytest
from injector import Injector
from typer.testing import CliRunner

from caucus_race.adapter.executor.fake import FakeExecutor
from caucus_race.adapter.notifier.console import RecordingNotifier
from caucus_race.adapter.vcs.fake import RecordingPullRequests
from caucus_race.cli import main as cli
from caucus_race.container import AppModule
from caucus_race.settings import Settings
from tests.conftest import git
from tests.fakes import FakeAdaptersModule

runner = CliRunner()


@pytest.fixture(autouse=True)
def in_repo(git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(git_repo)
    monkeypatch.setenv("CAUCUS_CONFIG", str(tmp_path / "no-config.toml"))
    cli.container.cache_clear()


def invoke(*args: str) -> str:
    result = runner.invoke(cli.app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def first_id(output: str) -> str:
    return output.split()[0]


def test_cli_walkthrough_with_local_approval(git_repo: Path) -> None:
    invoke("init", "demo", "--approval", "local")
    story = first_id(invoke("story", "add", "一覧画面", "-a", "一覧が表示される"))
    invoke("sprint", "new", "--goal", "一覧が見られる")
    invoke("sprint", "add", story)
    spike = first_id(invoke("spike", "add", story, "並び順は？", "-o", "新しい順", "-o", "古い順"))
    assert "要対応: スパイク回答 1 件, 計画の承認" in invoke("status")
    invoke("spike", "answer", spike, "新しい順")
    invoke("sprint", "approve")
    assert "review" in invoke("sprint", "start")
    assert (git_repo / ".caucus-fake" / f"{story}.md").exists()
    assert "一覧画面" in invoke("review", "show")
    invoke("feedback", "add", "件数も表示したい")
    invoke("review", "done")
    assert "件数も表示したい" in invoke("story", "list")


def test_cli_stores_data_in_repository_and_commits_each_operation(git_repo: Path) -> None:
    invoke("init", "demo")
    story = first_id(invoke("story", "add", "一覧画面"))

    data = json.loads((git_repo / "sprint" / "stories" / f"{story}.json").read_text())
    assert data["title"] == "一覧画面"
    project_files = list((git_repo / "sprint" / "projects").glob("*.json"))
    assert len(project_files) == 1
    project = json.loads(project_files[0].read_text())
    assert project["approval"] == "pr"  # caucus init の既定は PR での承認
    assert "repo_path" not in project  # マシンごとのパスは共有しない
    assert git(git_repo, "status", "--porcelain") == ""  # 操作ごとにコミット済み
    assert git(git_repo, "log", "-1", "--format=%s").startswith(f"caucus: story.added {story}")
    # このソフトを知らない人にも、何のディレクトリか分かる説明を置く
    readme = git_repo / "sprint" / "README.md"
    assert "スプリントの記録" in readme.read_text()
    assert git(git_repo, "ls-files", "sprint/README.md") == "sprint/README.md"
    # 実行時の状態は git で追跡しない場所に置く
    assert (git_repo / ".git" / "caucus" / "events.jsonl").exists()


def test_cli_project_option(git_repo: Path) -> None:
    result = runner.invoke(cli.app, ["story", "list"])
    assert result.exit_code != 0
    assert "caucus init" in str(result.exception)

    invoke("init", "web")
    invoke("init", "api")  # 1 つのリポジトリに複数のプロジェクトを置ける（モノレポ）
    result = runner.invoke(cli.app, ["story", "list"])
    assert "--project" in str(result.exception)
    story = first_id(invoke("story", "add", "ログイン", "-p", "api"))
    assert story in invoke("story", "list", "--project", "api")
    assert story not in invoke("story", "list", "--project", "web")


def test_cli_reports_domain_errors() -> None:
    invoke("init", "demo", "--approval", "local")
    result = runner.invoke(cli.app, ["sprint", "approve"])
    assert result.exit_code != 0


def test_cli_walkthrough_with_pr_approval(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """承認の方法が pr: 計画用ブランチで計画し、PR を作り、マージ（承認）してからベースブランチで開始する。"""
    pulls = RecordingPullRequests()
    injector = Injector(
        [
            AppModule(Settings(repo_root=git_repo, local_dir=tmp_path / "local")),
            FakeAdaptersModule(FakeExecutor(), RecordingNotifier(), pulls=pulls),
        ]
    )
    monkeypatch.setattr(cli, "container", lambda: injector)

    invoke("init", "demo")
    story = first_id(invoke("story", "add", "一覧画面"))
    invoke("sprint", "new", "--goal", "一覧が見られる")
    assert git(git_repo, "rev-parse", "--abbrev-ref", "HEAD") == "sprint/1-plan"
    invoke("sprint", "add", story)
    spike = first_id(invoke("spike", "add", story, "並び順は？"))
    assert "計画の確定（caucus plan submit）" in invoke("status")

    # PR のマージで承認するので、approve は使えない
    result = runner.invoke(cli.app, ["sprint", "approve"])
    assert "PR のマージ" in str(result.exception)

    output = invoke("plan", "submit")
    assert "https://example.com/pull/sprint/1-plan" in output
    assert pulls.published[-1].base == "main"
    assert "未解決のスパイク" in pulls.published[-1].body
    assert "計画の PR のマージ（承認）" in invoke("status")

    # 承認待ちの間もスパイクには回答でき、PR を更新する
    invoke("spike", "answer", spike, "新しい順")
    invoke("plan", "submit")
    assert "未解決のスパイク" not in pulls.published[-1].body

    # マージ前は開始できない
    result = runner.invoke(cli.app, ["sprint", "start"])
    assert "ベースブランチ" in str(result.exception)

    # 人間が PR をマージする（ここではローカルでマージする）
    git(git_repo, "switch", "main")
    git(git_repo, "merge", "--no-ff", "-m", "Merge plan", "sprint/1-plan")
    assert "スプリントの開始" in invoke("status")

    assert "review" in invoke("sprint", "start")
    assert git(git_repo, "rev-parse", "--abbrev-ref", "HEAD") == "sprint/1"
    # レビューの PR が作られる
    assert pulls.published[-1].branch == "sprint/1"
    assert "レビュー" in pulls.published[-1].body


def test_cli_init_refuses_sprint_directory_used_for_something_else(git_repo: Path) -> None:
    (git_repo / "sprint").mkdir()
    (git_repo / "sprint" / "planning.py").write_text("# アプリのコード\n")
    result = runner.invoke(cli.app, ["init", "demo"])
    assert result.exit_code != 0
    assert "別の用途で使われています" in str(result.exception)
