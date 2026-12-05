"""データをリポジトリの .caucus/ に置く仕組みと、PR のマージによる計画の承認のテスト。"""

import json
import re
from pathlib import Path

import pytest
from injector import Injector

from caucus_race.adapter.executor.fake import FakeExecutor
from caucus_race.adapter.notifier.console import RecordingNotifier
from caucus_race.adapter.persistence.files import FileRepository
from caucus_race.adapter.persistence.git_commit import GitStoreCommitter
from caucus_race.adapter.planner.fake import FakePlanner
from caucus_race.adapter.vcs.fake import RecordingPullRequests
from caucus_race.container import AppModule
from caucus_race.domain.entities import Event, Project, Sprint, Story
from caucus_race.domain.errors import DomainError, InvalidTransitionError
from caucus_race.domain.ids import ALPHABET, ID_LENGTH
from caucus_race.domain.status import SprintStatus, StoryStatus
from caucus_race.port.planner import PlannedStoryDraft, PlannerError, SprintPlanDraft
from caucus_race.settings import Settings
from caucus_race.usecase.ai_planning import AIPlanningService
from tests.conftest import git
from tests.fakes import FakeAdaptersModule
from tests.test_sprint_flow import App

P = "demo"


def commit_count(repo: Path) -> int:
    return int(git(repo, "rev-list", "--count", "HEAD"))


@pytest.fixture
def store(git_repo: Path, tmp_path: Path) -> FileRepository:
    return FileRepository(
        git_repo / ".caucus",
        tmp_path / "local",
        git_repo,
        committer=GitStoreCommitter(git_repo, git_repo / ".caucus"),
    )


def project(repo: FileRepository, git_repo: Path) -> Project:
    return repo.add(Project(id=repo.next_id(Project), name=P, repo_path=git_repo))


# --- FileRepository ---


def test_ids_are_random_and_distinct(store: FileRepository) -> None:
    ids = {store.next_id(Story) for _ in range(200)}
    assert len(ids) == 200
    for i in ids:
        assert re.fullmatch(rf"ST-[{ALPHABET}]{{{ID_LENGTH}}}", i)


