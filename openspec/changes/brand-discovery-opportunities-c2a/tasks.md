## 1. 证据模型盘点与机会映射

- [x] 1.1 核对观察、事实、来源及审核历史的实际字段和关联标识，并记录实现映射依据
- [x] 1.2 在 `workbench/api.py` 的同一 `BEGIN IMMEDIATE` 观察复核事务中重读并校验事实，再记录 `fact-review-v1` 指纹；在 `workbench/discovery_opportunities.py` 中仅对当前指纹匹配的记录标为已核实，临时 SQLite/API 输入验证事实字段变化、恢复、过期、历史无指纹和证据缺失
- [x] 1.3 在同一机会编排模块中映射独立来源异常；用临时输入验证 broken/invalid/contradicted 状态不会单独产生回答错误结论

## 2. API 集成与验证

- [x] 2.1 在 `workbench/api.py` 的只读发现机会响应中暴露 C2a 机会及其证据引用；同一只读事务加载 observation/diagnosis/fact/evidence，并以临时 API 输入核对响应状态、来源标识和查询无数据库写入
- [x] 2.2 运行相关既有 API、存储和工作台测试，以及 Python lint/编译检查；记录命令和结果
- [x] 2.3 对照规范检查事实冲突、来源异常、URL 缺失、待复核/证据不足及混合证据场景；用临时 SQLite 故障注入确认复核中途失败完整回滚，并确认无需 schema 迁移、无外部 I/O
