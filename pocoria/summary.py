from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter

from .media import log


@dataclass
class Stage:
    seconds: float = 0.0
    tokens: int = 0
    missing_usage: bool = False


@dataclass
class ExecutionSummary:
    stages: dict[str, Stage] = field(default_factory=dict)
    current: Stage | None = None

    def log(self, seconds):
        def usage(tokens, missing):
            if missing:
                return f"不明（取得分 {tokens:,} トークン）" if tokens else "不明"
            return f"{tokens:,} トークン"

        lines = ["実行結果"]
        for name, stage in self.stages.items():
            lines.append(f"  {name}  {stage.seconds:.3f} 秒 / {usage(stage.tokens, stage.missing_usage)}")
        total_tokens = sum(stage.tokens for stage in self.stages.values())
        missing = any(stage.missing_usage for stage in self.stages.values())
        lines.append(f"  全体  {seconds:.3f} 秒 / {usage(total_tokens, missing)}")
        log("\n".join(lines))


active_summary = ContextVar("active_summary", default=None)


@contextmanager
def measure(name):
    summary = active_summary.get()
    if summary is None:
        yield
        return
    parent = summary.current
    stage = summary.stages.setdefault(name, Stage())
    summary.current = stage
    start = perf_counter()
    try:
        yield
    finally:
        elapsed = perf_counter() - start
        stage.seconds += elapsed
        if parent is not None:
            parent.seconds -= elapsed
        summary.current = parent


def record_tokens(tokens):
    summary = active_summary.get()
    if summary is not None and summary.current is not None:
        if tokens is None:
            summary.current.missing_usage = True
        else:
            summary.current.tokens += tokens
