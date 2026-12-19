# Skills 独立管理层详细设计

**原始设计。** 当前实现与限制见[使用指南](usage.md)。 基线为 self-runtime 的 6af9ac1。模块路径相对 devpilot/devpilot/。开发顺序和发布标准见[开发计划](README.md)。

## 1. 架构与责任

现有 application/bootstrap.py 组装 DeveloperAgent、ContextBuilder、ToolRegistry 和 CustomAgentRunner。Runner 构建上下文、调用 Agent、执行工具并决定何时验证。将技能管理器也放在装配入口，作为 Runner 的依赖。它不持有模型客户端、工具执行器或验证器。

```text
CLI / Web worker / EvalRunner
            │ 任务 + 操作者选项
            ▼
application/bootstrap ─── 创建 SkillManager
            │                  ├─ Loader → Registry
            ▼                  └─ Selector → Policy
CustomAgentRunner ── prepare(task, options) ──► SkillSession
    │                                              │
    ├─ ContextBuilder ◄── 阶段文本、工具视图 ───────┤
    ├─ DeveloperAgent.decide → 原 AgentDecision     │
    ├─ ToolRegistry.execute ◄── 当前有效权限 ───────┘
    ├─ TaskVerifier → 可信快照、Diff、测试
    └─ Checkpoint / Trace / Result → Eval / Workbench
```

保持 action、plan_update、finish 三种决策。技能建议操作顺序，不能代替 Agent 提交动作，不能要求跳过验证或直接写入 completed。首次实现只支持一个主技能。探索、写测试和失败修复作为主技能的章节复用现有工具。

|拟新增文件|职责和最小接口|
|---|---|
|skills/models.py|冻结的 SkillMeta、SkillOptions、Selection、SkillSession、SkillBlock。集合用 tuple 或 frozenset，避免冻结对象内部仍可写。|
|skills/loader.py|`discover() -> tuple[SkillMeta, ...]` 只解析索引和头部，`load(meta) -> SkillDocument` 读取并校验命中正文。|
|skills/registry.py|`build(metadata, canonical_tools) -> SkillRegistry`，按名称唯一索引。重复定义使整批构建失败，禁止后加载覆盖。|
|skills/selector.py|`select(task, options, catalog) -> Selection`，纯函数。输出命中名称、分数、原因码和规则版本。|
|skills/policy.py|`resolve(meta, available, operator_limit) -> frozenset[str]`，计算运行期最大工具集合。|
|skills/manager.py|`prepare(task, options, available) -> SkillSession`，`render(session, phase, repair_required, remaining_chars) -> SkillBlock`，`restore(binding, available) -> SkillSession`。|
|skills/builtin/<name>/SKILL.md|内置资源。首批为 bug-fix、feature-development、performance-optimization。|

管理器接受领域任务与规范工具名集合，返回数据对象。禁止反向导入 CLI、Web、Runner、EvalRunner 或隐藏测试模块。每次 run 创建独立会话，不在全局对象保存 current_skill。

## 2. SKILL.md 协议 v1

以下是可用于实现加载器测试的完整示例。采用项目自定义 YAML 头部与 Markdown 章节。暂不承诺兼容第三方技能格式。

```markdown
---
schema_version: 1
name: bug-fix
version: "1.0.0"
description: 定位并修复现有行为偏差，增加针对性回归测试。
triggers: ["修复", "回归", "错误", "fix", "regression", "incorrect"]
allowed_tools:
  - repo.list_files
  - repo.search_code
  - repo.read_file
  - code.apply_patch
  - code.create_file
  - test.run
  - git.diff
required_tools: [repo.read_file, code.apply_patch, test.run]
---
## common
保留已有接口契约。根据可复现现象判断根因，区分实现错误与环境错误。

## exploring
查找入口、调用链与既有测试，记录预期行为和观察到的行为。

## planning
给出最小变更范围、回归用例和验证方法。

## implementing
优先复现问题，再做最小修复。不要覆盖原有受保护的测试。

## repair
读取最近一次失败断言和实际 Diff。若补丁上下文不匹配，先重新读取目标文件。

## verifying
检查差异和回归结果，列出尚无证据的验收项。
```

**元数据规则**：UTF-8，单个文件建议不超过 32 KiB，头部不超过 4 KiB。schema_version 仅接受整数 1。name 使用小写字母开头的短横线分词，最长 64 字符，必须等于目录名。version 使用三段非负整数，禁止前导零。description 必须非空。triggers 为 1–20 个去重短语，每个 1–48 字符。工具数组必须非空、无重复、使用注册表规范名，required_tools 是 allowed_tools 的子集。

