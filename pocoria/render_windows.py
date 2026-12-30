from bisect import bisect_right
from dataclasses import dataclass

DEFAULT_SEGMENT_BUDGET_MIB = 768


@dataclass(frozen=True)
class RenderWindow:
    start: int
    end: int

    def overlaps(self, item, timing):
        return item["start"] < timing.seconds(self.end) and item["end"] > timing.seconds(self.start)


def render_memory_budget(available_kib):
    if available_kib is None:
        return None
    return max(1, min(3 * 1024 * 1024, available_kib // 2))


class RenderWindows:
    def __init__(self, project, plan, timing, voices, budget_mib):
        self.timing = timing
        self.starts = []
        self.transitions = []
        end = 0
        for frames, overlap in zip(timing.clips, timing.transitions):
            start = end - overlap
            self.starts.append(start)
            if overlap:
                self.transitions.append((start, end))
            end = start + frames
        self.cuts = sorted(set(self.starts + [end for _, end in self.transitions] +
                               [round(image["start"] * timing.fps) for image in plan["images"]]))
        pixels = plan["output"]["width"] * plan["output"]["height"]
        self.costs = []
        frame_mib = pixels * 4 / (1024 ** 2)
        for start, frames in zip(self.starts, timing.clips):
            self.costs.append(({"start": timing.seconds(start), "end": timing.seconds(start + frames)},
                               12 + 6 * frame_mib))
        for image in plan["images"]:
            asset = project.asset(image["asset"], "image")
            source_mib = asset.info.width * asset.info.height * 4 / (1024 ** 2)
            self.costs.append((image, 4 + frame_mib * 2 + source_mib * (4 if asset.is_gif else 2)))
        self.costs.extend((caption, 0.5 + len(caption["text"].splitlines())) for caption in plan["captions"])
        self.costs.extend((item, 10) for item in plan["audio"] if item["volume"])
        self.costs.extend((cue, 8 * bool(cue["volume"]) + len(cue["text"].splitlines()) * bool(cue["subtitle"]))
                          for cue, _, _ in voices)
        # Conservative estimate for filter state, input buffers and encoder lookahead, in MiB.
        self.base_cost = 128 + 28 * frame_mib
        self.budget = budget_mib

    def cost(self, window):
        return self.base_cost + sum(cost for item, cost in self.costs if window.overlaps(item, self.timing))

    def boundary(self, start, desired, end):
        for left, right in self.transitions:
            if left < desired < right:
                return left if left > start else min(right, end)
        index = bisect_right(self.cuts, desired) - 1
        if index >= 0:
            cut = self.cuts[index]
            if cut > start and desired - cut <= self.timing.fps * 5:
                if not any(left < cut < right for left, right in self.transitions):
                    return cut
        return desired

    def select(self, max_seconds):
        full = RenderWindow(0, self.timing.frames)
        if self.cost(full) <= self.budget and (max_seconds is None or self.timing.duration <= max_seconds):
            return [full]
        limit = max(1, int((max_seconds or 60) * self.timing.fps))
        windows = []
        start = 0
        while start < full.end:
            stop = min(full.end, start + limit)
            lo, hi = start + 1, stop
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.cost(RenderWindow(start, mid)) <= self.budget:
                    lo = mid
                else:
                    hi = mid - 1
            # A dense frame still needs rendering. Extend over a short interval to
            # avoid generating thousands of one-frame jobs for overlapping layers.
            if lo == start + 1 and self.cost(RenderWindow(start, lo)) > self.budget:
                lo = min(stop, start + max(1, int(self.timing.fps * 5)))
            end = full.end if lo == full.end else self.boundary(start, lo, full.end)
            windows.append(RenderWindow(start, end))
            start = end
        return windows
