# XYB WorldNews Hub — Horizon 改造评审与 P0–P4 演进路线图

> **项目定位**：基于 `Thysrael/Horizon` 二次定制的 **小胰宝（XYB）全球胰腺癌、泛癌种、罕见病与 AI 前沿情报中枢**（XYB WorldNews Hub）。  
> **文档范围**：记录 Horizon → XYB WorldNews Hub 改造评审结论、五轨信息源采集架构、`custom_services` 统一扩展契约、实测可用信息源清单，以及 P0–P4 分阶段落地路线图。

---

## 1. Horizon → XYB WorldNews Hub 改造评审结论

### 1.1 原生能力复用评估

| 维度 | Horizon 原生能力 | XYB WorldNews Hub 复用/改造策略 |
|---|---|---|
| **Profile 驱动管线** | 支持多 Profile 独立评分、富化与去重阈值 | 新增 `pancreatic-cancer-news`、`oncology-rare-news`、`patient-community-voice` 三个医疗与病友 Profile，与 `tech-news` / `tech-blog` / `finance-news` 并存 |
| **多语言摘要输出** | `ai.languages: ["zh", "en"]` 双语生成 | 直接复用，支撑面向国内病友/临床团队的中文早报与海外合作方的英文简报 |
| **多通道分发** | CLI、Web UI（`xyb-hub-ui`）、Webhook（飞书/企微/Slack）、WeChat iLink、MCP Server | 直接复用；通过 `digest.category_groups` 划分为「胰腺癌核心动态」「泛癌种、罕见病与医疗媒体」「患者与社区声音」「AI 与技术前沿」四大板块 |
| **信息源采集层** | 原生支持 RSS、Google News、GitHub、HN、Reddit、OpenBB、Telegram、Twitter、GDELT | 医疗垂直领域存在反爬阻断、中文平台缺口及内部结构化库接入诉求，需引入**五轨采集架构**与 **`custom_services` 统一适配器** |

### 1.2 核心评审发现（问题与根因）

1. **部分医学/生物医药媒体直连 RSS 不可靠（已实测阻断）**：
   - `NCI Cancer Currents Blog`（`cancer.gov/syndication/rss`）、`Nature Cancer`（`nature.com/natcancer.rss`）、`Fierce Biotech`（`fiercebiotech.com/rss/xml`）均在直连采集时失败（403/404/WAF）。
   - `Endpoints News`（`endpts.com/feed/` → 301 跳转 `endpoints.news/feed/`）在代理出口下同样返回 CloudFront `HTTP 403`。
   - **对策**：统一通过 Google News RSS `site:` 定向查询替代（`site:cancer.gov "pancreatic cancer"`、`site:nature.com "pancreatic cancer"`、`site:fiercebiotech.com`、`site:endpoints.news OR site:endpts.com`），实测 100% 返回 `HTTP 200` 与 100 条最新条目。
2. **Reddit 在代理 IP 出口返回 `HTTP 403`**：
   - `r/pancreaticcancer`、`r/cancer`、`r/oncology`、`r/RareDiseases`、`r/MachineLearning` 在代理 IP 环境下被 Reddit 拦截。
   - **对策**：在 `data/config.xyb.example.json` 中默认设置 `reddit.enabled = false`，但保留全部 5 个 Subreddit 预设配置，待独立出口 IP 或 OAuth 凭据就绪后一键开启。
3. **中文医患社区与国内药监生态存在采集盲区**：
   - 微信公众号（肿瘤/胰腺癌科普大号）、小红书（病友真实诊疗与副反应分享）、中国药监局/CDE（突破性治疗与优先审评公示）均无原生 RSS。
   - **对策**：通过 Track 2（`okdataapi/wechat-rss`）、Track 3（`小红书2rss` + `DIYgod/RSSHub` sidecar）和 Track 5（`cde_watch`）分层补齐。
