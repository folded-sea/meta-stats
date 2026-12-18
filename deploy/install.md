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

### 2. Umami 只读 API key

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
- `UMAMI_URL`：Umami 站点地址（例如 `https://s.foldedsea.com`）。
- `UMAMI_API_KEY`：只读账号 API key。
- `UMAMI_WEBSITE_IDS`：逗号分隔的 website ID 列表。
- `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `MAIL_FROM` / `MAIL_TO`：告警与每日报告邮件配置。
- `REPORT_EMAIL`：`on`（每天发送带 CSV 附件的报告邮件）或 `off`（仅保留 VPS 上的 CSV）。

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

默认每天太平洋时间早上 7:00 执行一次。如果系统的 cron 不支持 `CRON_TZ`，可改为 `0 15 * * *`（UTC 15:00）。

---

## 五、本地开发与测试

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```
