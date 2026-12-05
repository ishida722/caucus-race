# caucus-race

AI エージェントによるスプリント開発のオーケストレーター。人間の関与を「スプリント計画の承認（スパイクへの回答を含む）」と「スプリントレビュー」に限定し、実装・テストは che vuoi（`vuoi exec`）に任せる。

スプリントのデータは開発対象のリポジトリの `sprint/` に置き、git で管理する。メンバーとは、リポジトリを通じて共有する。計画の承認は、計画の PR をマージすることで行う。

- 仕様: [docs/spec.md](docs/spec.md)
- 設計: [docs/design.md](docs/design.md)

## セットアップ

```bash
uv tool install git+https://github.com/ishida722/caucus-race
caucus --help
```

更新するときは `uv tool install --reinstall git+https://github.com/ishida722/caucus-race`。caucus-race 自体を開発するときは、`uv sync` してから `uv run caucus ...` を使う。

PR の作成には `gh`（GitHub CLI）を使う。

### データの置き場所

| 置き場所 | 内容 |
|---|---|
| `<リポジトリ>/sprint/` | プロジェクト・スプリント・ストーリー・タスク・スパイク・フィードバック・レトロ記録（JSON）。操作ごとにコミットされ、メンバーと共有する |
| `<リポジトリ>/.git/caucus/` | マシンごとの実行時の状態（実行中のロック・ログ・通知の履歴・操作の記録）。共有しない |
| `~/.config/caucus/config.toml` | 個人の設定（通知の送り先）。環境変数 `CAUCUS_CONFIG` で変更できる |

`.git/caucus/` には caucus-race 専用のディレクトリだけを作り、git 自身が管理するファイルには触れない（git-lfs が `.git/lfs/` を使うのと同じ方法）。`sprint/README.md` にも、この置き場所を書いている。

`caucus` はカレントディレクトリを含む git リポジトリを対象にする。データは git のブランチに従い、ブランチを切り替えるとそのブランチのスプリントやストーリーが見える。

## 使い方

```bash
cd ~/projects/myapp

# プロジェクトを作る（sprint/ を作ってコミットする。計画の承認は PR のマージ）
caucus init -d "記事管理アプリ" \
  --executor vuoi --workflow dev --test-command "uv run pytest" --planner claude

# バックログにストーリーを積む
caucus story add "一覧画面を作る" -a "一覧が新しい順に表示される"

# AI にスプリントを計画させる（ベースブランチから sprint/1-plan を切り、その上で計画する）
caucus plan sprint

# AI を使わずに人間が計画する場合
caucus sprint new --goal "一覧画面で記事を探せる"
caucus sprint add ST-k7m2qx
caucus task add ST-k7m2qx "一覧 API を追加する"
caucus spike add ST-k7m2qx "ページングは必要か" -o "必要" -o "不要"

# 人間: スパイクに回答する（回答後、AI がタスクを見直す）
caucus spike list
caucus spike answer SP-3fw9ab "必要。20 件ずつ"

# 計画を確定し、承認の PR を作る。スパイクに回答した後も、もう一度実行すると PR が更新される
caucus plan submit
# 差し戻す場合: caucus sprint reject -m "理由" → caucus plan sprint

# 人間: PR をレビューしてマージする（＝承認）

# 実行する（ベースブランチの上で。sprint/1 を切り、ストーリーを順に vuoi に渡す）
git switch main && git pull
caucus sprint start --detach   # バックグラウンドで実行。終わるとレビューの PR が作られる
caucus sprint logs             # ログの末尾を表示
caucus sprint stop             # 止める
caucus sprint resume --detach  # 途中で止まった場合に再開

# 人間: レビューする
caucus review show             # AI プランナーがあれば確認手順も載る
caucus feedback add "件数も表示したい"
caucus review done             # フィードバックを AI がストーリーに変換してバックログへ。PR を更新する
# 人間: レビューの PR をマージする

caucus status                  # 状態と要対応
caucus notifications           # 最近の通知
```

