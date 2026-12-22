---
schema_version: 1
name: feature-development
version: "1.0.0"
description: 扩展功能并检查已有调用方兼容性。
triggers: [新增, 增加, 添加, 实现, 支持, add, support, implement, feature]
allowed_tools: [repo.list_files, repo.search_code, repo.read_file, code.apply_patch, code.create_file, test.run, git.diff, git.status]
required_tools: [repo.read_file, code.apply_patch, test.run]
---
## common
逐条整理用户要求和现有接口契约，避免未请求的行为改变。

## exploring
定位入口、调用方、数据模型和测试，确认可复用能力。

## planning
拆分最小改动、兼容性风险、正向和反向验收用例。

## implementing
沿已有调用链实现需求，补充正常、非法和未提供新参数时的测试。

## repair
先检查失败的契约与调用方预期，保留原有测试，不扩大改动范围。

## verifying
核对每个验收条件、回归结果和剩余风险。
