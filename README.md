# Pocoria

Codex と FFmpeg を使い、複数の元動画・素材・自然言語の指示から編集計画と MP4 を作る CLI です。

## 準備

WSL または Linux で Python 3.11 以上と `venv` を用意します。`ffmpeg` と `ffprobe` はシステムにインストールして `PATH` に置いてください。FFmpeg には `libx264`、`drawtext`、`xfade` が必要です。字幕用の日本語フォントをシステムにインストールするか、プロジェクトにフォントファイルを登録してください。Codex による計画作成には、画像入力と構造化出力に対応した、認証済みの Codex CLI を使用します。

初回はリポジトリのルートで仮想環境を作成し、Pocoria をインストールします。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
pocoria --help
```

新しいターミナルでは、リポジトリのルートで `source .venv/bin/activate` を実行してから、以降の `pocoria` コマンドを使います。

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

VOICEVOX の実況がある場合は `--voicevox-url http://127.0.0.1:50021` のように、起動済み Engine の接続先を指定します。合成済み WAV が消えていても、計画に保存された台詞とスタイル ID から再合成できます。台詞が割り当て時間を超えた場合は、実測尺と修正済み JSON のパスが表示されます。その JSON を使って台詞や発話区間を調整できます。

### 編集計画を直接修正してレンダリング

`render` は、渡した編集計画に従って MP4 を生成します。JSON を手で変更した場合や、同じ計画から MP4 を再生成するときに使います。音声合成が計画に含まれる場合は、起動済みの VOICEVOX Engine を明示します。

```bash
pocoria render input/instructions.md output/edit.json --voicevox-url http://127.0.0.1:50021
```

VOICEVOX が Windows 側にあり WSL から localhost で到達できない場合は、アクセスできる接続先を `--voicevox-url` に指定します。指定先には台詞とスタイル ID が送られます。合成した台詞が指定区間を超えると、`run` は Codex にその台詞を短く書き直させ、同じ区間・速度で最大 3 回再合成します。採用した台詞は編集計画とレポートに反映されます。再試行後も収まらない場合や、既存計画を `render` する場合の尺超過はエラーになります。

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
| Noto Sans CJK JP | 既定の日本語字幕フォント | SIL Open Font License 1.1。別のフォントを指定する場合は、そのフォントの条件を確認してください。 |
| Codex CLI と OpenAI サービス | 映像分析、編集計画の作成・修正 | Codex CLI のソースコードは Apache License 2.0。OpenAI サービスには利用者の契約に応じた利用規約が適用されます。 |
| whisper.cpp と Whisper モデル | 任意のローカル音声文字起こし | whisper.cpp と OpenAI Whisper のコードおよびモデルは MIT License。別配布元のモデルは各配布元の条件を確認してください。 |
| VOICEVOX と VOICEVOX Engine | 任意の音声合成 | ソフトウェア、Engine、音声ライブラリ、キャラクターごとの利用規約を確認してください。合成音声を利用・公開するときは、VOICEVOX と使用した話者のクレジットを表記してください。 |

OSS のライセンスや外部サービスの規約は更新されることがあります。再配布する場合は、実際に使用する各コンポーネントのバージョンと配布条件を確認してください。FFmpeg のビルドを同梱する場合は、該当ビルドのライセンス条件に従ってください。

VOICEVOX、音声合成結果、利用者が用意する動画・画像・音楽・音声・フォントその他の素材について、Pocoria の作者および貢献者は利用許諾、権利処理、クレジット、公開や収益化の可否を保証せず、それらに関する責任を負いません。利用者自身の責任で権利者の許諾と各素材・サービスの利用規約を確認し、許諾された範囲で使用してください。素材の権利処理と利用に関する責任は利用者にあります。
