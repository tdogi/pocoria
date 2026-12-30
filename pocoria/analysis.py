import json
import math
import re
import subprocess
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from .manim_assets import ManimUnavailable
from .media import (
    PocoriaError, cache_key, ffmpeg, fingerprint, json_text, load_json, log,
    media_input, number, run, write_json,
)
from .project import (
    Asset, NUMBER, RANGE, STRING, array, check, nullable, obj, plan_schema, project_with_plan_assets,
    validate_plan, validate_text, visual_asset_ids,
)
from .summary import measure, record_tokens
from .web_images import add_web_images


OBSERVATION = obj(events=array(obj(time={"type": "number"}, description=STRING)),
                  summary=STRING, uncertainties=array(STRING))
RESPONSE = obj(plan=nullable(plan_schema(require_optional_fields=True)),
               investigate=array(RANGE), blockers=array(STRING))
REVISION = obj(plan=nullable(plan_schema(require_optional_fields=True, include_manim=False)), blockers=array(STRING))
TARGET_DURATION = nullable({**NUMBER, "description": (
    "今回の指示に明記された動画全体の目標尺を秒に換算した値。指定がなければ null。"
    "場面や字幕の長さ、以前の指示の尺、計画の完成尺からは推定しない。"
)})
TRANSCRIPT = array(obj(start={"type": "number"}, end={"type": "number"}, text=STRING))
SPEECH_REVISION = obj(text=STRING, speech_text=nullable(STRING))
RESEARCH_TOPICS = obj(topics=array(STRING))
RESEARCH = obj(
    findings=array(obj(topic=STRING, fact=STRING, sources=array(obj(title=STRING, url=STRING)))),
    uncertainties=array(STRING),
)


@dataclass
class EditDraft:
    plan: dict
    target_seconds: float | None = None
    evidence: dict | None = None


def target_seconds(response):
    target = response.get("target_duration_seconds")
    if target is not None and (not math.isfinite(target) or target <= 0):
        raise PocoriaError("動画全体の目標尺には 0 より大きい秒数を指定してください")
    return target


def log_result(label, result):
    log(f"{label}\n{json_text(result)}")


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
            log(f"ローカル分析 キャッシュ再利用 {asset.id} {start:.2f}–{end:.2f} 秒")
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
    result = {
        **evidence,
        "transcript": None if cues is None else [
            cue for cue in cues if cue["start"] < evidence["end"] and cue["end"] > evidence["start"]
        ],
    }
    transcript_count = None if cues is None else len(result["transcript"])
    log_result(
        f"ローカル分析結果 {result['source']} {result['start']:.2f}–{result['end']:.2f} 秒",
        {"frame_count": len(result["frames"]), "scene_changes": result["scene_changes"],
         "audio": result["audio"], "transcript_count": transcript_count},
    )
    return result


def codex_events(events):
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def completed_web_search(events):
    for event in events:
        if event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "web_search":
            return True
    return False


def token_usage(events):
    total = None
    for event in events:
        if event.get("type") != "turn.completed":
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            return None
        counts = (usage.get("input_tokens"), usage.get("output_tokens"))
        if any(type(count) is not int or count < 0 for count in counts):
            return None
        total = (total or 0) + sum(counts)
    return total


class Codex:
    def __init__(self, model):
        self.model = model

    def ask(self, prompt, schema, images=(), *, web_search=False):
        with TemporaryDirectory(prefix="pocoria-codex-") as scratch:
            directory = Path(scratch)
            spec = directory / "schema.json"
            answer = directory / "answer.json"
            write_json(spec, schema)
            search_mode = "live" if web_search else "disabled"
            command = [
                "codex", "exec", "--json", "--ephemeral", "--ignore-user-config",
                "--skip-git-repo-check", "--sandbox", "read-only", "--disable", "shell_tool",
                "--disable", "apps", "--disable", "image_generation",
                "-c", f'web_search="{search_mode}"', "--cd", scratch,
                "--output-schema", str(spec), "--output-last-message", str(answer),
            ]
            if self.model:
                command += ["--model", self.model]
            for path in images:
                command += ["--image", str(path)]
            try:
                process = subprocess.run(
                    [*command, "-"], input=prompt, capture_output=True, text=True, errors="replace",
                )
            except OSError:
                record_tokens(None)
                raise
            events = list(codex_events(process.stdout))
            record_tokens(token_usage(events))
            if process.returncode:
                raise PocoriaError(f"Codex CLI が終了コード {process.returncode} で失敗しました")
            if web_search and not completed_web_search(events):
                raise PocoriaError("Codex の Web 検索が確認できませんでした")
            if not answer.is_file():
                raise PocoriaError("Codex が構造化された結果を返しませんでした")
            result = load_json(answer)
            check(result, schema, "Codex response")
            return result

    @measure("台詞の短縮")
    def shorten_speech(self, cue, duration, limit):
        prompt = (
            "VOICEVOX で合成した台詞が割り当て時間を超えました。"
            "要点と話者の口調を保ち、短い言い回しに変更して、上限より余裕のある台詞にしてください。"
            "合成・再生速度、開始・終了時刻は固定です。台詞の内容を短くして調整してください。"
            "字幕の text と読み上げ用の speech_text の意味をそろえてください。"
            "読みの指定が不要な場合は speech_text を null にしてください。\n\n"
            + json_text({"text": cue["text"], "speech_text": cue.get("speech_text"), "speed": cue.get("speed"),
                         "character": cue["character"], "measured_seconds": duration, "limit_seconds": limit})
        )
        revision = self.ask(prompt, SPEECH_REVISION)
        validate_text(revision["text"])
        if revision["speech_text"] is not None:
            validate_text(revision["speech_text"])
        return revision


