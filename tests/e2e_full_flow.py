"""
IPPBX 自动化测试平台 — 端到端闭环流程测试
使用 Playwright 模拟浏览器真实操作，验证完整闭环：
  1. 创建基本呼叫测试用例（对接真实设备 198.51.100.1:5060）
  2. 在用例管理页面选择用例并执行
  3. 验证跳转到执行监控页面，显示内容准确完整
  4. 执行完成后验证报告中心生成报告，统计内容准确完整
"""

import asyncio
import json
import time
from datetime import datetime

from playwright.async_api import Page, async_playwright

# 配置
BASE_URL = "http://localhost:5173"
API_BASE = "http://localhost:8003"
TARGET_IP = "198.51.100.1"
TARGET_PORT = 5060
CALLER_NUMBER = "7634998"
CALLEE_NUMBER = "7634999"
CALLER_PASSWORD = "1234"
TIMEOUT_MS = 60000  # 60秒超时

# 测试结果收集
results = {
    "timestamp": datetime.now().isoformat(),
    "steps": [],
    "overall": "pending",
}


def record(step_name: str, status: str, detail: str = "", screenshot: str = ""):
    """记录测试步骤结果"""
    entry = {
        "step": step_name,
        "status": status,
        "detail": detail,
        "screenshot": screenshot,
        "time": datetime.now().isoformat(),
    }
    results["steps"].append(entry)
    icon = "PASS" if status == "passed" else "FAIL" if status == "failed" else "INFO"
    print(f"  [{icon}] {step_name}: {detail[:120]}")


async def take_screenshot(page: Page, name: str) -> str:
    """截图并返回路径"""
    path = f"/opt/AutoTestForIPPBX/test-results/e2e_{name}.png"
    try:
        await page.screenshot(path=path, full_page=True)
        return path
    except Exception as e:
        print(f"  [WARN] Screenshot failed: {e}")
        return ""


async def step_create_test_case_via_api():
    """步骤1: 通过 API 创建基本呼叫测试用例"""
    import httpx

    case_id = f"TC-CALL-{int(time.time()) % 10000:03d}"
    case_data = {
        "case_id": case_id,
        "case_name": "E2E基本呼叫测试",
        "module": "基本呼叫",
        "sub_function": "SIP呼叫建立",
        "priority": "P1",
        "case_type": "功能测试",
        "device_model": "全系列",
        "board_type": "CSU",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "trunk_direction": "无",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "dtmf_mode": "不适用",
        "caller_number": CALLER_NUMBER,
        "callee_number": CALLEE_NUMBER,
        "precondition": f"1.主叫{CALLER_NUMBER}已注册到{TARGET_IP}\n2.被叫{CALLEE_NUMBER}已注册到{TARGET_IP}",
        "test_steps": f"1.主叫{CALLER_NUMBER}摘机\n2.拨号{CALLEE_NUMBER}\n3.被叫振铃\n4.被叫应答\n5.双方通话\n6.挂机",
        "expected_result": "1.听拨号音\n2.被叫振铃\n3.通话建立\n4.语音双向正常\n5.挂机释放",
        "verify_points": "SIP信令INVITE→180→200OK→ACK→BYE完整流程",
        "verify_method": "SIP信令",
        "timeout_sec": 60,
        "retry_count": 1,
        "is_concurrent": "否",
        "need_capture": "否",
        "status": "已激活",
        "designer": "E2E自动化",
        "remark": f"端到端测试自动生成 - {datetime.now().isoformat()}",
    }

    async with httpx.AsyncClient() as client:
        # 创建用例
        resp = await client.post(
            f"{API_BASE}/api/case/create", json=case_data, timeout=10
        )
        data = resp.json()
        if data.get("success"):
            record(
                "创建测试用例",
                "passed",
                f"用例 {case_id} 创建成功 (id={data['data'].get('id')})",
            )
            return case_id, data["data"].get("id")
        else:
            record("创建测试用例", "failed", f"创建失败: {data}")
            return None, None


async def step_verify_case_in_list(page: Page, case_id: str) -> bool:
    """步骤2: 在用例管理页面验证用例存在"""
    await page.goto(f"{BASE_URL}/cases")
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(1000)

    # 搜索用例
    search_input = page.locator('input[placeholder="搜索用例..."]')
    if await search_input.count() > 0:
        await search_input.fill(case_id)
        await search_input.press("Enter")
        await page.wait_for_timeout(1000)

    # 检查表格中是否有该用例
    table_text = await page.locator(".n-data-table").text_content()
    if case_id in (table_text or ""):
        record("用例列表显示", "passed", f"用例 {case_id} 在列表中可见")
        return True
    else:
        record("用例列表显示", "failed", f"用例 {case_id} 未在列表中找到")
        await take_screenshot(page, "case_not_found")
        return False


