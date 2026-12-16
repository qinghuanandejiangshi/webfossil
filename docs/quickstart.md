> **文档导航**：[English README](../README.md) · [简体中文首页](../README.zh-CN.md) · **实战上手指南** · [五层架构白皮书](./architecture.md) · [排障与能力边界](./troubleshooting.md)

# WebFossil 实战上手与 Agent / SDK 集成指南

本指南带你从 **0 配置体验**、**零重登连接日常主 Chrome**、**交互式增量录包编译**，一直到接入 **Claude Code / Cursor / Codex / Antigravity** 及 **Python 数据管道**。

---

## 一、 安装与 30 秒本地自检

### 1. 全局 CLI 安装（推荐 `uv` 或 `pipx`）

```bash
uv tool install .
# 若你在本地修改源码调试，可使用可编辑安装：
uv tool install --force --editable .

webfossil --version
webfossil --help
```

### 2. 运行离线五阶段动态靶场

无需联网、无需 API Key，一键体验「140 请求剪枝免样本编译 → 自动翻页去重 → HTTP 200 未登录陷阱拦截 → 后端接口 v2 大改版 0-Token 自愈 → 传统 HTML DOM 重构自愈」全闭环：

```bash
webfossil demo
```

---

## 二、 两种浏览器接入模式（以及与 Agent 内置侧边栏的本质区别）

| 对比维度 | Agent 内置侧边栏浏览器 | **WebFossil 模式 A：日常主 Chrome**<br/>*(90% 个人主力首选)* | **WebFossil 模式 B：独立持久化 Chrome**<br/>*(10% 定时巡检 / 账号隔离备选)* |
| :--- | :--- | :--- | :--- |
| **1. 首次是否有现成登录态？** | ❌ 无（每次新沙盒均需重新扫码登录） | **✅ 有（直接共享日常已登录的全部账号）** | ❌ 首次需登录 1 次（之后永久保存磁盘） |
| **2. 第 2~10,000 次执行成本** | ❌ **每次 `18.00s + 54,013 Tokens`**（截图+DOM 上云） | **✅ `0.27s ~ 0.78s + 0 Token`**（页面 0 字节上云） | **✅ `0.27s ~ 0.78s + 0 Token`**（页面 0 字节上云） |
| **3. 企业 SSO 与扩展兼容性** | ❌ 嵌入式 Webview 常被 Google/SSO 拦截报错 | **✅ 原生主浏览器本尊，100% 兼容** | **✅ 原装正版 Chrome（无自动化标记），100% 兼容** |
| **4. 弹窗、提示条与后台静默** | 绑死在单一 IDE 侧边栏界面内 | 点 **1 次允许**全天保活（主窗口保留官方调试提示条） | **0 授权弹窗、0 提示条**；跨 IDE 与 `cron --headless` 静默共用 |

### 模式 A 操作步骤（仅需勾选一次，无需重启浏览器）

1. 在你平时正在使用的 Chrome / Edge / Brave 地址栏访问：`chrome://inspect/#remote-debugging`
2. 勾选开启远程调试（Chrome 官方仅在 `127.0.0.1` Loopback 写入 `DevToolsActivePort` 握手文件）。
3. 执行一次单长连接授权桥接（在 Chrome 弹窗点 **1 次「允许」**，后台即保持单连接多路复用，**后续全天调用 0 重复弹窗**）：
   ```bash
   webfossil browser --authorize
   webfossil browser --check
   ```
4. 此后所有 `learn`、`compile`、`run` 命令直接传入 `--cdp auto` 即可（静默零弹窗极速重放）。

> [!NOTE]
> **关于单次授权有效期与浏览器提示条的诚实说明**：
> * **无过期时间**：`webfossil browser --authorize` 建立的本地多路复用桥接器内置 45 秒 RFC 6455 心跳保活，**没有任何超时过期限制**——只要你不彻底退出 Chrome（`Cmd+Q`）、不点断开或执行 `webfossil browser --stop`，点 1 次允许即可全天无限次复用。
> * **提示条区别**：我们**绝不注入** Selenium/Playwright 的 `--enable-automation` 参数（因此 `navigator.webdriver` 保持 `false`，不会出现被网站识别的“正受到自动测试软件控制”标记）。但在**模式 A（连接日常主 Chrome）**保活期间，Chrome 官方出于安全透明策略会在窗口保留一条原生远程调试连接提示（带“停止/断开”按钮）；若你希望个人日常浏览窗口 **0 提示条、甚至连第 1 次授权弹窗都没有**，推荐使用下方的 **模式 B（独立持久化浏览器）**——登录一次后会话永久保存在本地磁盘，随开随用且完全不打扰主窗口。

### 模式 B 操作步骤（专职巡检脚本 / 测试小号物理隔离）