使用受限安全 YAML 解析，拒绝重复键、未知字段、对象标签、别名、嵌套映射和多文档输入。正文以二级标题划分，common 必填且非空，其余章节可选，重复与未知章节均报错。除示例外允许 understanding。正文按纯文本处理，禁止执行脚本、解析模板、展开环境变量或自动抓取链接。

**资源边界**：从已安装的 devpilot 包通过 importlib.resources 读取内置目录，固定资源清单，外部输入只能选名称。禁止从候选仓库、上传路径、任务 metadata 或当前目录发现技能。开发目录拒绝符号链接与目录联接。构建期进行全量 validate，运行期读取目录元数据，选中后一次性读取正文并冻结。对原文件字节计算 SHA-256；版本号相同但字节不同也视为变更。对整个目录的摘要按名称排序后对规范 JSON 清单计算。

## 3. 选择与配置

拟新增配置 DEVPILOT_SKILL_MODE，默认 off。DEVPILOT_SKILL_NAME 仅在 manual 下使用。DEVPILOT_SKILL_MAX_CHARS 建议默认 2400。CLI 和工作台传入完整选择选项时替代环境默认值，宿主的强制禁用及工具限制始终优先。任务文本不能设置运行配置。

|模式|行为|错误处理|
|---|---|---|
|off|直接走原逻辑，零技能 I/O|不受损坏目录影响|
|manual|按名称精确加载一个技能|缺名、未知技能、缺必需工具均在模型调用前拒绝|
|auto|只按任务标题和描述匹配|无命中或低置信时明确弃选。目录损坏、已选资源失效或权限冲突时报错，不静默扩大权限。|
|resume|从检查点恢复原绑定|不接受覆盖选项，绝不重新匹配|

建议 CLI 用法为 `devpilot skills list`、`devpilot skills show bug-fix`、`devpilot skills validate`、`devpilot run issue.yaml --skill bug-fix`、`devpilot eval DEV-002 --skill-mode auto`。单独传 --skill 等价于 manual。与 off、auto 同传报用法错误。Fake 默认 off，允许显式开启来验证流程，结果始终标记 smoke。

**首版自动路由**：对输入和触发词做 Unicode NFKC 与 casefold，合并空白。英文按单词或连续词组命中，中文按连续短语命中。同一字段内重叠词取最长，等长时按位置和名称排序。每个触发词只计一次，标题命中计 3 分，仅描述命中计 1 分。最高至少 3 分且比第二名高至少 2 分才启用，单候选的第二名视为 0。并列或分差不足记录 ambiguous，低于阈值记录 low_score。首版不调用模型做路由。

例如标题“修复重复扣款”命中 bug-fix 的“修复”，其他技能零分，得到 3 分并选中。若标题同时含有性能技能的“优化”且两者各得 3 分，则弃选并提示手动指定。禁止利用题号、隐藏测试路径或评测结果增加分数。冻结触发词与规则版本后再进行实验。

## 4. 运行链路与强制约束

1. **装配**。在 application/bootstrap.py 注册工具后创建管理器。Runner._run 在分配 run_id 后、第一次检查点与模型请求前准备会话，加载耗时纳入原运行期限。显式加载失败也要落地失败结果。EvalRunner.run_all 必须逐题选择。
2. **工具策略**。有效集合等于注册工具、宿主允许集合、技能 allowed_tools 三者交集。缺 required_tools 时拒绝启动。off 和弃选保留宿主限制。模型可见工具、DeveloperAgent 的工具名校验与执行入口使用相同视图。不要原地删改共享注册表。
3. **执行授权**。在 tools/registry.py 的实际 execute 入口先解析别名，再比对规范名，拒绝时返回结构化失败，不调用工具。拒绝计入现有步数及循环保护，记录 skill_tool_denied。技能无法放开 PathGuard、受保护文件、测试参数或已有超时限制。Verifier 的可信检查由独立内部调用路径执行，Agent 不能通过参数自称内部调用者。
4. **渐进注入**。runtime/custom/context.py 先按现有逻辑构建并压缩基础消息，计入 _SCHEMA_HINT 预留。可用量取配置上限和剩余字符的较小值，不能为技能挤掉基础证据。用一个明确标注的指导块追加到任务指导区域，计入标题与分隔符，避免伪装成系统权限指令。
5. **阶段选择**。understanding、exploring、planning、implementing、verifying 各取同名章节。repair_required 为真时优先 repair，缺失则用当前阶段。completed、failed 不再渲染。每轮从空块重建，禁止逐轮累积。先尝试 common 与目标章节，再尝试目标章节、仅 common、无注入。整段取舍，禁止截断约束。降级时继续执行同一工具限制。基础上下文本身超限仍抛原 ContextBudgetExceeded。
6. **交付**。技能提供建议，finish 仍进入 TaskVerifier。Runtime 完成、Eval PASS、逐条覆盖三种状态保持独立。不得读取隐藏用例生成提示，不得让技能声明成为验收证据。性能指标继续通过独立测试报告确认。

