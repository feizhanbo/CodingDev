# 持续研发工作台 · 本地验证记录

本次基于 framework 的 3eab199 开发。在 Linux、Python 3.12、Git 和 Chromium 环境验证。当前定位为单用户可信项目试用。安装与操作见 [工作台指南](workbench.md)，设计目标见 [阶段计划](current-stage.md)。计划中的发布目标与下面记录的实测结果分开使用。

## 已落地的设计

- 后端业务层 application/threads.py 负责对话、版本起点、人工验收和恢复。保留现有 Intake 图、RuntimePort 和 LangGraph。恢复中断仍使用原运行的检查点。后续需求从选择的已接受代码创建独立运行。
- persistence/threads.py 以每个会话一条 JSON 聚合记录保存业务历史，SQLite 中另有确认、派发和取消记录。确认、绑定会话和持久任务创建使用同一事务。旧文件经过一次性导入，旧任务和评测仍从原文件读取。服务端按会话锁和 revision 防止覆盖，Worker 用 launch_id 领取。默认单槽，最多两个自然语言任务，经典任务继续独占。多进程配额检查遇到竞争时限时等待。
- workspace/versions.py 保存过滤后的文件内容。草稿生成时固定初始版本，后续从受管版本复制。运行完成保存验证报告摘要，审查时校验报告、任务、基线和候选，再回放补丁。未通过、拒绝或中断的任务不更新版本。用户可选择已接受的历史版本继续。相同基线的其他已完成会话修改同一路径时提示比较，不提供自动合并。
- Web 工作台支持标题检索、分页、独立链接、重命名、归档、历史交付、停止、逐条核验、恢复和补丁下载。未关闭上一任务时，不能对该会话提交下一轮需求。窗口间可独立讨论。模型上下文由本轮对话、相关 Python 文件名和选中版本的验收历史组成，具体源码由只读检索或运行工具加载。

## 自动化

| 检查 | 本次结果 |
|---|---|
| 改动前 DevPilot | 645 通过，5 跳过，2 失败。两个重试测试在没有上下文构造器时抛 AttributeError |
| 改动后 DevPilot 全量 | 654 通过，5 跳过。重试在无构造器时保留原请求。全量运行后追加的报告摘要、交付包与 UI 提示单独复测 |
| ShopFlow 原项目 | 67 通过 |
| 真实子进程与本地模拟模型 | 20 组双 Worker 均通过。检查重复提交、执行时间重叠、两份补丁分别含有本会话测试，且不含另一会话的测试 |
| 浏览器 | 无头 Chromium 从录入、确认、测试、验收到新浏览器上下文搜索历史、刷新、下载补丁和追加第二轮草稿通过 |
| 前端和静态检查 | npm ci、npm run build，Python 修改范围 Ruff 通过 |

复测命令如下，先按工作台指南安装锁定依赖并构建前端。离线脚本使用回环接口和模拟响应，不需要模型凭据。浏览器脚本使用已安装 Playwright 的 Python 和本机 Chromium。

```sh
(cd shopflow-order-service && .venv/bin/python -m pytest -q)
(cd devpilot && .venv/bin/python -m pytest -q)
(cd devpilot && .venv/bin/python -m pytest -q tests/test_continuous.py tests/test_intake.py tests/test_web_workbench.py tests/runtime/test_model_ledger.py tests/runtime/test_model_reconciliation.py)
(cd devpilot && .venv/bin/python ../scripts/check_thread_workers.py --pairs 20)
CHROMIUM=/usr/bin/chromium python scripts/check_threads_ui.py
```

## 真实模型抽样

模型为 deepseek-v4-flash，通过本地限额转发到官方 OpenAI 兼容接口。所有样例合计 46 次请求，响应 usage 共 170,416 Token，未核对账单。含首次失败后的复测，执行时使用阶段开发中的不同版本。未将凭据、模型转发服务、用户运行目录或原始 Trace 纳入版本库。

| 样例 | Run | 结果 |
|---|---|---|
| 首次同时启动平均值和正数计数 | run_cace94e4 / run_149b54a1 | 一个任务在准备时发生 shared_capacity_busy，另一个任务通过。保留失败记录，随后修正配额锁竞争 |
| prices.py 增加 average | run_bf102888 | 1 项原有、3 项新增通过，独立检查空输入、普通输入与原有 total |
| prices.py 同时增加 count_positive | run_3893dfda | 1 项原有、6 项新增通过，独立检查空输入、混合输入以及另一窗口的函数未被引入。与上一行执行事件重叠约 16 秒 |
| 重建应用后在 average 会话追加 rounded_average | run_06e0dd50 | 4 项原有、4 项新增通过，独立检查保留上轮函数、舍入、空输入和版本隔离。累计补丁可回放 |
| ShopFlow 新增 GET /version | run_4df9eb01 | 67 项原有、1 项新增通过。在独立副本验证响应、原健康检查、动态修改应用名称和版本后返回正确值 |

上述真实模型试验由脚本提交测试任务、检查结果并调用审查接口。浏览器测试使用本地模型。重建应用模拟跨天恢复，没有等待自然日切换。诊断与独立检查并未计入预设题隐藏验收。最终报告校验、草稿冻结时点等后续改动仅做离线复测。

## 限制和下一步

1. 尚未按原计划对 90 条分类、10 组澄清、15 条问答、15 次动态任务和手填对照执行正式评测。第二个仓库是小型 Python 样例，尚未覆盖大型工程、跨模块缺陷和性能任务。此次数据不能推导长期成功率。
2. 本地单个配置项目，允许快照捕获未提交但可读取的文件。没有自动 Git 分支同步、强进程隔离、外部服务隔离或多用户权限。共享数据库、固定端口等须继续用单槽。程序不会把修改直接写回原仓库。
3. 以文件内容摘要为准，忽略可执行位等元信息。可导出增量和累计补丁及附带文件、测试和验收摘要的 ZIP，包内不含完整运行日志。业务语义仍需人工验收。预算上限按运行生效，本次试验的总量阈值属于独立测试设施。未提供长期全局费用控制、自动过期清理或跨设备同步。
4. 尚未验证 Windows、真实停电、全盘耗尽、长时间负载和全部恢复组合。启用前请先备份，运行目录不得公开。默认保持自然语言入口关闭和单执行槽。
