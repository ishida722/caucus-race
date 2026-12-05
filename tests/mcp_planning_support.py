"""MCP の計画ツールのテストで共有する部品（偽のプランナー・スレッドで動く起動器・テスト環境）。

フィクスチャ（env・planner）は tests/conftest.py にある。
"""

import os
import threading
from collections.abc import Callable
from pathlib import Path

from injector import Binder, Injector, InstanceProvider, Module

from caucus_race.adapter.executor.fake import FakeExecutor
from caucus_race.adapter.notifier.console import RecordingNotifier
from caucus_race.adapter.planner.fake import FakePlanner
from caucus_race.container import AppModule
from caucus_race.mcp.planning_tools import PlanningTools
from caucus_race.orchestrator import Orchestrator
from caucus_race.plan_job import PlanJobs, run_plan_job
from caucus_race.port.planner import (
    PlanningContext,
    SprintPlanDraft,
)
from caucus_race.port.repository import Repository
from caucus_race.settings import Settings
from caucus_race.usecase.ai_planning import AIPlanningService
from caucus_race.usecase.planning import PlanningService
from caucus_race.usecase.project import ProjectService
from caucus_race.usecase.review import ReviewService
from caucus_race.usecase.sprint import SprintService
from tests.fakes import FakeAdaptersModule

P = "demo"


class GatedPlanner(FakePlanner):
    """gate が開くまで計画を返さないプランナー（時間のかかる AI プランナーの代わり）。"""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.called = threading.Event()
        self.error: Exception | None = None

    def create_sprint_plan(self, context: PlanningContext) -> SprintPlanDraft:
        self.called.set()
        assert self.gate.wait(10), "テストが gate を開けませんでした"
        if self.error is not None:
            raise self.error
        return super().create_sprint_plan(context)


class ThreadLauncher:
    """別プロセスの代わりに、別スレッドで `caucus plan run` と同じ処理を行う。

    子プロセスと同じく、自分専用の Repository（別の Injector）を使い、ロックを持った記述子を引き継ぐ。
    `started=False` にすると、何もせずに終わる（結果を書く前に異常終了したプロセスの代わり）。
    `hold=True` にすると、計画を作らずにロックだけを持ち続ける（作成中のプロセスの代わり）。
    `release()` で手放す。
    """

    def __init__(self, make_child: Callable[[], Injector]) -> None:
        self.make_child = make_child
        self.threads: list[threading.Thread] = []
        self.started = True
        self.hold = False
        self.held: list[int] = []

    def __call__(self, argv: list[str], log_path: Path, lock_fd: int) -> None:
        if not self.started:
            return
        if self.hold:
            self.held.append(os.dup(lock_fd))
            return
        fd = os.dup(lock_fd)
        project = argv[-1]

        def run() -> None:
            try:
                child = self.make_child()
                run_plan_job(child.get(AIPlanningService), child.get(PlanJobs), project)
            finally:
                os.close(fd)

        thread = threading.Thread(target=run)
        thread.start()
        self.threads.append(thread)

    def join(self) -> None:
        for t in self.threads:
            t.join(10)

    def release(self) -> None:
        while self.held:
            os.close(self.held.pop())


class Env:
    def __init__(self, tmp_path: Path, planner: GatedPlanner) -> None:
        settings = Settings(repo_root=tmp_path / "target", local_dir=tmp_path / "data")
        notifier = RecordingNotifier()
        self.launcher = ThreadLauncher(self._make)
        self.jobs = PlanJobs(settings.run_dir, settings.log_dir, self.launcher)
        self._settings = settings
        self._notifier = notifier
        self._planner = planner
        # 子（計画ジョブ）とも共有し、テストからシナリオを差し替えられるようにする
        self.executor = FakeExecutor()
        injector = self._make()
        self.injector = injector
        self.tools = injector.get(PlanningTools)
        self.repo: Repository = injector.get(Repository)  # type: ignore[type-abstract]
        self.projects = injector.get(ProjectService)
        self.planning = injector.get(PlanningService)
        self.ai = injector.get(AIPlanningService)
        self.sprints = injector.get(SprintService)
        self.orchestrator = injector.get(Orchestrator)
        self.review = injector.get(ReviewService)

    def _make(self) -> Injector:
        jobs = self.jobs

        class JobsModule(Module):
            def configure(self, binder: Binder) -> None:
                binder.bind(PlanJobs, to=InstanceProvider(jobs))

        return Injector(
            [
                AppModule(self._settings),
                FakeAdaptersModule(self.executor, self._notifier, self._planner),
                JobsModule(),
            ]
        )
