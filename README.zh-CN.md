# Manual Ops

[English](README.md) | **简体中文**

一套帮 AI Agent 探索复杂 Web 应用、自动抓图加红框、按文件管理进度，并生成可编辑 Word（`.docx`）操作手册的 Agent Skill 与 CLI 工具。

[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## 解决什么问题

拿浏览器 Agent 去给一个几十个页面、带大量弹窗和页签的 Web 系统写操作手册，只靠提示词很快会碰到这些实际问题：

- 对话一长就忘掉前面看过哪些页面和弹窗，甚至整块漏掉一个模块，最后还报“100% 完成”。
- 只读环境里探索界面时，Agent 手滑点到保存、提交或删除，直接把测试库或线上数据改脏。
- 截图要么给整个屏幕画一个毫无意义的大红框，要么一张图塞七八个框，或者因为高分屏缩放导致红框和按钮对不上。
- 每做完一个功能就去直接改 `.docx` 二进制文件，改几轮排版就乱了；或者 Word 刚生成出来就当成终版发出去，没人检查分页和截断。
- 手头有现成 PRD 能帮 Agent 少走弯路、发现隐藏入口，但把整份 PRD 塞进上下文太占空间，还容易让 Agent 直接照抄过期 PRD 而不看真实界面。

`manual-ops` 把这些容易翻车的环节从提示词挪到了本地文件、JSON Schema、SQLite 状态库和确定性 CLI 校验里。

## 核心亮点

### 1. 自主探索界面 + 同会话字段级红框截图
探索基线直接纳入了上游开源的 [app-docs](vendor/skills/app-docs/SKILL.md)（MIT 协议，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)），帮 Agent 系统性地摸清路由、筛选项、页签、弹窗和表单态。`capture live` 在同一个 Playwright 会话里按 `scale="css"` 截屏并读取 `bounding_box()`，先做三次 DOM 坐标稳定性采样再落盘。`image annotate` 只给需要说明的控件画红框：单图最多 2 个框、单框面积不超过 60%、合计不超过 70%，原图 `raw_image` 的 SHA256 锁定不被覆盖。脱敏涂抹和裁剪按需开启，不在合成数据或非敏感画面上做无用功。

### 2. 文件化进度管理与真实覆盖率
所有目标系统的产出都放在本仓库之外的独立工作区里。单写者 SQLite（`state.sqlite`）做状态真相源，每次变更原子导出两份人眼可读的视图：`progress-summary.md` 和 `pages-snapshot.json`。覆盖率分母按 `scope` 契约里声明的全部模块和 `expected_page_states` 计算，只要有任何声明过的模块一条操作都没登记，`system_completion_pct` 就保持为 `null`，不会报假 100%。中途中断或崩溃后，按 5 步恢复协议续跑，且不会盲目重试结果不明的写操作。

### 3. 支持按模块导入 PRD（按需读取，不塞爆上下文）
仓库本身不内置任何真实业务 PRD。如果目标系统的某些模块有现成 PRD（支持 `.md`、`.txt`、`.docx`），可以用 `prd import` 导进外部工作区：Agent 先用 `prd list` 看章节标题，需要时再用 `prd read --max-chars ...` 按章节号或关键词读受限切片；没有 PRD 的模块自动回退到纯界面自主探索。导入的 PRD 统一标为 `evidence_role: "external_doc"` 与 `untrusted_reference_data: true`，只用来找线索，不能放宽写权限，和线上界面冲突时以实际界面为准。

### 4. 7 事件生命周期 Hooks（适配 Codex 与 Claude Code）
只把提醒写在 `SKILL.md` 里，长对话照样会跑偏，而且 Codex 不会自动加载 `SKILL.md` 头部的 hooks。`manual-ops` 提供了纯标准库实现的轻量入口（`scripts/hook_entry.py`）、通用模板（`hooks/hooks.json`）以及安装命令（`manual-ops install-hooks --host codex|claude`），会自动写入 Python 和脚本的绝对路径，与已有配置合并并备份 `.bak`：

| 事件 | 作用 |
| :--- | :--- |
| `SessionStart` | 会话启动时注入只读规则与当前工作区进度摘要（`additionalContext` JSON）。 |
| `UserPromptSubmit` | 每次提问前提醒只读默认边界并附带最新进度。 |
| `PreToolUse` | 检测到 `manual_ops.py capture ... --click` 且当前没有有效活动 `scope` 时，直接拦截（`permissionDecision: deny`）。 |
| `PostToolUse` | 写文件或调用 CLI 后提醒登记证据、运行 `validate`、功能完成后重建板块 Word。 |
| `PreCompact` | 上下文压缩前刷新进度视图，并把摘要写进压缩后上下文。 |
| `Stop` | 仍有 `pending` 或 `in_progress` 操作时阻止结束（`decision: block`），并检查 `stop_hook_active` 避免死循环。 |
| `SessionEnd` | 会话结束前刷新可读进度视图。 |

因为 `hook_entry.py` 和 `ops/hooks.py` 只依赖 Python 标准库，即使宿主调用的是没装第三方包的系统 Python，Hook 也不会崩溃。

