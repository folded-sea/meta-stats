# meta-stats

[English](README.md) | 简体中文

自托管的每日数据工具：直接从 Meta Graph API 拉取你的 **Facebook 主页 Reels** 和 **Instagram Reels** 每一条的数据。一个小 Python 程序由 cron 每天运行一次，把每次快照存进 SQLite，并为每条 Reel 写一行 CSV。不需要付费服务或看板。

## 能得到什么

- **每条 Reel 每天一行**，写在 `reports/video_report_YYYY-MM-DD.csv`（另有 `latest.csv`）：播放数（含重播，对应 Meta 后台的浏览量）、不含重播的首次播放（仅 Facebook）、较昨天新增播放、观看人数和覆盖人数（仅 Instagram）、平均和总观看时长、3 秒留存、看到结尾的比例和流失最多的时间点（仅 Facebook）、跳过率（仅 Instagram）、互动次数、点赞/心情、评论、分享、收藏、关注。Facebook 的 API 不提供 Reels 的观看人数、覆盖人数和展示次数，这几项留空。
- 指标拿不到时**留空，不写 0**，`note` 列说明原因。每次运行都会把各列含义写进 `reports/README.md`。
- **历史数据存在 SQLite**（见 `meta_stats/schema.sql`），可以自己查趋势。同一天重跑只更新，不产生重复行。
- **令牌维护**：令牌无效或 14 天内到期时告警，会过期的令牌满 30 天自动续期。
- **可选的只读 MCP 服务**：让 Claude 回答关于你数据的问题，而且它永远拿不到你的 Meta 令牌。

目前只采集 Reels，其他类型的帖子暂不支持。

## 工作方式

- Meta Graph API **v27.0**，在代码里固定。
  - Facebook：`/{page-id}/video_reels` 和 `video_insights`（发布以来的累计指标）。
  - Instagram：`/{ig-user-id}/media`（只取 Reels）和媒体 `insights`。Instagram 数据最多可能延迟 48 小时。
- 请求都带 `appsecret_proof` 签名。程序记录 Meta 的用量响应头，用量超过 80% 就停止采集。令牌和密钥在日志、数据库和邮件里都会被遮盖。
- 日期按美国太平洋时间（`America/Los_Angeles`）计算。

## 需要准备

- Debian 或 Ubuntu 服务器，Python 3.10+（缺 `python3-venv`、`cron` 时安装脚本会自己装）
- 一个 Meta 应用，以及带 `pages_show_list`、`pages_read_engagement`、`read_insights`、`instagram_basic`、`instagram_manage_insights` 权限的系统用户令牌（或主页令牌）：见 [docs/meta-setup.zh-CN.md](docs/meta-setup.zh-CN.md)
- 一个 Facebook 主页；要 Instagram 数据的话，再加一个与它关联的 Instagram 专业账号

## 快速开始

```bash
sudo git clone https://github.com/folded-sea/meta-stats /opt/meta-stats
sudo bash /opt/meta-stats/deploy/install.sh
```

然后用 `sudoedit /etc/meta-stats/config.env` 填好配置，再运行一次脚本验证令牌。完整说明（包括 MCP 服务、更新、卸载和备份）见 [docs/install.zh-CN.md](docs/install.zh-CN.md)。

