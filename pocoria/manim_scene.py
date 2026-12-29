"""Local Manim subprocess for drawing a validated scene."""

import json
import math
import sys
from pathlib import Path

import manim
import numpy as np


def position(x, y, frame_width, frame_height):
    return np.array([(x - 0.5) * frame_width, (0.5 - y) * frame_height, 0.0])


def draw_shape(shape, frame_width, frame_height):
    width = shape["width"] * frame_width
    height = shape["height"] * frame_height
    color = shape["color"]
    kind = shape["kind"]
    if kind == "circle":
        drawing = manim.Circle(radius=min(width, height) / 2, color=color, fill_opacity=1, stroke_width=0)
    elif kind == "rectangle":
        drawing = manim.Rectangle(width=width, height=height, color=color, fill_opacity=1, stroke_width=0)
    elif kind == "text":
        drawing = manim.Text(shape["text"], font="Noto Sans CJK JP", color=color, disable_ligatures=True)
        if drawing.width and drawing.height:
            drawing.scale(min(width / drawing.width, height / drawing.height))
    else:
        segment = manim.Arrow if kind == "arrow" else manim.Line
        drawing = segment(manim.LEFT * width / 2, manim.RIGHT * width / 2, buff=0, color=color,
                          stroke_width=4)
    return drawing.rotate(math.radians(shape["rotation"]))


def render(spec, destination):
    height = 8.0
    width = height * spec["width"] / spec["height"]
    duration = spec["duration"]
    frame_time = 1 / spec["fps"]

    class AssetScene(manim.Scene):
        def construct(self):
            moving = []
            for shape in spec["shapes"]:
                drawing = draw_shape(shape, width, height)
                end = position(shape["x"], shape["y"], width, height)
                motion = shape["motion"]
                if motion is None:
                    drawing.move_to(end)
                else:
                    start = position(motion["from_x"], motion["from_y"], width, height)
                    moving.append((drawing, motion, start, end))
                self.add(drawing)
            if duration is None:
                return
            # Cairo truncates static waits and samples animations up to an exclusive endpoint.
            target_time = round(duration * spec["fps"]) / spec["fps"]
            if not moving:
                self.wait(math.nextafter(target_time, math.inf))
                return
            run_time = max(frame_time, math.nextafter(target_time, 0))

            def update(_, fraction):
                seconds = run_time * fraction
                for drawing, motion, start, end in moving:
                    progress = min(1, max(0, (seconds - motion["start"]) / (motion["end"] - motion["start"])))
                    drawing.move_to(start + progress * (end - start))
                    if motion["fade_in"]:
                        drawing.set_opacity(progress)

            self.play(manim.UpdateFromAlphaFunc(manim.Group(*self.mobjects), update, rate_func=manim.linear),
                      run_time=run_time)

    with manim.tempconfig({
        "renderer": "cairo", "frame_width": width, "frame_height": height,
        "pixel_width": spec["width"], "pixel_height": spec["height"], "frame_rate": spec["fps"],
        "media_dir": str(destination.parent), "output_file": destination.stem,
        "images_dir": str(destination.parent), "video_dir": str(destination.parent),
        "format": destination.suffix[1:], "transparent": destination.suffix in {".png", ".mov"},
        "disable_caching": True, "progress_bar": "none", "notify_outdated_version": False,
    }):
        AssetScene().render()


if __name__ == "__main__":
    render(json.load(sys.stdin), Path(sys.argv[1]))