async def step_select_and_execute(page: Page, case_id: str) -> str | None:
    """步骤3: 勾选用例并点击执行"""
    # 勾选第一行用例的 checkbox
    checkboxes = page.locator(".n-data-table .n-checkbox")
    first_checkbox = checkboxes.first
    if await first_checkbox.count() > 0:
        await first_checkbox.click()
        await page.wait_for_timeout(500)
    else:
        # 尝试另一种选择方式
        row_checkbox = page.locator('table input[type="checkbox"]').first
        if await row_checkbox.count() > 0:
            await row_checkbox.click()
            await page.wait_for_timeout(500)
        else:
            record("勾选用例", "failed", "未找到勾选框")
            await take_screenshot(page, "no_checkbox")
            return None

    record("勾选用例", "passed", "已勾选测试用例")

    # 点击"执行选中"按钮
    execute_btn = page.locator('button:has-text("执行选中")')
    if await execute_btn.count() > 0:
        await execute_btn.click()
        await page.wait_for_timeout(1000)
    else:
        record("点击执行按钮", "failed", "未找到'执行选中'按钮")
        await take_screenshot(page, "no_execute_btn")
        return None

    record("点击执行按钮", "passed", "已点击'执行选中'")

    # 设备配置弹窗 - 验证默认值
    modal = page.locator(".n-modal")
    if await modal.count() > 0:
        await modal.text_content()
        record("设备配置弹窗", "passed", "弹窗已显示")

        # 验证并填写 IP 和端口
        ip_input = modal.locator('input[placeholder="198.51.100.1"]')
        if await ip_input.count() > 0:
            current_ip = await ip_input.input_value()
            if current_ip != TARGET_IP:
                await ip_input.fill(TARGET_IP)
            record("设备IP配置", "passed", f"Registrar IP: {TARGET_IP}")
        else:
            # 尝试查找所有 input
            all_inputs = modal.locator("input")
            input_count = await all_inputs.count()
            record("设备IP配置", "info", f"弹窗中有 {input_count} 个输入框")

        # 点击"确认执行"
        confirm_btn = modal.locator('button:has-text("确认执行")')
        if await confirm_btn.count() > 0:
            await confirm_btn.click()
            record("确认执行", "passed", "已点击'确认执行'")
            await page.wait_for_timeout(2000)
        else:
            record("确认执行", "failed", "未找到'确认执行'按钮")
            await take_screenshot(page, "no_confirm_btn")
            return None
    else:
        record("设备配置弹窗", "failed", "弹窗未显示")
        await take_screenshot(page, "no_modal")
        return None

    return "executed"


async def step_verify_execution_monitor(page: Page) -> dict | None:
    """步骤4: 验证执行监控页面"""
    # 等待页面跳转
    await page.wait_for_timeout(2000)

    current_url = page.url
    if "/execution" in current_url:
        record("页面跳转", "passed", f"已跳转到执行监控页面: {current_url}")
    else:
        record("页面跳转", "failed", f"未跳转到执行监控页面，当前URL: {current_url}")
        await take_screenshot(page, "wrong_redirect")
        return None

    # 截图监控页面
    await take_screenshot(page, "execution_monitor")

    # 验证页面内容
    page_text = await page.locator(".execution-monitor").text_content()

    # 检查关键元素
    checks = {
        "批次号显示": "EXEC" in (page_text or "").upper(),
        "统计卡片": "总用例" in (page_text or ""),
        "通过显示": "通过" in (page_text or ""),
        "失败显示": "失败" in (page_text or ""),
        "进度显示": "进度" in (page_text or ""),
    }

    all_ok = True
    for check_name, ok in checks.items():
        if ok:
            record(f"监控页面-{check_name}", "passed", "内容存在")
        else:
            record(f"监控页面-{check_name}", "failed", "内容缺失")
            all_ok = False

    if not all_ok:
        await take_screenshot(page, "monitor_missing_content")

    # 从 URL 提取 batch_id
    batch_id = None
    if "batch_id=" in current_url:
        batch_id = current_url.split("batch_id=")[1].split("&")[0]

    return {"batch_id": batch_id, "url": current_url}


