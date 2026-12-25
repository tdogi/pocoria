import math
import re
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from .media import (
    PocoriaError, cache_key, ffmpeg, fingerprint, json_text, load_json, log,
    media_input, number, run, write_json,
)
from .project import RANGE, STRING, array, check, nullable, obj, plan_schema, validate_plan


OBSERVATION = obj(events=array(obj(time={"type": "number"}, description=STRING)),
                  summary=STRING, uncertainties=array(STRING))
RESPONSE = obj(plan=nullable(plan_schema(require_speech_text=True)),
               investigate=array(RANGE), blockers=array(STRING))
TRANSCRIPT = array(obj(start={"type": "number"}, end={"type": "number"}, text=STRING))


def transcript(asset, cache, whisper_model):
    if asset.transcript:
        result = load_json(asset.transcript)
        check(result, TRANSCRIPT, f"{asset.id}.transcript")
        if any(not 0 <= cue["start"] < cue["end"] <= asset.info.duration + 0.25 for cue in result):
            raise PocoriaError(f"{asset.id}: 文字起こしの時刻が動画の範囲外です")
        return result
    if whisper_model is None or asset.info.audio is None:
        return None
    key = cache_key("whisper-1", fingerprint(asset.path), fingerprint(whisper_model))
    target = cache / f"{key}.json"
    if target.is_file():
        return load_json(target)
    log(f"ローカル文字起こし {asset.id}")
    with TemporaryDirectory(dir=cache) as scratch:
        wav = Path(scratch) / "speech.wav"
        output = Path(scratch) / "transcript"
        ffmpeg([*media_input(asset.path), "-map", f"0:{asset.info.audio}",
                "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)])
        run(["whisper-cli", "-m", str(whisper_model), "-f", str(wav),
             "-l", "auto", "-oj", "-of", str(output)])
        response = load_json(output.with_suffix(".json"))
        result = [
            {"start": cue["offsets"]["from"] / 1000, "end": cue["offsets"]["to"] / 1000,
             "text": cue["text"].strip()}
            for cue in response["transcription"] if cue["text"].strip()
        ]
    write_json(target, result, cache=True)
    return result


def audio_window(asset, start, end):
    if asset.info.audio is None:
        return {"stream": False}
    result = ffmpeg(
        [*media_input(asset.path, seek=start, limit=end - start),
         "-map", f"0:{asset.info.audio}", "-af", "silencedetect=n=-40dB:d=0.45,volumedetect",
         "-f", "null", "-"], level="info",
    )
    return {
        "stream": True,
        "levels": dict(re.findall(r"(mean_volume|max_volume):\s*([^\n]+)", result.stderr)),
        "silence": [{"marker": kind, "time": round(start + float(offset), 3)}
                    for kind, offset in re.findall(r"silence_(start|end):\s*([-\d.]+)", result.stderr)],
    }


def scene_window(asset, start, end):
    result = ffmpeg(
        [*media_input(asset.path, seek=start, limit=end - start),
         "-map", f"0:{asset.info.video}", "-an",
         "-vf", "scale=320:-2,select='gt(scene,0.30)',showinfo",
         "-fps_mode", "passthrough", "-f", "null", "-"], level="info",
    )
    return [round(start + float(offset), 3)
            for offset in re.findall(r"pts_time:([0-9.eE+-]+)", result.stderr)]


def extract_window(project, asset, start, end, samples):
    total = asset.info.require_duration(asset.path)
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end <= total + 1e-6:
        raise PocoriaError(f"{asset.id}: 分析区間を 0–{total:.3f} 秒で指定してください")
    directory = project.cache / cache_key("evidence-2", fingerprint(asset.path), start, end, samples)
    index = directory / "index.json"
    if index.is_file():
        cached = load_json(index)
        if all((directory / frame["file"]).is_file() for frame in cached["frames"]):
            return {**cached, "source": asset.id}, directory

    log(f"ローカル分析 {asset.id} {start:.2f}–{end:.2f} 秒")
    directory.mkdir(parents=True, exist_ok=True)
    scenes = scene_window(asset, start, end)
    # Sample uniformly, and keep a few transition-adjacent frames even in long windows.
    times = [start + (end - start) * i / samples for i in range(samples)]
    selected = [scenes[i * len(scenes) // min(4, len(scenes))] for i in range(min(4, len(scenes)))]
    times = sorted({round(time, 6) for time in (*times, *selected) if time < end})
    frames = []
    with TemporaryDirectory(dir=directory) as scratch:
        for index_number, time in enumerate(times):
            filename = f"frame-{index_number:02d}.jpg"
            temporary = Path(scratch) / filename
            ffmpeg([*media_input(asset.path, seek=time), "-map", f"0:{asset.info.video}",
                    "-an", "-frames:v", "1", "-vf",
                    "scale=w='min(768,iw)':h='min(768,ih)':force_original_aspect_ratio=decrease",
                    "-q:v", "3", "-update", "1", str(temporary)])
            if temporary.is_file():
                temporary.replace(directory / filename)
                frames.append({"file": filename, "time": time})
    if not frames:
        raise PocoriaError(f"{asset.id}: {start:.3f} 秒付近で映像フレームを取得できません")
    evidence = {
        "source": asset.id, "start": start, "end": end,
        "frames": frames, "scene_changes": scenes, "audio": audio_window(asset, start, end),
    }
    write_json(index, evidence, cache=True)
    return evidence, directory


def evidence_for(project, window, samples, whisper_model):
    all_evidence = []
    for asset in project.sources:
        total = asset.info.require_duration(asset.path)
        cues = transcript(asset, project.cache, whisper_model)
        for start in range(0, math.ceil(total), window):
            end = min(start + window, total)
            evidence, directory = extract_window(project, asset, start, end, samples)
            all_evidence.append((add_transcript(evidence, cues), directory))
    return all_evidence


def add_transcript(evidence, cues):
    return {
        **evidence,
        "transcript": None if cues is None else [
            cue for cue in cues if cue["start"] < evidence["end"] and cue["end"] > evidence["start"]
        ],
    }


class Codex:
    def __init__(self, model):
        self.model = model

    def ask(self, prompt, schema, images=()):
        with TemporaryDirectory(prefix="pocoria-codex-") as scratch:
            directory = Path(scratch)
            spec = directory / "schema.json"
            answer = directory / "answer.json"
            write_json(spec, schema)
            command = [
                "codex", "exec", "--ephemeral", "--ignore-user-config",
                "--skip-git-repo-check", "--sandbox", "read-only", "--disable", "shell_tool",
                "--disable", "apps", "--disable", "image_generation",
                "-c", 'web_search="disabled"', "--cd", scratch,
                "--output-schema", str(spec), "--output-last-message", str(answer),
            ]
            if self.model:
                command += ["--model", self.model]
            for path in images:
                command += ["--image", str(path)]
            run([*command, "-"], stdin=prompt)
            if not answer.is_file():
                raise PocoriaError("Codex が構造化された結果を返しませんでした")
            result = load_json(answer)
            check(result, schema, "Codex response")
            return result


def load_prompt(filename, path=None):
    source = path if path is not None else files("pocoria").joinpath("prompts", filename)
    try:
        template = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise PocoriaError(f"プロンプトを読み込めません {source}: {error}") from error
    if not template.strip():
        raise PocoriaError(f"プロンプトが空です: {source}")
    return template.rstrip("\n")


def observe(project, codex, evidence, directory, template):
    key = cache_key("observations-3", codex.model, directory.name, evidence, template)
    target = project.cache / f"observation-{key}.json"
    if target.is_file():
        return load_json(target)
    log(f"Codex 映像分析 {evidence['source']} {evidence['start']:.2f}–{evidence['end']:.2f} 秒")
    prompt = template + "\n" + json_text(evidence)
    observation = codex.ask(prompt, OBSERVATION, [directory / frame["file"] for frame in evidence["frames"]])
    if any(not evidence["start"] <= event["time"] <= evidence["end"] for event in observation["events"]):
        raise PocoriaError("Codex の観察結果に分析区間外の時刻があります")
    write_json(target, observation, cache=True)
    return observation


def make_plan(project, codex, evidence, whisper_model, *, observation_prompt, editor_prompt):
    instructions = project.instructions
    if not instructions.strip():
        raise PocoriaError("指示ファイルが空です")
    observations = []
    for window, directory in evidence:
        observations.append({
            "source": window["source"], "start": window["start"], "end": window["end"],
            "audio": window["audio"], "transcript": window["transcript"],
            "observation": observe(project, codex, window, directory, observation_prompt),
        })
    inventory = []
    for asset in project.assets.values():
        entry = {"id": asset.id, "kind": asset.kind, "description": asset.description,
                 "license": asset.license, "credit": asset.credit}
        if asset.kind in {"video", "audio"}:
            entry["duration"] = asset.info.require_duration(asset.path)
        if asset.kind in {"video", "image"}:
            entry["width"], entry["height"] = asset.info.width, asset.info.height
        inventory.append(entry)
    issues = []
    for attempt in range(4):
        log(f"Codex 編集計画 {attempt + 1}/4")
        prompt = editor_prompt + "\n\n" + json_text({
            "instructions": instructions, "assets": inventory, "evidence": observations,
            "previous_validation_issues": issues, "remaining_attempts": 3 - attempt,
        })
        response = codex.ask(prompt, RESPONSE)
        if response["blockers"]:
            raise PocoriaError("編集計画を作成できません\n" + "\n".join(response["blockers"]))
        if response["investigate"] and attempt < 3:
            for item in response["investigate"][:3]:
                try:
                    if not 0 < item["end"] - item["start"] <= 20:
                        raise PocoriaError("追加調査は 1 区間 20 秒以内で指定してください")
                    asset = project.asset(item["source"], "video")
                    local, directory = extract_window(project, asset, item["start"], item["end"], 10)
                except PocoriaError as error:
                    issues.append(str(error))
                    continue
                local = add_transcript(local, transcript(asset, project.cache, whisper_model))
                observations.append({
                    "source": asset.id, "start": local["start"], "end": local["end"],
                    "reason": item["reason"], "audio": local["audio"], "transcript": local["transcript"],
                    "observation": observe(project, codex, local, directory, observation_prompt),
                })
            continue
        if response["investigate"]:
            raise PocoriaError("追加調査の要求が残っています。inspect で範囲を確認できます")
        if response["plan"] is None:
            issues.append("plan がありません")
            continue
        try:
            validate_plan(project, response["plan"])
        except PocoriaError as error:
            issues.append(str(error))
        else:
            return response["plan"]
    raise PocoriaError("編集計画が検証を通過しませんでした\n" + "\n".join(issues))
