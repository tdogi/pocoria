import math
from collections import Counter
from fractions import Fraction

from .analysis import REVISION, asset_inventory, load_prompt
from .media import PocoriaError, json_text, log
from .project import project_with_plan_assets, validate_plan, visual_asset_ids
from .summary import measure
from .voice import Voicevox


MAX_REVISIONS = 3


def voice_content(cue):
    return {
        key: value for key, value in cue.items()
        if key not in {"start", "end"} and value is not None
    }


def place_voices(plan, measured):
    if len(plan["voices"]) != len(measured):
        raise PocoriaError("発話の配置では台詞の数を変えられません")
    prepared = []
    previous_end = 0
    for placed, (original, path, info, seconds) in zip(plan["voices"], measured):
        if voice_content(placed) != voice_content(original):
            raise PocoriaError("発話の配置では台詞、話者、速度、字幕設定を変えられません")
        start = placed["start"]
        if start < previous_end - 1e-6 or start < 0:
            raise PocoriaError("発話を台本順に並べ、実測した発話区間が重ならないようにしてください")
        end = start + seconds
        placed["end"] = end
        previous_end = end
        prepared.append(({**placed, "fade_in": 0, "fade_out": 0}, path, info))
    return prepared


def preserve_speeds(current, candidate):
    rates = {(cue["character"], cue["speaker"], cue.get("speed")) for cue in current["voices"]}
    if any((cue["character"], cue["speaker"], cue.get("speed")) not in rates for cue in candidate["voices"]):
        raise PocoriaError("尺の調整では話者や読み上げ速度を変更できません")
    clip_rates = {}
    for clip in current["clips"]:
        clip_rates.setdefault(clip["source"], set()).add(clip["speed"])
    for clip in candidate["clips"]:
        if clip["speed"] not in clip_rates.get(clip["source"], {1}):
            raise PocoriaError("尺の調整ではクリップの速度を変更できません")
    previous_freezes, planned_freezes = (
        Counter((clip["source"], clip["start"], clip["freeze"])
                for clip in plan["clips"] if clip["freeze"] is not None)
        for plan in (current, candidate)
    )
    if planned_freezes - previous_freezes:
        raise PocoriaError("尺の調整では静止区間を追加・変更できません")


@measure("タイムラインと尺の調整")
def update_plan(project, codex, current, context, *, measured=None, duration_check=None):
    resolved = project_with_plan_assets(project, current)
    data = {**context, "assets": asset_inventory(resolved), "current_plan": current}
    if measured is not None:
        data["voice_seconds"] = [seconds for _, _, _, seconds in measured]
    else:
        data["duration_check"] = duration_check
    template = load_prompt("duration.md")
    issues = []
    for _ in range(MAX_REVISIONS):
        response = codex.ask(
            template + "\n\n" + json_text({**data, "previous_validation_issues": issues}), REVISION,
        )
        if response["blockers"]:
            raise PocoriaError("尺を調整できません\n" + "\n".join(response["blockers"]))
        try:
            candidate = response["plan"]
            if candidate is None:
                raise PocoriaError("更新後の編集計画がありません")
            preserve_speeds(current, candidate)
            used = visual_asset_ids(candidate)
            for key in ("manim_assets", "web_images"):
                retained = [item for item in current.get(key, []) if item["id"] in used]
                if retained:
                    candidate[key] = retained
            prepared = None
            if measured is not None:
                prepared = place_voices(candidate, measured)
                if not candidate["clips"] and candidate["output"]["duration"] is not None:
                    # Keep the last fraction of a frame when a WAV ends between frames.
                    fps = Fraction(candidate["output"]["fps"])
                    end = candidate["output"]["duration"]
                    candidate["output"]["duration"] = float(math.ceil(end * fps - 1e-9) / fps)
            elif current["voices"]:
                before = [cue["text"] for cue in current["voices"]]
                after = [cue["text"] for cue in candidate["voices"]]
                if not after or before == after:
                    raise PocoriaError("尺の再調整では台本全体を見直して台詞の内容を変更してください")
            validate_plan(project_with_plan_assets(project, candidate), candidate)
        except (PocoriaError, ValueError, ZeroDivisionError) as error:
            issues.append(str(error))
            log(f"尺を調整した編集計画の検証エラー {error}")
        else:
            return candidate, prepared
    raise PocoriaError("尺を調整した編集計画が検証を通過しませんでした\n" + "\n".join(issues))


def prepare_target_plan(project, codex, draft, voicevox_url, instruction):
    current = draft.plan
    target = draft.target_seconds
    lower, upper = target * 0.9, target * 1.1
    context = {
        "project_instructions": project.instructions, "instruction": instruction,
        **(draft.evidence or {}),
    }
    engine = None
    if current["voices"]:
        if not voicevox_url:
            raise PocoriaError("実況音声の合成には --voicevox-url を指定してください")
        project.cache.mkdir(parents=True, exist_ok=True)
        engine = Voicevox(voicevox_url, project.cache)
    for attempt in range(MAX_REVISIONS + 1):
        prepared = []
        if engine is not None:
            with measure("音声準備"):
                measured = [(cue, *engine.measure(cue)) for cue in current["voices"]]
            current, prepared = update_plan(project, codex, current, context, measured=measured)
        draft.plan = current
        resolved = project_with_plan_assets(project, current)
        timing = validate_plan(resolved, current)
        seconds = timing.duration
        log(f"完成予定尺 {seconds:.3f} 秒（目標範囲 {lower:.3f}〜{upper:.3f} 秒）")
        if lower - 1e-9 <= seconds <= upper + 1e-9:
            return current
        if attempt == MAX_REVISIONS:
            break
        log(f"完成予定尺を受けた台本・構成の見直し {attempt + 1}/{MAX_REVISIONS}")
        try:
            current, _ = update_plan(project, codex, current, context, duration_check={
                "planned_seconds": seconds, "minimum_seconds": lower, "maximum_seconds": upper,
                "direction": "shorten" if seconds > upper else "lengthen",
            })
        except PocoriaError as error:
            raise PocoriaError(f"完成予定尺 {seconds:.3f} 秒で目標範囲外です。{error}") from error
    raise PocoriaError(
        f"{MAX_REVISIONS} 回の見直し後も、完成予定尺 {seconds:.3f} 秒が"
        f"目標範囲 {lower:.3f}〜{upper:.3f} 秒に収まりませんでした"
    )
