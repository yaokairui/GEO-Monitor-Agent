---
name: GEO Monitor
description: 清晰、克制、可信的品牌发现与优化工作台
colors:
  primary: "oklch(54% 0.225 260)"
  primary-hover: "oklch(48% 0.225 260)"
  background: "oklch(98% 0.008 255)"
  surface: "#fff"
  ink: "oklch(24% 0.03 260)"
  muted: "oklch(48% 0.025 260)"
  line: "oklch(92% 0.013 255)"
  selected: "oklch(94.5% 0.028 255)"
  discovery-blue: "#245fa6"
  discovery-green: "#28745a"
  discovery-amber: "#935a12"
  discovery-red: "#a63d40"
typography:
  headline:
    fontFamily: 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif'
    fontSize: "29px"
    fontWeight: 750
    lineHeight: 1.35
    letterSpacing: "-0.025em"
  title:
    fontSize: "17px"
    fontWeight: 650
    lineHeight: 1.4
  body:
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.55
  discovery-body:
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.55
  button:
    fontSize: "13px"
    fontWeight: 550
rounded:
  input: "6px"
  button: "7px"
  nav: "8px"
  panel: "12px"
  modal: "13px"
spacing:
  control-gap: "8px"
  button-inline: "16px"
  panel-gap: "20px"
  page-block: "24px"
  page-inline: "28px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    rounded: "{rounded.button}"
    padding: "9px 16px"
    typography: "{typography.button}"
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "oklch(37% 0.03 260)"
    rounded: "{rounded.button}"
    padding: "9px 16px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.input}"
    padding: "8px 11px"
  nav-selected:
    backgroundColor: "{colors.selected}"
    textColor: "{colors.primary}"
    rounded: "{rounded.nav}"
    padding: "14px 17px"
  panel:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.panel}"
    padding: "21px 22px"
---

# Design System: GEO Monitor

## Overview

**Creative North Star: "日常运营工作台"**

运营人员在明亮办公室的桌面显示器上，需要迅速判断品牌发现缺口并选择下一步。保留现有浅灰背景、白色面板、蓝色主操作和单一无衬线字体，以信息层级建立秩序。

延续 PRODUCT.md 确认的“清晰、克制、可信”：结论与行动先出现，证据按需展开。界面避开营销大屏与虚构数据仪表盘，必要的阻塞提示仍在操作位置显示。

本文记录 `web/src/styles.css` 与共享组件的现状，并明确后续验收要求；初始化只更新上下文，不表示已修复所有界面问题。颜色保留源码的 OKLCH 或 hex 原值，不引入第二套换算值。

**Key Characteristics:**

- 桌面优先：侧栏常规宽度 220px，1080px 以下为 200px；760px 以下收起为移动导航。
- 内容容器当前最大宽度 1600px，常规内边距引用 page-block / page-inline，1250px 以下横向减至 22px。
- 首页已有发现表现、采样窗口比较、重点问题与运营待办；样本、证据与比较条件伴随结论。
- 动效服务于状态反馈，现有减少动态效果样式停用动画和过渡。

## Colors

以淡蓝灰中性色承载阅读，以操作蓝定位主要动作。token 值以前置 YAML 为准。

### Primary

- **操作蓝 / 深操作蓝**（primary / primary-hover）：主要按钮、链接、导航选中态；不要铺满静态内容。

### Secondary

- **发现蓝、核验绿、提醒琥珀、问题红**（discovery-*）：首页发现表现的局部语义色，保持当前作用域；不是全局品牌标记色。

### Neutral

- **淡蓝灰底**（background）：内容工作区，与白色 surface 区分层级。
- **深墨文字 / 次级墨灰**（ink / muted）：正文与辅助说明；需要阅读的关键证据不降为低对比文字。
- **分隔灰 / 选中淡蓝**（line / selected）：分组边界与导航选择。

品牌识别色读取真实品牌数据，不固定为旧文档中的蓝/绿/橙。状态同时显示中文标签，颜色不能独自承担含义。

**The Evidence Rule.** 未知、无样本、零命中、无引用和未核验各自表达，不能共用一个“0”或颜色暗示。

## Typography

单一无衬线字体栈见 headline；其余角色继承该字体。Inter 未显式加载外部字体资源，中文优先使用平台系统字体。原始 JSON 与标识符使用现有系统等宽字体。

