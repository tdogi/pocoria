import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from .media import (
    PocoriaError, RenderMemoryError, cache_key, ffmpeg, fingerprint, log, media_input, memory_kib, number, probe,
    publish,
)
from .render_windows import DEFAULT_SEGMENT_BUDGET_MIB, RenderWindow, RenderWindows, render_memory_budget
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


def draw_layers(project, graph, inputs, video, plan, timing, directory, voice_captions, window=None):
    layers = [(layer["z"], "image", layer) for layer in plan["images"]]
    layers += [(caption["style"]["z"], "caption", caption)
               for caption in [*plan["captions"], *voice_captions]]
    for index, (_, kind, layer) in enumerate(sorted(layers, key=lambda item: item[0])):
        if window is not None and not window.overlaps(layer, timing):
            continue
        start, end = layer["start"], layer["end"]
        enable = f"enable='gte(t,{number(start)})*lt(t,{number(end)})'"
        if kind == "image":
            asset = project.asset(layer["asset"], "image")
            rect = layer["rect"]
            duration = end - start
            visible_duration = min(end, timing.seconds(window.end)) - start if window is not None else duration
            source = image_source(inputs, asset, visible_duration, timing)
            filters = f"{image_geometry(layer)},"
            filters += f"format=rgba,colorchannelmixer=aa={number(layer['opacity'])},"
            fades = video_fades(layer, duration, alpha=True)
            elapsed = timing.seconds(max(0, window.start - 2)) - start if window is not None else 0
            if asset.is_gif:
                filters += f"fps=fps={timing.rate}:start_time=0{fades},settb=AVTB,"
            else:
                filters = f"trim=end_frame=1,{filters}"
                # Start stills near the window while retaining their frame phase and fade time.
                skipped = max(0, int(elapsed * timing.fps))
                remaining = visible_duration - timing.seconds(skipped)
                filters += f"tpad=stop_mode=clone:stop_duration={number(remaining + timing.seconds(1))},"
                filters += f"fps={timing.rate},setpts=PTS+{skipped}{fades},"
            if asset.is_gif and elapsed > 0:
                filters += f"trim=start={number(elapsed)},"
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


def audio_track(graph, inputs, path, stream, item, start_sample, end_sample):
    duration = item["end"] - item["start"]
    offset = item.get("offset", 0)
    is_loop = item.get("loop", False)
    item_start = round(item["start"] * RATE)
    skip = max(0, start_sample - item_start)
    length = end_sample - item_start
    source = inputs.add(path, limit=offset + min(duration, length / RATE) + 0.1, loop=is_loop)
    delay = max(0, item_start - start_sample)
    return graph.add(
        [f"{source}:{stream}"],
        f"{AUDIO},atrim=start_sample={round(offset * RATE)}:end_sample={round((offset + duration) * RATE)},"
        f"asetpts=N/SR/TB,volume={number(item['volume'])}"
        f"{audio_fades(item, duration)},atrim=start_sample={skip}:end_sample={length},"
        f"asetpts=N/SR/TB,adelay={delay}S:all=1,{audio_length((end_sample - start_sample) / RATE)}",
    )


def mix(graph, labels):
    if len(labels) == 1:
        return labels[0]
    return graph.add(labels, f"amix=inputs={len(labels)}:normalize=0:dropout_transition=0")


def duck(graph, audio, windows, gain, start_time, end_time):
    if gain == 1 or not windows:
        return audio
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1] + 0.16:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    ramps = [f"clip(min((t-({number(start - start_time)})+0.08)/0.08,"
             f"(({number(end - start_time)})+0.08-t)/0.08),0,1)"
             for start, end in merged if end + 0.08 > start_time and start - 0.08 < end_time]
    if not ramps:
        return audio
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


