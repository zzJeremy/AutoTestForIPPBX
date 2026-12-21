"""
StepParser — 将模板的编号文本 test_steps 解析为可执行的步骤列表

支持格式：
- "1.主叫摘机;2.拨号xxx;3.被叫应答;"
- "1、主叫摘机\n2、拨号xxx\n3、被叫应答"
- "1) 主叫摘机; 2) 拨号xxx;"
- "主叫摘机;拨号xxx;被叫应答;"（未编号时按顺序补编号）
"""
import re
import shlex
from dataclasses import dataclass

from app.engine.actions import WEB_SUB_ACTION_MAP, WEB_SUB_DEFAULT_ACTION

# 预编译：re.search(字符串) 每次都要查模块级缓存并散列字符串，
# 解析一条步骤会遍历全部动作/号码/DTMF 模式，热路径开销显著。
# 这里只在导入时编译一次，_detect_action/_extract_number 等直接复用 Pattern。


@dataclass
class StepDef:
    """解析后的步骤定义"""
    index: int
    action: str  # 动作类型：register/call/hangup/answer/dtmf/forward/...
    description: str  # 原始描述
    params: dict  # 解析出的参数

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "action": self.action,
            "description": self.description,
            "params": self.params,
        }


# 动作关键词映射（顺序很重要，更具体的模式要放前面）
ACTION_PATTERNS = [
    # Web 子动作（必须置于最前，识别 "web:子动作(参数=值)" 或 "web:子动作" 语法）
    # 因其模式明确（带 web: 前缀），先匹配可避免与后续 "登录/等待/查询" 等中文关键词冲突
    (r'web\s*[:：]\s*[\u4e00-\u9fa5\w]+', 'web_sub'),
    # 自然语言 "Web网管打开XXX页面" / "打开XXX页面" → web_sub
    # 必须在通用 'web' 模式之前，否则 "Web网管" 会被映射到 WebPage.navigate 而失败
    (r'(?:Web\s*网管\s*打开|打开\s*[\u4e00-\u9fa5]+\s*页面)', 'web_sub'),
    # "Web登录XXX" → web_sub（必须在 'ssh' 之前，因 'ssh' 模式含 '登录'）
    (r'Web\s*登录', 'web_sub'),
    # "Web配置XXX" / "Web创建XXX" 等中文动词 → web_sub
    # 必须在通用 'web' 模式之前，否则会被映射到 WebPage.navigate 而失败
    (r'Web\s*[\u4e00-\u9fa5]+', 'web_sub'),
    # 高层场景检查点：缺少可执行的主被叫号码，不能误判为真实呼叫
    (r'(?:来电转秘书|A空闲时C呼叫A|免打扰期间多方来电|缺席期间C呼叫A)', 'verify'),
    # “不拨号”是等待释放，不是呼叫；“发起呼叫”在跟踪用例中仅表示触发窗口
    (r'不拨号[^。；\n]*(?:等待|定时器)', 'wait'),
    (r'^发起(?:中继)?呼叫$', 'wait'),
    # 自然语言功能码必须在通用“拨”之前匹配
    (r'(?:拨|发送)\s*(?:撤销(?:所有(?:补充)?(?:业务|服务)?)?码|查询本机号码码?)', 'feature_code'),
    # DTMF（必须在"拨号"之前匹配，因为"*57*"等包含"拨"字）
    # 尾部 [*#]\d+...[*#] 分支：#40#/#22*0000# 等独立特征码令牌（无"拨/发送"前缀），
    # P1 解析显式化：此前落入 unknown 被静默丢弃（存量语料 9 处）。
    (r'(?:DTMF|拨\s*\*[\d*#]|发送\s*DTMF|\*57\*|#57#|[*#]\d+(?:[*#]\d+)*[*#])', 'dtmf'),
    # 单一代称箭头（P1--->P2 / I1→S2）是明确呼叫；枚举式“P1、P2--->...”不匹配。
    (r'(?<![A-Za-z0-9、,，/及和与])[PIS]\d+\s*(?:-+>|→)\s*[PIS]\d+(?![A-Za-z0-9、,，/及和与])', 'call'),
    # 拨号（必须在 expect_* 之前匹配，"拨号空号"应识别为拨号而非期望4xx）；
    # “拨号音/拨号过程中”是观察对象，不是呼叫动作。
    (r'(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)', 'call'),
    # 异常分支动作（必须在"验证/检查"之前匹配）
    (r'(?:超时|不应答|timeout|no\s*answer|振铃超时)', 'expect_timeout'),
    (r'(?:404|not\s*found|4xx|空号)', 'expect_4xx'),
    (r'(?:486|忙|busy|遇忙|busy\s*here)', 'expect_busy'),
    (r'(?:取消|cancel)', 'cancel'),
    # 期望收到特定状态码
    (r'(?:期望收到|验证收到)\s*(\d{3})', 'expect_status'),
    # 注册相关
    (r'(?:注册|登记|login|register)', 'register'),
    # 应答（必须在"摘机"之前匹配，因为"摘机应答"表示应答动作）
    (r'(?:应答|接听|answer|200\s*OK)', 'answer'),
    # 摘机
    (r'(?:摘机|off-?hook|拿起话机)', 'off_hook'),
    # 挂机（"结束后释放/呼叫释放"等释放语义，P1 收敛：此前 unknown 被丢弃）
    (r'(?:挂机|on-?hook|挂断|hung\s?up|结束(?:后)?释放|呼叫释放|通话结束)', 'hangup'),
    # 通话/等待（双方通话N秒 → wait）
    (r'(?:通话|双方通话)', 'wait'),
    # 转接（通话中转接，必须在前转之前匹配，否则 "转接" 会被识别为前转）
    (r'(?:转接|transfer|盲转|咨询转)', 'transfer'),
    # 前转
    (r'(?:前转|forward|转移)', 'forward'),
    # 取消前转
    (r'(?:取消前转|撤销前转|cancel\s*forward)', 'cancel_forward'),
    # 登记前转
    (r'(?:登记前转|无条件前转)', 'register_forward'),
    # 等待
    (r'(?:等待|wait|sleep)', 'wait'),
    # SSH（必须在"检查/查询"之前匹配）
    (r'(?:SSH|ssh|登录|执行命令)', 'ssh'),
    # Web
    (r'(?:Web|网管|浏览器|打开页面)', 'web'),
    # 检查/查询 → verify 语义标记；文本步骤由 StepResolver 显式 SKIPPED，
    # 只有 structured-v1 的调用方显式选择 verify 才进入 builtin。
    (r'(?:检查|查询|校验|验证|观察|确认|核对|check|verify|query)', 'verify'),
    # 告警
    (r'(?:告警|alarm|LOS|RAI|AIS)', 'alarm'),
    # 恢复
    (r'(?:恢复|插入|recovery|restore)', 'restore'),
    # 拔线
    (r'(?:拔[线除]|断开|拔出)', 'disconnect'),
]