4. **内部临床试验数据资产尚未接入**：
   - 小胰宝自建 `osintel-pancrepal` CloudBase PSQL 已沉淀 **9,188 条**全球/中国胰腺癌临床试验结构化记录（含中国中心、靶点与招募状态），但缺少标准 HTTP JSON 接入层。
   - **对策**：引入 `sources.custom_services` 扩展契约，先落地通用 `http_json` 适配器（含认证、字段映射与 `content_template` 模板渲染），同步预留 `web_watch`、`cde_watch`、`facebook_bridge`、`pubmed_api` 适配器接口。
5. **缺少采集前健康门禁**：
   - 过去依赖完整跑批才发现个别源失效。
   - **对策**：新增 `scripts/check_sources.py`，在每日定时运行或修改配置前一键探活所有已启用的 RSS、Google News、Reddit 与 `active` 状态的 `custom_services (http_json)`。

---

## 2. 五轨信息源采集架构（Five-Track Ingestion Architecture）

```mermaid
flowchart LR
    subgraph T1["Track 1: Direct RSS & Google News RSS"]
        R1["Let's Win PC / PanCAN<br/>STAT / Lancet Oncology"]
        R2["Google News RSS<br/>NCI / Nature / Fierce / Endpoints<br/>RVMD / NCCN-ASCO / CSCO-CDE"]
        R3["BestBlogs / Simon Willison / vLLM"]
    end

    subgraph T2["Track 2: WeChat Public Accounts"]
        W1["okdataapi/wechat-rss<br/>GitHub Actions -> GitHub Pages RSS"]
    end

    subgraph T3["Track 3: Chinese Social Sidecar"]
        S1["小红书2rss + DIYgod/RSSHub<br/>Docker Sidecar (localhost:1200)"]
    end

    subgraph T4["Track 4: Structured Trials & Biotech Market"]
        D1["osintel-pancrepal CloudBase PSQL<br/>9,188-record REST API (http_json)"]
        D2["OpenBB Biotech Watchlist<br/>RVMD 等胰腺癌管线标的"]
    end

    subgraph T5["Track 5: Reserved Code-Backed Adapters"]
        A1["web_watch (NCCN Guidelines)<br/>cde_watch (China NMPA/CDE)<br/>facebook_bridge / pubmed_api"]
    end

    T1 --> H["Horizon Core Pipeline<br/>Dedup -> Profile Scoring -> Enrichment -> Zh/En Digest"]
    T2 --> H
    T3 --> H
    T4 --> H
    T5 -.-> H
    H --> O["Web UI / Feishu / WeChat / MCP"]
```

| 轨道 | 定位 | 代表信息源 / 组件 | 接入方式 | 当前阶段状态 |
|---|---|---|---|---|
| **Track 1** | 权威英文直连 RSS + Google News 桥接 | Let's Win PC、PanCAN、STAT News、The Lancet Oncology；Google News RSS（NCI、Nature、Fierce Biotech、Endpoints News、NCCN/ASCO/ESMO、PDAC/KRAS/CLDN18.2、RVMD、CSCO/CDE、Rare Disease）；Simon Willison、vLLM Blog、BestBlogs（示例） | Horizon 原生 `rss` + `google_news` | **已启用并 100% 通过探活（P0）** |
| **Track 2** | 微信公众号静态 RSS 化 | `okdataapi/wechat-rss`（公众号 → GitHub Pages RSS） | 产出标准 RSS URL，接入 `sources.rss`（配置示例已内置，`enabled: false`） | **P2 部署启用** |
| **Track 3** | 中文社交与多平台 Sidecar | `小红书2rss` + `DIYgod/RSSHub`（Docker sidecar） | 本地/内网 HTTP RSS 端点，接入 `sources.rss`（配置示例已内置，`enabled: false`） | **P2 部署启用** |
| **Track 4** | 结构化临床试验与生物医药行情 | `osintel-pancrepal` CloudBase PSQL 9,188 条记录 API；OpenBB 生物医药自选股（`RVMD` 等） | `custom_services` (`adapter="http_json"`) + 原生 `openbb`（可选依赖） | **Schema & 示例配置就绪（P1），实库联调在 P3** |
| **Track 5** | 预留代码驱动专项适配器 | NCCN 指南版本变更监控（`web_watch`）、中国 CDE 审评审批监控（`cde_watch`）、Facebook 病友群/KOL 桥接（`facebook_bridge`）、PubMed 检索（`pubmed_api`） | `custom_services`（`status="reserved"`, `enabled=false`） | **契约与占位已预留（P1），代码实现在 P4** |