```bash
# 启动独立持久化 Profile (~/.webfossil/browser-profile, 权限 0700，0 弹窗 0 提示条)
webfossil browser --port 9333 --url "https://target-portal.example.com"

# 首次登录保存会话后，后续甚至可加 --headless 在凌晨定时任务中无窗口静默运行；用完优雅关闭：
webfossil browser --port 9333 --stop
```

---

## 三、 编译固化：该用 `learn` 还是 `compile`？

| 维度 | `webfossil learn`（免手抄样本） | `webfossil compile`（显式样本制导） |
| :--- | :--- | :--- |
| **输入方式** | 一句话自然语言 `--goal` | 页面上肉眼可见的 1 条 JSON `--samples` 或文本 `--sample-text` |
| **定位原理** | 跨行方差 + 共识中位数行（跳过置顶广告）+ 值形态推断 | 精确值倒排溯源（含 `199.5` 元 ↔ `19950` 分 `div_100` 自动对齐） |
| **最佳场景** | 90% 常规列表、信息流、工单看板、快速探路 | 同页含多张相似表格，或必须 100% 锁定指定列与自定义键名 |

### 1. 交互式增量 `learn`（强烈推荐配合 `--interactive`）

许多后台的数据接口只有在**点击“查询”按钮、切换筛选条件或点下一页**时才会触发。`--interactive` 只录制你点击瞬间产生的新增请求，彻底剔除首屏上百个无关包：

```bash
webfossil learn \
  --cdp auto \
  --interactive \
  --name daily-tickets \
  --goal "提取工单编号、标题、负责人和状态" \
  -o ./fossils/daily-tickets.fossil.json
```

终端提示录制开始后，切到 Chrome 点一下查询按钮，回终端按回车即可瞬间完成编译。

> [!TIP]
> **可选首轮 LLM 辅助命名**：默认在无任何 API Key 时使用 `0 Token` 方差与值形态引擎建模；若遇到字段名极度晦涩（如 `c1`, `ext_v2`）的遗留系统，可配置 `export WEBFOSSIL_LLM_API_KEY=sk-...`（支持 `WEBFOSSIL_LLM_BASE_URL` 与 `WEBFOSSIL_LLM_MODEL`），首轮仅花 `< 900 Tokens` 建立精准映射，后续一万次重放依然是 **0 Token**。

### 2. 显式样本锚点 `compile`（100% 精确制导）

```bash
webfossil compile \
  --cdp auto \
  --interactive \
  --name exact-refunds \
  --goal "精确提取实退金额与订单号" \
  --samples '[{"order_id": "ORD-2026-9001", "refund_yuan": 199.50}]' \
  -o ./fossils/exact-refunds.fossil.json
```

---

## 四、 接入 AI Coding Agents（MCP 与 `SKILL.md`）

### 1. 恒定双工具 MCP Server（推荐托管多个网站技能）

把所有 `.fossil.json` 放入统一目录（例如 `~/.webfossil/fossils`），写入客户端 MCP 配置：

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

> [!IMPORTANT]
> **零上下文膨胀设计**：无论目录里放了 3 个还是 300 个网站技能，`webfossil mcp` 永远只向大模型暴露 `list_fossils` 与 `run_fossil` 两个工具（总上下文开销 `< 250 Tokens`），新增 `.fossil.json` 无需重启 MCP 即刻生效。

### 2. 导出为可提交 Git 的独立 `SKILL.md` 技能包

```bash
webfossil export ./fossils/daily-tickets.fossil.json --out-dir ./skills/daily-tickets
```

导出的目录包含三个文件：
* `SKILL.md`：标准 Agent 技能说明、运行时可覆盖参数表与输出字段契约表；
* `daily-tickets.fossil.json`：**默认已将 `Cookie` / `Authorization` 脱敏为 `<REDACTED>`**，可安全进 Git 共享；
* `run_skill.py`：连 `webfossil` 包本身都不依赖的纯 Python 3.11+ 标准库单文件执行器（支持在 CI/服务器上通过环境变量 `WEBFOSSIL_AUTH_COOKIE` 注入会话）。

---

## 五、 Python SDK 编程调用

`webfossil` 原生附带 PEP 561 `py.typed` 完整类型注解，可直接嵌入任意 Python 业务脚本（完整可运行示例见 [`examples/sdk_quickstart.py`](../examples/sdk_quickstart.py)）：

```python
from webfossil import Fossil, run_fossil

fossil = Fossil.load("./fossils/daily-tickets.fossil.json")
res = run_fossil(fossil, cdp_endpoint="auto", max_pages=3, auto_heal=True)
if res.ok:
    for row in res.records:
        print(row)
else:
    print(f"Blocked [{res.diagnosis.failure_kind}]: {res.diagnosis.reason}")
```

---

> **下一步阅读**：想深入了解九协议解包、分级重放与歧义安全锁自愈算法，请查看 **[五层架构白皮书](./architecture.md)**；若遇到登录过期或风控拦截诊断码，请查阅 **[排障与能力边界](./troubleshooting.md)**。
