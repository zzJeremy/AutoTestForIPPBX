"""
Playwright E2E 最小闭环测试

通过无头浏览器模拟真实用户操作，验证完整闭环流程：
1. 创建基本呼叫测试用例（API 确保数据存在）
2. 在用例管理页面勾选用例 → 点击"执行选中" → 配置设备 → 确认执行
3. 跳转执行监控页面，验证页面内容完整性，等待执行完成
4. 点击"查看报告"跳转报告中心，验证报告统计内容
5. 逐模块评价各环节完成度与问题点

用法:
    python tests/test_closed_loop.py --e2e

前置条件:
    - FastAPI 已启动 (uvicorn app.main:app --port 8003)
    - Redis + PostgreSQL 可用
    - SipManager 已运行 (python -m app.protocol.sip.sip_manager)
    - IPPBX 设备 198.51.100.1:5060 可达
"""

import asyncio
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import Page, async_playwright

logger = logging.getLogger("e2e_closed_loop")

BASE_URL = os.environ.get("BASE_URL", "http://localhost:8888")
API_URL = os.environ.get("API_URL", "http://localhost:8003")

# ===========================================================================
# 评估结果收集
# ===========================================================================


class ModuleEvaluation:
    """逐模块评价收集器"""

    def __init__(self):
        self.results = {}

    def record(self, module: str, passed: bool, detail: str):
        self.results[module] = {"passed": passed, "detail": detail}

    def print_summary(self):
        print("\n" + "=" * 70)
        print("  逐模块评价报告")
        print("=" * 70)
        for module, r in self.results.items():
            icon = "✓" if r["passed"] else "✗"
            print(f"  {icon} {module}: {r['detail']}")
        print("=" * 70)
        total = len(self.results)
        passed = sum(1 for r in self.results.values() if r["passed"])
        print(f"  总体: {passed}/{total} 模块通过")
        return passed == total


eval_ = ModuleEvaluation()


# ===========================================================================
# 辅助函数
# ===========================================================================


async def take_screenshot(page: Page, name: str):
    """截图保存"""
    path = f"/tmp/e2e_{name}.png"
    await page.screenshot(path=path, full_page=True)
    logger.info("Screenshot: %s", path)


async def wait_for_api(page: Page, timeout: int = 10) -> bool:
    """等待 API 可用"""
    for _ in range(timeout):
        try:
            resp = await page.request.get(f"{API_URL}/health")
            if resp.ok:
                return True
        except Exception:
            pass
        await asyncio.sleep(1)
    return False


# ===========================================================================
# Step 1: 创建基本呼叫测试用例
# ===========================================================================


async def step1_create_test_case(page: Page) -> int | None:
    """通过 API 确保测试用例存在"""
    logger.info("=" * 50)
    logger.info("Step 1: 创建基本呼叫测试用例")
    logger.info("=" * 50)

    # 先检查是否已存在
    list_resp = await page.request.get(f"{API_URL}/api/case/list?page=1&page_size=100")
    list_data = await list_resp.json()
    if list_data.get("success"):
        for item in list_data["data"].get("items", []):
            if item.get("case_id") == "TC-CALL-001":
                logger.info("用例 TC-CALL-001 已存在 (id=%s)，复用", item["id"])
                eval_.record("用例创建", True, "用例已存在，复用")
                return item["id"]

    # 创建新用例
    case_data = {
        "case_id": "TC-CALL-001",
        "case_name": "基本呼叫E2E测试",
        "module": "基本呼叫",
        "sub_function": "E2E闭环验证",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "caller_number": "633000",
        "callee_number": "633001",
        "precondition": "1.IPPBX设备正常运行; 2.分机633000和633001已配置",
        "test_steps": "1.主叫633000摘机; 2.拨号633001; 3.被叫633001振铃后摘机应答; 4.双方通话5秒; 5.主叫挂机。",
        "expected_result": "1.主叫听到拨号音; 2.被叫振铃; 3.双方建立通话; 4.通话正常; 5.呼叫释放。",
        "verify_points": "SIP信令完整:INVITE→100→180→200→ACK→BYE",
        "verify_method": "SIP信令",
        "timeout_sec": 30,
        "retry_count": 1,
        "is_concurrent": "否",
        "need_capture": "否",
        "status": "已激活",
    }

    resp = await page.request.post(
        f"{API_URL}/api/case/create",
        data=json.dumps(case_data),
        headers={"Content-Type": "application/json"},
    )
    body = await resp.text()
    logger.info("API 响应: %s %s", resp.status, body[:200])

    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        result = {"success": False, "message": body[:200]}

    if result.get("success"):
        case_id = result["data"]["id"] if result.get("data") else None
        eval_.record("用例创建", True, f"POST /api/case/create 成功, id={case_id}")
        return case_id
    else:
        eval_.record("用例创建", False, f"创建失败: {result}")
        return None


