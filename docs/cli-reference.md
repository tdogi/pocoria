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
| `review` | `PROJECT PLAN` | `-o` | 編集計画を検証し、使用素材、台本、確認事項などを JSON で返します。`-o` を省略すると標準出力です。 |
| `render` | `PROJECT PLAN` | `-o`、レンダリング用オプション | 既存の編集計画から H.264/AAC の MP4 を生成します。 |
| `revise` | `PROJECT BASE_PLAN` | `--instruction`、`--allow-codex` 必須。 `--plan`、`--reference-video`、`--model`、レンダリング用オプション | 既存の編集計画を自然言語で修正し、別の JSON と MP4 を保存します。 |
| `thumbnail` | `[PROJECT]` | `--allow-codex` 必須。`--edit` または `--reference-video`（両方可）、`--thumbnail-instruction`、`--model`、`-o` | 1280×720 のサムネイル PNG と、その編集計画 JSON を出力します。 |
| `revise --thumbnail-only` | `[PROJECT [BASE_PLAN]]` | `--thumbnail-plan`、`--allow-codex` 必須。`--thumbnail-instruction`、`--reference-video`、`--model`、`-o` | 既存のサムネイル編集計画を修正し、新しい PNG と JSON を出力します。 |
| `verify` | `MOVIE` | `--help` | 映像・音声ストリーム、長さ、デコードを検査し、メディア情報を JSON で標準出力に返します。 |
| `schema` | 省略 | `--help` | 編集計画の JSON Schema を標準出力に返します。 |

`PROJECT` は編集指示と `## 素材` を含む Markdown（`.md` / `.markdown`）または既存のプロジェクト JSON です。`PLAN` は入力する編集計画 JSON、`MOVIE` は検査するローカル動画です。`SOURCE` は元動画の素材 ID です。`START` と `END` は元動画内の開始・終了時刻を秒で指定します。小数を指定でき、開始時刻は終了時刻より前に置きます。

元動画の登録は任意です。`clips` が空の計画は `output.duration` で完成尺を指定し、黒背景に画像・字幕・音声を合成します。元動画がない場合の `analyze` は空配列を返します。

## Manim 素材を生成する

`plan PROJECT --allow-codex` と `run PROJECT --allow-codex` は、編集指示から図形やアニメーションの必要性を判断します。円、四角、線、矢印、ラベルを配置し、移動やフェードインを指定できます。Manim は Pocoria の標準依存関係としてインストールされます。

編集計画の任意項目 `manim_assets` に、素材 ID、形式、寸法、長さ、図形の定義が保存されます。PNG は `images` やクリップの背景に、透過 GIF は `images` に、無音 MP4 は `clips` に配置します。GIF の背景透過は二値で、表示区間が素材の長さを超えると繰り返します。GIF と MP4 は 25 fps、1 素材につき 30 秒までです。

`review` で生成内容を確認できます。`render` は Codex を呼び出さずにキャッシュを使用し、ファイルがなければ Manim で再生成します。

## Web の補足画像を挿入する

```bash
pocoria run input/instructions.md --allow-codex --web-images
```

映像の観察結果・編集指示・完成動画のタイムラインから補足が必要な場面を判断し、Wikimedia Commons に公開情報の検索語を送ります。JPEG・PNG のうち、提供元のメタデータがパブリックドメイン・CC0・CC BY（2.0、2.5、3.0、4.0）を示す画像から選び、最大 5 箇所に重ねます。候補が見つからない場合や取得・挿入に失敗した場合は、その場面を省略し、理由を `notes` に保存します。`--no-web-research` と併用すると、実況向けの Web 調査を省いて補足画像を検索できます。

Commons が一時的な検索エラーを返した場合は、短い間隔を空けて同じ検索語で一度再試行します。元の検索語で適切な画像が得られなければ、同じ題材の別表記がある場合にそれでも検索し、元の題材や構図の条件に合う画像を選びます。

`plan` でも同じオプションで検索・取得できます。編集計画の `images` に表示区間と配置、`web_images` に採用した画像のタイトル・作者・出典・ライセンスが保存されます。`review PROJECT PLAN` で情報とローカルファイルのパスを確認できます。公開時は出典ページの条件を確認し、必要なクレジットを動画の説明欄などに表示してください。

