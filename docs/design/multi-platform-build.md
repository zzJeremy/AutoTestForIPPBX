# 多平台 wheelhouse 可行性探测与构建方案（R-10 残留）

- 日期：2026-12-16
- 范围：`requirements.lock` 在 darwin / win32 / linux-aarch64 的 wheelhouse 与 hashed lock 可行性；R-10 follow-up 已落地多环境 schema v2、跨平台 hashed lock 与 Windows x64 解除阻塞
- 工具：`scripts/ci/probe-platform-wheelhouse.py`、`scripts/ci/generate-platform-locks.py`、`scripts/ci/generate-requirements-hashes.py`、`scripts/ci/check-deps-lock.sh`
- 测试：`tests/scripts/test_probe_platform_wheelhouse.py`、`tests/scripts/test_requirements_hashes.py`、`tests/scripts/test_dependencies_lock.py`
- 状态（2026-12-16 Windows unblock follow-up）：`requirements.hashes.json` / `requirements.platform.json` / `requirements.markers.json` 的 `supported_environments` 为 `cp312-linux-aarch64`、`cp312-linux-x86_64`、`cp312-macosx_11_0_arm64`、`cp312-win_amd64`；已新增 `requirements.cp312-win_amd64.hashed.lock`（117 pins，marker-aware Windows pin 集：无 `uvloop`，含 `colorama`/`tzdata`）；`blocked_environments` 为 `{}`。
- 快照说明：任务开始时 `HEAD 5bc229fd` 的 lock 为 **113 pins**（88 pure / 25 platform-specific）。探测期间另一 Agent 并发加入 OTLP gRPC 3 个 pin（`grpcio==1.86.1`、`opentelemetry-proto==1.45.2`、`protobuf==7.37.0`），当前 `requirements.lock` 为 **116 pins**（89 pure / 27 platform-specific，未改动）。Windows 环境 pin 集为 117 pins（在 116 基础上排除 `uvloop`，加入 `colorama==0.4.6`、`tzdata==2026.6`）。

## 1. 结论摘要

| 目标平台（CPython 3.12） | wheel 覆盖 | 阻塞 | 能否按当前 pin 生成 wheelhouse | 能否直接扩展当前 hashed lock/矩阵 |
|---|---:|---|---|---|
| `win_amd64`（`cp312-win_amd64`） | 117/117（Windows marker-aware pin 集） | 无 wheel 阻塞（原 `requirements.lock` 直探阻塞已解除，见 §4.1） | **是**（`pip install --dry-run --require-hashes` 117/117 通过） | **已支持**（Windows hashed lock + schema v2，见 §5） |
| `macosx_11_0_arm64` | 116/116 | 无 wheel 阻塞 | **是**（PyPI 全部 cp312 wheel 可用；`pip install --dry-run` 解析 116/116 通过） | **已支持**（`cp312-macosx_11_0_arm64` hashed lock + schema v2，见 §5） |
| `linux_aarch64`（glibc/manylinux 语义） | 116/116 | 无 wheel 阻塞 | **是**（目标主机下载，或交叉下载时传多个具体 manylinux `--platform` 标签） | **已支持**（`cp312-linux-aarch64` hashed lock + schema v2，见 §5） |
| `macosx_10_15_x86_64`（附加参考，非本轮要求） | 111/116 | `asyncpg`、`cryptography`、`greenlet`、`grpcio`、`httptools` 无兼容 wheel | 否（该部署目标下） | 无关 |

结论分两层：

1. **wheelhouse 可行性**：macOS 11+ arm64、Linux aarch64 与 Windows x64 的锁定依赖闭包都可以从 PyPI 纯 wheel 获取，生成 wheelhouse 可行。Windows 必须按 PEP 508 环境 marker 解析平台专属闭包：`uvloop` 被上游 `sys_platform != "win32"` marker 排除，`colorama`/`tzdata` 为 Windows 条件依赖。`requirements.lock` 仍保持平台中立（116 pins，包含 `uvloop`、不含 Windows 专属 pin）。
2. **hashed lock / supported matrix 扩展（follow-up 已完成）**：`requirements.hashes.json` / `requirements.platform.json` / `requirements.markers.json` 已升级为多环境 schema v2（顶层保留 primary `cp312-linux-x86_64` 兼容字段），每个环境条目自带 `pins` 映射以支持不同平台的不同 pin 集；`supported_environments` 包含 `cp312-linux-aarch64`、`cp312-linux-x86_64`、`cp312-macosx_11_0_arm64`、`cp312-win_amd64`；已生成四个 per-env hashed lock 并由 `check-deps-lock.sh` 离线校验；`blocked_environments` 为空，未支持环境/未来 Python 版本/未知目标仍由环境门控 fail-closed。

## 2. 当前支持矩阵与锁定结构

- `requirements.lock`：当前 116 个（基线 113 个）精确 `name==version` pin，平台中立、无 marker；`requirements.platform.json` 顶层（primary linux x86_64）记录 89 个 `pure_python`、27 个 `platform_specific_packages`（基线 88 / 25，均由当前 Linux x86_64 环境制品元数据推导）；跨平台环境 aarch64/macos arm64 为 88 pure / 28 platform-specific（PyPI 上 `playwright==1.61.0` 仅平台 wheel）；Windows 为 90 pure / 27 platform-specific（`colorama`/`tzdata` 为 pure，`uvloop` 不在 Windows pin 集）。
- 每个环境在三个清单中记录自己的 `pins` 映射（canonical 包名 → 版本）：primary / linux-aarch64 / macos arm64 与 `requirements.lock` 的 116 pins 相同；`cp312-win_amd64` 为 117 pins：
  - 排除 `uvloop==0.23.0`（`uvicorn[standard]` 的 `uvloop` 依赖带 `sys_platform != "win32" and ...` marker）；
  - 加入 `colorama==0.4.6`（`pytest` 的 `sys_platform == "win32"` 条件依赖）、`tzdata==2026.6`（`kombu`/`psycopg`/`tzlocal` 的 Windows 条件依赖，合并 `>=2026.2` 约束）。
