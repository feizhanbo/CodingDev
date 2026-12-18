---
schema_version: 1
name: performance-optimization
version: "1.0.0"
description: 复现性能瓶颈，比较资源消耗并验证行为等价。
triggers: [优化, 性能, 延迟, 吞吐量, optimize, latency, throughput, performance, "N+1"]
allowed_tools: [repo.list_files, repo.search_code, repo.read_file, code.apply_patch, code.create_file, test.run, git.diff]
required_tools: [repo.read_file, code.apply_patch, test.run]
---
## common
固定输入和测量条件，区分时间测量和资源用量。证据不足时说明限制。

## exploring
定位热点路径、重复工作和现有测量方法，检查缓存与数据规模的影响。

## planning
选择可重复的前后对照指标，设计结果等价性检查。

## implementing
每次只改变一个主要因素，保留边界行为和结果顺序。

## repair
检查数据准备、测量噪声和功能回归，禁止放宽验收阈值。

## verifying
比较相同条件下的结果、资源消耗和时延，明确哪些数据没有测量。
