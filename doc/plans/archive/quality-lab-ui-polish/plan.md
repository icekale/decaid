# Quality Lab 前端视觉优化计划

## 目标

在不改变 Quality Lab 的 API、数据结构和交互逻辑的前提下，提升独立 Web UI 的信息层级、视觉一致性和小屏幕可用性。

## 范围

- 统一背景、边框、阴影、文字和状态色。
- 优化顶部导航、总览统计卡片、历史列表、曲线卡片和标注面板。
- 强化选中、悬停、聚焦、禁用和警告状态。
- 调整间距和响应式规则，改善窄屏下的滚动与操作密度。
- 运行 Quality Lab 的 Node 测试和差异检查。

## 不在范围内

- 不修改 Quality Lab 的 API、JavaScript 业务逻辑或数据格式。
- 不修改 Decaid Flutter 主应用。
- 不引入图片资源、第三方 UI 框架或新的运行时依赖。

## 验证

- `node --test quality_lab/tests/*.test.mjs`
- `git diff --check`
- 检查 CSS 选择器覆盖关系与媒体查询顺序。
