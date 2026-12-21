"""容量/验收语义识别。

背景：`TC-PBXTRK-022` 的「局间通过一号信令呼叫2W次，呼损应小于万分之四」被
`step_parser` 判定为 `call`，实际执行单次呼叫并 PASSED。本模块提供纯函数，
识别容量、并发、呼损、稳定性等**验收描述**，供解析层阻断（不得映射为单次动作）。

判定边界：
- 次数 >= `CAPACITY_MIN_CALLS`（1000）或带「万/千/W/K」单位 → 容量；
- 「连续/循环 N 次」且 N < 阈值 → 可执行循环，不算容量；
- 「呼损 / BHSA / BHCA / 次每秒 / 并发 N 路 / N 对 M / 压力 / 满载 / 稳定运行」
  → 容量或可靠性验收。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# 次数达到该阈值即视为容量验收；低于阈值的「连续 N 次」仍可单次/循环执行。
CAPACITY_MIN_CALLS = 1000
# 「N 对 M」达到该规模视为并发容量。
CAPACITY_MIN_PAIRS = 10

_UNIT_MULTIPLIER: dict[str, int] = {
    "万": 10_000,
    "w": 10_000,
    "千": 1_000,
    "k": 1_000,
}

# 「呼叫 2W 次 / 拨打20000次 / 外呼 1.2 万次」
_CALL_COUNT_RE = re.compile(
    r"(?:呼叫|拨号|拨打|发起|外呼|呼出|呼入|注册|注销)\s*"
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>万|千|[WwKk])?\s*次"
)
# 「100 对 100 对呼」
_PAIR_RE = re.compile(r"(?P<left>\d+)\s*对\s*(?P<right>\d+)\s*(?:对呼|并发|呼叫)?")
# 「呼损小于万分之四」
_LOSS_RE = re.compile(r"呼损")
# 「BHSA >= 36 万次」「100 次/秒」
_BHCA_RE = re.compile(r"BHSA|BHCA|次\s*/\s*秒|次每秒|CAPS", re.I)
# 「30 路并发」「并发 50 路」「同时 20 路」
_CONCURRENCY_RE = re.compile(
    r"(?:(?:并发|同时)\s*(?P<num1>\d+)\s*路|(?P<num2>\d+)\s*路\s*(?:并发|同时))"
)
# 压力/稳定性验收
_STRESS_RE = re.compile(r"压力测试|压测|吞吐|满载|稳定运行|长时间运行|24\s*小时")
# 可执行的小循环：「连续 5 次」「循环 3 次」「重复 2 次」
_LOOP_RE = re.compile(r"(?:连续|循环|重复)[^。；;\n]{0,20}?(?P<num>\d+)\s*次")


@dataclass(frozen=True)
class CapacityHit:
    """一条容量/验收语义命中。"""

    kind: str  # call_count / pairs / loss / bhca / concurrency / stress
    matched: str
    count: int | None = None


def _to_count(num: str, unit: str | None) -> int:
    value = float(num)
    if unit:
        value *= _UNIT_MULTIPLIER.get(unit.lower(), 1)
    return int(value)


def detect_capacity(text: str) -> list[CapacityHit]:
    """返回文本中所有容量/验收语义命中；空列表表示不是容量描述。"""
    if not text:
        return []
    hits: list[CapacityHit] = []

    for match in _CALL_COUNT_RE.finditer(text):
        count = _to_count(match.group("num"), match.group("unit"))
        # 小次数是循环，不是容量。
        if count >= CAPACITY_MIN_CALLS:
            hits.append(CapacityHit("call_count", match.group(0).strip(), count))

    for match in _PAIR_RE.finditer(text):
        left = int(match.group("left"))
        right = int(match.group("right"))
        if left >= CAPACITY_MIN_PAIRS or right >= CAPACITY_MIN_PAIRS:
            hits.append(CapacityHit("pairs", match.group(0).strip(), max(left, right)))

    for match in _CONCURRENCY_RE.finditer(text):
        count = int(match.group("num1") or match.group("num2"))
        if count > 1:
            hits.append(CapacityHit("concurrency", match.group(0).strip(), count))

    for kind, pattern in (
        ("loss", _LOSS_RE), ("bhca", _BHCA_RE), ("stress", _STRESS_RE),
    ):
        match = pattern.search(text)
        if match:
            hits.append(CapacityHit(kind, match.group(0)))

    return hits


def is_capacity_text(text: str) -> bool:
    """文本是否包含容量/验收语义（任意一类即为真）。"""
    return bool(detect_capacity(text))


def is_executable_loop(text: str) -> bool:
    """是否为可执行的小循环（如「连续 5 次呼叫」），而非容量验收。"""
    match = _LOOP_RE.search(text or "")
    if not match:
        return False
    return int(match.group("num")) < CAPACITY_MIN_CALLS


def capacity_skip_reason(text: str) -> str | None:
    """若文本是容量/验收描述，返回 SKIPPED 原因；否则 None。"""
    hits = detect_capacity(text)
    if not hits:
        return None
    detail = "、".join(sorted({hit.kind for hit in hits}))
    return (
        f"容量/验收描述（{detail}）不是单次可执行动作，已显式 SKIPPED；"
        "请改为 capacity 场景或移入 verify_points"
    )


def is_capacity_case(case: Any) -> bool:
    """用例是否属于容量/压力类，禁止按单次呼叫执行。

    - 已声明 `case-spec-v2` 的用例由模板 category 决定，不走本判断；
    - `flow-v1` 用例由图（IR）决定执行内容，不扫描渲染文本；P1 图中不允许
      `capacity/sipp` 动作（编译/校验已阻断），因此只按 `case_type` 判定：
      性能/可靠性用例没有容量场景时仍必须阻断，不能退化为单次呼叫；
    - `case_type` 为「性能测试/可靠性测试」直接视为容量类；
    - 否则扫描 test_steps / expected_result / verify_points。
    """
    steps = getattr(case, "steps", None)
    if isinstance(steps, dict) and steps.get("format") == "case-spec-v2":
        return False

    case_type = getattr(case, "case_type", None)
    case_type_value = getattr(case_type, "value", case_type)
    if isinstance(steps, dict) and steps.get("format") == "flow-v1":
        return case_type_value in {"性能测试", "可靠性测试"}

    if case_type_value in {"性能测试", "可靠性测试"}:
        return True

    test_steps = str(getattr(case, "test_steps", "") or "")
    if _all_steps_are_capacity(test_steps):
        return True

    # 混合用例（可执行步骤 + 容量句）交给解析层逐句 SKIPPED，保留可执行步骤。
    text = "\n".join(
        str(value or "")
        for value in (
            test_steps,
            getattr(case, "expected_result", ""),
            getattr(case, "verify_points", ""),
        )
    )
    return is_capacity_text(text) and not _has_executable_sentence(
        _split_sentences(test_steps)
    )


def _split_sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[。；;\n]", text) if part.strip()]


def _has_executable_sentence(sentences: list[str]) -> bool:
    """是否存在非容量、非说明性的句子（即应保留的可执行步骤）。"""
    for sentence in sentences:
        if is_capacity_text(sentence):
            continue
        if re.match(r"^(?:\d+[.、)]\s*)?(?:接续场景|终端代称)", sentence):
            continue
        return True
    return False


def _all_steps_are_capacity(text: str) -> bool:
    """test_steps 是否全部为容量/说明句（没有任何可执行动作）。"""
    sentences = _split_sentences(text)
    return bool(sentences) and not _has_executable_sentence(sentences)
