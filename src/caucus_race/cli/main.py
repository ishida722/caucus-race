import logging
import signal
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from injector import Injector

from caucus_race.adapter.notifier.channels import HistoryNotifier
from caucus_race.container import build_injector
from caucus_race.domain.entities import Feedback, Project, Spike, Story, Task
from caucus_race.domain.errors import DomainError
from caucus_race.domain.status import Author, SpikeStatus, SprintStatus
from caucus_race.orchestrator import Orchestrator
from caucus_race.plan_job import PlanJobs, planning_lock, refine_story, run_plan_job
from caucus_race.port.notifier import HumanActionRequired, Notifier
from caucus_race.port.planner import PlannerError
from caucus_race.port.repository import Repository
from caucus_race.port.workspace import Workspace, WorkspaceError
from caucus_race.runner import BackgroundRunner, RunLock
from caucus_race.settings import Settings
from caucus_race.usecase.ai_planning import AIPlanningService
from caucus_race.usecase.common import (
    latest_sprint,
    open_spikes,
    project_by_name,
    require_open_sprint,
    sprint_stories,
    story_to_refine,
)
from caucus_race.usecase.planning import PlanningService
from caucus_race.usecase.project import BacklogService, ProjectService
from caucus_race.usecase.review import RetroService, ReviewService
from caucus_race.usecase.sprint import SprintService

app = typer.Typer(no_args_is_help=True, help="AI エージェントによるスプリント開発のオーケストレーター")
project_app = typer.Typer(no_args_is_help=True, help="プロジェクト")
story_app = typer.Typer(no_args_is_help=True, help="ストーリー（バックログ）")
sprint_app = typer.Typer(no_args_is_help=True, help="スプリント")
task_app = typer.Typer(no_args_is_help=True, help="タスク")
spike_app = typer.Typer(no_args_is_help=True, help="スパイク")
review_app = typer.Typer(no_args_is_help=True, help="スプリントレビュー")
feedback_app = typer.Typer(no_args_is_help=True, help="フィードバック")
retro_app = typer.Typer(no_args_is_help=True, help="レトロスペクティブ")
plan_app = typer.Typer(no_args_is_help=True, help="AI プランナー")
for sub, name in [
    (project_app, "project"),
    (story_app, "story"),
    (sprint_app, "sprint"),
    (task_app, "task"),
    (spike_app, "spike"),
    (review_app, "review"),
    (feedback_app, "feedback"),
    (retro_app, "retro"),
    (plan_app, "plan"),
]:
    app.add_typer(sub, name=name)


@cache
def container() -> Injector:
    return build_injector()


def get[T](cls: type[T]) -> T:
    return container().get(cls)


def repo() -> Repository:
    return get(Repository)  # type: ignore[type-abstract]


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"
    )
    try:
        app()
    except (DomainError, WorkspaceError, PlannerError) as e:
        typer.secho(f"エラー: {e}", fg=typer.colors.RED, err=True)
        raise SystemExit(1) from e


ProjectOpt = Annotated[
    str | None,
    typer.Option("--project", "-p", help="プロジェクト名（リポジトリにプロジェクトが 1 つなら省略できる）"),
]


def _project(name: str | None) -> str:
    """操作の対象のプロジェクト名。省略されたら、このリポジトリのただ 1 つのプロジェクトを使う。"""
    if name is not None:
        return name
    projects = repo().query(Project)
    if not projects:
        raise DomainError("このリポジトリにはプロジェクトがありません。caucus init で作成してください")
    if len(projects) > 1:
        names = ", ".join(p.name for p in projects)
        raise DomainError(f"プロジェクトが複数あります（{names}）。--project で指定してください")
    return projects[0].name


def _story_line(story: Story) -> str:
    return f"{story.id:<7} [{story.status:<9}] {story.title}"


# --- project ---


ExecutorOpt = Annotated[str | None, typer.Option("--executor", help="実行器の種類（fake / vuoi）")]
WorkflowOpt = Annotated[str | None, typer.Option("--workflow", help="vuoi のワークフロー名（既定 dev）")]
TestCommandOpt = Annotated[
    list[str] | None, typer.Option("--test-command", help="vuoi に渡すテストコマンド（複数可）")
]

PlannerOpt = Annotated[str | None, typer.Option("--planner", help="プランナーの種類（manual / claude）")]
ModelOpt = Annotated[str | None, typer.Option("--model", help="プランナーが使う Claude のモデル")]


