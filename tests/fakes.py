"""テストで本物の代わりに差し込む部品。"""

from injector import Binder, InstanceProvider, Module

from caucus_race.adapter.executor.fake import FakeExecutor, SingleExecutorFactory
from caucus_race.adapter.notifier.console import RecordingNotifier
from caucus_race.adapter.planner.fake import FakePlanner, SinglePlannerFactory
from caucus_race.adapter.vcs.fake import RecordingPullRequests
from caucus_race.port.executor import ExecutorFactory
from caucus_race.port.notifier import Notifier
from caucus_race.port.planner import PlannerFactory
from caucus_race.port.pull_request import PullRequests


class FakeAdaptersModule(Module):
    def __init__(
        self,
        executor: FakeExecutor,
        notifier: RecordingNotifier,
        planner: FakePlanner | None = None,
        pulls: RecordingPullRequests | None = None,
    ) -> None:
        self.executor = executor
        self.notifier = notifier
        self.planner = planner
        # push も PR の作成もしない（テストでは記録だけする）
        self.pulls = pulls or RecordingPullRequests()

    def configure(self, binder: Binder) -> None:
        binder.bind(ExecutorFactory, to=InstanceProvider(SingleExecutorFactory(self.executor)))  # type: ignore[type-abstract]
        binder.bind(Notifier, to=InstanceProvider(self.notifier))  # type: ignore[type-abstract]
        binder.bind(PullRequests, to=InstanceProvider(self.pulls))  # type: ignore[type-abstract]
        if self.planner is not None:
            binder.bind(PlannerFactory, to=InstanceProvider(SinglePlannerFactory(self.planner)))  # type: ignore[type-abstract]
