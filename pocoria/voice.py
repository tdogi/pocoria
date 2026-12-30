import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .media import PocoriaError, cache_key, log, probe


class SpeechTooLong(PocoriaError):
    def __init__(self, cue, duration):
        self.duration = duration
        self.limit = cue["end"] - cue["start"]
        super().__init__(
            f"実況 {cue['character']} ({cue['start']:.3f} 秒開始) の台詞「{cue['text']}」は "
            f"{duration:.3f} 秒です。割り当ての {self.limit:.3f} 秒に収まるよう台詞を短くしてください"
        )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


class Voicevox:
    def __init__(self, url, cache):
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment):
            raise PocoriaError("VOICEVOX の URL は http(s) の接続先で指定してください")
        self.url = url.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.cache = cache
        self.version = self.request("/version").decode()

    def request(self, path, params=None, data=None):
        suffix = f"?{urlencode(params)}" if params else ""
        headers = {"Content-Type": "application/json"} if data else {}
        method = "GET" if params is None else "POST"
        request = Request(self.url + path + suffix, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=90) as response:
                return response.read()
        except (URLError, OSError) as error:
            raise PocoriaError(f"VOICEVOX {path} の呼び出しに失敗しました: {error}") from error

    def synthesize(self, cue):
        path, info, duration = self.measure(cue)
        if duration > cue["end"] - cue["start"] + 1e-6:
            raise SpeechTooLong(cue, duration)
        return path, info, duration

    def measure(self, cue):
        text = cue.get("speech_text")
        if text is None:
            text = cue["text"]
        speed = cue.get("speed")
        key_parts = ("voicevox-1", self.url, self.version, cue["speaker"], text)
        if speed is not None:
            key_parts += (float(speed),)
        key = cache_key(*key_parts)
        destination = self.cache / f"voice-{key}.wav"
        if not destination.is_file():
            log(f"VOICEVOX 実況音声 {cue['character']}")
            speaker = {"speaker": cue["speaker"]}
            query = self.request("/audio_query", {**speaker, "text": text})
            try:
                parameters = json.loads(query)
            except ValueError as error:
                raise PocoriaError("VOICEVOX の audio_query が JSON を返しませんでした") from error
            if not isinstance(parameters, dict):
                raise PocoriaError("VOICEVOX の audio_query が JSON オブジェクトを返しませんでした")
            if speed is not None:
                parameters["speedScale"] = speed
                query = json.dumps(parameters).encode("utf-8")
            wav = self.request("/synthesis", speaker, query)
            with NamedTemporaryFile(dir=self.cache, suffix=".wav", delete=False) as output:
                output.write(wav)
                temporary = Path(output.name)
            try:
                info = probe(temporary, audio_only=True)
                info.require_duration(temporary)
                if info.audio is None:
                    raise PocoriaError("VOICEVOX の応答に音声がありません")
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
        info = probe(destination, audio_only=True)
        duration = info.require_duration(destination)
        return destination, info, duration
