"""多个输入源听到同一段话时的重复判定(需求 27)。纯函数,不做 IO。

两个来源的转写文字不会一模一样:各自的麦克风有不同的识别错误,切段的位置也不同。
所以不比整句相等,而是看较短的一段有多大比例出现在另一段里(匹配字符数除以较短文本的长度)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

MIN_CHARS = 6  # 规范化后少于这么多字符的不合并:「好的」「嗯」这类短句在别处也会出现
MERGE_SLACK_S = 3.0  # 时间区间两侧各放宽这么多秒,容纳各设备的时钟和网络延迟
BETTER_FACTOR = 1.15  # 新的比已有的长出这么多,才算「明显更完整」
_NOISE = re.compile(r"[\W_]+")


@dataclass(frozen=True)
class MergeConfig:
    enabled: bool = True
    min_similarity: float = 0.6

    def __post_init__(self) -> None:
        if not 0.3 <= self.min_similarity <= 0.95:
            raise ValueError("sources.merge.min_similarity 应在 0.3 到 0.95 之间")


def normalize(text: str) -> str:
    """转小写,去掉所有标点和空白。"""
    return _NOISE.sub("", text.lower())


def coverage(a: str, b: str) -> float:
    """较短文本里有多大比例能在另一段里找到(0 到 1)。"""
    x, y = normalize(a), normalize(b)
    if not x or not y:
        return 0.0
    matched = sum(m.size for m in SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks())
    return matched / min(len(x), len(y))


def is_duplicate(a: str, b: str, min_similarity: float) -> bool:
    if min(len(normalize(a)), len(normalize(b))) < MIN_CHARS:
        return False
    return coverage(a, b) >= min_similarity
