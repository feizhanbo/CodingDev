# 自然语言研发首轮实施记录

本轮基于 framework 的 4dd896b 和工作区已有的工作台修复。保持功能开关默认关闭。启动方法和接口参数见 [工作台说明](workbench.md)，发布目标见 [开发计划](natural-language-agent-plan.md)。

## 已实施范围

| 阶段 | 首轮结果 |
|---|---|
| P0 | 修改前运行工作台 14 项测试，全部通过，耗时 17.52 秒。保留原有手填、基准评测及计算器自检。 |
| P1 | 独立 Pydantic 契约与 JSON 请求。真实模型初筛的五条输入分别识别为 explain、unclear、test、unsupported、feature。仅为开发冒烟。 |
| P2 | 会话有版本、文件锁和原子写入。追问、修改草稿、恢复、旧版本冲突和重复请求均有接口测试。 |
| P3 | 用户确认后进入 CUSTOM 执行流程，模型不选择题号。限制 test 意图的代码工具只写 tests 下新增测试模块。 |
| P4 | 首版采用有界只读源码检索，无执行工具，回答附文件与行号。实测订单分页引用 API、服务和仓储层。 |
| P5 | 增加对话、澄清、草稿编辑和关联任务跳转。保留原执行事件和 Diff 视图。 |
| P6 | 定向回归及真实模型抽样。完整分类集、多轮集、问答集及多任务重复对照尚待执行。 |

## 金额区间试验

- 输入约定为 GET /orders 按 total_amount 做闭区间筛选，参数 min_amount 和 max_amount 允许单边、负数和浮点数。先筛选再分页，反向区间返回 400。要求增加接口测试。
- 基线独立检查通过 1/9，只有无筛选请求通过。检查放在 scripts/intake_checks，模型工作区不包含此目录。
- run_632ddd9e 从模糊指令开始，补充需求、刷新并确认后进入运行。执行时模型连续三次输出解析失败。随后将重试格式提示与恢复日志校验统一。
- run_2de73086 的验证快照独立检查通过 9/9。运行时报告 completed，已有测试 67 项通过，但未新增测试。复查发现“新增接口测试”未触发现有校验。修复后将新增测试要求单列，并区分“存在新增测试”和“特定业务场景已验证”。

## 限制

只读检索目前只覆盖 ShopFlow 的 app 目录和一级子目录内有限数量的 Python 文件。模型可能漏读相关代码、误解需求或生成无依据的假设。引用检查只证明位置存在。用户确认前应复核草稿。单会话不切换已明确的只读限制，改做研发请新建会话。存储面向本地可信环境，代码工具的路径限制不能替代操作系统隔离。当前会话没有跨设备同步、自动清理或全局费用控制。

## 最终复测

工作台提交的 CUSTOM-b035b537 对应 run_57ab5699。输入为完整中文金额筛选需求，无题号。需求识别 1 次请求，执行 21 次请求，18 步完成。首次新增测试中 6 项因仓储参数不匹配失败，随后模型修改代码并通过 74 项测试。最终验证分别记录原有测试 67 项和新增测试 7 项通过。在 verification 快照上运行独立检查，9 项通过。浏览器核对关联任务、最终 Diff 和计量。独立检查没有回填预置题的隐藏验收字段。

定向回归通过 128 项。复现时在 devpilot 目录中执行以下命令。

```sh
.venv/bin/python -m pytest -q tests/test_intake.py tests/verification tests/runtime/test_context_builder.py tests/runtime/test_request_budget.py tests/runtime/test_graph_resume.py tests/runtime/test_graph_recovery_projection.py tests/tools/test_code_tools.py tests/tools/test_patch_atomicity.py tests/llm tests/test_web_workbench.py
```

前端 npm run build 和变更 Python 文件 Ruff 检查均通过。已在 Chromium 中验证只读分页问答、追问、编辑后保存为第二版、刷新恢复、确认执行和完成后的 Diff。本轮未跑全量测试。上述三次运行含不同代码版本，不作为成功率统计。