def _planner_config(planner: str | None, model: str | None) -> dict[str, Any]:
    config: dict[str, Any] = {}
    if planner is not None:
        config["type"] = planner
    if model is not None:
        config["model"] = model
    return config


def _executor_config(
    executor: str | None, workflow: str | None, test_commands: list[str] | None
) -> dict[str, Any]:
    config: dict[str, Any] = {}
    if executor is not None:
        config["type"] = executor
    if workflow is not None:
        config["workflow"] = workflow
    if test_commands:
        config["test_commands"] = test_commands
    return config


ApprovalOpt = Annotated[
    str | None,
    typer.Option(
        "--approval", help="計画の承認の方法（pr: 計画の PR をマージする / local: caucus sprint approve）"
    ),
]


def _approval(value: str | None) -> Literal["pr", "local"] | None:
    if value is None:
        return None
    if value not in ("pr", "local"):
        raise DomainError("--approval には pr か local を指定してください")
    return value  # type: ignore[return-value]


@app.command("init")
def init(
    name: Annotated[
        str | None, typer.Argument(help="プロジェクト名（既定はリポジトリのディレクトリ名）")
    ] = None,
    description: Annotated[str, typer.Option("--description", "-d")] = "",
    base_branch: Annotated[str, typer.Option("--base")] = "main",
    max_stories: Annotated[int, typer.Option("--max-stories")] = 5,
    approval: ApprovalOpt = "pr",
    executor: ExecutorOpt = "fake",
    workflow: WorkflowOpt = None,
    test_commands: TestCommandOpt = None,
    planner: PlannerOpt = "manual",
    model: ModelOpt = None,
) -> None:
    """このリポジトリでプロジェクトを始める。データは sprint/ に置き、コミットする。"""
    settings = get(Settings)
    root = settings.repo_root
    store = settings.store_dir
    if store.exists() and not (store / "README.md").exists() and not (store / "projects").is_dir():
        raise DomainError(
            f"{store} は別の用途で使われています。caucus-race はこのディレクトリにデータを置きます"
        )
    project = get(ProjectService).register(
        name or root.name,
        root,
        description=description,
        base_branch=base_branch,
        max_stories_per_sprint=max_stories,
        executor_config=_executor_config(executor, workflow, test_commands),
        planner_config=_planner_config(planner, model),
        approval=_approval(approval) or "pr",
    )
    typer.echo(f"{project.name} を作成しました（{store}、承認の方法: {project.approval}）")


@project_app.command("set")
def project_set(
    name: ProjectOpt = None,
    description: Annotated[str | None, typer.Option("--description", "-d")] = None,
    base_branch: Annotated[str | None, typer.Option("--base")] = None,
    max_stories: Annotated[int | None, typer.Option("--max-stories")] = None,
    executor: ExecutorOpt = None,
    workflow: WorkflowOpt = None,
    test_commands: TestCommandOpt = None,
    planner: PlannerOpt = None,
    model: ModelOpt = None,
    approval: ApprovalOpt = None,
) -> None:
    """プロジェクトの設定を変更する。指定した項目だけを更新する。"""
    project = get(ProjectService).configure(
        _project(name),
        approval=_approval(approval),
        description=description,
        base_branch=base_branch,
        max_stories_per_sprint=max_stories,
        executor_config=_executor_config(executor, workflow, test_commands),
        planner_config=_planner_config(planner, model),
    )
    typer.echo(
        f"{project.name} を更新しました: base={project.base_branch} approval={project.approval} "
        f"executor={project.executor_config} planner={project.planner_config}"
    )


@project_app.command("list")
def project_list() -> None:
    """このリポジトリのプロジェクトを一覧する。"""
    for p in get(ProjectService).list_projects():
        sprint = latest_sprint(repo(), p)
        state = f"sprint #{sprint.number} {sprint.status}" if sprint else "スプリントなし"
        typer.echo(f"{p.name:<20} {state:<24} 承認: {p.approval}")


# --- story ---


@story_app.command("add")
def story_add(
    title: str,
    description: Annotated[str, typer.Option("--description", "-d")] = "",
    criteria: Annotated[
        list[str] | None, typer.Option("--criteria", "-a", help="受け入れ条件（複数可）")
    ] = None,
    project: ProjectOpt = None,
) -> None:
    """バックログにストーリーを追加する。"""
    project = _project(project)
    story = get(BacklogService).add_story(
        project, title, description=description, acceptance_criteria=criteria or []
    )
    typer.echo(f"{story.id} を追加しました")