---

## 3. `custom_services` 统一扩展契约

为避免每接一个外部数据源就修改核心调度框架，XYB WorldNews Hub 约定统一的 `SourceType.CUSTOM_SERVICE = "custom_services"` 配置契约：

- **顶层字段**：`id`、`name`、`adapter`（`"http_json" | "web_watch" | "cde_watch" | "facebook_bridge" | "pubmed_api"`）、`status`（`"active" | "reserved"`）、`enabled`（`bool`）、`endpoint`（`str`）、`method`（`"GET" | "POST"`）、`category`、`profile`。
- **认证块 `auth`**：`{ type: "none" | "bearer" | "api_key_header" | "api_key_query", header, query_param, env_var }`（凭据仅通过环境变量注入，绝不落盘明文）。
- **请求参数**：`headers`（`dict`）、`params`（`dict`）。
- **字段映射 `field_mapping`**：`{ items_path, id, title, url, published_at, author, content, content_template }`。

以 `osintel-pancreatic-trials` 为例，在 `data/config.xyb.example.json` 中已预置完整映射（待填入真实 CloudBase 域名与 `CLOUDBASE_ANON_KEY` 后将 `status` 改为 `"active"`、`enabled` 改为 `true` 即可生效）：

```json
{
  "id": "osintel-pancreatic-trials",
  "adapter": "http_json",
  "status": "reserved",
  "enabled": false,
  "endpoint": "https://<cloudbase-rest-host>/rest/v1/osintel_trial_entries",
  "method": "GET",
  "auth": {
    "type": "bearer",
    "header": "Authorization",
    "env_var": "CLOUDBASE_ANON_KEY"
  },
  "params": {
    "disease_code": "eq.pancreatic",
    "order": "updated_at.desc",
    "limit": "30"
  },
  "field_mapping": {
    "items_path": "",
    "id": "record_key",
    "title": "title",
    "url": "source_url",
    "published_at": "updated_at",
    "content_template": "[{source_id} {registry_id}] {phase} | {status} | 中国中心: {china_site_summary} | 靶点: {topic_keywords}"
  },
  "category": "clinical-trials",
  "profile": "pancreatic-cancer-news"
}
```

---

## 4. 实测可用信息源清单（Verified Source Checklist）

通过以下命令实测验证（2026-12-26，代理 `http://127.0.0.1:7890`）：

```bash
http_proxy=http://127.0.0.1:7890 https_proxy=http://127.0.0.1:7890 \
  uv run python scripts/check_sources.py --config data/config.xyb.example.json
```

### 4.1 已启用源探活结果（16/16 全部通过，Exit Code `0`）

