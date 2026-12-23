"""目标设施名与 OCR 文字的归一化匹配。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .ocr import OcrLine

_PUNCT = re.compile(r"[\s\-—_/、,，。.:：;；()（）\[\]【】<>《》\"'“”‘’]+")
_PAREN = re.compile(r"[（(][^）)]*[）)]")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = _PUNCT.sub("", text)
    return text.lower()


def core_name(name: str) -> str:
    """去掉「（上）」「（下）」这类括注，得到匹配核心。"""
    return normalize(_PAREN.sub("", name or ""))


@dataclass
class Candidate:
    line: OcrLine
    score: float
    exact: bool

    def to_dict(self) -> dict:
        return {
            "index": self.line.index,
            "text": self.line.text,
            "score": round(self.score, 3),
            "exact": self.exact,
            "cx": round(self.line.cx, 4),
            "cy": round(self.line.cy, 4),
            "merged_from": list(self.line.merged_from),
        }


def score_line(target_core: str, line: OcrLine) -> tuple[float, bool]:
    text = normalize(line.text)
    if not target_core or not text:
        return 0.0, False
    if text == target_core:
        return 1.0, True
    if len(text) >= 2 and (text in target_core or target_core in text):
        return 0.85, False
    # 字面重合度作为弱候选，只用于提示，不自动落点。
    common = len(set(text) & set(target_core))
    union = len(set(text) | set(target_core))
    return (0.5 * common / union if union else 0.0), False


def candidates(target: str, lines: list[OcrLine]) -> list[Candidate]:
    core = core_name(target)
    found = []
    for line in lines:
        score, exact = score_line(core, line)
        if score >= 0.5:
            found.append(Candidate(line=line, score=score, exact=exact))
    # 同分时优先原始行（非合并行），再按从上到下排序。
    found.sort(key=lambda c: (-c.score, bool(c.line.merged_from), c.line.cy))
    return found


def pick_duplicate(cands: list[Candidate], name: str, prefer_y: float | None) -> Candidate | None:
    """同名候选（如两个「成品暂存区」）按括注或模型坐标消歧。"""
    best = [c for c in cands if c.score == max(x.score for x in cands)]
    if not best:
        return None
    if prefer_y is not None:
        return min(best, key=lambda c: abs(c.line.cy - prefer_y))
    if any(key in name for key in ("上", "北")):
        return min(best, key=lambda c: c.line.cy)
    if any(key in name for key in ("下", "南")):
        return max(best, key=lambda c: c.line.cy)
    return best[0]


def find_text_lines(lines: list[OcrLine], text: str,
                    prefer_xy: tuple[float, float] | None = None) -> list[OcrLine]:
    """把模型给出的 OCR 文字（可能含 ``/``、``、``）拆开逐段查找。"""
    parts = [p for p in re.split(r"[/、,，;；]+", text or "") if normalize(p)]
    found: list[OcrLine] = []
    for part in parts:
        key = normalize(part)
        hits = [line for line in lines
                if normalize(line.text) == key
                or (len(key) >= 2 and key in normalize(line.text))
                or (len(normalize(line.text)) >= 2 and normalize(line.text) in key)]
        if not hits:
            continue
        if prefer_xy:
            hits.sort(key=lambda l: (l.cx - prefer_xy[0]) ** 2 + (l.cy - prefer_xy[1]) ** 2)
        found.append(hits[0])
    return found
