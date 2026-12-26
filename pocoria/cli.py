import argparse
import sys
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime
from itertools import count
from pathlib import Path
from time import perf_counter

from .analysis import (
    Codex, add_transcript, evidence_for, extract_window, load_prompt, make_plan, revise_plan, transcript,
)
from .media import PocoriaError, json_text, load_json, log, write_json
from .project import PLAN, load_project, validate_plan
from .render import prepare_voices, render, verify
from .summary import ExecutionSummary, active_summary, measure


def make_parser():
    parser = argparse.ArgumentParser(prog="pocoria", description="Codex を利用したローカル動画編集")
    commands = parser.add_subparsers(dest="command", required=True)

    def project_command(name, description):
        command = commands.add_parser(name, help=description)
        command.add_argument("project", type=Path, help="素材と編集指示を記載した Markdown (既存のプロジェクト JSON も可)")
        return command

    def analysis_options(command):
        command.add_argument("--samples", type=int, default=6, help="窓ごとの等間隔サンプル数 (1–12)")
        command.add_argument("--whisper-model", type=Path, help="ローカルの whisper.cpp モデル")

    analyze = project_command("analyze", "元動画のフレーム・シーン変化・音声情報をローカル抽出")
    analysis_options(analyze)
    analyze.add_argument("--window", type=int, default=30, help="分析窓の秒数 (1–120)")
    analyze.add_argument("-o", "--output", required=True, type=Path, help="分析結果 JSON")

    inspect = project_command("inspect", "指定区間を詳しくローカル調査")
    analysis_options(inspect)
    inspect.add_argument("source", help="元動画の素材 ID")
    inspect.add_argument("start", type=float, help="開始秒")
    inspect.add_argument("end", type=float, help="終了秒")
    inspect.add_argument("-o", "--output", required=True, type=Path, help="分析結果 JSON")

    for name, description in (("plan", "Codex で編集計画を作成"), ("run", "編集計画と完成動画を生成")):
        command = project_command(name, description)
        analysis_options(command)
        command.add_argument("--window", type=int, default=30, help="分析窓の秒数 (1–120)")
        command.add_argument("--allow-codex", action="store_true",
                             help="指示・フレーム・分析テキストの送信と Codex による分析・Web 調査を許可")
        command.add_argument("--no-web-research", action="store_true", help="実況向けの Web 調査を省略")
        command.add_argument("--model", help="Codex のモデル名")
        command.add_argument("--observation-prompt", type=Path, help="映像観察プロンプトの Markdown")
        command.add_argument("--editor-prompt", type=Path, help="編集計画プロンプトの Markdown")
        if name == "plan":
            command.add_argument("-o", "--output", type=Path,
                                 help="編集計画 JSON (既定: output/YYYYMMDDhhmmss_edit.json)")
        else:
            command.add_argument("--plan", type=Path,
                                 help="保存する編集計画 JSON (既定: output/YYYYMMDDhhmmss_edit.json)")
            render_options(command)

    renderer = project_command("render", "既存の編集計画から MP4 をローカル生成")
    renderer.add_argument("plan", type=Path, help="編集計画 JSON")
    render_options(renderer)

    revision = project_command("revise", "既存の編集計画を自然言語で修正して MP4 を生成")
    revision.add_argument("base_plan", type=Path, help="修正元の編集計画 JSON")
    revision.add_argument("--instruction", required=True, help="完成動画に対する修正指示")
    revision.add_argument("--reference-video", type=Path, help="静止画を参照する修正前の完成 MP4")
    revision.add_argument("--allow-codex", action="store_true",
                          help="修正指示・計画・素材情報・参照静止画を Codex に送信することを許可")
    revision.add_argument("--model", help="Codex のモデル名")
    revision.add_argument("--plan", type=Path,
                          help="修正後の編集計画 JSON (既定: output/YYYYMMDDhhmmss_edit.json)")
    render_options(revision)

    preview = project_command("review", "編集計画の検証と素材・台本の確認")
    preview.add_argument("plan", type=Path, help="編集計画 JSON")
    preview.add_argument("-o", "--output", type=Path, help="確認用 JSON")

    check = commands.add_parser("verify", help="完成動画のストリームとデコードを確認")
    check.add_argument("movie", type=Path, help="確認する動画")
    commands.add_parser("schema", help="編集計画の JSON Schema を表示")
    return parser


