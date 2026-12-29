import importlib.util
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .media import PocoriaError, cache_key, ffmpeg, json_text, log, run
from .project import validate_text


FPS = 25
CACHE_VERSION = 2


class ManimUnavailable(PocoriaError):
    pass


def validate_assets(specs, registered, used):
    if len(specs) > 8:
        raise PocoriaError("Manim 素材は 1 計画につき 8 個まで指定できます")
    seen = set(registered)
    for spec in specs:
        asset_id = spec["id"]
        if not re.fullmatch(r"manim-[A-Za-z0-9_-]{1,58}", asset_id) or asset_id in seen:
            raise PocoriaError(f"Manim 素材 ID が無効または重複しています: {asset_id!r}")
        seen.add(asset_id)
        if asset_id not in used:
            raise PocoriaError(f"{asset_id}: Manim 素材を clips または images で使用してください")
        width, height = spec["width"], spec["height"]
        if not (16 <= min(width, height) <= max(width, height) <= 1920
                and width * height <= 1920 * 1080 and width % 2 == height % 2 == 0):
            raise PocoriaError(f"{asset_id}: Manim 素材の辺は 16–1920 の偶数、総画素数は 1920×1080 以下です")
        duration = spec["duration"]
        if spec["format"] == "png":
            if duration is not None:
                raise PocoriaError(f"{asset_id}: PNG の duration は null にしてください")
        elif (duration is None or not 1 / FPS <= duration <= 30
              or abs(duration * FPS - round(duration * FPS)) > 1e-6):
            raise PocoriaError(f"{asset_id}: アニメーションの duration は 0.04 秒刻みで 0.04–30 秒です")
        if not 1 <= len(spec["shapes"]) <= 32:
            raise PocoriaError(f"{asset_id}: 図形は 1–32 個指定してください")
        for index, shape in enumerate(spec["shapes"], 1):
            label = f"{asset_id}: 図形 {index}"
            if not (0 <= shape["x"] <= 1 and 0 <= shape["y"] <= 1
                    and 0.01 <= shape["width"] <= 1 and 0.01 <= shape["height"] <= 1
                    and -360 <= shape["rotation"] <= 360
                    and re.fullmatch(r"#[0-9a-fA-F]{6}", shape["color"])):
                raise PocoriaError(f"{label}: 座標、サイズ、角度、色を確認してください")
            text = shape["text"]
            if shape["kind"] == "text":
                if text is None or len(text) > 120:
                    raise PocoriaError(f"{label}: ラベルは 120 文字以内で指定してください")
                validate_text(text)
            elif text is not None:
                raise PocoriaError(f"{label}: text はラベルのみに指定してください")
            motion = shape["motion"]
            if motion is not None and (
                duration is None or not 0 <= motion["start"] < motion["end"] <= duration
                or not 0 <= motion["from_x"] <= 1 or not 0 <= motion["from_y"] <= 1
            ):
                raise PocoriaError(f"{label}: アニメーションの位置または時間を確認してください")


def render_asset(cache, spec):
    extension = spec["format"]
    destination = cache / "manim" / f"{cache_key(CACHE_VERSION, spec)}.{extension}"
    if destination.is_file():
        return destination
    if importlib.util.find_spec("manim") is None:
        raise ManimUnavailable("Manim 素材の生成には Manim が必要です。"
                               "Pocoria と同じ環境で python -m pip install '.[manim]' を実行してください")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".render-") as scratch:
        directory = Path(scratch).resolve()
        intermediate = directory / ("asset.mov" if extension == "gif" else f"asset.{extension}")
        log(f"Manim 素材を生成 {spec['id']} ({extension})")
        try:
            run([sys.executable, str(Path(__file__).resolve().with_name("manim_scene.py")), str(intermediate)],
                cwd=directory, stdin=json_text({**spec, "fps": FPS}))
            if not intermediate.is_file() or not intermediate.stat().st_size:
                raise PocoriaError(f"Manim の出力ファイルがありません: {intermediate.name}")
            artifact = intermediate
            if extension == "gif":
                artifact = directory / "asset.gif"
                ffmpeg(["-i", str(intermediate), "-filter_complex_threads", "1", "-filter_complex",
                        "[0:v]split[pixels][colors];[colors]palettegen=reserve_transparent=1[palette];"
                        "[pixels][palette]paletteuse=alpha_threshold=128", "-loop", "0", str(artifact)])
            artifact.replace(destination)
        except PocoriaError as error:
            raise PocoriaError(f"{spec['id']} の Manim 素材を生成できません\n{error}") from error
    return destination