- `requirements.hashed.lock`：primary `cp312-linux-x86_64`，全部 116 pin 有 sha256；CI 使用 `pip install --require-hashes -r requirements.hashed.lock`。另有 `requirements.cp312-linux-aarch64.hashed.lock`、`requirements.cp312-macosx_11_0_arm64.hashed.lock`（均 116/116，由 PyPI JSON 元数据生成）与 `requirements.cp312-win_amd64.hashed.lock`（117/117，由 PyPI JSON `win_amd64` wheel 元数据生成）。
- `requirements.platform.json.supported_environments = ["cp312-linux-aarch64", "cp312-linux-x86_64", "cp312-macosx_11_0_arm64", "cp312-win_amd64"]`；`environment_markers.linux/darwin/win32.supported=true`；`blocked_environments = {}`；`unsupported_platforms_reason = {}`、`required_wheelhouse_actions = {}`（已知三个 OS 均有受支持环境）。
- 顶层 27 个 primary platform-specific 包：`asyncpg`, `bcrypt`, `brotli`, `cffi`, `charset-normalizer`, `coverage`, `cryptography`, `fonttools`, `greenlet`, `grpcio`, `httptools`, `markupsafe`, `msgpack`, `pillow`, `protobuf`, `psycopg2-binary`, `pydantic-core`, `pynacl`, `pyyaml`, `ruff`, `sqlalchemy`, `tomli`, `uvloop`, `watchfiles`, `wcwidth`, `websockets`, `zopfli`。

## 3. 探测方法

`scripts/ci/probe-platform-wheelhouse.py` 不下载任何 wheel 包体，直接读取 PyPI JSON API：

- 对 lock 中每个精确 pin 请求 `https://pypi.org/pypi/<normalized-name>/<version>/json`。
- **平台 pin 来源**：若 `requirements.platform.json`（schema v2，可用 `--platform-manifest` 指定）含匹配目标平台/架构/Python 版本的环境条目及 `pins`，探测该目标的 marker-aware 环境 pin 集与环境的 `platform_specific_packages`；未匹配环境时回退 `requirements.lock` 与顶层 `platform_specific_packages`。报告中每个 target 记录 `environment` 与 `pin_source`（`lockfile` 或 `requirements.platform.json:environments.<env>`）。
- 检查 `info.requires_python` 是否包含目标 Python（当前 3.12）。
- 解析 `urls` 中 `.whl` 文件名，按 PEP 425 判断 `python_tag-abi_tag-platform_tag`：
  - CPython 3.12：`cp312-cp312`、`cp3X-abi3`（X<=12）、`cp312-none`、`py3/py312/py2.py3` + `none`；
  - Windows：`win_amd64`/`win32`/`win_arm64` 精确匹配；
  - macOS：`macosx_X_Y_<arch>` 满足部署版本 `<=` 目标版本，arm64/x86_64 接受 `universal2`，x86_64 接受 `intel`/`universal`；
  - Linux：`linux_<arch>`（glibc 家族语义接受同架构 `manylinux_*`+`linux_<arch>`）、`manylinux_<glibc>` 按 glibc 上限接受旧 manylinux/legacy 标签、`musllinux` 仅按 musl 版本匹配。
- 对每个 pin 输出 `status=wheel|blocked`、匹配到的 wheel 列表、阻塞原因（`no_compatible_wheel`/`only_sdist`/`no_files`/`requires_python_mismatch`/`metadata_missing`）、是否存在 sdist、可用 wheel 平台标签集合；计算 `platform_specific_missing`。
- `--cache-dir` 可将原始 JSON 响应缓存到 `<dir>/pypi/<name>/<version>.json`；`--offline` 只读缓存，缺缓存/坏缓存/网络错误 exit 2，存在 wheel 阻塞 exit 1，全部有兼容 wheel exit 0，非法输入 exit 3。`--json` 输出无时间戳、无绝对路径、`sort_keys` 的确定性 JSON。
- **pip 跨平台 marker 陷阱**：`pip download/install --platform win_amd64 --python-version 3.12 --abi cp312` 只替换 wheel tag 与 `Requires-Python` 判定，PEP 508 环境 marker 仍按宿主解释器（Linux）求值。因此直接对 `requirements.txt`/`requirements.lock` 运行 pip 交叉解析时，`uvicorn[standard]` 的 `uvloop` marker（`sys_platform != "win32"`）在 Linux 宿主为真，会要求无 Windows wheel 的 `uvloop==0.23.0` 并报 `ResolutionImpossible`。正确建模需在 pip 解析进程中把 marker 环境设为 Windows（`sys_platform=win32`、`os_name=nt`、`platform_system=Windows`、`platform_machine=AMD64`、`python_version=3.12`/`python_full_version=3.12.3`、`implementation_name=cpython`）再配合 `--platform win_amd64`。
- 真实探测使用 PyPI 在线数据（2026-12-16 快照）；并用 `pip install --dry-run --ignore-installed --no-deps --only-binary=:all: --platform ... --python-version 3.12 --implementation cp --abi cp312 -r requirements.lock` 以及 Windows hashed lock 的 `--require-hashes` dry-run 交叉验证 pip 自身解析结果。

复现命令：

```bash
venv/bin/python scripts/ci/probe-platform-wheelhouse.py --probe \
  --targets win_amd64,macosx_11_0_arm64,linux_aarch64 \
  --python-version 3.12 --lock requirements.lock --json

# 离线复用元数据缓存（不访问网络）
venv/bin/python scripts/ci/probe-platform-wheelhouse.py --probe --offline \
  --targets win_amd64,macosx_11_0_arm64,linux_aarch64 \
  --python-version 3.12 --lock requirements.lock \
  --cache-dir /tmp/opencode/pypi-probe-cache --json
```

## 4. 实测结果（2026-12-16）

当前探测（按 `requirements.platform.json` 环境 pin 集）`--json` 汇总：

