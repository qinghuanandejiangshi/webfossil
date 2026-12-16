> **文档导航**：[English README](../README.md) · [简体中文首页](../README.zh-CN.md) · [实战上手指南](./quickstart.md) · [五层架构白皮书](./architecture.md) · **排障与能力边界**

# 排障指南与客观物理边界说明 (Troubleshooting & Boundaries)

`WebFossil` 的核心工程准则是：**“宁可第 1 秒明确熔断告警，绝不静默输出脏数据，也绝不盲目裸发请求自爆封号。”** 本页列出所有运行时诊断码的标准解决办法以及项目的客观适用边界。

---

## 一、 运行时诊断码速查表 (`failure_kind`)

当 `webfossil run <file.fossil.json> --json` 返回 `"ok": false` 时，首先查看 `"failure_kind"` 字段：

| `failure_kind` | 代表含义 | 是否会触发自愈覆盖配置？ | 一句话标准解法 |
| :--- | :--- | :---: | :--- |
| `auth_expired` | 登录态过期 / HTTP 200 未登录陷阱 | **否**（严格保护原配置） | 在主 Chrome 刷新登录态后带 `--cdp auto` 重跑，或更新 `WEBFOSSIL_AUTH_COOKIE` |
| `anti_bot_challenge` | WAF 防自爆保护阻断 / 限流 / 验证页 | **否**（第 1 秒停机护号） | 开启主 Chrome 远程调试传 `--cdp auto`，或在可见浏览器窗口人工确认验证 |
| `schema_drift` | 网站接口改版 / 前端 DOM 重构 | **是**（需传 `--auto-heal`） | 运行 `webfossil run <fossil> --auto-heal`（歧义打平时配 `WEBFOSSIL_LLM_API_KEY`） |
| `transient_network` | 网络超时 / 上游 5xx / 本地 CDP 未开 | **否** | 检查目标站点连通性，或运行 `webfossil browser --check` 检查调试端口 |

---

## 二、 分场景详细排障步骤

### 1. `auth_expired`（登录过期或 HTTP 200 业务未登录墙）

* **触发特征**：HTTP 401/403、302 静默跳转至 `/login` 或 `/sso`，或接口虽然返回 **HTTP 200**，但 JSON 体为 `{"code": 40101, "msg": "登录已过期，请先登录"}`。
* **快速恢复**：
  1. **桌面主 Chrome 模式**：切到你平时用的主 Chrome 确认目标后台处于已登录状态，执行 `webfossil run your.fossil.json --cdp auto`（引擎会自动同步最新会话并发起同源请求）。
  2. **无头服务器 / CI 模式**：将最新会话注入环境变量 `export WEBFOSSIL_AUTH_COOKIE="sid=..."`，或通过 `--header "Authorization: Bearer ..."` 传入。

### 2. `anti_bot_challenge`（强风控防自爆阻断或验证门禁）

* **子场景 A：提示 `blocked unsafe Python TLS downgrade`**
  * **原因**：该固化包编译自受 Cloudflare / Akamai / DataDome 等保护的站点（`waf_protected: true`），但当前命令未连接本地 Chrome（缺少 `--cdp auto`）。为了防止拿浏览器的 `cf_clearance` Cookie 配 Python `urllib` 的 TLS 指纹发包导致账号或 IP 被瞬间拉黑，引擎主动拦截了降级。
  * **解决**：在主 Chrome 开启 `chrome://inspect/#remote-debugging` 后加上 `--cdp auto` 运行。

> [!WARNING]
> **合规与反爬安全边界（子场景 B：站点真实弹出了验证码挑战页或 HTTP 429 限流）**
> `WebFossil` 严格遵守安全合规准则，**绝不内置或使用任何自动破解、点击、绕过 CAPTCHA / Cloudflare Turnstile 的功能**。一旦检测到人机验证挑战，引擎会在第 1 秒立即中止后续翻页以保护你的账号信誉；请直接在可见的 Chrome 窗口中手动完成验证，并在后续运行时通过 `--page-delay-ms 2000` 保持礼貌访问间隔。

### 3. `schema_drift`（接口结构改版或前端 DOM 重构）

* **触发特征**：响应状态正常且非登录/风控页，但原 `record_list_path` 提取记录数不足，或核心字段非空率跌破契约下限（默认 `50%`）。
* **快速恢复**：
  1. 加上 `--auto-heal` 重跑（或先用 `webfossil heal your.fossil.json --dry-run` 预览补丁）：90% 以上的容器搬家、字段改名、分/元单位切换与 HTML DOM 改版可在几毫秒内 **0-Token 自动修复**，旧版本会自动备份至同级 `.history/` 目录。
  2. **若提示 `Ambiguous drift on field ... refusing blind 0-token guess`**：说明新版页面同时出现了多个同类型、同数值量级且无词干区分的近似字段（例如同时出现两个金额列得分差距 `< 0.08`）。为防止财务/业务数据配错列，0-Token 自愈器触发了安全熔断——此时可设置 `WEBFOSSIL_LLM_API_KEY` 让语义自愈器消歧，或执行一次 `webfossil compile --samples` 指定精确锚点。

---

## 三、 客观物理边界声明（什么场景不该用 WebFossil？）

我们坚持诚实说明工具的物理边界，帮助开发者在第一秒做出正确的技术选型：

| 业务场景类别 | 适用度 | 客观技术原因与推荐方案 |
| :--- | :---: | :--- |
| REST / GraphQL / NDJSON / XSSI 接口后台 | **✅ 极佳** | 毫秒级逆向锁定路径与强类型分页，日常重放 0 Token |
| Next.js (Pages & RSC) / Nuxt / React / Islands 现代站点 | **✅ 极佳** | 直接穿透提取内嵌 JSON 状态树，比脆弱的 CSS 选择器稳健得多 |
| 传统 HTML `<table>` / Tailwind 卡片墙 / RSS / Atom XML | **✅ 极佳** | 支持值形态推断、跳过置顶赞助广告与 DOM 改版 0-Token 自愈 |
| 已登录高价值企业 SaaS / 内网系统 / Cloudflare 保护阅读态 | **✅ 适用 (`L2`)** | 校验“真实浏览器 TLS + 会话 Cookie”（占 95% 主流风控），配合 `--cdp auto` 免重登且快 23~67 倍 |
| **一次性动态混淆 JS 虚拟机（VM）反重放网关（如瑞数 / Kasada）** | **❌ 不适用 (5%)** | 每次点击均生成一次性即焚密文并主动检测调试器，物理上不可录制重放；合规工具绝不做逆向破解 |
| **大规模高并发匿名对抗商业强反爬站点** | **❌ 不适用** | 单机真实个人浏览器会话不适合每秒百次匿名并发抓取；请采购官方商业 API |
| **Canvas / WebGL 自绘文字或私有字体乱码映射** | **❌ 不适用** | DOM/网络包中无明文语义字符（如像素级防爬文库），需使用视觉 OCR 多模态方案 |
| **Protobuf / gRPC-Web / 全密文 AES 私有二进制响应** | **❌ 不适用** | 网络载荷非明文结构化文本且 DOM 未渲染完整列表时，无法直接做逆向值溯源 |
| **多步有状态表单填写与高风险写事务提交（如自动发帖/转账）** | **⚠️ 不推荐** | `WebFossil` 专注于高确定性的**数据读取与查询固化**；外部平台发帖或写事务应保留人工审核确认 |

---

> **返回首页**：[English README](../README.md) · [简体中文首页](../README.zh-CN.md) · [实战上手指南](./quickstart.md)
