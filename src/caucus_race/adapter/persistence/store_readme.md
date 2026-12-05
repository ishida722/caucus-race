# スプリントの記録

このディレクトリには、このリポジトリで行っているスプリント開発（アジャイル開発）の記録が入っています。
[caucus-race](https://github.com/ishida722/caucus-race) が読み書きし、操作のたびにコミットします。

| ディレクトリ | 内容 |
|---|---|
| `projects/` | プロジェクトの設定（ベースブランチ、計画の承認の方法、実装に使う AI エージェントなど） |
| `sprints/` | スプリント（ゴール、状態、ブランチ） |
| `stories/` | ストーリー（バックログを含む。受け入れ条件、決定事項、実行結果） |
| `tasks/` | ストーリーを達成するための作業 |
| `spikes/` | 人間に判断してもらう質問と、その回答 |
| `feedback/` | スプリントレビューでのフィードバック |
| `retro/` | レトロスペクティブの記録 |

- どのファイルも 1 件 1 ファイルの JSON です。手で編集せず、`caucus` コマンドか、エージェントから MCP 経由で操作してください。
- 状態の一覧は `caucus status`、ストーリーの詳細は `caucus story show <ID>` で見られます。
- スプリント計画の承認は、計画用ブランチ（`sprint/<番号>-plan`）の PR をマージすることで行います。
- スプリントの実装は、スプリント用ブランチ（`sprint/<番号>`）で行われます。

## このディレクトリにないもの

マシンごとの実行時の状態は、共有しないため git で追跡されない `.git/caucus/` に置いています。

| 場所 | 内容 |
|---|---|
| `.git/caucus/logs/` | スプリントの実行・AI による計画の作成・ストーリーの見直しのログ |
| `.git/caucus/run/` | 実行中のロック、計画の作成の状態 |
| `.git/caucus/reviews/` | 生成したレビュー資料 |
| `.git/caucus/notifications.jsonl` | 通知の履歴（`caucus notifications` で表示） |
| `.git/caucus/events.jsonl` | 操作の記録 |

git worktree を使っている場合は、作業ツリーごとの git ディレクトリ（`git rev-parse --absolute-git-dir` で確認できる）の下の `caucus/` になります。