# 号码提取模式
NUMBER_PATTERNS = [
    # 支持 "拨号633001"、"呼叫B(634999)"、"呼叫634999" 等格式
    r'(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)\s*[A-Za-z]?\s*[（(]?(\d{3,})[）)]?',
    r'(?:号码|分机|extension)\s*(\d{3,})',
    r'(?:主叫|caller)[（(]?(\d{3,})[）)]?',
    r'(?:被叫|callee)[（(]?(\d{3,})[）)]?',
    r'[（(](\d{3,})[）)]',  # 括号内的号码
]

# DTMF 提取模式
DTMF_PATTERNS = [
    # “发送DTMF 1234”“按*123#”等真实发送动作；不能把协议说明里的其他号码当 DTMF。
    r'(?:发送|拨(?!号)|按|输入|播放)\s*(?:DTMF\s*)?[:：]?\s*([0-9*#]+)',
    r'DTMF\s*(?:码|数字|序列)?\s*[:：]\s*([0-9*#]+)',
    r'DTMF\s*[（(]\s*([0-9*#]+)\s*[）)]',
    r'拨\s*(\*[\d*#]+#?)',
    r'发送\s*(\*[\d*#]+#?)',
    r'(\*57\*\d+)',
    r'(#57#)',
    # 独立特征码令牌（#40#撤销、#22*0000# 撤销 等），置于末尾仅兜底
    r'([*#]\d+(?:[*#]\d+)*[*#])',
]

_COMPILED_ACTION_PATTERNS = tuple(
    (re.compile(pattern, re.IGNORECASE), action) for pattern, action in ACTION_PATTERNS
)
_COMPILED_NUMBER_PATTERNS = tuple(re.compile(pattern) for pattern in NUMBER_PATTERNS)
_COMPILED_DTMF_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in DTMF_PATTERNS)


def extract_dtmf_digits(description: str) -> str | None:
    """从步骤描述提取可发送的 DTMF payload；纯协议说明返回 None。"""
    for pattern in _COMPILED_DTMF_PATTERNS:
        match = pattern.search(description or "")
        if match:
            return match.group(1)
    return None


