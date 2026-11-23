## 1. 服务端闭环

- [x] 1.1 Discovery opportunity 响应加入 canonical Projection Digest 与服务端 allowlist。
- [x] 1.2 handoff 必须验证 expected digest，并将 digest 和 Unit 目标纳入 Snapshot 幂等摘要。
- [x] 1.3 OptimizationService 增加调用者事务入口，原 Stage D 关联路径继续复用相同校验与事件写入。
- [x] 1.4 保证可选 Unit 关联失败回滚 Task 与 Snapshot；Task 环境标识由 workspace 推导。

## 2. 前端与契约

- [x] 2.1 新增增长机会页面及 Task 创建操作，支持可选 Unit 关联和过期反馈。
- [x] 2.2 更新本地 API 契约、OpenAPI 与 Discovery/Task 前端类型。

## 3. 验证

- [x] 3.1 覆盖有效、过期、幂等、Unit 关联、跨品牌/环境与失败回滚。
- [x] 3.2 执行定向 Python/Web 测试、类型检查、lint、构建及 OpenSpec 校验。
