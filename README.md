<div align="center">

# Manual Ops

### 面向复杂 Web 应用的可验证 Word（`.docx`）操作手册工作流

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-0ea5e9.svg)](SKILL.md)
[![Hooks: Codex & Claude Code](https://img.shields.io/badge/Hooks-Codex%20%26%20Claude%20Code-7c3aed.svg)](hooks/hooks.json)
[![LLM Agnostic](https://img.shields.io/badge/LLM-Agnostic-6366f1.svg)](#与其他-ai-工具的协同)
[![Open Source](https://img.shields.io/badge/Open%20Source-MIT-16a34a.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

<br>

对话一长，浏览器 Agent 就忘了前面看过哪些弹窗和页签，漏掉整个模块还报 100%？<br>
只读环境里摸界面，怕 Agent 手滑点到保存、提交或删除把数据改脏？<br>
截图要么整屏画个大红框，要么红框和按钮对不上，手改 Word 几轮就排版崩坏？<br>
手头有 PRD 想参考，又怕整份塞进上下文撑爆窗口、照抄过期文档？<br>

<br>

**15 组确定性 CLI · 7 个跨宿主生命周期 Hooks · 3 层只读防线 · 按板块增量生成 Word**

[English](README_EN.md) · [核心亮点](#核心亮点) · [从零到生成 Word 完整示例](#从空工作区到生成-word-完整示例) · [快速安装](#安装与环境检查) · [Hooks 接入](#4-7-事件生命周期-hookscodex--claude-code) · [合成样例](#合成样例预览) · [参与贡献](CONTRIBUTING.md)

</div>

## 跟普通浏览器 Agent 写手册有什么不同

| 仅靠提示词的浏览器 Agent | Manual Ops |
| :--- | :--- |
| 长对话失忆，漏弹窗、漏页签、漏模块 | 单写者 SQLite（`state.sqlite`）记进度，同步原子输出可读视图，5 步崩溃恢复 |
| 只数已看过的页面，漏登整个模块也报 100% | 覆盖率分母按声明的 `scope.modules` 和 `expected_page_states` 计算，漏模块则完成率为 `null` |
| 全靠提示词“不要乱点”，手滑仍会误写 | 无有效 `scope` 拒绝自动点击；只读模式下三层拦截（操作台账核对 + DOM 写意图检查 + 禁用 Service Worker 与拦截写请求） |
| 全图画大红框、一图七八个框、高分屏错位 | Playwright 同会话 `scale="css"` 抓图 + 三次 DOM 坐标稳定性采样；单图最多 2 个字段级红框，原图 SHA256 锁定 |
| 反复直接改 `.docx` 二进制文件，排版越改越乱 | 受限 Markdown 写作，每完成一个功能即按大板块全量重建 `.docx`，校验正文锚点与图片哈希 |
| 生成出 Word 就当成终版发出去 | 区分文件生成与版式验收；缺渲染器时停留在 `candidate`（`pending_render`），导出先走临时目录并标出需人工目视复核的二进制文件 |

## 核心亮点

### 1. 自主探索界面 + 同会话字段级红框截图
探索基线直接纳入了上游开源的 [app-docs](vendor/skills/app-docs/SKILL.md)（MIT 协议，归属见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)），帮 Agent 系统性地梳理路由、筛选项、页签、弹窗和表单态。

`capture live` 在同一个 Playwright 会话里按 `scale="css"` 截屏并读取 `bounding_box()`，先做三次 DOM 坐标稳定性采样再落盘。`image annotate` 只框需要说明的控件：单图最多 2 个红框、单框面积不超过 60%、合计不超过 70%，绝不覆盖原图 `raw_image` 的 SHA256。脱敏涂抹和裁剪按需开启，不在合成数据或非敏感画面上浪费时间。

### 2. 文件化进度管理与真实覆盖率
所有目标系统的状态库、截图、可选 PRD 和 Word 产物都放在本仓库之外的独立工作区，避免污染代码仓库。`state.sqlite` 作为唯一真相源，每次变更原子导出两份人眼可读的视图：`progress-summary.md` 和 `pages-snapshot.json`。覆盖率分母包含 `scope` 里声明的全部模块与预期页面态；中断或崩溃后，按 5 步恢复协议续跑，且不会盲目重试结果不明的写操作。

### 3. 可选按模块导入 PRD（按需读取，不撑爆上下文）
仓库本身不内置任何真实业务 PRD。如果目标系统的某些模块有现成 PRD（支持 `.md`、`.txt`、`.docx`），可以用 `prd import` 导入外部工作区：Agent 先用 `prd list` 看章节标题，需要时再用 `prd read --max-chars ...` 按章节或关键词读受限切片；没有 PRD 的模块自动回退到纯界面自主探索。导入的 PRD 统一标为 `evidence_role: "external_doc"` 与 `untrusted_reference_data: true`，只用来找线索，不能放宽写权限，和线上界面不一致时以实际界面为准。

### 4. 7 事件生命周期 Hooks（Codex & Claude Code）
长会话里只把提醒写在 `SKILL.md` 容易被遗忘，而且 Codex 不会自动加载 `SKILL.md` 头部声明的 hooks。`manual-ops` 提供了纯 Python 标准库实现的轻量入口（`scripts/hook_entry.py`）、通用模板（`hooks/hooks.json`）以及 `install-hooks` 命令，会自动写入解释器和脚本的绝对路径、与已有配置合并并生成 `.bak` 备份：

| 事件 | 触发时机与作用 |
| :--- | :--- |
| `SessionStart` | 会话启动时注入只读规则与当前工作区进度摘要（`additionalContext` JSON）。 |
| `UserPromptSubmit` | 每次提问前提醒只读默认边界，并附带最新进度摘要。 |
| `PreToolUse` | 检测到 `manual_ops.py capture ... --click` 且没有有效活动 `scope` 时，直接拦截（`permissionDecision: deny`）。 |
| `PostToolUse` | 写文件或调用 CLI 后提醒登记证据、运行 `validate`、功能完成后重建板块 Word。 |
| `PreCompact` | 上下文压缩前刷新可读进度视图，并把摘要带入压缩后上下文。 |
| `Stop` | 仍有 `pending` 或 `in_progress` 操作时阻止结束（`decision: block`），并尊重 `stop_hook_active` 避免死循环。 |
| `SessionEnd` | 会话结束前刷新进度视图。 |

因为 `hook_entry.py` 和 `ops/hooks.py` 只依赖标准库，即便宿主调用的是没装第三方包的系统 Python，Hook 也能稳定运行。

### 5. 三层只读防线（以及实际能保证的边界）
缺少有效 `scope` 时，抓图命令在启动浏览器前就会拒绝自动点击。在 `read_only` 模式下，`capture live` 依次检查三层：
1. 核对 SQLite 里已登记的 `operation_id`，防止调用方用 `--action-category query` 把写操作降级成只读。
2. 点击前检查目标 DOM 元素的属性和文案，拦掉提交、保存、删除等写意图控件。
3. 浏览器上下文禁用 Service Worker（`service_workers="block"`），并在路由层中止 `POST`、`PUT`、`PATCH`、`DELETE` 请求。

边界说明：这三层机制能拦住常规写请求和明显的写按钮，但没法防住通过 `GET` 请求或 WebSocket 改数据的业务接口。在敏感环境编写手册时，仍建议配合只读权限测试账号使用。

### 6. 按板块增量重建 Word、版式 QA 门禁与安全导出
每完成一个功能，更新对应 Markdown（受限语法 + `<!-- claim:CLM-xxxxxx evidence:EV-xxxxxx type:... -->` 证据锚点），用 `doc build` 重新生成整份大板块 `.docx`，每次构建都会核对正文锚点和图片 SHA256。

候选版本暂存在不可变的 `releases/REL-.../` 目录中。缺少 LibreOffice 和 `pdftoppm`/PyMuPDF 时，QA 停留在 `pending_render`，禁止晋升。渲染验收通过后，`release promote` 用 `os.replace()` 原子切换 `current.json`。`release export` 先在同级临时目录里完成复制与脱敏扫描再原子交付，失败只清临时目录，绝不删除用户已有文件夹；扫描会解包 `.docx` XML、读取图片元数据并在有 PyMuPDF 时抽 `.pdf` 全文，同时把截图和未解析 PDF 记入 `manual_review_required`，提醒人工目视复核。

## 系统架构

```mermaid
flowchart LR
    S["Scope 契约<br/>(声明模块与预期页面态)"] --> L["操作级执行循环<br/>(SQLite + 7 事件 Hooks)"]
    P["可选分模块 PRD<br/>(prd import/list/read)<br/>仅作 external_doc"] -. 按需检索线索 .-> L
    A["内置 app-docs<br/>(界面探索基线)"] --> L
    L --> C["同会话抓图与坐标<br/>(scale='css' + 三层只读防线)"]
    C --> I["字段级红框标注<br/>(<=2 框，原图 SHA256 锁定)"]
    I --> D["受限 Markdown<br/>--> 板块增量重建 DOCX"]
    D --> R["不可变发布目录<br/>(releases/REL-.../)"]
    R --> Q{"版式渲染 QA 门禁<br/>(是否具备渲染器?)"}
    Q -- 否 --> Cand["保持 candidate<br/>(pending_render)"]
    Q -- 是且通过 --> Cur["原子切换 current.json<br/>并临时目录安全导出"]
```

## 合成样例预览

[`examples/demo/sample_output/`](examples/demo/sample_output/) 放了一套针对内置双路径演示应用 `examples/demo/app.py`（Meridian Risk Desk）生成的全合成脱敏样例：

- 字段级红框示意图（最多 2 个框，不框全图）：
  ![合成交易对手复核列表红框示例](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- 带证据锚点的板块 Markdown 源文档：[`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- 自动重建的可编辑 Word 文档：[`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- 标为 `candidate` 和 `pending_render` 的发布与验收清单：[`release.json`](examples/demo/sample_output/release.json)、[`qa.json`](examples/demo/sample_output/qa.json)

## 安装与环境检查

```bash
git clone https://github.com/OWNER/manual-ops.git
cd manual-ops

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 可选：启用实时浏览器抓图（Playwright + Chromium）与 PDF 全文脱敏扫描
pip install -e ".[browser,pdf]"
playwright install chromium

# 检查依赖、可选渲染器与内置 app-docs 状态
manual-ops doctor --json
```

安装 7 事件生命周期 Hooks（支持 Codex 与 Claude Code，建议先 `--dry-run` 预览）：

```bash
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws --dry-run
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws

# Claude Code
manual-ops install-hooks --host claude --scope project --project-dir /tmp/manual-ops-ws
```

## 从空工作区到生成 Word 完整示例

下面是一套可以直接复制执行的完整闭环，从空目录 `/tmp/manual-ops-demo` 起步，一路走到生成可编辑 `.docx` 并安全导出公开包（整套命令已实测跑通）。

### 第 1 步：初始化外部工作区并注册 Scope

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-demo/ws
manual-ops init "$MANUAL_OPS_WORKSPACE"

cat > "$MANUAL_OPS_WORKSPACE/scope.json" <<'EOF'
{
  "contract_version": "1.0.0",
  "scope_id": "SCP-0001",
  "scope_version": 1,
  "project_name": "Meridian Risk Desk Manual",
  "target_system_alias": "meridian-demo",
  "access_mode": "read_only",
  "role_alias": "risk_viewer",
  "authorization_ref": "DEMO-001",
  "navigation_discovery": "complete",
  "allowed_actions": ["query", "detail", "navigation"],
  "forbidden_actions": ["create", "update", "delete", "import_export", "approval"],
  "modules": [
    {
      "module_id": "MOD-RISK",
      "title": "Risk Management",
      "entry_routes": ["/"],
      "expected_page_states": ["list"]
    }
  ],
  "created_at": "2026-11-27T10:00:00Z",
  "updated_at": "2026-11-27T10:00:00Z"
}
EOF

manual-ops scope register --workspace "$MANUAL_OPS_WORKSPACE" "$MANUAL_OPS_WORKSPACE/scope.json"
```

### 第 2 步：（可选）按模块导入 PRD

如果你手头有该模块的 PRD，可以现在导入，Agent 探索时会先看目录再按需读切片；没有 PRD 直接跳过这一步。

```bash
manual-ops prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

manual-ops prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
manual-ops prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

### 第 3 步：准备页面截图（实时抓图或复用样例图）

方式 A（已安装 Playwright，连接内置 Demo 实时抓图并画字段级红框）：

```bash
# 先在另一个终端启动 Demo：python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only
manual-ops capture live \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --url http://127.0.0.1:8765/ \
  --output-raw "$MANUAL_OPS_WORKSPACE/screenshots/limits-raw.png" \
  --selector "[data-testid='filter-counterparty']" "Counterparty Filter" \
  --selector "[data-testid='btn-query']" "Query Button" \
  --page-id PG-000001 \
  --operation-id OP-000001 \
  --device-scale-factor 2 \
  --out-json "$MANUAL_OPS_WORKSPACE/ev-001.json"

manual-ops image annotate \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --output-path "$MANUAL_OPS_WORKSPACE/screenshots/limits-annotated.png" \
  --from-evidence-json "$MANUAL_OPS_WORKSPACE/ev-001.json"
```

方式 B（暂未安装 Playwright，直接复用仓库里的合成红框图体验后续流程）：

```bash
cp examples/demo/sample_output/meridian-risk-desk-annotated.png "$MANUAL_OPS_WORKSPACE/screenshots/limits-annotated.png"
```

### 第 4 步：编写功能 Markdown 并重建整份板块 Word（`.docx`）

```bash
cat > "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" <<'EOF'
# Counterparty Limits

<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->
Use the **Counterparty** filter and click **Query** to inspect read-only exposure limits.

![Counterparty Limits List](screenshots/limits-annotated.png)

## Steps

1. Open **Risk Management** -> **Counterparty Limits**.
2. Type a counterparty name in the search input and click **Query**.
3. Review the **Risk Tier** and **Status** columns in the table.
EOF

manual-ops doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"
```

此时 `$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx` 已经生成，可直接用 Word 或 WPS 打开编辑。后续每完成一个新功能（如 `02-alerts.md`），在 `--md` 中追加文件并重跑 `doc build` 即可重建整份板块手册。

### 第 5 步：暂存候选发布、记录 QA 并安全导出

```bash
# 1. 暂存到不可变发布目录
manual-ops release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# 2. 尝试版式渲染（缺少 LibreOffice 或 pdftoppm 时返回退出码 13，不会伪造通过）
manual-ops qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered" || true

# 3. 记录 QA 结论（无渲染器时标为 pending_render；实际核验过渲染图后再用 --engine libreoffice --verdict passed --pages-json ...）
manual-ops qa record \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --artifact "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --engine none \
  --verdict pending_render

# 4. 导出到新的干净目录（先走临时目录扫描，不碰外部已有文件）
manual-ops release export \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --export-dir /tmp/manual-ops-demo/bundle
```

> 当机器具备渲染器并记录了 `verdict: "passed"` 的 QA 后，运行 `manual-ops release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001` 即可原子切换 `current.json` 并将上一版归档。

## 适用与不适用场景

适合：
- 需要为复杂 Web 应用（SaaS、后台管理系统、风控/运营/财务工作台等）编写可编辑 Word 操作手册的团队或个人；
- 多轮探索容易漏页、需要在测试或生产只读环境里安全抓图的场景；
- 希望把探索进度、证据链、文档构建和发布验收全部文件化、可追溯的工作流。

不适合：
- 纯静态几页的小站点（直接手写或只用上游 `app-docs` 更轻）；
- 面向开发者的 API / SDK 参考文档（更适合 OpenAPI / Sphinx / TypeDoc）。

## 与其他 AI 工具的协同

仓库默认按 Agent Skill 结构组织，Hooks 安装器原生支持 **Codex** 与 **Claude Code**，但核心工作流和 CLI 本身不绑定特定模型：
- 在 Codex、Claude Code、Cursor、Antigravity 等任意支持终端调用的 Agent 中，直接读取 `SKILL.md` 并调用 `manual-ops` 即可；
- 也可以不借助 Agent，把 `manual-ops` 当作独立的截图红框标注、Markdown 转 Word 和不可变发布命令行工具使用。

## CLI 命令与退出码

全部 15 组命令都声明在 [`contracts/cli.yaml`](contracts/cli.yaml) 中，并按 [`contracts/`](contracts/) 下的 Draft 2020-12 JSON Schema 校验：

- 诊断与 Hooks：`doctor`、`validate`、`sanitize-check`、`hook`、`install-hooks`
- 工作区状态与策略：`init`、`scope`、`state`、`policy`
- 抓图与字段红框：`capture`、`image`
- 可选 PRD 参考索引：`prd`
- 文档构建、验收与发布：`doc`、`qa`、`release`

退出码：`0`（成功）、`2`（参数错误）、`10`（契约校验失败）、`11`（策略拦截）、`12`（完整性或抓图失败）、`13`（缺少可选能力）、`14`（脱敏扫描拦截）。

## 测试与构建验证

```bash
# 标准库 unittest（未装 Playwright 时自动跳过实时浏览器用例）
python3 -m unittest discover -s tests -v

# 全量测试（包含对 examples/demo/app.py 的实时 Chromium HiDPI 抓图）
python3 -m pytest tests -v

# Wheel 构建检查（与 CI 一致）
python3 -m pip wheel . --no-deps -w dist

# 扫描私网 IP、本机路径、密钥与敏感文件名
python3 scripts/manual_ops.py sanitize-check .
```

## 开源协议与致谢

本项目采用 [MIT License](LICENSE) 开源，可自由使用、修改与分发。

探索基线 [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) 原样纳入自 `jezweb/claude-skills`（MIT License），完整第三方版权说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

欢迎提 Issue 或 PR，协作方式与脱敏红线请见 [CONTRIBUTING.md](CONTRIBUTING.md)。
