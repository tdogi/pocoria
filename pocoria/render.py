from pathlib import Path
from tempfile import TemporaryDirectory

from .media import (
    PocoriaError, cache_key, ffmpeg, fingerprint, log, media_input, number, probe, publish,
)
from .summary import measure
from .voice import SpeechTooLong, Voicevox


RATE = 48000
AUDIO = f"aresample={RATE}:async=1:first_pts=0,aformat=channel_layouts=stereo"
SILENCE = f"anullsrc=channel_layout=stereo:sample_rate={RATE}"


class Graph:
    def __init__(self):
        self.lines = []

    def add(self, inputs, filters):
        label = f"node{len(self.lines)}"
        self.lines.append("".join(f"[{item}]" for item in inputs) + filters + f"[{label}]")
        return label

    def args(self, cwd):
        # A file also avoids the OS command-line size limit on long timelines.
        (cwd / "filters.ffgraph").write_text(";\n".join(self.lines), encoding="utf-8")
        return ["-filter_complex_script", "filters.ffgraph"]


class Inputs:
    def __init__(self):
        self.args = []
        self.count = 0

    def add(self, path, *, seek=0, limit=None, loop=False, gif=False):
        if loop or gif:
            self.args += ["-stream_loop", "-1"]
        self.args += media_input(path, seek=seek, limit=limit, gif=gif)
        index = self.count
        self.count += 1
        return index


def video_fades(item, duration, *, alpha=False):
    extra = ":alpha=1" if alpha else ""
    filters = ""
    if item["fade_in"]:
        filters += f",fade=t=in:st=0:d={number(item['fade_in'])}{extra}"
    if item["fade_out"]:
        filters += f",fade=t=out:st={number(duration - item['fade_out'])}:d={number(item['fade_out'])}{extra}"
    return filters


def audio_fades(item, duration):
    filters = ""
    if item["fade_in"]:
        filters += f",afade=t=in:st=0:d={number(item['fade_in'])}"
    if item["fade_out"]:
        filters += f",afade=t=out:st={number(max(0, duration - item['fade_out']))}:d={number(item['fade_out'])}"
    return filters


def tempo(speed):
    filters = []
    while speed < 0.5:
        filters.append("atempo=0.5")
        speed *= 2
    while speed > 2:
        filters.append("atempo=2")
        speed /= 2
    if speed != 1:
        filters.append(f"atempo={number(speed)}")
    return "".join(f",{item}" for item in filters)


def audio_length(duration):
    return f"apad,atrim=end_sample={round(duration * RATE)},asetpts=N/SR/TB"


def video_length(frames, rate, duration):
    return (
        f"fps=fps={rate}:start_time=0,tpad=stop_mode=clone:stop_duration={number(duration)},"
        f"trim=end_frame={frames},settb=expr=1/({rate}),setpts=N"
    )


def scale(width, height, mode):
    return (f"scale={width}:{height}:force_original_aspect_ratio={mode}:"
            "force_divisible_by=2,setsar=1")


def normalize_sar():
    return "scale=w='max(2,trunc(iw*sar/2)*2)':h=ih,setsar=1"


def image_source(inputs, asset, duration, timing):
    limit = duration + timing.seconds(1) if asset.is_gif else None
    index = inputs.add(asset.path, limit=limit, gif=asset.is_gif)
    return f"{index}:{asset.info.video}"


def image_geometry(layer):
    rect = layer["rect"]
    width, height = rect["width"], rect["height"]
    crop = layer.get("crop")
    if crop is None:
        return f"{normalize_sar()},{scale(width, height, 'decrease')}"

    left, top = number(crop["x"]), number(crop["y"])
    right = number(crop["x"] + crop["width"])
    bottom = number(crop["y"] + crop["height"])
    # Round both edges on the source pixel grid and keep at least one pixel per axis.
    return (
        f"format=rgba,crop=w='max(1,round(iw*{right})-round(iw*{left}))':"
        f"h='max(1,round(ih*{bottom})-round(ih*{top}))':"
        f"x='round(iw*{left})':y='round(ih*{top})':exact=1,"
        f"scale=w='max(1,min({width},round({height}*dar)))':"
        f"h='max(1,min({height},round({width}/dar)))',setsar=1"
    )