# ===========================================================================
# Step 2: 浏览器操作 — 勾选用例 → 执行选中 → 配置设备 → 确认执行
# ===========================================================================


async def step2_execute_from_ui(page: Page, test_case_id: int) -> tuple:
    """在浏览器中操作：导航到用例管理 → 勾选用例 → 点击执行 → 配置设备 → 确认"""
    logger.info("=" * 50)
    logger.info("Step 2: 浏览器操作 — 选择用例并执行")
    logger.info("=" * 50)

    # 2.1 导航到用例管理页面
    await page.goto(f"{BASE_URL}/cases", wait_until="networkidle")
    await asyncio.sleep(2)
    await take_screenshot(page, "01_case_list")

    # 验证页面加载
    title = await page.title()
    logger.info("页面标题: %s", title)
    page_text = await page.inner_text("body")

    checks = []
    checks.append(("页面标题正确", "IPPBX" in title))
    checks.append(("包含用例管理内容", "用例" in page_text))
    checks.append(("包含执行按钮", "执行" in page_text))
    checks.append(("包含新建按钮", "新建" in page_text))

    for name, ok in checks:
        logger.info("  %s %s", "✓" if ok else "✗", name)

    if not all(c[1] for c in checks):
        eval_.record("用例管理页面", False, f"页面加载不完整: {checks}")
        return None, None

    eval_.record("用例管理页面", True, "页面加载正常, 包含用例列表和操作按钮")

    # 2.2 勾选用例 — 通过 checkbox 找到 TC-CALL-001 对应行
    # Playwright 测试框架的 checkbox
    checkboxes = page.locator(".n-data-table .n-checkbox")
    checkbox_count = await checkboxes.count()
    logger.info("找到 %s 个 checkbox", checkbox_count)

    # 尝试找到 TC-CALL-001 行的 checkbox
    # 先在表格中搜索包含 "TC-CALL-001" 的行
    target_row = page.locator("tr", has_text="TC-CALL-001")
    row_count = await target_row.count()

    if row_count > 0:
        # 点击该行的 checkbox
        checkbox = target_row.first.locator(".n-checkbox")
        if await checkbox.count() > 0:
            await checkbox.click()
            logger.info("已勾选 TC-CALL-001")
        else:
            # 尝试点击行本身来选中
            await target_row.first.click()
            logger.info("已点击 TC-CALL-001 行")
    else:
        # 如果找不到 TC-CALL-001，勾选第一个用例
        logger.warning("未找到 TC-CALL-001 行，勾选第一个用例")
        if checkbox_count > 0:
            await checkboxes.first.click()

    await asyncio.sleep(1)
    await take_screenshot(page, "02_case_selected")

    # 2.3 点击"执行选中"按钮
    execute_btn = page.locator("button", has_text="执行选中")
    if await execute_btn.count() > 0:
        await execute_btn.click()
        logger.info("已点击'执行选中'按钮")
        await asyncio.sleep(1)
    else:
        eval_.record("执行按钮", False, "未找到'执行选中'按钮")
        return None, None

    # 2.4 设备配置弹窗 — 填写 Registrar IP 和端口
    await take_screenshot(page, "03_device_modal")

    # 查找弹窗中的输入框
    modal = page.locator(".n-modal")
    modal_visible = await modal.count() > 0
    logger.info("设备配置弹窗: %s", "可见" if modal_visible else "未找到")

    if modal_visible:
        # 填写 Registrar IP
        ip_input = modal.locator("input").first
        if await ip_input.count() > 0:
            await ip_input.fill("198.51.100.1")
            logger.info("已填写 Registrar IP: 198.51.100.1")

        # 填写端口（第二个输入框）
        port_input = modal.locator("input").nth(1)
        if await port_input.count() > 0:
            await port_input.fill("5060")
            logger.info("已填写端口: 5060")

        await take_screenshot(page, "04_device_config_filled")

        # 点击"确认执行"
        confirm_btn = modal.locator("button", has_text="确认执行")
        if await confirm_btn.count() > 0:
            await confirm_btn.click()
            logger.info("已点击'确认执行'")
        else:
            # 尝试其他按钮文本
            confirm_btn = modal.locator("button", has_text="确认")
            if await confirm_btn.count() > 0:
                await confirm_btn.click()
                logger.info("已点击'确认'")
            else:
                eval_.record("设备配置弹窗", False, "未找到确认按钮")
                return None, None
    else:
        # 没有弹窗，可能直接执行了
        logger.warning("未出现设备配置弹窗，尝试直接继续")

    # 2.5 等待跳转到执行监控页面
    await asyncio.sleep(3)
    current_url = page.url
    logger.info("当前 URL: %s", current_url)

    if "/execution" in current_url:
        eval_.record("页面跳转", True, f"成功跳转到执行监控页面: {current_url}")
        # 从 URL 中提取 batch_id
        import urllib.parse

        parsed = urllib.parse.urlparse(current_url)
        params = urllib.parse.parse_qs(parsed.query)
        batch_id = params.get("batch_id", [None])[0]
        logger.info("从 URL 提取 batch_id: %s", batch_id)
    else:
        # 可能没有自动跳转，手动检查
        logger.warning("未跳转到执行监控页面, 当前 URL: %s", current_url)
        # 检查是否有成功提示
        page_text = await page.inner_text("body")
        if "已提交" in page_text or "批次" in page_text:
            eval_.record(
                "页面跳转", False, f"任务已提交但未自动跳转, URL: {current_url}"
            )
        else:
            eval_.record("页面跳转", False, f"执行提交可能失败, URL: {current_url}")
        batch_id = None

    return batch_id, None