def render_options(command):
    command.add_argument("-o", "--output", type=Path,
                         help="完成動画 MP4 (既定: output/YYYYMMDDhhmmss_video.mp4)")
    command.add_argument("--report", type=Path, help="編集・素材・台本・出力の確認用 JSON")
    command.add_argument("--voicevox-url", help="実況台詞の送信を許可する VOICEVOX の URL")


def default_outputs(project, names, reservations, *, report_path):
    directory = Path("output")
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    for index in count(1):
        number = "" if index == 1 else f"_{index}"
        paths = {name: directory / f"{timestamp}_{name}{number}{extension}"
                 for name, extension in names.items()}
        reservation = directory / f".pocoria-{timestamp}{number}.lock"
        try:
            reservation.mkdir()
        except FileExistsError:
            continue
        with ExitStack() as attempt:
            attempt.callback(reservation.rmdir)
            if any(path.exists() or path.is_symlink() or path.resolve() == report_path
                   for path in paths.values()):
                continue
            outputs = {name: project.output(path, names[name]) for name, path in paths.items()}
            reservations.enter_context(attempt.pop_all())
            return outputs


def analysis_output(evidence):
    return [
        {**window, "frames": [{**frame, "file": str(directory / frame["file"])}
                              for frame in window["frames"]]}
        for window, directory in evidence
    ]


def review(project, plan, timing):
    used = set()
    for item in plan["clips"]:
        used.add(item["source"])
        if item["background"]:
            used.add(item["background"])
    for item in plan["images"] + plan["audio"]:
        used.add(item["asset"])
    for style in ([item["style"] for item in plan["captions"]]
                  + [cue["subtitle"] for cue in plan["voices"] if cue["subtitle"]]):
        if style["font"]:
            used.add(style["font"])
    assets = []
    for asset_id in sorted(used):
        asset = project.assets[asset_id]
        assets.append({"id": asset_id, "file": str(asset.path), "kind": asset.kind})
    return {
        "duration": timing.duration, "frame_count": timing.frames, "fps": timing.rate,
        "width": plan["output"]["width"], "height": plan["output"]["height"],
        "clips": plan["clips"], "images": plan["images"], "captions": plan["captions"],
        "audio": plan["audio"], "script": plan["voices"],
        "assets": assets, "warnings": list(plan["notes"]),
    }


