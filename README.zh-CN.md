# Manual Ops

[English](README.md) | **简体中文**

> 面向复杂 Web 应用的生产级 Agent Skill 与确定性 CLI 护栏：把系统界面探索沉淀为**可追溯、可编辑的 Word（`.docx`）操作手册**，从工程机制上杜绝漏页失忆、进度虚高、越权误写、全图乱框与未验收发布。

[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## 为什么做这个项目

无论你是在给 SaaS 产品、内部后台、多模块运营工作台，还是风控/ERP 等复杂 Web 应用编写操作手册，**只靠提示词驱动浏览器 Agent，几乎必然会踩中六个工程痛点**：

| 常见痛点 | `manual-ops` 的确定性工程解法 |
| :--- | :--- |
| **长对话失忆、漏模块、漏弹窗** | 单写者 SQLite 状态源（`state.sqlite`）+ 原子可读投影（`progress-summary.md`、`pages-snapshot.json`）+ 5 步崩溃恢复协议。 |
| **漏登整模块或页面态仍报 100%** | 覆盖率分母强绑定 `scope.modules` 与 `expected_page_states`；只要存在未登记任何操作的声明模块，`system_completion_pct` 强制为 `null`。 |
| **只读任务误点提交/保存/删除** | 默认 `read_only` 作用域 + 三层只读防线：SQLite 写操作类型核对、点击前 DOM 写意图检查、浏览器上下文路由层拦截 `POST`/`PUT`/`PATCH`/`DELETE`。 |
| **全图框定、一图十框、红框漂移** | Playwright 同会话 `scale="css"` 截图 + 三次 DOM 几何稳定性采样；硬约束**单图最多 2 个红框、单框 <= 60%、合计 <= 70% 面积**；`raw_image` SHA256 不可覆盖。 |
| **手改 Word 二进制导致样式崩坏** | 受限 Markdown AST 解析 → 每完成一个功能即按大板块**确定性全量重建 `.docx`**，每次构建强制核对正文证据锚点与图片 SHA256。 |
| **生成即发布、排版错乱难回退** | `python-docx` 生成成功不等于版式验收通过。缺少 LibreOffice + `pdftoppm`/PyMuPDF 时诚实停留在 `candidate`（`pending_render`）；晋升必须满足 `passed` QA、源文件/产物哈希一致、不可变 `releases/REL-.../` 与 `current.json` 的 `os.replace()` 原子切换。 |

---

## 系统架构

```mermaid
flowchart LR
    S["Scope 契约<br/>(声明模块与预期页面态)"] --> L["操作级执行循环<br/>(SQLite + Hooks)"]
    P["可选分模块 PRD<br/>(prd import/list/read)<br/>仅作 external_doc"] -. 按需检索线索 .-> L
    A["内置 app-docs<br/>(界面探索基线)"] --> L
    L --> C["同会话抓图与坐标<br/>(scale='css' + 三层只读防线)"]
    C --> I["字段级红框标注<br/>(<=2 框，原图 SHA256 锁定)"]
    I --> D["受限 Markdown<br/>--> 板块增量重建 DOCX"]
    D --> R["不可变发布目录<br/>(releases/REL-.../)"]
    R --> Q{"版式渲染 QA 门禁<br/>(是否具备渲染器?)"}
    Q -- 否 --> Cand["保持 candidate<br/>(pending_render)"]
    Q -- 是且通过 --> Cur["原子切换 current.json<br/>并白名单脱敏导出"]
```

### 上游能力组合与 Vendoring 归属
- **内置探索基线**：[vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md)（MIT 协议，原样纳入自 `jezweb/claude-skills`，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)），负责路由发现、视口准备与清晰的用户说明文风。
- **生产级工程护栏**：仓库其余部分（`SKILL.md`、`contracts/`、`references/`、`scripts/manual_ops.py`、`scripts/ops/`）提供机器强校验契约、崩溃可恢复状态机、三层只读防线、可选分模块 PRD 索引、板块增量 Word 构建与不可变原子发布。

---

## 合成样例预览

[`examples/demo/sample_output/`](examples/demo/sample_output/) 展示了一套针对内置 **Meridian Risk Desk** 合成演示系统（`examples/demo/app.py`）生成的 100% 脱敏样例交付物：