def load_prompt(filename, path=None):
    source = path if path is not None else files("pocoria").joinpath("prompts", filename)
    try:
        template = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise PocoriaError(f"プロンプトを読み込めません {source}: {error}") from error
    if not template.strip():
        raise PocoriaError(f"プロンプトが空です: {source}")
    return template.rstrip("\n")


@measure("Codex 映像観察")
def observe(project, codex, evidence, directory, template):
    key = cache_key("observations-3", codex.model, directory.name, evidence, template)
    target = project.cache / f"observation-{key}.json"
    window = f"{evidence['source']} {evidence['start']:.2f}–{evidence['end']:.2f} 秒"
    if target.is_file():
        observation = load_json(target)
        log_result(f"Codex 映像分析の応答（キャッシュ再利用） {window}", observation)
        return observation
    log(f"Codex 映像分析 {window}")
    prompt = template + "\n" + json_text(evidence)
    observation = codex.ask(prompt, OBSERVATION, [directory / frame["file"] for frame in evidence["frames"]])
    log_result(f"Codex 映像分析の応答 {window}", observation)
    if any(not evidence["start"] <= event["time"] <= evidence["end"] for event in observation["events"]):
        raise PocoriaError("Codex の観察結果に分析区間外の時刻があります")
    write_json(target, observation, cache=True)
    return observation


def public_source(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in {"http", "https"} and bool(parts.hostname)
                and parts.username is None and parts.password is None
                and not any(char.isspace() for char in url))
    except ValueError:
        return False


@measure("Codex Web 調査")
def research_commentary(codex, instructions, observations, attempted):
    log("Codex 実況向けWeb調査の論点抽出")
    topics = []
    try:
        topics_prompt = load_prompt("research-topics.md") + "\n\n" + json_text({
            "instructions": instructions,
            "observations": [entry["observation"] for entry in observations],
            "attempted_topics": sorted(attempted),
        })
        selection = codex.ask(topics_prompt, RESEARCH_TOPICS)
        for topic in selection["topics"]:
            topic = topic.strip()
            key = topic.casefold()
            if 0 < len(topic) <= 120 and not re.search(r"[/\\@\x00-\x1f]", topic) and key not in attempted:
                topics.append(topic)
                attempted.add(key)
        log_result("Codex 実況向けWeb調査の対象", {"topics": topics})
        if not topics:
            log("実況向けWeb調査 対象なし")
            return None
        prompt = load_prompt("research.md") + "\n\n" + json_text({"topics": topics})
        log("Codex 実況向けWeb調査")
        research = codex.ask(prompt, RESEARCH, web_search=True)
    except (OSError, UnicodeError, PocoriaError) as error:
        research = {"findings": [], "uncertainties": [f"実況向けWeb調査を完了できませんでした（{error}）"]}
    findings = []
    for finding in research["findings"]:
        sources = [source for source in finding["sources"] if public_source(source["url"])]
        if sources and finding["fact"].strip():
            findings.append({**finding, "sources": sources})
        else:
            research["uncertainties"].append(f"{finding['topic']} は出典を確認できませんでした")
    if topics and not findings and not research["uncertainties"]:
        research["uncertainties"].append("調査対象について出典付きの情報を確認できませんでした")
    result = {"topics": topics, "findings": findings, "uncertainties": research["uncertainties"]}
    log_result("Codex 実況向けWeb調査の応答", result)
    return result


def asset_inventory(project):
    inventory = []
    for asset in project.assets.values():
        entry = {"id": asset.id, "kind": asset.kind, "description": asset.description}
        if asset.kind in {"video", "audio"}:
            entry["duration"] = asset.info.require_duration(asset.path)
        if asset.kind in {"video", "image"}:
            entry["width"], entry["height"] = asset.info.width, asset.info.height
        inventory.append(entry)
    return inventory