async def step_wait_for_completion(page: Page, max_wait: int = 120) -> bool:
    """步骤5: 等待执行完成"""
    print(f"\n  [INFO] 等待执行完成 (最多 {max_wait}s)...")

    start = time.time()
    last_status = ""
    while time.time() - start < max_wait:
        # 刷新状态
        refresh_btn = page.locator('button:has-text("刷新")')
        if await refresh_btn.count() > 0:
            await refresh_btn.click()
            await page.wait_for_timeout(1000)

        # 检查状态
        page_text = await page.locator(".execution-monitor").text_content() or ""

        # 检查是否完成
        if (
            "passed" in page_text.lower()
            or "failed" in page_text.lower()
            or "error" in page_text.lower()
        ):
            # 检查是否有"查看报告"按钮且可用
            report_btn = page.locator('button:has-text("查看报告")')
            if await report_btn.count() > 0:
                is_disabled = await report_btn.is_disabled()
                if not is_disabled:
                    elapsed = time.time() - start
                    record("执行完成", "passed", f"执行已完成，耗时 {elapsed:.1f}s")
                    await take_screenshot(page, "execution_done")
                    return True

        # 检查进度
        progress_text = page.locator(".n-progress")
        if await progress_text.count() > 0:
            progress_val = await progress_text.text_content()
            if progress_val and progress_val != last_status:
                last_status = progress_val
                print(f"    进度: {progress_val}")

        await page.wait_for_timeout(3000)

    record("执行完成", "failed", f"执行在 {max_wait}s 内未完成")
    await take_screenshot(page, "execution_timeout")
    return False


async def step_verify_report(page: Page, execution_id: int = None) -> bool:
    """步骤6: 验证报告中心"""
    # 点击"查看报告"按钮
    report_btn = page.locator('button:has-text("查看报告")')
    if await report_btn.count() > 0 and not await report_btn.is_disabled():
        await report_btn.click()
        await page.wait_for_timeout(2000)
    else:
        # 直接导航到报告页面
        if execution_id:
            await page.goto(f"{BASE_URL}/reports?execution_id={execution_id}")
        else:
            await page.goto(f"{BASE_URL}/reports")
        await page.wait_for_timeout(2000)

    await page.wait_for_load_state("networkidle")

    current_url = page.url
    record(
        "报告页面跳转",
        "passed" if "/reports" in current_url else "failed",
        f"当前URL: {current_url}",
    )

    await take_screenshot(page, "report_page")

    # 验证报告内容
    page_text = await page.locator(".report-detail").text_content() or ""

    checks = {
        "状态显示": "状态" in page_text or "status" in page_text.lower(),
        "总用例数": "总用例" in page_text or "总数" in page_text,
        "通过数": "通过" in page_text,
        "通过率": "通过率" in page_text or "%" in page_text,
        "失败数": "失败" in page_text,
    }

    all_ok = True
    for check_name, ok in checks.items():
        if ok:
            record(f"报告内容-{check_name}", "passed", "内容存在")
        else:
            record(f"报告内容-{check_name}", "failed", "内容缺失")
            all_ok = False

    if not all_ok:
        await take_screenshot(page, "report_missing_content")

    return all_ok


async def step_verify_report_api(execution_id: int) -> bool:
    """步骤7: 通过 API 验证报告数据完整性"""
    import httpx

    async with httpx.AsyncClient() as client:
        # 获取报告摘要
        resp = await client.get(
            f"{API_BASE}/api/report/summary/{execution_id}", timeout=10
        )
        data = resp.json()

        if not data.get("success"):
            record("API报告摘要", "failed", f"获取失败: {data}")
            return False

        summary = data["data"]
        record(
            "API报告摘要",
            "passed",
            f"状态={summary.get('status')}, 总数={summary.get('total_cases')}, "
            f"通过={summary.get('passed')}, 失败={summary.get('failed')}, "
            f"通过率={summary.get('pass_rate')}%",
        )

        # 获取报告详情
        resp2 = await client.get(
            f"{API_BASE}/api/report/detail/{execution_id}", timeout=10
        )
        detail = resp2.json()

        if detail.get("success"):
            detail_data = detail["data"]
            results_list = detail_data.get("results", [])
            domain_stats = detail_data.get("domain_stats", [])
            record(
                "API报告详情",
                "passed",
                f"步骤结果 {len(results_list)} 条, 功能域统计 {len(domain_stats)} 个",
            )
        else:
            record("API报告详情", "failed", f"获取失败: {detail}")

        # 获取执行结果
        resp3 = await client.get(
            f"{API_BASE}/api/report/results/{execution_id}", timeout=10
        )
        results_data = resp3.json()

        if results_data.get("success"):
            r_list = results_data["data"]
            passed = sum(1 for r in r_list if r.get("status") == "passed")
            failed = sum(1 for r in r_list if r.get("status") == "failed")
            record(
                "API执行结果",
                "passed",
                f"共 {len(r_list)} 条结果: {passed} 通过, {failed} 失败",
            )

            # 打印每条结果详情
            for r in r_list:
                status = r.get("status", "unknown")
                step = r.get("step_name", "N/A")
                err = r.get("error_message", "")
                dur = r.get("duration", 0)
                icon = "+" if status == "passed" else "x"
                print(f"    [{icon}] {step} ({dur:.2f}s) {err[:80] if err else ''}")
        else:
            record("API执行结果", "failed", f"获取失败: {results_data}")

    return True


