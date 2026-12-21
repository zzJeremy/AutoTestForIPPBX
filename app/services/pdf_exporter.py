"""
PDF 报告导出服务

FA02 修复：使用 weasyprint 将 HTML 模板渲染为 PDF 报告。
依赖 weasyprint>=63.0（已在 requirements.txt 中声明）。
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any, Iterable

logger = logging.getLogger(__name__)

# weasyprint 可选依赖（运行时延迟导入，避免在缺库环境下影响模块加载）
_weasyprint = None
try:
    from weasyprint import HTML  # type: ignore
    _weasyprint = HTML
except Exception:  # pragma: no cover - 环境相关
    HTML = None  # type: ignore


def _esc(value: Any) -> str:
    """HTML 转义空值兜底"""
    if value is None:
        return ""
    return html.escape(str(value))


def _render_html_report(
    execution: Any,
    results: Iterable[Any],
    domain_stats: list[dict] | None = None,
) -> str:
    """渲染测试报告 HTML

    Args:
        execution: TestExecution 实例
        results: TestResult 迭代器
        domain_stats: 域统计列表（可选），每项 {domain, total, passed, failed, errors, pass_rate}
    """
    total = execution.total_cases or 0
    passed = execution.passed_count or 0
    failed = execution.failed_count or 0
    errors = execution.error_count or 0
    skipped = execution.skipped_count or 0
    pass_rate = (passed / total * 100.0) if total > 0 else 0.0

    status_val = execution.status.value if execution.status else "unknown"
    start_time = execution.start_time.strftime("%Y-%m-%d %H:%M:%S") if execution.start_time else "-"
    end_time = execution.end_time.strftime("%Y-%m-%d %H:%M:%S") if execution.end_time else "-"
    duration = execution.duration or 0

    rows_html = []
    for r in results:
        r_status = r.status.value if r.status else "unknown"
        r_step = _esc(r.step_name) or f"#{r.id}"
        r_err = _esc(r.error_message) or ""
        r_dur = f"{r.duration:.2f}s" if r.duration else "-"
        rows_html.append(
            f"<tr><td>{r.id}</td><td>{r_step}</td>"
            f"<td class='st-{r_status}'>{r_status.upper()}</td>"
            f"<td>{r_dur}</td><td>{r_err}</td></tr>"
        )
    rows = "\n".join(rows_html) if rows_html else "<tr><td colspan='5'>无结果</td></tr>"

    domain_rows = ""
    if domain_stats:
        drows = []
        for d in domain_stats:
            drows.append(
                f"<tr><td>{_esc(d.get('domain'))}</td>"
                f"<td>{d.get('total', 0)}</td>"
                f"<td>{d.get('passed', 0)}</td>"
                f"<td>{d.get('failed', 0)}</td>"
                f"<td>{d.get('errors', 0)}</td>"
                f"<td>{d.get('pass_rate', 0.0):.2f}%</td></tr>"
            )
        domain_rows = "\n".join(drows)

    domain_section = f"""
    <h2>功能域统计</h2>
    <table>
      <tr><th>域</th><th>总数</th><th>通过</th><th>失败</th><th>错误</th><th>通过率</th></tr>
      {domain_rows}
    </table>
    """ if domain_rows else ""

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>测试报告 {html.escape(execution.batch_id or str(execution.id))}</title>
<style>
  body {{ font-family: "Microsoft YaHei", "PingFang SC", "Helvetica Neue", sans-serif; margin: 24px; color: #222; }}
  h1 {{ color: #1a4f8b; border-bottom: 2px solid #1a4f8b; padding-bottom: 6px; }}
  h2 {{ color: #1a4f8b; margin-top: 24px; }}
  .summary {{ display: flex; gap: 16px; margin: 12px 0 20px; flex-wrap: wrap; }}
  .summary .card {{ flex: 1; min-width: 120px; padding: 12px; border: 1px solid #ddd; border-radius: 6px; text-align: center; }}
  .summary .card .num {{ font-size: 22px; font-weight: bold; }}
  .summary .card.passed .num {{ color: #28a745; }}
  .summary .card.failed .num {{ color: #dc3545; }}
  .summary .card.errors .num {{ color: #fd7e14; }}
  .summary .card.skipped .num {{ color: #6c757d; }}
  .summary .card.rate .num {{ color: #1a4f8b; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 12px; }}
  th, td {{ border: 1px solid #ccc; padding: 6px 8px; text-align: left; }}
  th {{ background: #f5f7fa; }}
  tr:nth-child(even) {{ background: #fafbfc; }}
  .st-PASSED {{ color: #28a745; font-weight: bold; }}
  .st-FAILED {{ color: #dc3545; font-weight: bold; }}
  .st-ERROR {{ color: #fd7e14; font-weight: bold; }}
  .st-SKIPPED {{ color: #6c757d; }}
  .st-TIMEOUT {{ color: #ffc107; }}
  .meta {{ color: #666; font-size: 11px; margin-top: 20px; border-top: 1px dashed #ccc; padding-top: 6px; }}
</style>
</head>
<body>
  <h1>IPPBX 自动化测试报告</h1>
  <p>
    <strong>批次号：</strong>{html.escape(execution.batch_id or "-")} &nbsp;|&nbsp;
    <strong>状态：</strong>{status_val.upper()} &nbsp;|&nbsp;
    <strong>触发方式：</strong>{execution.trigger_type.value if execution.trigger_type else "-"}
  </p>
  <p>
    <strong>开始时间：</strong>{start_time} &nbsp;|&nbsp;
    <strong>结束时间：</strong>{end_time} &nbsp;|&nbsp;
    <strong>耗时：</strong>{duration}s
  </p>

  <div class="summary">
    <div class="card"><div>总数</div><div class="num">{total}</div></div>
    <div class="card passed"><div>通过</div><div class="num">{passed}</div></div>
    <div class="card failed"><div>失败</div><div class="num">{failed}</div></div>
    <div class="card errors"><div>错误</div><div class="num">{errors}</div></div>
    <div class="card skipped"><div>跳过</div><div class="num">{skipped}</div></div>
    <div class="card rate"><div>通过率</div><div class="num">{pass_rate:.2f}%</div></div>
  </div>

  {domain_section}

  <h2>测试结果明细</h2>
  <table>
    <tr><th>ID</th><th>步骤</th><th>状态</th><th>耗时</th><th>错误信息</th></tr>
    {rows}
  </table>

  <div class="meta">
    生成时间：{generated_at} &nbsp;|&nbsp;
    执行 ID：{execution.id}
  </div>
</body>
</html>"""


def render_pdf(
    execution: Any,
    results: Iterable[Any],
    domain_stats: list[dict] | None = None,
) -> bytes:
    """渲染测试报告 PDF

    Args:
        execution: TestExecution 实例
        results: TestResult 迭代器
        domain_stats: 域统计列表（可选）

    Returns:
        PDF 文件内容（bytes）

    Raises:
        RuntimeError: weasyprint 未安装或渲染失败
    """
    if _weasyprint is None:
        raise RuntimeError(
            "weasyprint 未安装，无法导出 PDF。请运行 pip install weasyprint>=63.0"
        )

    # results 可能是 ORM 查询结果，先转 list 以便多次遍历（HTML 渲染 + 统计）
    results_list = list(results)
    html_str = _render_html_report(execution, results_list, domain_stats)

    try:
        pdf_bytes = _weasyprint(string=html_str).write_pdf()
        logger.info(
            f"PDF rendered for execution {execution.id}: "
            f"{len(pdf_bytes)} bytes, {len(results_list)} results"
        )
        return pdf_bytes
    except Exception as e:
        logger.error(f"PDF render failed: {e}")
        raise RuntimeError(f"PDF 渲染失败: {e}") from e