| 目标 | total_pins | wheel_available | missing | pure_python_count | platform_specific_missing | supported |
|---|---:|---:|---|---:|---|---|
| `win_amd64` | 117 | 117 | — | 96（兼容 pure wheel 计数） | — | true（env=`cp312-win_amd64`，pin_source=`requirements.platform.json:environments.cp312-win_amd64`） |
| `macosx_11_0_arm64` | 116 | 116 | — | 96 | —（28/28 可用） | true |
| `linux_aarch64` | 116 | 116 | — | 96 | —（28/28 可用） | true |
| `macosx_10_15_x86_64`（附加） | 116 | 111 | `asyncpg`, `cryptography`, `greenlet`, `grpcio`, `httptools` | 96 | — | false |

### 4.1 win_amd64 解除阻塞证据（2026-12-16）

- **历史阻塞（保留作对照）**：直接对原始 `requirements.lock` 探测 `win_amd64` 时 `115/116`，唯一 wheel 阻塞为 `uvloop==0.23.0`（`reason=no_compatible_wheel`、`sdist_available=true`、`requires_python=">=3.8.1"`；PyPI 60 个 wheel 仅 `macosx_*`/`manylinux*`/`musllinux_1_2_*`，无 `win32`/`win_amd64`/`win_arm64`）；且 Linux freeze 的 lock 缺 Windows 条件 pin `colorama`/`tzdata`。这说明“把 Linux 闭包原样当 Windows 锁”不可行，而不是 Windows 平台不可支持。
- **宿主 marker 误判复现**：`venv/bin/pip download --only-binary=:all: --dest /tmp/opencode/win-wh --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 -r requirements.txt -r requirements-dev.txt` 失败 `EXIT=1`，报 `ResolutionImpossible`，冲突提示明确列出 `uvicorn[standard] ... depends on uvloop>=0.15.1; (sys_platform != "win32" and ...) and extra == "standard"` —— 原因是 pip 在 Linux 宿主按 Linux marker 求值。
- **Windows marker 环境解析**：在解析前将 `pip._vendor.packaging.markers.default_environment` 替换为 Windows CPython 3.12 环境（`sys_platform=win32`、`os_name=nt`、`platform_system=Windows`、`platform_machine=AMD64`、`python_version=3.12`、`python_full_version=3.12.3`、`implementation_name=cpython`、`platform_python_implementation=CPython`），配合 `--platform win_amd64 --python-version 3.12 --implementation cp --abi cp312` 运行 `pip install --dry-run --ignore-installed --only-binary=:all: --report ... -r requirements.txt -r requirements-dev.txt`：
  - `EXIT=0`，`Would install` 成功解析，**无 `uvloop`**，包含 `colorama-0.4.6`、`tzdata-2026.6`。
  - 以“Linux 锁去掉 `uvloop`”为约束再次解析（pin 版本保持一致）：`EXIT=0`，112 个包，所有共同 pin 版本与 `requirements.lock` 零差异（仅新增 `colorama`、`tzdata`；`pip-api` 依赖的 `pip` 仅在 `--ignore-installed` 解析时出现，不纳入锁；另有 6 个历史 lock 冗余 pin `invoke`/`paramiko`/`psycopg`/`psycopg-pool`/`pynacl`/`vulture` 不在 `requirements.txt`+`requirements-dev.txt` 根闭包内）。
  - **Windows 环境 pin 集选择**：为避免与 `requirements.lock` 产生无关版本漂移，`cp312-win_amd64` 采用 lock 超集规则：`requirements.lock` − `uvloop` + `colorama==0.4.6` + `tzdata==2026.6` = **117 pins**（6 个冗余 pin 均有 `win_amd64` 兼容 wheel，保留安装不会破坏闭包）。该规则固化在 `scripts/ci/generate-platform-locks.py` 的 `ENVIRONMENT_PIN_RULES`，也可用 `--env-pins-file` 显式覆盖。
- **hashed lock 交叉验证**：`requirements.cp312-win_amd64.hashed.lock` 经 pip `--require-hashes` 跨平台 dry-run（`EXIT=0`）验证：
  `venv/bin/python -m pip install --dry-run --ignore-installed --no-deps --require-hashes --only-binary=:all: --no-cache-dir --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 -r requirements.cp312-win_amd64.hashed.lock`
  输出 `Would install ... colorama-0.4.6 ... tzdata-2026.6 ...`，共 117 个包，无 `uvloop`；全部 117 个 wheel 文件名与 sha256 与 PyPI 元数据一致。
- **离线探测**：上述在线探测（按环境 pin 集）输出 `win_amd64 supported=true, wheels=117/117, missing=[], environment=cp312-win_amd64`，`all_supported=true`；`check-deps-lock.sh --verify-env cp312-win_amd64` 输出 `hashed_pins=117/117`。
- **清理**：临时 wheel 下载目录 `/tmp/opencode/win-wh`、pip 解析包装脚本、报告 JSON、元数据缓存及临时输出均在验证后删除；未向仓库提交任何 wheel 二进制，未改动 `requirements.lock` / 既有 Linux/macOS hashed lock 字节。

### 4.2 macosx_11_0_arm64 证据

- 116/116 pin 有 cp312 兼容 wheel，27/27 platform-specific 均可用（按环境分类 28 个平台 pin）；`pip install --dry-run --ignore-installed --no-deps --only-binary=:all: --platform macosx_11_0_arm64 --python-version 3.12 --implementation cp --abi cp312 -r requirements.lock` 返回 0（`Would install ...` 覆盖全部 116 个包）。
- 典型 platform-specific 包匹配：`asyncpg-0.32.0-cp312-cp312-macosx_11_0_arm64.whl`、`cryptography-50.0.2-cp311-abi3-macosx_11_0_arm64.whl`、`grpcio-1.86.1-cp312-cp312-macosx_11_0_universal2.whl`、`pillow-13.0.0-cp312-cp312-macosx_11_0_arm64.whl`、`ruff-0.17.6-py3-none-macosx_11_0_arm64.whl`、`playwright-1.61.0-py3-none-macosx_11_0_arm64.whl`。
- 附加探测显示部署目标敏感：`macosx_10_15_x86_64` 仅 111/116，`asyncpg`/`cryptography`/`greenlet`/`grpcio`/`httptools` 的 macOS wheel 最低要求高于 10.15 或仅有 arm64/universal2 变体。因此 darwin 目标应固定具体 `macosx_11_0_arm64`（或更高）而不是笼统“darwin”。