def run_cli(args, reservations):
    command = args.command
    if command == "schema":
        with measure("スキーマ出力"):
            print(json_text(PLAN))
        return
    if command == "verify":
        with measure("動画検証"):
            print(json_text(asdict(verify(args.movie.resolve(), decode=True))))
        return

    with measure("入力・出力の準備"):
        project = load_project(args.project)
        if command in {"render", "review", "revise"}:
            base_path = (args.base_plan if command == "revise" else args.plan).resolve()
            project.protected.add(base_path)
            plan = load_json(base_path)
            if isinstance(plan, dict):
                plan.pop("credits", None)
        else:
            if command in {"plan", "run"} and not args.allow_codex:
                raise PocoriaError("Codex による分析と編集判断を実行するには --allow-codex を指定してください")
            if not 1 <= args.samples <= 12 or not 1 <= getattr(args, "window", 30) <= 120:
                raise PocoriaError("--samples は 1–12、--window は 1–120 で指定してください")
            model = args.whisper_model.resolve() if args.whisper_model else None
            if model:
                if not model.is_file() or project.cache.parent in model.parents:
                    raise PocoriaError("キャッシュ外のローカル Whisper モデルを指定してください")
                project.protected.add(model)
        if command == "revise":
            if not args.allow_codex:
                raise PocoriaError("Codex による修正を実行するには --allow-codex を指定してください")
            instruction = args.instruction.strip()
            if not instruction:
                raise PocoriaError("--instruction に修正指示を書いてください")
            base_timing = validate_plan(project, plan)
            reference_video = args.reference_video.resolve() if args.reference_video else None
            if reference_video is not None:
                verify(reference_video, timing=base_timing,
                       width=plan["output"]["width"], height=plan["output"]["height"])
                project.protected.add(reference_video)
        if command in {"analyze", "inspect"}:
            destination = project.output(args.output, ".json")
        if command in {"plan", "render", "run", "revise"}:
            name, extension = ("edit", ".json") if command == "plan" else ("video", ".mp4")
            saves_plan = command in {"run", "revise"}
            missing = {}
            if args.output is None:
                missing[name] = extension
            if saves_plan and args.plan is None:
                missing["edit"] = ".json"
            if missing:
                Path("output").mkdir(exist_ok=True)
            report_arg = getattr(args, "report", None)
            report_path = project.output(report_arg, ".json") if report_arg else None
            destination = project.output(args.output, extension) if args.output else None
            plan_path = project.output(args.plan, ".json") if saves_plan and args.plan else None
            if plan_path is not None and plan_path == report_path:
                raise PocoriaError("編集計画と確認用レポートの出力先を分けてください")
            if missing:
                defaults = default_outputs(project, missing, reservations, report_path=report_path)
                if destination is None:
                    destination = defaults[name]
                if saves_plan and plan_path is None:
                    plan_path = defaults["edit"]

    if command == "inspect":
        with measure("ローカル分析"):
            asset = project.asset(args.source, "video")
            window, directory = extract_window(project, asset, args.start, args.end, args.samples)
            local = add_transcript(window, transcript(asset, project.cache, model))
        with measure("分析結果の保存"):
            write_json(destination, analysis_output([(local, directory)])[0])
            log(f"分析結果 {destination}")
        return
    prepared_voices = None
    if command in {"analyze", "plan", "run"}:
        with measure("入力・出力の準備"):
            if command != "analyze":
                observation_prompt = load_prompt("observe.md", args.observation_prompt)
                editor_prompt = load_prompt("editor.md", args.editor_prompt)
            project.cache.mkdir(parents=True, exist_ok=True)
        with measure("ローカル分析"):
            evidence = evidence_for(project, args.window, args.samples, model)
        if command == "analyze":
            with measure("分析結果の保存"):
                write_json(destination, analysis_output(evidence))
                log(f"分析結果 {destination}")
            return
        codex = Codex(args.model)
        plan = make_plan(project, codex, evidence, model,
                         observation_prompt=observation_prompt, editor_prompt=editor_prompt,
                         web_research=not args.no_web_research)
        if command == "plan":
            with measure("編集計画の保存"):
                write_json(destination, plan)
                log(f"編集計画 {destination}")
            return
    if command == "revise":
        codex = Codex(args.model)
        plan = revise_plan(project, codex, plan, base_timing, instruction, reference_video)
    if command in {"run", "revise"}:
        rewrite = codex.shorten_speech if command == "run" else None
        try:
            prepared_voices = prepare_voices(project, plan, args.voicevox_url, rewrite=rewrite)
        finally:
            with measure("編集計画の保存"):
                write_json(plan_path, plan)
                log(f"編集計画 {plan_path}")
    with measure("編集計画の検証"):
        timing = validate_plan(project, plan)
        report = review(project, plan, timing)
    if command == "review":
        with measure("確認用レポートの出力"):
            if args.output:
                write_json(project.output(args.output, ".json"), report)
            else:
                print(json_text(report))
        return
    for warning in report["warnings"]:
        log(f"確認事項 {warning}")
    info = render(project, plan, timing, destination, args.voicevox_url, prepared_voices=prepared_voices)
    log(f"完成動画 {destination}")
    if report_path:
        with measure("確認用レポートの出力"):
            write_json(report_path, {**report, "movie": str(destination), "media": asdict(info)})
            log(f"確認用レポート {report_path}")


def main(argv=None):
    start = perf_counter()
    args = make_parser().parse_args(argv)
    summary = ExecutionSummary()
    context = active_summary.set(summary)
    try:
        with ExitStack() as reservations:
            run_cli(args, reservations)
    except (OSError, UnicodeError, PocoriaError) as error:
        print(f"エラー {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("処理を中断しました", file=sys.stderr)
        return 130
    finally:
        active_summary.reset(context)
    summary.log(perf_counter() - start)
    return 0