| 类型 | 信息源名称 | 状态 | HTTP | 条目数 | 最新日期 | 延迟 | 备注 |
|---|---|---|---|---:|---|---:|---|
| `rss` | Let's Win Pancreatic Cancer | OK | 200 | 10 | 2026-12-24 | 2050ms | 直连 RSS |
| `rss` | PanCAN (Pancreatic Cancer Action Network) | OK | 200 | 10 | 2026-12-16 | 1957ms | 直连 RSS |
| `rss` | Google News - NCI Cancer.gov Pancreatic Cancer | OK | 200 | 100 | 2026-12-22 | 2515ms | 替代失效的 `cancer.gov/syndication/rss` |
| `rss` | Google News - Nature Pancreatic Cancer | OK | 200 | 100 | 2026-12-23 | 1394ms | 替代失效的 `nature.com/natcancer.rss` |
| `rss` | The Lancet Oncology | OK | 200 | 29 | 2026-12-23 | 1418ms | 直连 RSS |
| `rss` | STAT News | OK | 200 | 20 | 2026-12-24 | 1561ms | 直连 RSS |
| `rss` | Google News - Fierce Biotech | OK | 200 | 100 | 2026-12-23 | 3166ms | 替代失效的 `fiercebiotech.com/rss/xml` |
| `rss` | Google News - Endpoints News | OK | 200 | 100 | 2026-12-24 | 2574ms | 替代代理下 403 的 `endpoints.news/feed/` |
| `rss` | Google News - NCCN & ASCO Pancreatic | OK | 200 | 47 | 2026-12-26 | 370ms | 指南与学术会议追踪 |
| `rss` | Google News - Pancreatic Cancer Trials & KRAS | OK | 200 | 29 | 2026-12-26 | 1316ms | KRAS / CLDN18.2 / FDA 临床动态 |
| `rss` | Google News - RVMD & Pancreatic Biotech Pipeline | OK | 200 | 100 | 2026-12-25 | 2515ms | Revolution Medicines / daraxonrasib / zoldonrasib |
| `rss` | Google News - CSCO & China CDE 胰腺癌/罕见病 | OK | 200 | 40 | 2026-12-26 | 741ms | 中文药监与国内指南动态 |
| `rss` | Google News - Rare Disease & Orphan Drugs | OK | 200 | 53 | 2026-12-26 | 1318ms | 罕见病与孤儿药审评 |
| `rss` | Simon Willison | OK | 200 | 30 | 2026-12-26 | 2229ms | AI 工具前沿 |
| `rss` | vLLM Blog | OK | 200 | 50 | 2026-12-23 | 1658ms | AI 基础设施 |
| `google_news` | Google News (`"pancreatic cancer" OR "pancreatic ductal adenocarcinoma"`) | OK | 200 | 30 | 2026-12-26 | 720ms | 原生 Google News 采集器 |

### 4.2 已预置但默认关闭/预留的源（12 项）

- **Disabled RSS 示例（3 项）**：`WeChat RSS (okdataapi/wechat-rss example)`、`Xiaohongshu 2 RSS / RSSHub Sidecar (example)`、`BestBlogs.dev (example)`。
- **Disabled Reddit Subreddits（5 项）**：`r/pancreaticcancer`、`r/cancer`、`r/oncology`、`r/RareDiseases`、`r/MachineLearning`（因代理出口 403 暂关闭顶层 `reddit.enabled`）。
- **Reserved `custom_services`（4 项）**：`osintel-pancreatic-trials`（`http_json`）、`nccn-guidelines-watch`（`web_watch`）、`china-cde-watch`（`cde_watch`）、`facebook-kol-bridge`（`facebook_bridge`）。

---

## 5. P0–P4 分阶段实施路线图

### 当前阶段（Current Phase：P0 + P1）

#### P0 — 信息源止血与自动化探活门禁（已完成）
- **目标**：清理所有失效源，确保示例配置中 100% 已启用源可持续拉取。
- **交付物**：
  - 清洗 `data/config.xyb.example.json`：以 Google News RSS `site:` 替换失效的 NCI、Nature Cancer、Fierce Biotech、Endpoints News；新增 RVMD/daraxonrasib/zoldonrasib 专项源；关闭代理受阻的 Reddit；补充 WeChat RSS / 小红书2rss / BestBlogs 示例条目。
  - 新增 `scripts/check_sources.py`：支持 `--config`、`--timeout`、`--concurrency`，覆盖 RSS、Google News、Reddit 与 `active` `http_json` custom_services，输出状态表与明确退出码。
- **验收标准**：`uv run python scripts/check_sources.py --config data/config.xyb.example.json` 返回 `16/16 passed`，退出码 `0`。