### 4.3 linux_aarch64 证据

- 按 glibc/manylinux 语义，116/116 pin 有 aarch64 兼容 wheel（27/27 platform-specific 可用）。
- pip 注意点：显式 `--platform` 时 pip 不会自动展开 manylinux 别名/旧 glibc 标签。因此：
  - `pip install --dry-run ... --platform linux_aarch64` 会因 `asyncpg==0.32.0`（只有 `manylinux_2_28_aarch64`）失败；
  - `--platform manylinux_2_28_aarch64` 单标签会因 `brotli==1.2.1`（wheel 标签仅 `manylinux2014_aarch64.manylinux_2_17_aarch64`）失败；
  - 传入 `--platform manylinux_2_28_aarch64 --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64` 后 dry-run 返回 0，116 个包可解析。在目标 aarch64 主机直接运行 pip download（不覆盖平台）同样可行。
- 该结果仅证明 wheel 可获得；未在真实 ARM64 主机运行测试套件。

### 4.4 与 requirements.platform.json 的分类差异（残留观察）

- 平台清单顶层记录 `pure_python=89`、platform-specific `27`；实际 PyPI 探测对每个目标的 `py3-none-any` 兼容 wheel 计数为 96。差异来自 9 个包：
  - 清单标为 platform-specific（因 Linux 环境安装的是平台 wheel），但 PyPI 同时发布了 `py3-none-any` 回退 wheel：`charset-normalizer`, `coverage`, `fonttools`, `protobuf`, `sqlalchemy`, `tomli`, `wcwidth`, `websockets`；
  - 清单标为 pure（当前 Linux 缓存中 `playwright-1.61.0-py3-none-any.whl`），但 PyPI 1.61.0 仅发布平台 wheel（mac/win/manylinux），探测中为 platform-specific。
- 各环境条目按目标 wheel 重新分类（aarch64/macos arm64 为 88 pure / 28 platform-specific；Windows 为 90 pure / 27 platform-specific），未来新增平台应以目标平台实际 wheel 列表重生成分类，而不是复用 Linux 顶层分类。

## 5. 多环境 schema v2 与已生成 hashed lock（R-10 follow-up 已落地）

`requirements.lock` 保持平台中立精确 `name==version`（116 pins，无 marker）。`requirements.hashes.json`、`requirements.platform.json`、`requirements.markers.json` 已演进到 `schema_version: 2`，校验脚本同时兼容读取 v1 历史文件。

### 5.1 schema v2 字段

- `requirements.hashes.json`（顶层保留 primary `cp312-linux-x86_64` 字段以兼容既有消费者）：
  - `primary_environment = "cp312-linux-x86_64"`；`supported_environments = ["cp312-linux-aarch64", "cp312-linux-x86_64", "cp312-macosx_11_0_arm64", "cp312-win_amd64"]`（排序唯一）。
  - 顶层 `artifacts` / `unhashed` / `coverage` / `generated_on` 仍是 primary 证明（与 `environments["cp312-linux-x86_64"]` 一致）。
  - `environments.<env>`：`python_version`、`implementation`、`platform`、`machine`、`platform_tags`（目标平台标签）、`requires_python`、`hashed_lock`、`pins`（该环境 canonical name→version 映射；windows 与 requirements.lock 不同）、`source`（primary=`pip-cache`，跨平台=`pypi-json`）、`artifacts`（每 pin `filename` + 64 位小写 `sha256` + `source`，恰好覆盖该环境 `pins`）、`unhashed`（受支持环境必须为空）、`coverage`（`total_pins` / `hashed_pins` / `unhashed_pins`，按该环境 pin 数计算）。
  - `blocked_environments = {}`（Windows 已支持；结构校验仍支持未来记录阻塞环境，但不得与受支持环境/平台冲突）。
- `requirements.platform.json`（顶层保留 primary `linux/x86_64/python 3.12/>=3.12,<3.13` 字段）：
  - `environments.<env>`：同一组环境维度 + `platform_tags`、`hashed_lock`、`pins`、`packages`（每 pin `conditional_requirements` / `environment` / `platform_tags` / `pure_python` / `requires_python`）、`platform_specific_packages`、`coverage`（`total_pins` / `wheel_pins` / `pure_python_pins` / `platform_specific_pins`，按该环境 pin 数计算）。
  - `environment_markers`：linux/darwin/win32 均 `supported=true`；`unsupported_platforms_reason` / `required_wheelhouse_actions` 为空映射（已知三个 OS 均有受支持环境）。
  - `blocked_environments = {}`；Windows 环境条目的 `pins` 与 hashes/markers 清单逐项一致。
- `requirements.markers.json`：顶层 `packages` 仍为 primary PEP 508 marker 视图（兼容旧消费者），并新增 `environments.<env>`（`pins` 与每环境纯 Python/平台包 marker）、`primary_environment` 与多值 `supported_environments`。

### 5.2 已生成锁文件与确定性选轮规则

已生成并纳入 `check-deps-lock.sh` 离线校验的文件：

| 环境 | hashed lock 文件 | pins/哈希覆盖 | 生成来源 |
|---|---|---:|---|
| `cp312-linux-x86_64`（primary） | `requirements.hashed.lock` | 116/116 | 现有 pip 缓存离线证明（保留原文件） |
| `cp312-linux-aarch64` | `requirements.cp312-linux-aarch64.hashed.lock` | 116/116 | PyPI JSON API（`pypi-json`） |
| `cp312-macosx_11_0_arm64` | `requirements.cp312-macosx_11_0_arm64.hashed.lock` | 116/116 | PyPI JSON API（`pypi-json`） |
| `cp312-win_amd64` | `requirements.cp312-win_amd64.hashed.lock` | 117/117 | PyPI JSON API（`pypi-json`，Windows marker-aware pin 集） |