@story_app.command("list")
def story_list(
    project: ProjectOpt = None,
) -> None:
    """バックログを一覧する。"""
    project = _project(project)
    for story in get(BacklogService).backlog(project):
        typer.echo(_story_line(story))


@story_app.command("show")
def story_show(story_id: str) -> None:
    """ストーリーの詳細を表示する。"""
    r = repo()
    story = r.get(Story, story_id)
    typer.echo(_story_line(story))
    typer.echo(f"起票元: {story.source}" + (f"（{story.source_ref}）" if story.source_ref else ""))
    if story.description:
        typer.echo(f"\n{story.description}")
    sections = [
        ("受け入れ条件", story.acceptance_criteria),
        ("決定事項", story.decisions),
        ("タスク", [f"{t.id} [{t.status}] {t.title}" for t in r.query(Task, story_id=story.id)]),
        ("スパイク", [f"{s.id} [{s.status}] {s.question}" for s in r.query(Spike, story_id=story.id)]),
        ("コミット", story.commits),
    ]
    for title, items in sections:
        if items:
            typer.echo(f"\n{title}:")
            for item in items:
                typer.echo(f"  - {item}")
    if story.wip_branch:
        typer.echo(f"\n途中の変更: {story.wip_branch}")
    if story.result:
        typer.echo(f"\n実行結果: {story.result.status} {story.result.summary}")
        for label, value in [("中断理由", story.result.blocked_reason), ("エラー", story.result.error)]:
            if value:
                typer.echo(f"{label}: {value}")


# --- sprint ---


@sprint_app.command("new")
def sprint_new(
    goal: Annotated[str, typer.Option("--goal", "-g")],
    project: ProjectOpt = None,
) -> None:
    """スプリントを作成する（planning）。"""
    project = _project(project)
    sprint = get(PlanningService).new_sprint(project, goal)
    typer.echo(f"スプリント #{sprint.number} を作成しました")


@sprint_app.command("add")
def sprint_add(
    story_ids: list[str],
    project: ProjectOpt = None,
) -> None:
    """バックログのストーリーをスプリントに追加する。"""
    project = _project(project)
    for story_id in story_ids:
        get(PlanningService).add_story(project, story_id)
        typer.echo(f"{story_id} を追加しました")


@sprint_app.command("remove")
def sprint_remove(
    story_ids: list[str],
    project: ProjectOpt = None,
) -> None:
    """ストーリーをスプリントから外し、バックログに戻す。"""
    project = _project(project)
    for story_id in story_ids:
        get(PlanningService).remove_story(project, story_id)
        typer.echo(f"{story_id} をバックログに戻しました")


@sprint_app.command("show")
def sprint_show(
    project: ProjectOpt = None,
) -> None:
    """進行中のスプリントを表示する。"""
    project = _project(project)
    r = repo()
    sprint = require_open_sprint(r, project_by_name(r, project))
    stories = sprint_stories(r, sprint)
    typer.echo(f"スプリント #{sprint.number} [{sprint.status}] {sprint.goal}")
    if sprint.branch:
        typer.echo(f"ブランチ: {sprint.branch}")
    if sprint.plan_branch:
        typer.echo(f"計画用ブランチ: {sprint.plan_branch}")
    if sprint.plan_comment:
        typer.echo(f"差し戻しコメント: {sprint.plan_comment}")
    for story in stories:
        typer.echo(_story_line(story))
    spikes = open_spikes(r, stories)
    if spikes:
        typer.echo(f"\n未解決のスパイク: {len(spikes)} 件（caucus spike list）")


@sprint_app.command("approve")
def sprint_approve(
    start: Annotated[bool, typer.Option("--start", help="承認後、バックグラウンドで開始する")] = False,
    project: ProjectOpt = None,
) -> None:
    """スプリント計画を承認する（承認の方法が local のプロジェクト。pr なら PR をマージする）。"""
    project = _project(project)
    sprint = get(PlanningService).approve(project)
    typer.echo(f"スプリント #{sprint.number} を承認しました")
    if start:
        sprint_start(detach=True, project=project)


@sprint_app.command("reject")
def sprint_reject(
    comment: Annotated[str, typer.Option("--comment", "-m")],
    project: ProjectOpt = None,
) -> None:
    """スプリント計画を差し戻す。"""
    project = _project(project)
    sprint = get(PlanningService).reject(project, comment)
    typer.echo(f"スプリント #{sprint.number} を差し戻しました")


DetachOpt = Annotated[
    bool, typer.Option("--detach", "-D", help="バックグラウンドで実行する（ログは <git-dir>/caucus/logs）")
]


