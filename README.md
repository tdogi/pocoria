# Pocoria

Codex と FFmpeg を使い、複数の元動画・素材・自然言語の指示から編集計画と MP4 を作る CLI です。

## 準備

以下のコマンドは Ubuntu 24.04 の WSL 2 または Ubuntu 24.04 の端末で実行します。Windows で WSL が未導入の場合は、管理者の PowerShell で `wsl --install -d Ubuntu-24.04` を実行し、Ubuntu の初期設定を済ませます。[Microsoft の WSL インストールガイド](https://learn.microsoft.com/windows/wsl/install)

### Python・FFmpeg・Pocoria

Pocoria には Python 3.11 以上と `venv` が必要です。Ubuntu の `ffmpeg` パッケージと、Manim Community の依存関係に必要な Cairo・Pango などの開発パッケージを導入します。確認コマンドでエンコーダーに `libx264`、フィルターに `drawtext` と `xfade` が表示されることを確認します。[Ubuntu の FFmpeg パッケージ](https://packages.ubuntu.com/noble/ffmpeg)

```bash
sudo apt update
sudo apt install python3 python3-venv python3-dev ffmpeg curl unzip ca-certificates \
  build-essential pkg-config libcairo2-dev libpango1.0-dev
python3 --version
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -encoders | grep -w libx264
ffmpeg -hide_banner -filters | grep -Ew 'drawtext|xfade'
```

リポジトリのルートで仮想環境を作成し、Pocoria をインストールします。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
pocoria --help
```

新しいターミナルでは、リポジトリのルートで `source .venv/bin/activate` を実行してから、以降の `pocoria` コマンドを使います。

### 使用フォントのインストール

フォントを指定しない字幕とサムネイル見出しには、Noto Sans CJK JP を使います。Ubuntu のパッケージから導入し、`fc-match` の出力に `Noto Sans CJK JP` が含まれることを確認します。[Ubuntu の Noto CJK パッケージ](https://packages.ubuntu.com/noble/fonts-noto-cjk)

```bash
sudo apt install fontconfig fonts-noto-cjk
fc-match 'Noto Sans CJK JP'
```

サムネイル用に Dela Gothic One、Mochiy Pop One、Zen Maru Gothic Black を使う場合は、Google Fonts の公式リポジトリから必要なファイルを取得します。[Dela Gothic One](https://github.com/google/fonts/tree/main/ofl/delagothicone) · [Mochiy Pop One](https://github.com/google/fonts/tree/main/ofl/mochiypopone) · [Zen Maru Gothic](https://github.com/google/fonts/tree/main/ofl/zenmarugothic)

```bash
font_dir="$HOME/.local/share/fonts/pocoria"
font_source=https://raw.githubusercontent.com/google/fonts/main/ofl
mkdir -p "$font_dir"
curl -fL "$font_source/delagothicone/DelaGothicOne-Regular.ttf" \
  -o "$font_dir/DelaGothicOne-Regular.ttf"
curl -fL "$font_source/mochiypopone/MochiyPopOne-Regular.ttf" \
  -o "$font_dir/MochiyPopOne-Regular.ttf"
curl -fL "$font_source/zenmarugothic/ZenMaruGothic-Black.ttf" \
  -o "$font_dir/ZenMaruGothic-Black.ttf"
```

ラノベPOP V2 を使う場合は、`LanobePOPv2.zip` を取得します。Windows のダウンロードフォルダに保存した例なので、`Windowsユーザー名` を実際の名前に置き換えます。[フロップデザイン公式配布ページ](https://booth.pm/ja/items/2328262)

```bash
font_dir="$HOME/.local/share/fonts/pocoria"
mkdir -p "$font_dir"
unzip -jn "/mnt/c/Users/Windowsユーザー名/Downloads/LanobePOPv2.zip" \
  '*LightNovelPOPv2.otf' -d "$font_dir"
```

追加したフォントを Fontconfig に認識させます。[Linux のユーザー単位のフォント設定](https://wiki.archlinux.org/title/Fonts)

```bash
fc-cache -f "$HOME/.local/share/fonts/pocoria"
fc-list -f '%{file}\t%{family}\t%{style}\n' | grep -F "$HOME/.local/share/fonts/pocoria/"
```

Pocoria で追加フォントを使うには、プロジェクトの素材として登録します。たとえば、リポジトリのルートで `cp "$HOME/.local/share/fonts/pocoria/DelaGothicOne-Regular.ttf" assets/` を実行し、`input/instructions.md` の `## 素材` に次のリンクを追加します。他の書体もファイル名と素材 ID を変えて登録できます。

```markdown
- [dela](../assets/DelaGothicOne-Regular.ttf)
```

サムネイル生成時に `--thumbnail-instruction "見出しにフォント素材 dela を使う"` を付けます。各書体の利用条件は [ライセンスと利用上の注意](#ライセンスと利用上の注意) を参照してください。

### Codex CLI

新しい編集計画の作成、自然言語での修正、サムネイル生成には、WSL 側にインストールした Codex CLI を使います。`codex login` で認証し、`codex login status` で状態を確認します。既存の編集計画から MP4 だけを出力する場合は、ローカルの `render` を使えます。[Codex CLI のインストール](https://learn.chatgpt.com/docs/codex/cli) · [Codex の認証](https://learn.chatgpt.com/docs/auth)

```bash
curl -fsSL https://chatgpt.com/codex/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
codex --version
codex login
codex login status
```

新しい端末で `codex` が見つからない場合は、インストーラーが案内するディレクトリをシェルの `PATH` に追加します。

### VOICEVOX Engine（音声合成を使う場合）

ここでは公式の CPU 版イメージを使います。WSL で Docker を利用できる状態にします。Windows の Docker Desktop を使う場合は、設定で WSL 2 ベースのエンジンと、使用中の Ubuntu に対する WSL Integration を有効にします。[Docker Desktop の WSL 2 設定](https://docs.docker.com/desktop/features/wsl/) · [VOICEVOX Engine の公式手順](https://github.com/VOICEVOX/voicevox_engine#docker-イメージ)

```bash
docker version
docker run --rm -p '127.0.0.1:50021:50021' voicevox/voicevox_engine:cpu-latest
```

Engine を起動したまま、別の WSL 端末でバージョンと利用できるスタイルを確認します。Pocoria の `run`・`render`・`revise` で音声合成する場合は、`--voicevox-url http://127.0.0.1:50021` を付けます。`/speakers` の `styles[].id` が話者のスタイル ID です。[VOICEVOX Engine API](https://voicevox.github.io/voicevox_engine/api/)

```bash
curl -fsS http://127.0.0.1:50021/version
curl -fsS http://127.0.0.1:50021/speakers | python3 -m json.tool
```

すでに Windows 版の VOICEVOX を使っている場合は、アプリを起動し、WSL から到達できる Engine の URL を指定できます。WSL のネットワークモードによって Windows 側の `localhost` への接続方法が変わります。[VOICEVOX の配布ページ](https://voicevox.hiroshiba.jp/) · [WSL のネットワーク設定](https://learn.microsoft.com/windows/wsl/networking)

### whisper.cpp（ローカル文字起こしを使う場合）

`whisper-cli` をビルドし、日本語対応の多言語モデル `base` を取得します。次の例では本体を `~/.local/src/whisper.cpp`、実行ファイルを `~/.local/bin` に置きます。[whisper.cpp の公式手順](https://github.com/ggml-org/whisper.cpp) · [公式モデル取得スクリプト](https://github.com/ggml-org/whisper.cpp/blob/master/models/download-ggml-model.sh)

```bash
sudo apt install build-essential cmake git
mkdir -p "$HOME/.local/src" "$HOME/.local/bin"
git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git "$HOME/.local/src/whisper.cpp"
(
  cd "$HOME/.local/src/whisper.cpp" || exit
  cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF
  cmake --build build --target whisper-cli --parallel
  sh ./models/download-ggml-model.sh base
  install -m 755 build/bin/whisper-cli "$HOME/.local/bin/whisper-cli"
)
export PATH="$HOME/.local/bin:$PATH"
whisper-cli --help
```

Pocoria のプロジェクトルートで `analyze`・`inspect`・`plan`・`run` に `--whisper-model "$HOME/.local/src/whisper.cpp/models/ggml-base.bin"` を付けると、元動画の音声をローカルで文字起こしします。登録済みの文字起こし JSON がある素材では、その JSON を優先します。

## 編集指示と素材

編集指示と元動画は `input/`、画像・音声・フォントなどは `assets/` に置けます。既定の生成先は `output/` です。これらのフォルダ内のファイルは `.gitkeep` を除いて Git の追跡対象外です。

`input/instructions.md` に、作りたい動画を自然言語で書き、`## 素材` に使うローカルファイルを Markdown リンクで並べます。CLI に渡す入力はこの Markdown ファイルです。

```markdown
# ゲーム実況のダイジェスト

game-a と game-b の見どころを使い、30 秒、1920×1080、30 fps の動画にしてください。
重要な場面には短い字幕を付け、最後に結果を見せてください。

## 素材

- [game-a](game-a.mp4)
- [game-b](<game b.mkv>)
  - 説明: 後半の録画
- [portrait](../assets/portrait.png)
- [background](../assets/background.jpg)
- [bgm](../assets/music.wav)
- [jp](../assets/japanese.ttf)
```

パスは Markdown ファイルからの相対パス、または絶対パスです。空白や括弧を含むパスは `<` と `>` で囲みます。リンクのラベルは素材 ID です。半角英数字、ハイフン、アンダースコアで一意に付けます。元動画の登録は任意です。元動画がない場合は、画像・音声素材、字幕、ナレーションを黒背景に合成して解説動画などを作れます。素材の種類は一般的な拡張子から判定します。判定できない場合は `- video [game-a](media/game-a.bin)` のように、リンクの前に `video`、`image`、`audio`、`font` のいずれかを指定します。各素材には任意で説明を記載できます。

実況が必要ならキャラクターの役割・口調、VOICEVOX スタイル ID、立ち絵の素材 ID を記載します。手持ちの実況音声は音声素材として指定できます。作成済みの `project.json` も引き続き使用できます。

VOICEVOX の読み上げ速度は「VOICEVOX は全体を 1.2 倍速、案内役だけ 0.9 倍速」のように編集指示に記載できます。`plan` と `run` は倍率を台詞ごとに編集計画の `voices[].speed` に保存します。指示ファイルの速度を変更したら編集計画を作り直してください。

VOICEVOX を使う動画では、冒頭から最後までの字幕を既定で読み上げます。字幕の台詞が未指定の場合は、素材で確認できる内容から台詞を作ります。タイトルは画面表示のみです。読み上げを省きたい画面テキストや区間があれば、編集指示に記載できます。

既定の編集プロンプトでは、通常字幕と VOICEVOX 字幕の色や表示位置を頻繁に変えず、出力サイズに対して文字が小さくなりすぎないように指示します。

## 作成と修正

```bash
pocoria run input/instructions.md --allow-codex
```

実行ディレクトリの `output/` に、同じ実行時刻を使った `YYYYMMDDhhmmss_edit.json` と `YYYYMMDDhhmmss_video.mp4` が作られます。`output/` がなければ自動で作成されます。実際のファイル名は実行時のログで確認できます。

### 図形とアニメーション

`plan` と `run` は編集指示と登録素材を読み、新しい図形やアニメーションが必要かを判断します。たとえば「開始から 3 秒間、円、矢印、日本語のラベルで処理の流れを元映像に重ね、矢印を左から右に動かす」と書けます。静止図は透過 PNG、重ねるアニメーションは透過 GIF、独立したアニメーションは無音 MP4 としてローカルで生成します。

生成内容は編集計画 JSON の `manim_assets` に保存されます。`review` で定義と素材のキャッシュ先を確認できます。`render` はキャッシュを再利用し、必要に応じて保存した定義から Manim で素材を再生成します。図形生成の判断には、通常の編集計画と同じ `--allow-codex` を使います。

### サムネイル

`run`、`render`、`revise` に `--thumbnail` を付けると、動画と同時に 1280×720 のサムネイル PNG を作ります。Codex が動画用の指示、編集計画、完成動画のプレビューから見出しと構図を考え、FFmpeg が立ち絵などの画像、見出し文字、必要に応じて完成動画のフレームを合成します。登録したフォントも使用できます。

```bash
pocoria run input/instructions.md --allow-codex --thumbnail
pocoria render input/instructions.md output/edit.json --allow-codex \
  --thumbnail-instruction "立ち絵を右に置き、左に「初クリア！」と大きく表示"
```

既存の動画編集計画や MP4 から、サムネイルだけを生成できます。`--edit` と `--reference-video` は片方でも使えます。立ち絵やフォントを使う場合は、素材を登録したプロジェクトを渡します。

```bash
pocoria thumbnail input/instructions.md --edit output/edit.json \
  --reference-video output/video.mp4 --allow-codex -o output/cover.png
pocoria revise --thumbnail-only --thumbnail-plan output/cover.json \
  --thumbnail-instruction "見出しを黄色にする" --allow-codex -o output/cover-revised.png
```

PNG と同じ場所に同名のサムネイル編集計画 JSON を保存します。動画と同時に作る場合は `video_thumbnail.png` と `video_thumbnail.json` のように動画名を使います。`revise --thumbnail-only` はサムネイル編集計画に記録された参照ファイルを使い、新しい PNG と JSON を出力します。指示を省略すると、既存の構成をもとに Codex が改善案を考えます。

サムネイル生成の `--allow-codex` は、指定した指示、プロジェクトの指示、編集計画、素材情報、登録画像と完成動画のプレビューを Codex に送信する許可です。

### 編集計画を確認してから生成

計画を確認してからレンダリングする場合は、次のように分けて実行します。

```bash
pocoria plan input/instructions.md --allow-codex -o output/edit.json
pocoria review input/instructions.md output/edit.json
pocoria render input/instructions.md output/edit.json -o output/video.mp4 --report output/report.json
pocoria verify output/video.mp4
```

完成動画を見て修正を指示する場合は [自然言語で修正](#自然言語で修正) を参照してください。すべての引数、オプション、既定値は [CLI API リファレンス](docs/cli-reference.md) に記載しています。

`plan` と `run` の `--allow-codex` は、元動画から抽出した静止フレーム、Markdown の全文（記載した素材パスを含む）、素材情報、文字起こし、音声の測定値を Codex に送り、契約に応じた利用が発生することを許可する指定です。元動画ファイルと音声ファイルのレンダリングはローカルで行います。

`plan` と `run` は、映像分析の後に実況・解説に必要な公開情報を Web で調査します。検索に必要な公開用語を抽出し、確認した事実・出典・不明点を編集計画に反映します。Web 調査を省くには `--no-web-research` を指定します。

動画の内容に合う補足画像も検索して挿入するには `--web-images` を追加します。採用した画像の出典・作者・ライセンスは `review` で確認できます。[補足画像の利用方法](docs/cli-reference.md#web-の補足画像を挿入する)

標準エラーには、区間ごとのフレーム数・シーン変化・音声の測定値、Codex の観察結果・Web 調査結果・編集計画の応答を出します。観察結果をキャッシュから読み込んだ場合や、検証に失敗した場合も表示します。

### Codex 向けプロンプト

`plan` と `run` は、同梱の [映像観察プロンプト](pocoria/prompts/observe.md) と [編集計画プロンプト](pocoria/prompts/editor.md) を使います。調整するときは、既定の Markdown をコピーして編集し、差し替えるファイルを指定します。

```bash
pocoria plan input/instructions.md --allow-codex \
  --observation-prompt prompts/observe.md \
  --editor-prompt prompts/editor.md
```

各オプションは個別に指定できます。UTF-8 の Markdown を使い、相対パスはコマンドを実行するディレクトリから指定してください。Pocoria が各プロンプトの末尾に実行時データを JSON で追加します。`instructions.md` に書いた動画ごとの編集要望は、編集計画用データに含まれます。映像観察プロンプトの内容を変えると、変更前の区間観察は再利用されません。

### 自然言語で修正

`revise` は自然言語の指示に沿って編集計画を修正し、修正済みの JSON と MP4 を書き出します。生成時のプロジェクト、登録素材、編集計画 JSON が必要です。上の例で作成した `output/edit.json` を修正する場合は、次のように実行します。

```bash
pocoria revise input/instructions.md output/edit.json \
  --instruction "12秒付近の字幕を大きくして、BGMの音量を半分にして" \
  --allow-codex --plan output/edit-revised.json -o output/video-revised.mp4
```

時刻は完成動画の先頭が基準です。「リザルト画面の字幕を下に移して」のように画面を手がかりに指示する場合は、編集計画に対応する完成 MP4 を `--reference-video` で指定できます。Codex には修正指示、編集計画、プロジェクトの指示と素材情報、参照用の MP4 を指定した場合はそこから抽出した静止画が送られます。

`--plan` と `-o` を省略すると、日時付きのファイルが `output/` に作られます。続けて修正する場合は、修正済みの JSON を次の `revise` の位置引数に渡します。

VOICEVOX の実況がある場合は `--voicevox-url http://127.0.0.1:50021` のように、起動済み Engine の接続先を指定します。合成済み WAV が消えていても、計画に保存された台詞とスタイル ID から再合成できます。

### 動画全体の尺を指定する

`run` の編集指示や、`revise` の今回の修正指示に「動画は5分」のように書くと、指定尺の±10%を目標にします。台詞の合成後に実測した発話時間でタイムラインを組み、エンコード前に完成予定尺を確認します。長すぎる場合は台本全体から重複する説明などを削り、短すぎる場合は素材で確認できる内容を補います。読み上げ速度は指定値または既定値を使い、間は場面や会話に必要な分だけ取ります。

書き出し前に完成予定尺を確認し、範囲外の場合は最大3回見直します。範囲に入った計画だけを書き出します。見直し後も範囲に収まらなければ、予定尺を表示して編集計画を保存します。`plan` は尺を見積もった初稿を保存するコマンドです。`run` は単独で尺の確認と書き出しまで行います。

### 編集計画を直接修正してレンダリング

`render` は、渡した編集計画に従って MP4 を生成します。JSON を手で変更した場合や、同じ計画から MP4 を再生成するときに使います。音声合成が計画に含まれる場合は、起動済みの VOICEVOX Engine を明示します。

```bash
pocoria render input/instructions.md output/edit.json --voicevox-url http://127.0.0.1:50021
```

VOICEVOX が Windows 側にあり WSL から localhost で到達できない場合は、アクセスできる接続先を `--voicevox-url` に指定します。指定先には台詞とスタイル ID が送られます。動画全体の尺を指定していない `run` では、台詞が計画の発話区間を超えた場合、同じ区間と速度で台詞を短縮し、最大3回再合成します。既存計画を `render` する場合や今回の修正指示に尺指定がない `revise` では、台詞が発話区間を超えたときに実測結果を表示します。

`edit.json` のコピーを修正して `review` と `render` を実行できます。クリップの順序や再生区間、フェード、画像、字幕、音量、音声の開始時刻を変更できます。すべてのフィールドと型は `pocoria schema` で確認できます。

GIF を画像レイヤーやクリップの背景に指定すると、GIF のフレーム間隔と透過を保ち、表示区間の終わりまで繰り返し再生します。

立ち絵などの画像の一部を表示するには、`images[].crop` に元画像の左上を基準とした位置と大きさを 0〜1 の比率で指定します。たとえば、元画像の右半分を使う場合は `"crop": {"x": 0.5, "y": 0, "width": 0.5, "height": 1}` と指定します。切り抜いた画像は透過と縦横比を保って、出力ピクセル単位の `rect` に収まります。省略または `null` の場合は元画像全体を使います。

`images[].rect` と `clips[].rect` は、矩形の一部が出力画面内にあれば、画面端からはみ出して配置できます。左端や上端からはみ出す場合は負の `x` や `y` を指定します。画面外にはみ出した部分は書き出し時に切れるため、立ち絵の腰を画面下端に合わせると、腰から上だけを表示できます。

VOICEVOX の読みを調整するには、`voices[].text` に字幕の表記を残し、`voices[].speech_text` に実際に読み上げる台詞全文を指定します。たとえば字幕を「HPが1減る」と表示したまま、「エイチピーがいちへる」と読ませられます。`speech_text` が省略または `null` の場合は `text` を読み上げます。

既存の編集計画から再レンダリングするときは、`voices[].speed` を正の数に変更して読み上げ速度を調整できます。省略または `null` の場合は VOICEVOX Engine の既定速度を使います。

| フィールド | 意味 |
| --- | --- |
| `output` | 幅、高さ、FPS、目標尺、全体のフェード。FPS は `"30"` または `"30000/1001"` のような文字列。`clips` が空の場合は `duration` に完成尺を指定。クリップから尺を算出する場合は `null` |
| `clips` | 元動画の開始・終了、速度、静止秒数、クロップ、配置矩形、背景、音量、クリップごとのフェードと入りのトランジション。リプレイは同じ元動画の区間を再度指定 |
| `images` / `captions` | 完成動画での開始・終了と配置。より大きい `z` が手前。画像の矩形は出力ピクセル、画像のクロップは元画像に対する比率 |
| `audio` / `voices` | 完成動画内の配置と音量。追加音声は素材内開始時刻、ループ、フェード、役割を指定可能。合成した実況の字幕は発話長で終了 |
| `duck_gain` | 実況中に元音声と BGM に適用するゲイン。1 で等倍 |
| `notes` | 編集上の判断・懸念事項 |

時間は秒です。トランジションの時間は前後のクリップが重なります。出力は H.264/AAC の MP4 です。映像に関する位置やタイミングはフレーム単位、音声はサンプル単位で処理します。出力先を明示する場合は、既存ファイルと異なる名前を指定してください。

## ローカル分析

```bash
pocoria analyze input/instructions.md -o output/analysis.json
pocoria inspect input/instructions.md game-a 42.5 48 --samples 10 -o output/detail.json
```

`analyze` は元動画を既定で 30 秒ずつ処理します。定間隔フレーム、シーン変化、音量・無音区間を抽出します。`inspect` は指定区間を調べ、書き出した静止フレームのパスを JSON に記録します。短い場面を調べるには `--window` や `--samples` を調整してください。サンプル間の細かな動きや、文字起こしがない音声の内容には確認が必要です。

音声中の発言内容を使いたい場合は、元動画の素材リンクの下に、インデントして `- 文字起こし: media/speech.json` を追加できます。文字起こしファイルの形式は `[{"start": 1.2, "end": 2.8, "text": "最初の発言"}]` です。あるいは `whisper-cli` を PATH に置き、すでに取得したモデルファイルを `--whisper-model /path/to/model.bin` で指定するとローカルで文字起こしします。生成した文字起こしは誤認識を含む場合があります。

分析結果、Codex の区間観察、レンダリング済みのクリップと合成音声は、プロジェクトの隣にある `.pocoria/` にキャッシュされます。指示や字幕だけを変えた場合は対応する分析結果やクリップを再利用します。元動画や素材は読み取り専用として扱い、進捗と処理失敗は標準エラーに表示します。

## ライセンスと利用上の注意

Pocoria のソースコードと同梱プロンプトは MIT License で提供します。詳細は [LICENSE](LICENSE) を参照してください。

Pocoria は次の外部ソフトウェアやサービスを利用します。これらは Pocoria に同梱せず、各提供元のライセンスや利用規約が適用されます。

| ソフトウェア・サービス | 用途 | ライセンス・利用条件 |
| --- | --- | --- |
| Python 3.11 以上 | 実行環境 | PSF License |
| setuptools | インストール時のビルド | MIT License |
| FFmpeg / ffprobe | メディア情報の取得、分析、動画の書き出し | FFmpeg 本体は構成により LGPL または GPL。`libx264` を有効にしたビルドは GPL 条件が適用されます。 |
| Noto Sans CJK JP | 既定の字幕・サムネイル用フォント | [SIL Open Font License 1.1](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |
| Dela Gothic One | 任意のサムネイル用フォント | [SIL Open Font License 1.1](https://github.com/google/fonts/blob/main/ofl/delagothicone/OFL.txt) |
| Mochiy Pop One | 任意のサムネイル用フォント | [SIL Open Font License 1.1](https://github.com/google/fonts/blob/main/ofl/mochiypopone/OFL.txt) |
| Zen Maru Gothic Black | 任意のサムネイル用フォント | [SIL Open Font License 1.1](https://github.com/google/fonts/blob/main/ofl/zenmarugothic/OFL.txt) |
| ラノベPOP V2 | 任意のサムネイル用フォント | M+ FONTS 派生。配布元は動画や商用デジタルコンテンツでの使用を明記し、任意のクレジット表記を歓迎しています。[フロップデザインの利用条件](https://booth.pm/ja/items/2328262) |
| Codex CLI と OpenAI サービス | 映像分析、編集計画の作成・修正 | Codex CLI のソースコードは Apache License 2.0。OpenAI サービスには利用者の契約に応じた利用規約が適用されます。 |
| whisper.cpp と Whisper モデル | 任意のローカル音声文字起こし | whisper.cpp と OpenAI Whisper のコードおよびモデルは MIT License。別配布元のモデルは各配布元の条件を確認してください。 |
| VOICEVOX と VOICEVOX Engine | 任意の音声合成 | ソフトウェア、Engine、音声ライブラリ、キャラクターごとの利用規約を確認してください。合成音声を利用・公開するときは、VOICEVOX と使用した話者のクレジットを表記してください。 |

OSS のライセンスや外部サービスの規約は更新されることがあります。再配布する場合は、実際に使用する各コンポーネントのバージョンと配布条件を確認してください。FFmpeg のビルドを同梱する場合は、該当ビルドのライセンス条件に従ってください。

上記5書体で描画した字幕・タイトル・サムネイルは、収益化する YouTube 動画でも使用でき、フォントのクレジットは任意です。OFL のフォントファイル自体を再配布する場合は、著作権表示とライセンス文書を同梱します。動画中のゲーム映像・BGM・立ち絵などは、それぞれの商用利用条件が適用されます。[OFL 公式 FAQ](https://openfontlicense.org/ofl-faq/) · [ラノベPOP V2 の利用条件](https://booth.pm/ja/items/2328262) · [YouTube の収益化要件](https://support.google.com/youtube/answer/2490020?hl=ja)

VOICEVOX、音声合成結果、利用者が用意する動画・画像・音楽・音声・フォントその他の素材について、Pocoria の作者および貢献者は利用許諾、権利処理、クレジット、公開や収益化の可否を保証せず、それらに関する責任を負いません。利用者自身の責任で権利者の許諾と各素材・サービスの利用規約を確認し、許諾された範囲で使用してください。素材の権利処理と利用に関する責任は利用者にあります。