def test_each_transaction_is_one_commit_of_store_files_only(store: FileRepository, git_repo: Path) -> None:
    p = project(store, git_repo)
    (git_repo / "work.py").write_text("print('作業中')\n")  # 実装中のコード（コミットしてはいけない）
    before = commit_count(git_repo)

    with store.transaction():
        for title in ("A", "B"):
            store.add(Story(id=store.next_id(Story), project_id=p.id, title=title))
            store.add(
                Event(id=store.next_id(Event), actor="human", entity_type="Story", entity_id="x", kind="k")
            )

    assert commit_count(git_repo) == before + 1
    changed = git(git_repo, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert all(path.startswith(".caucus/stories/") for path in changed) and len(changed) == 2
    assert git(git_repo, "status", "--porcelain") == "?? work.py"
    # 操作の記録は共有しない（コミットせず、ローカルに追記する）
    assert len(store.query(Event)) == 2
    assert not (git_repo / ".caucus" / "events.jsonl").exists()


def test_transaction_reads_its_own_writes_and_discards_on_error(
    store: FileRepository, git_repo: Path
) -> None:
    p = project(store, git_repo)
    before = commit_count(git_repo)
    with pytest.raises(RuntimeError), store.transaction():
        story = store.add(Story(id=store.next_id(Story), project_id=p.id, title="A"))
        assert store.get(Story, story.id).title == "A"
        assert [s.id for s in store.query(Story, project_id=p.id)] == [story.id]
        raise RuntimeError("中断")
    assert store.query(Story) == []
    assert commit_count(git_repo) == before
    assert not (git_repo / ".caucus" / "stories").exists()


def test_files_are_json_and_machine_specific_path_is_not_stored(
    store: FileRepository, git_repo: Path
) -> None:
    p = project(store, git_repo)
    data = json.loads((git_repo / ".caucus" / "projects" / f"{p.id}.json").read_text())
    assert data["name"] == P and "repo_path" not in data
    # 読み込むときに、このマシンのパスを設定する
    assert store.get(Project, p.id).repo_path == git_repo


def test_query_filters_and_orders_by_creation(store: FileRepository, git_repo: Path) -> None:
    p = project(store, git_repo)
    a = store.add(Story(id=store.next_id(Story), project_id=p.id, title="A"))
    b = store.add(Story(id=store.next_id(Story), project_id=p.id, title="B", status=StoryStatus.PLANNED))
    assert [s.id for s in store.query(Story)] == [a.id, b.id]
    assert [s.id for s in store.query(Story, status=StoryStatus.PLANNED)] == [b.id]
    assert [s.id for s in store.query(Story, id=[a.id])] == [a.id]
    assert store.query(Story, sprint_id=None) == store.query(Story)
    store.delete(Story, a.id)
    assert [s.id for s in store.query(Story)] == [b.id]
    assert store.find(Story, "../projects/x") is None


def test_data_follows_the_checked_out_branch(store: FileRepository, git_repo: Path) -> None:
    p = project(store, git_repo)
    git(git_repo, "switch", "-c", "feature")
    story = store.add(Story(id=store.next_id(Story), project_id=p.id, title="ブランチでの起票"))
    git(git_repo, "switch", "main")
    assert store.find(Story, story.id) is None
    git(git_repo, "switch", "feature")
    assert store.get(Story, story.id).title == "ブランチでの起票"


# --- PR のマージによる計画の承認 ---


class PrApp(App):
    def __init__(self, injector: Injector) -> None:
        super().__init__(injector)
        self.ai = injector.get(AIPlanningService)


@pytest.fixture
def pulls() -> RecordingPullRequests:
    return RecordingPullRequests()


@pytest.fixture
def planner() -> FakePlanner:
    return FakePlanner()


@pytest.fixture
def app(git_repo: Path, tmp_path: Path, pulls: RecordingPullRequests, planner: FakePlanner) -> PrApp:
    injector = Injector(
        [
            AppModule(Settings(repo_root=git_repo, local_dir=tmp_path / "local")),
            FakeAdaptersModule(FakeExecutor(), RecordingNotifier(), planner, pulls),
        ]
    )
    a = PrApp(injector)
    a.projects.register(P, git_repo, approval="pr", planner_config={"type": "claude"})
    return a


def branch(repo: Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD")


def merge_plan(repo: Path, number: int = 1) -> None:
    """人間が計画の PR をマージする代わりに、ローカルでマージする。"""
    git(repo, "switch", "main")
    git(repo, "merge", "--no-ff", "-m", "Merge plan", f"caucus/plan-{number}")


def test_pr_flow_plans_on_branch_and_starts_after_merge(
    app: PrApp, git_repo: Path, pulls: RecordingPullRequests
) -> None:
    story = app.backlog.add_story(P, "一覧画面")
    sprint = app.planning.new_sprint(P, "一覧が見られる")
    assert (sprint.plan_branch, branch(git_repo)) == ("caucus/plan-1", "caucus/plan-1")
    app.planning.add_story(P, story.id)

    with pytest.raises(DomainError, match="PR のマージ"):
        app.planning.approve(P)

    submitted, url = app.planning.submit(P)
    assert submitted.status == SprintStatus.APPROVED
    assert url.endswith("caucus/plan-1")
    assert (pulls.published[-1].branch, pulls.published[-1].base) == ("caucus/plan-1", "main")
    assert "一覧画面" in pulls.published[-1].body

    # マージ前（計画用ブランチの上）は開始できない
    with pytest.raises(DomainError, match="ベースブランチ"):
        app.sprints.start(P)
    # マージ前のベースブランチには、計画そのものが見えない
    git(git_repo, "switch", "main")
    assert app.repo.query(Sprint) == []
    git(git_repo, "switch", "caucus/plan-1")

    merge_plan(git_repo)
    # 承認後（ベースブランチの上）は計画を変更できない
    with pytest.raises(InvalidTransitionError, match="caucus/plan-1 ブランチで変更"):
        app.planning.reject(P, "やっぱり変えたい")

    sprint = app.start_and_run()
    assert sprint.status == SprintStatus.REVIEW
    assert pulls.published[-1].branch == "caucus/sprint-1"

    app.review.close(P)
    assert pulls.published[-1].branch == "caucus/sprint-1"  # 終了の記録もレビューの PR に載せる
    assert app.repo.get(Sprint, sprint.id).status == SprintStatus.CLOSED


def test_pr_flow_planning_must_start_on_base_branch(app: PrApp, git_repo: Path) -> None:
    git(git_repo, "switch", "-c", "feature")
    with pytest.raises(DomainError, match="ベースブランチ（main）で始めて"):
        app.planning.new_sprint(P, "ゴール")
    assert app.repo.query(Sprint) == []


def test_pr_flow_ai_plan_failure_leaves_no_branch(app: PrApp, git_repo: Path, planner: FakePlanner) -> None:
    planner.plans.append(
        SprintPlanDraft(goal="g", stories=[PlannedStoryDraft(story_id="ST-nothing", title="")])
    )
    with pytest.raises(PlannerError):
        app.ai.plan(P)
    assert branch(git_repo) == "main"
    assert "caucus/plan-1" not in git(git_repo, "branch", "--format=%(refname:short)").split()
    assert app.repo.query(Sprint) == []

    # やり直せる
    story = app.backlog.add_story(P, "A")
    planner.plans.append(SprintPlanDraft(goal="g", stories=[PlannedStoryDraft(story_id=story.id, title="")]))
    sprint = app.ai.plan(P)
    assert (sprint.plan_branch, branch(git_repo)) == ("caucus/plan-1", "caucus/plan-1")


def test_pr_flow_review_pr_failure_does_not_stop_the_sprint(
    app: PrApp, git_repo: Path, pulls: RecordingPullRequests
) -> None:
    story = app.backlog.add_story(P, "A")
    app.planning.new_sprint(P, "g")
    app.planning.add_story(P, story.id)
    app.planning.submit(P)
    merge_plan(git_repo)
    pulls.fail = True
    assert app.start_and_run().status == SprintStatus.REVIEW