def _runner() -> BackgroundRunner:
    return get(BackgroundRunner)


def _lock(project: str) -> RunLock:
    return _runner().lock(project)


def _run_foreground(project: str, log_path: Path | None = None) -> None:
    """ロックを取ってスプリントを最後まで実行する。

    SIGTERM で止められる。実行中だったストーリーは resume で再実行される。
    """

    def _terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _terminate)
    with _lock(project).hold(log_path):
        r = repo()
        sprint = require_open_sprint(r, project_by_name(r, project))
        if sprint.status != SprintStatus.ACTIVE:
            raise DomainError(f"スプリント #{sprint.number} は実行中ではありません（{sprint.status}）")
        try:
            sprint = get(Orchestrator).run(sprint.id)
        except Exception as e:
            get(Notifier).notify(  # type: ignore[type-abstract]
                HumanActionRequired(
                    kind="runner_error",
                    project=project,
                    message=f"スプリント #{sprint.number} の実行が止まりました: {e}",
                )
            )
            raise
    typer.echo(f"スプリント #{sprint.number} は {sprint.status} になりました")


def _run(project: str, detach: bool) -> None:
    if not detach:
        _run_foreground(project)
        return
    launched = _runner().start_run(project)
    typer.echo(f"バックグラウンドで実行しています（pid {launched.pid}）")
    typer.echo(f"ログ: {launched.log_path}")


@sprint_app.command("start")
def sprint_start(
    detach: DetachOpt = False,
    project: ProjectOpt = None,
) -> None:
    """スプリントを開始し、ストーリーを順に実行する。"""
    project = _project(project)
    _runner().ensure_not_running(project)
    sprint = get(SprintService).start(project)
    typer.echo(f"スプリント #{sprint.number} を開始しました（{sprint.branch}）")
    _run(project, detach)


@sprint_app.command("resume")
def sprint_resume(
    detach: DetachOpt = False,
    project: ProjectOpt = None,
) -> None:
    """停止したスプリントの実行を再開する。"""
    project = _project(project)
    _run(project, detach)


@sprint_app.command("run", hidden=True)
def sprint_run(
    project: str, log: Annotated[Path | None, typer.Option("--log", help="ログの保存先（表示用）")] = None
) -> None:
    """（内部用）スプリントを実行する。--detach で起動されたプロセスが呼ぶ。"""
    _run_foreground(project, log)


@sprint_app.command("stop")
def sprint_stop(
    project: ProjectOpt = None,
) -> None:
    """バックグラウンドで実行中のスプリントを止める。実行中だったストーリーは resume で再実行される。"""
    project = _project(project)
    info = _runner().stop_run(project)
    typer.echo(f"停止を指示しました（pid {info.pid}）。再開するには caucus sprint resume")


@sprint_app.command("logs")
def sprint_logs(
    lines: Annotated[int, typer.Option("--lines", "-n")] = 40,
    project: ProjectOpt = None,
) -> None:
    """実行中（または直近）のスプリントのログの末尾を表示する。"""
    project = _project(project)
    info = _lock(project).running()
    log_path = info.log_path if info and info.log_path else None
    if log_path is None:
        candidates = sorted(get(Settings).log_dir.glob(f"{project}-*.log"))
        log_path = candidates[-1] if candidates else None
    if log_path is None or not log_path.exists():
        raise DomainError(f"{project} のログがありません")
    typer.echo(f"==> {log_path}")
    for line in log_path.read_text(encoding="utf-8").splitlines()[-lines:]:
        typer.echo(line)


# --- task ---


@task_app.command("add")
def task_add(
    story_id: str, title: str, description: Annotated[str, typer.Option("--description", "-d")] = ""
) -> None:
    """ストーリーにタスクを追加する。"""
    task = get(PlanningService).add_task(story_id, title, description)
    typer.echo(f"{task.id} を追加しました")


# --- spike ---


@spike_app.command("add")
def spike_add(
    story_id: str,
    question: str,
    context: Annotated[str, typer.Option("--context", "-c")] = "",
    options: Annotated[list[str] | None, typer.Option("--option", "-o")] = None,
    recommendation: Annotated[str | None, typer.Option("--recommend", "-r")] = None,
) -> None:
    """ストーリーにスパイクを起票する。"""
    spike = get(PlanningService).add_spike(
        story_id, question, context=context, options=options or [], recommendation=recommendation
    )
    typer.echo(f"{spike.id} を起票しました")