# Web 子动作中文名 → PBXWebPlugin action 名映射（单一事实源 app.engine.actions）。
# 用于将 "web:登录(...)" 等中文子动作语法映射为 PBXWebPlugin 的 pbx_xxx action；
# 保留本模块公开名 WEB_SUB_ACTION_MAP（step_flow/step_preview 也引用同一对象）。



def map_web_sub_action(sub_action: str) -> str:
    """
    将中文子动作名映射为 PBXWebPlugin 的 action 名。

    未命中映射时返回 "pbx_call_page_method"，由 PBXWebPlugin 通过
    page/method 通用通道执行（适用于任意页面对象方法调用）。

    Args:
        sub_action: 中文子动作名，如 "登录"、"添加号码"

    Returns:
        PBXWebPlugin action 名，如 "pbx_login"、"pbx_add_number"
    """
    return WEB_SUB_ACTION_MAP.get(sub_action, WEB_SUB_DEFAULT_ACTION)


def _split_step_lines(text: str) -> list[str]:
    """按换行/分号拆分步骤，但不拆开括号或引号内的分隔符。"""
    lines = []
    buffer = []
    stack = []
    quote = None
    quote_pairs = {'"': '"', "'": "'", '“': '”', '‘': '’'}
    bracket_pairs = {')': '(', '）': '（', ']': '[', '】': '【', '}': '{'}
    escaped = False

    for char in text:
        if quote is not None:
            buffer.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = None
            continue

        if char in quote_pairs:
            quote = quote_pairs[char]
            buffer.append(char)
            continue
        if char in '([{（【':
            stack.append(char)
        elif char in bracket_pairs and stack and stack[-1] == bracket_pairs[char]:
            stack.pop()

        if char in '\n;；' and not stack:
            line = ''.join(buffer).strip()
            if line:
                lines.append(line)
            buffer = []
        else:
            buffer.append(char)

    line = ''.join(buffer).strip()
    if line:
        lines.append(line)
    return lines


def parse_test_steps(text: str) -> list[StepDef]:
    """
    解析编号或未编号文本格式的测试步骤

    Args:
        text: 编号文本，如 "1.主叫摘机;2.拨号633001;3.被叫应答;"

    Returns:
        StepDef 列表
    """
    if not text or not text.strip():
        return []

    steps = []
    next_index = 1
    role_numbers: dict[str, str] = {}

    for line in _split_step_lines(text.strip()):
        # 显式编号保持不变；未编号分句按当前位置补连续编号
        index_match = _STEP_NUMBER_RE.match(line)
        if index_match:
            index = int(index_match.group(1))
            description = index_match.group(2).strip()
            next_index = max(next_index, index + 1)
        else:
            index = next_index
            description = line
            next_index += 1

        if not description:
            continue

        action = _detect_action(description)
        _collect_role_numbers(description, role_numbers)
        params = _extract_params(description, action)
        if action == 'call':
            # 复用前序步骤建立的角色号码表，解析“C再次呼叫A”等省略号码的步骤。
            _extract_call_numbers(description, params, role_numbers)
        steps.append(StepDef(
            index=index,
            action=action,
            description=description,
            params=params,
        ))

    return steps


def _detect_action(description: str) -> str:
    """检测动作类型"""
    desc_lower = description.lower()
    for pattern, action in _COMPILED_ACTION_PATTERNS:
        if pattern.search(desc_lower):
            return action
    return 'unknown'


_OBSERVATION_QUESTION_RE = re.compile(
    r'观察|确认|核对|验证|检查|查询|查看|判断|记录|显示|是否|能否|会不会|[？?]'
)


def is_observational_question(description: str) -> bool:
    """自然语言观察/验收问句；执行期不能当作真实插件动作或无条件 verify。"""
    return bool(_OBSERVATION_QUESTION_RE.search(description or ""))