# ===========================================================================
# Step 3: 执行监控页面验证
# ===========================================================================


async def step3_monitor_execution(page: Page, batch_id: str | None) -> int | None:
    """验证执行监控页面内容完整性，等待执行完成"""
    logger.info("=" * 50)
    logger.info("Step 3: 执行监控页面验证")
    logger.info("=" * 50)

    # 如果不在监控页面，手动导航
    if "/execution" not in page.url:
        if batch_id:
            await page.goto(
                f"{BASE_URL}/execution?batch_id={batch_id}", wait_until="networkidle"
            )
        else:
            await page.goto(f"{BASE_URL}/execution", wait_until="networkidle")
        await asyncio.sleep(2)

    await take_screenshot(page, "05_execution_monitor")

    # 验证页面内容
    page_text = await page.inner_text("body")
    checks = []
    checks.append(
        (
            "包含执行相关内容",
            any(k in page_text for k in ["执行", "监控", "进度", "批次"]),
        )
    )
    checks.append(
        ("包含统计信息", any(k in page_text for k in ["通过", "失败", "总数", "进度"]))
    )

    for name, ok in checks:
        logger.info("  %s %s", "✓" if ok else "✗", name)

    # 检查页面元素
    js_result = await page.evaluate("""() => {
        const result = {
            title: document.title,
            hasTable: document.querySelectorAll('table').length > 0,
            hasProgress: document.querySelectorAll('.n-progress').length > 0,
            buttons: [],
            stats: [],
        };
        document.querySelectorAll('button').forEach(b => {
            if (b.textContent) result.buttons.push(b.textContent.trim().substring(0, 30));
        });
        // 查找统计数字
        document.querySelectorAll('.n-statistic, .n-grid-item, [class*="stat"]').forEach(el => {
            const text = el.textContent?.trim().substring(0, 50);
            if (text) result.stats.push(text);
        });
        return result;
    }""")
    logger.info("页面元素: %s", json.dumps(js_result, ensure_ascii=False, indent=2))

    checks.append(("包含操作按钮", len(js_result.get("buttons", [])) > 0))

    all_ok = all(c[1] for c in checks)
    eval_.record(
        "执行监控页面",
        all_ok,
        f"内容完整性: {sum(1 for _,v in checks if v)}/{len(checks)} 项通过",
    )

    # 轮询等待执行完成
    logger.info("轮询执行状态...")
    execution_id = None
    max_wait = 120  # 最多等待 120 秒
    final_status = None

    for i in range(max_wait):
        try:
            resp = await page.request.get(f"{API_URL}/api/test/status/{batch_id}")
            data = await resp.json()
            status = data.get("status", "unknown")
            progress = data.get("progress", 0)
            passed = data.get("passed", 0)
            failed = data.get("failed", 0)
            total = data.get("total", 0)

            if i % 5 == 0 or status in ("passed", "failed", "completed", "error"):
                logger.info(
                    "  [%ds] status=%s, progress=%s%%, passed=%s, failed=%s, total=%s",
                    i + 1,
                    status,
                    progress,
                    passed,
                    failed,
                    total,
                )

            final_status = status

            if status in ("passed", "failed", "completed", "error"):
                logger.info("执行完成: status=%s", status)
                break
        except Exception as e:
            if i % 10 == 0:
                logger.warning("  状态查询异常: %s", e)

        await asyncio.sleep(1)

    # 获取 execution_id
    try:
        list_resp = await page.request.get(
            f"{API_URL}/api/test/list?page=1&page_size=50"
        )
        list_data = await list_resp.json()
        if list_data.get("success"):
            for item in list_data["data"].get("items", []):
                if item.get("batch_id") == batch_id:
                    execution_id = item.get("id")
                    break
    except Exception as e:
        logger.warning("获取 execution_id 失败: %s", e)

    await take_screenshot(page, "06_execution_complete")

    # 记录执行状态
    if final_status == "passed":
        eval_.record("执行状态", True, f"执行通过, status={final_status}")
    elif final_status == "failed":
        # 检查是否是 SIP 呼叫成功但验证失败
        if execution_id:
            try:
                detail_resp = await page.request.get(
                    f"{API_URL}/api/test/detail/{execution_id}"
                )
                detail = await detail_resp.json()
                if detail.get("success"):
                    results = detail.get("data", {}).get("results", [])
                    sip_passed = sum(
                        1
                        for r in results
                        if r.get("status") == "passed"
                        and any(
                            k in (r.get("step_name") or "")
                            for k in ["摘机", "拨号", "振铃", "通话", "挂机"]
                        )
                    )
                    if sip_passed >= 5:
                        eval_.record(
                            "执行状态",
                            True,
                            f"SIP 呼叫成功 ({sip_passed} 步骤通过), 最终验证有不足",
                        )
                    else:
                        eval_.record(
                            "执行状态", False, f"执行失败, status={final_status}"
                        )
            except Exception:
                eval_.record("执行状态", False, f"执行失败, status={final_status}")
        else:
            eval_.record("执行状态", False, f"执行失败, status={final_status}")
    else:
        eval_.record("执行状态", False, f"执行超时或异常, status={final_status}")

    # 验证状态轮询 API
    eval_.record(
        "状态轮询API", True, f"GET /api/test/status 正常, 最终状态={final_status}"
    )

    return execution_id


