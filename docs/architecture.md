> **文档导航**：[English README](../README.md) · [简体中文首页](../README.zh-CN.md) · [实战上手指南](./quickstart.md) · **五层架构白皮书** · [排障与能力边界](./troubleshooting.md)

# WebFossil 五层轻量化架构与自愈算法白皮书

> **核心理念**：*Explore once in your daily Chrome. Replay 10,000x at \$0 token cost — auto-heal only when the website drifts.*
> 用日常已登录浏览器的一次真实访问，自动逆向编译为 **0 Token 消耗、毫秒级确定性重放** 的本地固化包（`.fossil.json`）与 Agent Skill；仅当网页或接口改版触发数据契约熔断时，按需启动带歧义安全锁的双模自愈。

---

## 一、 三条底层工程铁律

1. **零运行时第三方依赖（`dependencies = []`）**：核心引擎 100% 基于 Python 3.11+ 标准库实现（连 RFC 6455 CDP WebSocket 帧编解码与 HTML/XML 状态树解析均为纯标准库），安装 `< 0.3s`，冷启动 `< 30ms`，绝不捆绑数百 MB 浏览器二进制。
2. **数据溯源与热连接池复用优于盲目视觉点击**：同机实测提取 561 KB 的 `github.com/trending` 全部 13 个仓库时，内置侧边栏浏览器智能体需 **`18.00s` + `54,013 Tokens`**；而 `WebFossil L2` 直接复用已打开 Chrome 的 **HTTP/2 & QUIC TLS 热连接池**在内存内执行同源 `window.fetch`，热连接仅需 **`269 ms`（快 `67` 倍）+ `0 Token`**。
3. **契约先行，验证后落盘（Verify-Before-Commit）**：严禁将 HTTP 200 未登录提示页静默当作空数组写出，严禁在强风控站点裸降级 Python TLS 自爆封号，严禁在多列打平时盲猜覆盖配置。

---

## 二、 五层核心编译与运行流水线

```mermaid
flowchart LR
    A["1. 流量捕获与会话层<br/>(HAR / --cdp auto 直连主 Chrome)"] --> B["2. 九协议同构逆向编译器<br/>(方差探路 / 样本倒排 / WAF 识别)"]
    B --> C["3. 固化产物 (.fossil.json)<br/>(请求规约 + 路径 + 值指纹 + 契约)"]
    C --> D["4. 分级零 Token 执行引擎<br/>(L1 HTTP / L2 浏览器借壳 / L3 SSR)"]
    D --> E{"DataContract 契约门禁"}
    E -- "校验通过" --> F["结构化 JSON / SKILL.md / 双工具 MCP"]
    E -- "AUTH / WAF 挑战" --> G["第 1 秒安全熔断 (拒绝静默污染)"]
    E -- "SCHEMA_DRIFT" --> H["5. 带歧义锁的双模自愈器<br/>(0-Token 拓扑指纹 + 可选 LLM)"]
    H -- "重验通过 + .history 备份" --> C
```

### 第 1 层 · 流量输入与零重登浏览器会话层 (`capture.py`, `browser.py`)

* **日常主 Chrome 免重登发现 (`--cdp auto`)**：自动扫描 macOS / Linux / Windows 官方 Chrome / Edge / Brave 数据目录下的 `DevToolsActivePort` 文件，无需重启主浏览器即可挂载现有登录态，并在重放时通过 `sync_cdp_credentials` 动态同步最新会话。
* **交互式增量录包 (`--interactive`, `--click`)**：只采集用户点击筛选/查询按钮时间窗内的新增网络交换，并自动剪枝静态资源（JS/CSS/字体/图片）与统计埋点噪音。
* **纯标准库 RFC 6455 客户端 (`MinimalCdpSocket`)**：原生处理 7/16/64-bit WebSocket 帧掩码、分片重组与 `Ping -> Pong` 心跳。

### 第 2 层 · 零特判九协议解包与逆向编译器 (`payload.py`, `html_dom.py`, `learner.py`, `compiler.py`)

代码库 **0 行特定域名硬编码**，将现代与传统 Web 的 9 类载荷统一归一化为同构 JSON AST 进行搜寻：

| # | 协议 / 前端架构类别 | 解包机制 (`source_kind`) |
| :-: | :--- | :--- |
| 1 | 标准 REST / GraphQL / XSSI JSON | 自动剥离 `)]}',` 等 XSSI 防护前缀并递归索引对象数组 (`json`) |
| 2 | 流式 NDJSON / JSON Lines | 按行容错聚合流式分块记录 (`ndjson`) |
| 3 | Next.js Pages Router | 提取 `<script id="__NEXT_DATA__">` Hydration 树 (`nextjs_data`) |
| 4 | Next.js App Router (RSC Flight) | 拼接还原 `self.__next_f.push([...])` 流式内嵌载荷 (`rsc_flight`) |
| 5 | Islands / Inertia 组件级 SSR | 自动反转义提取 `data-props` / `data-page` JSON 属性 (`html_embedded_json`) |
| 6 | React / 现代 SSR 内嵌 JSON 脚本 | 解析 `<script type="application/json">`（如 `embeddedData`）(`html_embedded_json`) |
| 7 | 全局 Window 状态挂载 | 括号平衡扫描 `window.__INITIAL_STATE__` / `__NUXT__` 等 (`window_state`) |
| 8 | Schema.org 结构化元数据 & XML 源 | 解析 `application/ld+json` 及跨命名空间 RSS 2.0 / Atom `<entry>` (`json_ld` / `xml_feed`) |
| 9 | 传统 / Tailwind / 跨行嵌套 HTML DOM | 递归表格发现、`<tr class="athing">` 主副行配对、叶子密度外框过滤 (`html_dom`) |

