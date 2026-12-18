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
3. DEV-001 至 008 走 EvalRunner，使用各题指定起始版本与隐藏测试。自定义需求走普通任务，默认目标为 ShopFlow。单次只执行一个任务。
4. 在历史记录中查看事件、验证、请求和差异。真实 DEV-001 完成后可在独立副本比较筛选、非法参数及默认查询行为。成功任务核验候选快照摘要，失败任务的比较只用于诊断。探针结果单独保存，不修改原始验收报告。

## 运行与恢复

页面通过 FastAPI 启动独立 Worker。普通运行和恢复调用应用层 RuntimePort，所有任务由 LangGraph 编排。未显式指定 DEVPILOT_TEST_PYTHON 时优先使用 ShopFlow 虚拟环境的解释器入口，Linux 下请保留 .venv/bin/python 路径。开发时可从 devpilot 目录单独执行 `uv run --frozen python -m devpilot.web.server`。

默认目录为 devpilot/runs 和 devpilot/workspaces。保留运行目录、工作区和原环境。只有中断的真实自定义任务允许申请恢复。页面先检查 manifest、图存档、任务、阶段与预算，执行时还会校验依赖版本、源码指纹、工作区和操作回执。未确认的副作用不得自动重放。旧 Custom 历史仅可查看。更新源码前先结束进行中的任务。预置评测和自检需要重新执行。

## 离线回归

前端构建后，在 devpilot 目录运行 `uv run --frozen pytest -q tests/test_web_workbench.py`。业务探针测试需要先同步 ShopFlow 环境。测试包含 API 到独立 Worker 的自检和模拟中断恢复，无需密钥。
