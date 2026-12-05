# Web 前端
触发：React、Next.js、样式、组件、前端测试。
<!-- verified_at: 2026-11-20; review_days: 90 -->

### frontend.stack · 技术栈
- 新页面用 Next.js App Router + TypeScript，样式用 Tailwind。
- 数据请求优先放服务端组件；需要交互的部分才标 `"use client"`。
- 新增依赖前先看包体积和最近一次发布时间，半年没更新的库先找替代。

### frontend.state · 状态管理
- 服务端数据交给框架缓存和 `fetch`，客户端只保存界面状态。
- 跨页面共享的少量状态用 React Context；确实复杂时再讨论引入状态库。

### frontend.components · 组件约定
- 组件文件用 PascalCase，一个文件只导出一个组件。
- 表单统一用受控组件，校验规则和提交逻辑放在同一个 hook 里。
- 新组件附一个最小用法示例，放在同目录的 `*.stories.tsx`。

### frontend.testing · 前端测试
- 纯函数写单元测试；交互流程用 Playwright 覆盖主路径和一个失败路径。
- 截图对比只用于设计稳定的页面，避免每次改样式都要更新快照。

### frontend.log-prefix · 调试日志
- 临时调试日志统一加 `[notelet]` 前缀，提交前全局搜索清掉。
