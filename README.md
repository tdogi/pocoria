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

## プロジェクトと指示

`project.json` を作成します。素材のパスはこのファイルからの相対パス、または絶対パスです。ID はプロジェクト内で一意にします。説明、利用条件、クレジットは任意項目で、登録内容を計画作成とレポートに使用します。

```json
{
  "instructions": "instructions.md",
  "assets": [
    {"id": "game-a", "kind": "video", "path": "media/game-a.mp4", "license": "自分で収録。配信ガイドラインを確認済み"},
    {"id": "game-b", "kind": "video", "path": "media/game-b.mkv", "description": "後半の録画"},
    {"id": "portrait", "kind": "image", "path": "media/portrait.png", "credit": "立ち絵: 作者名"},
    {"id": "background", "kind": "image", "path": "media/background.jpg"},
    {"id": "bgm", "kind": "audio", "path": "media/music.wav", "license": "許諾内容を記入", "credit": "楽曲名 / 作者名"},
    {"id": "jp", "kind": "font", "path": "media/japanese.ttf"}
  ]
}
```

`instructions.md` には、たとえば「game-a と game-b の見どころを使い、30 秒、1920×1080、30 fps の動画にする。重要な場面には短い字幕を付け、最後に結果を見せる」のように書きます。実況が必要ならキャラクターの役割・口調、許諾を確認した VOICEVOX スタイル ID、立ち絵の素材 ID を指定します。手持ちの実況音声は `audio` 素材として直接使えます。

## 作成と修正

```bash
pocoria run project.json --allow-codex --plan edit.json -o video.mp4 --report report.json
```

計画を確認してからレンダリングする場合は、次のように分けて実行します。

```bash
pocoria plan project.json --allow-codex -o edit.json
pocoria review project.json edit.json
pocoria render project.json edit.json -o video.mp4 --report report.json
pocoria verify video.mp4
```

`--allow-codex` は、元動画から抽出した静止フレーム、指示、素材情報、文字起こし、音声の測定値を Codex に送り、契約に応じた利用が発生することを許可する指定です。元動画ファイルと音声ファイルのレンダリングはローカルで行います。計画作成時に矛盾、必須素材の不足、確認できない場面が見つかった場合は、診断を標準エラーまたは計画の確認事項に記録します。

音声合成が計画に含まれる場合は、起動済みの VOICEVOX Engine を明示します。

```bash
pocoria render project.json edit.json -o video.mp4 --voicevox-url http://127.0.0.1:50021
```

VOICEVOX が Windows 側にあり WSL から localhost で到達できない場合は、アクセスできる接続先を `--voicevox-url` に指定します。指定先には台詞とスタイル ID が送られます。合成した台詞が指定区間を超える場合は、音声を途中で切らずにエラーを出します。キャラクターの利用条件と表記はレポートを確認してください。

`edit.json` のコピーを修正して `review` と `render` を実行できます。クリップの順序や再生区間、フェード、画像、字幕、音量、音声の開始時刻を変更できます。すべてのフィールドと型は `pocoria schema` で確認できます。

| フィールド | 意味 |
| --- | --- |
| `output` | 幅、高さ、FPS、目標尺、全体のフェード。FPS は `"30"` または `"30000/1001"` のような文字列。指定尺がない場合の `duration` は `null` |
| `clips` | 元動画の開始・終了、速度、静止秒数、クロップ、画面内矩形、背景、音量、クリップごとのフェードと入りのトランジション。リプレイは同じ元動画の区間を再度指定 |
| `images` / `captions` | 完成動画での開始・終了と配置。より大きい `z` が手前。画像の矩形はピクセル、クロップは元画面に対する比率 |
| `audio` / `voices` | 完成動画内の配置と音量。追加音声は素材内開始時刻、ループ、フェード、役割を指定可能。合成した実況の字幕は発話長で終了 |
| `duck_gain` | 実況中に元音声と BGM に適用するゲイン。1 で等倍 |
| `notes` / `credits` | 編集上の判断・懸念事項、掲載するクレジット |

時間は秒です。トランジションの時間は前後のクリップが重なります。出力は H.264/AAC の MP4 です。映像に関する位置やタイミングはフレーム単位、音声はサンプル単位で処理します。出力する MP4 や JSON には既存ファイルと異なる名前を指定してください。

## ローカル分析

```bash
pocoria analyze project.json -o analysis.json
pocoria inspect project.json game-a 42.5 48 --samples 10 -o detail.json
```

`analyze` は元動画を既定で 30 秒ずつ処理します。定間隔フレーム、シーン変化、音量・無音区間を抽出します。`inspect` は指定区間を調べ、書き出した静止フレームのパスを JSON に記録します。短い場面を調べるには `--window` や `--samples` を調整してください。サンプル間の細かな動きや、文字起こしがない音声の内容には確認が必要です。

音声中の発言内容を使いたい場合は、`video` 素材に `"transcript": "speech.json"` を追加できます。形式は `[{"start": 1.2, "end": 2.8, "text": "最初の発言"}]` です。あるいは `whisper-cli` を PATH に置き、すでに取得したモデルファイルを `--whisper-model /path/to/model.bin` で指定するとローカルで文字起こしします。生成した文字起こしは誤認識を含む場合があります。

分析結果、Codex の区間観察、レンダリング済みのクリップと合成音声は、プロジェクトの隣にある `.pocoria/` にキャッシュされます。指示や字幕だけを変えた場合は対応する分析結果やクリップを再利用します。元動画や素材は読み取り専用として扱い、進捗と処理失敗は標準エラーに表示します。