`scripts/ci/generate-platform-locks.py` 只读 `https://pypi.org/pypi/<name>/<version>/json` 元数据（不下载 wheel 包体），可选 `--cache-dir <dir>` 缓存到 `<dir>/pypi/<name>/<version>.json` 并支持 `--offline`；超时/缺缓存/缺元数据 fail-closed。每个环境通过 `resolve_environment_pins` 获取 pin 集（默认 `ENVIRONMENT_PIN_RULES` 派生 Windows 调整，或 `--env-pins-file <json>` 显式传入 `{env_id: {name: version}}`），环境条目独立写入 `pins`/`artifacts`/`packages`，hashed lock 按环境 pin 集生成。确定性选轮规则（优先级从高到低）：

1. Python/ABI 兼容 CPython 3.12：精确 `cp312-cp312` > `cp3X-abi3`（X 越大越优先）> `py3/py312-none` 纯 Python wheel；`cp311-cp311` 等不兼容 ABI 拒绝。
2. 平台兼容与偏好：
   - Linux（glibc 语义）：`manylinux_2_X_<arch>`（`X <= 目标 glibc`，优先更高兼容 glibc：aarch64 目标 2.28，x86_64 primary 2.34）> `manylinux2014/2010/1` > `linux_<arch>`；错误架构与 `musllinux` 拒绝。
   - macOS arm64（目标 `macosx_11_0_arm64`）：原生 `arm64` 优先于 `universal2`；部署版本必须 `<= 11.0`（优先更高兼容版本）；`x86_64`/`intel` 拒绝。
   - Windows x64（目标 `win_amd64`）：仅接受 `win_amd64`；`win32`/`win_arm64` 与错误架构拒绝。
3. 文件名按字典序作为最终 tie-breaker；yanked 文件与 sdist 跳过；同输入重复运行输出逐字节一致（无时间戳、无绝对路径、排序键 JSON）。
4. 环境 pin 集与 primary 不同时，hashed lock 头部追加确定性注释（如 `# Environment pin set differs from requirements.lock: +colorama,tzdata -uvloop version_overrides=- (117 environment pins).`）；primary / aarch64 / macos 输出字节保持不变。

生成/刷新命令（网络允许时；测试使用 fake PyPI JSON 离线 fixture，不访问网络）：

```bash
# 从 PyPI 元数据生成/刷新跨平台 env 证明与各环境 hashed lock（默认 aarch64 + macos arm64 + win amd64）
venv/bin/python scripts/ci/generate-platform-locks.py

# 只更新 Windows 环境（保留既有 aarch64/macos 环境证据）
venv/bin/python scripts/ci/generate-platform-locks.py --environments cp312-win_amd64 \
  --cache-dir /tmp/opencode/pypi-cache

# 显式覆盖某环境 pin 集（可选）
venv/bin/python scripts/ci/generate-platform-locks.py --environments cp312-win_amd64 \
  --env-pins-file /path/to/env-pins.json --cache-dir /tmp/opencode/pypi-cache

# 完全离线复用缓存（CI/测试）
venv/bin/python scripts/ci/generate-platform-locks.py --offline \
  --cache-dir /tmp/opencode/pypi-cache \
  --environments cp312-linux-aarch64,cp312-macosx_11_0_arm64
```

### 5.3 Windows x64 已支持（marker-aware）

- `cp312-win_amd64` 记录在 `supported_environments` 与 `environments` 中，`blocked_environments` 为空；`check-deps-lock.sh --env cp312-win_amd64`、`--verify-env cp312-win_amd64`、`--platform win32/amd64 --python 3.12` 均通过并校验 Windows hashed lock 的 117 pins/哈希/生成器字节一致性。
- 平台 pin 规则：`requirements.lock` 中 `uvloop` 由 `uvicorn[standard]` 的 `sys_platform != "win32"` marker 排除；`colorama==0.4.6`（pytest `sys_platform == "win32"`）与 `tzdata==2026.6`（kombu `>=2026.2`、psycopg、tzlocal `platform_system == "Windows"`）加入 Windows pin 集。`requirements.lock` 保持平台中立不变（仍含 116 pins），Windows 的差异只存在于环境条目 `pins` 与 `requirements.cp312-win_amd64.hashed.lock`。
- 校验脚本对每个环境按该环境 `pins` 检查：直接依赖覆盖与版本约束（`requirements.txt`/`requirements-dev.txt`）、artifacts/unhashed 恰好覆盖、coverage 计数、packages/platform_specific 分类、markers 与 pinned marker、跨清单 pins/artifacts/packages 一致性、hashed lock 逐 pin 哈希与生成器字节一致。primary 环境 `pins` 必须与 `requirements.lock` 完全一致；非 primary 允许不同 pin 集但必须覆盖直接依赖并保持跨清单一致。
- 遗留路径：若未来新增插件导致 Windows 闭包新增条件依赖，需更新 `ENVIRONMENT_PIN_RULES`（或 `--env-pins-file`）与文档，并重跑 `generate-platform-locks.py` 与 pip dry-run 验证；不得复用 Linux hashed lock 作为 Windows 证明。

## 6. 校验与验证命令

```bash
# 默认门禁（离线）：primary 环境 gate + 全部 per-env hashed lock 语法/pins/hash/生成器字节一致性
bash scripts/ci/check-deps-lock.sh

# 额外用 pip 缓存复核 primary hashes（仍不访问网络）
bash scripts/ci/check-deps-lock.sh --verify-hashes /root/.cache/pip

# 打印多环境矩阵与各环境 pin 覆盖
bash scripts/ci/check-deps-lock.sh --print-matrix
bash scripts/ci/check-deps-lock.sh --print-hashed

# 选择/校验受支持环境（离线文件校验；未知/未支持环境被拒绝）
bash scripts/ci/check-deps-lock.sh --env cp312-linux-aarch64 --print-matrix
bash scripts/ci/check-deps-lock.sh --verify-env cp312-macosx_11_0_arm64
bash scripts/ci/check-deps-lock.sh --verify-env cp312-linux-aarch64
bash scripts/ci/check-deps-lock.sh --verify-env cp312-win_amd64
bash scripts/ci/check-deps-lock.sh --platform win32/amd64 --python 3.12
# 预期失败（exit 1，不受支持）：bash scripts/ci/check-deps-lock.sh --platform darwin/arm64 --python 3.12
```