### 承認の方法

| 方法 | 承認の操作 | 用途 |
|---|---|---|
| `pr`（`caucus init` の既定） | 計画の PR をマージする（`caucus plan submit` で PR を作る） | メンバーと共有するリポジトリ |
| `local` | `caucus sprint approve`（`--start` で承認と同時に開始） | GitHub を使わないリポジトリ、1 人で使う場合 |

`caucus init --approval local` や `caucus project set --approval local` で選ぶ。

### プロジェクトの指定

1 つのリポジトリに複数のプロジェクトを置ける（`caucus init api`、`caucus init web` など）。プロジェクトが 1 つなら指定を省略でき、複数あるときは `--project`（`-p`）で指定する。

## 通知

人間の対応待ち（計画の確認、スパイクへの回答、スプリントレビュー、実行の停止）を通知する。`~/.config/caucus/config.toml` で送り先を選ぶ。

```toml
[notify]
desktop = true                                   # macOS の通知センター
command = ["my-notify-script"]                   # 通知の内容を JSON で標準入力に渡して実行する
slack_webhook_env = "CAUCUS_SLACK_WEBHOOK_URL"   # Webhook の URL を入れた環境変数の名前
```

## MCP サーバー

`caucus mcp` で MCP サーバーを stdio で起動する。Claude Code などのエージェントとの対話の中で、バックログの起票とスプリント計画ができる。人間の指示をエージェントが伝える形で、スパイクへの回答・計画の承認・スプリントの実行・レビューもできる。

Claude Code に登録する（`caucus` コマンドに PATH が通っている前提）。サーバーは、起動したディレクトリを含むリポジトリを対象にする。

```bash
claude mcp add caucus-race -- caucus mcp
```

どのツールも `project` は省略できる（リポジトリにプロジェクトが 1 つの場合）。

登録後、`claude mcp list` で `caucus-race` が接続済みになっていることを確認する。

### バックログの起票とスプリント計画

| ツール | 引数 | 内容 |
| --- | --- | --- |
| `add_story` | `project`, `title`, `description`, `acceptance_criteria` | バックログにストーリーを追加する（`caucus story add` 相当） |
| `create_sprint` | `project`, `goal` | スプリントを作成する（`caucus sprint new` 相当） |
| `add_story_to_sprint` | `project`, `story_id` | 計画中のスプリントにストーリーを追加する |
| `remove_story_from_sprint` | `project`, `story_id` | スプリントからストーリーを外してバックログに戻す |
| `add_task` | `story_id`, `title`, `description` | ストーリーにタスクを追加する |
| `add_spike` | `story_id`, `question`, `context`, `options`, `recommendation` | ストーリーにスパイクを起票する |
| `plan_sprint` | `project` | AI プランナーに計画を作らせる（`caucus plan sprint` 相当）。別プロセスで開始してすぐに返る |
| `get_plan_status` | `project` | `plan_sprint` の状態（`not_started` / `running` / `succeeded` / `failed`） |

- AI による計画の作成は数分かかるため、`plan_sprint` は `caucus plan run`（内部用）を別プロセスで起動して、完了を待たずに返る。エージェントは `get_plan_status` で結果を確認する。ログは `<git-dir>/caucus/logs/<project>-plan-*.log` に出る（`<project>` はファイル名に使えるようエンコードしたもの。英大文字・記号・非 ASCII は `%XX` になり、長い名前は先頭とハッシュになる）。失敗したときは、`get_plan_status` の `log_path` でログの場所が分かる
- 計画の作成中は、そのプロジェクトのスプリント計画を変更するツール（スプリントの作成、ストーリーの追加・除外、タスク・スパイクの追加）はエラーになる
- ルール違反（承認後の計画変更、終了していないスプリントがある状態でのスプリント作成など）は、CLI の「エラー: ...」と同じメッセージがエラーの結果（isError）として返る

### 人間の判断にあたる操作