@spike_app.command("list")
def spike_list(
    project: ProjectOpt = None,
) -> None:
    """プロジェクトの未解決のスパイクを一覧する。"""
    project = _project(project)
    r = repo()
    p = project_by_name(r, project)
    stories = r.query(Story, project_id=p.id)
    spikes = r.query(Spike, story_id=[s.id for s in stories], status=SpikeStatus.OPEN) if stories else []
    for spike in spikes:
        typer.echo(f"{spike.id:<6} ({spike.story_id}, {spike.raised_by}) {spike.question}")
        if spike.context:
            typer.echo(f"       背景: {spike.context}")
        for option in spike.options:
            typer.echo(f"       - {option}")
        if spike.recommendation:
            typer.echo(f"       推奨: {spike.recommendation}")


@spike_app.command("answer")
def spike_answer(
    spike_id: str,
    answer: str,
    refine: Annotated[
        bool, typer.Option("--refine/--no-refine", help="回答後に AI にタスクを見直させる")
    ] = True,
) -> None:
    """スパイクに回答する。回答はストーリーの決定事項に追加される。

    AI プランナーが設定されていて、ストーリーの未解決のスパイクがなくなった場合は、AI がタスクを見直す。
    """
    spike = get(PlanningService).answer_spike(spike_id, answer)
    typer.echo(f"{spike_id} に回答しました")
    story = story_to_refine(repo(), spike)
    if refine and story is not None:
        typer.echo(f"AI が {story.id} を見直しています...")
        refine_story(get(AIPlanningService), get(Settings).run_dir, story.id)
        typer.echo(f"{story.id} を見直しました（caucus story show {story.id}）")


# --- plan（AI） ---


@plan_app.command("sprint")
def plan_sprint(
    project: ProjectOpt = None,
) -> None:
    """AI にスプリント計画を作らせる。差し戻された計画があれば、コメントに従って作り直させる。"""
    project = _project(project)
    typer.echo("AI が計画を作成しています...")
    with planning_lock(get(Settings).run_dir, project):
        sprint = get(AIPlanningService).plan(project)
    typer.echo(f"スプリント #{sprint.number} の計画を作成しました")
    sprint_show(project=project)


@plan_app.command("submit")
def plan_submit(project: ProjectOpt = None) -> None:
    """計画を確定し、計画用ブランチを push して承認の PR を作る（既にあれば更新する）。

    PR をマージすると承認になる。スパイクに回答した後も、このコマンドで PR を更新する。
    """
    project = _project(project)
    sprint, url = get(PlanningService).submit(project)
    typer.echo(f"スプリント #{sprint.number} の計画の PR: {url}")
    typer.echo("マージ後、ベースブランチに切り替えて最新にし、caucus sprint start で開始します")


@plan_app.command("run", hidden=True)
def plan_run(project: str) -> None:
    """（内部用）スプリント計画を作成し、結果をジョブの状態に書く。MCP の plan_sprint が起動する。"""
    if not run_plan_job(get(AIPlanningService), get(PlanJobs), project):
        raise SystemExit(1)


@plan_app.command("refine")
def plan_refine(story_id: str) -> None:
    """スパイクの回答を踏まえて、AI にストーリーのタスクと受け入れ条件を見直させる。"""
    refine_story(get(AIPlanningService), get(Settings).run_dir, story_id)
    story_show(story_id)


@plan_app.command("feedback")
def plan_feedback(
    project: ProjectOpt = None,
) -> None:
    """レビュー中のフィードバックを AI にストーリーへ変換させる。"""
    project = _project(project)
    for story in get(AIPlanningService).convert_pending_feedback(project):
        typer.echo(_story_line(story))


@spike_app.command("drop")
def spike_drop(spike_id: str, reason: Annotated[str, typer.Option("--reason")] = "") -> None:
    """スパイクを取り下げる。"""
    get(PlanningService).drop_spike(spike_id, reason)
    typer.echo(f"{spike_id} を取り下げました")


# --- review / feedback ---


@review_app.command("show")
def review_show(
    regenerate: Annotated[bool, typer.Option("--regenerate", help="確認手順を AI に書き直させる")] = False,
    project: ProjectOpt = None,
) -> None:
    """レビュー資料を生成して表示する。AI プランナーが設定されていれば確認手順も載せる。"""
    project = _project(project)
    path, text = get(ReviewService).report(project, regenerate_guide=regenerate)
    typer.echo(text)
    typer.echo(f"（保存先: {path}）")