pip 解析 dry-run（仅解析、不安装；不会下载完整安装）：

```bash
# Windows x64（使用 Windows hashed lock，--no-cache-dir 避免残留临时轮子）
venv/bin/python -m pip install --dry-run --ignore-installed --no-deps --require-hashes \
  --only-binary=:all: --no-cache-dir --platform win_amd64 --python-version 3.12 \
  --implementation cp --abi cp312 \
  -r requirements.cp312-win_amd64.hashed.lock

# macOS arm64
python3.12 -m pip install --dry-run --ignore-installed --no-deps --require-hashes \
  --only-binary=:all: --platform macosx_11_0_arm64 --python-version 3.12 \
  --implementation cp --abi cp312 \
  -r requirements.cp312-macosx_11_0_arm64.hashed.lock

# Linux aarch64 需显式传多个 manylinux 平台标签
python3.12 -m pip install --dry-run --ignore-installed --no-deps --require-hashes \
  --only-binary=:all: \
  --platform manylinux_2_28_aarch64 --platform manylinux_2_17_aarch64 \
  --platform manylinux2014_aarch64 --python-version 3.12 \
  --implementation cp --abi cp312 \
  -r requirements.cp312-linux-aarch64.hashed.lock
```

实测记录（2026-12-16）：上述 Windows x64 `--require-hashes` dry-run `exit=0`，输出 `Would install ...` 覆盖 117/117 pin（含 `colorama-0.4.6`、`tzdata-2026.6`、无 `uvloop`）；macOS arm64 与 Linux aarch64 两条 `--require-hashes` dry-run 均 `exit=0`，覆盖 116/116 pin（pip 在 dry-run 校验哈希时会下载目标 wheel 到 pip 缓存/临时目录，但未安装且仓库未提交任何 wheel 二进制）。`check-deps-lock.sh --verify-hashes` 已兼容缓存中同时存在多平台同 pin 制品：默认扫描选取确定性 artifact 供生成/离线校验，校验时接受清单中记录的 filename+sha256 在缓存中的匹配项。

### 6.1 目标主机 wheelhouse 下载/运行期准备（未改变）

- Windows x64：`pip download --only-binary=:all: --no-deps --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 -r requirements.cp312-win_amd64.hashed.lock -d wheelhouse-win-amd64`（使用 Windows marker-aware lock，不会拉取 `uvloop`）；安装 CI 可用 `pip install --require-hashes -r requirements.cp312-win_amd64.hashed.lock`。WeasyPrint 仍需系统 Pango/Cairo/GdkPixbuf，Playwright 需 `playwright install`，Windows 运行期未在真实 Windows 主机验收。
- macOS arm64：`pip download --only-binary=:all: --no-deps --platform macosx_11_0_arm64 --python-version 3.12 --implementation cp --abi cp312 -r requirements.lock -d wheelhouse-macosx_11_0_arm64`；WeasyPrint 仍需 Pango/Cairo/GdkPixbuf，Playwright 需 `playwright install`。
- Linux aarch64：交叉下载需传 `--platform manylinux_2_28_aarch64 --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64`（已在探测中 dry-run 验证 116/116）；或目标 ARM64 glibc 2.28+ 主机直接下载。

## 7. 为什么 fail-closed 仍然正确

- hashed lock 的目标是用 `pip install --require-hashes -r <env>.hashed.lock` 保证可复现安装；受支持环境由 PyPI JSON 元数据选轮并记录 sha256，校验脚本离线检查每环境 pin 集/lock 与 hashes 清单逐 pin/哈希/字节一致。
- 已支持环境（linux x86_64/aarch64、macos arm64、win amd64）之外的目标仍 fail-closed：未知环境 id（如 `cp312-linux-riscv64`、`cp312-darwin-arm64`、未来 Python 3.13）被 `--env/--verify-env/--platform` 环境门控拒绝；若未来需要标记 blocked 环境，`blocked_environments` 条目不得与受支持环境/平台冲突，且需给出具体 blockers/missing_conditional_pins/动作。
- pip 跨平台 marker 误判风险由“每个环境显式 `pins` + 平台 manifest 探测按环境 pin 集 + hashed lock 与清单/生成器逐字节复核”兜底：不会因为宿主平台是 Linux 就把 `uvloop` 塞给 Windows，也不会遗漏 `colorama`/`tzdata`。
- 校验脚本兼容 v1 历史清单，并在 v2 中强制环境 `pins` 一致性、覆盖计数、跨清单一致性（pins/filenames/platform tags/hashes/coverage）。

## 8. 残留风险与未覆盖项

- PyPI 元数据/制品会变化（含 yanked 或版本重传）；重新生成前应重跑探测/生成器并校验 sha256；生成器缓存 JSON 需在需要最新数据时清理或显式在线刷新。
- 生成器只验证 wheel 文件名标签/平台/ABI 与 PyPI sha256 元数据，不验证运行时行为：Linux aarch64 已在 §9 通过 qemu 用户态完成 116 pin 离线安装/导入冒烟/单测子集；Windows/macOS 主机上的完整测试套件、WeasyPrint 系统库（Pango/Cairo/GdkPixbuf）、Playwright 浏览器二进制、SSH/paramiko、SIP/信令协议栈均未在对应真机验收。
- `linux_aarch64` 为 glibc/manylinux 语义（目标 manylinux_2_28 + 旧 manylinux 标签）；musllinux 未纳入目标；未生成或提交 wheelhouse 二进制、未在 CI 增加 Windows/macOS/ARM64 runner。
- 全局 `requirements.lock` 平台中立闭包来自 Linux 环境，包含 6 个不在 `requirements.txt`/`requirements-dev.txt` 根闭包内的历史 pin（`invoke`/`paramiko`/`psycopg`/`psycopg-pool`/`pynacl`/`vulture`）；Windows 环境 pin 集为保持 lock parity 保留它们（均有 `win_amd64` wheel）。若后续清理 lock 冗余 pin，应同步重生成各环境 hashed lock 与清单。
- Windows 条件依赖版本当前固定为解析结果 `colorama==0.4.6`、`tzdata==2026.6`；上游约束变化（如 kombu 要求更高 tzdata）时需更新 `ENVIRONMENT_PIN_RULES`/`--env-pins-file` 并重跑校验。
- macOS arm64 的 `playwright==1.61.0` 在 PyPI 仅有平台 wheel，因此跨平台平台清单 pure/python 分类为 88/28（Linux primary 为 89/27，Windows 为 90/27）属预期差异。
- 本轮未修改 `requirements.lock` 的 116 个 pin，也未修改现有 `requirements.hashed.lock` 与 aarch64/macos hashed lock 的既有字节；新增 Windows hashed lock 仅含 PyPI 元数据哈希证明。

