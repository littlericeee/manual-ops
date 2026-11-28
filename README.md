<div align="center">

# Manual Ops

### 面向复杂 Web 应用的 Word（`.docx`）操作手册工作流与 CLI 工具

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-0ea5e9.svg)](SKILL.md)
[![Hooks: Codex & Claude Code](https://img.shields.io/badge/Hooks-Codex%20%26%20Claude%20Code-7c3aed.svg)](hooks/hooks.json)
[![LLM Agnostic](https://img.shields.io/badge/LLM-Agnostic-6366f1.svg)](#与其他-ai-工具的协同)
[![Open Source](https://img.shields.io/badge/Open%20Source-MIT-16a34a.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![CI](https://github.com/littlericeee/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

<br>

帮 AI Agent 探索多模块 Web 系统，记录操作级进度、抓取字段级红框截图，并按板块生成可编辑的 Word 手册。

**16 组 CLI 命令 · 3 种 Word 模板模式 · 7 个跨宿主 Hooks · 3 层只读拦截**

[English](README_EN.md) · [解决什么问题](#解决什么问题) · [核心能力](#核心能力) · [完整运行示例](#从空工作区到生成-word-完整示例) · [安装](#安装与环境检查) · [Hooks](#4-7-事件生命周期-hookscodex--claude-code) · [样例预览](#合成样例预览) · [参与贡献](CONTRIBUTING.md)

</div>

## 解决什么问题

无论你是在给 SaaS 产品、内部后台、多模块运营工作台，还是金融风控、ERP 这类包含几十个页面、弹窗和页签的复杂 Web 系统写操作手册，只靠提示词驱动浏览器 Agent，很快都会碰到这些实际问题：

- 对话一长就忘掉前面看过哪些页面和弹窗，甚至整块漏掉一个模块，最后还报“100% 完成”。
- 只读环境里探索界面时，Agent 手滑点到保存、提交或删除，直接把测试库或线上数据改脏。
- 截图要么给整个屏幕画一个毫无意义的大红框，要么一张图塞七八个框，或者因为高分屏缩放导致红框和按钮对不上。
- 每做完一个功能就去直接改 `.docx` 二进制文件，改几轮排版就乱了；或者 Word 刚生成出来就当成终版发出去，没人检查分页和截断。
- 手头有现成 PRD 能帮 Agent 少走弯路、发现隐藏入口，但把整份 PRD 塞进上下文太占空间，还容易让 Agent 直接照抄过期 PRD 而不看真实界面。

`manual-ops` 把这些容易翻车的环节从提示词挪到了本地文件、JSON Schema、SQLite 状态库和确定性 CLI 校验里。

## 核心能力

### 1. 自主界面探索与字段级红框截图
探索流程基于内置的 [app-docs](vendor/skills/app-docs/SKILL.md)（MIT 协议，归属说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)），覆盖路由、筛选项、页签、弹窗和表单状态。

`capture live` 在同一个 Playwright 会话里以 `scale="css"` 截屏并读取 `bounding_box()`，先经过三次坐标稳定性采样再写入磁盘。`image annotate` 只框选步骤提到的控件，单图最多 2 个红框，单框面积不超过 60%，合计不超过 70%，且不改动原始截图 `raw_image` 的 SHA256。涂抹脱敏和裁剪按需使用，非敏感或合成界面默认不做额外处理。

### 2. 文件化进度管理与覆盖率计算
目标系统的状态库、截图、可选 PRD 和 Word 产物都放在仓库之外的外部工作区，不混入代码仓。`state.sqlite` 作为唯一状态源，每次变更原子导出两份人眼可读的文件：`progress-summary.md` 和 `pages-snapshot.json`。覆盖率分母固定按 `scope` 声明的模块与 `expected_page_states` 计算。会话中断后可按 5 步恢复，结果不明确的写操作会被标记阻塞，不会自动重试。

### 3. 可选按模块导入 PRD
仓库内不包含任何真实业务 PRD。若目标系统的某些模块有现成 PRD（支持 `.md`、`.txt`、`.docx`），可通过 `prd import` 导入外部工作区。Agent 先用 `prd list` 查看章节目录，需要时用 `prd read --max-chars ...` 按章节号或关键词读取受限片段；没有 PRD 的模块直接按界面自主探索。导入的 PRD 均带有 `evidence_role: "external_doc"` 和 `untrusted_reference_data: true` 标记，只作线索参考，不扩大写权限，与实测界面不一致时以界面为准。

### 4. 7 事件生命周期 Hooks（Codex & Claude Code）
长会话里仅靠 `SKILL.md` 提醒容易失效，且 Codex 不会自动加载 `SKILL.md` 头部的 hooks 配置。本仓库提供只依赖 Python 标准库的入口脚本（`scripts/hook_entry.py`）、通用模板（`hooks/hooks.json`）以及 `install-hooks` 命令，写入解释器和脚本的绝对路径，与已有配置合并并保留 `.bak` 备份：

| 事件 | 行为说明 |
| :--- | :--- |
| `SessionStart` | 会话开始时注入只读规则与当前工作区进度摘要（`additionalContext` JSON）。 |
| `UserPromptSubmit` | 每轮提问前提示只读默认规则，并附带最新进度摘要。 |
| `PreToolUse` | 检测到 `manual_ops.py capture ... --click` 且缺少有效活动 `scope` 时拦截（`permissionDecision: deny`）。 |
| `PostToolUse` | 写文件或执行 CLI 后提示登记证据、运行 `validate`、功能完成后重建板块 Word。 |
| `PreCompact` | 上下文压缩前刷新可读进度视图，并将进度摘要带入压缩后的上下文。 |
| `Stop` | 存在 `pending` 或 `in_progress` 操作时阻止结束（`decision: block`），并检查 `stop_hook_active` 避免循环。 |
| `SessionEnd` | 会话结束前刷新进度视图。 |

由于 `hook_entry.py` 和 `ops/hooks.py` 不依赖任何第三方包，即使宿主调用的是未安装依赖的系统 Python，Hook 也能正常运行。

### 5. 三层只读拦截与实际边界
没有有效活动 `scope` 时，`capture live` 会在启动浏览器前拒绝自动点击。在 `read_only` 模式下依次执行三层检查：
1. 核对 SQLite 中已登记的 `operation_id`，防止调用方传入 `--action-category query` 将写操作降级。
2. 点击前检查目标 DOM 元素的属性和文案，拦截提交、保存、删除等写意图控件。
3. 在浏览器上下文中禁用 Service Worker（`service_workers="block"`），并在路由层中止 `POST`、`PUT`、`PATCH`、`DELETE` 请求。

边界说明：这三层机制针对常规写请求和常见写按钮，无法拦截通过 `GET` 请求或 WebSocket 修改数据的接口。在敏感环境编写手册时，仍应配合只读账号使用。

### 6. 三模式 Word 模板、干净正文构建、版式 QA 与安全导出
不是所有团队都需要同一套 Word 格式，`manual-ops` 支持三种模板模式（均兼容 `zh-CN` 与 `en-US` 双语规范）：
- **模式 A（内置标准模板）**：内置 4 套原创 MIT 模板（`modern-saas`、`enterprise-sop` 对齐 ISO/IEC/IEEE 26514 与 GB/T 8567、`quickstart-guide`、`compliance-audit`），开箱即用。
- **模式 B（参考已有手册）**：上传一份旧 `.docx` 手册运行 `manual-ops template extract`，自动识别语言、纸张边距、字体颜色、表头底色、图题格式与章节骨架，输出 `template_profile.json` 供确认。
- **模式 C（自定义 Word 模板）**：上传带公司 Logo、页眉页脚和占位符（`{{SECTION_TITLE}}`、`{{VERSION}}`、`{{DATE}}`、`{{ROLE_ALIAS}}`）的 `.docx`，运行 `manual-ops template inspect` 校验样式映射后直接套用母版生成。

每完成一个功能，更新对应受限 Markdown（带 `<!-- claim:CLM-xxxxxx evidence:EV-xxxxxx type:... -->` 证据锚点），用 `doc build` 重新生成整份板块 `.docx`。面向终端用户的 Word 不输出内部统计行，缺口表默认留在 `state.sqlite` / `release.json`（仅 `compliance-audit` 或显式传 `--include-gaps-appendix` 时附在附录），并对正文中的 AI 过程词或兜底词给出 `prose_warnings` 告警。浏览器抓图同样支持 `capture login`（可见浏览器手动 SSO/扫码登录保存外部 profile）、`--headed`、`--channel` 以及长表单 `--scroll-to` / `--full-page`。

候选版本存放在不可变的 `releases/REL-.../` 目录中。缺少 LibreOffice 与 `pdftoppm`/PyMuPDF 时，QA 停留在 `pending_render`，不能晋升。版式验收通过后，`release promote` 通过 `os.replace()` 原子切换 `current.json`。`release export` 先在同级临时目录复制文件并完成脱敏扫描再原子交付，失败时只清理临时目录，不触碰用户已有文件夹。扫描覆盖文本文件、`.docx` 解包 XML、图片元数据以及 `.pdf` 全文（需安装 PyMuPDF），截图和未解析 PDF 会记入 `manual_review_required` 交由人工复核。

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

[`examples/demo/sample_output/`](examples/demo/sample_output/) 中提供了一套基于内置演示应用 `examples/demo/app.py`（Meridian Risk Desk）生成的合成样例：

- 字段级红框示意图（最多 2 个框，不框全图）：
  ![合成交易对手复核列表红框示例](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- 带证据锚点的板块 Markdown 源文档：[`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- 自动生成的可编辑 Word 文档：[`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- 标为 `candidate` 和 `pending_render` 的发布与验收清单：[`release.json`](examples/demo/sample_output/release.json)、[`qa.json`](examples/demo/sample_output/qa.json)

## 安装与环境检查

```bash
git clone https://github.com/littlericeee/manual-ops.git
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

为 Codex 或 Claude Code 安装 7 事件生命周期 Hooks（可先用 `--dry-run` 查看将写入的配置）：

```bash
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws --dry-run
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws

# Claude Code
manual-ops install-hooks --host claude --scope project --project-dir /tmp/manual-ops-ws
```

## 从空工作区到生成 Word 完整示例

下面的步骤从空目录 `/tmp/manual-ops-demo` 开始，一路跑到生成可编辑 `.docx` 并导出公开包，可以直接复制执行。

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

没有 PRD 时跳过即可。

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

方式 A（已安装 Playwright，连接内置 Demo 实时抓图并标注字段红框）：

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

方式 B（未安装 Playwright，直接复制仓库里的合成红框图）：

```bash
cp examples/demo/sample_output/meridian-risk-desk-annotated.png "$MANUAL_OPS_WORKSPACE/screenshots/limits-annotated.png"
```

### 第 4 步：编写功能 Markdown 并生成板块 Word（`.docx`）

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

完成后，`$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx` 可以直接用 Word 或 WPS 打开编辑。后续每新增一个功能文件（如 `02-alerts.md`），在 `--md` 中追加路径并重新运行 `doc build` 即可重建整份板块手册。

### 第 5 步：暂存候选发布、记录 QA 并安全导出

```bash
# 1. 暂存到不可变发布目录
manual-ops release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# 2. 尝试版式渲染（缺少 LibreOffice 或 pdftoppm 时返回退出码 13）
manual-ops qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered" || true

# 3. 记录 QA 结论（无渲染器时填 pending_render；核验渲染图后再用 --engine libreoffice --verdict passed --pages-json ...）
manual-ops qa record \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --artifact "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --engine none \
  --verdict pending_render

# 4. 导出到新的干净目录（先走临时目录扫描，不触碰已有文件）
manual-ops release export \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --export-dir /tmp/manual-ops-demo/bundle
```

> 当机器具备渲染器并写入了 `verdict: "passed"` 的 QA 记录后，运行 `manual-ops release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001` 即可原子切换 `current.json` 并将上一版归档。

## 适用范围

适合需要为多模块 Web 应用（SaaS、后台管理系统、运营或风控工作台等）编写可编辑 Word 手册、且需要防漏页和只读约束的场景。如果只是几页静态页面，直接手写或单独使用 `app-docs` 更省事；如果是面向开发者的 API/SDK 文档，OpenAPI、Sphinx 或 TypeDoc 更合适。

## 与其他 AI 工具的协同

仓库按 Agent Skill 目录组织，Hooks 安装命令原生支持 Codex 和 Claude Code，核心流程与 CLI 本身不绑定特定模型。在 Cursor、Antigravity 等支持终端调用的 Agent 中直接读取 `SKILL.md` 并调用 `manual-ops` 即可；也可以不经过 Agent，单独将其作为截图红框标注、Markdown 转 Word 和发布校验工具使用。

## CLI 命令与退出码

全部 16 组命令声明在 [`contracts/cli.yaml`](contracts/cli.yaml) 中，并按 [`contracts/`](contracts/) 下的 Draft 2020-12 JSON Schema 校验：

- 诊断与 Hooks：`doctor`、`validate`、`sanitize-check`、`hook`、`install-hooks`
- 工作区状态与策略：`init`、`scope`、`state`、`policy`
- 抓图与字段红框：`capture`（`live` / `login`）、`image`
- 可选参考资料与模板：`prd`、`template`（`list` / `show` / `extract` / `inspect`）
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

本项目基于 [MIT License](LICENSE) 发布。

探索基线 [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) 纳入自 `jezweb/claude-skills`（MIT License），第三方版权声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

欢迎提交 Issue 或 PR，开发环境与脱敏要求请见 [CONTRIBUTING.md](CONTRIBUTING.md)。