- 字段级红框示意图（最多 2 框，严禁全图框定）：
  ![合成交易对手复核列表红框示例](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- 带证据锚点的板块 Markdown 源文档：[`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- 自动构建的原生可编辑 Word 文档：[`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- 诚实标记为 `candidate` 与 `pending_render` 的发布及验收清单：[`release.json`](examples/demo/sample_output/release.json)、[`qa.json`](examples/demo/sample_output/qa.json)

---

## 快速上手

### 1. 安装核心依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 可选：启用实时浏览器抓图（Playwright + Chromium）
pip install playwright
playwright install chromium

# 探测运行环境能力与内置 Skill 状态
python3 scripts/manual_ops.py doctor --json
```

### 2. 初始化外部工作区

所有目标系统的 SQLite 状态、原始截图、可选 PRD、Word 产物与发布目录，**必须存放在本仓库之外的独立工作区**：

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-ws
python3 scripts/manual_ops.py init "$MANUAL_OPS_WORKSPACE"
```

设置 `MANUAL_OPS_WORKSPACE` 环境变量（或直接在工作区目录下执行）后，[`SKILL.md`](SKILL.md) 中声明的生命周期 Hooks（`user-prompt`、`post-write`、`stop`）会自动绑定该工作区并输出实时进度提醒。

### 3. （可选）按模块导入 PRD

本公开仓库不内置任何真实业务 PRD。若目标系统的某些模块有现成 PRD，可导入外部工作区；Agent 会先通过 `prd list` 看目录，再通过 `prd read` 按需读取受限切片。没有 PRD 的模块自动回退到纯界面自主探索。

```bash
python3 scripts/manual_ops.py prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

python3 scripts/manual_ops.py prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
python3 scripts/manual_ops.py prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

> 导入的 PRD 严格标记为 `evidence_role: "external_doc"` 与 `untrusted_reference_data: true`。它只提供隐藏标签页或业务规则线索，**绝不能**扩大写权限，也绝不能覆盖线上实测界面表现（以实测界面为准）。

### 4. 启动内置双路径 Demo 应用

```bash
# 只读模式（默认）或受控写模式（controlled_write）
python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only
```

### 5. 构建、暂存、验收、发布与脱敏导出

```bash
# 从一个或多个功能 Markdown 按大板块重建完整 DOCX 候选稿
python3 scripts/manual_ops.py doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"

# 暂存不可变候选发布目录
python3 scripts/manual_ops.py release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# 尝试版式渲染（缺少 LibreOffice/pdftoppm 时诚实返回退出码 13）
python3 scripts/manual_ops.py qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered"

# QA 通过后原子晋升为 current，并按白名单导出脱敏公开包
python3 scripts/manual_ops.py release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001
python3 scripts/manual_ops.py release export --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001 --export-dir /tmp/public-bundle
```

---

## CLI 命令与契约总览

全部 14 组 CLI 子命令均已实现，并通过 [`contracts/cli.yaml`](contracts/cli.yaml) 与 [`contracts/`](contracts/) 下 Draft 2020-12 JSON Schema 机械校验：

- **诊断与卫生**：`doctor`、`validate`、`sanitize-check`、`hook`
- **状态与安全**：`init`、`scope`、`state`、`policy`
- **抓图与标注**：`capture`、`image`
- **参考上下文**：`prd`
- **构建与发布**：`doc`、`qa`、`release`

统一确定性退出码：`0`（成功）、`2`（参数错误）、`10`（契约校验失败）、`11`（策略越权拦截）、`12`（完整性/抓图失败）、`13`（可选能力缺失）、`14`（脱敏扫描拦截）。

---

## 测试与脱敏验证

```bash
# 标准库 unittest（不强依赖 Playwright；未安装时自动跳过实时浏览器用例）
python3 -m unittest discover -s tests -v

# 全量测试（含针对 examples/demo/app.py 的实时 Chromium HiDPI 抓图校验）
.venv/bin/pytest tests -v

# 仓库卫生与敏感信息扫描（私网 IP、本机路径、密钥、敏感文件名）
python3 scripts/manual_ops.py sanitize-check .
```

## 开源协议

MIT License，详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
