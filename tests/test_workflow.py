import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from contextlib import chdir
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from pocoria.analysis import Codex, EditDraft
from pocoria.cli import main
from pocoria.manim_assets import validate_assets
from pocoria.media import PocoriaError, RenderMemoryError, load_json, probe
from pocoria.project import STRING, check, load_project, obj, validate_plan
from pocoria.render import render as render_video
from pocoria.summary import record_tokens
from pocoria.voice import SpeechTooLong


def command(*args):
    return subprocess.run(args, check=True, capture_output=True)


def ffmpeg(*args):
    return command("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args)


def wav(samples):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(samples)
    return data.getvalue()


def silence():
    return wav(b"\x00" * 24000)


def voice_signal():
    cycle = [round(8000 * math.sin(math.tau * sample / 24)) for sample in range(24)]
    return wav(struct.pack("<24h", *cycle) * 500)


class LocalVoicevox(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == "/version"
        self.send(200, b'"test"')

    def do_POST(self):
        if self.path.startswith("/audio_query?speaker=3&text="):
            self.server.spoken_texts.append(parse_qs(urlsplit(self.path).query)["text"][0])
            self.send(200, b'{"speedScale":1,"pitchScale":0.1}')
        elif self.path == "/synthesis?speaker=3":
            parameters = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert parameters.pop("pitchScale") == 0.1
            self.send(200, self.speech_audio(parameters["speedScale"]))
        else:
            self.send(404, b"")

    def send(self, status, data):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(data)

    def speech_audio(self, speed):
        assert speed == 1
        return voice_signal()

    def log_message(self, format, *args):
        pass


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class Workflow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.project = self.root / "project.json"
        self.plan = self.root / "plan.json"
        self.first = self.root / "red clip.mp4"
        self.second = self.root / "blue clip.mkv"
        self.caption = {"x": 16, "y": 42, "z": 4, "font": None,
                        "size": 18, "color": "#FFFFFF", "outline": 1}
        ffmpeg("-f", "lavfi", "-i", "color=red:s=160x90:r=25:d=3",
               "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-shortest",
               "-c:v", "libx264", "-c:a", "aac", str(self.first))
        ffmpeg("-f", "lavfi", "-i", "color=blue:s=128x96:r=15:d=3",
               "-c:v", "ffv1", str(self.second))
        # PPM written below and encoded as PNG to exercise a local still-image input.
        ppm = self.root / "green.ppm"
        ppm.write_bytes(b"P6\n16 16\n255\n" + bytes([0, 255, 0]) * 16 * 16)
        ffmpeg("-i", str(ppm), "-frames:v", "1", "-update", "1", str(self.root / "green%.png"))
        (self.root / "voice.wav").write_bytes(silence())
        (self.root / "instructions.md").write_text("赤、青、赤の順に 4.5 秒。青の上に緑の四角を表示。")
        self.project.write_text(json.dumps({
            "instructions": "instructions.md",
            "assets": [
                {"id": "red", "kind": "video", "path": self.first.name, "license": "自作"},
                {"id": "blue", "kind": "video", "path": self.second.name},
                {"id": "green", "kind": "image", "path": "green%.png", "credit": "green credit"},
                {"id": "voice", "kind": "audio", "path": "voice.wav"},
            ],
        }))
        self.edit = {
            "output": {"width": 160, "height": 90, "fps": "24", "duration": 4.5,
                       "fade_in": 0.125, "fade_out": 0.125},
            "clips": [
                self.clip("red", 0.25, 2.25),
                self.clip("blue", 0, 1, speed=0.5, transition={"kind": "fade", "duration": 0.5},
                          crop={"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.8},
                          background="green", rect={"x": 20, "y": 10, "width": 120, "height": 70}),
                self.clip("red", 1, 2, freeze=1),
            ],
            "images": [{"asset": "green", "start": 2.25, "end": 3.25,
                        "rect": {"x": 60, "y": 20, "width": 30, "height": 30},
                        "z": 1, "opacity": 1, "fade_in": 0.125, "fade_out": 0.125, "crop": None}],
            "audio": [{"asset": "voice", "role": "music", "start": 0.25, "end": 4,
                       "offset": 0.125, "volume": 0.25, "loop": True, "fade_in": 0.125,
                       "fade_out": 0.25}],
            "captions": [{"text": "100% : 雨\n字幕", "start": 2.25, "end": 3.25, "style": self.caption}],
            "voices": [], "notes": [], "duck_gain": 0.3,
        }
        self.plan.write_text(json.dumps(self.edit))

    @staticmethod
    def clip(source, start, end, **kwargs):
        return {
            "source": source, "start": start, "end": end, "speed": 1, "freeze": None,
            "crop": None, "rect": None, "background": None, "volume": 1,
            "fade_in": 0, "fade_out": 0, "transition": {"kind": "cut", "duration": 0},
            **kwargs,
        }

    def cli(self, *args, expected=0, env=None):
        result = subprocess.run([sys.executable, "-m", "pocoria", *map(str, args)],
                                capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, expected, result.stderr)
        return result

    @staticmethod
    def pixel(path, time, x, y):
        frame = ffmpeg("-ss", str(time), "-i", str(path), "-frames:v", "1",
                       "-pix_fmt", "rgb24", "-f", "rawvideo", "-").stdout
        location = (y * 160 + x) * 3
        return tuple(frame[location:location + 3])

    @staticmethod
    def manim_spec(name, format, color, y):
        static = format == "png"
        return {
            "id": f"manim-{name}", "format": format, "width": 160, "height": 90,
            "duration": None if static else 1,
            "shapes": [{
                "kind": "rectangle", "x": 0.5 if static else 0.75, "y": y,
                "width": 0.16, "height": 0.18, "color": color, "rotation": 0, "text": None,
                "motion": None if static else {"start": 0, "end": 0.8, "from_x": 0.25, "from_y": y, "fade_in": False},
            }],
        }

    def test_manim_validation_rejects_unused_duplicate_and_invalid_motion(self):
        spec = self.manim_spec("flow", "gif", "#00FF00", 0.3)
        used = {"manim-flow"}
        with self.assertRaisesRegex(PocoriaError, "重複"):
            validate_assets([spec, spec], {}, used)
        with self.assertRaisesRegex(PocoriaError, "使用"):
            validate_assets([spec], {}, set())
        spec["shapes"][0]["motion"]["end"] = 2
        with self.assertRaisesRegex(PocoriaError, "時間"):
            validate_assets([spec], {}, used)

    def test_manim_dependency_error_is_only_reported_for_generated_assets(self):
        project = self.root / "diagram.md"
        project.write_text("図を表示。\n\n## 素材\n", encoding="utf-8")
        spec = self.manim_spec("diagram", "png", "#00FF00", 0.5)
        plan = {**self.edit, "manim_assets": [spec], "clips": [], "audio": [], "captions": [],
                "images": [{**self.edit["images"][0], "asset": spec["id"]}]}
        response = {"plan": plan, "investigate": [], "blockers": []}
        output = self.root / "diagram.json"
        with (patch.object(Codex, "ask", return_value=response) as ask,
              patch("pocoria.manim_assets.importlib.util.find_spec", return_value=None) as dependency,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            args = ["plan", str(project), "--allow-codex", "--no-web-research", "-o", str(output)]
            self.assertEqual(main(args), 1)
            ask.assert_called_once()
            self.assertIn("python -m pip install .", stderr.getvalue())
            self.assertFalse(output.exists())
            plan.update(manim_assets=[], images=[])
            self.assertEqual(main(args), 0)
            dependency.assert_called_once_with("manim")
        self.assertNotIn("manim_assets", load_json(output))

    def test_run_generates_manim_assets_and_render_recreates_them_locally(self):
        project = self.root / "animation.md"
        project.write_text("青い四角が動く映像に、緑の動く四角と黄色の図を重ねる。\n\n## 素材\n",
                           encoding="utf-8")
        specs = [self.manim_spec("still", "png", "#FFFF00", 0.5),
                 self.manim_spec("overlay", "gif", "#00FF00", 0.25),
                 self.manim_spec("clip", "mp4", "#0000FF", 0.75)]
        for spec in specs[1:]:
            spec["duration"] = 1.12
        plan = {
            **self.edit, "output": {"width": 160, "height": 90, "fps": "25", "duration": 1,
                                    "fade_in": 0, "fade_out": 0},
            "clips": [self.clip("manim-clip", 0, 1)], "audio": [], "captions": [],
            "images": [{
                "asset": spec["id"], "start": 0, "end": 1,
                "rect": {"x": 0, "y": 0, "width": 160, "height": 90}, "z": index,
                "opacity": 1, "fade_in": 0, "fade_out": 0, "crop": None,
            } for index, spec in enumerate(specs[:2])],
            "manim_assets": specs,
        }

        def answer(_, prompt, schema, images=(), *, web_search=False):
            payload = json.loads(prompt.rsplit("\n\n", 1)[1])
            self.assertIn("青い四角", payload["instructions"])
            self.assertIn("明記は不要", payload["manim_guidelines"])
            self.assertFalse(payload["assets"])
            response = {"plan": plan, "investigate": [], "blockers": [], "target_duration_seconds": None}
            check(response, schema, "Codex response")
            return response

        edit = self.root / "manim.json"
        first = self.root / "manim.mp4"
        with (patch.object(Codex, "ask", answer), patch("sys.stderr", new_callable=io.StringIO) as stderr):
            result = main(["run", str(project), "--allow-codex", "--no-web-research",
                           "--plan", str(edit), "-o", str(first)])
        self.assertEqual(result, 0, stderr.getvalue())
        review = json.loads(self.cli("review", project, edit).stdout)
        self.assertEqual(review["manim_assets"], specs)
        for asset in review["assets"]:
            path = Path(asset["file"])
            if path.suffix in {".gif", ".mp4"}:
                self.assertAlmostEqual(probe(path).duration, 1.12)
            path.unlink()
        second = self.root / "recreated.mp4"
        self.cli("render", project, edit, "-o", second)
        for movie in (first, second):
            self.assertEqual(probe(movie).duration, 1)
            for time, x in ((0, 40), (0.92, 120)):
                with self.subTest(movie=movie.name, time=time):
                    self.assertGreater(self.pixel(movie, time, x, 22)[1], 180)
                    self.assertGreater(self.pixel(movie, time, x, 68)[2], 180)
                    self.assertLess(max(self.pixel(movie, time, 160 - x, 22)), 60)
                    red, green, blue = self.pixel(movie, time, 80, 45)
                    self.assertGreater(min(red, green), 180)
                    self.assertLess(blue, 60)

    def test_web_images_run_review_and_offline_render(self):
        png_url = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Green.png"
        source = "https://commons.wikimedia.org/wiki/File:Green.png"
        api_page = {
            "title": "File:Green.png", "index": 2, "imageinfo": [{
                "url": png_url, "descriptionurl": source, "size": 250, "width": 16, "height": 16,
                "mime": "image/png", "extmetadata": {
                    "LicenseShortName": {"value": "CC BY 4.0"},
                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                    "Artist": {"value": "<b>Example</b>"},
                    "ImageDescription": {"value": "Green square"},
                },
            }],
        }
        unlicensed_info = {**api_page["imageinfo"][0], "extmetadata": {}}
        unlicensed = {**api_page, "index": 1, "imageinfo": [unlicensed_info]}
        searches = []

        def fetch(url, limit):
            if url == png_url:
                return (self.root / "green%.png").read_bytes()
            parts = urlsplit(url)
            self.assertEqual(parts.netloc, "commons.wikimedia.org")
            query = parse_qs(parts.query)["gsrsearch"][0]
            searches.append(query)
            if query == "green square close-up":
                return b'{"error":{"code":"cirrussearch-too-busy-error"}}'
            if query == "blue square close-up" and searches.count(query) == 1:
                return b'{"error":{"code":"maxlag"}}'
            available = {"green square", "blue square close-up", "blue square"}
            pages = [unlicensed, api_page] if query in available else [unlicensed]
            return json.dumps({"query": {"pages": pages}}).encode()

        def answer(_, prompt, schema, images=(), *, web_search=False):
            self.assertFalse(web_search)
            if images:
                return {"events": [], "summary": "赤い元動画", "uncertainties": []}
            if prompt.startswith("動画を理解しやすくする"):
                payload = json.loads(prompt.rsplit("\n\n", 1)[1])
                self.assertEqual(payload["observations"][0]["observation"]["summary"], "赤い元動画")
                layer = {"start": 0.5, "end": 1.25, "z": 1,
                         "rect": {"x": 60, "y": 20, "width": 30, "height": 30}}
                response = {"images": [
                    {**layer, "query": "green square close-up", "fallback_query": "green square"},
                    {**layer, "query": "missing image", "fallback_query": "missing picture"},
                    {**layer, "query": "blue square close-up", "fallback_query": "blue square"},
                ]}
            elif prompt.startswith("各候補一覧から"):
                options = json.loads(prompt.rsplit("\n\n", 1)[1])
                if len(options) == 2:
                    self.assertEqual(options[0]["query"], "green square close-up")
                    self.assertEqual(options[0]["search_query"], "green square")
                    self.assertEqual(options[1]["search_query"], "blue square close-up")
                    self.assertEqual([row["title"] for row in options[0]["candidates"]], ["Green.png"])
                    response = {"candidates": [0, None]}
                else:
                    self.assertEqual(len(options), 1)
                    self.assertEqual(options[0]["query"], "blue square close-up")
                    self.assertEqual(options[0]["search_query"], "blue square")
                    response = {"candidates": [None]}
            else:
                edit = {**self.edit, "output": {**self.edit["output"], "duration": 2},
                        "clips": [self.clip("red", 0, 2)], "images": [], "captions": [],
                        "audio": [], "manim_assets": []}
                response = {"plan": edit, "investigate": [], "blockers": [], "target_duration_seconds": None}
            check(response, schema, "Codex response")
            return response

        saved = self.root / "web.json"
        movie = self.root / "web.mp4"
        with (patch.object(Codex, "ask", answer), patch("pocoria.web_images.fetch", side_effect=fetch),
              patch("pocoria.web_images.sleep") as sleep,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main(["run", str(self.project), "--allow-codex", "--no-web-research",
                                   "--web-images", "--plan", str(saved), "-o", str(movie)]), 0, stderr.getvalue())
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(searches, ["green square close-up", "green square close-up", "green square",
                                    "missing image", "missing picture", "blue square close-up",
                                    "blue square close-up", "blue square"])
        edit = load_json(saved)
        self.assertIn("missing image", edit["notes"][0])
        self.assertIn("missing picture", edit["notes"][0])
        self.assertIn("検索語: blue square", edit["notes"][1])
        self.assertEqual(len(edit["images"]), 1)
        report = json.loads(self.cli("review", self.project, saved).stdout)
        entry = report["web_images"][0]
        self.assertEqual((entry["source_url"], entry["author"], entry["license"]), (source, "Example", "CC BY 4.0"))
        path = Path(next(row["file"] for row in report["assets"] if row["id"] == entry["id"]))
        rerendered = self.root / "rerendered.mp4"
        with (patch.object(Codex, "ask", side_effect=AssertionError("unexpected Codex call")),
              patch("pocoria.web_images.fetch", side_effect=AssertionError("unexpected network call")),
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main(["render", str(self.project), str(saved), "-o", str(rerendered)]),
                             0, stderr.getvalue())
        for output in (movie, rerendered):
            self.assertGreater(self.pixel(output, 0.25, 70, 30)[0], 180)
            self.assertGreater(self.pixel(output, 0.75, 70, 30)[1], 180)
            self.assertGreater(self.pixel(output, 1.5, 70, 30)[0], 180)
        path.unlink()
        self.assertIn("Web 補足画像のキャッシュ", self.cli("review", self.project, saved, expected=1).stderr)

    def test_render_reedit_synchronize_and_preserve_input(self):
        original = self.first.read_bytes()
        del self.edit["images"][0]["crop"]
        self.plan.write_text(json.dumps({**self.edit, "credits": ["旧クレジット"], "notes": ["編集メモ"]}))
        movie, report = self.root / "movie.mp4", self.root / "report.json"
        self.cli("render", self.project, self.plan, "-o", movie, "--report", report)
        self.assertEqual(self.first.read_bytes(), original)
        data = load_json(report)
        self.assertEqual(data["frame_count"], 108)
        self.assertNotIn("credits", data)
        self.assertEqual(data["warnings"], ["編集メモ"])
        self.assertTrue(all(set(asset) == {"id", "file", "kind"} for asset in data["assets"]))
        review = json.loads(self.cli("review", self.project, self.plan).stdout)
        self.assertEqual(review, {key: value for key, value in data.items() if key not in {"movie", "media"}})
        self.assertEqual(probe(movie).duration, 4.5)
        verified = self.cli("verify", movie)
        self.assertIsInstance(json.loads(verified.stdout), dict)
        self.assertRegex(verified.stderr.splitlines()[-1], r"全体\s+\d+\.\d{3} 秒 / 0 トークン")
        self.assertGreater(self.pixel(movie, 0.5, 80, 45)[0], 200)
        red, _, blue = self.pixel(movie, 1.75, 80, 45)
        self.assertTrue(70 < red < 190 and 70 < blue < 190, (red, blue))
        self.assertGreater(self.pixel(movie, 2.0, 80, 45)[2], 200)
        self.assertGreater(self.pixel(movie, 2.5, 62, 22)[1], 200)
        self.assertGreater(self.pixel(movie, 2.5, 2, 2)[1], 200)
        self.assertGreater(self.pixel(movie, 3.75, 80, 45)[0], 200)
        pixels = ffmpeg("-ss", "2.5", "-i", str(movie), "-frames:v", "1",
                        "-pix_fmt", "rgb24", "-f", "rawvideo", "-").stdout
        self.assertTrue(any(min(pixels[i:i + 3]) > 200
                            for i in range(42 * 160 * 3, 82 * 160 * 3, 3)))

        self.edit["captions"][0]["text"] = "修正版"
        self.plan.write_text(json.dumps(self.edit))
        revised = self.cli("render", self.project, self.plan, "-o", self.root / "revision.mp4")
        self.assertEqual(revised.stderr.count("クリップのキャッシュを再利用"), 3)
        self.assertIn("既に存在", self.cli("render", self.project, self.plan, "-o", movie, expected=1).stderr)
        self.cli("render", self.project, self.plan, "-o", self.first, expected=1)
        self.assertEqual(self.first.read_bytes(), original)

    def test_render_clips_placements_at_the_output_edges(self):
        clip_rect = {"x": -20, "y": -10, "width": 120, "height": 68}
        self.edit["clips"] = [self.clip("red", 0, 3, rect=clip_rect)]
        self.edit["output"]["duration"] = 3
        layer = {**self.edit["images"][0], "start": 0, "end": 3}
        self.edit.update(audio=[], captions=[], images=[
            {**layer, "rect": {"x": -16, "y": -16, "width": 40, "height": 40}},
            {**layer, "rect": {"x": 144, "y": 70, "width": 176, "height": 176}},
        ])
        self.plan.write_text(json.dumps(self.edit))
        movie = self.root / "off-canvas.mp4"
        self.cli("review", self.project, self.plan)
        self.cli("render", self.project, self.plan, "-o", movie)
        self.assertEqual(probe(movie).duration, 3)
        self.assertGreater(self.pixel(movie, 1, 4, 4)[1], 200)
        self.assertGreater(self.pixel(movie, 1, 28, 28)[0], 200)
        self.assertLess(max(self.pixel(movie, 1, 112, 28)), 30)
        self.assertLess(max(self.pixel(movie, 1, 140, 86)), 30)
        self.assertGreater(self.pixel(movie, 1, 156, 86)[1], 200)

    def test_review_rejects_invisible_or_degenerate_rectangles(self):
        project = load_project(self.project)
        for item in (self.edit["clips"][1], self.edit["images"][0]):
            original = item["rect"]
            for change, message in (
                ({"x": 160}, "一部が出力画面内"),
                ({"y": 90}, "一部が出力画面内"),
                ({"x": -original["width"]}, "一部が出力画面内"),
                ({"y": -original["height"]}, "一部が出力画面内"),
                ({"width": 1}, "2 ピクセル以上"),
                ({"height": 0}, "2 ピクセル以上"),
            ):
                with self.subTest(asset=item.get("asset", item.get("source")), change=change):
                    item["rect"] = {**original, **change}
                    with self.assertRaisesRegex(PocoriaError, message):
                        validate_plan(project, self.edit)
            item["rect"] = original

    def test_render_crops_image_before_fitting_and_preserves_transparency(self):
        raw = self.root / "portrait.rgba"
        red = bytes((255, 0, 0, 255)) * 16
        green = bytes((0, 255, 0, 255)) * 16
        transparent = bytes(4) * 16
        raw.write_bytes((red + green) * 16 + (red + transparent) * 16)
        portrait = self.root / "green%.png"
        ffmpeg("-f", "rawvideo", "-pixel_format", "rgba", "-video_size", "32x32",
               "-i", str(raw), "-frames:v", "1", "-update", "1", str(portrait))
        original = portrait.read_bytes()
        self.edit.update(clips=[], audio=[], captions=[])
        image = self.edit["images"][0]
        image["rect"] = {"x": 60, "y": 20, "width": 40, "height": 40}
        crop = {"x": 0.5, "y": 0, "width": 0.5, "height": 1}
        image["crop"] = crop
        self.plan.write_text(json.dumps(self.edit))
        movie = self.root / "cropped.mp4"
        self.cli("render", self.project, self.plan, "-o", movie)
        self.assertGreater(self.pixel(movie, 2.5, 62, 24)[1], 200)
        self.assertLess(max(self.pixel(movie, 2.5, 84, 24)), 30)
        self.assertLess(max(self.pixel(movie, 2.5, 62, 53)), 30)
        self.assertEqual(portrait.read_bytes(), original)

        for invalid in ({"x": -0.1}, {"width": 0}, {"height": 0}, {"width": 0.6}, {"y": 0.1}):
            with self.subTest(invalid=invalid):
                image["crop"] = {**crop, **invalid}
                self.plan.write_text(json.dumps(self.edit))
                review = self.cli("review", self.project, self.plan, expected=1)
                self.assertIn("images[].crop", review.stderr)

    def test_render_loops_gif_layers_and_clip_backgrounds(self):
        raw = self.root / "animation.rgba"
        gif = self.root / "animation.bin"
        transparent = bytes(4) * 16
        green = (bytes((0, 255, 0, 255)) * 16 + transparent) * 32
        blue = (bytes((0, 0, 255, 255)) * 16 + transparent) * 32
        raw.write_bytes(green + blue)
        # Frames last 0.16 and 0.32 seconds. The GIF itself specifies a finite repeat count.
        ffmpeg("-f", "rawvideo", "-pixel_format", "rgba", "-video_size", "32x32", "-framerate", "25",
               "-i", str(raw), "-filter_complex_threads", "1", "-filter_complex",
               "setpts=4*N,split[pixels][colors];[colors]palettegen[palette];[pixels][palette]paletteuse",
               "-fps_mode", "passthrough", "-loop", "1", "-final_delay", "32", "-f", "gif", str(gif))
        manifest = load_json(self.project)
        manifest["assets"].append({"id": "animated", "kind": "image", "path": gif.name})
        self.project.write_text(json.dumps(manifest))
        clip = self.clip("red", 0, 2, background="animated",
                         rect={"x": 40, "y": 22, "width": 80, "height": 46})
        self.edit["output"] = {"width": 160, "height": 90, "fps": "25", "duration": 4,
                               "fade_in": 0, "fade_out": 0}
        self.edit["clips"] = [clip, clip]
        self.edit["images"] = [
            {"asset": "animated", "start": 0.44, "end": 2.8,
             "rect": {"x": 56, "y": 28, "width": 32, "height": 32},
             "z": 1, "opacity": 1, "fade_in": 0.08, "fade_out": 0.12, "crop": None},
            {"asset": "animated", "start": 0.44, "end": 2.8,
             "rect": {"x": 90, "y": 28, "width": 32, "height": 32},
             "z": 1, "opacity": 1, "fade_in": 0.08, "fade_out": 0.12,
             "crop": {"x": 0.25, "y": 0, "width": 0.5, "height": 1}},
        ]
        self.edit["audio"] = []
        self.edit["captions"] = []
        self.plan.write_text(json.dumps(self.edit))
        movie = self.root / "animated.mp4"
        self.cli("render", self.project, self.plan, "-o", movie)
        self.assertEqual(probe(movie).duration, 4)

        # Verify the layer's timing, the variable frame lengths and the repeats beyond the GIF's limit.
        for time, channel in ((0.4, 0), (0.44, 0), (0.56, 1), (0.64, 2), (0.88, 2),
                              (0.96, 1), (1.64, 2), (2.84, 0)):
            with self.subTest(layer_time=time):
                pixel = self.pixel(movie, time, 62, 36)
                self.assertGreater(pixel[channel], 180, pixel)
        red, green, blue = self.pixel(movie, 0.48, 62, 36)
        self.assertTrue(65 < red < 190 and 65 < green < 190 and blue < 60, (red, green, blue))
        red, green, blue = self.pixel(movie, 2.76, 62, 36)
        self.assertTrue(red > 125 and green < 60 and 35 < blue < 160, (red, green, blue))
        self.assertGreater(self.pixel(movie, 0.64, 80, 36)[0], 180)
        self.assertGreater(self.pixel(movie, 0.56, 93, 36)[1], 180)
        self.assertGreater(self.pixel(movie, 1.64, 93, 36)[2], 180)
        self.assertGreater(self.pixel(movie, 0.64, 100, 36)[0], 180)

        # The same GIF restarts in the next clip, even when the cached clip is reused.
        for time, channel in ((0.12, 1), (0.24, 2), (0.52, 1), (1.2, 2), (2.12, 1), (2.24, 2)):
            with self.subTest(background_time=time):
                pixel = self.pixel(movie, time, 8, 8)
                self.assertGreater(pixel[channel], 180, pixel)
        self.assertLess(max(self.pixel(movie, 0.24, 150, 8)), 30)
        split = self.root / "animated-split.mp4"
        self.cli("render", self.project, self.plan, "-o", split, "--max-segment-seconds", "1.1")
        for time in (1.04, 1.08, 1.12, 1.16, 2.16, 2.2, 2.24, 2.76):
            with self.subTest(split_time=time):
                for x in (8, 62, 93):
                    expected = self.pixel(movie, time, x, 36)
                    actual = self.pixel(split, time, x, 36)
                    self.assertLessEqual(max(abs(a - b) for a, b in zip(actual, expected)), 10)

    def test_local_analysis_and_codex_consent(self):
        output = self.root / "analysis.json"
        analyzed = self.cli("analyze", self.project, "--samples", 2, "-o", output)
        self.assertEqual(analyzed.stdout, "")
        self.assertIn("ローカル分析結果 red", analyzed.stderr)
        for field in ('"frame_count": 2', '"scene_changes"', '"audio"', '"transcript_count": null'):
            self.assertIn(field, analyzed.stderr)
        windows = load_json(output)
        self.assertEqual([window["source"] for window in windows], ["red", "blue"])
        self.assertTrue(windows[0]["audio"]["stream"])
        self.assertFalse(windows[1]["audio"]["stream"])
        self.assertTrue(Path(windows[1]["frames"][0]["file"]).is_file())
        manifest = load_json(self.project)
        manifest["assets"][0]["id"] = "red-renamed"
        self.project.write_text(json.dumps(manifest))
        renamed = self.root / "renamed.json"
        cached = self.cli("analyze", self.project, "--samples", 2, "-o", renamed)
        self.assertIn("ローカル分析 キャッシュ再利用 red-renamed", cached.stderr)
        self.assertEqual(load_json(renamed)[0]["source"], "red-renamed")
        manifest["assets"][0]["id"] = "red"
        self.project.write_text(json.dumps(manifest))
        inspected = self.cli("inspect", self.project, "red", 0.25, 1.25, "--samples", 2,
                             "-o", self.root / "detail.json")
        self.assertIn("ローカル分析結果 red 0.25–1.25 秒", inspected.stderr)
        planned = self.root / "planned.json"
        self.assertIn("--allow-codex",
                      self.cli("plan", self.project, "-o", planned, expected=1).stderr)
        self.assertFalse(planned.exists())

    def test_markdown_instructions_run_without_project_json(self):
        directory = self.root / "markdown"
        directory.mkdir()
        instructions = directory / "instructions.md"
        transcript = directory / "speech data.json"
        transcript.write_text(json.dumps([{"start": 0.5, "end": 1, "text": "録画開始"}]))
        markdown = (
            "# 編集指示\n\n赤、青、赤の順に 4.5 秒。青の上に緑の四角を表示。\n\n"
            "```markdown\n## 素材\n- [example](example.mp4)\n```\n\n"
            "## 素材\n\n"
            "- [red](<../red clip.mp4>)\n"
            "  - 説明: 前半の録画\n"
            "  - 利用条件: 自作\n"
            "  - 文字起こし: <speech data.json>\n"
            f"- video [blue](<{self.second}>)\n"
            "- [green](../green%.png)\n"
            "  - クレジット: green credit\n"
            "- [voice](../voice.wav)\n\n"
            "## 仕上げ\n\n字幕を読みやすく。\n"
        )
        instructions.write_text(markdown, encoding="utf-8-sig")
        editor_calls = []

        def answer(_, prompt, schema, images=()):
            if images:
                return {"events": [], "summary": "色のついた画面", "uncertainties": []}
            payload = json.loads("{" + prompt.split("\n{", 1)[1])
            editor_calls.append(payload)
            return {"plan": self.edit, "blockers": [], "investigate": []}

        plan, movie, report = (directory / name for name in ("edit.json", "video.mp4", "report.json"))
        with patch.object(Codex, "ask", answer):
            self.assertEqual(main(["run", str(instructions), "--allow-codex", "--samples", "2",
                                   "--no-web-research", "--plan", str(plan), "-o", str(movie),
                                   "--report", str(report)]), 0)
        self.assertEqual(len(editor_calls), 1)
        payload = editor_calls[0]
        expected_instructions = markdown.replace("  - 利用条件: 自作\n", "")
        expected_instructions = expected_instructions.replace("  - クレジット: green credit\n", "")
        self.assertEqual(payload["instructions"], expected_instructions)
        self.assertEqual([asset["id"] for asset in payload["assets"]], ["red", "blue", "green", "voice"])
        self.assertEqual(payload["assets"][0]["description"], "前半の録画")
        self.assertTrue(all(not {"license", "credit"} & asset.keys() for asset in payload["assets"]))
        self.assertEqual(payload["evidence"][0]["transcript"], load_json(transcript))
        self.assertEqual(load_json(plan), self.edit)
        self.assertNotIn("credits", load_json(report))
        self.assertEqual(probe(movie).duration, 4.5)
        self.cli("verify", movie)
        self.assertEqual(set(directory.glob("*.json")), {plan, report, transcript})

    def test_default_output_paths_and_same_second_collisions(self):
        directory = self.root / "work"
        directory.mkdir()
        output = directory / "output"
        timestamp = "20261225123456"
        edit = output / f"{timestamp}_edit.json"
        video = output / f"{timestamp}_video.mp4"
        report = output / "report.json"
        project = str(self.project)
        with (chdir(directory), patch("pocoria.cli.datetime") as clock,
              patch("pocoria.cli.evidence_for", return_value=[]),
              patch("pocoria.cli.make_plan", return_value=EditDraft(self.edit))):
            clock.now.return_value = datetime(2026, 12, 25, 12, 34, 56)
            self.assertEqual(main(["run", project, "--allow-codex", "--report", str(report)]), 0)
            self.assertEqual(load_json(edit), self.edit)
            self.assertEqual(probe(video).duration, 4.5)
            self.assertEqual(load_json(report)["movie"], str(video))
            self.assertEqual(set(output.iterdir()), {edit, video, report})

            self.assertEqual(main(["run", project, "--allow-codex"]), 0)
            self.assertEqual(load_json(output / f"{timestamp}_edit_2.json"), self.edit)
            self.assertEqual(probe(output / f"{timestamp}_video_2.mp4").duration, 4.5)

            self.assertEqual(main(["plan", project, "--allow-codex"]), 0)
            self.assertEqual(load_json(output / f"{timestamp}_edit_3.json"), self.edit)
            self.assertEqual(main(["render", project, str(edit)]), 0)
            self.assertEqual(probe(output / f"{timestamp}_video_3.mp4").duration, 4.5)

            explicit_movie = directory / "custom.mp4"
            self.assertEqual(main(["run", project, "--allow-codex", "-o", str(explicit_movie)]), 0)
            self.assertEqual(load_json(output / f"{timestamp}_edit_4.json"), self.edit)
            self.assertEqual(probe(explicit_movie).duration, 4.5)
            self.assertEqual(load_json(edit), self.edit)
            self.assertEqual(probe(video).duration, 4.5)
            self.assertFalse(list(output.glob("*.lock")))

    def test_render_opt_in_composes_thumbnail_from_video_asset_and_title(self):
        movie = self.root / "movie.mp4"
        png = self.root / "movie_thumbnail.png"
        sidecar = png.with_suffix(".json")
        report = self.root / "report.json"
        args = ["render", str(self.project), str(self.plan), "-o", str(movie), "--report", str(report)]
        layout = {
            "background": "#0000FF",
            "images": [
                {"asset": None, "video_time": 1, "rect": {"x": 0, "y": 0, "width": 640, "height": 360},
                 "z": 0, "opacity": 1, "crop": None},
                {"asset": "green", "video_time": None, "rect": {"x": 480, "y": 40, "width": 320, "height": 320},
                 "z": 1, "opacity": 1, "crop": None},
            ],
            "titles": [{"text": "100% : TITLE", "style": {
                **self.caption, "x": 40, "y": 420, "size": 80,
            }}],
        }

        def decide(prompt, schema, images):
            data = json.loads(prompt.rsplit("\n\n", 1)[1])
            self.assertIsNone(data["instruction"])
            self.assertIn("赤、青、赤", data["project_instructions"])
            self.assertEqual(data["edit"], self.edit)
            self.assertEqual(data["movie_duration"], 4.5)
            self.assertEqual(data["asset_preview_ids"], ["green"])
            self.assertEqual(len(images), len(data["image_times"]) + 1)
            self.assertTrue(all(path.is_file() for path in images))
            answer = {"plan": layout, "blockers": []}
            check(answer, schema, "Codex response")
            return answer

        with patch.object(Codex, "ask", side_effect=decide) as ask:
            self.assertEqual(main([*args, "--thumbnail"]), 1)
            self.assertFalse(movie.exists())
            sidecar.write_text("existing")
            self.assertEqual(main([*args, "--thumbnail", "--allow-codex"]), 1)
            self.assertEqual(sidecar.read_text(), "existing")
            self.assertFalse(movie.exists())
            ask.assert_not_called()
            sidecar.unlink()
            self.assertEqual(main([*args, "--thumbnail", "--allow-codex"]), 0)
            ask.assert_called_once()

        info = probe(png)
        self.assertEqual((info.width, info.height), (1280, 720))
        pixels = ffmpeg("-i", str(png), "-frames:v", "1", "-pix_fmt", "rgb24",
                        "-f", "rawvideo", "-").stdout
        red = (80 * 1280 + 50) * 3
        green = (80 * 1280 + 500) * 3
        self.assertGreater(pixels[red], 220)
        self.assertGreater(pixels[green + 1], 220)
        lower_half = pixels[400 * 1280 * 3:]
        self.assertGreater(lower_half.count(b"\xff\xff\xff"), 100)
        self.assertEqual(load_json(sidecar)["plan"], layout)
        self.assertEqual(load_json(report)["thumbnail"], str(png))
        self.assertEqual(load_json(report)["thumbnail_plan"], str(sidecar))

    def test_thumbnail_only_uses_edit_or_movie_and_revises_saved_layout(self):
        layout = {"background": "#000040", "images": [], "titles": [
            {"text": "TITLE", "style": {**self.caption, "size": 100}},
        ]}
        edit_args = ["thumbnail", "--edit", str(self.plan), "--allow-codex"]
        movie_args = ["thumbnail", "--reference-video", str(self.first), "--allow-codex"]
        edit_png = self.root / "from-edit.png"
        video_png = self.root / "from-video.png"
        revised_png = self.root / "revised.png"
        original_plan = self.plan.read_bytes()
        original_video = self.first.read_bytes()
        revised = {**layout, "background": "#400000"}
        with (patch.object(Codex, "ask", side_effect=[
                  {"plan": layout, "blockers": []}, {"plan": layout, "blockers": []},
                  {"plan": revised, "blockers": []},
              ]) as ask, patch("pocoria.cli.render") as render, patch("pocoria.cli.prepare_voices") as voices):
            self.assertEqual(main([*edit_args, "-o", str(edit_png)]), 0)
            self.assertEqual(main([*movie_args, "-o", str(video_png), "--thumbnail-instruction", "TITLE"]), 0)
            before = video_png.read_bytes()
            self.assertEqual(main(["revise", "--thumbnail-only", "--thumbnail-plan",
                                   str(video_png.with_suffix(".json")), "--allow-codex",
                                   "-o", str(revised_png)]), 0)
            render.assert_not_called()
            voices.assert_not_called()
        prompts = [json.loads(call.args[0].rsplit("\n\n", 1)[1]) for call in ask.call_args_list]
        self.assertEqual(prompts[0]["edit"], self.edit)
        self.assertEqual(prompts[0]["image_times"], [])
        self.assertEqual(prompts[1]["instruction"], "TITLE")
        self.assertIsNone(prompts[1]["edit"])
        self.assertTrue(prompts[1]["image_times"])
        self.assertEqual(prompts[2]["current_plan"], layout)
        self.assertIsNone(prompts[2]["instruction"])
        self.assertEqual(load_json(revised_png.with_suffix(".json"))["video"], str(self.first))
        self.assertEqual(load_json(revised_png.with_suffix(".json"))["plan"], revised)
        self.assertNotEqual(before, revised_png.read_bytes())
        self.assertEqual(before, video_png.read_bytes())
        self.assertEqual(original_plan, self.plan.read_bytes())
        self.assertEqual(original_video, self.first.read_bytes())

    def test_run_and_video_revision_reserve_default_thumbnail_outputs(self):
        output = self.root / "output"
        output.mkdir()
        stem = "20261225123456_video"
        existing = output / f"{stem}_thumbnail.json"
        existing.write_text("existing")
        layout = {"background": "#000000", "images": [], "titles": [
            {"text": "TITLE", "style": self.caption},
        ]}
        with (chdir(self.root), patch("pocoria.cli.datetime") as clock,
              patch("pocoria.cli.evidence_for", return_value=[]),
              patch("pocoria.cli.make_plan", return_value=EditDraft(self.edit)),
              patch("pocoria.cli.revise_plan", return_value=EditDraft(self.edit)) as revise,
              patch.object(Codex, "ask", return_value={"plan": layout, "blockers": []}) as ask):
            clock.now.return_value = datetime(2026, 12, 25, 12, 34, 56)
            self.assertEqual(main(["run", str(self.project), "--allow-codex", "--thumbnail"]), 0)
            self.assertEqual(main(["revise", str(self.project), str(self.plan), "--allow-codex",
                                   "--instruction", "動画を修正", "--thumbnail-instruction", "TITLE"]), 0)
            self.assertEqual(ask.call_count, 2)
            revise.assert_called_once()
        self.assertEqual(existing.read_text(), "existing")
        for index in (2, 3):
            movie = output / f"{stem}_{index}.mp4"
            thumbnail = output / f"{stem}_{index}_thumbnail.png"
            plan = output / f"20261225123456_edit_{index}.json"
            self.assertTrue(movie.is_file() and thumbnail.is_file() and plan.is_file())
            saved = load_json(thumbnail.with_suffix(".json"))
            self.assertEqual((saved["video"], saved["edit"]), (str(movie), str(plan)))
        self.assertFalse(list(output.glob("*.lock")))

    def test_revise_uses_completed_timeline_and_publishes_a_new_version(self):
        original = self.root / "original.mp4"
        self.cli("render", self.project, self.plan, "-o", original)
        plan_bytes, movie_bytes = self.plan.read_bytes(), original.read_bytes()
        instruction = "2秒の付近の字幕を大きくして、BGMを半分の音量にして、画像は右半分を使って"
        crop = {"x": 0.5, "y": 0, "width": 0.5, "height": 1}

        def revise(prompt, schema, images):
            data = json.loads(prompt.rsplit("\n\n", 1)[1])
            self.assertEqual(data["instruction"], instruction)
            self.assertEqual(data["current_plan"], self.edit)
            self.assertEqual(data["clip_timeline"], [
                {"clip_index": 0, "start": 0, "end": 2},
                {"clip_index": 1, "start": 1.5, "end": 3.5},
                {"clip_index": 2, "start": 3.5, "end": 4.5},
            ])
            self.assertTrue(images and all(image.is_file() for image in images))
            self.assertEqual(len(images), len(data["image_times"]))
            plan = data["current_plan"]
            plan["captions"][0]["style"]["size"] = 30
            plan["audio"][0]["volume"] /= 2
            plan["images"][0]["crop"] = crop
            response = {"plan": plan, "blockers": [], "target_duration_seconds": None}
            check(response, schema, "Codex response")
            return response

        with (chdir(self.root), patch("pocoria.cli.datetime") as clock,
              patch.object(Codex, "ask", side_effect=revise)):
            clock.now.return_value = datetime(2026, 12, 25, 12, 34, 56)
            self.assertEqual(main(["revise", str(self.project), str(self.plan), "--allow-codex",
                                   "--instruction", instruction, "--reference-video", str(original)]), 0)
        revised_plan = self.root / "output" / "20261225123456_edit.json"
        revised_movie = self.root / "output" / "20261225123456_video.mp4"
        report = json.loads(self.cli("review", self.project, revised_plan).stdout)
        self.assertEqual(report["captions"][0]["style"]["size"], 30)
        self.assertEqual(report["audio"][0]["volume"], 0.125)
        self.assertEqual(report["images"][0]["crop"], crop)
        self.assertEqual(probe(revised_movie).duration, 4.5)
        self.assertGreater(self.pixel(revised_movie, 2.5, 62, 25)[1], 200)
        self.assertGreater(self.pixel(revised_movie, 2.5, 80, 25)[2], 200)
        self.assertEqual(self.plan.read_bytes(), plan_bytes)
        self.assertEqual(original.read_bytes(), movie_bytes)

    def test_revise_resynthesizes_dialogue_without_original_movie_or_voice_cache(self):
        cue = {"character": "実況", "speaker": 3, "text": "元の台詞", "start": 1, "end": 2,
               "volume": 1, "subtitle": self.caption}
        self.edit["voices"] = [cue]
        self.plan.write_text(json.dumps(self.edit))
        revised_plan, movie = self.root / "revised.json", self.root / "revised.mp4"
        reply = json.loads(json.dumps(self.edit))
        reply["voices"][0].update(text="新しい台詞", speech_text=None, speed=None)
        self.assertFalse(load_project(self.project).cache.exists())

        with ThreadingHTTPServer(("127.0.0.1", 0), LocalVoicevox) as server:
            server.spoken_texts = []
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.object(Codex, "ask", return_value={"plan": reply, "blockers": []}) as ask:
                    self.assertEqual(main(["revise", str(self.project), str(self.plan), "--allow-codex",
                                           "--instruction", "実況の台詞を「新しい台詞」に変えて",
                                           "--voicevox-url", f"http://127.0.0.1:{server.server_port}",
                                           "--plan", str(revised_plan), "-o", str(movie)]), 0)
                    self.assertEqual(ask.call_args.args[2], [])
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(server.spoken_texts, ["新しい台詞"])
        self.assertEqual(load_json(revised_plan)["voices"][0]["text"], "新しい台詞")
        self.assertEqual(load_json(self.plan)["voices"][0]["text"], "元の台詞")
        self.assertEqual(probe(movie).duration, 4.5)

    def test_revise_requires_consent_and_reports_unresolved_edits(self):
        revised_plan, movie = self.root / "revised.json", self.root / "revised.mp4"
        args = ["revise", str(self.project), str(self.plan), "--instruction", "特定できないシーンを切って",
                "--plan", str(revised_plan), "-o", str(movie)]
        blocker = "対象のシーンの時刻を指定してください"
        with (patch.object(Codex, "ask", return_value={"plan": None, "blockers": [blocker]}) as ask,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main(args), 1)
            ask.assert_not_called()
            self.assertIn("--allow-codex", stderr.getvalue())
            self.assertEqual(main([*args, "--allow-codex"]), 1)
            ask.assert_called_once()
            self.assertIn(blocker, stderr.getvalue())
        self.assertFalse(revised_plan.exists())
        self.assertFalse(movie.exists())

    def test_markdown_missing_material_fails_before_codex(self):
        instructions = self.root / "missing.md"
        instructions.write_text("見どころを使ってください。\n\n## 素材\n- [missing](missing.mp4)\n",
                                encoding="utf-8")
        output = self.root / "missing-plan.json"
        with patch.object(Codex, "ask") as ask, patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(main(["plan", str(instructions), "--allow-codex", "-o", str(output)]), 1)
        ask.assert_not_called()
        self.assertIn(str(self.root / "missing.mp4"), stderr.getvalue())
        self.assertFalse(output.exists())

    def test_asset_only_run_shortens_narration_and_saves_the_revision(self):
        instructions = self.root / "explanation.md"
        instructions.write_text(
            "緑の画像を説明してください。VOICEVOX は 1.2 倍速。\n\n## 素材\n- [green](green%.png)\n",
            encoding="utf-8",
        )
        original = {"start": 2.25, "end": 3, "speaker": 3, "character": "案内役",
                    "volume": 1, "text": "こちらに表示している図形は緑色です", "speech_text": None,
                    "speed": 1.2, "subtitle": self.caption}
        self.edit.update(clips=[], audio=[], captions=[], voices=[original])
        revision = {"text": "緑の図形です", "speech_text": "みどりのずけいです"}
        calls = []

        def answer(_, prompt, schema, images=(), *, web_search=False):
            self.assertFalse(images)
            header, payload = prompt.split("\n\n{", 1)
            payload = json.loads("{" + payload)
            calls.append(payload)
            if "instructions" in payload:
                self.assertEqual(payload["evidence"], [])
                self.assertIn("VOICEVOX は 1.2 倍速", payload["instructions"])
                self.assertIn("voices[].speed", header)
                self.assertEqual([asset["kind"] for asset in payload["assets"]], ["image"])
                response = {"plan": {**self.edit, "manim_assets": []}, "blockers": [],
                            "investigate": [], "target_duration_seconds": None}
                check(response, schema, "response")
                return response
            self.assertIn("合成・再生速度、開始・終了時刻は固定", header)
            self.assertEqual(payload["text"], original["text"])
            self.assertEqual(payload["measured_seconds"], 1)
            self.assertEqual(payload["limit_seconds"], 0.75)
            self.assertEqual(payload["speed"], 1.2)
            check(revision, schema, "revision")
            return revision

        speeds = []

        class VariableVoicevox(LocalVoicevox):
            def speech_audio(self, speed):
                speeds.append(speed)
                if self.server.spoken_texts[-1] == original["text"]:
                    return wav(b"\x00" * 48000)
                if speed < 1:
                    return wav(b"\x00" * 38400)
                return voice_signal()

        movie, report = self.root / "explained.mp4", self.root / "report.json"
        with ThreadingHTTPServer(("127.0.0.1", 0), VariableVoicevox) as server:
            server.spoken_texts = []
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                self.plan.unlink()
                with patch.object(Codex, "ask", answer):
                    self.assertEqual(main(["run", str(instructions), "--allow-codex", "--no-web-research",
                                           "--plan", str(self.plan), "-o", str(movie), "--report", str(report),
                                           "--voicevox-url", url]), 0)
                self.assertEqual(server.spoken_texts, [original["text"], revision["speech_text"]])
                self.assertEqual(len(calls), 2)
                self.assertEqual(load_json(self.plan)["voices"], [{**original, **revision}])
                self.assertEqual(load_json(report)["script"], [{**original, **revision}])
                self.cli("render", instructions, self.plan, "-o", self.root / "rerender.mp4", "--voicevox-url", url)
                self.assertEqual(speeds, [1.2, 1.2])

                edited = load_json(self.plan)
                edited["voices"][0]["speed"] = 0.9
                self.plan.write_text(json.dumps(edited))
                result = self.cli("render", instructions, self.plan, "-o", self.root / "slow.mp4",
                                  "--voicevox-url", url, expected=1)
                self.assertIn("0.800 秒", result.stderr)
                self.assertEqual(speeds, [1.2, 1.2, 0.9])

                edited["voices"][0]["speed"] = None
                self.plan.write_text(json.dumps(edited))
                self.cli("render", instructions, self.plan, "-o", self.root / "default.mp4", "--voicevox-url", url)
                self.assertEqual(speeds, [1.2, 1.2, 0.9, 1])
                del edited["voices"][0]["speed"]
                self.plan.write_text(json.dumps(edited))
                self.cli("render", instructions, self.plan, "-o", self.root / "legacy.mp4", "--voicevox-url", url)
                self.assertEqual(speeds, [1.2, 1.2, 0.9, 1])

                for invalid in (0, -1, "1.2", True, float("inf")):
                    edited["voices"][0]["speed"] = invalid
                    with self.subTest(speed=invalid), self.assertRaisesRegex(PocoriaError, "speed"):
                        validate_plan(load_project(instructions), edited)
            finally:
                server.shutdown()
                worker.join()

        self.assertEqual(probe(movie).duration, 4.5)
        self.assertGreater(self.pixel(movie, 2.5, 65, 25)[1], 200)
        self.cli("verify", movie)
        self.assertEqual(json.loads(self.cli("review", instructions, self.plan).stdout)["clips"], [])
        analysis_output = self.root / "analysis.json"
        self.cli("analyze", instructions, "-o", analysis_output)
        self.assertEqual(load_json(analysis_output), [])
        missing_duration = {**self.edit, "output": {**self.edit["output"], "duration": None}}
        with self.assertRaisesRegex(PocoriaError, "output.duration"):
            validate_plan(load_project(instructions), missing_duration)

    def test_narration_retry_stops_after_three_revisions(self):
        cue = {"start": 0.5, "end": 1.25, "speaker": 3, "character": "案内役",
               "volume": 1, "text": "最初の台詞", "speech_text": None, "subtitle": None}
        self.edit["voices"] = [cue]
        saved_plan = self.root / "saved-plan.json"
        movie = self.root / "too-long.mp4"
        revisions = [{"text": f"修正 {number}", "speech_text": None} for number in range(1, 4)]

        def oversized(line):
            raise SpeechTooLong(line, 1.5)

        with (patch("pocoria.cli.evidence_for", return_value=[]),
              patch("pocoria.cli.make_plan", return_value=EditDraft(self.edit)),
              patch("pocoria.render.Voicevox") as voicevox,
              patch.object(Codex, "shorten_speech", side_effect=revisions) as shorten,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            synthesize = voicevox.return_value.synthesize
            synthesize.side_effect = oversized
            self.assertEqual(main(["run", str(self.project), "--allow-codex", "--plan", str(saved_plan),
                                   "-o", str(movie), "--voicevox-url", "http://localhost"]), 1)
            self.assertEqual(shorten.call_count, 3)
            self.assertEqual([call.args[0]["text"] for call in synthesize.call_args_list],
                             [cue["text"], *(revision["text"] for revision in revisions)])
            self.assertIn("1.500 秒", stderr.getvalue())
            self.assertEqual(load_json(saved_plan)["voices"], [cue])
            self.assertFalse(movie.exists())

            shorten.reset_mock()
            synthesize.reset_mock()
            self.assertEqual(main(["render", str(self.project), str(saved_plan), "-o", str(movie),
                                   "--voicevox-url", "http://localhost"]), 1)
            shorten.assert_not_called()
            synthesize.assert_called_once_with(cue)

    def test_run_checks_planned_duration_before_single_render_and_rebuilds_narration(self):
        (self.root / "instructions.md").write_text("図の色と形を実況する。動画は1.7秒。読み上げは1.2倍速。")
        script = [
            {"start": index, "end": index + 0.2, "speaker": 3, "character": "案内役",
             "volume": 1, "text": text, "speech_text": None, "speed": 1.2, "subtitle": self.caption}
            for index, text in enumerate(("図が出ます", "緑色です", "四角です", "色は緑です"))
        ]
        initial = {**self.edit, "output": {**self.edit["output"], "duration": 4},
                   "clips": [], "images": [], "audio": [], "captions": [], "voices": script}
        movie, saved = self.root / "retimed.mp4", self.root / "retimed.json"
        calls = []
        speeds = []

        class MeasuredVoicevox(LocalVoicevox):
            def speech_audio(self, speed):
                speeds.append(speed)
                return voice_signal()

        def answer(_, prompt, schema, images=(), *, web_search=False):
            data = json.loads(prompt.rsplit("\n\n", 1)[1])
            if "instructions" in data:
                calls.append("draft")
                response = {"plan": {**initial, "manim_assets": []}, "blockers": [], "investigate": []}
                if "target_duration_seconds" in schema["properties"]:
                    response["target_duration_seconds"] = 1.7
            else:
                plan = data["current_plan"]
                plan.pop("manim_assets", None)
                if "voice_seconds" in data:
                    calls.append("layout")
                    self.assertEqual(data["voice_seconds"], [0.5] * len(plan["voices"]))
                    for index, cue in enumerate(plan["voices"]):
                        cue.update(start=index * 0.6, end=index * 0.6 + 0.5)
                    plan["output"]["duration"] = plan["voices"][-1]["end"]
                else:
                    calls.append("rewrite")
                    self.assertFalse(movie.exists())
                    self.assertEqual(render_mock.call_count, 0)
                    measured = data["duration_check"]
                    self.assertEqual(measured["direction"], "shorten")
                    self.assertAlmostEqual(measured["planned_seconds"], 56 / 24, places=5)
                    self.assertAlmostEqual(measured["maximum_seconds"], 1.87)
                    plan["voices"].pop()
                response = {"plan": plan, "blockers": []}
            check(response, schema, "Codex response")
            return response

        with ThreadingHTTPServer(("127.0.0.1", 0), MeasuredVoicevox) as server:
            server.spoken_texts = []
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with (patch.object(Codex, "ask", answer),
                      patch.object(Codex, "shorten_speech") as shorten,
                      patch("pocoria.cli.render", wraps=render_video) as render_mock,
                      patch("pocoria.cli.evidence_for", return_value=[]),
                      patch("sys.stderr", new_callable=io.StringIO) as stderr):
                    draft_path = self.root / "draft.json"
                    self.assertEqual(main(["plan", str(self.project), "--allow-codex",
                                           "--no-web-research", "-o", str(draft_path)]), 0, stderr.getvalue())
                    self.assertEqual(load_json(draft_path)["voices"], script)
                    self.assertFalse(server.spoken_texts)
                    self.assertEqual(main(["run", str(self.project), "--allow-codex", "--no-web-research",
                                           "--voicevox-url", f"http://127.0.0.1:{server.server_port}",
                                           "--plan", str(saved), "-o", str(movie)]), 0, stderr.getvalue())
                    shorten.assert_not_called()
                    self.assertEqual(render_mock.call_count, 1)
            finally:
                server.shutdown()
                worker.join()

        self.assertEqual(calls, ["draft", "draft", "layout", "rewrite", "layout"])
        self.assertEqual(speeds, [1.2] * 4)
        self.assertAlmostEqual(probe(movie).duration, 41 / 24, places=5)
        plan = load_json(saved)
        self.assertEqual([cue["start"] for cue in plan["voices"]], [0, 0.6, 1.2])
        self.assertEqual([cue["end"] for cue in plan["voices"]], [0.5, 1.1, 1.7])
        self.assertNotIn("target_duration_seconds", plan)
        self.cli("verify", movie)
        pcm = ffmpeg("-i", str(movie), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
                     "-f", "s16le", "-").stdout
        samples = [sample for sample, in struct.iter_unpack("<h", pcm)]
        for start, end in ((0.1, 0.4), (0.65, 1.05), (1.25, 1.6)):
            self.assertGreater(max(samples[round(start * 8000):round(end * 8000)]), 1000)

    def test_revise_checks_new_target_and_expands_content_when_movie_is_short(self):
        short = {**self.edit, "output": {**self.edit["output"], "duration": None},
                 "clips": [self.clip("red", 0, 1)], "images": [], "audio": [], "captions": []}
        self.plan.write_text(json.dumps(short))
        movie, saved = self.root / "longer.mp4", self.root / "longer.json"
        extended = {**short, "clips": [self.clip("red", 0, 2)]}
        calls = []

        def answer(_, prompt, schema, images=()):
            data = json.loads(prompt.rsplit("\n\n", 1)[1])
            if "duration_check" not in data:
                response = {"plan": short, "blockers": [], "target_duration_seconds": 2}
            else:
                self.assertEqual(data["duration_check"]["direction"], "lengthen")
                self.assertEqual(data["duration_check"]["planned_seconds"], 1)
                self.assertIn("2秒", data["instruction"])
                calls.append(data["previous_validation_issues"])
                plan = extended if len(calls) > 1 else {
                    **short, "clips": [self.clip("red", 0, 1, speed=0.5)],
                }
                response = {"plan": plan, "blockers": []}
            check(response, schema, "Codex response")
            return response

        with (patch.object(Codex, "ask", answer),
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main(["revise", str(self.project), str(self.plan), "--allow-codex",
                                   "--instruction", "動画を2秒にしてください", "--plan", str(saved),
                                   "-o", str(movie)]), 0, stderr.getvalue())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], [])
        self.assertIn("クリップの速度を変更できません", calls[1][0])
        self.assertEqual(load_json(saved), extended)
        self.assertEqual(probe(movie).duration, 2)

    def test_codex_plan_with_extra_evidence_and_voicevox_protocol(self):
        calls = []
        observations = []
        searched_topics = []
        observer = self.root / "custom observe.md"
        editor = self.root / "custom editor.md"
        observer.write_text("# 映像観察\n", encoding="utf-8-sig")
        editor.write_text("# 編集計画", encoding="utf-8")
        self.edit["voices"] = [
            {"start": 0.5, "end": 1.25, "speaker": 3, "character": "案内役",
             "volume": 1, "text": "赤い画面です", "speech_text": None, "speed": None, "subtitle": self.caption},
            {"start": 2.5, "end": 3.25, "speaker": 3, "character": "案内役",
             "volume": 1, "text": "青い画面です", "speech_text": None, "speed": None, "subtitle": self.caption},
        ]

        def answer(_, prompt, schema, images=(), *, web_search=False):
            if images:
                self.assertFalse(web_search)
                self.assertTrue(all(path.is_file() for path in images))
                template, payload = prompt.split("\n", 1)
                self.assertEqual(template, "# 映像観察")
                observations.append(json.loads(payload))
                return {"events": [], "summary": "色のついた画面", "uncertainties": []}
            title, payload = prompt.split("\n\n{", 1)
            payload = json.loads("{" + payload)
            if title.startswith("# 実況向けWeb調査の論点抽出"):
                self.assertFalse(web_search)
                self.assertEqual(len(payload["observations"]), len(observations))
                topics = ["公開ルール", "/tmp/private-file", "account@example.com"]
                if len(observations) == 3:
                    topics.append("追加ルール")
                return {"topics": topics}
            if web_search:
                self.assertEqual(set(payload), {"topics"})
                expected = ["公開ルール"] if not searched_topics else ["追加ルール"]
                self.assertEqual(payload["topics"], expected)
                searched_topics.extend(payload["topics"])
                if expected == ["追加ルール"]:
                    raise PocoriaError("Codex の Web 検索が確認できませんでした")
                return {"findings": [
                    {"topic": "公開ルール", "fact": "確認した事実",
                     "sources": [{"title": "公開資料", "url": "https://example.com/rules"}]},
                    {"topic": "出典なし", "fact": "確認できない事実", "sources": []},
                ], "uncertainties": []}
            self.assertTrue(prompt.startswith("# 編集計画\n\n{"))
            calls.append(payload)
            self.assertEqual(payload["research"][0]["findings"][0]["fact"], "確認した事実")
            self.assertEqual(len(payload["research"][0]["findings"]), 1)
            if len(calls) == 1:
                return {"plan": None, "blockers": [], "investigate": [
                    {"source": "blue", "start": 0.1, "end": 1.1, "reason": "念のため再確認"}
                ]}
            self.assertIn("Web 検索が確認できませんでした", payload["research"][1]["uncertainties"][0])
            if len(calls) == 2:
                invalid = {**self.edit, "output": {**self.edit["output"], "duration": 60}}
                return {"plan": invalid, "blockers": [], "investigate": []}
            self.assertIn("動画の長さ", payload["previous_validation_issues"][0])
            response = {"plan": {**self.edit, "manim_assets": []}, "blockers": [], "investigate": []}
            check(response, schema, "Codex response")
            return response

        output = self.root / "codex-plan.json"
        with (patch.object(Codex, "ask", answer),
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main(["plan", str(self.project), "--samples", "2",
                                   "--allow-codex", "--observation-prompt", str(observer),
                                   "--editor-prompt", str(editor), "-o", str(output)]), 0)
        for message in ("Codex 映像分析の応答", "色のついた画面", "Codex 編集計画の応答",
                        "念のため再確認", "https://example.com/rules", "編集計画の検証エラー",
                        "Codex の Web 検索が確認できませんでした"):
            self.assertIn(message, stderr.getvalue())
        self.assertNotIn("account@example.com", stderr.getvalue())
        self.assertEqual(len(observations), 3)
        self.assertEqual((observations[-1]["start"], observations[-1]["end"]), (0.1, 1.1))
        self.assertEqual(calls[1]["evidence"][-1]["reason"], "念のため再確認")
        self.assertEqual(searched_topics, ["公開ルール", "追加ルール"])
        self.assertEqual(load_json(output), self.edit)
        with ThreadingHTTPServer(("127.0.0.1", 0), LocalVoicevox) as server:
            server.spoken_texts = []
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                movie = self.root / "voice.mp4"
                report = self.root / "voice.json"
                self.cli("render", self.project, output, "-o", movie, "--report", report,
                         "--voicevox-url", f"http://127.0.0.1:{server.server_port}")
                data = load_json(report)
                self.assertNotIn("credits", data)
                self.assertEqual(data["warnings"], self.edit["notes"])
                self.assertEqual(data["script"], self.edit["voices"])
                self.assertCountEqual(server.spoken_texts, ["赤い画面です", "青い画面です"])
                self.assertEqual(probe(movie).duration, 4.5)
                rate = 8000
                pcm = ffmpeg("-i", str(movie), "-map", "0:a:0", "-ac", "1", "-ar", str(rate),
                             "-f", "s16le", "-").stdout
                samples = [sample for sample, in struct.iter_unpack("<h", pcm)]
                for start, end in ((0.55, 0.65), (0.85, 0.95), (2.55, 2.65), (2.85, 2.95)):
                    with self.subTest(start=start, end=end):
                        self.assertGreater(max(samples[round(start * rate):round(end * rate)]), 1000)
                self.assertLess(max(map(abs, samples[round(1.1 * rate):round(2.4 * rate)])), 100)
            finally:
                server.shutdown()
                worker.join()

    def test_voicevox_reading_changes_audio_request_and_preserves_subtitle(self):
        cue = {"start": 0.5, "end": 1.25, "speaker": 3, "character": "案内役",
               "volume": 1, "text": "HPが1減る", "subtitle": self.caption, "speech_text": " "}
        self.edit["voices"] = [cue]
        self.edit["captions"] = []
        self.plan.write_text(json.dumps(self.edit))
        result = self.cli("review", self.project, self.plan, expected=1)
        self.assertIn("空のテキスト", result.stderr)

        frames = []
        readings = ["エイチピーがいちへる", "エイチピーがひとつへる"]
        with ThreadingHTTPServer(("127.0.0.1", 0), LocalVoicevox) as server:
            server.spoken_texts = []
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                # Render two pronunciation overrides, then a legacy cue without speech_text.
                for index, reading in enumerate([*readings, None]):
                    if reading is None:
                        del cue["speech_text"]
                    else:
                        cue["speech_text"] = reading
                    self.plan.write_text(json.dumps(self.edit))
                    movie = self.root / f"reading-{index}.mp4"
                    self.cli("render", self.project, self.plan, "-o", movie,
                             "--voicevox-url", f"http://127.0.0.1:{server.server_port}")
                    frames.append(ffmpeg("-ss", "0.75", "-i", str(movie), "-frames:v", "1",
                                         "-pix_fmt", "rgb24", "-f", "rawvideo", "-").stdout)
                self.assertEqual(server.spoken_texts, [*readings, cue["text"]])
            finally:
                server.shutdown()
                worker.join()
        self.assertTrue(any(min(frames[0][i:i + 3]) > 200 for i in range(0, len(frames[0]), 3)))
        self.assertEqual(frames[0], frames[1])
        self.assertEqual(frames[0], frames[2])

    def test_observation_prompt_content_controls_cache(self):
        observer = self.root / "observe.md"
        args = ["plan", str(self.project), "--samples", "2", "--allow-codex",
                "--no-web-research", "--observation-prompt", str(observer)]
        observed = []
        editor_attempts = 0

        def answer(_, prompt, schema, images=()):
            nonlocal editor_attempts
            if images:
                observed.append(prompt.split("\n", 1)[0])
                record_tokens(10)
                return {"events": [], "summary": "確認済み", "uncertainties": []}
            self.assertTrue(prompt.startswith("# 動画の編集計画\n"))
            editor_attempts += 1
            if editor_attempts == 4:
                record_tokens(None)
            else:
                record_tokens(30)
            if editor_attempts == 3:
                return {"plan": None, "blockers": [], "investigate": []}
            return {"plan": self.edit, "blockers": [], "investigate": []}

        logs = []
        with (patch.object(Codex, "ask", answer),
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            for index, template in enumerate(["初回の観察", "初回の観察", "改訂した観察"]):
                observer.write_text(template, encoding="utf-8")
                self.assertEqual(main([*args, "-o", str(self.root / f"edit-{index}.json")]), 0)
                logs.append(stderr.getvalue())
                stderr.seek(0)
                stderr.truncate()
        self.assertIn("Codex 映像分析の応答（キャッシュ再利用）", logs[1])
        self.assertIn("実況向けWeb調査 無効", logs[0])
        self.assertRegex(logs[0], r"Codex 映像観察\s+\d+\.\d{3} 秒 / 20 トークン")
        self.assertRegex(logs[0].splitlines()[-1], r"全体\s+\d+\.\d{3} 秒 / 50 トークン")
        self.assertRegex(logs[1], r"Codex 映像観察\s+\d+\.\d{3} 秒 / 0 トークン")
        self.assertRegex(logs[1].splitlines()[-1], r"全体\s+\d+\.\d{3} 秒 / 30 トークン")
        self.assertRegex(logs[2], r"Codex 編集計画\s+\d+\.\d{3} 秒 / 不明（取得分 30 トークン）")
        self.assertRegex(logs[2].splitlines()[-1], r"全体\s+\d+\.\d{3} 秒 / 不明（取得分 50 トークン）")
        self.assertEqual(observed, ["初回の観察"] * 2 + ["改訂した観察"] * 2)

    def test_invalid_prompt_fails_before_analysis(self):
        empty = self.root / "empty.md"
        empty.write_text(" \n", encoding="utf-8")
        output = self.root / "invalid-prompt.json"
        cases = [
            ("--observation-prompt", self.root / "missing.md", "プロンプトを読み込めません"),
            ("--editor-prompt", empty, "プロンプトが空です"),
        ]
        for option, path, error in cases:
            with (self.subTest(option=option),
                  patch("pocoria.cli.evidence_for") as evidence,
                  patch("sys.stderr", new_callable=io.StringIO) as stderr):
                self.assertEqual(main(["plan", str(self.project), "--allow-codex",
                                       option, str(path), "-o", str(output)]), 1)
                evidence.assert_not_called()
                self.assertIn(error, stderr.getvalue())
                self.assertIn(str(path), stderr.getvalue())
                self.assertFalse(output.exists())

    def test_segmented_render_preserves_frames_and_audio(self):
        (self.root / "voice.wav").write_bytes(voice_signal())
        self.edit["output"].update(fps="30000/1001", duration=None, fade_out=1.25)
        self.plan.write_text(json.dumps(self.edit))
        full = self.root / "full.mp4"
        split = self.root / "split.mp4"
        self.cli("render", self.project, self.plan, "-o", full)
        result = self.cli("render", self.project, self.plan, "-o", split, "--max-segment-seconds", "1")
        self.assertGreater(result.stderr.count("書き出し区間"), 1)
        self.assertNotIn("推定負荷", result.stderr)
        self.assertNotIn("メモリ使用量", result.stderr)
        self.assertEqual(probe(full).fps, probe(split).fps)
        self.assertEqual(probe(full).duration, probe(split).duration)
        for time in (0.5, 1.1, 1.6, 1.9, 2.6, 3.25, 4.15):
            with self.subTest(time=time):
                expected = self.pixel(full, time, 65, 25)
                actual = self.pixel(split, time, 65, 25)
                self.assertLessEqual(max(abs(a - b) for a, b in zip(actual, expected)), 8)
        audio = ["-map", "0:a:0", "-f", "s16le", "-"]
        expected = ffmpeg("-i", str(full), *audio).stdout
        actual = ffmpeg("-i", str(split), *audio).stdout
        self.assertEqual(actual, expected)

    def test_no_segment_split_bypasses_selection_and_memory_retry(self):
        movie = self.root / "single.mp4"
        args = ["render", str(self.project), str(self.plan), "--no-segment-split"]
        with (patch("pocoria.render.RenderWindows.select") as select,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main([*args, "-o", str(movie)]), 0, stderr.getvalue())
            select.assert_not_called()
            self.assertEqual(stderr.getvalue().count("書き出し区間"), 1)
        self.assertEqual(probe(movie).duration, 4.5)

        failed = self.root / "memory-error.mp4"
        with (patch("pocoria.render.render_memory_budget", return_value=1024),
              patch("pocoria.render.render_window", side_effect=RenderMemoryError("メモリ上限")) as render_window,
              patch("sys.stderr", new_callable=io.StringIO) as stderr):
            self.assertEqual(main([*args, "-o", str(failed)]), 1)
            render_window.assert_called_once()
            self.assertEqual(render_window.call_args.args[-1], 1024)
            self.assertFalse(render_window.call_args.kwargs["split"])
            self.assertIn("メモリ上限", stderr.getvalue())
        self.assertFalse(failed.exists())

        result = self.cli(*args, "--max-segment-seconds", "1", expected=2)
        self.assertIn("--no-segment-split", result.stderr)
        self.assertIn("--max-segment-seconds", result.stderr)

    def test_fractional_fps_and_invalid_plan(self):
        project = load_project(self.project)
        self.edit["output"].update(fps="30000/1001", duration=None)
        self.assertEqual(validate_plan(project, self.edit).rate, "30000/1001")
        self.plan.write_text(json.dumps(self.edit))
        movie = self.root / "fractional.mp4"
        self.cli("render", self.project, self.plan, "-o", movie)
        self.assertEqual(probe(movie).fps, "30000/1001")
        self.edit["output"].update(duration=30)
        self.plan.write_text(json.dumps(self.edit))
        result = self.cli("review", self.project, self.plan, expected=1)
        self.assertIn("長さ", result.stderr)

    def test_segment_budget_configuration_and_available_memory_cap(self):
        options = ["render", str(self.project), str(self.plan)]
        cases = [
            (8 * 1024 ** 2, [], 768),
            (8 * 1024 ** 2, ["--segment-budget-mib", "1024"], 1024),
            (2 * 1024 ** 2, ["--segment-budget-mib", "1024"], 512),
            (None, ["--segment-budget-mib", "1024"], 1024),
        ]
        for available, extra, expected in cases:
            with (self.subTest(available=available, extra=extra),
                  patch("pocoria.render.memory_kib", return_value=available),
                  patch("pocoria.render.RenderWindows.select", autospec=True,
                        side_effect=PocoriaError("選択まで確認")) as select,
                  patch("sys.stderr", new_callable=io.StringIO)):
                self.assertEqual(main([*options, "-o", str(self.root / "budget.mp4"), *extra,
                                       "--max-segment-seconds", "30"]), 1)
                layout, seconds = select.call_args.args
                self.assertEqual(layout.budget, expected)
                self.assertEqual(seconds, 30)
        for extra in (["--segment-budget-mib", "0"],
                      ["--segment-budget-mib", "1024", "--no-segment-split"]):
            with self.subTest(extra=extra):
                self.assertIn("--segment-budget-mib", self.cli(*options, *extra, expected=2).stderr)

    def test_codex_cli_image_and_structured_output_arguments(self):
        binary = self.root / "codex"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "assert args[0] == 'exec' and args[-1] == '-'\n"
            "assert args[args.index('--sandbox') + 1] == 'read-only'\n"
            "assert args[args.index('--disable') + 1] == 'shell_tool'\n"
            "prompt = sys.stdin.read()\n"
            "assert '--json' in args\n"
            "if 'web_search=\"live\"' in args:\n"
            "    assert '--image' not in args\n"
            "    if prompt == 'Web検索してください':\n"
            "        print(json.dumps({'type': 'item.completed', 'item': {'type': 'web_search'}}))\n"
            "else:\n"
            "    assert 'web_search=\"disabled\"' in args\n"
            "    assert Path(args[args.index('--image') + 1]).is_file()\n"
            "if prompt != '検索イベントなし':\n"
            "    print(json.dumps({'type': 'turn.completed', 'usage': "
            "{'input_tokens': 45, 'cached_input_tokens': 20, 'output_tokens': 5}}))\n"
            "schema = Path(args[args.index('--output-schema') + 1])\n"
            "assert json.loads(schema.read_text())['required'] == ['summary']\n"
            "answer = Path(args[args.index('--output-last-message') + 1])\n"
            "answer.write_text(json.dumps({'summary': prompt}))\n",
            encoding="utf-8",
        )
        binary.chmod(0o700)
        with (patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]}),
              patch("pocoria.analysis.record_tokens") as usage):
            codex = Codex(None)
            schema = obj(summary=STRING)
            result = codex.ask("分析してください", schema, [self.root / "green%.png"])
            researched = codex.ask("Web検索してください", schema, web_search=True)
            with self.assertRaisesRegex(PocoriaError, "Web 検索が確認できませんでした"):
                codex.ask("検索イベントなし", schema, web_search=True)
        self.assertEqual([call.args for call in usage.call_args_list], [(50,), (50,), (None,)])
        self.assertEqual(result, {"summary": "分析してください"})
        self.assertEqual(researched, {"summary": "Web検索してください"})


if __name__ == "__main__":
    unittest.main()
