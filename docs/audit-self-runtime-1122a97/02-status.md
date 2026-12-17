# 02　自研 Runtime 开发现状

**结论：可用于本地工程实验、流程演示和确定性回归。尚无足够证据通过 V1 模型能力发布条件。** 本次基线为 `self-runtime@1122a97`，Linux，未引用 main 或 framework 的测试结果。审查以 DevPilot 为主，ShopFlow 作为目标仓库和评测基线，未审计其生产部署能力。

## 按设计书附录 D.1 计量

以下十项等权计数，仅衡量有多少发布条件得到支持。**6 项有工程证据，2 项部分满足，2 项模型能力待验。** 不能换算成模型成功率或剩余开发工时。路径和隐藏测试按文档整体的隔离承诺保守评估。

|条件|结论|依据及边界|
|---|---|---|
|ShopFlow 基线|有证据|67 项通过，按题重建缺陷起点和参考解，8 题通过。|
|八个工具|有证据|注册表与 tests/tools 下 repo、code、git、test、path_guard、patch_atomicity、integration 测试。|
|Sandbox|部分|直接文件工具有越界保护，工作区和宿主进程仍共享系统权限。|
|Runtime|有证据|步数、预算、重试、完成拒绝、恢复均有测试，复测通过。|
|DEV-001 稳定完成|待验|工作台记录 run_838bdb17 失败，未找到稳定成功序列。|
|DEV-002 至 005 至少三题成功|待验|工作台记录 run_1b7208b7 的 DEV-002 成功，缺同口径另外两题成功证据。未评测项不判失败。|
|Trace|有证据|有 JSONL、CLI inspect、页面历史回放和 trace 测试。能回看主要动作，不承诺复现模型采样。|
|Hidden Tests|部分|独立测试执行已验证，工具工作区外保存。无法据此保证同权限进程绝对不可读，且候选关联见 F02。|
|文档覆盖|有证据|运行、测试、Eval、架构和限制均有章节，准确性另见 01。|
|框架解耦|有证据|领域模型、工具和验证器不依赖 LangGraph。运行装配仍有具体实现依赖。|

## 实际执行链

代码路径相对 `devpilot/devpilot/`。

1. **输入和装配**。CLI run 用 `application/bootstrap.py` 读取 YAML，创建任务、模型客户端、工具表、工作区和 Runner。工作台的自定义任务由表单直接构造。普通 run 默认面向本地 ShopFlow，内置真实 eval 会替换成按题准备的 BenchmarkWorkspace。比较结果时须记录起点。
2. **决策和修复**。`runtime/custom/runner.py:267–357,530–682` 逐步构造上下文，处理计划、动作和结束意图。状态管理器记录失败、修复和累计重试，LoopGuard 检查循环；`llm/openai.py` 通过兼容 API 获取结构化 JSON。字符预算在上下文与请求端检查，无法直接代表模型实际成本。
3. **验收**。`verification/evidence.py:104–153` 对照受保护基线构造候选目录并导出差异。Verifier 分离原测试与新增测试。验证拒绝会反馈给 Agent，预算耗尽则停止。通过后普通运行可 completed。业务条件未绑定时可能仍为 uncovered。
4. **评测**。`evals/runner.py:128–178` 在真实模式结合运行状态、可信可见结果与隐藏结果。PASS、FAIL、ERROR、NOT_EVALUATED 应分别汇总。Fake 的 task_success 为空。自定义 Web 任务走普通运行，不能与预置任务隐藏通过率混算。
5. **恢复和观测**。`runtime/custom/recovery.py`、Runner 的 resume 校验身份、库存和阶段，持久化状态、结果、事件及检查点。工具或验证中断时拒绝自动重放。Web 服务通过任务文件和 PID 判断中断，未自动调用 CLI 恢复。
6. **工作台**。React 轮询 FastAPI，后端加锁后启动 worker。页面支持单任务、记录切换、事件游标、回放、Diff、DEV-001 三项 API 比较。预置任务失败也能做诊断对比。此层是本地演示工具，尚缺通用多任务对照评测。

## 本轮实测台账

|范围|操作与结果|
|---|---|
|DevPilot|在 devpilot 下按锁同步后运行 `uv run --frozen pytest -q -rs --tb=short`，516 通过，5 跳过。4 项依赖 PowerShell，1 项仅 Windows。1 个 TestRun 数据模型收集警告。|
|ShopFlow|在 shopflow-order-service 下 `uv run --frozen pytest -q`，67 通过。|
|静态检查|两个 Python 项目分别运行 `uv run --frozen ruff check .`。ShopFlow 通过，DevPilot 13 项违规，当前 CI 有阻断。|
|离线基准|根目录 `uv run --frozen --project devpilot python scripts/check_benchmark.py`，DEV-001 至 008 全过。每题先要求缺陷触发断言且无执行错误，再要求参考解隐藏和可见测试全过且无跳过。未启用 DEV-005 硬件性能门槛。|
|工作台后端|独立临时目录中使用 FastAPI TestClient，列出 8 题，提交 smoke，实际拉起 worker，轮询至 completed，返回 30 条事件、485 字符 Diff。|
|工作台前端|默认 npm 安装失败。复制原始前端文件到临时目录，保持锁文件与完整性校验，使用官方 npm 源替换下载域后生产构建通过。未做浏览器交互验收。|
|边界验证|临时 YAML 与模拟探针分别复现 F03、F01，见 03。未发送真实模型请求，历史样本来自 docs/workbench.md，未重放历史产物。|

**开发决策**。优先保障证据可靠和 CI 可运行，再争取真实任务通过。现有样本不足以比较模型或判断框架优劣。继续增加框架、Agent 数量或页面入口不能补足上述发布证据。

[一致性核对](01-consistency.md) · [后续工作](03-backlog.md)