### Hierarchy

- **页面标题**：headline；首页当前覆盖为 30px，普通 hero 为 31px，1080px 以下通用 hero 为 27px。后续改动需检查级联覆盖。
- **区块标题**：title；首页发现面板当前为 19px。
- **正文**：body；首页发现区域采用 discovery-body。标题使用平衡换行，长段落使用自然换行优化。
- **操作标签**：button；首页主要操作当前为 14px，最小高度 44px。

现有局部元信息和 badge 仍有 10–12px 字号，这是待审计现状，不作为新页面常用正文标准。新增长文说明限制在 65–75ch；表格按比较需求安排宽度。

**The Readability Rule.** 正文与占位文字对比度至少 4.5:1，大字至少 3:1。字号、对比度与小屏可读性必须实际验证，不因 token 已记录而视为通过。

## Elevation

以表面色差与细分隔建立层次。当前面板使用极轻阴影 `0 2px 10px #172b4d03`，主要按钮为 `0 3px 7px #2168f018`；弹窗为 `0 20px 90px #172b4d30`，背景遮罩带 2px 模糊。

这些值用于记录现状。弹窗的细边框与大阴影组合属于待精修项，新组件不要复制；选择边框或阴影之一表达边界。卡片圆角保持克制，不超过 16px。

侧栏、移动遮罩和浮层当前采用数值层级；新浮层应按 dropdown → sticky → modal-backdrop → modal → toast → tooltip 的语义关系设计。原生 dialog 使用浏览器顶层机制，不能只按 z-index 推断遮挡。

## Components

### Buttons

主要按钮采用实心操作蓝，次要按钮白底细边框。基础最小高度 40px，字号与内边距见 tokens。hover 加深主色；禁用态降低透明度并显示不可操作光标。焦点使用现有 3px 蓝色 outline、3px 偏移。

现有按钮过渡为 160ms；新交互需覆盖默认、hover、focus、active、disabled、loading 与失败反馈，避免重复提交。

### Navigation / Containers

导航选中项采用淡蓝背景与蓝色文字；Lucide 图标与标签并列。面板使用 panel tokens 及细分隔；同一工作步骤用列表、表格或分组承载，避免重复嵌套卡片。

### Inputs / Chips

输入框最小高度 38px，1px 蓝灰边框，内边距与圆角见 tokens；textarea 可垂直调整。控件有明确标签，错误显示在相关位置。

现有 badge 为紧凑圆角标签（20px），内边距 4px 9px，用于中文状态；新关键状态标签需满足可读性要求，不能机械复制当前 10px 字号。

### Dialog

使用共享 Modal 的原生 `dialog.showModal()`；打开后约束焦点，Escape 关闭，退出恢复原焦点。常规宽度最大 650px，宽版最大 880px，保留视口边距；内容过长内部滚动。

监测流程呈现品牌、实际可用平台、问题库场景、通道和预检结果。失败原因与可执行恢复路径清楚可见。新增下拉层使用原生弹出层或 portal，避免被滚动容器裁切。

### Feedback / Responsive Behavior

复用共享 Loading 骨架、ErrorNotice 和 Empty。错误有文字说明及适用的重试入口；空态解释缺少什么与下一步。演示空间和执行器离线是实际状态提示，不是装饰性横幅。

断点沿用源码中的 1600、1250、1080、760 与局部 480px。移动端调整导航、列结构与表单排列，长链接与原始文本允许换行；表格保持列含义和可访问的溢出处理。动画保留减少动态效果替代路径，避免以宽度动画驱动进度展示。

## Do's and Don'ts

### Do

- 先呈现结论、具体动作与必要阻塞，再展开证据全文和运行细节。
- 保留真实品牌范围、有效分母、采样窗口与数据空间标识。
- 复用原生弹窗、系统中文字体、Lucide 图标和共享反馈组件。
- 为新交互验证键盘焦点、减少动态效果、失败恢复与小屏阅读。

### Don't

- 不使用营销大屏、虚构数据仪表盘、装饰性动效与重复卡片堆叠。
- 不让实现细节主导的操作界面成为完成日常任务的前提。
- 不把粗侧边色条、渐变文字、装饰性玻璃面板或超大圆角写成设计标准。
- 不把前后变化、官网基础检查分或样本提及率描述为确定的获客效果。