_TIMEOUT_RE = r'(\d+)\s*(?:秒|s|second)'
_PAREN_RE = r'[（(]([^）)]+)[）)]'
_CALL_ACTION_RE = r'(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)'
_ROLE_NUMBER_RE = re.compile(r'([A-Za-z]\d*)\s*[（(](\d{3,})[）)]')
_ROLE_WITH_NUMBER_RE = re.compile(
    r'(?:^|[^A-Za-z0-9])([A-Za-z]\d*)\s*用\s*(\d{3,})'
    r'(?=\s*(?:呼叫|拨打|dial|call|invite))',
    re.IGNORECASE,
)
_CALLER_ROLE_RE = re.compile(
    r'(?:^|[^A-Za-z0-9])([A-Za-z]\d*)\s*(?:再次\s*)?'
    r'(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)',
    re.IGNORECASE,
)
_LABELED_CALLER_RE = re.compile(
    r'(?:主叫|caller)\s*(?:号码\s*)?[A-Za-z]?\s*[（(](\d{3,})[）)]?', re.IGNORECASE
)
_LABELED_CALLEE_RE = re.compile(
    r'(?:被叫|callee)\s*(?:号码\s*)?[A-Za-z]?\s*[（(](\d{3,})[）)]?', re.IGNORECASE
)
_CALL_TARGET_NUMBER_RE = re.compile(
    r'(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)\s*(?:向\s*)?'
    r'[A-Za-z]?\s*[（(]?(\d{3,})[）)]?',
    re.IGNORECASE,
)
_TO_ROLE_NUMBER_RE = re.compile(r'向\s*([A-Za-z]\d*)\s*[（(](\d{3,})[）)]')
_CALL_TARGET_ROLE_RE = re.compile(
    r'(?:拨打|呼叫|拨号(?!音)|拨(?!号)|dial|call|invite)\s*(?:向\s*)?([A-Za-z]\d*)',
    re.IGNORECASE,
)
_INBOUND_CALL_RE = re.compile(r'入局呼叫|incoming\s+call', re.IGNORECASE)
_TARGET_AFTER_TO_RE = r'[至到]\s*[A-Za-z]?\s*[（(]?(\d{3,})[）)]?'
_WEB_OPEN_PAGE_RE = r'(?:Web\s*网管\s*打开|打开\s*[\u4e00-\u9fa5]+\s*页面)'

# 括号中的纯数字参数按动作归到不同字段
_PAREN_NUMBER_AS_UA = ('answer', 'hangup', 'dtmf', 'hold', 'unhold', 'transfer')

# 其余静态模式统一预编译（与 ACTION/NUMBER/DTMF 一样，避免热路径反复 re.search 字符串）。
_STEP_NUMBER_RE = re.compile(r'^(\d+)[.、)]\s*(.+)')
_PAREN_NUMBER_RE = re.compile(r'[（(](\d{3,})[）)]')
_PAREN_KV_SPLIT_RE = re.compile(r'[,，]\s*')
_KV_RE = re.compile(r'(\w+)\s*=\s*(.*)')
_DTMF_TAIL_RE = re.compile(r"DTMF\s*$", re.IGNORECASE)
_FEATURE_CANCEL_RE = re.compile(r'撤销(?:所有(?:补充)?(?:业务|服务)?)?码')
_FEATURE_QUERY_RE = re.compile(r'查询本机号码码?')
_FORWARD_CODE_RE = re.compile(r'\*\d+\*(\d{3,})')
_STATUS_CODE_RE = re.compile(r'(\d{3})')
_CALL_ACTION_SEARCH_RE = re.compile(_CALL_ACTION_RE, re.IGNORECASE)
_PAREN_CONTENT_RE = re.compile(_PAREN_RE)
_TIMEOUT_SEARCH_RE = re.compile(_TIMEOUT_RE, re.IGNORECASE)
_TARGET_AFTER_TO_SEARCH_RE = re.compile(_TARGET_AFTER_TO_RE)
_WEB_SUB_RE = re.compile(r'web\s*[:：]\s*([\u4e00-\u9fa5\w]+)')
_WEB_LOGIN_RE = re.compile(r'Web\s*登录')
_WEB_ANY_RE = re.compile(r'Web\s*[\u4e00-\u9fa5]+')
_WEB_PAGE_NAME_RE = re.compile(r'打开\s*([\u4e00-\u9fa5]+?)\s*页面')
_URL_RE = re.compile(r'(https?://\S+)')
_WEB_OPEN_SEARCH_RE = re.compile(_WEB_OPEN_PAGE_RE)
_SSH_EXPLICIT_RES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r'(?:SSH|ssh)\s*(?:执行命令)?\s*[:：]\s*(.+)',
        r'执行命令\s*[:：]\s*(.+)',
    )
)
_SSH_GENERIC_RE = re.compile(r'(?:SSH|ssh)\s+(?:执行命令\s+)?(.+)', re.IGNORECASE)
_SSH_PREFIX_STRIP_RE = re.compile(r'^执行命令\s*[:：]?\s*')


