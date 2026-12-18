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
