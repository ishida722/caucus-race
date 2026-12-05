"""承認の方法が pr のプロジェクトで、計画を作るブランチを扱う。

- 計画（.caucus/ の変更）はベースブランチから切った `caucus/plan-<n>` で作り、PR を出す
- PR がマージされ、ベースブランチにスプリントが現れたことが承認になる
- マージ後にベースブランチで計画を変更させない（承認後の変更は、計画用ブランチで差し戻してから行う）
"""

from collections.abc import Iterator
from contextlib import contextmanager

from caucus_race.domain.entities import Project, Sprint
from caucus_race.domain.errors import DomainError, InvalidTransitionError
from caucus_race.port.workspace import Workspace


def plan_branch_name(number: int) -> str:
    return f"caucus/plan-{number}"


@contextmanager
def plan_branch(workspace: Workspace, project: Project, number: int) -> Iterator[str | None]:
    """承認の方法が pr なら、ベースブランチから計画用ブランチを切って移る。

    ブロックの中で例外が起きたら、ベースブランチに戻ってブランチを消す（やり直せるようにする）。
    承認の方法が local なら何もしない（None を返す）。
    """
    if project.approval != "pr":
        yield None
        return
    repo = project.repo_path
    current = workspace.current_branch(repo)
    if current != project.base_branch:
        raise DomainError(
            f"スプリントの計画はベースブランチ（{project.base_branch}）で始めてください（今は {current}）"
        )
    branch = plan_branch_name(number)
    if workspace.branch_exists(repo, branch):
        raise DomainError(f"ブランチ {branch} が既に存在します")
    workspace.create_branch(repo, branch, project.base_branch)
    try:
        yield branch
    except BaseException:
        workspace.checkout(repo, project.base_branch)
        workspace.delete_branch(repo, branch)
        raise


def ensure_on_plan_branch(workspace: Workspace, project: Project, sprint: Sprint) -> None:
    """計画用ブランチで作っている計画は、そのブランチの上でだけ変更させる。"""
    if sprint.plan_branch is None:
        return
    current = workspace.current_branch(project.repo_path)
    if current != sprint.plan_branch:
        raise InvalidTransitionError(
            f"スプリント #{sprint.number} の計画は {sprint.plan_branch} ブランチで変更してください"
            f"（今は {current}）"
        )