def clip_cache(project, clip, timing, frames, width, height):
    asset = project.asset(clip["source"], "video")
    background = project.asset(clip["background"], "image") if clip["background"] else None
    key = cache_key(
        "clip-gif-1" if background and background.is_gif else "clip-4",
        {key: value for key, value in clip.items() if key != "transition"},
        timing.rate, width, height, fingerprint(asset.path),
        fingerprint(background.path) if background else None,
    )
    target = project.cache / f"clip-{key}.mkv"
    if target.is_file():
        log(f"クリップのキャッシュを再利用 {asset.id}")
        return target
    duration = timing.seconds(frames)
    source_length = clip["end"] - clip["start"]
    freeze = clip["freeze"] is not None
    graph = Graph()
    inputs = Inputs()
    limit = min(source_length + 1, 1.5) if freeze else source_length + 1
    index = inputs.add(asset.path, seek=clip["start"], limit=limit)
    rect = clip["rect"] or {"x": 0, "y": 0, "width": width, "height": height}
    w, h = rect["width"], rect["height"]
    filters = "trim=end_frame=1" if freeze else f"trim=duration={number(source_length)}"
    filters += ",settb=AVTB"
    if not freeze and clip["speed"] != 1:
        filters += f",setpts=PTS/{number(clip['speed'])}"
    if clip["crop"]:
        crop = clip["crop"]
        filters += (
            f",crop=w='max(2,iw*{number(crop['width'])})':h='max(2,ih*{number(crop['height'])})':"
            f"x='iw*{number(crop['x'])}':y='ih*{number(crop['y'])}':exact=1"
        )
    filters += f",{normalize_sar()},{scale(w, h, 'decrease')},{video_length(frames, timing.rate, duration)}"
    foreground = graph.add([f"{index}:{asset.info.video}"], filters)
    canvas = graph.add([], f"color=c=black:s={width}x{height}:r={timing.rate},trim=end_frame={frames}")
    if background:
        source = image_source(inputs, background, duration, timing)
        select = f"fps=fps={timing.rate}:start_time=0" if background.is_gif else "trim=end_frame=1"
        image = graph.add(
            [source], f"{select},{normalize_sar()},{scale(width, height, 'increase')},crop={width}:{height}",
        )
        canvas = graph.add([canvas, image], "overlay=eof_action=repeat")
    video = graph.add(
        [canvas, foreground],
        f"overlay=x='{rect['x']}+({w}-overlay_w)/2':y='{rect['y']}+({h}-overlay_h)/2'"
        f":eof_action=repeat,setsar=1{video_fades(clip, duration)}",
    )
    if asset.info.audio is None or freeze or clip["volume"] == 0:
        audio = graph.add([], f"{SILENCE},{audio_length(duration)}")
    else:
        filters = (
            f"{AUDIO},atrim=duration={number(source_length)}{tempo(clip['speed'])},"
            f"{audio_length(duration)},volume={number(clip['volume'])}{audio_fades(clip, duration)}"
        )
        audio = graph.add([f"{index}:{asset.info.audio}"], filters)

    log(f"クリップ作成 {asset.id} {clip['start']:.3f}–{clip['end']:.3f} 秒")
    with TemporaryDirectory(dir=project.cache) as scratch:
        directory = Path(scratch)
        temporary = directory / "clip.mkv"
        ffmpeg([
            *inputs.args, *graph.args(directory), "-map", f"[{video}]", "-map", f"[{audio}]",
            "-c:v", "ffv1", "-level", "3", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le",
            str(temporary),
        ], cwd=directory)
        temporary.replace(target)
    return target


def combine(graph, inputs, paths, plan, timing):
    videos, audios = [], []
    for path, frames in zip(paths, timing.clips):
        index = inputs.add(path)
        duration = timing.seconds(frames)
        videos.append(graph.add(
            [f"{index}:v:0"], f"{video_length(frames, timing.rate, duration)},format=yuv444p",
        ))
        audios.append(graph.add([f"{index}:a:0"], audio_length(duration)))
    video, audio = videos[0], audios[0]
    frames_so_far = timing.clips[0]
    for index in range(1, len(paths)):
        overlap = timing.transitions[index]
        if overlap:
            offset = timing.seconds(frames_so_far - overlap)
            duration = timing.seconds(overlap)
            kind = plan["clips"][index]["transition"]["kind"]
            video = graph.add(
                [video, videos[index]],
                f"xfade=transition={kind}:duration={number(duration)}:offset={number(offset)}",
            )
            audio = graph.add([audio, audios[index]], f"acrossfade=ns={round(duration * RATE)}")
        else:
            video = graph.add([video, videos[index]], "concat=n=2:v=1:a=0")
            audio = graph.add([audio, audios[index]], "concat=n=2:v=0:a=1")
        frames_so_far += timing.clips[index] - overlap
        # concat/xfade choose their own time base. Re-anchor each splice to frame/sample counts.
        video = graph.add(
            [video], f"{video_length(frames_so_far, timing.rate, timing.seconds(frames_so_far))},format=yuv444p",
        )
        audio = graph.add([audio], audio_length(timing.seconds(frames_so_far)))
    return video, audio