def _collect_role_numbers(description: str, role_numbers: dict) -> None:
    """把当前步骤中出现的角色号码更新到跨步骤角色表。"""
    for match in _ROLE_NUMBER_RE.finditer(description):
        role_numbers[match.group(1).upper()] = match.group(2)
    for match in _ROLE_WITH_NUMBER_RE.finditer(description):
        role_numbers[match.group(1).upper()] = match.group(2)


def _extract_call_numbers(description: str, params: dict, role_numbers: dict | None = None) -> None:
    """按标签、A/B 角色及呼叫动作后的号码解析主被叫，避免仅凭括号位置误判。"""
    numbers = dict(role_numbers or {})
    _collect_role_numbers(description, numbers)
    caller_match = _LABELED_CALLER_RE.search(description)
    callee_match = _LABELED_CALLEE_RE.search(description)
    call_action = _CALL_ACTION_SEARCH_RE.search(description)
    target_number_match = _CALL_TARGET_NUMBER_RE.search(description)
    target_role_match = _CALL_TARGET_ROLE_RE.search(description)
    to_role_match = _TO_ROLE_NUMBER_RE.search(description)
    caller_number_role_match = _ROLE_WITH_NUMBER_RE.search(description)
    caller_role_match = _CALLER_ROLE_RE.search(description)
    first_paren = _PAREN_NUMBER_RE.search(description)

    caller = caller_match.group(1) if caller_match else None
    callee = callee_match.group(1) if callee_match else None
    if not callee and target_number_match:
        callee = target_number_match.group(1)
    if not callee and to_role_match:
        callee = to_role_match.group(2)
    if not callee and numbers.get('A') and numbers.get('B'):
        if numbers['A'] != numbers['B']:
            callee = numbers['B']
    target_role = target_role_match.group(1).upper() if target_role_match else None
    if not callee and target_role in numbers:
        callee = numbers[target_role]

    if caller is None and caller_number_role_match:
        caller = caller_number_role_match.group(2)
    # A/B 约定仅在 A 不是已确定的被叫时使用；第三方 C 呼叫 A 仍取动作前的 C。
    if caller is None and callee and numbers.get('A') != callee:
        caller = numbers.get('A')
    if caller is None and caller_role_match:
        caller = numbers.get(caller_role_match.group(1).upper())
    if caller is None and call_action and first_paren:
        if first_paren.start() < call_action.start() and first_paren.group(1) != callee:
            caller = first_paren.group(1)
    if caller is None and not callee and numbers.get('A'):
        caller = numbers['A']
    if caller is None and not call_action and first_paren:
        callee = first_paren.group(1)
    if caller is None and _INBOUND_CALL_RE.search(description):
        # 入局呼叫的主叫是外部对端，不能回退成用例内部 caller_number。
        caller = ''

    if caller is not None:
        params.setdefault('from_ua', caller)
    if callee:
        params.setdefault('callee', callee)
        params.pop('callee_role', None)
    elif target_role and target_role != 'B':
        # 例如“C(489999)呼叫A”：A 的号码由 StepResolver 结合用例主叫号码补齐。
        params.setdefault('callee_role', target_role)


def _extract_paren_kv(description: str, action: str, params: dict) -> None:
    """括号内的 key=value 参数；纯数字按动作作为 ua_id / from_ua / callee / number"""
    if action == 'call':
        _extract_call_numbers(description, params)
    param_match = _PAREN_CONTENT_RE.search(description)
    if not param_match:
        return
    dtmf_payload_paren = action == "dtmf" and _DTMF_TAIL_RE.search(
        description[:param_match.start()]
    )
    for part in _PAREN_KV_SPLIT_RE.split(param_match.group(1)):
        kv_match = _KV_RE.match(part.strip())
        if kv_match:
            params[kv_match.group(1)] = kv_match.group(2).strip()
        elif part.strip().isdigit():
            if dtmf_payload_paren:
                params['dtmf'] = part.strip()
            elif action == 'call':
                # 角色/标签/动作后号码已处理时，不再用首个括号覆盖正确结果。
                if part.strip() not in (params.get('from_ua'), params.get('callee')):
                    params.setdefault('callee', part.strip())
            elif action in _PAREN_NUMBER_AS_UA:
                params['ua_id'] = part.strip()
            else:
                params['number'] = part.strip()


