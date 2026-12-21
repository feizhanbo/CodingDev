# DevPilot · LangGraph 本地工作台

在仓库根目录启动。需要 Git、uv、Python 3.12 和 Node.js 22+。首次安装需要访问依赖仓库。

| 系统 | 首次或更新前端 | 后续启动 |
|---|---|---|
| Linux | `./workbench.sh --build` | `./workbench.sh` |
| Windows PowerShell | `.\workbench.ps1 -Build` | `.\workbench.ps1` |

访问 http://127.0.0.1:8765 。启动脚本同步 ShopFlow 和 DevPilot 的独立虚拟环境，前端由本机 API 提供。仅运行可信代码，本地测试进程没有操作系统级网络隔离。不要将端口暴露到公网。

## 首次使用

1. 先运行流程自检。Fake 模型修复内置计算器，可查看测试失败、自我修复、最终验证和 Diff。此流程不调用付费模型，也不计入业务题正确率。
2. 真实任务读取服务端环境变量或 `devpilot/.env`。配置 `DEVPILOT_API_KEY`、`DEVPILOT_MODEL` 和供应商要求的 `DEVPILOT_BASE_URL` 后重启服务。默认使用 LangChain，可将 `DEVPILOT_LLM_BACKEND` 设为 openai。执行真实任务和恢复中断的模型请求均可能计费。
3. DEV-001 至 008 走 EvalRunner，使用各题指定起始版本与隐藏测试。自定义需求走普通任务，默认目标为 ShopFlow。默认单槽。自然语言任务可排队，经典任务和评测仍独占执行。
4. 在历史记录中查看事件、验证、请求和差异。真实 DEV-001 完成后可在独立副本比较筛选、非法参数及默认查询行为。成功任务核验候选快照摘要，失败任务的比较只用于诊断。探针结果单独保存，不修改原始验收报告。

## 运行与恢复

页面通过 FastAPI 启动独立 Worker。普通运行和恢复调用应用层 RuntimePort，所有任务由 LangGraph 编排。未显式指定 DEVPILOT_TEST_PYTHON 时优先使用目标项目 .venv 虚拟环境的解释器入口，Linux 下请保留 .venv/bin/python 路径。开发时可从 devpilot 目录单独执行 `uv run --frozen python -m devpilot.web.server`。

默认目录为 devpilot/runs 和 devpilot/workspaces。保留运行目录、工作区和原环境。只有中断的真实自定义任务允许申请恢复。页面先检查 manifest、图存档、任务、阶段与预算，执行时还会校验依赖版本、源码指纹、工作区和操作回执。未确认的副作用不得自动重放。旧 Custom 历史仅可查看。更新源码前先结束进行中的任务。预置评测和自检需要重新执行。

## 离线回归

前端构建后，在 devpilot 目录运行 `uv run --frozen pytest -q tests/test_web_workbench.py`。业务探针测试需要先同步 ShopFlow 环境。测试包含 API 到独立 Worker 的自检和模拟中断恢复，无需密钥。

## 运行诊断

- 经典模式打开首页时自动选中正在执行的任务。带有 `?job=` 参数的链接保留指定历史记录。
- 综合评测同时考虑运行结果和验收证据。即使隐藏测试通过，超出步数预算的运行仍可能失败。
- 缺少最终 Diff 的失败任务使用当前隔离工作区与受信基线生成临时诊断差异。该视图会随工作区变化，不写入交付产物。
- 部分请求缺少用量时，仅汇总有记录的 Token 并显示覆盖次数。该数值不能当作完整账单。
- 对官方 api.deepseek.com 的 deepseek-v4 系列，两个模型适配器均关闭思考模式，给 JSON 决策保留输出预算。

## 自然语言研发（试用）

在 devpilot/.env 设置 `DEVPILOT_NL_ENABLED=true`，重启工作台并重新构建前端。Linux 可用 `DEVPILOT_NL_ENABLED=true ./workbench.sh --build`。默认关闭，设为 false 并重启可恢复经典入口。原有任务、评测和自检继续使用同一执行队列。

1. 在“自然语言研发”输入需求，无需题号。例：“给订单列表加金额范围过滤，按 total_amount 计算，含上下限，允许单边，反向区间返回 400，先过滤再分页，保留原行为并新增测试。”
2. 根据追问补充信息，检查草稿中的验收条件和假设。编辑后先保存，只有点击“确认并启动研发”才创建 CUSTOM 任务。会话内出现明确只读限制时，另开会话再提交修改。每轮需求最多 8 次输入，超过 3 轮澄清后可手填或在同一会话点击“开始新一轮需求”。
3. 问答示例为“只解释订单列表在哪里分页”。系统按文件名和关键词从受控项目文件中选取有界 Python 片段，发送到配置的模型，不执行仓库命令。返回文件及行号，仅校验引用范围，结论仍需审阅。
4. 同一浏览器标签页通过 sessionStorage 恢复最近会话，选择自然语言运行可读取其关联会话。独立浏览器可搜索标题或打开 ?thread=会话ID。会话和自然语言任务保存在 runs_root/workbench.sqlite3，代码快照在 runs_root/versions。按本地敏感数据管理。不要输入凭据，使用前确认允许将需求和相关代码发送给供应商。识别和只读回答独立使用 OpenAI 兼容 JSON API，执行阶段沿用所选适配器，各阶段分别计量。
5. 会话接口前缀为 /api/conversations。POST 创建传 message、key，GET /{id} 查看，POST /{id}/messages 传 revision、message，PATCH /{id}/draft 传 revision、draft，POST /{id}/execute 传 revision、key。key 使用 UUID。重复执行使用原 key，版本冲突先重新读取。请求失败不自动重放，启动状态不明时先检查运行记录。

