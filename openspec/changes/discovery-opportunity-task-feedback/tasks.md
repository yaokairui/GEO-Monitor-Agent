## 1. 原机会与复测范围关联

- [x] 1.1 扩展复测判定，要求基线观测属于任务 C3a 快照来源，并核对适用范围字段；通过可比、已知冲突和缺字段 API 场景验证。
- [x] 1.2 对缺失与冲突分别输出 `insufficient_data` / `not_comparable` 及稳定原因码，并保留原有状态/时间校验；运行对应 API 测试并确认原有失败状态不变。
- [x] 1.3 在 `retests.result` 保存机会 ID、执行/观测引用、单观测值、状态和非因果声明；通过任务详情 GET 测试确认多次复测各自返回且不覆盖。

## 2. 兼容性与验收

- [x] 2.1 在既有 API 测试覆盖成功匹配、范围差异、必要元数据缺失、无快照历史任务、未知问题版本和重复复测；运行定向 API 测试。
- [x] 2.2 验证单观测反馈不含率变化/因果结论且只写入 retests；通过数据库前后状态断言确保机会来源、原始观测及发布配置不变。
- [x] 2.3 运行 `pytest -q tests/test_workbench_api.py tests/test_workbench_store.py`、定向 Ruff、compileall、OpenSpec strict validation 和 `git diff --check`；记录真实退出状态并核对无关 dirty/untracked 内容完整保留。
