# AI 用例拆分规则包

供外部 AI（或后续平台内置 LLM）把自然语言用例拆成「场景模板 + 槽位 + 判据」。
平台只信任确定性校验结果，不信任 AI 生成的执行步骤。

## 文件

| 文件 | 用途 |
|---|---|
| `prompt.md` | System Prompt（含硬约束与模板选择决策树） |
| `plan.schema.json` | AI 输出 JSON Schema |
| `templates.json` | 当前场景清单（由 `app/scenario_templates/*.yaml` 导出） |
| `matrix.json` | 固定场景矩阵（由 `app/scenario_matrix/matrix.yaml` 导出） |
| `validate_plan.py` | 离线校验 + 编译 CLI |

## 使用流程

```bash
# 1. 导出台账（模板变更后重新生成）
venv/bin/python - <<'PY'
import json
from pathlib import Path
from app.scenario_templates import CATALOG
CATALOG.load()
Path('docs/design/ai-case-planning-kit/templates.json').write_text(
    json.dumps({'version': 1, 'templates': CATALOG.to_dict_list()}, ensure_ascii=False, indent=2) + '\n',
    encoding='utf-8',
)
PY

# 1b. 导出固定场景矩阵
python3 scripts/scenario_matrix.py export --out docs/design/ai-case-planning-kit/matrix.json

# 2. 把 prompt.md + templates.json + matrix.json + 选定用例交给 AI，产出 plans.json
#    plans.json 形如 {"plans": [ {case_id, case_kind, scenario_id, slots, ...} ]}

# 3. 离线校验 + 编译
venv/bin/python docs/design/ai-case-planning-kit/validate_plan.py \
  --cases testcase_template/cases_PBX.json \
  --plans /tmp/plans.json \
  --out /tmp/specs.json \
  --report /tmp/plan_report.json

# 4. 查看固定场景覆盖与缺失单元格
python3 scripts/scenario_matrix.py coverage \
  --cases testcase_template/cases_PBX.json \
  --cases testcase_template/cases_scenario_matrix_atomic.json \
  --format markdown

# 5. 校验通过后由迁移脚本写入 test_cases.steps（--apply 才写库）
venv/bin/python scripts/migrate_cases_to_spec.py --specs /tmp/specs.json --dry-run
venv/bin/python scripts/migrate_cases_to_spec.py --specs /tmp/specs.json --apply
```

## 门禁

- `validate_plan.py` 退出码非 0 → 禁止进入迁移；
- 所有 AI 产物落库时 `spec_review_status=ai_draft`、`status=评审中`；
- 人工确认槽位并 `approve` 后才能激活；
- 容量类（`case_kind=capacity`）必须使用 `category: capacity` 模板，当前模板库尚未提供真实压测模板时输出 `manual`。

## 校验规则（V1~V11）

见 `docs/design/case-scenario-redesign-20261128.md` §5.3。CLI 与平台 API 复用同一实现
`app/services/case_plan_service.py::validate_plan`，不存在两套口径。
