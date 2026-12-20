# Contributing to meta-stats

English | [简体中文](#简体中文)

Thanks for helping. meta-stats is small on purpose: one collector, SQLite, a CSV report and an optional read-only MCP server. Changes that keep it that way are the easiest to accept.

## Before you start

- **Bugs:** open an issue with the bug template. Include the command you ran, what you expected and the relevant lines of `/var/log/meta-stats/run.log`. **Remove tokens, app secrets and Page IDs you don't want public** before you paste anything.
- **New metrics or features:** open an issue first, so we can agree on the approach before you write code. For a new Meta metric, link Meta's documentation for it and, if you can, show one real API answer (with IDs and tokens removed).
- **Security problems:** do not open an issue. Follow [SECURITY.md](SECURITY.md).

## Development setup

```bash
git clone https://github.com/lishuai9584/meta-stats
cd meta-stats
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check .
python -m pytest
```

Tests use recorded fixtures in `tests/fixtures/` and make no network calls. Never commit a real token, app secret, database or `config.env`.

## Checks

Run every check locally before you open or update a pull request:

```bash
scripts/check.sh
```

It runs ruff and pytest (Python 3.10 and 3.12 when both are installed), shellcheck, and the install smoke test in `debian:12` and `ubuntu:24.04` containers (needs Docker). The same checks run in GitHub Actions on every pull request.

## Pull requests

- One topic per pull request, with tests for the behaviour you change.
- Keep the data honest: a metric Meta does not return stays blank (`None`), never `0`, and the `note` column says why.
- Update both `README.md` and `README.zh-CN.md` (and `docs/*.md` with their `.zh-CN.md` twins) when you change something users see. If you can only write one language, say so in the pull request and we will translate.
- Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
- Paste the output of `scripts/check.sh` into the pull request description.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).

---

## 简体中文

欢迎参与。meta-stats 刻意保持小巧：一个采集脚本、SQLite、CSV 报表，加一个可选的只读 MCP 服务。

- **报 bug**：用 bug 模板开 issue，写清运行的命令、预期结果和 `/var/log/meta-stats/run.log` 里的相关几行。**贴之前删掉令牌、app secret 和不想公开的主页 ID。**
- **新指标或新功能**：先开 issue 商量做法再写代码。新的 Meta 指标请附上 Meta 官方文档链接，最好再附一次真实接口返回（去掉 ID 和令牌）。
- **安全问题**：不要开 issue，按 [SECURITY.md](SECURITY.md) 私下报告。
- **提交 PR 前**：本地运行 `scripts/check.sh`（ruff、pytest、shellcheck、Docker 里的安装冒烟测试），把完整输出贴进 PR 描述。GitHub Actions 也会在每个 PR 上跑同样的检查。
- **PR 要求**：一个 PR 只做一件事并带测试；Meta 没给的指标留空，不要填 0；用户能看到的改动同时更新中英文文档；在 [CHANGELOG.md](CHANGELOG.md) 的 Unreleased 下加一行。
- 提交即表示你同意按 [MIT 许可证](LICENSE) 授权你的贡献。