## 5. 持久化、恢复与 Web 契约

建议新增一份可序列化的 SkillBinding，供结果、检查点和评测复用。下表列出需要持久化的数据。

|字段组|内容|用途|
|---|---|---|
|选择|mode、name、version、reason、selector_version、score|解释显式选择、自动命中或弃选|
|完整性|content_sha256、catalog_sha256、policy_version、binding_sha256|识别版本、规则与正文变化|
|授权与预算|effective_tools 排序列表、max_chars、已消耗字符、拒绝与降级次数|恢复相同限制并核算开销|
|来源|builtin、配置来源、技能协议版本|排查环境和包版本差异|

binding_sha256 对规范序列化的不可变选择、内容、授权与预算上限求摘要，排除自身及动态计数。动态计数跟随检查点原子保存。不要保存模型密钥、完整提示、任意宿主路径或隐藏测试内容。skill_selected、skill_abstained、skill_rendered、skill_tool_denied、skill_restore_rejected 事件复用现有 Trace 与回调，关联 run_id、step、phase。按实际发出的请求核算字符，重试单独计数。

当前 runtime/custom/recovery.py 的 runtime_identity 覆盖 Python 源码，不能捕获 Markdown 变化。建议将新写入的检查点升级到 schema 2，显式包含绑定。读取历史结果时缺字段标为“历史未知”。旧 schema 1 的检查点只能按原验证规则、原软件版本恢复，不绕过身份校验。新运行使用 off 时也不能借机移除旧任务的限制。

恢复时先获取原 RunLock，保留现有阶段、期限、身份、工作区和 trusted 清单校验。再重算绑定并核对已选正文、版本、策略和有效工具集合，任一变化拒绝恢复。目录中未选技能单独变化只记录提示，除非改变了原绑定；已弃选的任务继续弃选。不得重新给予预算或重新路由。Web 仍只允许符合条件的真实自定义任务在 ready、llm_inflight 申请恢复。模型中断重试可能重复计费。

**拟新增 API**：GET /api/skills 只返回名称、版本、用途和可用状态。POST /api/jobs 可选 skill 对象，字段为 mode 和 name。缺省沿用服务端配置。非法组合返回 400，排队期间绑定变化则 worker 在模型调用前以 skill_binding_changed 结束。现有 POST /api/jobs/{job_id}/resume 拒绝技能覆盖参数。详情展示历史绑定与实际注入次数，禁止用当前目录替换历史信息。

## 6. 最低测试矩阵

|编号|输入或故障|可自动断言的结果|
|---|---|---|
|T01|off 且技能目录不可读|消息与原基线一致，未访问目录|
|T02|头部重复键、未知工具或伪造目录|validate 非零退出；manual 无模型调用|
|T03|自动路由平分、无匹配、正文重复关键词|稳定弃选；重复文本不能刷分|
|T04|通过别名调用被禁用工具|拒绝并留痕，工具实现调用次数为零|
|T05|repair_required 且只剩少量字符|保留失败断言和保护反馈，指导块整段降级，权限不变|
|T06|两次任务共享注册表，分别选不同技能|第二次没有第一次的权限、正文或计数|
|T07|同版本改正文、收紧权限、调大预算后恢复|拒绝并保留原检查点，无新模型请求|
|T08|仅未选择技能变化，原任务可安全恢复|不重选，原请求计数、有效权限和剩余期限保持|
|T09|工具或验证执行中发生中断|拒绝自动重放，明确显示原因|
|T10|技能建议完成但隐藏测试失败|真实 Eval 不得 PASS，技能本身不增加任何覆盖项|
|T11|安装 wheel 后从空目录启动|list、validate、显式加载与源码运行结果一致|
|T12|切换历史任务时返回旧异步请求|技能摘要仅绑定原 job_id 和 run_id|
|T13|Web 入队后正文发生变化|worker 拒绝执行，无模型请求|
|T14|自定义需求与技能指令冲突|任务约束保留；工具授权与验证规则不变化|

首个开发切片建议先完成 T01、T02、T04、T05、T07、T11，再补齐完整矩阵。只读审查、技能交易市场、第三方脚本、模型自动生成技能和多技能编排均需后续独立设计。
