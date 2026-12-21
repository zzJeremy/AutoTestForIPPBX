# M3 基线燃尽计划（ruff B / BLE / C901）

> 规格：docs/design/workbench-design-autotest-for-ippbx.md §4.10 元门禁 3。
> **基线计量 = ruff_total + noqa**（合并）。把 finding 改成 `# noqa` 会降低 ruff_total 却抬高 noqa，合并计量防止“假燃尽”。
> 采集：`atip gate backlog --baseline`（181 cron 每周一 06:10 全量时采样）；连续 4 周合并值未下降 → 报警。

## 当前基线（2026-11-26）

- ruff B/BLE/C901：**512**
- `# noqa`：**35**
- 合并：**547**
- 本轮已修 6 项（518 → 512）：B905×4、B011×1、B009×1。

## 分项计划

| 规则 | 数量 | 处置 | 目标日期 | 状态 |
|---|---|---|---|---|
| BLE001 blind-except | 422 | 按边界 triage：请求/任务边界 `logger.exception` 后可控返回；可恢复处窄化异常类型；确属兜底的加 `# noqa: BLE001` + 理由 | 2027-01-31 | 待 triage |
| B904 raise-without-from | 43 | `except` 内 `raise` 加 `from exc`；明确断链处写 `from None` | 2026-12-17 | 待做 |
| B007 unused-loop-control-variable | 27 | 改名 `_` / `_idx`；先确认无闭包引用 | 2026-12-10 | 待做 |
| C901 complex-structure | 16 | 拆函数 + 回归测试；阈值 15 不变 | 2026-12-31 | 待做 |
| B027 empty-method-without-abstract-decorator | 4 | `BasePlugin.setup/teardown`、`BaseScenario.setup/teardown` 是可选钩子：加 `# noqa: B027` + “可选 no-op”理由；若确实要求子类实现再改 `@abstractmethod` | 2026-12-10 | 待决策 |

## 纪律

1. 每项修复必须带回归测试；无法修的行为必须写 `# noqa: <rule>` 并在本表登记理由。
2. 只改代码语义等价或更严格（如 `zip(strict=True)`）；行为变化需单独评审。
3. 元门禁 3 报警后，下一次 triage 必须给基线条目排期或延长理由，不能“再看看”。
4. 本表随修复更新；完成项移入“已完成”，保留日期与提交 hash。
