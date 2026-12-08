**EvoFlow v1.3.73 — macOS 正式包编译修复**

本版相对 **1.3.72**：修复非 Windows 构建引用 Windows-only `browser_cdp_server` 导致的 macOS aarch64/x64 编译失败。覆盖安装即可。

---

### 修复

- **macOS 桌面构建**：`set_webview_zoom` 日志在非 Windows 走 `eprintln`，不再依赖 `browser_cdp_server`

### 覆盖安装即可

无数据迁移。从 **1.3.72**（或更早 1.3.x）覆盖安装至 **1.3.73**。