def _extract_number(description: str, action: str, params: dict) -> None:
    """括号里没给号码时，按 NUMBER_PATTERNS 提取号码"""
    if 'callee' in params or 'callee_role' in params or 'ua_id' in params or 'number' in params:
        return
    if 'dtmf' in params or 'digits' in params:
        return
    patterns = _COMPILED_NUMBER_PATTERNS
    if action == 'call' and 'from_ua' in params:
        # 主叫括号号码已作为 from_ua，不能再被括号兜底模式误当作 callee
        patterns = _COMPILED_NUMBER_PATTERNS[:-1]
    for pattern in patterns:
        match = pattern.search(description)
        if not match:
            continue
        number = match.group(1)
        if action == 'call':
            # "A(634997)呼叫B(634999)"：NUMBER_PATTERNS 优先匹配"呼叫"之后的号码（即被叫）
            params['callee'] = number
        elif action == 'transfer':
            params.setdefault('target', number)
        elif '主叫' in description:
            params['caller'] = number
        elif '被叫' in description:
            params['callee'] = number
        else:
            params['number'] = number
        return


def _extract_dtmf(description: str, action: str, params: dict) -> None:
    if params.get("digits") or params.get("dtmf"):
        return
    digits = extract_dtmf_digits(description)
    if digits:
        params['dtmf'] = digits


def _extract_feature_code(description: str, action: str, params: dict) -> None:
    """把自然语言功能码映射为 sip_dtmf.FEATURE_CODES 的名称。"""
    if _FEATURE_CANCEL_RE.search(description):
        params['feature_code'] = 'cancel_all_supplementary'
    elif _FEATURE_QUERY_RE.search(description):
        params['feature_code'] = 'number_query'


def _extract_transfer_target(description: str, action: str, params: dict) -> None:
    """如 "A转接B至C(634998)" → target=634998"""
    if 'target' in params:
        return
    m = _TARGET_AFTER_TO_SEARCH_RE.search(description)
    if m:
        params['target'] = m.group(1)


def _extract_forward_target(description: str, action: str, params: dict) -> None:
    """优先从 DTMF 码提取（*57*634998# → 634998），其次"至/到"后的号码"""
    if 'target' in params:
        return
    m = _FORWARD_CODE_RE.search(description) or _TARGET_AFTER_TO_SEARCH_RE.search(description)
    if m:
        params['target'] = m.group(1)


def _extract_timeout(description: str, action: str, params: dict) -> None:
    m = _TIMEOUT_SEARCH_RE.search(description)
    if m:
        params['timeout'] = int(m.group(1))


def _extract_wait_duration(description: str, action: str, params: dict) -> None:
    m = _TIMEOUT_SEARCH_RE.search(description)
    if m:
        params['duration'] = int(m.group(1))


def _extract_expected_status(description: str, action: str, params: dict) -> None:
    m = _STATUS_CODE_RE.search(description)
    if m:
        params['expected_status'] = m.group(1)


def _defaults_expect_timeout(description: str, action: str, params: dict) -> None:
    m = _TIMEOUT_SEARCH_RE.search(description)
    if m:
        params['timeout'] = int(m.group(1))
    else:
        params.setdefault('timeout', 30)
    params['expected_end_reason'] = 'TIMEOUT'


def _defaults_expect_4xx(description: str, action: str, params: dict) -> None:
    params['expected_status'] = '404'
    params['expected_end_reason'] = 'NOT_FOUND'


def _defaults_expect_busy(description: str, action: str, params: dict) -> None:
    params['expected_status'] = '486'
    params['expected_end_reason'] = 'BUSY'


_SSH_READ_ONLY_COMMANDS = frozenset({
    "show", "display", "help", "ls", "cat", "head", "tail", "wc", "stat",
    "find", "grep", "egrep", "fgrep", "ps", "uptime", "free", "df", "du",
    "uname", "hostname", "id", "whoami", "who", "w", "last", "date", "echo",
    "printf", "true", "ping", "ping6", "traceroute", "tracepath", "netstat",
    "ss", "ip", "ifconfig", "arp", "route", "ntpq", "systemctl", "service",
    "journalctl", "asterisk", "lsblk", "lspci", "dmidecode",
})
_SSH_WRITE_INTENT_RE = re.compile(
    r"删除|清空|清除|修改|配置|设置|终止|重启|复位|恢复出厂|保存|应用|更新|升级|"
    r"写入|新增|添加|移除|变更|调整|校时|kill|drop\s+table|truncate",
    re.IGNORECASE,
)
_SSH_SEMANTIC_COMMANDS = (
    (re.compile(r"E1告警|告警状态|查询告警", re.IGNORECASE), "show alarms"),
    (re.compile(r"系统状态|运行状态", re.IGNORECASE), "show system status"),
    (re.compile(r"进程状态", re.IGNORECASE), "ps -ef"),
    (re.compile(r"端口状态", re.IGNORECASE), "ss -lntp"),
    (re.compile(r"版本信息|软件版本", re.IGNORECASE), "show version"),
    (re.compile(r"NTP.*(?:状态|同步)|(?:状态|同步).*NTP", re.IGNORECASE), "ntpq -p"),
    (re.compile(r"接口状态|链路状态", re.IGNORECASE), "show interface status"),
    (re.compile(r"内存", re.IGNORECASE), "free -m"),
    (re.compile(r"磁盘|存储空间", re.IGNORECASE), "df -h"),
)
_SSH_HOST_RE = r"(?:\d{1,3}\.){3}\d{1,3}|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"


