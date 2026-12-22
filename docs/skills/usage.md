# DevPilot 内置技能使用与验收记录

**发布决定为默认关闭，允许显式试用。** 已验证选择、提示注入、工具限制和恢复流程。尚无真实模型的配对结果，不能据此判断修复成功率或费用变化。

## framework 集成

以 `f93784d` 为关闭模式的回归基线。LangGraph 在构建上下文时加入技能说明，每次模型请求分别计数。恢复时从图检查点读取原绑定并核对请求记录。独立验收仍使用原始工具集。工作台经典任务可直接选技能，自然语言会话使用服务端默认配置。

## 本地试用

在仓库根目录执行以下命令。Fake 使用脚本模型，无需 API 密钥。

```bash
cd devpilot
uv sync --frozen
uv run --frozen devpilot skills validate
uv run --frozen devpilot skills list
uv run --frozen devpilot skills show bug-fix --body
uv run --frozen devpilot run devpilot/evals/issues/DEV-001.yaml --fake --skill bug-fix
uv run --frozen devpilot eval DEV-003 --fake --skill-mode auto
uv run --frozen devpilot eval DEV-003 --fake --skill-mode off
```

用 `uv run --frozen devpilot inspect RUN_ID` 查看对应运行，替换末尾的运行 ID。工作台在新任务输入区选择模式，打开历史任务可查看当时实际使用的技能。刷新或重新选择不会改写历史。接口使用 `GET /api/skills` 查看目录，向 `POST /api/jobs` 的任务体加入 `"skill":{"mode":"manual","name":"bug-fix"}` 即可指定。恢复接口不接受技能覆盖。

|选择|行为|
|---|---|
|off|运行时跳过技能目录，保留宿主工具限制。工作台仍可单独查询目录。|
|manual|用 `--skill NAME` 指定一项。修复缺陷选 `bug-fix`，开发功能选 `feature-development`，性能优化选 `performance-optimization`。|
|auto|只读取公开标题和描述，不调用额外模型。NFKC 规范化并折叠大小写，标题每个不同触发词计 3 分，描述新增词计 1 分。最高分不足 3 或领先不足 2 分时弃选。|

### 配置和故障处理

参考 [环境变量示例](../../devpilot/.env.example)。显式 CLI 选择覆盖环境中的模式和名称，Fake 和工作台自检未显式指定时关闭。

- `DEVPILOT_SKILL_MODE` 默认 off。仅 manual 必须同时配置 `DEVPILOT_SKILL_NAME`。例如把 auto 和名称一起传入会报参数错误。名称不存在时先用 list 核对，运行会在首次模型调用前失败。
- `DEVPILOT_SKILL_MAX_CHARS` 默认 2400，范围 0–32768。预算不足时尝试只保留阶段指导或公共指导，再不足则跳过。修复阶段优先使用 repair。字符数不代表 token 数，设为 0 仍保留工具限制。
- `DEVPILOT_SKILL_OPERATOR_TOOLS` 可设为规范工具名的 JSON 数组。执行权限取已注册工具、宿主允许范围和所选技能允许范围的交集，别名不能绕过。缺少必需工具时报错。独立验证继续使用可信测试。
- 停用时将默认模式改为 off，清除名称并重启相关服务。需要阻止显式启用时再设 `DEVPILOT_SKILLS_ENABLED=false`。此时原技能任务也不能恢复。保留原产物，在兼容环境中恢复或创建新任务。

### 查证与恢复

在运行目录的 `result.json`、`checkpoint.json` 和评测的 `eval_result.json` 中核对 `skill.binding` 的请求模式、选择原因、版本、正文摘要、有效工具与字符上限。用 `skill.binding_sha256` 核对绑定，目录摘要单独保留。技能计数 `injections`、`characters`、`reductions`、`denials` 分别表示注入次数、累计字符、降级次数和工具拒绝次数。

在 `trace.jsonl` 搜索 `skill_selected`、`skill_abstained`、`skill_rendered` 和 `skill_restored`。选择成功不保证实际注入，Runtime 完成也不保证隐藏测试通过。业务结果查看独立验收状态、候选摘要和逐条覆盖证据。

排队后绑定改变会触发 `skill_binding_changed`。新检查点使用 schema 2，恢复时沿用原选择和剩余预算，不重新路由。仅未选技能发生变化不改变绑定。已选正文、版本、有效权限、字符上限或运行身份变化时拒绝恢复。旧结果仍可查看，schema 1 检查点应在原软件环境中恢复。模型调用中断后重试可能重复计费。

