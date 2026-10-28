# GEO Monitor Web

React / TypeScript / Vite 本地运营工作台。前端所有业务数据来自 `/api`，不内置品牌样本、日期、人物或统计种子；模拟模式由服务端 `health.demo` 决定并明确提示。

## 本地运行

需要 Node.js `^20.19.0 || >=22.12.0`，推荐当前本机 Node 24。所有依赖安装在本目录 `node_modules`。

从项目根目录执行：

```sh
npm --prefix web ci --ignore-scripts --no-audit --no-fund
npm --prefix web run build
.venv/bin/python scripts/workbench.py serve --demo --port 8765
```

Windows 使用 `.venv\Scripts\python.exe scripts/workbench.py serve --demo --port 8765`。服务端挂载 `web/dist`，生产构建页面与 API 使用同一来源。启动服务不会自动监测。

开发时先启动本地后端，再执行 `npm --prefix web run dev`。Vite 仅绑定 `127.0.0.1`，代理 `/api` 到 `http://127.0.0.1:8765`。

## 检查

```sh
npm --prefix web run typecheck
npm --prefix web run lint
npm --prefix web run test
npm --prefix web run build
```

13 项自动化用例覆盖预检先于执行、配置变化使预检失效、不可用平台与模式禁用、重复提交保护、审核版本冲突、事实阻塞禁止批准和 Writer 导出、断网与非法 JSON、错误信息、来源链接协议校验、批次安全重试防重复与中文错误、平台筛选后直接切换其他平台。

## 页面与边界

- `src/App.tsx`：导航、品牌范围、服务健康、演示提示与持久批次轮询。
- `src/MonitorDialog.tsx`：读取真实平台/场景、显式刷新远端问题库、预检、带幂等键创建监测。
- `src/Overview.tsx`：真实分母、重点问题、品牌趋势及最近批次；缺失数据保持空态。
- `src/Records.tsx`：原始回答、采集原文、请求与实际参数、来源分类及人工核验。
- `src/Issues.tsx`：观察、假设、未知项、依据、建议与验收；创建待审核任务。
- `src/Tasks.tsx`：显式事实选择、版本审核、Writer JSON 交接、执行记录与可比复测。
- `src/Brands.tsx` / `src/HistoryImport.tsx`：品牌事实、内容索引维护、本地历史导入与隔离异常查看。演示空间禁止导入真实历史。
- `src/api.ts`：统一网络与中文错误边界；外部来源仅允许无凭据的 HTTP(S) 链接。

原生 `dialog.showModal()` 提供模态焦点约束、Escape 与焦点恢复；系统中文字体不访问外部字体服务；支持移动导航与减少动态效果偏好。

前端不自动采集、写远端表格或发布内容。只有用户明确执行监测，才会创建后端作业；Writer 导出与执行登记不等于内容发布。

依赖版本锁定在 `package-lock.json`。本次官方 `registry.npmjs.org` 直连 TLS 不可达，安装使用 npm 镜像元数据和 tarball，并通过本地类型检查、测试及构建验证；未修改用户全局 npm 配置。