## 9. Linux aarch64 运行时实测（qemu-user-static，2026-12-16）

本轮此前只有 wheel 可获取性与 pip 跨平台解析证明；本节记录在真实 `linux/arm64` 用户态运行时（qemu-user）中执行依赖安装、导入冒烟与安全单测子集的结果。**macOS arm64 与 Windows x64 仍无法在本机模拟，运行期仍未验收**；仓库挂载为只读，未触碰生产 DB/Redis/设备。

### 9.1 运行时、镜像与 QEMU 说明

- 宿主：`x86_64` Linux（本机 181）；Docker Server 29.8.1。
- 模拟器：临时复用 `/usr/bin/qemu-aarch64-static`（`qemu-aarch64 version 8.2.2 (Debian 1:8.2.2+ds-0ubuntu1.20)`），通过 `/proc/sys/fs/binfmt_misc/qemu-aarch64`（`flags: F`）注册；测试后已卸载（见 §9.6）。
- 镜像：`docker pull --platform linux/arm64 python:3.12-slim`，镜像摘要 `python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`（image ID `5b5fe805d367`，205 MB）；拉取前本地仅有 `python:3.12-alpine`，测试后已删除该镜像。
- 容器运行时实测：`uname -m` = `aarch64`，`Python 3.12.16`，glibc 2.41（Debian trixie），`pip 25.0.1`。
- **QEMU CPU 模型注意点**：binfmt 默认 `-cpu max` 在该环境异常慢（容器内 `sum(range(10**5))` 约 1.235 s；改为 `QEMU_CPU=cortex-a76` 后约 0.034 s；`cortex-a53/a72/a76/neoverse-n1` 同量级）。后续所有容器命令均显式传入 `-e QEMU_CPU=cortex-a76`，这是模拟器调优而非被测代码问题。
- 容器默认 bridge 网络出站为 `[Errno 101] Network is unreachable`；需要 apt 时使用 `--network host`（容器只执行只读挂载与临时目录写入，不绑定端口）。

### 9.2 锁定依赖安装（116/116）

1. 先将 `requirements.cp312-linux-aarch64.hashed.lock` 对应 wheelhouse 准备到宿主临时目录 `/tmp/opencode/r10-arm64-wheels`（119 MB，116 个 `.whl`，不入库）：从本机既有 pip 缓存 `/root/.cache/pip/http-v2` 按 `requirements.hashes.json`（`environments.cp312-linux-aarch64.artifacts`）逐文件校验 sha256 后提取，命中 **116/116**，不重复下载、不提交二进制。直接容器联网安装曾因 qemu 下 TLS/下载缓慢中止（未完成，不计为失败结论）。
2. 容器只读挂载仓库与 wheelhouse，执行（`python:3.12-slim` 自带 `pip 25.0.1`）：

```bash
docker run -d --name r10-arm64 --platform linux/arm64 --network host \
  -e QEMU_CPU=cortex-a76 -e HOME=/tmp/home -e TMPDIR=/tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -e PIP_DISABLE_PIP_VERSION_CHECK=1 \
  -v /opt/AutoTestForIPPBX:/repo:ro \
  -v /tmp/opencode/r10-arm64-wheels:/wheels:ro \
  python:3.12-slim sh -c 'mkdir -p /tmp/home && exec sleep infinity'

docker exec -e QEMU_CPU=cortex-a76 r10-arm64 python -m pip install \
  --no-compile --no-index --find-links=/wheels --require-hashes \
  --only-binary=:all: --no-cache-dir \
  -r /repo/requirements.cp312-linux-aarch64.hashed.lock
```

- 结果：`OFFLINE_PIP_EXIT=0`，`Successfully installed ...` 共 **116 个包**（含 `fastapi==0.165.0`、`sqlalchemy==2.1.9`、`pydantic-core==2.50.5`、`cryptography==50.0.2`、`grpcio==1.86.1`、`playwright==1.61.0`、`psycopg==3.3.9`、`psycopg2-binary==2.9.13`、`pytest==9.2.0` 等）；pip `--require-hashes` 与 lock 的 116 个 sha256 全部通过，耗时约 56 s（`cortex-a76`）。
- `--no-compile` 说明：首次不加该参数时 qemu 下为 116 个包生成 1500+ 个 pyc 极慢（已观测但未完成，改用跳过 pyc 编译；pyc 字节码与运行期测试无关，仅为提速，未改变安装的包内容/哈希）。
- **观察（不阻塞安装）**：`pip-api==0.0.35` 依赖未在 lock 中固定的 `pip`。容器安装时因镜像已自带 `pip 25.0.1` 显示 `Requirement already satisfied: pip`，故 `--require-hashes` 通过；若用 `pip download` 交叉下载 lock 且不加 `--no-deps`，会因 `pip` 未 pin 而报 `In --require-hashes mode, all requirements must have their versions pinned with ==` 失败。若未来改为全新无 pip 的构建环境，需在 lock/流程中处理该依赖或下载时使用 `--no-deps`。
- **系统库与 apt（容器内临时安装）**：安装 Python 包后未装系统库时，`psycopg`（纯 Python 包装，需 libpq）导入报 `ImportError: no pq wrapper available ... libpq library not found`，`weasyprint` 导入报 `OSError: cannot load library 'libgobject-2.0-0'`。随后在容器内执行（宿主未安装任何 apt 包）：

