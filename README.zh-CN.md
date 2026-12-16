<div align="center">

# WebFossil 🦴⚡

**直接复用你日常已登录的主 Chrome 探路一次，编译为 0 Token 消耗的确定性技能 —— 实测比内置侧边栏浏览器快 23~67 倍，支持强风控防自爆与改版自动热自愈。**

**[English](./README.md)** · **[简体中文](./README.zh-CN.md)** · **[实战上手指南](./docs/quickstart.md)** · **[五层架构白皮书](./docs/architecture.md)** · **[排障与能力边界](./docs/troubleshooting.md)**

[![CI](https://github.com/qinghuanandejiangshi/webfossil/actions/workflows/ci.yml/badge.svg)](https://github.com/qinghuanandejiangshi/webfossil/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Runtime Deps](https://img.shields.io/badge/runtime_deps-0_(纯标准库)-22c55e.svg)](./pyproject.toml)
[![Measured Speedup](https://img.shields.io/badge/vs_侧边栏浏览器-实测快_23x--67x-0ea5e9.svg)](#真机同台实测对比侧边栏浏览器-vs-webfossil)
[![Agent Native](https://img.shields.io/badge/Agent-SKILL.md_%2B_双工具_MCP-a855f7.svg)](./SKILL.md)
[![Typed](https://img.shields.io/badge/PEP_561-py.typed-64748b.svg)](./src/webfossil/py.typed)
[![Glama MCP Server](https://glama.ai/mcp/servers/qinghuanandejiangshi/webfossil/badges/score.svg)](https://glama.ai/mcp/servers/qinghuanandejiangshi/webfossil)
[![License: MIT](https://img.shields.io/badge/License-MIT-eab308.svg)](./LICENSE)

<br/>

<img src="./assets/demo.gif" alt="WebFossil 实测演示：269ms vs 18.00s 侧边栏实测对比、WAF 防自爆护盾与 0-Token 改版热自愈" width="100%"/>

<sub>
  <a href="#真机同台实测对比侧边栏浏览器-vs-webfossil">同台实测跑分</a> •
  <a href="#核心架构与工作原理">工作原理</a> •
  <a href="#30-秒零配置快速体验">30 秒体验</a> •
  <a href="#标准生产工作流">生产工作流</a> •
  <a href="#cli-全命令速查表">命令速查表</a> •
  <a href="#公网盲测矩阵14--14-异构站点全通过">14/14 公网盲测</a>
</sub>

</div>

---

## 真机同台实测对比：侧边栏浏览器 vs WebFossil

在真实业务中，让 AI Agent 持续操作网页或提取已登录后台数据长期卡在三大痛点：
1. **隔离侧边栏每次都要二次重登**：各类电脑 Agent 内置的空白侧边栏 Webview 与你的日常浏览器完全隔离，企业 SSO、飞书/企微扫码、2FA 后台每次都得重新登录甚至被风控拦截。
2. **视觉 / DOM 循环既慢又烧 Token**：哪怕页面结构从未变化，每次重跑仍要截图、抽几十 KB DOM 发往云端大模型推理。
3. **传统裸 Python 爬虫易触发 WAF 封号且改版静默污染**：拿浏览器的 `cf_clearance` Cookie 配 Python `urllib` 的 TLS 指纹发包会立即触发 Cloudflare 封禁；接口或前端改版后更常出现 HTTP 200 空数组静默写入下游。

我们在同一台 macOS 本机上，针对实时公网页面 `https://github.com/trending`（561 KB HTML，完整提取全部 13 个热门仓库）进行了严格控制变量的同台实测：

| 执行方案 | 单页真实实测耗时 | 单页 Token 消耗 | 登录态与强风控表现 | 网页 DOM / 接口改版表现 |
| :--- | :---: | :---: | :--- | :--- |
| **Agent 内置侧边栏浏览器**<br/>*(实测：Flash 模型一步直出无弯路)* | **18.00 秒** | **54,013 Tokens**<br/>*(含截图与 19 KB DOM 上传)* | 隔离空白沙盒需二次重登；常被企业 SSO 拦截 | 每次重复耗费云端视觉/DOM 多轮推理 |
| **传统手写 Python 爬虫** | 1.17 秒 – 1.99 秒 | 0 Tokens | Python TLS 握手配浏览器 Cookie 极易主动触发 WAF 封号 | **HTTP 200 静默产出空值/脏数据**，人工重写 |
| **WebFossil `L3` (纯标准库 HTTP)**<br/>*(适合无头服务器 / CI 定时巡检)* | **1.17 秒 – 1.99 秒**<br/>*(**快 9 ~ 15 倍**)* | **0 Tokens (\$0.00)** | 纯净标准库直连公开页或 Token 鉴权接口 | **契约门禁精准拦截 + 0-Token 指纹热自愈** |
| **WebFossil `L2` (复用日常主 Chrome)**<br/>*(实测：`--cdp auto` 在线会话)* | **0.27 秒 – 0.78 秒**<br/>*(**实测快 23 ~ 67 倍**)* | **0 Tokens (\$0.00)**<br/>*(页面 0 字节外发大模型)* | **免重登直连主 Chrome (`--cdp auto`) + 热连接池 + WAF 防自爆护盾** | **契约门禁拦截 + 歧义受控的 0-Token / LLM 双模自愈** |

> [!TIP]
> **为什么在已打开的日常 Chrome 中运行 `WebFossil L2`（热连接 `269 ms` / 中位数 `779 ms`）甚至比裸跑 Python `urllib`（`1,168 ms`–`1,995 ms`）还要快？**
> 因为你已经打开的主浏览器与目标站点保持着现成的 **HTTP/2 & QUIC TLS 热连接池**（省去冷启动 DNS、TCP 与 TLS 握手开销），`WebFossil` 直接在内存上下文调用 `window.fetch`（零新开标签页渲染、零截图传输），并在本地 `< 5 ms` 完成结构化解包。

---

## 核心架构与工作原理

```mermaid
flowchart LR
    A["日常已登录主 Chrome<br/>(--cdp auto / HAR)"] --> B["零特判九协议<br/>同构逆向编译器"]
    B --> C[".fossil.json 固化包<br/>(提取路径 + 值指纹 + 数据契约)"]
    C --> D["0-Token 分级重放器<br/>(L1 HTTP / L2 浏览器借壳 / L3 SSR)"]
    D --> E{"DataContract 契约门禁"}
    E -- "校验通过" --> F["干净 JSON / SKILL.md /<br/>恒定双工具 MCP"]
    E -- "登录过期 / WAF 墙" --> G["第 1 秒安全熔断<br/>(保护账号与 IP 不自爆)"]
    E -- "字段 / DOM 改版" --> H["带歧义安全锁的双模自愈器<br/>(0-Token 拓扑指纹 + 可选 LLM)"]
    H -- "重验通过原子落盘" --> C
```

### 六大核心工程壁垒

| 核心能力 | 解决什么痛点 & 底层机制 |
| :--- | :--- |
| **1. 告别侧边栏二次重登 (`--cdp auto`)** | 在日常 Chrome/Edge/Brave 打开 `chrome://inspect/#remote-debugging` 打勾开启一次，无需重启浏览器即可通过官方 `DevToolsActivePort` 直连复用已登录会话，**100% 本地运行，零凭证上云**。 |
| **2. 强风控“防自爆护盾” (WAF Shield)** | 编译期自动识别 **Cloudflare (`cf-ray`/`cf_clearance`)、Akamai、DataDome、PerimeterX、Imperva**，自动锁定 `l2_cdp_fetch`（真实 Chrome TLS 栈 + `1.1s~2.0s` 拟人抖动节律），**严禁降级为裸 Python `urllib` 引发指纹错位封号**。 |
| **3. 零特判九协议通用解包引擎** | **0 行特定域名硬编码**，纯标准库通吃 REST/GraphQL/XSSI JSON、NDJSON、Next.js `__NEXT_DATA__`、Next.js App Router `self.__next_f.push` RSC 流、Islands/Inertia (`data-props`/`data-page`)、`<script type="application/json">`、`JSON-LD`、RSS/Atom XML 及 HTML DOM（自适应 UTF-8 / GB18030）。 |
| **4. 检索交互编译、自动翻页与正文/附件深挖** | 编译期支持自动填词与点击排序（`--fill`、`--click`）并逆向参数化（`--param q=...`）；支持 Cursor/Offset/GraphQL 翻页，以及 **`--follow-details` 详情页全文穿透与 `.pdf/.doc/.xlsx` 附件一键下载落盘**（实测 3 篇正文+双附件下载仅 `1.01 秒`、`0 Token`）。 |
| **5. 防 HTTP 200 静默污染 + 歧义熔断自愈** | 严格区分 `auth_expired`（如 HTTP 200 返回 `{"code": 40101, "msg": "请先登录"}`）、`anti_bot_challenge` 与 `schema_drift`。毫秒级 0-Token 修复容器迁移、字段改名与 DOM 重构；遇到多个同量级金额列打平时，**`Ambiguity Margin Guard (0.08)` 强制拒绝盲猜**。 |
| **6. 零第三方运行时依赖 + 恒定双工具 MCP** | `dependencies = []`（100% Python 3.11+ 标准库）。一键导出脱敏 `SKILL.md` + 物理隔离单文件 `run_skill.py`；或通过 `webfossil mcp` 以恒定 **2 个聚合工具**（`< 250` Tokens 上下文开销）托管数百个网站技能。 |

---

## 30 秒零配置快速体验

运行内置五阶段本地动态靶场（无需 API Key、无需联网、无需配置浏览器）：

```bash
uv run webfossil demo
```

直接重放仓库自带的真实公网固化配方：

```bash
uv run webfossil run recipes/github-trending.fossil.json --json
```

安装为本机全局命令行工具：

```bash
uv tool install .
webfossil --version
```

---

## 标准生产工作流

### 第 1 步 · 选择浏览器会话接入模式（模式 A 或 模式 B 二选一）

* **模式 A — 直接复用日常正在用的主 Chrome（90% 日常主力首选 · 零二次重登）**：
  直接借用你主浏览器里现成登好的几十个账号与 `HTTP/2` 热连接池。在日常 Chrome / Edge / Brave 打开 `chrome://inspect/#remote-debugging` 勾选一次，执行长连接桥接授权（弹窗点 **1 次「允许」**，后台心跳保活不过期，只要不退 Chrome 或跑 `--stop` 全天 `0` 重复弹窗）：
  ```bash
  webfossil browser --authorize
  webfossil browser --check
  ```
* **模式 B — 独立持久化工作浏览器（10% 专职定时巡检 / 小号物理隔离备选）**：
  首次打开确实像新窗口一样需手动登录 1 次，**但与 Agent 内置侧边栏浏览器仍有四大本质区别**：① 调用本机**原装正版 Chrome**（无 `--enable-automation` 标记，企业 SSO 与扩展插件 100% 正常，不被拦截报“此浏览器不安全”）；② 第 2~10,000 次执行走 **`0.27s + 0 Token`** 编译重放，而非侧边栏每次 `18s + 5.4万 Token` 截图上云；③ 登录 1 次永久落盘在 `~/.webfossil/browser-profile`（`0700` 权限），Claude Code、Cursor 与凌晨 `cron --headless` 后台静默任务可跨工具共用，且个人日常主窗口 **0 弹窗、0 调试提示条**：
  ```bash
  webfossil browser --port 9333 --url "https://target-portal.example.com"
  # 后续 learn / compile / run 传 --cdp http://127.0.0.1:9333（首次登录后可加 --headless 静默跑）：
  webfossil browser --port 9333 --stop
  ```

> [!IMPORTANT]
> **纯本地安全边界**：Chrome 调试套接字严格仅绑定本机 `127.0.0.1` Loopback。执行 `webfossil export` 或开启 `--redact` 保存时，`Cookie`、`Authorization` 等敏感请求头会自动剥离为 `<REDACTED>`，可直接安全提交进团队 Git 仓库。

### 第 2 步 · 一键编译固化任意后台操作（`learn` 或 `compile`）

```bash
# 方式 A：交互式增量录包 —— 去主 Chrome 点一下“查询/筛选”按钮，回终端按回车，瞬间固化并导出 Skill！
webfossil learn \
  --cdp auto \
  --interactive \
  --name refund-orders \
  --goal "提取退款订单号、金额(元)和退款原因" \
  --export-skill ./skills/refund-orders

# 方式 B：传入页面肉眼可见的 1 条真实值进行 100% 精确制导编译
webfossil compile \
  --har portal.har \
  --name refund-orders \
  --goal "精确提取退款订单" \
  --samples '[{"order_id": "ORD-2026-9001", "amount": 199.5, "reason": "尺码偏小"}]'
```

### 第 3 步 · 0 Token 极速翻页、详情正文/附件穿透与改版热自愈

```bash
# 复用主 Chrome 已登录会话与 HTTP/2 连接池 (--cdp auto)，自动翻页去重并在改版时热自愈
webfossil run refund-orders.fossil.json --cdp auto --max-pages 5 --auto-heal --json

# 二级深挖：动态传参检索 + 自动点进前 3 条详情页抽正文 + 自动把 PDF/Word/Excel 附件下载到本地（实测 ~1.0 秒，0 Token！）
webfossil run notice-search.fossil.json --param q="医疗器械" --limit 3 --follow-details --download-attachments ./downloads --json
```

### 第 4 步 · 挂载至任意 AI 编程助手（恒定双工具 MCP）或 Python SDK

在 **Claude Code、Cursor、Codex、Windsurf 或 Antigravity** 的 MCP 配置中加入：

```json
{
  "mcpServers": {
    "webfossil": {
      "command": "webfossil",
      "args": ["mcp", "--dir", "/Users/yourname/.webfossil/fossils"]
    }
  }
}
```

或者作为带完整 PEP 561 类型提示的零依赖 Python SDK 直接嵌入业务代码（见 [`examples/sdk_quickstart.py`](./examples/sdk_quickstart.py)）：

```python
from webfossil import Fossil, run_fossil

fossil = Fossil.load("recipes/github-trending.fossil.json")
result = run_fossil(fossil, cdp_endpoint="auto", auto_heal=True)
if result.ok:
    print(f"成功提取 {len(result.records)} 条记录，耗时 {result.elapsed_ms} ms (0 Token)")
```

---

## CLI 全命令速查表

| 子命令 | 核心用途 | 常用参数 |
| :--- | :--- | :--- |
| `webfossil demo` | 运行离线五阶段动态靶场（免样本编译 → 自动翻页 → 登录陷阱拦截 → API/HTML 自愈） | `--keep-artifacts <dir>` |
| `webfossil browser` | 检查日常主 Chrome `DevToolsActivePort` 状态，或启动/关闭独立持久化浏览器 | `--check`, `--port 9222`, `--stop` |
| `webfossil learn` | 免手抄样本，支持填搜索框/点击排序从实时 CDP 或 HAR 自动探路编译 | `--cdp auto`, `--interactive`, `--fill`, `--click` |
| `webfossil compile` | 基于页面可见文本或 JSON 样本锚点进行 100% 确定性精确编译 | `--samples`, `--fill`, `--click`, `--prefer-browser` |
| `webfossil inspect` | 剪枝 HAR 静态/埋点噪音，并按样本溯源得分排序候选接口 | `--samples`, `--sample-text`, `--top 5` |
| `webfossil run` | 0 Token 确定性重放（含自动翻页、详情正文穿透、附件下载与改版自愈） | `--cdp auto`, `--follow-details`, `--download-attachments` |
| `webfossil heal` | 针对改版响应执行双模漂移自愈（支持预览补丁与 `.history/` 自动备份） | `--dry-run`, `--from-body`, `--prefer-llm` |
| `webfossil export` | 导出自动脱敏的 Agent `SKILL.md` + 零依赖物理隔离单文件 `run_skill.py` | `--out-dir <dir>`, `--embed-auth` |
| `webfossil mcp` | 启动恒定仅暴露 `list_fossils` 与 `run_fossil` 两个工具的 stdio MCP 服务 | `--dir <fossils_dir>` |

---

## 公网盲测矩阵（`14 / 14` 异构站点全通过）

在 **0 行特定网站规则硬编码** 的前提下，通过 [`benchmarks/live_matrix.py`](./benchmarks/live_matrix.py) 对 14 个架构迥异的真实公网目标完成盲测验证，并在 [`recipes/`](./recipes) 目录附带 5 个开箱即用的脱敏配方：

* **内置即用配方**：[`github-trending.fossil.json`](./recipes/github-trending.fossil.json) · [`hacker-news.fossil.json`](./recipes/hacker-news.fossil.json) · [`hn-algolia-frontpage.fossil.json`](./recipes/hn-algolia-frontpage.fossil.json) · [`hf-daily-papers.fossil.json`](./recipes/hf-daily-papers.fossil.json) · [`crates-summary.fossil.json`](./recipes/crates-summary.fossil.json)

<details>
<summary><b>展开查看完整 14 大真实公网架构与协议盲测明细表（点击展开）</b></summary>

<br/>

| # | 真实公网目标 | 前端 / 接口架构类型 | 通过的核心极端场景考验 | 结果 |
| :-: | :--- | :--- | :--- | :-: |
| 1 | `crates.io` | 纯客户端渲染 SPA（真实 Chrome CDP 录包） | 从首屏几十个并发请求中自动剥离锁定 `/api/v1/summary` 并降维至 L1 JSON 直连 | ✅ 通过 |
| 2 | `graphql.anilist.co` | GraphQL `POST` 接口 | 同 URL 多 Query 消歧 + 强类型 `variables.page` 连续 3 页自动翻页合并 | ✅ 通过 |
| 3 | `huggingface.co/papers` | Islands 架构 SSR (`data-props`) | 自动穿透 HTML 转义属性解包组件级 Hydration JSON 状态树 | ✅ 通过 |
| 4 | `github.com/.../issues` | React 内嵌 `<script type="application/json">` | 在深层 `react-app.embeddedData` 中精准定位高方差业务 Issue 列表 | ✅ 通过 |
| 5 | `en.wikipedia.org` | 超密多表格 SSR HTML（单页 10+ 张表） | 准确锁定主数据表，并避免页面脚本内含 `hcaptcha` 字符串引发误报 | ✅ 通过 |
| 6 | `dev.to` | 含第 0 条赞助商广告卡片的信息流 HTML | 共识中位数代表行（Medoid）算法自动跳过首条异构广告卡片 | ✅ 通过 |
| 7 | `v2ex.com` | 多层嵌套外框容器的社区 HTML | 叶子密度过滤器自动剔除 628 节点的巨型外层包裹框，精准命中帖子行 | ✅ 通过 |
| 8 | `news.ycombinator.com` | 远古跨行拆分嵌套 `<table>`（Hacker News） | 自动配对 `<tr class="athing">` 与副行元数据，并过滤动态数字 ID | ✅ 通过 |
| 9 | `github.com/trending` | Tailwind 原子类卡片墙（561 KB HTML） | L2 热连接实测 `269 ms` 抽完 13 个仓库（比 `18.00 s` 侧边栏浏览器快 `67` 倍） | ✅ 通过 |
| 10 | `books.toscrape.com` | 传统电商商品网格 HTML | 值形态推断自动提取 `£51.77` 价格、完整书名与详情链接 | ✅ 通过 |
| 11 | `lobste.rs` | 语义化 `<ol>` 科技资讯列表 | 零样本启发式探路一步提取标题、外链与标签 | ✅ 通过 |
| 12 | `pypi.org` | RSS 2.0 XML 订阅源 | 纯标准库自动将 XML `<item>` 归一化为同构记录列表 | ✅ 通过 |
| 13 | `github.com/python/cpython` | Atom 命名空间 XML 订阅源 | 跨 XML Namespace 自动提取 `<entry>` 与 `<link href>` 属性 | ✅ 通过 |
| 14 | `registry.npmjs.org` | 单条 80+ 字段的深层 REST 搜索接口 | 跨行方差加分与深度惩罚自动避开恒定 `score=1.0` 与深层头像噪音字段 | ✅ 通过 |

</details>

---

## 诚实工程边界：95% 黄金适用区 vs 5% 物理禁区

`WebFossil` 的定位是**合法复用个人/企业自有浏览器会话的确定性编译基础设施**，绝非黑灰产逆向破解爬虫。我们坚持在首屏诚实划清物理能力边界：

* **✅ 完美解决的 95% 黄金适用场景**：
  * **会话与 TLS 指纹绑定型站点 (`L2`)**：企业 SSO / 2FA 内网系统、各类已登录 SaaS 后台，以及受 **Cloudflare (`cf_clearance`)、Akamai、DataDome** 等校验“真实浏览器 TLS 握手 + 已登录会话”保护的站点（通过 `--cdp auto` 单长连接多路复用桥接，仅需点 1 次允许即可全天零弹窗复用主 Chrome 原生网络栈）。
  * **全谱系现代与传统数据面 (`L1` / `L3`)**：REST、GraphQL 强类型翻页、Next.js `__NEXT_DATA__` 与 RSC 流、Islands `data-props`、RSS/Atom XML、复杂 HTML 表格，以及二级详情页正文穿透与 `.pdf`/`.doc`/`.xlsx` 附件自动落盘。
* **⛔ 明确不越界的 5% 物理与合规禁区**：
  * **一次性动态混淆 JS 虚拟机（VM）反重放系统**：如部分金融/顶配安全网关（类似瑞数 / Kasada 动态多态防护），每次点击均由混淆虚拟机生成一次性即焚密文并主动对抗 DevTools 调试器挂载——物理上不支持静态录制重放，本项目亦绝不提供任何逆向补环境破解。
  * **无明文像素渲染与全密文二进制流**：纯 `<canvas>` / WebGL 像素绘字、私有加密字体映射，或无 DOM 明文的 Protobuf / 全密文 AES 私有二进制响应。
  * **人机验证码绕过与高风险写事务 RPA**：遇验证码挑战第 1 秒停机交由人工确认（绝不自动破解绕过），且专注于高确定性的查询/检索/详情/附件提取，不做自动发帖或转账等高风险写操作。

---

## 文档与工程治理导航

| 文档 / 脚本 | 内容说明 |
| :--- | :--- |
| [English Flagship README (`README.md`)](./README.md) | 英文主文档、实测基准与全球社区导航 |
| [实战上手与 Agent 集成 (`docs/quickstart.md`)](./docs/quickstart.md) | 主 Chrome `--cdp auto` 开启步骤、`learn` vs `compile` 选型、MCP 与 SDK 范例 |
| [五层架构与自愈算法白皮书 (`docs/architecture.md`)](./docs/architecture.md) | 九协议解包引擎、分级重放、契约分类器与带歧义安全锁的双模自愈原理 |
| [常见排障与物理能力边界 (`docs/troubleshooting.md`)](./docs/troubleshooting.md) | 四大 `failure_kind` 处置手册、WAF 防自爆说明与诚实的适用边界声明 |
| [Python SDK 快速示例 (`examples/sdk_quickstart.py`)](./examples/sdk_quickstart.py) | 可直接运行的端到端 Python SDK 调用与自愈演示脚本 |
| [贡献指南](./CONTRIBUTING.md) · [安全策略](./SECURITY.md) · [更新日志](./CHANGELOG.md) | 零依赖红线约束、凭证自动脱敏规范与版本演进记录 |

## 开源协议

MIT © [William Echo (Jinyang Zhao)](./LICENSE)