@measure("Codex 編集計画の修正")
def revise_plan(project, codex, plan, timing, instruction, reference_video):
    template = load_prompt("revise.md")
    timeline = []
    end = 0
    for index, (frames, overlap) in enumerate(zip(timing.clips, timing.transitions)):
        start = end - overlap
        end = start + frames
        timeline.append({"clip_index": index, "start": timing.seconds(start), "end": timing.seconds(end)})

    frames = []
    images = []
    if reference_video is not None:
        with measure("参照動画のローカル分析"):
            asset = Asset("reference-video", reference_video, "video")
            end = min(timing.duration, asset.info.require_duration(asset.path))
            samples, directory = extract_window(project, asset, 0, end, 12)
            frames = [frame["time"] for frame in samples["frames"]]
            images = [directory / frame["file"] for frame in samples["frames"]]

    issues = []
    data = {
        "instruction": instruction, "project_instructions": project.instructions,
        "current_plan": plan, "assets": asset_inventory(project),
        "movie_duration": timing.duration, "clip_timeline": timeline, "image_times": frames,
    }
    for attempt in range(1, 4):
        log(f"Codex 編集計画の修正 {attempt}/3")
        prompt = template + "\n\n" + json_text({**data, "previous_validation_issues": issues})
        schema = obj(**REVISION["properties"], target_duration_seconds=TARGET_DURATION)
        response = codex.ask(prompt, schema, images)
        if response["blockers"]:
            raise PocoriaError("編集計画を修正できません\n" + "\n".join(response["blockers"]))
        try:
            revised = response["plan"]
            if revised is None:
                raise PocoriaError("修正後の plan がありません")
            target = target_seconds(response)
            validate_plan(project, revised)
        except PocoriaError as error:
            issues.append(str(error))
            log(f"修正後の編集計画の検証エラー {error}")
        else:
            used = visual_asset_ids(revised)
            for key in ("manim_assets", "web_images"):
                retained = [spec for spec in plan.get(key, []) if spec["id"] in used]
                if retained:
                    revised[key] = retained
            return EditDraft(revised, target)
    raise PocoriaError("修正後の編集計画が検証を通過しませんでした\n" + "\n".join(issues))


@measure("Codex 編集計画")
def make_plan(project, codex, evidence, whisper_model, *, observation_prompt, editor_prompt,
              web_research=True, web_images=False, capture_duration=False):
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
    inventory = asset_inventory(project)
    manim_prompt = load_prompt("manim.md")
    schema = RESPONSE
    if capture_duration:
        schema = obj(**RESPONSE["properties"], target_duration_seconds=TARGET_DURATION)
        editor_prompt += (
            "\n\n動画全体の目標尺は、指示にある場合だけ target_duration_seconds に返します。"
            "台詞と場面の内容から初稿を組み、尺合わせのための無音、静止、引き延ばしを入れません。"
            "指定尺がある場合の実測と台本の見直しは、初稿の提出後に別工程で行います。"
        )
    issues = []
    research = []
    attempted_topics = set()
    researched_windows = None
    if not web_research:
        log("実況向けWeb調査 無効")
    for attempt in range(4):
        if web_research and researched_windows != len(observations):
            result = research_commentary(codex, instructions, observations, attempted_topics)
            if result is not None:
                research.append(result)
            researched_windows = len(observations)
        log(f"Codex 編集計画 {attempt + 1}/4")
        prompt = editor_prompt + "\n\n" + json_text({
            "instructions": instructions, "assets": inventory, "evidence": observations, "research": research,
            "manim_guidelines": manim_prompt,
            "previous_validation_issues": issues, "remaining_attempts": 3 - attempt,
        })
        response = codex.ask(prompt, schema)
        log_result(f"Codex 編集計画の応答 {attempt + 1}/4", response)
        if response["blockers"]:
            raise PocoriaError("編集計画を作成できません\n" + "\n".join(response["blockers"]))
        if response["investigate"] and attempt < 3:
            for item in response["investigate"][:3]:
                try:
                    with measure("ローカル分析"):
                        if not 0 < item["end"] - item["start"] <= 20:
                            raise PocoriaError("追加調査は 1 区間 20 秒以内で指定してください")
                        asset = project.asset(item["source"], "video")
                        local, directory = extract_window(project, asset, item["start"], item["end"], 10)
                except PocoriaError as error:
                    issues.append(str(error))
                    log(f"編集計画の検証エラー {error}")
                    continue
                with measure("ローカル分析"):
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
            issue = "plan がありません"
            issues.append(issue)
            log(f"編集計画の検証エラー {issue}")
            continue
        try:
            plan = response["plan"]
            target = target_seconds(response) if capture_duration else None
            resolved = project_with_plan_assets(project, plan)
            timing = validate_plan(resolved, plan)
        except ManimUnavailable:
            raise
        except PocoriaError as error:
            issues.append(str(error))
            log(f"編集計画の検証エラー {error}")
        else:
            if not plan.get("manim_assets"):
                plan.pop("manim_assets", None)
            if web_images:
                add_web_images(resolved, codex, plan, timing, observations)
            return EditDraft(plan, target, {"observations": observations, "research": research} if target else None)
    raise PocoriaError("編集計画が検証を通過しませんでした\n" + "\n".join(issues))
