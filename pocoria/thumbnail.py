import re
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from .analysis import load_prompt
from .media import PocoriaError, ffmpeg, json_text, load_json, log, media_input, publish
from .project import (
    CROP, INT, NUMBER, PLAN, RECT, STRING, STYLE, Asset, array, check, nullable, obj, validate_plan,
)
from .render import Graph, Inputs, draw_layers
from .summary import measure


WIDTH, HEIGHT = 1280, 720
THUMBNAIL = obj(
    background=STRING,
    images=array(obj(
        asset=nullable(STRING), video_time=nullable(NUMBER), rect=RECT,
        z=INT, opacity=NUMBER, crop=nullable(CROP),
    )),
    titles=array(obj(text=STRING, style=STYLE)),
)
RESPONSE = obj(plan=nullable(THUMBNAIL), blockers=array(STRING))
SAVED = obj(
    project=nullable(STRING), edit=nullable(STRING), video=nullable(STRING), plan=THUMBNAIL,
)


def read_edit(path):
    edit = load_json(path)
    if isinstance(edit, dict):
        edit.pop("credits", None)
    check(edit, PLAN, "編集計画")
    return edit


def read_saved(path):
    saved = load_json(path)
    check(saved, SAVED, "サムネイル編集計画")
    sources = {key: (path.parent / saved[key]).resolve() if saved[key] else None
               for key in ("project", "edit", "video")}
    return saved["plan"], sources


def frame_image(asset, time, path, *, preview=False):
    args = [*media_input(asset.path, seek=time), "-map", f"0:{asset.info.video}", "-frames:v", "1"]
    if preview:
        args += ["-vf", "scale=w='min(768,iw)':h='min(768,ih)':force_original_aspect_ratio=decrease"]
    ffmpeg([*args, "-threads:v", "1", "-update", "1", str(path)])
    return path.is_file() and path.stat().st_size > 0


def thumbnail_layout(project, plan, video, duration, directory):
    check(plan, THUMBNAIL, "サムネイル編集計画")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", plan["background"]):
        raise PocoriaError("サムネイルの背景色は #RRGGBB で指定してください")
    if not plan["images"] and not plan["titles"]:
        raise PocoriaError("画像または見出しを指定してください")
    if len(plan["images"]) > 12 or len(plan["titles"]) > 8:
        raise PocoriaError("サムネイルには画像を最大 12 枚、見出しを最大 8 個指定できます")
    assets = project.assets.copy()
    images = []
    frames = {}
    for index, layer in enumerate(plan["images"]):
        if max(layer["rect"]["width"], layer["rect"]["height"]) > 8192:
            raise PocoriaError("サムネイルの画像配置は幅・高さとも 8192 ピクセル以下で指定してください")
        asset, time = layer["asset"], layer["video_time"]
        if (asset is None) == (time is None):
            raise PocoriaError("画像ごとに素材 ID または完成動画の時刻を指定してください")
        if time is not None:
            if video is None or not 0 <= time < duration:
                raise PocoriaError("サムネイルに使う時刻は完成動画の再生区間内で指定してください")
            # Generated IDs contain a colon, which is unavailable to registered assets.
            asset = f"thumbnail:frame:{index}"
            if time not in frames:
                path = directory / f"still-{index}.png"
                if not frame_image(video, time, path):
                    raise PocoriaError(f"完成動画の {time:g} 秒でフレームが取得できません")
                frames[time] = path
            assets[asset] = Asset(asset, frames[time], "image")
        images.append({
            **{key: layer[key] for key in ("rect", "z", "opacity", "crop")}, "asset": asset,
            "start": 0, "end": 1, "fade_in": 0, "fade_out": 0,
        })
    layout = {
        "output": {"width": WIDTH, "height": HEIGHT, "fps": "1", "duration": 1,
                   "fade_in": 0, "fade_out": 0},
        "clips": [], "images": images,
        "captions": [{**title, "start": 0, "end": 1} for title in plan["titles"]],
        "audio": [], "voices": [], "duck_gain": 1, "notes": [],
    }
    drawing_project = replace(project, assets=assets)
    return drawing_project, layout, validate_plan(drawing_project, layout)