判断するのは人間で、エージェントは人間の指示を伝える。判断を伴うツールの説明には「人間の明示的な指示があるときだけ呼ぶ。エージェントが自分の判断で呼ばない」と書いてある。MCP から行った操作は、CLI と同じく人間（`human`）の操作として記録される。

| ツール | 引数 | 内容 |
| --- | --- | --- |
| `list_spikes` | `project` | 未解決のスパイクを一覧する（参照のみ。`caucus spike list` 相当） |
| `answer_spike` | `spike_id`, `answer` | スパイクに回答する（`caucus spike answer` 相当）。回答はストーリーの決定事項に追加される |
| `submit_plan` | `project` | 計画を確定し、承認の PR を作る・更新する（`caucus plan submit` 相当。承認の方法が pr のとき）。承認は人間が PR をマージすること |
| `approve_plan` | `project` | 計画を承認する（`caucus sprint approve` 相当。承認の方法が local のときだけ） |
| `reject_plan` | `project`, `comment` | 計画を差し戻す（`caucus sprint reject` 相当）。コメントは必須（空は不可） |
| `start_sprint` | `project` | スプリントを開始し、バックグラウンドで実行する（`caucus sprint start --detach` 相当） |
| `stop_sprint` | `project` | 実行中のスプリントを止める（`caucus sprint stop` 相当） |
| `resume_sprint` | `project` | 停止したスプリントをバックグラウンドで再開する（`caucus sprint resume --detach` 相当） |
| `get_review` | `project` | レビュー資料の Markdown 本文と保存先を返す（参照のみ。`caucus review show` 相当） |
| `add_feedback` | `project`, `body`, `story_id`（任意） | フィードバックを登録する（`caucus feedback add` 相当） |
| `complete_review` | `project` | レビューを完了し、スプリントを終了する（`caucus review done` 相当） |

- `start_sprint` と `resume_sprint` は常にバックグラウンドで実行し、完了を待たずにスプリント番号・ブランチ・pid・ログの保存先を返す。進み具合は `caucus status` や `caucus sprint logs` で確認する
- 既に実行中のスプリントの開始・再開と、実行中でないスプリントの停止はエラーになる（二重には起動しない）
- `answer_spike` で、AI プランナーが設定されていてストーリーの未解決のスパイクがなくなった場合は、ストーリーの見直し（`caucus plan refine` 相当）をバックグラウンドで始め、完了を待たずに返る（`refine_started: true`）。ログは `<git-dir>/caucus/logs/refine/` に出る。見直しのプロセスを起動できなかった場合も回答は記録され、`refine_started: false` と、起動できなかった理由をメッセージで返す
- AI プランナーがスプリント計画を作成中（`plan_sprint` の実行中）は、`approve_plan`・`reject_plan` はエラーになる（完了時に AI の計画で置き換わるため）。`answer_spike` は回答だけを記録し、見直しは始めない（作成中の計画に回答が反映される）
- AI による計画の作成とストーリーの見直しは、同じプロジェクトでは 1 つずつ実行する。MCP から起動した場合も、CLI（`caucus plan sprint`・`caucus plan refine`・`caucus spike answer`）から実行した場合も、後から始めた方は先の処理が終わるのを待つ
- ツールは MCP サーバーごとに 1 本のワーカースレッドで 1 つずつ実行する。`get_review`（初回に AI が確認手順を作る）や `complete_review`（AI がフィードバックを変換する）が数分かかっても、サーバーは他のリクエストに応答できる
- `start_sprint` でスプリントを開始した後に実行プロセスを起動できなかった場合、スプリントは開始済みのまま残る。原因を取り除いてから `resume_sprint` で再開する
- `get_review` は、AI プランナーが設定されていると初回は確認手順を AI に書かせるため数分かかることがある。`complete_review` も、未変換のフィードバックを AI が変換するため時間がかかることがある

## 開発

```bash
uv run pytest
uv run ruff check src tests && uv run ruff format src tests
```
