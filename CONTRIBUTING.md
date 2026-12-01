# Contributing to Manual Ops

欢迎参与 `manual-ops` 的共建。不管是修一个边界 bug、补充新的宿主 Hook 适配，还是完善合成 Demo 与文档，都很欢迎提 Issue 或 PR。

## 优先欢迎的贡献方向

1. **宿主 Hooks 适配**：扩展 `install-hooks` 对更多 Agent 宿主（如 Cursor、Windsurf 等）的配置合并支持，保持 `scripts/hook_entry.py` 与 `scripts/manual_ops_core/hooks.py` 纯 Python 标准库零第三方依赖。
2. **渲染与版式 QA 能力**：改善 LibreOffice / PyMuPDF / `pdftoppm` 跨平台探测与逐页排版异常检测（如截断、空白页、图片溢出）。
3. **只读防线与契约测试**：补充更多真实 Web 场景的 DOM 写意图边界测试、非 ASCII 路径测试或崩溃恢复测试。
4. **合成 Demo 场景**：在 `examples/demo/` 下补充新的 100% 合成交互场景（例如审批流、导入导出弹窗、多级联动表单），帮助验证抓图与红框规则。
5. **文档与翻译**：改进中文 [README.md](README.md)、英文 [README_EN.md](README_EN.md) 或其他语言文档。

## 本地开发环境

```bash
git clone https://github.com/littlericeee/manual-ops.git
cd manual-ops

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 如需跑实时浏览器测试
pip install -e ".[browser,pdf]"
playwright install chromium
```

## 提交 PR 前的必跑检查

所有 PR 都必须通过以下检查（与 `.github/workflows/ci.yml` 一致）：

```bash
# 1. 标准库单测（如安装了 Playwright，建议同时跑 pytest tests -v）
python3 -m unittest discover -s tests -v

# 2. Wheel 打包验证
python3 -m pip wheel . --no-deps -w dist && rm -rf dist

# 3. 脱敏与卫生扫描（必须退出码 0）
python3 scripts/manual_ops.py sanitize-check .

# 4. 空白与格式检查
git diff --check
```

## 不可逾越的红线

- **严禁提交真实业务数据与敏感信息**：不得在代码、测试、样例或文档中出现真实公司名、内部产品名、真实 PRD、内网 IP、个人本机路径、Cookie、`.env` 或任何密钥。测试需要构造脏样本时，必须使用动态拼接的合成字符串。
- **严禁破坏外部工作区隔离**：不要把目标系统的 `state.sqlite`、原始截图或个人浏览器 profile 放进本仓库。
- **严禁修改 `vendor/skills/app-docs/` 的上游快照内容**：如需升级上游版本，请在 PR 中同步更新 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 的 commit SHA 与说明。
- **不要弱化安全与诚实边界**：不得在缺少有效 `scope` 时放开自动点击，不得把未渲染的 Word 标成 `passed`，也不得在覆盖率计算中剔除未登记模块。

## 提交流程

1. Fork 本仓库并从 `main` 切出新分支（例如 `fix/export-temp-dir` 或 `feat/hook-cursor`）。
2. 完成改动并补齐对应的单元测试；如果改动了 CLI 参数或 Schema，同步更新 `contracts/cli.yaml` 与 `contracts/*.schema.json`。
3. 运行上面的全部验证命令并确认全绿。
4. 提交 Pull Request，说明改动动机、验证方式以及对现有契约或用户的可见影响。

## 开源授权说明

本项目采用 [MIT License](LICENSE)。提交 PR 即表示你确认所提交代码与文档为原创或具备合法授权，并同意在 MIT 协议下合入发布。