取得した画像はプロジェクトのキャッシュに PNG として保存します。`render` は保存済みの画像を使います。キャッシュが欠けている場合は該当ファイルを示して終了するため、編集計画と一緒にキャッシュを保管してください。

## 完成動画を修正する

`revise PROJECT BASE_PLAN` の `BASE_PLAN` には修正前の編集計画 JSON を渡します。`PROJECT` は生成時のプロジェクトを指定し、登録した素材を参照できる状態にします。修正後の計画は `--plan`、動画は `-o`、任意の確認用レポートは `--report` で保存先を指定できます。

指示の時刻は完成動画が基準です。画面の見た目を参照させる場合は `--reference-video` に `BASE_PLAN` と同じ長さ、解像度、フレームレートの完成 MP4 を指定します。対象箇所や必要な素材を特定できないと Codex が判断した場合は、理由を標準エラーに出して終了します。

修正のたびに、直前の修正で保存された計画を `BASE_PLAN` として渡せます。VOICEVOX の実況がある場合は毎回 `--voicevox-url` を指定します。修正済みの計画は `review` で確認し、`render` で再度書き出せます。

## サムネイルを生成・修正する

動画と同時に生成する場合は、`run`、`render`、動画修正の `revise` に `--thumbnail` または `--thumbnail-instruction` を付けます。指示を省略すると、Codex が動画用の指示、編集計画、完成動画のプレビューをもとに見出しや構図を選びます。

```bash
pocoria run input/instructions.md --allow-codex --thumbnail
pocoria render input/instructions.md output/edit.json --allow-codex \
  --thumbnail-instruction "立ち絵を右に置き、左に「初クリア！」と表示" -o output/video.mp4
```

サムネイルだけを作る場合は `thumbnail` を使います。`--edit` と `--reference-video` のうち少なくとも片方を指定します。立ち絵や登録フォントを使う場合は、素材を登録した `PROJECT` も指定します。

```bash
pocoria thumbnail --reference-video output/video.mp4 --allow-codex -o output/cover.png
pocoria thumbnail input/instructions.md --edit output/edit.json \
  --allow-codex -o output/cover-from-edit.png
```

サムネイルだけを修正する場合は、PNG と一緒に保存されたサムネイル編集計画 JSON を `--thumbnail-plan` に渡します。元の構成と参照ファイルを再利用し、新しい PNG と JSON を保存します。指示を省略すると、Codex が元の構成をもとに改善案を考えます。

```bash
pocoria revise --thumbnail-only --thumbnail-plan output/cover.json \
  --thumbnail-instruction "見出しを黄色にする" --allow-codex -o output/cover-revised.png
```

サムネイルの生成・修正には `--allow-codex` が必要です。指示、動画編集計画、素材情報、登録画像と完成動画のプレビューを Codex に送り、画像合成はローカルで行います。

## オプション

