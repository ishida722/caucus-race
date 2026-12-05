"""PR #1 のレビューへの対応のテスト。

- MCP のツールは専用のワーカー 1 本で実行し、時間のかかる処理の間もイベントループを止めない
- AI による計画の作成と見直しは、同じプロジェクトでは 1 つずつ実行する（planning_lock）
"""

import fcntl
import os
import threading
import time
from pathlib import Path

import anyio
import pytest

from caucus_race.domain.entities import Task
from caucus_race.domain.errors import DomainError
from caucus_race.domain.status import StoryStatus
from caucus_race.mcp.server import as_tool
from caucus_race.plan_job import file_stem, planning_lock, refine_story
from caucus_race.port.planner import (
    PlannedStoryDraft,
    PlannerError,
    SprintPlanDraft,
    StoryRefinementDraft,
    TaskDraft,
)
from caucus_race.usecase.project import BacklogService
from tests.mcp_planning_support import Env, GatedPlanner, P

# --- MCP のツールの実行 ---


def test_tool_runs_off_the_event_loop_one_at_a_time() -> None:
    """時間のかかるツールの実行中も、イベントループは他の処理を進められる。ツール同士は並行しない。"""
    release = threading.Event()
    running = 0
    max_running = 0
    lock = threading.Lock()

    def slow(name: str) -> str:
        nonlocal running, max_running
        with lock:
            running += 1
            max_running = max(max_running, running)
        release.wait(5)
        with lock:
            running -= 1
        return name

    tool = as_tool(slow, anyio.CapacityLimiter(1))
    results: list[str] = []
    ticks = 0

    async def main() -> None:
        nonlocal ticks

        async def call(name: str) -> None:
            results.append(await tool(name))

        async with anyio.create_task_group() as tg:
            tg.start_soon(call, "a")
            tg.start_soon(call, "b")
            # ツールが止まっている間も、イベントループ上の処理（ping への応答などの代わり）が進む
            for _ in range(5):
                await anyio.sleep(0.02)
                ticks += 1
            release.set()

    anyio.run(main)
    assert ticks == 5
    assert sorted(results) == ["a", "b"]
    assert max_running == 1


def test_tool_errors_still_become_tool_results() -> None:
    def fail() -> str:
        raise DomainError("ルール違反です")

    result = anyio.run(as_tool(fail, anyio.CapacityLimiter(1)))
    assert result.is_error
    assert result.content[0].text == "ルール違反です"


# --- 計画の作成と見直しの排他 ---


def is_locked(run_dir: Path, project: str) -> bool:
    """planning_lock が他から保持されているか（ロックファイルを別に開いて確かめる）。"""
    path = run_dir / f"{file_stem(project)}.planning.lock"
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def test_planning_lock_waits_for_the_holder(tmp_path: Path) -> None:
    held = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def holder() -> None:
        with planning_lock(tmp_path, P):
            held.set()
            release.wait(5)
            order.append("holder")

    def waiter() -> None:
        with planning_lock(tmp_path, P):
            order.append("waiter")

    t1 = threading.Thread(target=holder)
    t1.start()
    assert held.wait(5)
    t2 = threading.Thread(target=waiter)
    t2.start()
    time.sleep(0.2)
    assert order == []  # 先の処理が終わるまで待っている
    release.set()
    t1.join(5)
    t2.join(5)
    assert order == ["holder", "waiter"]
    # 別のプロジェクトは待たない
    with planning_lock(tmp_path, "other"):
        pass


def test_refine_waits_for_running_plan_job(env: Env, planner: GatedPlanner) -> None:
    """スパイク回答の直後に計画の作成が始まっても、見直しと計画が同じストーリーを並行して書き換えない。"""
    run_dir = env.jobs.run_dir
    story = env.injector.get(BacklogService).add_story(P, "A")
    planner.plans.append(
        SprintPlanDraft(
            goal="A が動く",
            stories=[PlannedStoryDraft(story_id=story.id, title="", tasks=[TaskDraft(title="計画のタスク")])],
        )
    )
    planner.refinements.append(StoryRefinementDraft(tasks=[TaskDraft(title="見直しのタスク")]))

    env.tools.plan_sprint(P)  # 計画ジョブ（別スレッド）がロックを取り、gate で止まる
    assert planner.called.wait(5)
    assert is_locked(run_dir, P)

    refined = threading.Event()

    def refine() -> None:
        refine_story(env.ai, run_dir, story.id)
        refined.set()

    t = threading.Thread(target=refine)
    t.start()
    time.sleep(0.2)
    assert not refined.is_set()  # 計画の作成が終わるのを待っている
    assert planner.refined == []

    planner.gate.set()
    env.launcher.join()
    t.join(5)
    assert refined.is_set()
    # 見直しは計画の反映後の状態を読んで行われた
    assert planner.refined[0].status == StoryStatus.PLANNED
    assert [t.title for t in env.repo.query(Task, story_id=story.id)] == ["見直しのタスク"]
    assert not is_locked(run_dir, P)


@pytest.mark.parametrize("fails", [False, True])
def test_plan_job_releases_lock_when_done(env: Env, planner: GatedPlanner, fails: bool) -> None:
    story = env.injector.get(BacklogService).add_story(P, "A")
    if fails:
        planner.error = PlannerError("失敗")
    else:
        planner.plans.append(
            SprintPlanDraft(goal="g", stories=[PlannedStoryDraft(story_id=story.id, title="")])
        )
    env.tools.plan_sprint(P)
    planner.gate.set()
    env.launcher.join()
    assert not is_locked(env.jobs.run_dir, P)