@measure("サムネイル生成")
def generate(project, codex, instruction, destination, plan_path, *,
             edit, edit_path, movie, previous=None, include_project=True):
    video = Asset("完成動画", movie, "video") if movie else None
    duration = video.info.require_duration(movie) if video else None
    template = load_prompt("thumbnail.md")
    with TemporaryDirectory(dir=destination.parent, prefix=".pocoria-") as scratch:
        directory = Path(scratch)
        samples = {}
        if video:
            for index, fraction in enumerate((0, 0.15, 0.35, 0.55, 0.75, 0.9)):
                time = round(duration * fraction, 6)
                path = directory / f"preview-{index}.jpg"
                if frame_image(video, time, path, preview=True):
                    samples[time] = path
            if not samples:
                raise PocoriaError("完成動画からプレビュー画像を取得できません")

        assets = []
        asset_previews = {}
        for asset in project.assets.values():
            if asset.kind == "font":
                assets.append({"id": asset.id, "kind": asset.kind, "description": asset.description})
            elif asset.kind == "image":
                assets.append({
                    "id": asset.id, "kind": asset.kind, "description": asset.description,
                    "width": asset.info.width, "height": asset.info.height,
                })
                if len(asset_previews) < 8:
                    path = directory / f"asset-{len(assets)}.jpg"
                    if frame_image(asset, 0, path, preview=True):
                        asset_previews[asset.id] = path
        attached = [*samples.values(), *asset_previews.values()]
        data = {
            "instruction": (instruction or "").strip() or None,
            "project_instructions": project.instructions,
            "edit": edit,
            "movie_duration": duration,
            "image_times": list(samples),
            "asset_preview_ids": list(asset_previews),
            "assets": assets,
            "current_plan": previous,
        }
        issues = []
        for attempt in range(1, 4):
            log(f"Codex サムネイル編集計画 {attempt}/3")
            prompt = template + "\n\n" + json_text({**data, "previous_validation_issues": issues})
            result = codex.ask(prompt, RESPONSE, attached)
            if result["blockers"]:
                raise PocoriaError("サムネイルを作成できません\n" + "\n".join(result["blockers"]))
            plan = result["plan"]
            try:
                drawing_project, layout, timing = thumbnail_layout(
                    project, plan, video, duration, directory,
                )
            except PocoriaError as error:
                issues.append(str(error))
                log(f"サムネイル編集計画の検証エラー {error}")
            else:
                break
        else:
            raise PocoriaError("サムネイル編集計画が検証を通過しませんでした\n" + "\n".join(issues))

        inputs, graph = Inputs(), Graph()
        canvas = graph.add([], f"color=c=0x{plan['background'][1:]}:s={WIDTH}x{HEIGHT}:r=1")
        image = draw_layers(drawing_project, graph, inputs, canvas, layout, timing, directory, [])
        png = directory / "thumbnail.png"
        ffmpeg([
            *inputs.args, *graph.args(directory), "-map", f"[{image}]", "-frames:v", "1",
            "-pix_fmt", "rgb24", "-threads:v", "1", "-update", "1", str(png),
        ], cwd=directory)
        if not png.is_file() or not png.stat().st_size:
            raise PocoriaError("サムネイル画像を書き出せませんでした")

        saved = {
            "project": str(project.path) if include_project else None,
            "edit": str(edit_path) if edit_path else None,
            "video": str(movie) if movie else None,
            "plan": plan,
        }
        temporary_plan = directory / "thumbnail.json"
        temporary_plan.write_text(json_text(saved) + "\n", encoding="utf-8")
        publish(temporary_plan, plan_path)
        try:
            publish(png, destination)
        except (OSError, PocoriaError):
            if plan_path.exists() and plan_path.samefile(temporary_plan):
                plan_path.unlink()
            raise
    log(f"サムネイル画像 {destination}")
    log(f"サムネイル編集計画 {plan_path}")
