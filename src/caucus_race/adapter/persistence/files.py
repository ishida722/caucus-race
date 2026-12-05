"""対象リポジトリの `sprint/` に、エンティティを 1 件 1 ファイルの JSON で保存するリポジトリ。

- 共有するデータ（プロジェクト・スプリント・ストーリー・タスク・スパイク・フィードバック・レトロ記録）は
  `sprint/<種類>/<id>.json` に置く。1 件 1 ファイルにして、メンバーが別々のブランチで別のストーリーを
  編集しても衝突しにくくする
- 一番外側のトランザクションを抜けたときに、変更をまとめてファイルに書き、`sprint/` だけをコミットする
  （1 回の操作が 1 コミットになる）。例外で抜けたときは何も書かない
- トランザクションの途中では、まだ書いていない変更も読める
- 操作の記録（Event）は共有せず、`<git-dir>/caucus/events.jsonl` に追記する（共有の履歴は git の履歴が担う）
- データは常にファイルから読む（キャッシュしない）。ブランチを切り替えると、そのブランチの内容が見える
"""

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from caucus_race.domain.entities import (
    Entity,
    Event,
    Feedback,
    Project,
    RetroNote,
    Spike,
    Sprint,
    Story,
    Task,
    now,
)
from caucus_race.domain.errors import DomainError, NotFoundError
from caucus_race.domain.ids import new_id

DIRS: dict[type[Entity], str] = {
    Project: "projects",
    Sprint: "sprints",
    Story: "stories",
    Task: "tasks",
    Spike: "spikes",
    Feedback: "feedback",
    RetroNote: "retro",
}

# 一番外側のトランザクションの終わりに呼ぶ。引数はコミットメッセージ
type Committer = Callable[[str], None]