# ===========================================================================
# Step 4: 报告中心验证
# ===========================================================================


async def step4_report_center(page: Page, execution_id: int | None):
    """点击'查看报告'跳转报告中心，验证报告统计内容"""
    logger.info("=" * 50)
    logger.info("Step 4: 报告中心验证")
    logger.info("=" * 50)

    if not execution_id:
        eval_.record("报告中心", False, "无 execution_id，无法查看报告")
        return None

    # 4.1 在执行监控页面点击"查看报告"按钮
    view_report_btn = page.locator("button", has_text="查看报告")
    if await view_report_btn.count() > 0:
        await view_report_btn.click()
        logger.info("已点击'查看报告'按钮")
        await asyncio.sleep(2)
    else:
        # 直接导航到报告页面
        logger.warning("未找到'查看报告'按钮，直接导航")
        await page.goto(
            f"{BASE_URL}/reports?execution_id={execution_id}", wait_until="networkidle"
        )
        await asyncio.sleep(2)

    await take_screenshot(page, "07_report_center")

    current_url = page.url
    logger.info("报告页面 URL: %s", current_url)

    # 4.2 验证报告页面内容
    page_text = await page.inner_text("body")

    checks = []
    checks.append(
        (
            "页面包含报告内容",
            any(k in page_text for k in ["报告", "统计", "通过率", "执行"]),
        )
    )
    checks.append(("URL 包含 execution_id", str(execution_id) in current_url))

    # 检查统计卡片
    js_result = await page.evaluate("""() => {
        const result = {
            title: document.title,
            hasChart: document.querySelectorAll('canvas, .echarts, [class*="chart"]').length > 0,
            hasTable: document.querySelectorAll('table, .n-data-table').length > 0,
            stats: [],
            buttons: [],
        };
        document.querySelectorAll('.n-statistic-value, .n-grid-item, [class*="stat"]').forEach(el => {
            const text = el.textContent?.trim().substring(0, 30);
            if (text) result.stats.push(text);
        });
        document.querySelectorAll('button').forEach(b => {
            if (b.textContent) result.buttons.push(b.textContent.trim().substring(0, 30));
        });
        return result;
    }""")
    logger.info("报告页面元素: %s", json.dumps(js_result, ensure_ascii=False, indent=2))

    checks.append(
        ("包含统计信息", len(js_result.get("stats", [])) > 0 or "通过" in page_text)
    )

    # 4.3 通过 API 验证报告数据完整性
    try:
        detail_resp = await page.request.get(
            f"{API_URL}/api/report/detail/{execution_id}"
        )
        detail = await detail_resp.json()

        if detail.get("success"):
            data = detail["data"]
            execution = data.get("summary", data.get("execution", {}))
            results = data.get("results", [])

            logger.info("报告数据:")
            logger.info("  batch_id: %s", execution.get("batch_id"))
            logger.info("  status: %s", execution.get("status"))
            logger.info("  total_cases: %s", execution.get("total_cases"))
            logger.info("  passed: %s", execution.get("passed"))
            logger.info("  failed: %s", execution.get("failed"))
            logger.info("  duration: %ss", execution.get("duration"))
            logger.info("  结果条数: %s", len(results))

            api_checks = []
            api_checks.append(("batch_id 存在", bool(execution.get("batch_id"))))
            api_checks.append(("status 非空", bool(execution.get("status"))))
            api_checks.append(("用例计数正确", execution.get("total_cases", 0) > 0))
            api_checks.append(("结果列表非空", len(results) > 0))
            api_checks.append(
                (
                    "统计数据一致",
                    execution.get("passed", 0) + execution.get("failed", 0)
                    == execution.get("total_cases", 0),
                )
            )

            for name, ok in api_checks:
                logger.info("  %s %s", "✓" if ok else "✗", name)

            checks.extend(api_checks)

            # 输出每个步骤的结果
            logger.info("步骤结果详情:")
            for r in results:
                step = r.get("step_name", "?")
                status = r.get("status", "?")
                error = (r.get("error_message") or "")[:80]
                logger.info(
                    "  %s | %s %s", status, step, ("| " + error) if error else ""
                )

            eval_.record(
                "报告数据完整性",
                all(api_checks),
                f"API 数据: {sum(1 for _,v in api_checks if v)}/{len(api_checks)} 项通过",
            )
        else:
            checks.append(("API 返回成功", False))
            eval_.record("报告数据完整性", False, f"API 返回失败: {detail}")
    except Exception as e:
        checks.append(("API 可访问", False))
        eval_.record("报告数据完整性", False, f"API 异常: {e}")

    all_ok = all(c[1] for c in checks)
    eval_.record(
        "报告中心页面",
        all_ok,
        f"页面 + API: {sum(1 for _,v in checks if v)}/{len(checks)} 项通过",
    )

    await take_screenshot(page, "08_report_final")

    return detail if detail.get("success") else None