### 从验收到下一轮

- 第一份开发草稿生成时固定项目文件版本。默认项目来自服务端 DEVPILOT_BASE_REPO。可通过 [可信项目清单](projects.md) 配置其他仓库及各自的测试解释器，并直接在会话窗口切换。启动前如检测到外部改动，请核对变化路径再决定是否继续使用会话版本。仅支持已安装依赖的可信 Python/pytest 项目。预设题始终使用内置起始代码。
- 运行完成后点击“查看关联任务与差异”。先核对测试、Diff 和实际业务表现。逐条勾选验收条件并记录依据，点击“接受版本并继续”。未通过或不希望采用时点“未采纳，继续对话”，保留原代码。已结束的运行保留在时间线。新一轮会沿已选版本加载历次接受的约束和有界摘要。受保护的旧测试在下一轮仍不可改写。
- 点击历史交付项可恢复已接受版本或下载补丁。增量以该轮起点为基础，累计以本会话初始版本为基础。选择“交付包 ZIP”可同时下载两种补丁及 manifest.json，其中含文件摘要、验收备注、条件覆盖和自动检查统计。归档可能含敏感源码，分享前请审阅。下载前系统在临时副本中执行 git apply 并比较文件内容摘要。建议在与起点一致的干净分支先执行 git apply --check 文件名，再应用并运行项目测试。未追踪但允许读取的源码也会进入起点。快照不保存 Git 历史、可执行权限、空目录、凭据或数据库。项目原目录不会自动写入、提交或合并。
- 需要双窗口时先确认测试不共用外部数据库、端口或服务，再设置 DEVPILOT_WORKER_SLOTS=2 并重启。独立会话可分别开发，第三个任务排队。相同会话一次只能确认一个任务。启动前可取消排队，运行中可请求停止，已发出的模型请求可能仍计费。中断后需显式恢复。改回 1 前先让双槽任务结束。只有本机可信使用场景，不能作为运行不可信代码的隔离边界。
- 接口还提供 GET /api/conversations?q=标题&archived=false&offset=0&limit=50。单会话下 GET messages 支持 offset、limit，PATCH 会话接收 revision、title、archived。POST review 接收 revision、job_id、accept、checked（从零开始的验收条件序号）和 note。POST restart 可指定历史 index，-1 回到初始版本，省略则保留代码。GET export/{index}?cumulative=true 下载累计补丁。POST /api/jobs/{job_id}/cancel 请求取消。

### 迁移与回退

停止服务及 Worker 后一起备份运行目录和工作区，原路径下恢复。运行目录必须与代码隔离。首次打开自然语言功能时自动导入旧 conversations/*.json，保留原文件。可在 devpilot 目录先用以下命令检查旧数据，第一条只初始化数据库结构和打印预检报告。损坏文件或缺失任务单独列出，旧已提交会话只读，不将历史 completed 当作已接受。

```sh
.venv/bin/python -m devpilot.persistence.threads ./runs
.venv/bin/python -m devpilot.persistence.threads ./runs --apply
```

如需回退，先结束排队和在途任务，导出需要的补丁，再停止服务并保留新库与版本目录。DEVPILOT_NL_ENABLED=false 可关闭入口。回到旧软件使用升级前备份并单独保留新版数据，旧软件无法读取新版多轮历史。不要单独删除 SQLite、快照或运行证据。监控磁盘余量，当前未提供自动清理。

### 开发验证

在 devpilot 下运行 `.venv/bin/python -m pytest -q tests/test_intake.py tests/test_web_workbench.py`。在 web 下运行 `npm run build`。独立金额过滤检查在仓库根目录运行，参数必须指向可信的 ShopFlow 源码根目录。检查在临时副本执行候选应用，使用原始 tests/conftest.py，不写入候选仓库。

```sh
shopflow-order-service/.venv/bin/python scripts/check_intake_amount.py shopflow-order-service
shopflow-order-service/.venv/bin/python scripts/check_intake_amount.py "$CANDIDATE"
```

原版预期只有无过滤用例通过。第二条命令的 CANDIDATE 优先取已通过验证的 verification-*/b 快照。检查独立于工作台验收覆盖率，仅适用于 min_amount 与 max_amount 这组接口约定。
