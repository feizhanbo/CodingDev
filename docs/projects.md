# 在同一个工作台切换多个 Python 项目

适用于本机单用户的自然语言研发。每个会话绑定一个项目。不同项目可以使用不同的测试 Python。模型、运行目录、执行槽和本机用户仍然共享，项目切换不提供租户访问控制。

## 配置

1. 保留现有 `DEVPILOT_BASE_REPO` 作为默认项目。为每个额外项目准备好依赖和 pytest，把清单放在所有目标仓库之外。不要让仓库中的文件决定工作台应执行哪个解释器。
2. 创建 UTF-8 JSON 文件，例如 `/home/me/devpilot-config/projects.json`。其中只登记额外项目。目录和解释器可使用绝对路径，也可相对清单所在目录填写。

```json
[
  {
    "name": "库存服务",
    "root": "../code/inventory",
    "test_python": "../code/inventory/.venv/bin/python"
  },
  {
    "name": "支付服务",
    "root": "../code/payments",
    "test_python": "../code/payments/.venv/bin/python"
  }
]
```

3. 在 `devpilot/.env` 里启用入口并指定清单。Windows 可使用 `C:/code/inventory/.venv/Scripts/python.exe` 形式。只登记本机信任的代码和解释器。

```dotenv
DEVPILOT_NL_ENABLED=true
DEVPILOT_PROJECTS_FILE=/home/me/devpilot-config/projects.json
DEVPILOT_WORKER_SLOTS=1
```

4. 首次更新前端按[工作台指南](workbench.md)构建并重启。变更清单需要重启，切换已登记的项目无需重启。未配置清单时只显示默认项目。项目名称应唯一。额外项目不得与其他仓库、运行或工作区目录互相嵌套。解释器应指向虚拟环境入口，避免在 Linux 上把链接展开为系统 Python。

## 使用与恢复

- 在“自然语言研发”内选择“会话项目”，点击“检查项目”。该操作统计允许读取的 Python 文件、约定命名的测试文件及文件总大小，在临时目录以隔离模式检查所选解释器能否定位 pytest。不会导入目标模块或执行测试，不调用模型。依赖完整性和业务正确性仍需实际运行验证。
- 选择项目后可以新建会话，或搜索该项目的历史。每个标签页独立选择。左侧运行记录汇总所有项目，点击已有任务会恢复相关会话。经典手填任务仍然使用默认项目，预设评测使用内置基线。两个项目共用全局配额。确保外部测试数据库和固定端口互不冲突后，才将槽位设为 2。
- 第一份开发草稿固定项目文件内容。确认开发前系统比较当前目录与**会话初始版本**，展示最多 20 个变化路径。选择继续时以会话里选中的版本为起点。要采用外部更新，请取消并新建会话。确认后若文件再次发生变化，服务端拒绝过期确认。不会自动合并或覆盖本地修改。
- 项目标识沿用规范化目录路径的 SHA-256。改显示名不改变历史归属。移动、移除项目后原会话不能自动绑定新目录。若要继续，恢复原路径和配置。排队或中断期间改变解释器、模型端点等配置时，工作台拒绝在不匹配的环境中运行。变更清单前建议先处理队列。旧版无项目标识的会话仍列在默认项目下。
- 系统会把相关路径、需求、验收历史和相关源码发给已配置的模型服务商。先检查目标仓库是否允许发送这些内容。过滤规则见 `devpilot/security.py`，不保证识别所有秘密。未提交的源码也会进入版本。

## 开发时如何定位代码

工作台自然语言开发和手填自定义任务自动启用 Python 仓库导航，无需额外的模型、数据库或索引服务。示例评测仍使用 ShopFlow 提示。开发任务启动后，运行时在隔离工作区内静态解析 Python 文件，不导入项目模块。

- 初次定位会匹配任务标题、描述和验收条件。形成计划后，还会参考第一个进行中或待处理的步骤。给出真实接口名、函数名、错误信息或路径有助于提高命中率。中文需求可以匹配源码里的中文字符串，纯英文实现和中文需求之间没有自动语义翻译。
- 导航提供候选文件、定义行号、直接导入和反向导入线索。例如需求提到 `lock_units` 时，模型可以先查看包含该方法的服务，再核对直接依赖和导入服务的测试。导入关系只能说明模块间存在引用，具体调用和运行时行为仍需查看源码、执行测试。
- 运行时优先检查已修改文件和最近一次失败测试涉及的文件。如果 pytest 提供相对路径和行号，对应方法会排在前面。后续测试成功时，旧失败不再作为本轮定位依据。修复继续受现有步数、重试预算、基线测试保护和独立验证约束。
- 在 `runs/<run_id>/trace.jsonl` 中查找 `repository_navigation`。每条事件包含候选路径、推荐原因和提示字符数。它记录提供给模型的线索。要核实模型实际读取、修改了哪些文件，请对照工具记录和最终补丁。

每轮枚举允许访问的文件，最多考虑 256 个 Python 文件，单文件上限 128 KiB，合计 2 MiB。解析结果在当前任务内按路径和文件状态缓存。提示最多 8 个文件、每个最多 4 个定义，候选内容合计不超过 1800 字符，只使用保留必要上下文后的剩余空间。导航会向模型提供相对路径、符号名、行号和关系，字符串字面量仅在本地参与匹配。模型主动调用读文件工具时仍会收到相关源码。

仅分析 UTF-8 Python 源码的顶层导入、函数、类和直接方法。不解析动态导入，重名模块可能被跳过。没有命中、文件无法解析或上下文不足时，模型可继续使用原有目录、搜索和读取工具。

## 接口与复验

`GET /api/environment` 返回 projects 数组，每项提供 id、name、default。客户端用项目 ID 调用 `POST /api/projects/{id}/check`，创建会话时在原有 message 和 key 之外传 project，查询历史时添加 `?project={id}`。省略时选择默认项目。后续消息和任务由会话确定归属，不接收任意目录或可执行程序。只读预检 `GET /api/conversations/{cid}/source` 返回 changed、paths 和 digest。有变化时，由用户确认后将 digest 作为 acknowledge_source 提交给 execute。

在仓库根目录复验。脚本使用本地模拟模型，启动真实的 Worker、LangGraph、pytest 和补丁回放。浏览器测试需要先构建前端并安装 Playwright 和 Chromium。

```sh
(cd devpilot && .venv/bin/python -m pytest -q tests/test_projects.py tests/test_continuous.py)
(cd devpilot && .venv/bin/python -m pytest -q tests/test_navigation.py tests/test_phase6_integration.py)
(cd devpilot && .venv/bin/python ../scripts/check_thread_workers.py --cross-project --pairs 3)
CHROMIUM=/usr/bin/chromium python scripts/check_threads_ui.py
```