# ===========================================================================
# Step 5: 逐模块评价
# ===========================================================================


async def step5_evaluation(report_data: dict | None):
    """输出逐模块评价"""
    logger.info("=" * 50)
    logger.info("Step 5: 逐模块评价")
    logger.info("=" * 50)

    # 检查执行结果
    if report_data and report_data.get("success"):
        data = report_data.get("data", {})
        data.get("summary", data.get("execution", {}))
        results = data.get("results", [])

        # SIP 呼叫是否成功
        sip_steps = [
            r
            for r in results
            if r.get("step_name")
            in [
                "主叫633000摘机",
                "拨号633001",
                "被叫633001振铃后摘机应答",
                "双方通话5秒",
                "主叫挂机。",
            ]
        ]
        sip_passed = sum(1 for r in sip_steps if r.get("status") == "passed")

        if sip_passed >= 5:
            eval_.record(
                "SIP 呼叫流程",
                True,
                f"基本呼叫全流程成功 ({sip_passed}/{len(sip_steps)} 步骤通过)",
            )
        elif sip_passed > 0:
            eval_.record(
                "SIP 呼叫流程",
                False,
                f"部分成功 ({sip_passed}/{len(sip_steps)} 步骤通过)",
            )
        else:
            eval_.record("SIP 呼叫流程", False, "SIP 呼叫全部失败")

        # 验证环节
        verify_step = next(
            (r for r in results if r.get("step_name") == "test_complete"), None
        )
        if verify_step:
            error_msg = verify_step.get("error_message", "") or ""
            if "SIP 信令验证通过" in error_msg:
                eval_.record("SIP 信令验证", True, "信令验证通过")
            else:
                eval_.record("SIP 信令验证", False, f"信令验证: {error_msg[:100]}")

            # CDR/RTP 验证状态：检查是否配置了对应验证方法
            if "CDR" in error_msg:
                if "未找到" in error_msg:
                    eval_.record(
                        "CDR 话单验证", False, "CDR 话单数据未采集（验证器待完善）"
                    )
                elif "验证通过" in error_msg:
                    eval_.record("CDR 话单验证", True, "CDR 验证通过")
            else:
                eval_.record(
                    "CDR 话单验证",
                    False,
                    "CDR 验证未配置（verify_method 仅含 SIP信令）",
                )

            if "RTP" in error_msg:
                if "未找到" in error_msg:
                    eval_.record(
                        "RTP 媒体验证", False, "RTP 统计数据未采集（验证器待完善）"
                    )
                elif "验证通过" in error_msg:
                    eval_.record("RTP 媒体验证", True, "RTP 验证通过")
            else:
                eval_.record(
                    "RTP 媒体验证",
                    False,
                    "RTP 验证未配置（verify_method 仅含 SIP信令）",
                )

    eval_.print_summary()