def draw_layers(project, graph, inputs, video, plan, timing, directory, voice_captions):
    layers = [(layer["z"], "image", layer) for layer in plan["images"]]
    layers += [(caption["style"]["z"], "caption", caption)
               for caption in [*plan["captions"], *voice_captions]]
    for index, (_, kind, layer) in enumerate(sorted(layers, key=lambda item: item[0])):
        start, end = layer["start"], layer["end"]
        enable = f"enable='gte(t,{number(start)})*lt(t,{number(end)})'"
        if kind == "image":
            asset = project.asset(layer["asset"], "image")
            rect = layer["rect"]
            duration = end - start
            source = image_source(inputs, asset, duration, timing)
            filters = f"{image_geometry(layer)},"
            filters += f"format=rgba,colorchannelmixer=aa={number(layer['opacity'])},"
            fades = video_fades(layer, duration, alpha=True)
            if asset.is_gif:
                filters += f"fps=fps={timing.rate}:start_time=0{fades},settb=AVTB,"
            else:
                filters = f"trim=end_frame=1,{filters}"
                filters += f"tpad=stop_mode=clone:stop_duration={number(duration + timing.seconds(1))},"
                filters += f"fps={timing.rate}{fades},"
            image = graph.add([source], f"{filters}setpts=PTS+{number(start)}/TB")
            video = graph.add(
                [video, image],
                f"overlay=x={rect['x']}:y={rect['y']}:format=yuv444:eof_action=pass:{enable}",
            )
        else:
            style = layer["style"]
            if style["font"] is not None:
                filename = f"font-{index}.ttf"
                (directory / filename).symlink_to(project.asset(style["font"], "font").path)
                font = f"fontfile={filename}"
            else:
                font = "font='Noto Sans CJK JP'"
            # Some drawtext builds render the newline itself as a missing glyph.
            for line_number, line in enumerate(layer["text"].splitlines()):
                if not line:
                    continue
                textfile = f"caption-{index}-{line_number}.txt"
                (directory / textfile).write_text(line, encoding="utf-8")
                y = style["y"] + line_number * round(style["size"] * 1.25)
                video = graph.add(
                    [video],
                    f"drawtext={font}:textfile={textfile}:expansion=none:"
                    f"x={style['x']}:y={y}:fontsize={style['size']}:"
                    f"fontcolor=0x{style['color'][1:]}:borderw={style['outline']}:bordercolor=black:{enable}",
                )
    return video


def audio_track(graph, inputs, path, stream, item, total):
    duration = item["end"] - item["start"]
    offset = item.get("offset", 0)
    is_loop = item.get("loop", False)
    source = inputs.add(path, limit=offset + duration + 0.1, loop=is_loop)
    delay = round(item["start"] * RATE)
    return graph.add(
        [f"{source}:{stream}"],
        f"{AUDIO},atrim=start_sample={round(offset * RATE)}:end_sample={round((offset + duration) * RATE)},"
        f"asetpts=N/SR/TB,volume={number(item['volume'])}"
        f"{audio_fades(item, duration)},adelay={delay}S:all=1,{audio_length(total)}",
    )


def mix(graph, labels):
    if len(labels) == 1:
        return labels[0]
    return graph.add(labels, f"amix=inputs={len(labels)}:normalize=0:dropout_transition=0")


def duck(graph, audio, windows, gain):
    if gain == 1 or not windows:
        return audio
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1] + 0.16:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    ramps = [f"clip(min((t-{number(start)}+0.08)/0.08,({number(end)}+0.08-t)/0.08),0,1)"
             for start, end in merged]
    return graph.add([audio], f"volume='1-{number(1-gain)}*({'+'.join(ramps)})':eval=frame")