def render_window(project, plan, timing, layout, paths, voices, voice_captions, speech,
                  window, directory, destination, memory_budget, *, split):
    spec = plan["output"]
    width, height = spec["width"], spec["height"]
    start_time, end_time = timing.seconds(window.start), timing.seconds(window.end)
    start_sample, end_sample = round(start_time * RATE), round(end_time * RATE)
    duration = timing.seconds(window.end - window.start)
    inputs, graph = Inputs(), Graph()
    if paths:
        indices = [i for i, start in enumerate(layout.starts)
                   if start < window.end and start + timing.clips[i] > window.start]
        first, last = indices[0], indices[-1] + 1
        frames = timing.clips[first:last]
        overlaps = [0, *timing.transitions[first + 1:last]]
        local = replace(timing, clips=frames, transitions=overlaps, frames=sum(frames) - sum(overlaps))
        video, audio = combine(graph, inputs, paths[first:last], {"clips": plan["clips"][first:last]}, local)
        offset = window.start - layout.starts[first]
        video = graph.add([video], f"trim=start_frame={offset}:end_frame={offset + window.end - window.start},"
                          f"settb=expr=1/({timing.rate}),setpts=N+{window.start}")
        audio_offset = start_sample - round(timing.seconds(layout.starts[first]) * RATE)
        audio = graph.add([audio], f"atrim=start_sample={audio_offset},"
                          f"{audio_length((end_sample - start_sample) / RATE)}")
    else:
        video = graph.add([], f"color=c=black:s={width}x{height}:r={timing.rate},"
                          f"trim=end_frame={window.end - window.start},setpts=N+{window.start}")
        audio = graph.add([], f"{SILENCE},{audio_length((end_sample - start_sample) / RATE)}")
    video = draw_layers(project, graph, inputs, video, plan, timing, directory, voice_captions, window)

    background, foreground = [audio], []
    for item in plan["audio"]:
        if item["volume"] and window.overlaps(item, timing):
            asset = project.asset(item["asset"], "audio")
            track = audio_track(graph, inputs, asset.path, asset.info.audio, item, start_sample, end_sample)
            (background if item["role"] == "music" else foreground).append(track)
    for cue, path, info in voices:
        if cue["volume"] and window.overlaps(cue, timing):
            foreground.append(audio_track(graph, inputs, path, info.audio, cue, start_sample, end_sample))
    audio = mix(graph, [duck(graph, mix(graph, background), speech, plan["duck_gain"], start_time, end_time),
                        *foreground])
    video = graph.add([video], f"setsar=1{video_fades(spec, timing.duration)},format=yuv420p,"
                      f"settb=expr=1/({timing.rate}),setpts=N")
    video_args = ["-map", f"[{video}]", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
                  "-pix_fmt", "yuv420p", "-r", timing.rate, "-fps_mode", "cfr"]
    if split:
        video_args += ["-bf", "0", "-video_track_timescale", str(timing.fps.numerator), str(destination)]
        audio_args = ["-map", f"[{audio}]", "-c:a", "pcm_f32le", "-f", "f32le", str(directory / "audio.pcm")]
    else:
        audio = graph.add([audio], final_audio(spec, duration))
        audio_args = ["-map", f"[{audio}]", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                      str(destination)]
    ffmpeg([*inputs.args, *graph.args(directory), *video_args, *audio_args], cwd=directory,
           progress=True, memory_budget=memory_budget)


def final_audio(spec, duration):
    return f"alimiter=limit=0.95:level=0:latency=1{audio_fades(spec, duration)},{audio_length(duration)}"


