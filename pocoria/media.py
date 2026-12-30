import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile


class PocoriaError(Exception):
    pass


class RenderMemoryError(PocoriaError):
    pass


def memory_kib(path, field):
    try:
        for line in Path(path).read_text().splitlines():
            if line.startswith(field + ":"):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def log(message):
    print(message, file=sys.stderr, flush=True)


def number(value):
    return f"{value:.9f}"


def run(args, *, cwd=None, stdin=None):
    result = subprocess.run(
        args, cwd=cwd, input=stdin, capture_output=True, text=True, errors="replace",
    )
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[-4000:]
        raise PocoriaError(f"{args[0]} が失敗しました ({result.returncode})\n{detail}")
    return result


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise PocoriaError(f"JSON を読み込めません {path}: {error}") from error


def json_text(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)


def cache_key(*items):
    data = json.dumps(items, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def fingerprint(path):
    info = path.stat()
    return [str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def publish(temporary, destination):
    try:
        os.link(temporary, destination)
    except FileExistsError as error:
        raise PocoriaError(f"出力先は既に存在します: {destination}") from error


def write_json(path, data, *, cache=False):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json_text(data) + "\n", encoding="utf-8")
        if cache:
            temporary.replace(path)
        else:
            publish(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


# Limit media inputs to local, self-contained formats.
FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,flv,"
    "asf,ogg,mp3,wav,flac,aac,aiff,opus,image2,png_pipe,jpeg_pipe,"
    "webp_pipe,bmp_pipe,tiff_pipe,gif,apng"
)
LOCAL = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]


def media_input(path, *, seek=0, limit=None, gif=False):
    args = [*LOCAL]
    if seek:
        args += ["-ss", number(seek)]
    if limit is not None:
        args += ["-t", number(limit)]
    if gif:
        # Decode one pass at a time so stream_loop controls the repeat count.
        args += ["-f", "gif", "-ignore_loop", "1"]
    # image2 treats percent signs as a sequence by default.
    elif path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}:
        args += ["-f", "image2", "-pattern_type", "none"]
    return [*args, "-i", str(path)]


FFMPEG = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-filter_complex_threads", "1"]


def ffmpeg(args, *, cwd=None, level="error", progress=False, memory_budget=None):
    command = [*FFMPEG, "-loglevel", level, *args]
    if not progress:
        return run(command, cwd=cwd)
    command = [*FFMPEG, "-loglevel", level, "-stats", *args]
    peak = 0
    pid = None
    if memory_budget is None:
        code = subprocess.run(command, cwd=cwd).returncode
    else:
        with subprocess.Popen(command, cwd=cwd) as process:
            pid = process.pid
            try:
                while True:
                    rss = memory_kib(f"/proc/{pid}/status", "VmRSS") or 0
                    peak = max(peak, rss)
                    available = memory_kib("/proc/meminfo", "MemAvailable")
                    if rss > memory_budget:
                        raise RenderMemoryError(f"FFmpeg のメモリ上限に到達しました（RSS {rss / 1024:.0f} MiB）")
                    if rss and available is not None and available < 384 * 1024:
                        raise RenderMemoryError(f"システムの利用可能メモリが不足しています"
                                                f"（空き {available / 1024:.0f} MiB、FFmpeg RSS {rss / 1024:.0f} MiB）")
                    try:
                        code = process.wait(timeout=0.1)
                    except subprocess.TimeoutExpired:
                        continue
                    break
            finally:
                if process.poll() is None:
                    process.kill()
    if code == -signal.SIGKILL:
        details = []
        if pid is not None:
            details.append(f"PID {pid}")
        if peak:
            details.append(f"観測した最大RSS {peak / 1024:.0f} MiB")
        context = f"（{'、'.join(details)}）" if details else ""
        raise PocoriaError(f"FFmpeg が SIGKILL で強制終了しました{context}。"
                           "メモリ不足による終了かどうかは、OSのカーネルログで確認できます")
    if code:
        raise PocoriaError(f"ffmpeg が失敗しました ({code})")


@dataclass(frozen=True)
class MediaInfo:
    duration: float | None
    audio_duration: float | None
    video: int | None
    audio: int | None
    width: int | None
    height: int | None
    fps: str | None

    def require_duration(self, path):
        if not self.duration or self.duration <= 0:
            raise PocoriaError(f"メディアの長さを取得できません: {path}")
        return self.duration


def probe(path, *, audio_only=False):
    result = run([
        "ffprobe", "-v", "error", *LOCAL, "-show_format", "-show_streams",
        "-of", "json", str(path),
    ])
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream["codec_type"] == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    audio = next((stream for stream in streams if stream["codec_type"] == "audio"), None)
    video_data = video or {}

    def duration(stream):
        if stream is None:
            return None
        value = stream.get("duration")
        if value in (None, "N/A"):
            tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
            tag = tags.get("duration")
            if tag and re.fullmatch(r"\d+:\d+:\d+(?:\.\d+)?", tag):
                hours, minutes, seconds = map(float, tag.split(":"))
                return hours * 3600 + minutes * 60 + seconds
            value = data.get("format", {}).get("duration")
        return float(value) if value not in (None, "N/A") else None

    return MediaInfo(
        duration(audio if audio_only else video or audio), duration(audio),
        video_data.get("index"), None if audio is None else audio["index"],
        video_data.get("width"), video_data.get("height"), video_data.get("avg_frame_rate"),
    )
