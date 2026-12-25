# S5.1 整改候选复验操作手册

评测对象为 [ff4a9a2](https://github.com/feizhanbo/CodingDev/commit/ff4a9a2df051121a87cd34f5f12d5a498f280387)，[双平台作业](https://github.com/feizhanbo/CodingDev/actions/runs/51759821369)须属于同一提交。外置评测脚本独立保存，不改候选。原 S5 的 `ab4c19b` 与 [原决策](s5-decision.md)仅作历史对照。

## 范围

| 批次 | 计划 | 输入上限 | 输出上限 | 总请求数上限 |
| --- | --- | ---: | ---: | ---: |
| pilot | 5 条分类、1 次只读、1 次计算器研发 | 300,000 | 50,000 | 30 |
| formal | 沿用 S5 的入口目录名。90 条分类、10 组澄清、15 题只读 | 500,000 | 100,000 | 360 |
| diagnostic | DEV-001、002、004、005 各跑一次 | 1,000,000 | 150,000 | 360 |

以上新增额度只适用于本次授权，分组不相互借用。未授权正式 24 次基准、第二仓库或跨天研发。USD 留空，待实际账单核对。Token 在每次派发前按序列化请求字节数加余量和最大输出预留，收到用量后按实结算。未知用量、计量不一致或额度不足时停止并保留原账本，禁止通过重建目录重试。使用单槽、Skills off、温度 0 和 deepseek-v4-flash，入口使用 OpenAI 兼容接口，研发走 LangChain。

## 离线步骤

在独立的候选根目录执行，使用该检出的锁定依赖和虚拟环境。TOOLS 指向本手册对应的外部 scripts 目录。PRIVATE 是仓库外受保护的新批次目录，OLD 是历史批次根目录。冻结命令只建目录和计划，不能调用模型。保留输出的计划摘要。不要把私有目录、源码、模型原文和完整会话加入 Git。

```sh
devpilot/.venv/bin/python -m pytest -q "$TOOLS/test_s5_review.py" "$TOOLS/test_s51.py"
devpilot/.venv/bin/python "$TOOLS/s51.py" freeze "$PRIVATE"
devpilot/.venv/bin/python "$TOOLS/s51_report.py" "$PRIVATE" "$OLD"
```

冻结时校验版本、工作区、解释器、题库和澄清语料。计划包含执行器脚本摘要。每轮执行前重算计划，拒绝漂移。CI 证据文件须记录 headSha、conclusion 和 jobs，每个作业包含 name、status、conclusion。可用 GitHub Actions 对应运行的 `gh run view --json headSha,conclusion,jobs` 取得。

## 付费步骤

仅对本轮未执行且已授权的阶段手动执行一次。CI 指向真实的双平台作业证据。先核对预检样本、用量和失败原因，再决定是否开展后两组。各阶段独占运行锁，启动后拒绝重跑。旧版 s5_pilot.py 和 s5_formal.py 的命令行仍指向 S4，不用于本轮。

```sh
devpilot/.venv/bin/python "$TOOLS/s51.py" pilot "$PRIVATE" --ci "$CI" --live
devpilot/.venv/bin/python "$TOOLS/s51.py" formal "$PRIVATE" --ci "$CI" --live
devpilot/.venv/bin/python "$TOOLS/s51.py" diagnostic "$PRIVATE" --ci "$CI" --live
```

## 复核与解读

按[原评审标准](s5-review.md)逐条核对受控目录内的会话与引用。澄清要同时核对首轮问题、补充约束和最终草稿。只读问答检查文件与行号、实际控制流和证据缺失声明。确认会话未派发任务。REVIEWS 是样本编号到 PASS 或 FAIL 的 JSON 映射，缺项保留未评估。仅给出复核意见，不代替业务批准。

```sh
devpilot/.venv/bin/python "$TOOLS/s51_report.py" "$PRIVATE" "$OLD" --reviews "$REVIEWS"
devpilot/.venv/bin/python "$TOOLS/check_s5_evidence.py" "$PRIVATE/diagnostic"
```

以旧批次同题第一轮为对照，逐项列出模型请求、输入输出、耗时、修改次数、重复读取、重复成功测试和验收状态。成功且有写入回执、首次取得的读取结果、首次通过的同参数测试计为有效工具操作。发生写入后清空重复判断，测试失败后清空通过记录，忽略只改变显示的 -q。effective_pct 的分母是工具调用，productive_step_pct 的分母是所有观察记录，含被拒绝的计划。两者仅用于排查耗费。旧计划错误原本只记录统一的目标错误，新版计入所有 invalid_plan，比较时须保留口径差异。成功题需核对独立可见和隐藏测试、计量回执及补丁回放。4 次诊断不计入 T23。T25、T26、T27 仍分别验收。