```bash
docker exec -e QEMU_CPU=cortex-a76 r10-arm64 sh -c \
  'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
   libpq5 libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libgdk-pixbuf-2.0-0'
```

  返回 0（安装 `libpq5 17.12-0+deb13u1`、`libpango-1.0-0/libpangoft2-1.0-0 1.56.3-1`、`libharfbuzz-subset0 10.2.0-1+deb13u1`、`libgdk-pixbuf-2.0-0 2.42.12+dfsg-4+deb13u1` 及 glib/freetype/fontconfig 等传递依赖）。这些是目标 ARM64 部署时也必须准备的系统依赖。

### 9.3 导入与功能冒烟

- 41 个包/模块逐个导入：**41 OK / 0 failed**（含 `app.core.metrics`、`app.models`）；关键原生扩展均可用：`cryptography 50.0.2`、`pydantic-core`（经 pydantic 2.14.4）、`asyncpg 0.32.0`、`psycopg 3.3.9`、`psycopg2 2.9.13`、`grpcio 1.86.1`、`PIL 13.0.0`、`uvloop 0.23.0`、`grpc`、`weasyprint 70.0`、`playwright 1.61.0`（仅导入 Python API）。`python -m ruff --version` 返回 `ruff 0.17.6`（aarch64 二进制可执行）。
- `import app.main` 在 aarch64 容器内成功（39.92 s，无 DB/Redis 连接、不写生产数据）。
- 功能冒烟全部通过：`cryptography` Fernet 加解密往返；`pydantic` 校验成功/拒绝；`sqlalchemy` + 内存 sqlite `select 1`；`FastAPI` + `TestClient` `/ping`；`psycopg.pq.version()` = `170012`；`Pillow` 内存 PNG 编码；`WeasyPrint` 渲染 HTML→PDF（3153 字节，系统库生效）；`uvloop` 协程执行；`grpc` metadata；`playwright.sync_api` 导入。**Playwright 浏览器二进制未安装、未启动**。

### 9.4 安全单测子集（qemu）

命令（仓库只读、无缓存、临时 HOME/TMPDIR、未设置生产 DB URL）：

```bash
docker exec -e QEMU_CPU=cortex-a76 -e PYTHONPATH=/repo \
  -e PYTHONPYCACHEPREFIX=/pycache -e PYTHONDONTWRITEBYTECODE=1 \
  -e HOME=/tmp/home -e TMPDIR=/tmp r10-arm64 \
  python -m pytest -p no:cacheprovider \
    /repo/tests/architecture /repo/tests/core/test_metrics.py \
    /repo/tests/scripts/test_dependencies_lock.py -q
```

结果：`1 failed, 89 passed in 635.56s (0:10:35)`。

- 失败用例：`tests/scripts/test_dependencies_lock.py::test_check_script_passes_on_repository_environment`。`check-deps-lock.sh` 返回 0 且全部 lock 校验通过，但在 ARM64 宿主上正确输出 `supported environment: cp312-linux-aarch64`，而该用例硬编码断言 `supported environment: cp312-linux-x86_64`。这是**测试对 x86_64 primary 宿主的可移植性假设**，不是锁或运行时失败。该断言已后续改为平台无关正则（允许已支持的 4 个环境 id），并在 x86_64 下回归通过；清理 QEMU 后未在 ARM64 容器重跑该单测。
- 其余 89 个测试通过（架构分层、模型索引、指标单测、依赖锁离线守卫）。qemu 下导入与子进程开销较高，未跑全量测试套件；未跑任何需要真实 DB/Redis/Playwright 浏览器/设备/生产服务的测试。

### 9.5 仍未覆盖 / 残留风险

- macOS arm64、Windows x64 无法在本机模拟，仍仅为 wheel 元数据/跨平台 pip 解析证明，未做运行期验收；本轮只补齐了 **Linux arm64 用户态运行期证据**。
- 完整 Python 测试套件、前端构建/Playwright 浏览器（需 `playwright install` 与浏览器系统库）、SIP 协议栈/真机设备、MySQL/PostgreSQL/Redis 连接均未在 ARM64 容器内执行；`weasyprint` 仅用临时 apt 最小库验证了 PDF 生成，未验证全部字体/复杂排版。
- 安装验证依赖离线 wheelhouse（经 `requirements.hashes.json` 校验的既有缓存）；该 wheelhouse 未入库、未验证目标机直接联网安装速度，仅证明锁文件与 aarch64 wheel 可完整安装。
- `pip-api`→`pip` 未 pin 的 lock 结构问题（见 §9.2）建议后续评估在 lock 中显式 pin `pip` 或规范安装命令。

### 9.6 清理证明（测试后已执行）

```text
docker rm -f r10-arm64                 # 容器已删除
docker rmi python:3.12-slim            # 仅本轮拉取的 arm64 镜像删除（image ID 5b5fe805d367）
rm -rf /tmp/opencode/r10-arm64*        # 临时 wheelhouse/日志/pycache 全部删除
rm -rf /tmp/opencode/qemu-arm64
rm -f /usr/bin/qemu-aarch64-static
echo -1 > /proc/sys/fs/binfmt_misc/qemu-aarch64
```

- 清理后 `cat /proc/sys/fs/binfmt_misc/qemu-aarch64` 为 `No such file or directory`；`/usr/bin/qemu-aarch64-static` 不存在；`/tmp/opencode` 无 `r10-arm64*`/`qemu-arm64` 残留；本地既有 `python:3.12-alpine` 未动。
- 清理后 `docker run --rm --platform linux/arm64 alpine:latest uname -m` 返回 `exec /bin/uname: exec format error`（退出 255），确认 binfmt/QEMU 未遗留注册。
- 未对仓库执行 `git add/commit`；未重启宿主 systemd 服务，未触碰 SipManager/soak/lease 或生产 DB/Redis 数据。本轮仅改本文档，其他并发修改文件非本子任务改动。