def join_windows(parts, timing, spec, directory, destination, memory_budget):
    listing = directory / "parts.ffconcat"
    listing.write_text("ffconcat version 1.0\n" + "".join(
        f"file {part.parent.name}/{part.name}\n" for part in parts
    ), encoding="ascii")
    pcm = directory / "audio.pcm"
    with pcm.open("wb") as output:
        for part in parts:
            audio = part.parent / "audio.pcm"
            with audio.open("rb") as source:
                shutil.copyfileobj(source, output)
            audio.unlink()
    if pcm.stat().st_size != round(timing.duration * RATE) * 8:
        raise PocoriaError("分割書き出しの音声サンプル数が編集計画と一致しません")
    step = timing.fps.denominator
    # Rebuild a continuous CFR timeline in ticks, independent of the concat
    # demuxer's rounded segment timestamps. Parts use no B-frames.
    timestamps = f"setts=pts=N*{step}:dts=N*{step}:duration={step}"
    ffmpeg(["-f", "concat", "-safe", "1", "-protocol_whitelist", "file", "-i", str(listing),
            "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", str(pcm),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-bsf:v", timestamps,
            "-video_track_timescale", str(timing.fps.numerator),
            "-af", final_audio(spec, timing.duration), "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(destination)],
           cwd=directory, progress=True, memory_budget=memory_budget)


@measure("動画書き出し")
def render(project, plan, timing, destination, voicevox_url, *, prepared_voices=None,
           max_segment_seconds=None, no_segment_split=False, segment_budget_mib=DEFAULT_SEGMENT_BUDGET_MIB):
    voices = (prepare_voices(project, plan, voicevox_url)
              if prepared_voices is None else prepared_voices)
    voice_captions = [{**cue, "style": cue["subtitle"]}
                      for cue, _, _ in voices if cue["subtitle"] is not None]
    speech = [(item["start"], item["end"]) for item in plan["audio"]
              if item["volume"] and item["role"] == "dialogue"]
    speech.extend((cue["start"], cue["end"]) for cue, _, _ in voices if cue["volume"])
    project.cache.mkdir(parents=True, exist_ok=True)
    spec = plan["output"]
    width, height = spec["width"], spec["height"]
    available_kib = memory_kib("/proc/meminfo", "MemAvailable")
    memory_budget = render_memory_budget(available_kib)
    if available_kib is not None:
        segment_budget_mib = min(segment_budget_mib, available_kib / 4096)
    layout = RenderWindows(project, plan, timing, voices, segment_budget_mib)
    windows = [RenderWindow(0, timing.frames)] if no_segment_split else layout.select(max_segment_seconds)
    paths = [clip_cache(project, clip, timing, frames, width, height)
             for clip, frames in zip(plan["clips"], timing.clips)]
    with TemporaryDirectory(dir=destination.parent, prefix=".pocoria-") as scratch:
        directory = Path(scratch).resolve()
        temporary = directory / "movie.mp4"
        log(f"MP4 出力 {timing.duration:.3f} 秒（{len(windows)} 区間）")
        parts = []

        def write(window, depth, *, split):
            start, end = timing.seconds(window.start), timing.seconds(window.end)
            # PCM takes 8 bytes per stereo sample. Leave space for both the
            # intermediate video and the final file in addition to that audio.
            if split and shutil.disk_usage(directory).free < round(timing.duration * RATE) * 8 + 64 * 1024 ** 2:
                raise PocoriaError("分割書き出しの作業領域に空き容量が不足しています")
            part_dir = directory / f"part-{window.start}"
            part_dir.mkdir()
            path = part_dir / "video.mp4" if split else temporary
            log(f"書き出し区間 {start:.3f}–{end:.3f} 秒")
            try:
                render_window(project, plan, timing, layout, paths, voices, voice_captions, speech,
                              window, part_dir, path, memory_budget, split=split)
            except RenderMemoryError as error:
                if no_segment_split:
                    raise PocoriaError(f"一括書き出しに失敗しました: {error}") from error
                path.unlink(missing_ok=True)
                shutil.rmtree(part_dir)
                mid = layout.boundary(window.start, (window.start + window.end) // 2, window.end)
                if depth >= 3 or not window.start < mid < window.end:
                    raise PocoriaError(f"書き出し区間 {start:.3f}–{end:.3f} 秒: {error}") from error
                log(f"書き出し区間 {start:.3f}–{end:.3f} 秒: {error}。区間を分割して再試行します")
                write(RenderWindow(window.start, mid), depth + 1, split=True)
                write(RenderWindow(mid, window.end), depth + 1, split=True)
            except PocoriaError as error:
                raise PocoriaError(f"書き出し区間 {start:.3f}–{end:.3f} 秒: {error}") from error
            else:
                if split:
                    parts.append(path)

        for window in windows:
            write(window, 0, split=len(windows) > 1)
        if parts:
            join_windows(parts, timing, spec, directory, temporary, memory_budget)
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