| オプション | 対象 | 仕様・既定値 |
| --- | --- | --- |
| `-h`, `--help` | 全コマンド | ヘルプを表示して終了します。 |
| `-o PATH`, `--output PATH` | `analyze`、`inspect`、`plan`、`run`、`render`、`revise`、`review`、`thumbnail` | 動画出力では MP4、サムネイル単独出力では PNG、そのほかは JSON の保存先を指定します。 |
| `--plan PATH` | `run`、`revise` | 生成または修正した編集計画 JSON の保存先です。省略時は日時付きのファイル名を使います。 |
| `--instruction TEXT` | `revise` | 自然言語による修正指示です。時刻は完成動画の先頭を基準にします。 |
| `--reference-video PATH` | `revise`（動画修正時） | 修正前の完成 MP4 を指定し、抽出した静止画を Codex に送ります。渡す計画と出力仕様が一致する MP4 を使ってください。省略時は既存計画と素材情報を使います。 |
| `--reference-video PATH` | `thumbnail`、`revise --thumbnail-only` | 内容の参照や素材の切り出しに使う完成 MP4 です。サムネイル修正時に省略すると、サムネイル編集計画に記録された MP4 を使います。 |
| `--edit PATH` | `thumbnail` | 動画の内容を参照するための既存の動画編集計画 JSON です。 |
| `--samples N` | `analyze`、`inspect`、`plan`、`run` | 分析用の等間隔フレーム数です。整数 `1–12`、既定 `6`。シーン変化に合わせてフレームが追加される場合があります。 |
| `--window SECONDS` | `analyze`、`plan`、`run` | 分析区間の長さです。整数秒 `1–120`、既定 `30`。 |
| `--whisper-model PATH` | `analyze`、`inspect`、`plan`、`run` | ローカルの `whisper.cpp` モデルです。指定時は `whisper-cli` を使用します。素材に登録した文字起こし JSON が優先され、どちらもなければ文字起こしは省略されます。 |
| `--allow-codex` | `plan`、`run` | 編集指示、抽出フレーム、素材情報、文字起こし、音声の測定値を Codex に送信し、契約に応じて利用することを許可します。既定では映像分析の後、実況に必要な公開情報を Codex が Web で調べます。 |
| `--allow-codex` | `revise` | 修正指示、既存計画、プロジェクト指示、素材情報、参照 MP4 の静止画を Codex に送信し、契約に応じて利用することを許可します。 |
| `--no-web-research` | `plan`、`run` | 実況向けの Web 調査を省略します。 |
| `--web-images` | `plan`、`run` | Wikimedia Commons で補足画像を検索し、関連する場面に配置します。 |
| `--model NAME` | `plan`、`run`、`revise`、サムネイル生成時の `render` と `thumbnail` | Codex のモデル名です。省略時は Codex CLI の既定値です。 |
| `--observation-prompt PATH` | `plan`、`run` | 映像観察プロンプトを UTF-8 の Markdown で差し替えます。既定は [同梱の映像観察プロンプト](../pocoria/prompts/observe.md) です。 |
| `--editor-prompt PATH` | `plan`、`run` | 編集計画プロンプトを UTF-8 の Markdown で差し替えます。既定は [同梱の編集計画プロンプト](../pocoria/prompts/editor.md) です。 |
| `--report PATH` | `run`、`render`、`revise` | 編集内容、使用素材、台本、出力メディア情報を JSON に保存します。省略時はファイル出力を行いません。 |
| `--voicevox-url URL` | `run`、`render`、`revise` | VOICEVOX Engine の接続先です。計画に合成台詞がある場合は必須です。指定先に台詞とスタイル ID を送ります。 |
| `--max-segment-seconds SECONDS` | `run`、`render`、`revise`（動画修正時） | 書き出し区間の秒数の上限です。トランジションは一つの区間に収めるため、トランジション自体が上限より長い場合は区間を延ばします。 |
| `--no-segment-split` | `run`、`render`、`revise`（動画修正時） | 負荷の見積もりにかかわらず全編を一括で書き出します。メモリ不足を検知した場合はエラーで終了します。`--max-segment-seconds` と同時には指定できません。 |
| `--segment-budget-mib MIB` | `run`、`render`、`revise`（動画修正時） | 区間分割の推定負荷のしきい値です。正の整数を指定します。既定は768 MiB相当です。Linux・WSLでは、開始時の利用可能メモリの4分の1を上限にします。`--max-segment-seconds` と併用でき、`--no-segment-split` との併用は入力エラーになります。 |
| `--thumbnail` | `run`、`render`、`revise`（動画修正時） | 動画と一緒にサムネイルを生成します。サムネイル指示を省略すると、動画用の指示・編集計画・完成動画のプレビューから Codex が構成を決めます。 |
| `--thumbnail-instruction TEXT` | `run`、`render`、`revise`、`thumbnail` | サムネイルの生成・修正を自然言語で指示します。動画出力時に指定するとサムネイル生成も有効になります。 |
| `--thumbnail-only` | `revise` | サムネイルだけを修正します。動画編集計画や MP4 を再出力せず、`-o` は PNG の保存先になります。 |
| `--thumbnail-plan PATH` | `revise --thumbnail-only` | 修正元のサムネイル編集計画 JSON を指定します。そこに記録された参照ファイルも使います。 |