def is_safe_read_only_ssh_command(command: object) -> bool:
    """自然语言派生命令只允许白名单只读程序，拒绝 shell 组合与写操作参数。"""
    if not isinstance(command, str) or not command.strip() or len(command) > 1024:
        return False
    if any(char in command for char in ("\n", "\r", "`", "$", "!")):
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    if not tokens or any(token and set(token) <= set(";&|<>") for token in tokens):
        return False

    executable = tokens[0]
    args = tokens[1:]
    if executable not in _SSH_READ_ONLY_COMMANDS:
        return False
    if executable == "find" and any(
        arg in {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
        or arg.startswith(("-fprint", "-fls"))
        for arg in args
    ):
        return False
    if executable == "ping" and any(arg in {"-f", "--flood"} for arg in args):
        return False
    if executable == "ip":
        if not args or args[0] not in {"addr", "address", "link", "route", "rule", "neigh", "neighbor"}:
            return False
        if any(arg in {"add", "del", "delete", "set", "change", "replace", "flush"} for arg in args):
            return False
    if executable == "ifconfig" and any(arg not in {"-a", "-s", "--all", "--short"} for arg in args):
        return False
    if executable == "route" and any(arg not in {"-n", "-v", "--verbose", "-A", "inet", "-4", "-6", "show"} for arg in args):
        return False
    if executable == "arp" and any(arg not in {"-n", "-a", "-v", "--verbose", "--all", "--numeric"} for arg in args):
        return False
    if executable == "hostname" and any(arg not in {"-f", "-i", "-d", "-s", "-A", "-I"} for arg in args):
        return False
    if executable == "date" and any(arg in {"-s", "--set", "-u", "--utc", "--universal"} for arg in args):
        return False
    if executable == "systemctl" and (not args or args[0] not in {
        "status", "is-active", "is-enabled", "show", "list-units", "list-unit-files",
    }):
        return False
    if executable == "service" and (not args or args[0] not in {"status", "--status-all"}):
        return False
    if executable == "asterisk":
        if len(args) != 2 or args[0] != "-rx":
            return False
        inner = args[1].strip().lower()
        if any(char in inner for char in ";&|<>"):
            return False
        if not inner.startswith(("sip show", "sofia status", "show ", "core show", "help")):
            return False
    return True


def infer_read_only_ssh_command(description: str) -> str | None:
    """把明确的只读查询意图映射为固定命令；不猜测数据库、登录或配置操作。"""
    text = description or ""
    if _SSH_WRITE_INTENT_RE.search(text):
        return None
    for pattern, command in _SSH_SEMANTIC_COMMANDS:
        if pattern.search(text):
            return command
    ping = re.search(rf"\bping\s+(?:-c\s+\d+\s+)?({_SSH_HOST_RE})", text, re.IGNORECASE)
    if ping:
        return f"ping -c 4 {ping.group(1)}"
    return None


def _extract_ssh_command(description: str, action: str, params: dict) -> None:
    """提取显式 SSH 命令或保守映射只读查询；危险/写操作不进入执行参数。"""
    if "command" in params:
        command = params.get("command")
        if is_safe_read_only_ssh_command(command):
            params["command"] = str(command).strip()
        else:
            params.pop("command", None)
        return

    for pattern in _SSH_EXPLICIT_RES:
        match = pattern.search(description)
        if not match:
            continue
        command = _SSH_PREFIX_STRIP_RE.sub('', match.group(1).strip()).rstrip("。；")
        if is_safe_read_only_ssh_command(command):
            params['command'] = command
        return

    generic = _SSH_GENERIC_RE.search(description)
    if generic:
        command = _SSH_PREFIX_STRIP_RE.sub('', generic.group(1).strip()).rstrip("。；")
        if is_safe_read_only_ssh_command(command):
            params['command'] = command
            return

    command = infer_read_only_ssh_command(description)
    if command:
        params['command'] = command


def _extract_web_url(description: str, action: str, params: dict) -> None:
    m = _URL_RE.search(description)
    if m:
        params['url'] = m.group(1)


def _extract_web_sub(description: str, action: str, params: dict) -> None:
    """"web:子动作(参数=值)" / "web:子动作"；自然语言写法默认子动作为"登录"。

    "Web网管打开XXX页面" / "打开XXX页面" / "Web登录XXX" / "Web配置XXX" 通常是用例第一步，
    需要先登录网管建立会话，故默认 sub_action=登录。
    """
    sub_match = _WEB_SUB_RE.search(description)
    if sub_match:
        params['sub_action'] = sub_match.group(1)
    elif _WEB_OPEN_SEARCH_RE.search(description):
        params['sub_action'] = '登录'
        page_name_match = _WEB_PAGE_NAME_RE.search(description)
        if page_name_match:
            params['page_name'] = page_name_match.group(1)
    elif _WEB_LOGIN_RE.search(description) or _WEB_ANY_RE.search(description):
        params['sub_action'] = '登录'
    # 括号内 key=value；允许空值（如 params= 或 method=）
    param_str_match = _PAREN_CONTENT_RE.search(description)
    if param_str_match:
        for part in _PAREN_KV_SPLIT_RE.split(param_str_match.group(1)):
            kv = _KV_RE.match(part.strip())
            if kv:
                params[kv.group(1)] = kv.group(2).strip()


# M7：参数提取表。按顺序执行；actions 为 None 表示所有动作都执行。
# 顺序与拆分前的 _extract_params 完全一致（后面的提取器可能覆盖前面写入的字段）。
PARAM_EXTRACTORS = (
    (None, _extract_paren_kv),
    (None, _extract_number),
    (('dtmf',), _extract_dtmf),
    (('feature_code', 'send_feature_code'), _extract_feature_code),
    (('transfer',), _extract_transfer_target),
    (('forward', 'register_forward'), _extract_forward_target),
    (None, _extract_timeout),
    (('wait',), _extract_wait_duration),
    (('expect_status',), _extract_expected_status),
    (('expect_timeout',), _defaults_expect_timeout),
    (('expect_4xx',), _defaults_expect_4xx),
    (('expect_busy',), _defaults_expect_busy),
    (('ssh',), _extract_ssh_command),
    (('web',), _extract_web_url),
    (('web_sub',), _extract_web_sub),
)


def _extract_params(description: str, action: str) -> dict:
    """从描述中提取参数（按 PARAM_EXTRACTORS 依次执行）"""
    params: dict = {}
    for actions, extractor in PARAM_EXTRACTORS:
        if actions is None or action in actions:
            extractor(description, action, params)
    return params


def steps_to_text(steps: list[StepDef]) -> str:
    """将步骤列表转回编号文本格式"""
    lines = []
    for step in sorted(steps, key=lambda s: s.index):
        lines.append(f"{step.index}.{step.description}")
    return '\n'.join(lines)


def steps_to_json(steps: list[StepDef]) -> list[dict]:
    """将步骤列表转为 JSON 格式（兼容旧格式）"""
    return [step.to_dict() for step in steps]


# CLI 测试
if __name__ == '__main__':
    test_text = """1.主叫(633000)摘机;
2.拨号633001;
3.被叫(633001)振铃，主叫听回铃音;
4.被叫应答;
5.双方通话30秒;
6.主叫挂机;
7.被叫挂机;"""

    print("=== 通用步骤解析 ===")
    steps = parse_test_steps(test_text)
    for step in steps:
        print(f"  [{step.index}] {step.action}: {step.description}")
        if step.params:
            print(f"       params: {step.params}")

    print("\n=== Web 子动作解析 ===")
    web_text = """1.web:登录(url=http://198.51.100.14,user=admin,pwd=ExampleProvisionPass01);
2.web:导航(号码配置);
3.web:添加号码(号码=633000,密码=ExampleProvisionPass01,用户类型=普通,FXS端口=1-0);
4.web:应用;
5.web:一键重启(等待=180);
6.web:查询号码(号码=633000);
7.web:查询告警(类型=E1接口,级别=紧急);"""

    web_steps = parse_test_steps(web_text)
    for step in web_steps:
        print(f"  [{step.index}] {step.action}: {step.description}")
        if step.params:
            print(f"       params: {step.params}")
        if step.action == 'web_sub':
            sub = step.params.get('sub_action', '')
            mapped = map_web_sub_action(sub)
            print(f"       -> mapped action: {sub} => {mapped}")
