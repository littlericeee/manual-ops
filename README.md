<div align="center">

# Manual Ops

### 面向复杂 Web 应用的 Word（`.docx`）操作手册工作流与 CLI 工具

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-0ea5e9.svg)](SKILL.md)
[![Hooks: Codex & Claude Code](https://img.shields.io/badge/Hooks-Codex%20%26%20Claude%20Code-7c3aed.svg)](hooks/hooks.json)
[![LLM Agnostic](https://img.shields.io/badge/LLM-Agnostic-6366f1.svg)](#安装)
[![Open Source](https://img.shields.io/badge/Open%20Source-MIT-16a34a.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![CI](https://github.com/littlericeee/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

<br>

帮 AI Agent 探索多模块 Web 系统，记录操作级进度、抓取字段级红框截图，并按板块生成可编辑的 Word 手册。

**16 组 CLI 命令 · 3 种 Word 模板模式 · 7 个跨宿主 Hooks · 3 层只读拦截**

[English](README_EN.md) · [解决什么问题](#解决什么问题) · [核心能力](#核心能力) · [效果展示](#效果展示) · [安装](#安装) · [对话用法](#对话用法) · [系统架构](#系统架构) · [CLI 示例](#离线验证与-cli-完整示例) · [参与贡献](CONTRIBUTING.md)

</div>

## 解决什么问题

无论你是在给 SaaS 产品、内部后台、多模块运营工作台，还是金融风控、ERP 这类包含几十个页面、弹窗和页签的复杂 Web 系统写操作手册，只靠提示词驱动浏览器 Agent，很快都会碰到这些实际问题：

- 对话一长就忘掉前面看过哪些页面和弹窗，甚至整块漏掉一个模块，最后还报“100% 完成”。
- 只读环境里探索界面时，Agent 手滑点到保存、提交或删除，直接把测试库或线上数据改脏。
- 截图要么给整个屏幕画一个毫无意义的大红框，要么一张图塞七八个框，或者因为高分屏缩放导致红框和按钮对不上。
- 每做完一个功能就去直接改 `.docx` 二进制文件，改几轮排版就乱了；或者 Word 刚生成出来就当成终版发出去，没人检查分页和截断。
- 手头有现成 PRD 能帮 Agent 少走弯路、发现隐藏入口，但把整份 PRD 塞进上下文太占空间，还容易让 Agent 直接照抄过期 PRD 而不看真实界面。

`manual-ops` 把这些容易出岔子的环节从提示词挪到了本地账本、结构化契约和确定性校验里。

## 核心能力

### 1. 自主界面探索与字段级红框截图
探索流程基于内置的 [app-docs](vendor/skills/app-docs/SKILL.md)（MIT 协议，归属说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)），覆盖路由、筛选项、页签、弹窗和表单状态。

截图和读取按钮坐标都在同一次浏览器会话里完成，先连续采样三次确认控件位置稳定后再截屏，避免高分屏缩放导致红框错位。标注时只框选操作步骤提到的控件，单图最多画 2 个红框，单个框不超过画面 60%、合计不超过 70%，原始截图的校验值保持不变；需要遮挡敏感字段或裁剪时再按需开启。

### 2. 文件化进度管理与覆盖率计算
目标系统的状态库、截图、可选 PRD 和 Word 产物都放在仓库之外的外部工作区，不混入代码仓。进度统一写进本地 SQLite 账本，每次变更都会同步刷新人眼可读的摘要视图。覆盖率分母固定按预先登记的全部模块和预期页面状态计算；会话中途断开时可按恢复流程续跑，遇到结果不明确的写操作会直接标为阻塞，不盲目重试。

### 3. 可选按模块导入 PRD
仓库内不包含任何真实业务 PRD。如果目标系统的某些模块有现成 PRD（支持 Markdown、纯文本和 Word 文档），可以按模块导入外部工作区。Agent 先看章节目录，需要时按章节或关键词只读少量片段，避免把整份文档塞进上下文；没有 PRD 的模块直接按实时界面探索。导入文档只作外部参考线索，不会扩大写权限，和实际界面有出入时一律以界面为准。

### 4. 7 事件生命周期 Hooks（Codex & Claude Code）
长会话里仅靠提示词提醒容易失效，且不同宿主对 Hook 的加载方式也不一样。安装时一条命令就能合并配置并保留备份文件，让这些检查在关键节点自动触发：

| 事件 | 行为说明 |
| :--- | :--- |
| `SessionStart` | 会话开始时注入只读约束和当前工作区进度摘要。 |
| `UserPromptSubmit` | 每轮对话前提醒默认只读规则，并附带最新进度摘要。 |
| `PreToolUse` | 检测到带自动点击的抓图命令但缺少有效作用域时直接拦截。 |
| `PostToolUse` | 写文件或调用 CLI 后提醒登记证据、运行校验，并在功能完成后重建板块 Word。 |
| `PreCompact` | 上下文压缩前刷新进度视图，并把当前进度带入压缩后的上下文。 |
| `Stop` | 仍有未关闭操作时阻止提前结束，同时避免反复拦截死循环。 |
| `SessionEnd` | 会话结束前刷新进度视图。 |

Hook 入口只依赖 Python 标准库，即使宿主调用的是未安装依赖的系统 Python 也能正常运行。

### 5. 三层只读拦截与实际边界
没有登记有效作用域时，浏览器在启动前就会拒绝任何自动点击。在只读模式下，拦截分三层生效：
1. 核对账本里登记的任务类别，防止把写操作伪装成只读查询绕过拦截。
2. 点击前检查按钮的文案与 DOM 属性，拦截提交、保存、删除等带写入意图的控件。
3. 在浏览器上下文禁用 Service Worker，并在路由层中止变更类 HTTP 请求；只有人工显式配置了只读白名单的查询类 `POST` 接口才会放行，拦截提示也会写明是加载页面时触发还是点击后触发。

边界说明：这三层机制针对常规写请求和常见写按钮，无法拦截通过 `GET` 请求或 WebSocket 修改数据的接口。在敏感环境编写手册时，仍应配合只读账号使用。

### 6. 三模式 Word 模板
不同团队的文档规范差异很大，因此工具支持三种模板模式，且均兼容中英文双语规范：
- **模式 A（内置标准模板）**：内置 4 套原创 MIT 模板（现代 SaaS、对齐 ISO/IEC/IEEE 26514 与 GB/T 8567 的企业 SOP、快速入门指南、合规审计），开箱即用。
- **模式 B（参考已有手册）**：传入一份旧 `.docx` 手册，自动提取语言、纸张边距、字体颜色、表头底色、图题格式与章节骨架，生成可复用的模板配置。
- **模式 C（自定义 Word 模板）**：传入带公司 Logo、页眉页脚和标题、版本、日期、角色等占位符的 `.docx` 母版，校验样式映射后直接套版生成。

## 效果展示

下面是一套基于内置合成演示应用 [`examples/demo/app.py`](examples/demo/app.py)（Meridian Risk Desk）生成的完整输出：左边是只读模式下截取的字段级红框图，右边是用 `modern-saas` 预设直接重建出来的板块 Word 内容预览。

| 1. 字段级 DOM 红框截图（单图最多 2 个框） | 2. 生成的板块 Word 内容预览（`meridian-risk-desk.docx`） |
|---|---|
| ![合成交易对手复核列表红框示例](examples/demo/sample_output/meridian-risk-desk-annotated.png) | ![meridian-risk-desk.docx 板块成稿内容预览](examples/demo/sample_output/meridian-risk-desk-docx-preview.png) |

样例产物文件：
- 带证据锚点的板块 Markdown 源文档：[`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- 自动生成的可编辑 Word 文档：[`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- 发布与验收清单：[`release.json`](examples/demo/sample_output/release.json)、[`qa.json`](examples/demo/sample_output/qa.json)（右图为生成的 `.docx` 内容与结构预览；缺少 LibreOffice 时，`qa.json` 会保持 `pending_render`，发布停留在 `candidate`）

## 安装

### 1. 安装 Agent Skill

按宿主工具运行对应命令安装 Skill：

**Claude Code**

```bash
npx skills add littlericeee/manual-ops --skill manual-ops --global --agent claude-code
```

**Codex**

```bash
npx skills add littlericeee/manual-ops --skill manual-ops --global --agent codex
```

**其他 Agent（Cursor、Windsurf、Gemini CLI、GitHub Copilot 等）**

```bash
npx skills add littlericeee/manual-ops --skill manual-ops --global --agent '*'
```

这里加 `--skill manual-ops` 是为了选中主 Skill（仓库另外在 `vendor/skills/app-docs/` 内置了探索基线）；去掉 `--global` 则只安装到当前项目。

**手动安装与脱离 Agent 单独使用**

如果宿主工具不支持 Skills CLI：直接加载克隆后的仓库根目录，或把 [SKILL.md](SKILL.md)、[references/](references)、[templates/](templates) 和 [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) 复制到宿主的 Skills 目录（如 `~/.claude/skills/manual-ops/` 或 `~/.codex/skills/manual-ops/`）。这套流程与 CLI 不绑定特定模型；不经过 Agent 时，也可以直接把它当作字段红框标注、Markdown 转 Word 和发布校验工具使用。

### 2. 安装本地 Python CLI（必需）

Skill 依赖本机 `manual-ops` 命令管理进度库、只读抓图、红框标注和 Word 构建：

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

### 3. 安装 7 事件生命周期 Hooks（Codex / Claude Code 推荐）

为当前外部工作区或目标项目挂载 Hooks（建议先加 `--dry-run` 查看将写入的配置）：

```bash
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws --dry-run
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws

# Claude Code
manual-ops install-hooks --host claude --scope project --project-dir /tmp/manual-ops-ws
```

## 对话用法

装好 Skill、CLI 和 Hooks 后，可以直接在对话里给 Agent 下任务。

**1. 只读探索系统并生成带红框截图的 Word 手册**

```text
请使用 manual-ops 只读探索 https://staging.example.com 的核心模块，生成中文操作手册。
外部工作区放在 /tmp/manual-ops-ws，使用内置 modern-saas 模板（zh-CN）。
严格保持 read_only 模式，先注册 scope，再逐模块抓图、画字段红框并生成 .docx。
```

**2. 结合模块 PRD 与公司现有 Word 模板**

```text
请用 manual-ops 给 https://staging.example.com 生成 Risk Management 板块操作手册，工作区用 /tmp/manual-ops-ws。
先导入模块 PRD（/tmp/risk-prd.md）作为探索线索（界面与 PRD 不一致时以真实界面为准），
并用 /tmp/company-template.docx 通过 template inspect 套用公司页眉页脚和占位符生成 Word。
```

**3. 需要人工扫码或 SSO 登录的系统**

```text
我要给 https://staging.example.com 写操作手册，工作区在 /tmp/manual-ops-ws。
这个系统需要 SSO 登录，请先用 manual-ops capture login 打开可见浏览器等我手动登录并保存外部 profile，
登录完成后再以 read_only 模式开始探索和生成手册。
```

所有 SQLite 状态、原始截图、PRD 和生成的 Word 文件都留在外部工作区，不写入代码仓库。只读模式下会自动拦截写意图控件和非 GET 写请求，每张标注图最多画 2 个字段红框，每个功能完成后都会从 Markdown 重新生成整份板块 `.docx`。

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

## 离线验证与 CLI 完整示例

想单独测试 CLI 或从空目录跑通“初始化工作区 → 抓图标注 → 生成 Word → 暂存导出”，可以展开下面的 5 步完整命令直接执行：

<details>
<summary>从空目录 /tmp/manual-ops-demo 跑到导出可编辑 Word 的 5 步 CLI 示例</summary>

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

</details>

## 适用范围

适合需要为多模块 Web 应用（SaaS、后台管理系统、运营或风控工作台等）编写可编辑 Word 手册、且需要防漏页和只读约束的场景。如果只是几页静态页面，直接手写或单独使用 `app-docs` 更省事；如果是面向开发者的 API/SDK 文档，OpenAPI、Sphinx 或 TypeDoc 更合适。

## CLI 命令与退出码

全部 16 组命令声明在 [`contracts/cli.yaml`](contracts/cli.yaml) 中，并按 [`contracts/`](contracts/) 下的 Draft 2020-12 JSON Schema 校验：

- 诊断与 Hooks：`doctor`、`validate`、`sanitize-check`、`hook`、`install-hooks`
- 工作区状态与策略：`init`、`scope`、`state`、`policy`
- 抓图与字段红框：`capture`（`live` / `login`）、`image`
- 可选参考资料与模板：`prd`、`template`（`list` / `show` / `extract` / `inspect`）
- 文档构建、验收与发布：`doc`、`qa`、`release`

退出码：`0`（成功）、`2`（参数错误）、`10`（契约校验失败）、`11`（策略拦截）、`12`（完整性或抓图失败）、`13`（缺少可选能力）、`14`（脱敏扫描拦截）。

补充说明：生命周期 Hooks 由纯 Python 标准库模块 `scripts/hook_entry.py` 与 `scripts/manual_ops_core/hooks.py` 驱动（`PreToolUse` / `PostToolUse` 同时匹配 `manual-ops` 与 `manual_ops.py`）；`capture live` 支持重复传入 `--allow-readonly-post-pattern REGEX` 放行已知只读 `POST` 查询接口，拦截提示会区分 `page_load` 与 `post_click` 阶段。

## 测试与构建验证

```bash
# 代码规范检查（与 CI 一致；先安装 .[dev]）
ruff check scripts tests examples

# 标准库 unittest（未装 Playwright 时自动跳过实时浏览器用例）
python3 -m unittest discover -s tests -v

# 全量测试（包含对 examples/demo/app.py 的实时 Chromium HiDPI 抓图）
python3 -m pytest tests -v

# Wheel 构建检查（与 CI 一致，仅打包 manual_ops_core 避免顶层命名冲突）
python3 -m pip wheel . --no-deps -w dist

# 扫描私网 IP、本机路径、密钥与敏感文件名
python3 scripts/manual_ops.py sanitize-check .
```

## 开源协议与致谢

本项目基于 [MIT License](LICENSE) 发布。

探索基线 [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) 纳入自 `jezweb/claude-skills`（MIT License），第三方版权声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

欢迎提交 Issue 或 PR，开发环境与脱敏要求请见 [CONTRIBUTING.md](CONTRIBUTING.md)。
