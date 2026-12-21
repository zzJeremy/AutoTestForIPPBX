"""
Web 页面验证器
检查 HTTP 状态码、DOM 元素、Session（用于 TC-MGT-001）
"""

import re
from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult, context_actions

_WEB_ACTIONS = frozenset({
    "web", "web_sub", "launch", "navigate", "login", "logout", "click", "hover",
    "fill", "screenshot", "get_text", "get_attribute", "wait_for", "evaluate",
    "check_menu", "check_alarm_list", "upload_firmware", "factory_reset",
    "enable_mirror",
})

# 设计文档类的 verify_points 常含列表编号或需求性占位表述（如"与模拟场景一致"），
# 这些不是页面实际出现的文本，直接拿来做子串校验会误报；此集合中的表达式一旦
# 正则提取到即放弃，不作为页面关键字校验。
_GENERIC_KEYWORD_FRAGMENTS = (
    "与模拟场景一致",
    "模拟场景",
    "网管页面配置",
    "状态回读与下发一致",
    "保存应用成功",
    "内容完整",
    "不影响",
    "正常",
)

# “显示/包含所有已配置的…”类描述是验收口径，不是页面字面文本；PBX 实际页面
# 通常显示表格/列表内容，不会出现“所有已配代答群/当前所有脚本”这类量词断言。将其视为
# 非字面关键字，避免把页面已正常展示时的文案差异误判为失败。
_PROSE_QUANTIFIER_RE = re.compile(
    r"(?:全部|所有|当前所有)\s*"
    r"(?:已配(?:置)?(?:的)?\s*)?"
    r"[\w\u4e00-\u9fff]{0,8}"
    r"(?:信息|数据|脚本|配置|号码|计划|群|时钟|假期|记录|用户|路由|成员|列表|条目)"
)

_LIST_MARKER_RE = re.compile(
    r"^\s*(?:\d+\s*[.、．）)]?\s*|\(\d+\)\s*|（\d+）\s*|第\s*\d+\s*项)\s*"
)
_KEYWORD_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r'显示\s*[「""]?([^」""\n]+)[」""]?',
        r'包含\s*[「""]?([^」""\n]+)[」""]?',
        r'出现\s*[「""]?([^」""\n]+)[」""]?',
        r'标题.*?[「""]?([^」""\n]+)[」""]?',
    )
)



class WebVerifier(BaseVerifier):
    """Web 页面验证器"""

    name = "web"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        验证 Web 页面状态

        context 额外字段:
            - http_status: int - HTTP 响应状态码
            - page_title: str - 页面标题
            - page_text: str - 页面文本内容
            - dom_elements: list[dict] - DOM 元素检查结果
              [{"selector": "#login-form", "found": True}, ...]
            - session_valid: bool - Session 是否有效
            - screenshot_path: str - 截图路径
        """
        policy = policy or "strict"
        http_status = context.get("http_status")
        page_title = context.get("page_title", "")
        page_text = context.get("page_text", "")
        dom_elements = context.get("dom_elements", [])
        session_valid = context.get("session_valid")
        verify_points = context.get("verify_points", "")

        has_context = any((
            http_status is not None,
            bool(page_title),
            bool(page_text),
            bool(dom_elements),
            session_valid is not None,
        ))
        if not has_context:
            actions = context_actions(context)
            has_web_action = bool(
                actions & _WEB_ACTIONS or any(action.startswith("pbx_") for action in actions)
            )
            if not has_web_action:
                return self._skip(
                    "Web 验证跳过（无对应 Web 动作，未采集到 Web 上下文）",
                    reason="not_applicable",
                )
            if policy == "lenient":
                return self._skip("Web 验证跳过（未采集到 Web 上下文）")
            return self._fail("Web 验证失败: 未采集到 Web 上下文")

        expected_keywords = self._extract_keywords(verify_points) if verify_points else []
        missing_page_text = bool(expected_keywords and not page_text)
        errors = []

        # HTTP 状态码检查
        if http_status is not None and http_status >= 400:
            errors.append(f"HTTP 状态码异常: {http_status}")

        # DOM 元素检查
        for elem in dom_elements:
            if not elem.get("found", False):
                errors.append(f"DOM 元素未找到: {elem.get('selector', 'unknown')}")

        # Session 检查
        if session_valid is False:
            errors.append("Session 无效或已过期")

        # 从 verify_points 提取关键字检查
        if missing_page_text and policy == "strict":
            # 当 expected_keywords 为空时，不视为“页面文本缺失”，避免误判
            if not expected_keywords:
                pass  # 无关键字校验要求时，直接跳过
            else:
                errors.append("页面文本缺失，无法校验验证点要求的内容")
        normalized_text = self._normalize_for_match(page_text) if page_text else ""
        for kw in expected_keywords:
            if page_text and self._normalize_for_match(kw) not in normalized_text:
                errors.append(f"页面未包含期望内容: {kw}")

        details = {
            "http_status": http_status,
            "page_title": page_title,
            "dom_elements": dom_elements,
            "session_valid": session_valid,
        }

        if errors:
            return self._result("failed", f"Web 验证失败: {'; '.join(errors)}", details)
        if missing_page_text:
            return self._result(
                "skipped", "Web 验证跳过（未采集到页面文本，无法校验验证点）", details
            )
        return self._result("passed", "Web 页面验证通过", details)

    @staticmethod
    def _normalize_for_match(text: str) -> str:
        """用于页面文本比对的轻量归一化：折叠空白、统一常见中英标点。"""
        normalized = " ".join(str(text).split())
        return (
            normalized.replace("：", ":")
            .replace("，", ",")
            .replace("（", "(")
            .replace("）", ")")
            .replace("“", '"')
            .replace("”", '"')
            .replace("‘", "'")
            .replace("’", "'")
        )

    @staticmethod
    def _strip_list_marker(line: str) -> str:
        """剥离 verify_points 行首的列表编号（如 '1. '、'2、'、'（3）'）。"""
        return _LIST_MARKER_RE.sub("", line)

    @classmethod
    def _is_generic_keyword(cls, keyword: str) -> bool:
        """判断关键字是否属于需求性占位表述，不应作为页面文本校验依据。"""
        lower = keyword.lower()
        if any(fragment in lower for fragment in _GENERIC_KEYWORD_FRAGMENTS):
            return True
        # 量词+“已配(置)”是列表展示验收描述，非页面字面文案。
        return bool(_PROSE_QUANTIFIER_RE.search(keyword))

    def _extract_keywords(self, verify_points: str) -> list[str]:
        """从验证点描述中提取关键字。

        - 按行拆分，剥离列表编号前缀与首尾标点；
        - 剥离需求性占位表述（如"与模拟场景一致"），避免把设计文档描述误当
          为页面实际文本做子串校验；
        - 去重并保持原始顺序。
        """
        keywords: list[str] = []
        seen: set[str] = set()
        if not verify_points:
            return keywords

        # 先按行拆分，再在各行内按常见模式提取；只信任显式模式，
        # 不把整行 prose 当字面关键字（PBX verify_points 多为验收描述）。
        candidate_texts: list[str] = []
        for line in str(verify_points).splitlines():
            line = self._strip_list_marker(line)
            if not line.strip():
                continue
            for pattern in _KEYWORD_PATTERNS:
                candidate_texts.extend(pattern.findall(line))

        for raw in candidate_texts:
            kw = raw.strip().strip("\"“”'").strip("。，；、（）()[]{}：: \t")
            if not kw or kw in seen:
                continue
            seen.add(kw)
            if self._is_generic_keyword(kw):
                continue
            keywords.append(kw)

        return keywords