### 5. 三层只读兜底（以及实际能保证的边界）
没有注册有效 `scope` 时，抓图命令在启动浏览器前就会拒绝自动点击。处于 `read_only` 模式时，`capture live` 会做三层检查：
1. 核对 SQLite 里已登记的 `operation_id`，防止调用方用 `--action-category query` 把写操作降级成只读。
2. 点击前检查目标 DOM 元素的属性与文案，拦掉提交、保存、删除等写意图控件。
3. 浏览器上下文禁用 Service Worker（`service_workers="block"`），并在路由层中止 `POST`、`PUT`、`PATCH`、`DELETE` 请求。

边界说明：这三层机制能拦住常规的写请求和明显的写按钮，但没法防住通过 `GET` 请求或 WebSocket 改数据的业务接口。在敏感环境做手册时，仍应配合只读权限账号使用。

### 6. 按板块增量重建 Word、版式 QA 门禁与安全导出
每完成一个功能，更新对应功能的 Markdown（受限语法 + `<!-- claim:CLM-xxxxxx evidence:EV-xxxxxx type:... -->` 证据锚点），用 `doc build` 重新生成整份大板块 `.docx`，每次构建都会核对正文锚点和图片 SHA256。候选版本暂存在不可变的 `releases/REL-.../` 目录中；缺少 LibreOffice 和 `pdftoppm`/PyMuPDF 时，QA 停留在 `pending_render`，禁止晋升。渲染验收通过后，`release promote` 用 `os.replace()` 原子切换 `current.json`。`release export` 先在同级临时目录里完成复制与脱敏扫描再原子交付，失败只清临时目录，绝不删用户已有文件夹；扫描会解包 `.docx` XML、读取图片元数据并在有 PyMuPDF 时抽 `.pdf` 全文，同时把截图和未解析 PDF 列入 `manual_review_required`，提醒人工目视复核。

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

[`examples/demo/sample_output/`](examples/demo/sample_output/) 放了一套针对内置演示应用 `examples/demo/app.py`（Meridian Risk Desk）生成的全合成脱敏样例：

- 字段级红框示意图（最多 2 个框，不框全图）：
  ![合成交易对手复核列表红框示例](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- 带证据锚点的板块 Markdown 源文档：[`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- 自动重建的可编辑 Word 文档：[`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- 标为 `candidate` 和 `pending_render` 的发布与验收清单：[`release.json`](examples/demo/sample_output/release.json)、[`qa.json`](examples/demo/sample_output/qa.json)

## 快速上手

### 1. 安装依赖并检查环境

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 可选：启用实时浏览器抓图（Playwright + Chromium）与 PDF 全文脱敏扫描
pip install -e ".[browser,pdf]"
playwright install chromium

# 检查运行环境和内置 Skill 状态
manual-ops doctor --json
```

### 2. 初始化外部工作区并注册 Scope

把目标系统的状态库、截图、可选 PRD 和发布产物都放在本仓库之外的独立目录：

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-ws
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

### 3. 安装生命周期 Hooks（Codex 或 Claude Code）

```bash
# 先 dry-run 预览合并后的配置，再落盘写入
manual-ops install-hooks --host codex --scope project --project-dir "$MANUAL_OPS_WORKSPACE" --dry-run
manual-ops install-hooks --host codex --scope project --project-dir "$MANUAL_OPS_WORKSPACE"

# Claude Code 用法
manual-ops install-hooks --host claude --scope project --project-dir "$MANUAL_OPS_WORKSPACE"
```

### 4. 按模块导入 PRD（可选）

```bash
manual-ops prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

manual-ops prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
manual-ops prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

### 5. 跑 Demo、重建 Word、记录 QA、发布并安全导出

```bash
# 另开终端启动本地双路径 Demo 应用
python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only

# 从 Markdown 按大板块重建完整 DOCX 候选稿
manual-ops doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"

# 暂存到不可变候选发布目录
manual-ops release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# 渲染逐页图片做版式检查（缺 LibreOffice/pdftoppm 时返回退出码 13）
manual-ops qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered"

# 记录 QA 结论（无渲染器时用 --engine none --verdict pending_render；
# 实际核验过渲染图后用 --engine libreoffice --verdict passed --pages-json <pages.json>）
manual-ops qa record \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --artifact "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --engine none \
  --verdict pending_render

# QA 通过后原子切到 current，并导出到新的干净目录
manual-ops release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001
manual-ops release export --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001 --export-dir /tmp/public-bundle
```

## CLI 命令与退出码

全部 15 组命令都已在 [`contracts/cli.yaml`](contracts/cli.yaml) 声明，并按 [`contracts/`](contracts/) 下的 Draft 2020-12 JSON Schema 校验：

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

# 全量测试（含对 examples/demo/app.py 的实时 Chromium HiDPI 抓图）
python3 -m pytest tests -v

# Wheel 构建检查（与 CI 一致）
python3 -m pip wheel . --no-deps -w dist

# 扫描私网 IP、本机路径、密钥与敏感文件名
python3 scripts/manual_ops.py sanitize-check .
```

## 协议

MIT License，见 [LICENSE](LICENSE) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