以后更新只需一条命令：`sudo bash /opt/meta-stats/deploy/update.sh`。它会拉代码、重新安装、做健康检查，最后告诉你还有没有必须做的事（默认英文，在 `config.env` 里加 `META_STATS_LANG=zh` 改为中文）（见 [第 6 节](docs/install.zh-CN.md#6-更新以后每次都只跑这一条)）。

真实的凭据只放在服务器上的 `/etc/meta-stats/config.env`，不要提交进仓库。

## 配置

所有配置都在 `/etc/meta-stats/config.env` 里（参考 [config.env.example](config.env.example)）：

| 配置项 | 含义 |
| --- | --- |
| `META_APP_ID`、`META_APP_SECRET` | 你的 Meta 应用 |
| `META_TOKEN` | 系统用户令牌或主页令牌 |
| `META_TOKEN_REFRESHED_AT` | 令牌最近一次签发的 UTC 时间，例如 `2026-01-01T00:00:00Z`。会过期的令牌满 30 天自动续期，并更新这个值。 |
| `FB_PAGE_ID` | Facebook 主页 ID |
| `IG_USER_ID` | Instagram 账号 ID；留空时从主页自动读取 |
| `UTM_MAP_PATH` | 可选：`utm_map.csv` 的路径（默认 `/etc/meta-stats/utm_map.csv`） |
| `META_STATS_LANG` | 可选：填 `zh` 时 `deploy/update.sh` 输出中文（默认英文） |
| `UMAMI_URL`、`UMAMI_API_KEY`、`UMAMI_WEBSITE_IDS` | 可选：见[可选集成](#可选集成) |
| `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM`、`MAIL_TO`、`REPORT_EMAIL` | 可选：见[可选集成](#可选集成) |

## 用法

```bash
meta-stats --once          # 拉取全部数据并生成当天报告
meta-stats --report        # 只用 SQLite 里的数据重新生成 CSV，不调接口
meta-stats --check-token   # 查看令牌状态和到期时间
```

用安装脚本装的服务器上，以 `sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats ...` 运行。`python -m meta_stats` 也可以用。

其他参数：`--config`、`--db`、`--reports-dir`、`--utm-map`、`--log-file`、`--date YYYY-MM-DD`。默认路径在 `/etc/meta-stats`、`/var/lib/meta-stats` 和 `/var/log/meta-stats`。

## 可选集成

### Umami 网站访问

如果你自建了 [Umami](https://umami.is/)，meta-stats 可以按 `utm_content` 为每条 Reel 加上 `site_visitors`、`site_visits` 和 `visit_rate` 三列。

- 三项全填：`UMAMI_URL`、`UMAMI_API_KEY`（只读账号的 key）和 `UMAMI_WEBSITE_IDS`（逗号分隔）。三项全留空就跳过 Umami；只填一部分会报配置错误。
- 在 `/etc/meta-stats/utm_map.csv` 里每条 Reel 加一行：`platform,video_id_or_permalink,utm_content`，并在随 Reel 发布的链接里用同一个 `utm_content`。
- meta-stats 调用 `POST /api/reports/breakdown`，按 `utmContent` 分组。累计访客数按发布日到报告日的整个区间查询，回访的人不会重复计算。Umami 连续两次失败会告警。

### 邮件

设置 `SMTP_HOST`、`MAIL_FROM` 和 `MAIL_TO`（按需再加 `SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`；STARTTLS，465 端口用 SSL）就能收到告警邮件。`REPORT_EMAIL=on` 还会每天发送 CSV。不配 SMTP 时，告警只写日志。

## 可选：只读 MCP 服务

`meta-stats-mcp` 是独立的只读远程 MCP 服务，自带单用户 OAuth 2.0 + DCR + PKCE。Claude 可以通过它查询本地 `stats.db`，它从不接触 Meta 令牌。

```bash
sudo bash /opt/meta-stats/deploy/install.sh --with-mcp
```

配置、HTTPS、在 Claude 里添加连接器以及 `revoke-all`，见 [docs/install.zh-CN.md](docs/install.zh-CN.md#5-可选只读-mcp-服务)。对公网开放前请先看 [SECURITY.md](SECURITY.md)。

## 开发

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check .
python -m pytest
```

测试使用录好的样例数据，不会发起网络请求。

提交或更新 PR 前，用一条命令跑完全部检查，并把**完整输出**贴进 PR 说明。GitHub Actions 会在每个 PR 上跑同样的检查：

```bash
scripts/check.sh
```

它会运行 ruff 和 pytest（本机同时有 Python 3.10 和 3.12 就两个都跑，否则用默认的 `python3`）、shellcheck，以及在 `debian:12` 和 `ubuntu:24.04` 容器里的安装冒烟测试（`tests/install_smoke.sh`）。任一步失败都以非 0 退出。没有 Docker 时冒烟测试不会运行，按失败计。

## 参与贡献

欢迎提 issue 和 PR：见 [CONTRIBUTING.md](CONTRIBUTING.md) 和[行为准则](CODE_OF_CONDUCT.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 作者

由 Miles Li 维护（X：[@LeoZaiye](https://x.com/LeoZaiye)）。

## 许可证

[MIT](LICENSE)
