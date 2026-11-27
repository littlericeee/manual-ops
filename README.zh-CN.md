# Manual Ops

[English](README.md) | **简体中文**

一套用来给复杂 Web 应用写 Word（`.docx`）操作手册的 Agent Skill 和 CLI 工具。

[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## 为什么做这个项目

拿浏览器 Agent 去摸一个多模块 Web 系统并写操作手册，只靠提示词很快就会遇到六个老问题：

| 常见坑 | `manual-ops` 的做法 |
| :--- | :--- |
| 对话一长就忘掉前面看过哪些页面和弹窗 | 用单写者 SQLite（`state.sqlite`）记进度，同时原子输出可读视图（`progress-summary.md`、`pages-snapshot.json`），中断后按 5 步恢复。 |
| 整整漏掉一个模块，进度条还是报 100% | 覆盖率分母按 `scope.modules` 和 `expected_page_states` 计算；只要有声明过的模块一条操作都没登记，`system_completion_pct` 就保持为 `null`。 |
| 只读排查时手滑点了保存、提交或删除 | 默认 `read_only` 模式，加三层拦截：先核对 SQLite 里的操作类型，再在点击前检查目标元素的写意图，最后在浏览器上下文里拦掉 `POST`/`PUT`/`PATCH`/`DELETE` 请求。 |
| 截图全图画个大红框，或者一张图塞七八个框 | 同一个 Playwright 会话里按 `scale="css"` 抓图，并做三次 DOM 坐标稳定性采样；单图最多 2 个红框（单框面积不超过 60%，合计不超过 70%），原图 `raw_image` SHA256 不允许覆盖。 |
| 反复直接改 `.docx` 文件把排版改烂 | 用受限 Markdown 语法写正文，每做完一个功能就按大板块重新生成整份 `.docx`，每次构建都核对正文里的证据锚点和图片 SHA256。 |
| 生成出 Word 就直接当成验收通过的版本发出去 | `python-docx` 生成成功只说明文件结构没坏，不代表排版没跑偏。没有 LibreOffice 和 `pdftoppm`/PyMuPDF 时，版本停留在 `candidate`（`pending_render`）；要切到 `current`，必须通过渲染 QA、源文件与产物哈希一致，再用 `os.replace()` 原子切换 `current.json`。 |

## 架构概览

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

仓库里原样纳入了 `jezweb/claude-skills` 的 [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md)（MIT 协议，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)），负责基础路由探索和用户手册文风。其余文件（`SKILL.md`、`contracts/`、`references/`、`scripts/manual_ops.py`、`scripts/ops/`）补上了契约校验、断点续传、三层只读拦截、可选分模块 PRD 检索、按板块重建 Word 以及不可变发布。

## 合成样例预览

[`examples/demo/sample_output/`](examples/demo/sample_output/) 放了一套针对内置演示应用 **Meridian Risk Desk**（`examples/demo/app.py`）生成的全合成脱敏样例：

- 字段级红框示意图（最多 2 个框，不框全图）：
  ![合成交易对手复核列表红框示例](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- 带证据锚点的板块 Markdown 源文档：[`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- 自动重建的可编辑 Word 文件：[`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- 标为 `candidate` 和 `pending_render` 的发布与验收清单：[`release.json`](examples/demo/sample_output/release.json)、[`qa.json`](examples/demo/sample_output/qa.json)

## 快速上手

### 1. 安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 可选：启用实时浏览器抓图（Playwright + Chromium）
pip install playwright
playwright install chromium

# 检查运行环境和内置 Skill 状态
python3 scripts/manual_ops.py doctor --json
```

### 2. 初始化外部工作区

目标系统的 SQLite 状态、原始截图、可选 PRD、Word 产物和发布目录，都放在本仓库之外的独立目录里：

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-ws
python3 scripts/manual_ops.py init "$MANUAL_OPS_WORKSPACE"
```

设好 `MANUAL_OPS_WORKSPACE` 环境变量（或者直接在工作区目录里执行命令）后，[`SKILL.md`](SKILL.md) 里配置的生命周期 Hooks（`user-prompt`、`post-write`、`stop`）会自动绑定到这个工作区。

### 3. 按模块导入 PRD（可选）

这个仓库里不放任何真实业务 PRD。如果某个模块有现成 PRD，可以导入外部工作区：Agent 先用 `prd list` 看章节目录，需要时再用 `prd read` 按关键词或章节读受限切片。没有 PRD 的模块就直接按界面自主探索。

```bash
python3 scripts/manual_ops.py prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

python3 scripts/manual_ops.py prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
python3 scripts/manual_ops.py prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

> 导入的 PRD 会标成 `evidence_role: "external_doc"` 和 `untrusted_reference_data: true`。它只用来提示隐藏标签页或业务规则，不能用来放宽写权限，和线上界面不一致时以实际界面为准。

### 4. 启动内置 Demo 应用

```bash
# 默认只读模式，也可以切成 controlled_write 模式
python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only
```

### 5. 构建、暂存、验收、发布和脱敏导出

```bash
# 从一个或多个功能 Markdown 按板块重建完整 DOCX 候选稿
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

# 尝试版式渲染（缺少 LibreOffice 或 pdftoppm 时返回退出码 13）
python3 scripts/manual_ops.py qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered"

# QA 通过后原子切到 current，并按白名单导出脱敏公开包
python3 scripts/manual_ops.py release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001
python3 scripts/manual_ops.py release export --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001 --export-dir /tmp/public-bundle
```

## CLI 命令与契约

全部 14 组命令都已经实现，并按 [`contracts/cli.yaml`](contracts/cli.yaml) 和 [`contracts/`](contracts/) 下的 Draft 2020-12 JSON Schema 做校验：

- 诊断与卫生：`doctor`、`validate`、`sanitize-check`、`hook`
- 状态与安全：`init`、`scope`、`state`、`policy`
- 抓图与标注：`capture`、`image`
- 参考资料：`prd`
- 构建与发布：`doc`、`qa`、`release`

退出码约定：`0`（成功）、`2`（参数错误）、`10`（契约校验失败）、`11`（策略拦截）、`12`（完整性或抓图失败）、`13`（缺少可选能力）、`14`（脱敏扫描拦截）。

## 测试与脱敏检查

```bash
# 标准库 unittest（没装 Playwright 时自动跳过实时浏览器用例）
python3 -m unittest discover -s tests -v

# 全量测试（包含对 examples/demo/app.py 的实时 Chromium HiDPI 抓图）
.venv/bin/pytest tests -v

# 检查私网 IP、本机路径、密钥和敏感文件名
python3 scripts/manual_ops.py sanitize-check .
```

## 协议

MIT License，见 [LICENSE](LICENSE) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