def _dump(entity: Entity) -> str:
    return json.dumps(entity.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _matches(entity: Entity, filters: dict[str, Any]) -> bool:
    for key, expected in filters.items():
        actual = getattr(entity, key)
        actual = None if actual is None else str(actual)
        if expected is None:
            if actual is not None:
                return False
        elif isinstance(expected, (list, tuple, set, frozenset)):
            if actual not in {str(v) for v in expected}:
                return False
        elif actual != str(expected):
            return False
    return True


class _Pending:
    def __init__(self) -> None:
        self.files: dict[Path, str | None] = {}  # None は削除
        self.events: list[Event] = []


class FileRepository:
    def __init__(
        self,
        store_dir: Path,
        local_dir: Path,
        repo_root: Path,
        committer: Committer | None = None,
    ) -> None:
        self.store_dir = store_dir
        self.local_dir = local_dir
        self.repo_root = repo_root
        self.committer = committer
        self._pending: _Pending | None = None

    # --- トランザクション ---

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._pending is not None:
            yield
            return
        self._pending = _Pending()
        try:
            yield
            pending = self._pending
        finally:
            self._pending = None
        self._flush(pending)

    def _flush(self, pending: _Pending) -> None:
        for path, content in pending.files.items():
            if content is None:
                path.unlink(missing_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, path)
        if pending.files:
            self._ensure_readme()
        if pending.events:
            self.local_dir.mkdir(parents=True, exist_ok=True)
            with (self.local_dir / "events.jsonl").open("a", encoding="utf-8") as f:
                for event in pending.events:
                    f.write(event.model_dump_json() + "\n")
        if pending.files and self.committer is not None:
            self.committer(self._message(pending))

    def _ensure_readme(self) -> None:
        """このディレクトリが何かを、caucus-race を知らない人にも分かるよう説明を置く。"""
        readme = self.store_dir / "README.md"
        if not readme.exists():
            text = (
                resources.files("caucus_race.adapter.persistence")
                .joinpath("store_readme.md")
                .read_text("utf-8")
            )
            readme.write_text(text, encoding="utf-8")

    @staticmethod
    def _message(pending: _Pending) -> str:
        if not pending.events:
            return "caucus: update"
        first = pending.events[0]
        subject = f"caucus: {first.kind} {first.entity_id}"
        if len(pending.events) > 1:
            subject += f" ほか {len(pending.events) - 1} 件"
        body = "\n".join(f"- {e.kind} {e.entity_id}" for e in pending.events)
        return f"{subject}\n\n{body}"

    # --- ファイルの読み書き ---

    def _path(self, entity_type: type[Entity], entity_id: str) -> Path:
        if entity_type not in DIRS:
            raise ValueError(f"{entity_type.__name__} はファイルに保存しません")
        if not entity_id or "/" in entity_id or entity_id.startswith("."):
            raise NotFoundError(f"{entity_id} が見つかりません")
        return self.store_dir / DIRS[entity_type] / f"{entity_id}.json"

    def _read_text(self, path: Path) -> str | None:
        if self._pending is not None and path in self._pending.files:
            return self._pending.files[path]
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def _load[E: Entity](self, entity_type: type[E], text: str) -> E:
        data = json.loads(text)
        if entity_type is Project:
            data["repo_path"] = str(self.repo_root)
        return entity_type.model_validate(data)

    def _write(self, path: Path, content: str | None) -> None:
        with self.transaction():
            assert self._pending is not None
            self._pending.files[path] = content

    # --- Repository ---

    def next_id[E: Entity](self, entity_type: type[E]) -> str:
        while True:
            candidate = new_id(entity_type.id_prefix)
            if entity_type is Event or self._read_text(self._path(entity_type, candidate)) is None:
                return candidate

    def add[E: Entity](self, entity: E) -> E:
        if isinstance(entity, Event):
            with self.transaction():
                assert self._pending is not None
                self._pending.events.append(entity)
            return entity
        path = self._path(type(entity), entity.id)
        if self._read_text(path) is not None:
            raise DomainError(f"{entity.id} は既に存在します")
        self._write(path, _dump(entity))
        return entity

    def save[E: Entity](self, entity: E) -> E:
        path = self._path(type(entity), entity.id)
        if self._read_text(path) is None:
            raise NotFoundError(f"{entity.id} が見つかりません")
        entity.updated_at = now()
        self._write(path, _dump(entity))
        return entity

    def delete[E: Entity](self, entity_type: type[E], entity_id: str) -> None:
        self._write(self._path(entity_type, entity_id), None)

    def find[E: Entity](self, entity_type: type[E], entity_id: str) -> E | None:
        if entity_type is Event:
            return next((e for e in self.query(Event) if e.id == entity_id), None)  # type: ignore[misc]
        try:
            path = self._path(entity_type, entity_id)
        except NotFoundError:
            return None
        text = self._read_text(path)
        return None if text is None else self._load(entity_type, text)

    def get[E: Entity](self, entity_type: type[E], entity_id: str) -> E:
        entity = self.find(entity_type, entity_id)
        if entity is None:
            raise NotFoundError(f"{entity_id} が見つかりません")
        return entity

    def query[E: Entity](self, entity_type: type[E], **filters: Any) -> list[E]:
        if entity_type is Event:
            entities: list[Any] = self._events()
        else:
            directory = self.store_dir / DIRS[entity_type]
            paths = set(directory.glob("*.json")) if directory.is_dir() else set()
            if self._pending is not None:
                paths |= {p for p in self._pending.files if p.parent == directory}
            entities = []
            for path in paths:
                text = self._read_text(path)
                if text is not None:
                    entities.append(self._load(entity_type, text))
        found = [e for e in entities if _matches(e, filters)]
        return sorted(found, key=lambda e: (e.created_at, e.id))

    def iter_all[E: Entity](self, entity_type: type[E]) -> Iterator[E]:
        yield from self.query(entity_type)

    def _events(self) -> list[Event]:
        path = self.local_dir / "events.jsonl"
        events = []
        if path.exists():
            events = [
                Event.model_validate_json(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line
            ]
        if self._pending is not None:
            events += self._pending.events
        return events