### 增加内置技能

在 [builtin](../../devpilot/devpilot/skills/builtin/) 中按名称建立目录，参考 [bug-fix](../../devpilot/devpilot/skills/builtin/bug-fix/SKILL.md) 和[格式协议](design.md)编写 SKILL.md。正文修改时更新版本。核对触发词、阶段章节、允许和必需工具，加入正例、冲突和弃选测试。运行 validate、技能测试和 wheel 包外检查后再分发。当前只加载随包审查的文本，不支持外部安装、脚本或多技能叠加。

## 离线验收

以下为移植前的历史数据。基线为 self-runtime 的 6af9ac1，Linux、Python 3.12.14、uv 0.13.9，devpilot/uv.lock 的 SHA-256 为 `7cdb4fc3faba8ae272a21d7732284b3ce37b713caceda25be124e48566882f90`。关闭模式的[基线测试](../../devpilot/tests/skills/test_baseline.py)固定首轮消息摘要、7 次工具操作和结束决策，核对 8 个注册工具、验证结果与最终补丁摘要。

本次 Linux 全量回归中 DevPilot 554 项通过，4 项 PowerShell 和 1 项 Windows 专属测试跳过，另有 1 条 TestRun 收集警告。ShopFlow 67 项通过。两个项目的 Ruff、工作台构建、wheel 包外安装和 CLI 资源校验通过。技能专项测试 20 项通过，已包含在 DevPilot 总数中。

在 devpilot 下运行 `uv run --frozen pytest tests/skills/test_selector.py -qs` 可复核[冻结样本](../../devpilot/tests/skills/routing.tsv)。开发集 28/28，留出集如下。

|预期 ＼ 实际|缺陷|功能|性能|弃选|
|---|---:|---:|---:|---:|
|缺陷|2|0|0|1|
|功能|0|2|0|1|
|性能|0|0|2|1|
|应弃选|0|0|0|3|

留出集 9/12 正确，6 次弃选中 3 次漏选，分别为 “Retry fails on timeout”、“Create avatar endpoint” 和 “Speed up cache warmup”。样本量有限，仅反映标题路由。工作台已用 Fake 验证手动、自动、关闭、刷新与历史切换。8 道基准题参考解检查通过，仅用于核对数据集。完整复核命令见[交付检查](README.md#四交付检查与回退)。

## 真实模型对照实验

本次没有可用模型凭据，初筛已运行 0/9，正式实验已运行 0/72。以下脚本只生成清单和分析本地文件，不会启动模型。先在仓库根目录初始化初筛。

```bash
mkdir -p runs
python scripts/compare_skills.py runs/pilot.json --init pilot
```

1. 按[评测协议](README.md#三评测协议)记录代码、模型、采样、解释器、基线、预算和费用上限。初筛顺序为 DEV-001、DEV-002、DEV-005，手动组分别预选功能、缺陷、性能。每题每组独立运行。
2. 仅在获准使用真实模型后，在 devpilot 下执行例如 `uv run --frozen devpilot eval DEV-002 --skill bug-fix --test-python ../shopflow-order-service/.venv/bin/python`。其余两组将 `--skill bug-fix` 分别替换为 `--skill-mode off` 和 `--skill-mode auto`。测试解释器需已安装目标项目依赖。
3. 在清单每个对应项将 path 填为相对清单目录的 eval_result.json 路径，保留整个运行目录，包括检查点、可信清单、结果、请求、轨迹与补丁。未运行保留 null。禁止用 Fake、参考解或重复运行 ID 补位。
4. 在根目录执行 `python scripts/compare_skills.py runs/pilot.json --output runs/pilot-report`。输出目录须为新目录。runs.csv 索引逐题证据，summary.json 给出计划与有效分母、配对变化和用量，report.md 给出门槛判断。缺失 token 保留未知。初筛复核成本后用 `--init formal` 和独立的 formal.json 建立 72 项正式清单，不能混入初筛记录。
5. 正式实验须全部可判定，自动组较关闭组至少多通过 2 项、无整题退化、配对 token 中位增幅不超过 15%，才考虑扩大试用。仍需人工检查授权、证据、恢复和关闭模式回归。报告不会修改默认配置。