* **免样本 `learn` 算法**：综合记录数、跨行信息熵/方差（自动过滤恒定 `score=1.0`）、**共识中位数代表行（Consensus Medoid Row，自动跳过第 0 条异构赞助广告）**、嵌套深度惩罚与值形态（货币、时间、链接）自动合成提取规约。
* **WAF 防自爆识别 (`detect_waf_signals`)**：编译期扫描响应头与 Cookie（如 `cf-ray`, `cf_clearance`, `ak_bmsc`, `datadome`, `_pxhd`, `incap_ses`），一旦命中立即标记 `waf_protected = True` 并强制锁定 `l2_cdp_fetch`。

### 第 3 层 · 数据契约与静默故障分类器 (`contract.py`)

每次重放后，按编译期生成的 `DataContract` 严格区分三类失败，杜绝静默数据污染：
* `auth_expired`：HTTP 401/403、302 跳转 `/login` 或 `/sso`、以及 **HTTP 200 业务层未登录陷阱**（如 `{"code": 40101, "msg": "请先登录"}`）。
* `anti_bot_challenge`：HTTP 429/503 风控页、WAF 防自爆主动阻断裸 Python 降级、或真实人机验证挑战页（同时排除正常 HTTP 200 内容页脚本内含 `hcaptcha` 字符串的误报）。
* `schema_drift`：排除登录与风控墙后，原路径提取为空或字段非空有效率低于契约阈值（默认 `0.5`），精准移交自愈器。

### 第 4 层 · 分级零 Token 重放与强类型自动翻页 (`runner.py`)

| 执行层级 | 传输机制 | 典型延迟 | 适用目标 |
| :---: | :--- | :---: | :--- |
| **`L1` (`l1_http`)** | 纯标准库 `urllib` 直连 JSON/XML API | `50 – 300 ms` | 无强 WAF 绑定的公开接口、内部微服务、Token API |
| **`L2` (`l2_cdp_fetch`)** | 在已打开主 Chrome 内执行同源 `window.fetch` | **`269 – 780 ms`** | **已登录 SaaS 后台、前端动态签名站点、Cloudflare/WAF 保护站点** |
| **`L3` (`l3_ssr_html`)** | 纯标准库拉取 HTML 后穿透解包 SSR 状态或 DOM | `300 – 1900 ms` | 无独立 XHR 的服务端渲染网页、静态服务器定时任务 |

* **多协议自动翻页 (`--max-pages N`)**：自动识别 Cursor 游标、Offset 偏移量以及嵌套在 GraphQL POST Body 中的强类型 `variables.page` 页码；支持 `1.1s~2.0s` 拟人节律随机抖动与重复尾页哈希去重防死循环。

### 第 5 层 · 带歧义熔断锁的双模自愈与恒定双工具 MCP (`healer.py`, `exporter.py`, `mcp_server.py`)

* **第一级：0-Token 拓扑与值指纹自愈 (`fingerprint_0token`)**：综合 `FieldFingerprint`（类型签名、固定前缀如 `ORD-`、正则形态、数值量级对数距离、历史样本重合度、键名词干重合度及 `div_100` 分/元比例探测）在毫秒内重定位迁移后的数组容器与重命名字段。
* **歧义安全锁 (`Ambiguity Margin Guard = 0.08`)**：当新版载荷中出现两个同类型、同数值量级且无历史值或词干区分的候选列（差值 `< 0.08`）时，**强制拒绝盲猜**并提示人工确认或启用 LLM 语义消歧，绝不张冠李戴。
* **第二级：可选 LLM 语义自愈 (`llm_semantic`)**：配置 `WEBFOSSIL_LLM_API_KEY` 后，对高度异构改版自动裁剪出 `< 800 Tokens` 的脱敏骨架求解补丁，同样必须通过 `DataContract` 校验并将旧配置备份至 `.history/` 后才原子落盘。
* **恒定上下文 MCP 与物理隔离脚本**：`webfossil mcp` 始终只暴露 `list_fossils` 与 `run_fossil` 两个 stdio 工具；`webfossil export` 生成的 `run_skill.py` 在 `html_dom` 模式下自动内联纯标准库解析器，在 `python3 -I` 绝对隔离环境下零依赖直跑。

---

> **下一步阅读**：查看运行时所有诊断码的标准处置流程与项目物理适用边界，请前往 **[排障与能力边界](./troubleshooting.md)**。