@review_app.command("done")
def review_done(
    project: ProjectOpt = None,
) -> None:
    """レビューを完了し、スプリントを終了する。"""
    project = _project(project)
    sprint = get(ReviewService).close(project)
    typer.echo(f"スプリント #{sprint.number} を終了しました")


@feedback_app.command("add")
def feedback_add(
    body: str,
    story_id: Annotated[str | None, typer.Option("--story")] = None,
    project: ProjectOpt = None,
) -> None:
    """レビューのフィードバックを登録する。"""
    project = _project(project)
    feedback = get(ReviewService).add_feedback(project, body, story_id)
    typer.echo(f"{feedback.id} を登録しました")


@feedback_app.command("list")
def feedback_list(
    project: ProjectOpt = None,
) -> None:
    """直近のスプリントのフィードバックを一覧する。"""
    project = _project(project)
    r = repo()
    sprint = latest_sprint(r, project_by_name(r, project))
    for fb in r.query(Feedback, sprint_id=sprint.id) if sprint else []:
        converted = f" → {fb.converted_story_id}" if fb.converted_story_id else ""
        typer.echo(f"{fb.id:<6} {fb.body.splitlines()[0]}{converted}")


@feedback_app.command("convert")
def feedback_convert(
    feedback_id: str, title: Annotated[str | None, typer.Option("--title", "-t")] = None
) -> None:
    """フィードバックをバックログのストーリーに変換する。"""
    story = get(ReviewService).convert_feedback(feedback_id, title)
    typer.echo(f"{story.id} を追加しました")


# --- retro ---


@retro_app.command("add")
def retro_add(
    body: str,
    author: Annotated[Author, typer.Option("--author")] = Author.HUMAN,
    project: ProjectOpt = None,
) -> None:
    """レトロ記録を追加する。"""
    project = _project(project)
    note = get(RetroService).add(project, body, author)
    typer.echo(f"{note.id} を追加しました")


@retro_app.command("list")
def retro_list(
    project: ProjectOpt = None,
) -> None:
    """レトロ記録を一覧する。"""
    project = _project(project)
    for note in get(RetroService).notes(project):
        typer.echo(f"{note.id:<6} ({note.author}) {note.body}")


# --- status ---


@app.command("status")
def status() -> None:
    """このリポジトリのプロジェクトの状態と、人間の対応待ちを表示する（今のブランチから見た状態）。"""
    r = repo()
    for p in r.query(Project):
        sprint = latest_sprint(r, p)
        if sprint is None:
            typer.echo(f"{p.name}: スプリントなし")
            continue
        stories = sprint_stories(r, sprint)
        todo: list[str] = []
        spikes = open_spikes(r, stories)
        if spikes:
            todo.append(f"スパイク回答 {len(spikes)} 件")
        if sprint.status == SprintStatus.PLANNING:
            todo.append("計画の確定（caucus plan submit）" if p.approval == "pr" else "計画の承認")
        if sprint.status == SprintStatus.APPROVED and p.approval == "pr":
            on_plan_branch = get(Workspace).current_branch(p.repo_path) == sprint.plan_branch  # type: ignore[type-abstract]
            todo.append("計画の PR のマージ（承認）" if on_plan_branch else "スプリントの開始")
        if sprint.status == SprintStatus.REVIEW:
            todo.append("スプリントレビュー")
        running = _lock(p.name).running()
        if sprint.status == SprintStatus.ACTIVE:
            state = f"実行中（pid {running.pid}）" if running else "停止中（caucus sprint resume で再開）"
            todo_or_state = f"  {state}"
        else:
            todo_or_state = ""
        suffix = f"  要対応: {', '.join(todo)}" if todo else ""
        typer.echo(
            f"{p.name}: スプリント #{sprint.number} [{sprint.status}] {sprint.goal}{todo_or_state}{suffix}"
        )


@app.command("notifications")
def notifications(limit: Annotated[int, typer.Option("--limit", "-n")] = 20) -> None:
    """最近の通知を表示する。"""
    history = HistoryNotifier(get(Settings).history_path)
    for record in history.read(limit):
        typer.echo(f"{record['at'][:19]} [{record['kind']}] {record['project']}: {record['message']}")


@app.command("mcp")
def mcp() -> None:
    """MCP サーバーを stdio で起動する。

    Claude Code などのエージェントから、バックログの起票・スプリント計画と、人間の指示による
    承認・実行・レビューを行うために使う。
    """
    from caucus_race.mcp.server import create_server

    create_server(container()).run("stdio")


if __name__ == "__main__":
    main()
