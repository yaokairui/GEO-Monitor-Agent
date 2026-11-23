## 1. 设计闭环与迁移

-   [x] 1.1 完成 V9 设计稿收尾（§22 code 29/30、§28 重算、§32 V8→V9 变更表）与 changelog、迭代 8 复审记录。
-   [x] 1.2 新增 `0008_stage_d_optimization_units.sql`：5 表、12 条索引语句、27 触发器、延迟复合外键；不改写 0001—0007。
-   [x] 1.3 隔离库验证 `init --mode demo` 0001→0008 一次通过，`integrity_check` ok、`foreign_key_check` 空。

## 2. Service / DTO / API

-   [x] 2.1 `workbench/optimization_models.py`：22 个 StrictModel DTO，显式 null 拒绝、`channel` 唯一 null 例外。
-   [x] 2.2 `workbench/optimization_service.py`：生命周期、冻结、指纹、资格判定（U1—U20）、验收核验、复核、关联、Timeline。
-   [x] 2.3 `workbench/api.py`：11 条路由 + `stage_d_guard` 错误映射（404 / 422 reason_code / 409）。
-   [x] 2.4 Retest 创建路径增量附加 `evidence_freeze`，既有防线零削弱。

## 3. 契约同步

-   [x] 3.1 `06-openapi-v1.0.yaml`：5 条 proposed 翻转为 `existing-local-worktree`，新增 5 条契约路由与 3 个请求 schema。
-   [x] 3.2 `tests/test_openapi_contract.py`：`PROPOSED_PATHS` 移除 optimization-units。
-   [x] 3.3 `tests/test_openapi_runtime_diff.py`：runtime 83 / static 98 / gap 15 pinned。

## 4. 前端

-   [x] 4.1 `web/src/OptimizationUnits.tsx`：列表、创建表单、草稿编辑、生命周期、验收、意图/任务关联、问题复核、时间线。
-   [x] 4.2 `web/src/api.ts` 增加 PATCH/DELETE 与 `reason_code` 透出；`web/src/types.ts` 增加 Stage D 类型；App 导航挂载。
-   [x] 4.3 激活前提交 `baseline_batch_id` 并前置校验缺失项（含「至少一个有效 UserIntent」）；暂停 / 恢复 / 重启 / 归档在未填原因时按钮禁用；409 冲突提示与刷新引导；`tsc --noEmit`、eslint、vitest 52 用例通过（含 2 条真实后端契约集成用例）。

## 5. 测试与回归

-   [x] 5.1 新增 `tests/test_workbench_optimization_units.py` 25 用例（数据库 / 生命周期 / Timeline / 基线与 Retest / 验收 / API）。
-   [x] 5.2 既有迁移 / 治理 / 契约测试同步 0008（scratch 版本改 9900+、计数断言补 8、PUBLISHED_CHECKSUMS 补 0007）。
-   [x] 5.3 新增 `tests/test_stage_d_remediation_negatives.py` 26 用例（环境隔离 / 写入契约 / 生命周期 / 验收 / 数据库绕过 / 五项 P1 复核项）。
-   [x] 5.4 新增 `web/integration/stage-d-ui-payload.test.tsx`：编辑草稿的真实请求体经 `tests/stage_d_ui_payload_probe.py` 打到真实迁移库 + 真实 DTO + 真实 API。
-   [x] 5.5 完整回归：1073 passed, 0 failed；前端 vitest 52 passed、`tsc --noEmit`、eslint、`npm run build` 通过、`openspec validate --changes` 12 passed。

## 6. 边界与交接

-   [x] 6.1 OpenSpec change 建立并通过 `openspec validate --changes`。
-   [ ] 6.2 D-01 / D-02 / D-03 决策批准（DECISION_REQUIRED，等人工批复）。D-03 未批期间 `environment.py` 保持 5 表不变，环境身份改由 Service 侧从 `runtime_state.workspace_mode` 推导（BLOCKED：D-03 决策项本身）。
-   [ ] 6.3 生产 / Demo 库迁移与 Git 提交（等明确授权）。

## 7. 独立复核收尾（2026-11-12，NOT_PASSED → 定点修复）

-   [x] 7.1 P1-1 激活守卫：`_validate_activation_readiness` 在每次冻结前校验「至少一个 `active` 且同品牌 UserIntent」，缺失 → 422 `intent_missing`（07 §8.3 / 05 §6.5）。
-   [x] 7.2 P1-2 乐观锁：任何被接受的 PATCH（含仅 `intent_ids` / `question_scope` 的关联变更）都递增 `row_version`，旧版本复用返回 409。
-   [x] 7.3 P1-3 草稿编辑契约：`OptimizationUnitUpdate` 补 `success_criteria`（V9 §18.4 明确可 PATCH），并新增「前端真实请求体 → 真实 DTO」集成用例。
-   [x] 7.4 P1-4 生命周期原因：暂停 / 恢复 / 重启 / 归档缺 `reason` 或仅空白 → 422 `reason_required`（05 §6.5），事件落库保留原因。
-   [x] 7.5 P1-5 基线覆盖：冻结按「题目 × 平台 × 通道」组合校验，逐字段属于允许集合不再视为覆盖，缺失 → 422 `baseline_coverage_incomplete`。
-   [x] 7.6 D-03 决策定义统一：编号与含义以 V9 §23 为唯一权威（`environment.py` 表清单）；`acceptance_deviation` 事件归入 D-01=B。原 proposal / design / spec 中的错误归属已更正，并新增 Decision Register 表。
-   [x] 7.7 契约同步：`06-openapi-v1.0.yaml` 重写 Stage D Create / Update / Detail / Transition schema（含 `target_status` 与 `success_criteria`）、补 3 个 reason code。
