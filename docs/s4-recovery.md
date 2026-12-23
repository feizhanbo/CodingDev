# S4 连续开发与恢复操作手册

适用范围为单用户、本地可信 Python 仓库。离线演练使用脚本生成参考改动，验证会话、存储、测试与交付流程。模型生成质量和双平台发布验收留给 S5。

## T17 与 T21　登记和回放

第二个项目选用 [more-itertools 10.5.0](https://github.com/more-itertools/more-itertools/tree/4998a257373f36e91edef7324572ed8df10f39d1)，MIT 许可，固定提交为 `4998a257373f36e91edef7324572ed8df10f39d1`。它是纯 Python 迭代器库，测试只需标准库和测试运行器。使用 DevPilot 的锁定测试环境。默认项目 ShopFlow 的 Git 子树固定为 `65df90a99802bfb9c93c6b4f3facb2c9bcd101d0`，依赖由自己的 uv.lock 锁定。使用 Python 3.12、Git 和 LF 换行。首次准备需要联网，在 CodingDev 根目录执行。

```sh
git clone --depth 1 --branch v10.5.0 https://github.com/more-itertools/more-itertools.git ../more-itertools
uv sync --project devpilot --frozen
uv sync --project shopflow-order-service --frozen
```

[演练脚本](../scripts/check_s4_delivery.py) 在临时目录生成清单，调用工作台 Projects 登记并检查两个项目，不改工作台当前配置。日常使用可按[项目清单说明](projects.md)把第二仓库绝对路径和 DevPilot 解释器入口填入独立 JSON 文件。首次准备后可断网执行下列命令。补丁目录须尚不存在，重复执行请另选目录。

```sh
devpilot/.venv/bin/python scripts/check_s4_delivery.py ../more-itertools --patches ../s4-patches > ../s4-report.json
```

脚本在运行项目测试前检查提交、工作树和过滤后的文件摘要。初始测试须通过。每轮先以独立测试证明旧版失败，随后修改副本并回归。验收测试只注入临时测试副本，不进入补丁。报告的 feature_red 和 fix_red 分别记录预期失败。运行器会检查失败用例名称，收集错误不会计为预期失败。

| 项目 | 第一轮功能 | 第二轮修复 | 基线 / 第一轮 / 增量 / 累计通过数 |
| --- | --- | --- | --- |
| ShopFlow | API 和仓储支持最低库存筛选 | 包含等于下限的商品，负值返回 422 | 67 / 68 / 69 / 69 |
| more-itertools | recipes.py 归整矩阵行，more.py 导出返回列表行的 matrix_product_rows | 修复 matmul 多列计算重复消费左侧行迭代器，验证两侧单次迭代输入 | 663 / 664 / 665 / 665 |

Linux 上第二仓库各次完整回归均有 1 个版本相关跳过、8 条警告和 2332 个通过的子测试。两个项目的 source_changes 均为 0。脚本分别从第一轮快照和初始快照复制到新目录，用 git apply --binary 回放。两条路径的 snapshot 都须与本项目 head 完全一致，再运行原测试与两道独立题。若要手工复核，准备两份干净的初始副本，在 A 先应用 first.patch 再应用 incremental.patch，在 B 只应用 cumulative.patch。文件名均带项目名前缀。每次应用前用 git apply --check 检查。复制相应 test_*.py 到副本 tests 目录，使用对应解释器执行 python -m pytest -q tests。不要把测试文件写回源仓库。

## T18　跨轮与回退

第 9 次及后续输入仍受模型上下文预算、只读限制和澄清次数约束。超限时在同一会话开始新一轮。接受后记录所选历史项及父项，即使两个版本内容相同也可区分已放弃分支。旧记录缺少索引时沿摘要回溯。回退保留旧交付包。源项目发生变化时先检查变更列表，选择继续将沿会话快照执行。再次变化会使原确认失效。要使用外部修改请从当前源创建新会话。

## T19　离线维护

先让队列完成或取消，停止工作台和全部 Worker。确认没有其他进程改写数据。保留当前程序版本、项目清单、依赖及原路径。工作区 workspaces 在 runs 之外，须单独备份。备份包含源代码和会话，放在受控本地目录。以下命令在 devpilot 下执行，路径按实际设置替换。

```sh
.venv/bin/python -m devpilot.persistence.maintenance preflight ./runs
.venv/bin/python -m devpilot.persistence.maintenance backup ./runs ../runs-backup
.venv/bin/python -m devpilot.persistence.maintenance restore ../runs-backup ../runs-check
.venv/bin/python -m devpilot.persistence.threads ../runs-check --apply
.venv/bin/python -m devpilot.persistence.threads ../runs-check --apply
```

1. 预检在临时副本执行。检查 invalid 和 missing_jobs，先处理异常。纯旧 JSON 目录尚无 workbench.sqlite3 时，先离线完整复制原目录，再对副本运行迁移。backup 适用于已有数据库的目录。
2. 备份使用 SQLite 备份接口并复制运行产物，检查数据库、快照及已接受报告。恢复到不存在的新目录，先核对文件 SHA-256 清单。清单用于发现损坏，不能鉴别恶意替换。链接、特殊文件、未结束任务和校验异常会阻止操作。校验失败时保留现场，改用更早的可信备份。
3. 第二次迁移 imported 应为空。核对原会话消息、当前版本、回退历史、两种补丁和交付包。核对后才在原目录运行同一迁移命令。恢复生产数据时先保留故障目录，再恢复到原绝对路径，配套恢复工作区。异地副本可查看历史和导出已验收交付。未验收证据和中断运行绑定原路径及环境，禁止直接改写摘要或回执。
4. 清理前先备份。以下第一条仅列出未引用版本。第二条每次只删除指定的一个摘要目录，会重新检查 SQLite、会话历史、恢复记录、任务和旧 JSON。它不会清理运行报告、数据库或工作区。仍被引用的快照无法删除。

```sh
.venv/bin/python -m devpilot.persistence.maintenance clean ./runs
.venv/bin/python -m devpilot.persistence.maintenance clean ./runs --apply "$DIGEST"
```

## T20　故障与重试

在 devpilot 下运行 `.venv/bin/python -m pytest -q tests/test_continuous.py`。测试使用临时仓库和离线模型。磁盘满注入 ENOSPC，损坏报告通过更改原始字节模拟。领取及验收中断由独立子进程直接退出触发，未模拟物理断电。

| 故障 | 应观察到的状态 | 处置 |
| --- | --- | --- |
| 快照写入空间不足 | 验收被拒，原会话不变 | 腾出容量后重新核对同一任务 |
| 验证报告变化 | 摘要校验拒绝接受 | 从可信备份恢复证据或重新执行 |
| 相同确认重复提交 | 只返回同一任务 ID | 按原确认键查询，避免换键重试 |
| 领取后进程退出 | 标记 interrupted，保留输入与基线 | 检查回执，再决定是否显式恢复 |
| 验收写入后、提交前退出 | SQLite 回滚，原版可打开 | 重启后核对历史，重试一次，确认只新增一个验收项 |