#### P1 — `custom_services` 契约落地与 Web UI / 管线集成（已完成）
- **目标**：在代码层正式支持 `SourceType.CUSTOM_SERVICE` 与通用 `http_json` 抓取器，并开放配置与 Web UI 管理入口。
- **交付物**：
  - `src/models.py`：`SourceType.CUSTOM_SERVICE = "custom_services"`、`CustomServiceConfig`、`CustomServiceAuthConfig`、`CustomServiceFieldMapping`。
  - `src/scrapers/http_json.py`：`HttpJsonScraper` 与 `test_http_json_service`（支持 `http_json` 实时抓取、`content_template` 渲染与凭据脱敏；对 `status="reserved"` 或未实现适配器安全跳过并打日志）。
  - `src/web/app.py` & `src/web/static/index.html`：新增 `POST /api/sources/test` 连通性探活接口与 Tab 2 信源管理「测试连通」+ `custom_services` 服务注册中心卡片。
  - `data/config.xyb.example.json`：预置 4 个 `custom_services` 标准条目。
  - 单元测试（`tests/test_http_json.py`、`tests/test_web_admin.py`、`tests/test_models.py`）与 `xyb-hub-ui` 展示/配置验证。
- **验收标准**：核心单元测试全绿；配置校验通过；启用任意 mock/真实 `http_json` 服务后可正常产出 `ContentItem` 并进入评分与摘要管线。

---

### 下一阶段（Next Phase：P2 + P3 + P4）

#### P2 — 中文医患社区双轨上线（Track 2 + Track 3）
- **目标**：补齐国内患者与临床医生最活跃的公众号与小红书信源。
- **关键任务**：
  1. 部署 `okdataapi/wechat-rss` 仓库与 GitHub Actions 定时抓取，维护胰腺癌/肿瘤权威公众号清单，输出 GitHub Pages RSS 并在配置中启用。
  2. 在 NAS / Docker 环境部署 `DIYgod/RSSHub` + `小红书2rss` sidecar（监听内网 `127.0.0.1:1200`），接入胰腺癌病友互助、营养支持与副作用管理标签流。
  3. 同步开启 `BestBlogs.dev` 中文技术精选源，丰富 `tech-news` 板块。
- **验收标准**：`check_sources.py` 将公众号与小红书 sidecar 源纳入日常探活且连续 7 天可用率 ≥ 95%。

#### P3 — 临床试验结构化库与生物医药行情联动（Track 4）
- **目标**：打通小胰宝内部临床试验数据资产与二级市场管线催化事件。
- **关键任务**：
  1. 配置 `osintel-pancrepal` CloudBase PSQL REST 域名与 `CLOUDBASE_ANON_KEY`，将 `osintel-pancreatic-trials` 切换为 `status: "active", enabled: true`，按 `updated_at.desc` 每日增量拉取 9,188 条库中的新开/状态变更试验。
  2. 安装 `openbb` 可选依赖（`uv sync --extra openbb`），配置胰腺癌重点生物医药 Watchlist（`RVMD` 及核心 KRAS/CLDN18.2/ADC 上市药企），路由至 `pancreatic-cancer-news` 与 `finance-news` 双 Profile。
  3. 为 Reddit 评估独立非阻断出口或官方 OAuth API，视稳定性决定是否重新开启 `reddit.enabled`。
- **验收标准**：每日早报稳定包含「临床试验增量动态」与「重点管线药企催化」，且支持直接跳转原始登记号（NCT/CTR）。

#### P4 — 预留代码适配器实现与闭环质量治理（Track 5）
- **目标**：攻克无 RSS、强结构化或需状态比对的高价值监管与社群信源，形成持续自治的情报中枢。
- **关键任务**：
  1. 实现 `web_watch` 适配器：监控 NCCN 胰腺癌指南版本号与修订日志 diff，版本号变化即触发高优先级条目。
  2. 实现 `cde_watch` 适配器：定向抓取中国 NMPA/CDE 突破性治疗、优先审评与拟纳入公示，过滤胰腺癌与罕见病关键词。
  3. 实现 `facebook_bridge`（与可选 `pubmed_api`）适配器：桥接海外胰腺癌病友群/KOL 动态及 PubMed 顶刊每日新文。
  4. 将 `scripts/check_sources.py` 集成到 `scripts/daily-run.sh` 前置检查与飞书告警，连续失败 3 天自动标记降级。
- **验收标准**：五大轨道全部具备自动化采集、前置探活与异常告警能力，支撑小胰宝每日稳定产出高质量中英双语肿瘤情报。