`run` の編集指示または `revise` の今回の修正指示に動画全体の尺を指定すると、台詞を合成してから実測の発話時間でタイムラインを組み、エンコード前に完成予定尺を確認します。予定尺が指定尺の90〜110%に入れば書き出します。範囲外なら台本や採用場面を見直し、再計算します。読み上げ速度は指定値または既定値を使います。見直しは最大3回です。

`plan` は初稿の編集計画を保存します。尺指定なしの `run` は、発話区間を超えた台詞を同じ区間と速度で最大3回再合成します。`render` と今回の修正指示に尺指定がない `revise` は、発話区間を超えた台詞の実測尺を表示して終了します。

書き出し時は素材の数や解像度から負荷を見積もり、負荷が大きい動画は時間区間に分けて順番に処理します。Linux・WSL では FFmpeg のメモリ使用量を監視し、上限に達した区間をさらに分割して再試行します。通常のログには区間の時刻と進捗を表示し、メモリ不足で再試行するときや強制終了時は、取得できた診断情報も表示します。

`--segment-budget-mib` は分割の判定に使う値です。FFmpeg の実測メモリ監視には、開始時の利用可能メモリの半分と3 GiBのうち小さい方を使います。

## 出力先と終了コード

- `plan` の `-o` または `run`、`revise` の `--plan` を省略すると `output/YYYYMMDDhhmmss_edit.json` に保存します。`run`、`render`、`revise` の `-o` を省略すると `output/YYYYMMDDhhmmss_video.mp4` に保存します。
- 自動出力では実行ディレクトリに `output/` を作成し、実行環境のローカル時刻を使います。`run` と `revise` で両方を省略した場合は日時と連番がそろいます。名前が重複する場合は `YYYYMMDDhhmmss_edit_2.json` のように拡張子の前に連番を付けます。
- 明示した出力パスは実行ディレクトリが基準です。必要な拡張子を付け、存在する親ディレクトリを指定してください。自動出力と併用する場合、直下の `output/` は同じ実行で作成されます。既存ファイルは上書きされません。プロジェクト内の素材リンクの相対パスはプロジェクトファイルの場所が基準です。
- サムネイル単独出力の `-o` は PNG のパスです。省略すると `output/YYYYMMDDhhmmss_thumbnail.png` に保存します。動画との同時生成では `video.mp4` に対して同じディレクトリに `video_thumbnail.png` を保存します。PNG と同名の JSON も生成し、同時生成で `--report` を指定した場合は `thumbnail` と `thumbnail_plan` に各パスを記録します。動画書き出し後にサムネイル生成が失敗した場合は、完成 MP4 を使って `thumbnail` で再試行できます。
- 進捗、分析結果、Codex の応答、調査で使用した出典、エラーは標準エラーに出ます。終了コードは成功 `0`、処理エラー `1`、引数の構文エラー `2`、中断 `130` です。
- 正常に完了すると、最後の標準エラーログに工程ごとの処理時間と消費トークン数、実行全体の処理時間と全消費トークン数が出ます。トークン数は Codex CLI が報告する入力と出力の合計で、再試行も含みます。Codex を呼び出さなかった工程は 0 です。使用量を取得できなかった呼び出しがある場合は、該当工程と全体を「不明」とし、取得分があれば併記します。

## 使用例

```bash
# 編集計画と完成動画を日時付きで自動保存
pocoria run input/instructions.md --allow-codex

# 計画を確認してからレンダリング
pocoria plan input/instructions.md --allow-codex -o output/edit.json
pocoria review input/instructions.md output/edit.json
pocoria render input/instructions.md output/edit.json -o output/video.mp4 --report output/report.json
pocoria verify output/video.mp4

# 自然言語で修正して別ファイルに保存
pocoria revise input/instructions.md output/edit.json \
  --instruction "リザルト画面の字幕を大きくして" --reference-video output/video.mp4 \
  --allow-codex --plan output/edit-revised.json -o output/video-revised.mp4

# 修正済みの計画に追加の変更を指示
pocoria revise input/instructions.md output/edit-revised.json \
  --instruction "BGMの音量を半分にして" --allow-codex

# 指定区間のローカル分析
pocoria inspect input/instructions.md game-a 42.5 48 --samples 10 -o output/detail.json
```

明示パスを使う例では、先に `output/` を用意してください。リポジトリには空の `output/` が含まれています。
