# meta-stats

[English](README.md) | 简体中文

一个自己部署的 Python 小脚本：每天从 Meta Graph API 拉取 **Facebook 主页 Reels** 和 **Instagram Reels** 的数据，再按 `utm_content` 关联自建 **Umami** 里的网站访问，每天生成一份 CSV 报告。

它由 cron 每天跑一次，每次的快照都存在 SQLite 里，也可以把当天的 CSV 和告警发到你的邮箱。不需要任何付费服务或看板。

## 能得到什么

- **每条视频每天一行**，写在 `reports/video_report_YYYY-MM-DD.csv`（另有一份 `latest.csv`）：播放、含重播的播放、比昨天新增的播放、观看人数、平均观看时长、3 秒留存、流失最多的时间点、跳过率、点赞/心情、评论加分享、收藏、关注、网站访客、访问次数和访问率。
- **没有数据就留空，不填 0**，`note` 列写明原因。每次运行都会把各列的含义写进 `reports/README.md`。
- **历史数据存在 SQLite**（见 `schema.sql`），可以自己查趋势。同一天重跑只更新，不产生重复行。
- **邮件告警**：令牌失效或 14 天内到期、缺权限、令牌续期失败、超过 26 小时没有成功运行、某个平台突然返回 0 条视频、Umami 连续两次失败，都会发邮件；还可以每天发一封带 CSV 附件的报告邮件。

## 工作方式

- Meta Graph API 固定用 **v27.0**。
  - Facebook：`/{page-id}/video_reels` 和 `video_insights`（发布以来的累计值）。
  - Instagram：`/{ig-user-id}/media` 和媒体 `insights`。Instagram 数据最多可能延迟 48 小时。
- Umami：`POST /api/reports/breakdown`，按 `utmContent` 分组。累计访客对「发布日到报告日」整段范围单独查一次，回访的人不会被重复计算。
- 请求带 `appsecret_proof` 签名。脚本会记录 Meta 的用量响应头，用量超过 80% 就停止采集。日志、数据库和邮件里的令牌和密钥都会被遮挡。
- 日期按美国太平洋时间（`America/Los_Angeles`）计算。

## 需要准备

- 一台 Linux 服务器，装有 Python 3.10+、`python3-venv`、`git`、`cron`
- 一个 Meta 应用，以及系统用户令牌（或主页令牌），权限包括 `pages_show_list`、`pages_read_engagement`、`read_insights`、`instagram_basic`、`instagram_manage_insights`
- 一个 Facebook 主页；如果要拉 Instagram 数据，还需要一个已绑定该主页的 Instagram 专业账号
- 可选：自建 Umami 及只读 API key（用于关联网站访客），以及用于发邮件的 SMTP 账号

Umami 和 SMTP 均为可选配置：全留空时仅采集 Meta 数据并生成本地 CSV 报告，告警只写日志。

## 快速开始

Debian / Ubuntu 上先自己拉取代码（任意仓库地址、任意目录），再用平时登录的普通用户在仓库目录里一条命令完成部署说明第二到四节的其余步骤（可重复运行，不碰任何密钥）：

```bash
git clone <你的仓库地址> /opt/meta-stats   # 需要对该目录有写权限
cd /opt/meta-stats
sudo bash deploy/install.sh
```

完整的分步说明见 [deploy/install.md](deploy/install.md)。手动安装的简要步骤：

```bash
sudo useradd --system --create-home --shell /bin/bash metastats
sudo mkdir -p /opt/meta-stats /var/lib/meta-stats/reports /var/log/meta-stats /etc/meta-stats
sudo chown -R metastats:metastats /opt/meta-stats /var/lib/meta-stats /var/log/meta-stats /etc/meta-stats

sudo -u metastats git clone https://github.com/lishuai9584/meta-stats.git /opt/meta-stats
sudo -u metastats python3 -m venv /opt/meta-stats/.venv
sudo -u metastats /opt/meta-stats/.venv/bin/pip install -r /opt/meta-stats/requirements.txt

sudo -u metastats cp /opt/meta-stats/config.env.example /etc/meta-stats/config.env
sudo chmod 600 /etc/meta-stats/config.env
sudo -u metastats nano /etc/meta-stats/config.env    # 填入你自己的值

sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --check-token
sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --once
sudo crontab -u metastats /opt/meta-stats/deploy/crontab.example
```

真实的凭据只放在服务器上的 `/etc/meta-stats/config.env`，不要提交进仓库。

## 配置

所有配置都在 `config.env` 里（参考 [config.env.example](config.env.example)）：

| 配置项 | 含义 |
| --- | --- |
| `META_APP_ID`、`META_APP_SECRET` | 你的 Meta 应用 |
| `META_TOKEN` | 系统用户令牌或主页令牌 |
| `META_TOKEN_REFRESHED_AT` | 令牌最近一次签发的 UTC 时间，例如 `2026-01-01T00:00:00Z`。会过期的令牌满 30 天自动续期，并更新这个值。 |
| `FB_PAGE_ID` | Facebook 主页 ID |
| `IG_USER_ID` | Instagram 账号 ID；留空时从主页自动读取 |
| `UMAMI_URL`、`UMAMI_API_KEY`、`UMAMI_WEBSITE_IDS` | **可选**：Umami 地址、API key、逗号分隔的网站 ID（三项全填才启用，全留空跳过） |
| `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM`、`MAIL_TO` | **可选**：邮件配置（STARTTLS，465 端口用 SSL）；留空时告警只写日志 |
| `REPORT_EMAIL` | `on` 每天发送 CSV 报告邮件（需配置 SMTP），`off` 只把 CSV 留在服务器上 |

要把视频和网站访问对上，在 `utm_map.csv` 里加行：`platform,video_id_or_permalink,utm_content`，并在随视频发布的链接里用同一个 `utm_content`。

## 用法

```bash
python -m meta_stats --once          # 拉取全部数据并生成当天报告
python -m meta_stats --report        # 只用 SQLite 里的数据重新生成 CSV，不调接口
python -m meta_stats --check-token   # 查看令牌状态和到期时间
```

其他参数：`--config`、`--db`、`--reports-dir`、`--utm-map`、`--log-file`、`--date YYYY-MM-DD`。默认路径在 `/etc/meta-stats`、`/var/lib/meta-stats` 和 `/var/log/meta-stats`。

## 可选：只读 MCP 服务

`meta_stats.mcp` 提供独立的只读远程 MCP 服务（自带单用户 OAuth 2.0 + DCR + PKCE），让 Claude 直接查询本地 `stats.db` 快照，不碰 Meta token 也不接 Umami。

```bash
python -m meta_stats.mcp hash-password   # 生成 scrypt 密码哈希填入 /etc/meta-stats-mcp/config.env
python -m meta_stats.mcp serve           # 监听 127.0.0.1:8787，经 nginx 或 Caddy 提供 HTTPS
python -m meta_stats.mcp revoke-all      # 一键作废所有已签发令牌
```

systemd 加固、反向代理与 Claude 添加自定义连接器的完整步骤见 [deploy/install.md](deploy/install.md)。注：refresh token 采用严格轮换（无宽限期），若刷新瞬间断网，重新登录一次即可。

## 开发

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
ruff check .
python -m pytest
```

测试使用录好的样例数据，不会发起网络请求。
