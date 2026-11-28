---
scope: UI 设计系统、布局预算与界面验收
trigger: 做界面/改布局/界面验收
enforcement: none
version: 2
---
# 09 — UI 设计规范

## 适用范围
仅适用于用户界面、样式、视觉体系和前端交互表现任务。非 Web UI 项目按其自身设计系统执行，不机械套用本清单；无法判断文件类型时先问，不硬套。

## 1. 设计优先

- 开始界面任务前检查项目根 `DESIGN.md`。缺失或仍是未填写的占位骨架时告知用户，并按现有产品风格采用保守方案。
- 新建页面、变更整体视觉体系或影响范围较大的任务，先用 1–2 句话复述风格理解；调小间距、修正文案等低风险改动可简短说明后直接执行。
- 以 `DESIGN.md` 和现有实现为准。没有设计系统时，不擅自添加复杂动效或新依赖。

## 2. Design Tokens

- 项目已使用 Design Tokens 时，沿用其颜色、字体、间距、圆角和阴影变量。
- 新建或调整设计系统时先确定所需 tokens 再落地，避免同一语义出现多套硬编码值。
- 不为一次局部调整擅自重写整个设计系统。

## 3. 交付自检

按项目实际支持能力核对：颜色与 token 一致、字体字号层级、间距节奏、桌面/移动断点、暗色模式（仅产品要求或设计系统支持时）、交互状态与可访问性；有条件时附截图或浏览器实测证据。不存在的能力标注“未验证/不适用”，不假报通过。

## 4. 布局与滚动几何

- **单一滚动视口**：一个组件区域只允许一个合法滚动宿主，父子或兄弟容器不得同时出现滚动条；宿主内子级包裹层声明 `overflow: visible !important; transform: none !important;`，宿主外父级弹性容器声明 `overflow: visible !important; min-height: 0 !important;`。
- **视口高度预算**：固定视口（100vh）布局必须扣除固定标头高度，用 `height/max-height: calc(100vh - var(--header-height))` 配 `flex: 1 1 auto; min-height: 0`；子容器禁止单独声明 `height: 100vh`，否则底部横向滚动条被挤出视口造成操作锁死。
- **滚动条样式**：统一走 token（`--scrollbar-size`、`--scrollbar-radius`、`--scrollbar-thumb`、`--scrollbar-thumb-hover`）；项目有品牌 token 时以品牌值为准；不在同一元素叠加 `scrollbar-color`，避免 Chromium 回退原生粗滚动条。

## 5. 项目专属条款

amis / Ant Design 低代码项目的 `.cxd-` 类名适配、浮窗锚定、引擎缺省行为回退与自动化布局探针，见 `docs/ui-amis-defense.md`，仅对相应项目生效。