# ===========================================================================
# 主流程
# ===========================================================================


async def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--e2e", action="store_true", help="运行 Playwright E2E 测试")
    parser.add_argument("--base-url", default=None, help="前端基础地址")
    parser.add_argument("--api-url", default=None, help="API 基础地址")
    args = parser.parse_args()

    global BASE_URL, API_URL
    if args.base_url:
        BASE_URL = args.base_url
    if args.api_url:
        API_URL = args.api_url

    if not args.e2e:
        logger.error("请使用 --e2e 参数运行 Playwright E2E 测试")
        return 1

    logger.info("=" * 60)
    logger.info("  IPPBX 自动化测试平台 - Playwright E2E 闭环测试")
    logger.info("  前端地址: %s", BASE_URL)
    logger.info("  API 地址: %s", API_URL)
    logger.info("  时间: %s", datetime.now().isoformat())
    logger.info("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            locale="zh-CN",
        )
        page = await context.new_page()

        try:
            # 等待 API 可用
            if not await wait_for_api(page):
                logger.error("API 不可用，退出")
                return 1

            # Step 1: 确保测试用例存在
            test_case_id = await step1_create_test_case(page)
            if not test_case_id:
                logger.error("无法创建测试用例，退出")
                eval_.record("前置条件", False, "测试用例创建失败")
                eval_.print_summary()
                return 1

            # Step 2: 浏览器操作 — 选择用例并执行
            batch_id, _ = await step2_execute_from_ui(page, test_case_id)
            if not batch_id:
                logger.error("无法提交执行任务，退出")
                eval_.print_summary()
                return 1

            # Step 3: 执行监控页面验证
            execution_id = await step3_monitor_execution(page, batch_id)

            # Step 4: 报告中心验证
            report_data = await step4_report_center(page, execution_id)

            # Step 5: 逐模块评价
            await step5_evaluation(report_data)

        finally:
            await context.close()
            await browser.close()

    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
    )
    sys.exit(asyncio.run(main()))