@measure("音声準備")
def prepare_voices(project, plan, voicevox_url, *, rewrite=None):
    if not plan["voices"]:
        return []
    if not voicevox_url:
        raise PocoriaError("実況音声の合成には --voicevox-url を指定してください")
    project.cache.mkdir(parents=True, exist_ok=True)
    engine = Voicevox(voicevox_url, project.cache)
    voices = []
    accepted = []
    for cue in plan["voices"]:
        for attempt in range(4):
            try:
                path, info, duration = engine.synthesize(cue)
            except SpeechTooLong as error:
                if rewrite is None or attempt == 3:
                    raise
                log(f"VOICEVOX 台詞を短縮 {attempt + 1}/3 {error}")
                cue = {**cue, **rewrite(cue, error.duration, error.limit)}
            else:
                break
        accepted.append(cue)
        timed_cue = {**cue, "end": cue["start"] + duration, "fade_in": 0, "fade_out": 0}
        voices.append((timed_cue, path, info))
    plan["voices"] = accepted
    return voices


@measure("動画書き出し")
def render(project, plan, timing, destination, voicevox_url, *, prepared_voices=None):
    voices = (prepare_voices(project, plan, voicevox_url)
              if prepared_voices is None else prepared_voices)
    voice_captions = [{**cue, "style": cue["subtitle"]}
                      for cue, _, _ in voices if cue["subtitle"] is not None]
    project.cache.mkdir(parents=True, exist_ok=True)
    spec = plan["output"]
    width, height = spec["width"], spec["height"]
    paths = [clip_cache(project, clip, timing, frames, width, height)
             for clip, frames in zip(plan["clips"], timing.clips)]
    with TemporaryDirectory(dir=destination.parent, prefix=".pocoria-") as scratch:
        directory = Path(scratch)
        inputs, graph = Inputs(), Graph()
        if paths:
            video, audio = combine(graph, inputs, paths, plan, timing)
        else:
            video = graph.add([], f"color=c=black:s={width}x{height}:r={timing.rate},trim=end_frame={timing.frames}")
            audio = graph.add([], f"{SILENCE},{audio_length(timing.duration)}")
        video = draw_layers(project, graph, inputs, video, plan, timing, directory, voice_captions)

        background, foreground, speech = [audio], [], []
        for item in plan["audio"]:
            if item["volume"] == 0:
                continue
            asset = project.asset(item["asset"], "audio")
            track = audio_track(graph, inputs, asset.path, asset.info.audio, item, timing.duration)
            if item["role"] == "music":
                background.append(track)
            else:
                foreground.append(track)
                if item["role"] == "dialogue":
                    speech.append((item["start"], item["end"]))
        for cue, path, info in voices:
            if cue["volume"]:
                foreground.append(audio_track(graph, inputs, path, info.audio, cue, timing.duration))
                speech.append((cue["start"], cue["end"]))
        audio = mix(graph, [duck(graph, mix(graph, background), speech, plan["duck_gain"]), *foreground])
        audio = graph.add(
            [audio], f"alimiter=limit=0.95:level=0:latency=1{audio_fades(spec, timing.duration)},"
            f"{audio_length(timing.duration)}",
        )
        video = graph.add([video], f"setsar=1{video_fades(spec, timing.duration)},format=yuv420p")
        temporary = directory / "movie.mp4"
        log(f"MP4 出力 {timing.duration:.3f} 秒")
        ffmpeg([
            *inputs.args, *graph.args(directory), "-map", f"[{video}]", "-map", f"[{audio}]",
            "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
            "-r", timing.rate, "-fps_mode", "cfr",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(temporary),
        ], cwd=directory, progress=True)
        info = verify(temporary, timing=timing, width=width, height=height)
        publish(temporary, destination)
    return info


def verify(path, *, timing=None, width=None, height=None, decode=False):
    info = probe(path)
    duration = info.require_duration(path)
    if info.video is None or info.audio is None or info.audio_duration is None:
        raise PocoriaError("映像と音声のストリームを確認できません")
    if timing and (
        abs(duration - timing.duration) > timing.seconds(1) / 2 + 0.002
        or (info.width, info.height, info.fps) != (width, height, timing.rate)
    ):
        raise PocoriaError(f"出力の長さ・解像度・フレームレートが計画と一致しません: {info}")
    reported_rate = info.fps.split("/") if info.fps else []
    fps = (int(reported_rate[0]) / int(reported_rate[1])
           if len(reported_rate) == 2 and int(reported_rate[1]) else 0)
    if abs(duration - info.audio_duration) > max(0.05, 1 / fps if fps else 0):
        raise PocoriaError(f"映像と音声の長さが一致しません: {info}")
    if decode:
        ffmpeg(["-xerror", *media_input(path), "-map", f"0:{info.video}", "-map", f"0:{info.audio}",
                "-f", "null", "-"], progress=True)
    return info
