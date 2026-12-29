import math
import re
from dataclasses import dataclass, field, replace
from fractions import Fraction
from functools import cached_property
from pathlib import Path

from .media import PocoriaError, cache_key, load_json, probe


ASSET_EXTENSIONS = {
    "video": {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"},
    "audio": {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus"},
    "font": {".ttf", ".otf", ".ttc"},
}
ASSET_LINK = re.compile(
    r"[-+*][ \t]+(?:(video|image|audio|font)[ \t]+)?"
    r"\[([A-Za-z0-9_-]{1,64})\]\((?:<([^<>]+)>|([^\s()<>]+))\)"
)
ASSET_METADATA = {"説明": "description", "文字起こし": "transcript"}


@dataclass(frozen=True)
class Asset:
    id: str
    path: Path
    kind: str
    description: str = ""
    transcript: Path | None = None

    @cached_property
    def is_gif(self):
        with self.path.open("rb") as source:
            return source.read(6) in {b"GIF87a", b"GIF89a"}

    @cached_property
    def info(self):
        info = probe(self.path, audio_only=self.kind == "audio")
        if self.kind in {"video", "image"} and info.video is None:
            raise PocoriaError(f"{self.id}: 映像ストリームがありません")
        if self.kind == "audio" and info.audio is None:
            raise PocoriaError(f"{self.id}: 音声ストリームがありません")
        return info


@dataclass
class Project:
    path: Path
    instructions: str
    assets: dict[str, Asset]
    cache: Path
    protected: set[Path] = field(default_factory=set)

    @property
    def sources(self):
        return [asset for asset in self.assets.values() if asset.kind == "video"]

    def asset(self, asset_id, kind):
        asset = self.assets.get(asset_id)
        if not asset or asset.kind != kind:
            raise PocoriaError(f"素材 {asset_id!r} が見つかりません (種類: {kind})")
        return asset

    def output(self, value, suffix):
        path = Path(value).absolute()
        if path.suffix.lower() != suffix:
            raise PocoriaError(f"出力先の拡張子には {suffix} を指定してください: {path}")
        resolved = path.resolve()
        if resolved in self.protected or self.cache.parent in resolved.parents:
            raise PocoriaError(f"入力またはキャッシュと出力先が重複しています: {path}")
        if path.exists() or path.is_symlink():
            raise PocoriaError(f"出力先は既に存在します: {path}")
        if not path.parent.is_dir():
            raise PocoriaError(f"出力先のディレクトリが存在しません: {path.parent}")
        return resolved


def markdown_assets(instructions):
    rows = []
    lines = instructions.splitlines(keepends=True)
    in_assets = False
    found_assets = False
    fence = ""
    for line_number, line in enumerate(lines, start=1):
        line = line.rstrip()
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker and not in_assets:
            fence = marker[1]
            continue
        if re.fullmatch(r" {0,3}##[ \t]+素材(?:[ \t]+#+)?", line):
            if found_assets:
                raise PocoriaError(f"{line_number} 行目: 「## 素材」は 1 か所にまとめてください")
            found_assets = in_assets = True
            continue
        if re.match(r" {0,3}#{1,2}[ \t]+", line):
            in_assets = False
        if not in_assets or not line:
            continue
        link = ASSET_LINK.fullmatch(line)
        if link:
            kind, asset_id, enclosed, plain = link.groups()
            path = enclosed if enclosed is not None else plain
            if kind is None:
                suffix = Path(path).suffix.lower()
                kind = next((name for name, extensions in ASSET_EXTENSIONS.items() if suffix in extensions), None)
            if kind is None:
                raise PocoriaError(f"{line_number} 行目: {asset_id} の素材リンクの前に種類を指定してください")
            rows.append({"id": asset_id, "kind": kind, "path": path})
            continue
        metadata = re.fullmatch(r"[ \t]{2,}[-+*][ \t]+([^:：]+)[:：][ \t]*(.*)", line)
        if metadata and rows and metadata[1] in {"利用条件", "クレジット"}:
            lines[line_number - 1] = ""
            continue
        if metadata and rows and metadata[1] in ASSET_METADATA and metadata[2]:
            field_name = ASSET_METADATA[metadata[1]]
            if field_name in rows[-1]:
                raise PocoriaError(f"{line_number} 行目: {metadata[1]} が重複しています")
            value = metadata[2].strip()
            if field_name == "transcript" and value.startswith("<") and value.endswith(">"):
                value = value[1:-1]
            rows[-1][field_name] = value
            continue
        raise PocoriaError(f"{line_number} 行目: 素材は `- [素材ID](ファイルパス)` の形式で指定してください")
    if not found_assets:
        raise PocoriaError("Markdown に「## 素材」を追加してください")
    return rows, "".join(lines)


def load_project(path):
    path = Path(path).resolve()
    cache_root = (path.parent / ".pocoria").resolve()
    if cache_root in path.parents:
        raise PocoriaError("プロジェクト入力をキャッシュ内に配置できません")
    cache = cache_root / cache_key(str(path))[:16]
    protected = {path}

    def local_file(value):
        if not isinstance(value, str) or not value.strip():
            raise PocoriaError("ファイル名を文字列で指定してください")
        if "://" in value:
            raise PocoriaError(f"ローカルファイルを指定してください: {value}")
        result = (path.parent / value).resolve()
        if not result.is_file():
            raise PocoriaError(f"ファイルが見つかりません: {result}")
        if cache_root in result.parents:
            raise PocoriaError(f"入力をキャッシュ内に配置できません: {result}")
        protected.add(result)
        return result

    if path.suffix.lower() in {".md", ".markdown"}:
        instructions = path.read_text(encoding="utf-8-sig")
        rows, instructions = markdown_assets(instructions)
    else:
        data = load_json(path)
        if not isinstance(data, dict) or set(data) != {"instructions", "assets"}:
            raise PocoriaError("プロジェクト JSON には instructions と assets を指定してください")
        instructions = local_file(data["instructions"]).read_text(encoding="utf-8-sig")
        rows = data["assets"]
        if not isinstance(rows, list):
            raise PocoriaError("assets は配列で指定してください")
    assets = {}
    for row in rows:
        allowed = {"id", "kind", "path", "description", "license", "credit", "transcript"}
        if not isinstance(row, dict) or not {"id", "kind", "path"} <= row.keys() <= allowed:
            raise PocoriaError("各素材に id、kind、path を指定してください")
        asset_id, kind = row["id"], row["kind"]
        if not isinstance(asset_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", asset_id):
            raise PocoriaError(f"素材 ID は英数字・ハイフン・アンダースコアで指定してください: {asset_id!r}")
        if asset_id in assets or not isinstance(kind, str) or kind not in ASSET_EXTENSIONS:
            raise PocoriaError(f"素材 ID の重複または未対応の種類: {asset_id}")
        description = row.get("description", "")
        if not isinstance(description, str):
            raise PocoriaError(f"{asset_id}: 素材情報は文字列で指定してください")
        transcript = None
        if "transcript" in row:
            if kind != "video":
                raise PocoriaError(f"{asset_id}: transcript は video のみ指定できます")
            transcript = local_file(row["transcript"])
        assets[asset_id] = Asset(asset_id, local_file(row["path"]), kind, description, transcript)
    return Project(path, instructions, assets, cache, protected)


def obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def array(items):
    return {"type": "array", "items": items}


def enum(*values):
    return {"type": "string", "enum": list(values)}


def nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


STRING = {"type": "string"}
NUMBER = {"type": "number"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
RECT = obj(x=INT, y=INT, width=INT, height=INT)
CROP = obj(x=NUMBER, y=NUMBER, width=NUMBER, height=NUMBER)
TIMED = {"start": NUMBER, "end": NUMBER}
FADES = {"fade_in": NUMBER, "fade_out": NUMBER}
STYLE = obj(x=INT, y=INT, z=INT, font=nullable(STRING), size=INT, color=STRING, outline=INT)
RANGE = obj(source=STRING, **TIMED, reason=STRING)
MANIM_ASSET = obj(
    id=STRING, format=enum("png", "gif", "mp4"),
    width=INT, height=INT, duration=nullable(NUMBER),
    shapes=array(obj(
        kind=enum("circle", "rectangle", "line", "arrow", "text"),
        x=NUMBER, y=NUMBER, width=NUMBER, height=NUMBER, color=STRING, rotation=NUMBER,
        text=nullable(STRING),
        motion=nullable(obj(**TIMED, from_x=NUMBER, from_y=NUMBER, fade_in=BOOL)),
    )),
)
WEB_IMAGE = obj(
    id=STRING, digest=STRING, title=STRING, author=STRING, source_url=STRING,
    license=STRING, license_url=STRING,
)


def plan_schema(*, require_optional_fields=False, include_manim=True):
    image = obj(
        asset=STRING, **TIMED, rect=RECT, z=INT, opacity=NUMBER, **FADES,
        crop={**nullable(CROP), "description": "元画像内の切り抜き範囲を比率で指定。画像全体を使う場合は null。"},
    )
    voice = obj(
        character=STRING, text=STRING, speaker=INT, **TIMED, volume=NUMBER, subtitle=nullable(STYLE),
        speech_text=nullable(STRING),
        speed={**nullable(NUMBER), "description": "VOICEVOX の読み上げ速度の倍率。指示がなければ null。"},
    )
    if not require_optional_fields:
        image["required"].remove("crop")
        voice["required"].remove("speech_text")
        voice["required"].remove("speed")
    schema = obj(
        output=obj(width=INT, height=INT, fps=STRING, duration=nullable(NUMBER), **FADES),
        clips=array(obj(
            source=STRING, **TIMED, speed=NUMBER, freeze=nullable(NUMBER),
            crop=nullable(CROP), rect=nullable(RECT), background=nullable(STRING),
            volume=NUMBER, **FADES,
            transition=obj(kind=enum("cut", "fade", "fadeblack", "wipeleft", "dissolve"), duration=NUMBER),
        )),
        images=array(image),
        captions=array(obj(text=STRING, **TIMED, style=STYLE)),
        audio=array(obj(
            asset=STRING, **TIMED, offset=NUMBER, volume=NUMBER, loop=BOOL,
            role=enum("music", "effect", "dialogue"), **FADES,
        )),
        voices=array(voice),
        duck_gain=NUMBER, notes=array(STRING),
    )
    if include_manim:
        schema["properties"]["manim_assets"] = array(MANIM_ASSET)
        if require_optional_fields:
            schema["required"].append("manim_assets")
    return schema


PLAN = plan_schema()
PLAN["properties"]["web_images"] = array(WEB_IMAGE)


def check(data, schema, label):
    if "anyOf" in schema:
        if data is not None:
            check(data, schema["anyOf"][0], label)
        return
    kind = schema["type"]
    if kind == "object" and isinstance(data, dict):
        fields = schema["properties"]
        missing = sorted(set(schema["required"]) - data.keys())
        extra = sorted(data.keys() - fields.keys())
        if missing or extra:
            raise PocoriaError(f"{label}: 不足 {missing} / 未定義 {extra}")
        for key, value in data.items():
            check(value, fields[key], f"{label}.{key}")
        return
    if kind == "array" and isinstance(data, list):
        for index, item in enumerate(data):
            check(item, schema["items"], f"{label}[{index}]")
        return
    types = {"integer": (int,), "number": (int, float), "string": (str,), "boolean": (bool,)}
    if type(data) not in types.get(kind, ()):
        raise PocoriaError(f"{label}: {kind} を指定してください")
    if kind in {"integer", "number"} and (abs(data) > 1e12 or not math.isfinite(data)):
        raise PocoriaError(f"{label}: 数値が有効範囲外です")
    if "enum" in schema and data not in schema["enum"]:
        raise PocoriaError(f"{label}: {schema['enum']} から選択してください")


def visual_asset_ids(plan):
    return ({clip["source"] for clip in plan["clips"]}
            | {clip["background"] for clip in plan["clips"] if clip["background"]}
            | {image["asset"] for image in plan["images"]})


def project_with_plan_assets(project, plan):
    from .manim_assets import render_asset, validate_assets
    from .web_images import cached_image

    check(plan, PLAN, "plan")
    specs = plan.get("manim_assets", [])
    web_images = plan.get("web_images", [])
    if not specs and not web_images:
        return project
    validate_assets(specs, project.assets, visual_asset_ids(plan))
    assets = project.assets.copy()
    for spec in specs:
        path = render_asset(project.cache, spec)
        kind = "video" if spec["format"] == "mp4" else "image"
        assets[spec["id"]] = Asset(spec["id"], path, kind, "Manim で生成")
    used_images = {image["asset"] for image in plan["images"]}
    used_images.update(clip["background"] for clip in plan["clips"])
    for entry in web_images:
        asset_id = entry["id"]
        if asset_id in assets or asset_id not in used_images:
            raise PocoriaError(f"Web 補足画像の素材 ID が重複しているか未使用です: {asset_id}")
        assets[asset_id] = cached_image(project.cache, entry)
    return replace(project, assets=assets)


@dataclass(frozen=True)
class Timing:
    fps: Fraction
    clips: list[int]
    transitions: list[int]
    frames: int

    @property
    def rate(self):
        return f"{self.fps.numerator}/{self.fps.denominator}"

    @property
    def duration(self):
        return self.seconds(self.frames)

    def seconds(self, frames):
        return float(frames / self.fps)


def validate_plan(project, plan):
    check(plan, PLAN, "plan")
    output = plan["output"]
    width, height = output["width"], output["height"]
    if min(width, height) < 16 or max(width, height) > 8192 or width % 2 or height % 2:
        raise PocoriaError("出力の幅と高さには 16–8192 の偶数を指定してください")
    rate = output["fps"]
    if not re.fullmatch(r"[0-9]{1,6}(?:/[0-9]{1,5})?", rate):
        raise PocoriaError("fps は数字または分数の文字列で指定してください")
    try:
        fps = Fraction(rate)
    except ZeroDivisionError as error:
        raise PocoriaError("fps の分母は 1 以上にしてください") from error
    if not 1 <= fps <= 120:
        raise PocoriaError("fps は 1–120 の範囲で指定してください")

    def frame_count(seconds):
        return math.floor(seconds * fps + 0.5)

    def rect(value):
        if value is None:
            return
        x, y = value["x"], value["y"]
        w, h = value["width"], value["height"]
        if min(w, h) < 2:
            raise PocoriaError("配置矩形の幅と高さは 2 ピクセル以上で指定してください")
        if not (x < width and y < height and x + w > 0 and y + h > 0):
            raise PocoriaError("配置矩形の一部が出力画面内に入るよう指定してください")

    def style(value):
        if value["font"] is not None:
            project.asset(value["font"], "font")
        if not (0 <= value["x"] < width and 0 <= value["y"] < height and 1 <= value["size"] <= height
                and 0 <= value["outline"] <= 20 and re.fullmatch(r"#[a-fA-F0-9]{6}", value["color"])):
            raise PocoriaError("字幕スタイルの座標、サイズ、縁取り、色を確認してください")

    def fades(item, duration):
        if min(item["fade_in"], item["fade_out"]) < 0 or item["fade_in"] + item["fade_out"] > duration + 1e-8:
            raise PocoriaError("フェード時間の合計が区間内に収まるよう指定してください")

    def gain(item):
        if not 0 <= item["volume"] <= 4:
            raise PocoriaError("volume は 0–4 の線形ゲインで指定してください")

    clips, transitions = [], []
    for index, clip in enumerate(plan["clips"]):
        source = project.asset(clip["source"], "video")
        total = source.info.require_duration(source.path)
        if not 0 <= clip["start"] < clip["end"] <= total + 1e-6:
            raise PocoriaError(f"クリップ {index + 1}: {source.id} の範囲 [0, {total:.3f}] を確認してください")
        if not 0.125 <= clip["speed"] <= 8:
            raise PocoriaError("speed は 0.125–8 で指定してください")
        duration = clip["freeze"]
        if duration is None:
            duration = (clip["end"] - clip["start"]) / clip["speed"]
        if duration <= 0:
            raise PocoriaError("freeze は正の秒数で指定してください")
        frames = frame_count(duration)
        if frames < 1:
            raise PocoriaError(f"クリップ {index + 1} が 1 フレーム未満です")
        clips.append(frames)
        transition = clip["transition"]
        overlap = frame_count(transition["duration"])
        if transition["kind"] == "cut":
            if transition["duration"] != 0:
                raise PocoriaError("cut の transition.duration は 0 にしてください")
        elif index == 0 or not 1 <= overlap < min(clips[-2:]) or overlap / fps > 60:
            raise PocoriaError("トランジションは 2 本目以降で、前後のクリップより短く、60 秒以内にしてください")
        transitions.append(overlap)
        rect(clip["rect"])
        if clip["background"] is not None:
            project.asset(clip["background"], "image")
        crop = clip["crop"]
        if crop and (
            min(crop["x"], crop["y"]) < 0 or min(crop["width"], crop["height"]) < 0.01
            or crop["x"] + crop["width"] > 1 + 1e-8 or crop["y"] + crop["height"] > 1 + 1e-8
        ):
            raise PocoriaError("crop は元映像内の比率 (0–1) で指定してください")
        gain(clip)
        fades(clip, frames / fps)
    if any(incoming + outgoing >= length for incoming, outgoing, length in
           zip(transitions, transitions[1:] + [0], clips)):
        raise PocoriaError("同じクリップ内で前後のトランジションが重なっています")
    if clips:
        frames = sum(clips) - sum(transitions)
    else:
        duration = output["duration"]
        if duration is None or duration <= 0 or (frames := frame_count(duration)) < 1:
            raise PocoriaError("clips が空の場合は output.duration に 1 フレーム以上の秒数を指定してください")
    timing = Timing(fps, clips, transitions, frames)
    if output["duration"] is not None and (
        output["duration"] <= 0 or frame_count(output["duration"]) != frames
    ):
        raise PocoriaError(f"指定した動画の長さとクリップの合計が一致しません ({timing.duration:.3f} 秒)")
    fades(output, timing.duration)
    if not 0 <= plan["duck_gain"] <= 1:
        raise PocoriaError("duck_gain は 0–1 で指定してください")

    for group in ("images", "captions", "audio", "voices"):
        for item in plan[group]:
            duration = item["end"] - item["start"]
            if not 0 <= item["start"] < item["end"] <= timing.duration + 1e-6:
                raise PocoriaError(f"{group} の表示・再生区間が出力の長さを超えています")
            if group == "images":
                project.asset(item["asset"], "image")
                rect(item["rect"])
                crop = item.get("crop")
                if crop is not None and (
                    not 0 <= crop["x"] < 1 or not 0 <= crop["y"] < 1
                    or min(crop["width"], crop["height"]) <= 0
                    or crop["x"] + crop["width"] > 1 or crop["y"] + crop["height"] > 1
                ):
                    raise PocoriaError("images[].crop は元画像内の比率 (0–1) で指定してください")
                fades(item, duration)
                if not 0 <= item["opacity"] <= 1:
                    raise PocoriaError("opacity は 0–1 で指定してください")
            elif group == "captions":
                style(item["style"])
                validate_text(item["text"])
            elif group == "audio":
                asset = project.asset(item["asset"], "audio")
                available = asset.info.require_duration(asset.path)
                if not 0 <= item["offset"] < available:
                    raise PocoriaError(f"{asset.id}: offset が元音声の範囲外です")
                if not item["loop"] and item["offset"] + duration > available + 0.025:
                    raise PocoriaError(f"{asset.id}: 音声の長さが不足しています")
                gain(item)
                fades(item, duration)
            else:
                gain(item)
                validate_text(item["text"])
                if item.get("speech_text") is not None:
                    validate_text(item["speech_text"])
                speed = item.get("speed")
                if speed is not None and speed <= 0:
                    raise PocoriaError("voices の speed は 0 より大きい倍率で指定してください")
                if not 0 <= item["speaker"] <= 2**31 - 1 or not item["character"].strip():
                    raise PocoriaError("実況にキャラクター名と VOICEVOX のスタイル ID を指定してください")
                if item["subtitle"] is not None:
                    style(item["subtitle"])
    return timing


def validate_text(text):
    if not text.strip() or "\0" in text:
        raise PocoriaError("空のテキストや NUL 文字は使えません")
