# UI 低代码与 amis 适配参考（非强制规则）

> 本文承接规则 09 拆分出的项目专属条款。仅当项目实际使用 amis / Ant Design 系低代码引擎，或需要处理 `.cxd-` 类名时才读取；通用 UI 原则以 `.agents/rules/09-ui-design-standard.md` 为准，两者冲突时以项目 `DESIGN.md` 为最终依据。

## 1. `.cxd-` 类名与滚动宿主

- 宿主容器内部的所有子级包裹层（如 `.cxd-Table-content`、`.cxd-Table-wrapper`）必须显式声明 `overflow: visible !important; transform: none !important;`，避免父子同滚。
- 宿主外部所有父级弹性容器声明 `overflow: visible !important; min-height: 0 !important;`，杜绝并排双垂直滚动条。
- CSS 类名选择器需兼容 BEM 双横线与单横线写法（如 `.cxd-Crud-toolbar--bottom, .cxd-Crud-toolbar-bottom`），否则升级引擎版本后样式静默失效。

## 2. 浮窗去冗余与定向锚定（Popover Cleanliness）

- 悬停浮窗内不放无业务含义的解释性标题（如“包含关联标签 (2)”）。
- 浮窗必须明确声明弹出方向（优先 `position: 'right'`），配合轻量偏移；不得居中弹出遮挡用户正在审阅的行内容。

## 3. 低代码引擎缺省行为回退防御（Fallback Contract Defense）

- amis 等基于 JSON Schema 的引擎，若需彻底移除工具栏（如 `footerToolbar`），必须显式声明空数组 `footerToolbar: []`；省略或传 `undefined` 会触发引擎默认补全策略注入默认组件。
- 同类“空值即默认”的配置项（空数组、空对象、`null`）都要显式给出目标值，不能依赖引擎推断。

## 4. 自动化布局防御探针

交付包含滚动或高密度表格的界面前，推荐在测试中植入以下断言：

```javascript
// 探针 1: 验证无双重滚动
assert.ok(!css.includes('.cxd-Table-content { overflow: auto'), '子内容包装器禁止开启独立滚动');
// 探针 2: 验证视口高度预算
assert.ok(css.includes('max-height: calc(100vh -'), '滚动容器必须减除顶栏高度预算');
// 探针 3: 验证滚动条宽度
assert.ok(/--scrollbar-size\s*:/.test(css), '滚动条尺寸必须走 --scrollbar-size token，禁止硬编码 8px');
```

探针只覆盖样式文本层面；有浏览器环境时应补实际截图或 DOM 测量证据，不把静态断言当作界面已验收。

## 5. 高保真视觉参考

主仓另有高保真视觉风格参考库（docs/design/claude-design-system.md，MIT 来源，不随公开模板导出）。它只提供风格与无障碍细节参考，硬约束仍是规则 09 与项目 `DESIGN.md`。