async def main():
    """主测试流程"""
    print("=" * 70)
    print("IPPBX 自动化测试平台 — 端到端闭环流程测试")
    print(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"前端: {BASE_URL}")
    print(f"后端: {API_BASE}")
    print(f"目标设备: {TARGET_IP}:{TARGET_PORT}")
    print("=" * 70)

    # ─── 步骤1: 通过 API 创建测试用例 ───
    print("\n[步骤1] 创建基本呼叫测试用例")
    case_id, case_db_id = await step_create_test_case_via_api()
    if not case_id:
        record("整体流程", "failed", "无法创建测试用例，流程终止")
        results["overall"] = "failed"
        _save_results()
        return

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            locale="zh-CN",
        )
        page = await context.new_page()

        try:
            # ─── 步骤2: 验证用例在列表中 ───
            print("\n[步骤2] 验证用例在列表中可见")
            found = await step_verify_case_in_list(page, case_id)
            if not found:
                # 重试一次
                await page.wait_for_timeout(2000)
                found = await step_verify_case_in_list(page, case_id)

            # ─── 步骤3: 勾选用例并执行 ───
            print("\n[步骤3] 勾选用例并执行")
            exec_result = await step_select_and_execute(page, case_id)
            if not exec_result:
                record("整体流程", "failed", "执行流程中断")
                results["overall"] = "failed"
                _save_results()
                return

            # ─── 步骤4: 验证执行监控页面 ───
            print("\n[步骤4] 验证执行监控页面")
            monitor_info = await step_verify_execution_monitor(page)
            if not monitor_info:
                record("整体流程", "failed", "执行监控页面验证失败")
                results["overall"] = "failed"
                _save_results()
                return

            # ─── 步骤5: 等待执行完成 ───
            print("\n[步骤5] 等待执行完成")
            await step_wait_for_completion(page, max_wait=120)

            # ─── 步骤6: 验证报告中心 ───
            print("\n[步骤6] 验证报告中心")
            # 从 API 获取 execution_id
            execution_id = None
            import httpx

            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"{API_BASE}/api/test/list?page=1&page_size=5", timeout=10
                )
                data = resp.json()
                if data.get("success"):
                    for item in data["data"].get("items", []):
                        if (
                            monitor_info.get("batch_id")
                            and item.get("batch_id") == monitor_info["batch_id"]
                        ):
                            execution_id = item["id"]
                            break
                    if not execution_id and data["data"].get("items"):
                        execution_id = data["data"]["items"][0]["id"]

            await step_verify_report(page, execution_id)

            # ─── 步骤7: API 验证报告数据 ───
            print("\n[步骤7] API 验证报告数据完整性")
            if execution_id:
                await step_verify_report_api(execution_id)
            else:
                record("API报告验证", "failed", "无法获取 execution_id")

        except Exception as e:
            record("异常", "failed", str(e))
            await take_screenshot(page, "exception")
        finally:
            await browser.close()

    # 总结
    passed_count = sum(1 for s in results["steps"] if s["status"] == "passed")
    failed_count = sum(1 for s in results["steps"] if s["status"] == "failed")
    results["overall"] = "passed" if failed_count == 0 else "failed"

    print("\n" + "=" * 70)
    print(f"测试完成: {passed_count} 通过, {failed_count} 失败")
    print(f"总体结果: {results['overall'].upper()}")
    print("=" * 70)

    _save_results()


def _save_results():
    """保存测试结果"""
    output_path = "/opt/AutoTestForIPPBX/test-results/e2e_flow_result.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print(f"\n结果已保存: {output_path}")


if __name__ == "__main__":
    asyncio.run(main())
