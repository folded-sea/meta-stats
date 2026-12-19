# meta-stats 部署说明

本指南用于在全新 Linux VPS 上从零部署 `meta-stats`。所有真实凭据（Meta 令牌、Umami API key、SMTP 密码、邮箱地址）均由运维人员直接在 VPS 的 `/etc/meta-stats/config.env` 中填写，不进入代码仓库。

---

## 一、前置准备（Meta 与 Umami 凭据）

### 1. Meta 应用与令牌（方案 A：系统用户，推荐）

1. 打开 [developers.facebook.com](https://developers.facebook.com/)，新建一个 **企业（Business）** 类型应用，归属企业资产组合「Miles Li」，保持**开发模式**即可。
2. 在应用后台 **设置 → 高级** 中开启 **要求应用密钥（Require App Secret）**（脚本会自动附带 `appsecret_proof`）。
3. 在 Meta Business Suite **企业设置 → 用户 → 系统用户** 中新建一个**普通系统用户**（例如 `stats-reader`）。
4. 给该系统用户分配资产：
   - Facebook 主页 **Folded Sea**：仅分配「查看数据分析」类只读权限。
   - Instagram 账号 **hey.milesli**：仅分配只读权限。
   - 应用：分配第 1 步创建的应用。
5. 生成系统用户令牌：
   - 有效期选择 **60 天**（脚本每 30 天自动续期并写回 `config.env`）。
   - 勾选 5 个权限：`pages_show_list`、`pages_read_engagement`、`read_insights`、`instagram_basic`、`instagram_manage_insights`。
   - 注：如后续读数报权限错误，按官方文档补充 `pages_manage_engagement` 或 `ads_read` / `ads_management`。

> **备选方案 B（如企业设置里给系统用户选不到应用）：**
> 1. 在 Graph API Explorer 选择上述应用，用主页管理员个人账号授权上述 5 个权限，获取短期用户令牌。
> 2. 调 `GET https://graph.facebook.com/v27.0/oauth/access_token?grant_type=fb_exchange_token&client_id=<APP_ID>&client_secret=<APP_SECRET>&fb_exchange_token=<SHORT_TOKEN>` 换取 60 天长期用户令牌。
> 3. 调 `GET https://graph.facebook.com/v27.0/me/accounts?access_token=<LONG_TOKEN>` 获取 Folded Sea 的主页令牌填入 `META_TOKEN`。

### 2. 可选：网站访客（Umami 只读 API key）

如果不配置 `UMAMI_URL`、`UMAMI_API_KEY`、`UMAMI_WEBSITE_IDS`（三项全留空），脚本会自动跳过 Umami 采集，CSV 中的 `site_visitors`、`site_visits`、`visit_rate` 留空。若只填其中一部分，启动时会报配置错误。

如需关联网站访客数：

1. 在 Umami 后台新建一个**只读账号**（不要使用管理员账号），在「设置 → API keys」中生成 API key。
2. 开工前可用 `curl` 核对当前 Umami 版本的 breakdown 接口是否可用：

```bash
curl -sS -X POST "https://<YOUR_UMAMI_HOST>/api/reports/breakdown" \
  -H "Authorization: Bearer <YOUR_UMAMI_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "websiteId": "<YOUR_WEBSITE_ID>",
    "type": "breakdown",
    "filters": {},
    "parameters": {
      "startDate": "2026-12-17T08:00:00.000Z",
      "endDate": "2026-12-18T07:59:59.999Z",
      "fields": ["utmContent"]
    }
  }'
```

---

## 二、VPS 环境部署

要求：Python 3.10+、`python3-venv`、`git`、`cron`，出站 HTTPS 可访问 `graph.facebook.com` 与 Umami 站点。

### 一键安装（Debian / Ubuntu，推荐）

用服务器上平时登录的普通用户执行（不要先切到 root）。先自己拉取代码（任意仓库地址、任意目录，下面以 `/opt/meta-stats` 为例），再在仓库目录里运行安装脚本：

```bash
# 1. 拉取代码（换成你自己的仓库地址）
sudo mkdir -p /opt/meta-stats && sudo chown "$USER" /opt/meta-stats
git clone https://github.com/<你的账号>/meta-stats.git /opt/meta-stats

# 2. 在仓库目录里一键安装
cd /opt/meta-stats
sudo bash deploy/install.sh
```

脚本不克隆、不拉取代码，以它所在的仓库目录作为安装目录，完成本节第 2（建 venv 和装依赖）–3 步和第四节：检查 Python ≥ 3.10，按需安装 `python3.X-venv`、`cron`，创建数据、日志和配置目录，建 `.venv` 并安装依赖，配置文件不存在时从 `config.env.example` 复制并设为 600（已存在不覆盖），安装每日定时任务。

- **不创建 `metastats` 用户**：目录、venv、配置和定时任务都归运行 `sudo` 的那个登录用户（下文命令里的 `sudo -u metastats` 换成直接用这个用户运行即可）。用 root 直接运行会打印提醒，但不阻止。
- **可重复运行**：半装状态（比如 venv 建了一半没有 pip）可以直接再跑一次，脚本会补齐缺的部分。之后更新代码自己 `git pull`，再跑一次脚本即可。
- **不碰任何密钥**：跑完后编辑 `/etc/meta-stats/config.env`，再按脚本最后打印的命令运行 `--check-token` 和 `--once`。
- 第六节（MCP 服务）还没有自动化，仍按手动步骤做；其中 systemd 服务文件默认代码在 `/opt/meta-stats`。

以下第 1–4 步是手动安装方式。

### 1. 创建非 root 用户与目录

```bash
sudo useradd --system --create-home --shell /bin/bash metastats

sudo mkdir -p /opt/meta-stats \
              /var/lib/meta-stats/reports \
              /var/log/meta-stats \
              /etc/meta-stats

sudo chown -R metastats:metastats /opt/meta-stats /var/lib/meta-stats /var/log/meta-stats /etc/meta-stats
sudo chmod 750 /etc/meta-stats
```

### 2. 为 `metastats` 配置只读 Deploy Key 并拉取代码

私有仓库需要为 `metastats` 用户配置只读 SSH Deploy Key：

```bash
# 为 metastats 生成专用 SSH 密钥（无密码）
sudo -u metastats ssh-keygen -t ed25519 -f /home/metastats/.ssh/meta_stats_deploy -N "" -C "metastats-deploy"
sudo cat /home/metastats/.ssh/meta_stats_deploy.pub
```

将输出的公钥添加到 GitHub 仓库 **Settings → Deploy keys → Add deploy key**（**不要**勾选 Allow write access，保持只读）。

在 VPS 上配置 SSH 使用该密钥并克隆仓库：

```bash
sudo -u metastats bash -c 'cat <<EOF > /home/metastats/.ssh/config
Host github.com
  HostName github.com
  User git
  IdentityFile /home/metastats/.ssh/meta_stats_deploy
  IdentitiesOnly yes
EOF'
sudo chmod 600 /home/metastats/.ssh/config

sudo -u metastats git clone git@github.com:lishuai9584/meta-stats.git /opt/meta-stats
cd /opt/meta-stats
sudo -u metastats python3 -m venv /opt/meta-stats/.venv
sudo -u metastats /opt/meta-stats/.venv/bin/pip install --upgrade pip
sudo -u metastats /opt/meta-stats/.venv/bin/pip install -r /opt/meta-stats/requirements.txt
```

### 3. 创建并保护配置文件

```bash
sudo -u metastats cp /opt/meta-stats/config.env.example /etc/meta-stats/config.env
sudo chmod 600 /etc/meta-stats/config.env
sudo -u metastats nano /etc/meta-stats/config.env
```

按以下说明填写真实值：

- `META_APP_ID` / `META_APP_SECRET`：Meta 应用编号与密钥。
- `META_TOKEN`：系统用户令牌（或方案 B 的主页令牌）。
- `META_TOKEN_REFRESHED_AT`：首次填入当前 UTC 时间（例如 `2026-12-17T00:00:00Z`），脚本会在满 30 天时自动续期并更新该字段。
- `FB_PAGE_ID`：Folded Sea 的 Facebook Page ID。
- `IG_USER_ID`：可留空，脚本会自动通过 `GET /{FB_PAGE_ID}?fields=instagram_business_account` 读取。
- `UMAMI_URL` / `UMAMI_API_KEY` / `UMAMI_WEBSITE_IDS`：**可选**，三项全填时启用 Umami 网站访客统计，全留空则跳过。
- `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `MAIL_FROM` / `MAIL_TO` / `REPORT_EMAIL`：**可选**，不配时告警仅写日志、日报不发邮件（CSV 照常生成）；配置后 `REPORT_EMAIL=on` 每天发送带 CSV 附件的报告邮件。

确认权限：

```bash
ls -la /etc/meta-stats/config.env
# 应显示：-rw------- 1 metastats metastats ... /etc/meta-stats/config.env
```

### 4. 填写 UTM 映射（可选）

编辑 `/opt/meta-stats/utm_map.csv`，每行填 `platform,video_id_or_permalink,utm_content`（支持直接填 `video_id` 或完整 `permalink`）。

---

## 三、首次验证

```bash
# 1. 检查令牌状态与到期时间
sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --check-token

# 2. 手动执行一次完整采集并生成报告
sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --once

# 3. 仅根据本地 SQLite 重新生成 CSV 报告（不调外部接口）
sudo -u metastats /opt/meta-stats/.venv/bin/python -m meta_stats --report
```

查看输出与日志：

```bash
ls -la /var/lib/meta-stats/reports/
tail -n 50 /var/log/meta-stats/run.log
```

---

## 四、安装定时任务（cron）

```bash
sudo crontab -u metastats /opt/meta-stats/deploy/crontab.example
sudo crontab -l -u metastats
```

默认每天太平洋时间早上 7:00 执行一次。Debian / Ubuntu 自带的 cron 不支持 `CRON_TZ`（会按服务器时区执行），这时改为 `0 15 * * *`（UTC 15:00，即太平洋时间 7:00，夏令时 8:00）。一键安装脚本会自动按服务器时区换算。

定时任务必须先 `cd` 到仓库目录再运行，否则 cron 在家目录下找不到 `meta_stats` 模块。

---

## 五、本地开发与测试

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
ruff check .
python -m pytest
```

---

## 六、部署只读 MCP 服务（供 Claude 自定义连接器使用）

MCP 服务以独立系统用户 `mcpstats` 运行，仅只读访问 `/var/lib/meta-stats/stats.db`，无法读取 `/etc/meta-stats/config.env`（拿不到 Meta token）。

### 1. 创建 `mcpstats` 用户与目录权限

```bash
sudo useradd --system --create-home --shell /bin/bash mcpstats
sudo usermod -aG metastats mcpstats   # 用一键安装时，把 metastats 换成你登录用户的组名（id -gn 可查）

# 允许 mcpstats 只读访问 stats.db，同时禁止访问 /etc/meta-stats/config.env
sudo chmod 750 /var/lib/meta-stats
sudo chmod 640 /var/lib/meta-stats/stats.db
sudo chmod 700 /etc/meta-stats

# 创建 MCP 专用目录（存放 auth.db、配置与日志）
sudo mkdir -p /var/lib/meta-stats-mcp /var/log/meta-stats-mcp /etc/meta-stats-mcp
sudo chown -R mcpstats:mcpstats /var/lib/meta-stats-mcp /var/log/meta-stats-mcp /etc/meta-stats-mcp
sudo chmod 700 /var/lib/meta-stats-mcp /etc/meta-stats-mcp
```

确认权限隔离：

```bash
sudo -u mcpstats cat /etc/meta-stats/config.env
# 应报：Permission denied
```

### 2. 创建 MCP 独立虚拟环境

`/opt/meta-stats` 属主为 `metastats`（权限 755），因此由 root 创建只读供 `mcpstats` 使用的虚拟环境：

```bash
sudo python3 -m venv /opt/meta-stats/.venv-mcp
sudo /opt/meta-stats/.venv-mcp/bin/pip install --upgrade pip
sudo /opt/meta-stats/.venv-mcp/bin/pip install -r /opt/meta-stats/requirements-mcp.txt
```

### 3. 配置 `/etc/meta-stats-mcp/config.env`

```bash
# 生成 scrypt 密码哈希（不会明文保存密码）
cd /opt/meta-stats && /opt/meta-stats/.venv-mcp/bin/python -m meta_stats.mcp hash-password

# 可选：生成 TOTP 密钥（推荐开启，扫码加入验证器 App）
/opt/meta-stats/.venv-mcp/bin/python -c "import pyotp; print(pyotp.random_base32())"

sudo -u mcpstats cp /opt/meta-stats/config.mcp.env.example /etc/meta-stats-mcp/config.env
sudo chmod 600 /etc/meta-stats-mcp/config.env
sudo -u mcpstats nano /etc/meta-stats-mcp/config.env
```

填入 `MCP_DOMAIN`（仅子域名，不含 `https://`）、`MCP_PASSWORD_HASH`，以及可选的 `MCP_TOTP_SECRET`。

### 4. 安装并启动 systemd 服务

```bash
sudo cp /opt/meta-stats/deploy/meta-stats-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now meta-stats-mcp
sudo systemctl status meta-stats-mcp
ss -ltnp | grep 8787
# 应仅监听 127.0.0.1:8787
```

### 5. 配置 HTTPS 反向代理（二选一）

先确认 80/443 当前被谁占用：`sudo ss -ltnp | grep -E ':80|:443'`，不要让两个代理抢端口。

- **已有 nginx + certbot**：参考 `deploy/nginx-mcp.conf.example` 新建站点配置，替换 `<YOUR_MCP_SUBDOMAIN>`，重载 nginx 后执行 `sudo certbot --nginx -d <YOUR_MCP_SUBDOMAIN>`。
- **没有现成代理（Caddy）**：参考 `deploy/Caddyfile.example`，自动签发与续期证书。

### 6. 上线前验证与 Claude 连接

```bash
# 1. 验证 401 与 WWW-Authenticate resource_metadata 头
curl -si https://<YOUR_MCP_SUBDOMAIN>/mcp

# 2. 验证 OAuth 元数据端点
curl -s https://<YOUR_MCP_SUBDOMAIN>/.well-known/oauth-protected-resource/mcp
curl -s https://<YOUR_MCP_SUBDOMAIN>/.well-known/oauth-authorization-server
```

在 Claude 中添加连接器：
1. 打开 **Customize → Connectors → Add custom connector**。
2. URL 填 `https://<YOUR_MCP_SUBDOMAIN>/mcp`，Authentication 选 **Sign in now**，OAuth client 选 **Register automatically**（ID 和 secret 留空）。
3. 点击 **Connect**，在登录页输入密码（及 6 位 TOTP 码）。

> **安全提醒**：只在自己刚在 Claude 点了 **Connect** 时才在登录页输密码；别人发来的登录链接不要填。

### 7. 撤销所有令牌

如需断开连接，在 Claude 中移除连接器，并在 VPS 上立即作废所有已签发令牌：

```bash
cd /opt/meta-stats && sudo -u mcpstats /opt/meta-stats/.venv-mcp/bin/python -m meta_stats.mcp revoke-all
```

