# Pocoria CLI API リファレンス

```text
pocoria COMMAND [ARGUMENTS] [OPTIONS]
```

`python -m pocoria` でも実行できます。`pocoria --help` はコマンド一覧、`pocoria COMMAND --help` は個別のヘルプを表示します。

## コマンド

| コマンド | 位置引数 | オプション | 出力 |
| --- | --- | --- | --- |
| `analyze` | `PROJECT` | `-o` 必須。`--samples`、`--window`、`--whisper-model` | 全元動画の分析結果を JSON 配列に保存します。 |
| `inspect` | `PROJECT SOURCE START END` | `-o` 必須。`--samples`、`--whisper-model` | 指定区間の分析結果を JSON オブジェクトに保存します。 |
| `plan` | `PROJECT` | `--allow-codex` 必須。`-o`、分析・Codex 用オプション | 編集計画 JSON を保存します。 |
| `run` | `PROJECT` | `--allow-codex` 必須。`--plan`、`-o`、分析・Codex・レンダリング用オプション | 編集計画 JSON を保存してから、完成動画を MP4 に書き出します。 |
| `review` | `PROJECT PLAN` | `-o` | 編集計画を検証し、使用素材、台本、クレジット、確認事項などを JSON で返します。`-o` を省略すると標準出力です。 |
| `render` | `PROJECT PLAN` | `-o`、レンダリング用オプション | 既存の編集計画から H.264/AAC の MP4 を生成します。 |
| `verify` | `MOVIE` | `--help` | 映像・音声ストリーム、長さ、デコードを検査し、メディア情報を JSON で標準出力に返します。 |
| `schema` | 省略 | `--help` | 編集計画の JSON Schema を標準出力に返します。 |

`PROJECT` は編集指示と `## 素材` を含む Markdown（`.md` / `.markdown`）または既存のプロジェクト JSON です。`PLAN` は入力する編集計画 JSON、`MOVIE` は検査するローカル動画です。`SOURCE` は元動画の素材 ID です。`START` と `END` は元動画内の開始・終了時刻を秒で指定します。小数を指定でき、開始時刻は終了時刻より前に置きます。

元動画の登録は任意です。`clips` が空の計画は `output.duration` で完成尺を指定し、黒背景に画像・字幕・音声を合成します。元動画がない場合の `analyze` は空配列を返します。

## オプション

| オプション | 対象 | 仕様・既定値 |
| --- | --- | --- |
| `-h`, `--help` | 全コマンド | ヘルプを表示して終了します。 |
| `-o PATH`, `--output PATH` | `analyze`、`inspect`、`plan`、`run`、`render`、`review` | `run` と `render` は MP4、ほかは JSON の保存先を指定します。省略時の動作はコマンド一覧と下記を参照してください。 |
| `--plan PATH` | `run` | 生成する編集計画 JSON の保存先です。省略時は日時付きのファイル名を使います。 |
| `--samples N` | `analyze`、`inspect`、`plan`、`run` | 分析用の等間隔フレーム数です。整数 `1–12`、既定 `6`。シーン変化に合わせてフレームが追加される場合があります。 |
| `--window SECONDS` | `analyze`、`plan`、`run` | 分析区間の長さです。整数秒 `1–120`、既定 `30`。 |
| `--whisper-model PATH` | `analyze`、`inspect`、`plan`、`run` | ローカルの `whisper.cpp` モデルです。指定時は `whisper-cli` を使用します。素材に登録した文字起こし JSON が優先され、どちらもなければ文字起こしは省略されます。 |
| `--allow-codex` | `plan`、`run` | 編集指示、抽出フレーム、素材情報、文字起こし、音声の測定値を Codex に送信し、契約に応じて利用することを許可します。既定では映像分析の後、実況に必要な公開情報を Codex が Web で調べます。 |
| `--no-web-research` | `plan`、`run` | 実況向けの Web 調査を省略します。 |
| `--model NAME` | `plan`、`run` | Codex のモデル名です。省略時は Codex CLI の既定値です。 |
| `--observation-prompt PATH` | `plan`、`run` | 映像観察プロンプトを UTF-8 の Markdown で差し替えます。既定は [同梱の映像観察プロンプト](../pocoria/prompts/observe.md) です。 |
| `--editor-prompt PATH` | `plan`、`run` | 編集計画プロンプトを UTF-8 の Markdown で差し替えます。既定は [同梱の編集計画プロンプト](../pocoria/prompts/editor.md) です。 |
| `--report PATH` | `run`、`render` | 編集内容、使用素材、台本、クレジット、出力メディア情報を JSON に保存します。省略時はファイル出力を行いません。 |
| `--voicevox-url URL` | `run`、`render` | VOICEVOX Engine の接続先です。計画に合成台詞がある場合は必須です。指定先に台詞とスタイル ID を送ります。 |

台詞の実測尺が割り当てを超えた場合、`run` は Codex に短い台詞を作らせて最大 3 回再合成します。区間と音声の速度は固定です。`render` は尺超過の台詞と実測尺を表示して終了します。

## 出力先と終了コード

- `plan` の `-o` または `run` の `--plan` を省略すると `output/YYYYMMDDhhmmss_edit.json` に保存します。`run` と `render` の `-o` を省略すると `output/YYYYMMDDhhmmss_video.mp4` に保存します。
- 自動出力では実行ディレクトリに `output/` を作成し、実行環境のローカル時刻を使います。`run` で両方を省略した場合は日時と連番がそろいます。名前が重複する場合は `YYYYMMDDhhmmss_edit_2.json` のように拡張子の前に連番を付けます。
- 明示した出力パスは実行ディレクトリが基準です。必要な拡張子を付け、存在する親ディレクトリを指定してください。自動出力と併用する場合、直下の `output/` は同じ実行で作成されます。既存ファイルは上書きされません。プロジェクト内の素材リンクの相対パスはプロジェクトファイルの場所が基準です。
- 進捗、分析結果、Codex の応答、調査で使用した出典、エラーは標準エラーに出ます。終了コードは成功 `0`、処理エラー `1`、引数の構文エラー `2`、中断 `130` です。

## 使用例

```bash
# 編集計画と完成動画を日時付きで自動保存
pocoria run input/instructions.md --allow-codex

# 計画を確認してからレンダリング
pocoria plan input/instructions.md --allow-codex -o output/edit.json
pocoria review input/instructions.md output/edit.json
pocoria render input/instructions.md output/edit.json -o output/video.mp4 --report output/report.json
pocoria verify output/video.mp4

# 指定区間のローカル分析
pocoria inspect input/instructions.md game-a 42.5 48 --samples 10 -o output/detail.json
```

明示パスを使う例では、先に `output/` を用意してください。リポジトリには空の `output/` が含まれています。
