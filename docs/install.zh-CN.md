# 安装 meta-stats

[English](install.md) | 简体中文

本文用一个脚本在 Debian 或 Ubuntu 服务器上安装 meta-stats，并可选加装只读 MCP 服务。开始前需要先有 Meta 应用和令牌，见 [meta-setup.zh-CN.md](meta-setup.zh-CN.md)。

## 1. 需要准备

- Debian 或 Ubuntu，Python 3.10 及以上，有 `sudo`。
- 能出站访问 `graph.facebook.com` 的 HTTPS（用 Umami 的话，还要能访问你的 Umami 服务器）。
- Meta 应用、令牌和 Facebook 主页 ID：见 [meta-setup.zh-CN.md](meta-setup.zh-CN.md)。

缺少 `python3.X-venv`、`cron`、`ca-certificates` 时，脚本会自己装。

## 2. 安装

```bash
sudo git clone https://github.com/lishuai9584/meta-stats /opt/meta-stats
sudo bash /opt/meta-stats/deploy/install.sh
```

脚本所在的仓库目录就是安装目录，推荐 `/opt/meta-stats`。脚本会：

- 创建系统用户 `metastats`（不能登录、没有家目录），所有东西都以它运行；
- 建好下面的目录布局：

  | 路径 | 内容 | 属主 | 权限 |
  | --- | --- | --- | --- |
  | `/opt/meta-stats` | 代码和 `.venv` | `metastats:metastats` | 755 |
  | `/etc/meta-stats` | `config.env`（600）、`utm_map.csv` | `metastats:metastats` | 750 |
  | `/var/lib/meta-stats` | `stats.db`、`reports/` | `metastats:metastats` | 750 |
  | `/var/log/meta-stats` | 日志 | `metastats:metastats` | 750 |

- 把 meta-stats 安装（非 editable）到 `/opt/meta-stats/.venv`，提供 `meta-stats` 命令；
- `config.env.example` 和 `utm_map.csv.example` 只在 `/etc/meta-stats/` 下没有对应文件时才复制过去；
- 给 `metastats` 装每日定时任务（UTC 15:00，按服务器时区换算：太平洋时间 07:00，夏令时 08:00）；
- 最后如果 Meta 相关配置已经填好，就运行一次 `meta-stats --check-token`，没填就告诉你要填什么。

脚本不克隆、不拉取代码，不询问也不写入任何令牌、密钥或密码，可以重复运行。

说明：

- `META_STATS_USER=<已有用户>` 可以改用另一个已有用户运行（高级选项），`root` 会被拒绝。
- 仓库放在 `/home` 或 `/root` 下时脚本会警告：MCP 服务设置了 `ProtectHome=yes`，看不到这个目录。
- 其他 Linux 发行版请按同样的步骤手动操作：建用户、建目录、`python3 -m venv /opt/meta-stats/.venv`、`pip install /opt/meta-stats`、配置、定时任务。

## 3. 配置

```bash
sudoedit /etc/meta-stats/config.env
```

填写 `META_APP_ID`、`META_APP_SECRET`、`META_TOKEN`、`META_TOKEN_REFRESHED_AT` 和 `FB_PAGE_ID`（每一项的来源见 [meta-setup.zh-CN.md](meta-setup.zh-CN.md)）。`IG_USER_ID` 可以留空，会自动从主页读取。其余都是可选项，见 [README](../README.zh-CN.md#配置) 里的配置表。

要把视频和网站访问对上（可选，需要 Umami），编辑 `/etc/meta-stats/utm_map.csv`：每个视频一行，`platform,video_id_or_permalink,utm_content`。想把文件放在别处，在 `config.env` 里设置 `UTM_MAP_PATH`。

## 4. 首次运行

```bash
sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --check-token   # 令牌状态和到期时间
sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --once          # 马上完整采集一次
ls /var/lib/meta-stats/reports/
sudo tail -n 50 /var/log/meta-stats/run.log
```

配置填好后再运行一次安装脚本，也会自动执行 `--check-token`。之后由定时任务每天采集：`sudo crontab -l -u metastats`。

## 5. 可选：只读 MCP 服务

MCP 服务让 Claude（作为自定义连接器）读取 `stats.db`。它用独立用户 `mcpstats` 运行，只读数据库，读不到 `/etc/meta-stats/config.env`，所以拿不到你的 Meta 令牌。

```bash
sudo bash /opt/meta-stats/deploy/install.sh --with-mcp
```

这一步会加上：系统用户 `mcpstats`（除自己的组外只加入 `metastats` 组）、root 所有的 `/opt/meta-stats/.venv-mcp`、`/etc/meta-stats-mcp/config.env`（600，不存在才复制）、`/var/lib/meta-stats-mcp`、`/var/log/meta-stats-mcp`，以及已启用的 systemd 服务 `meta-stats-mcp`。配置填好之前服务不会启动：

```bash
sudo /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp hash-password                  # 输出 MCP_PASSWORD_HASH
/opt/meta-stats/.venv-mcp/bin/python -c 'import pyotp; print(pyotp.random_base32())'   # 可选的 MCP_TOTP_SECRET
sudoedit /etc/meta-stats-mcp/config.env     # MCP_DOMAIN（只写主机名）、MCP_PASSWORD_HASH、MCP_TOTP_SECRET
sudo systemctl start meta-stats-mcp
sudo ss -ltnp | grep 8787                   # 应只监听 127.0.0.1:8787
```

用 HTTPS 反向代理对外（先确认 80/443 端口被谁占用：`sudo ss -ltnp | grep -E ':80|:443'`）：

- nginx + certbot：参考 `deploy/nginx-mcp.conf.example`，然后 `sudo certbot --nginx -d <YOUR_MCP_HOST>`。
- Caddy：参考 `deploy/Caddyfile.example`，Caddy 会自己签发和续期证书。
- Caddy 跑在 Docker 容器里：见下面的 [Caddy 跑在 Docker 容器里时](#caddy-跑在-docker-容器里时)。

从外部检查：

```bash
curl -si https://<YOUR_MCP_HOST>/mcp | head -8      # 401，带 resource_metadata 头
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-protected-resource/mcp
curl -s https://<YOUR_MCP_HOST>/.well-known/oauth-authorization-server
```

在 Claude 里添加：**Customize → Connectors → Add custom connector**，URL 填 `https://<YOUR_MCP_HOST>/mcp`，Authentication 选 **Sign in now**，OAuth client 选 **Register automatically**，然后点 **Connect**，用密码（和 TOTP 验证码）登录。只在自己刚点了 **Connect** 之后才在登录页输密码，别人发来的链接不要填。

### DNS 在 Cloudflare 时

**必须**：把 MCP 域名设成「仅 DNS」（灰色云）。在 Cloudflare 后台：选你的域名 → **DNS** → **Records** → 找到 MCP 域名那一条 A 记录 → **Edit** → 把 **Proxy status** 从橙色云点成灰色云（显示 **DNS only**）→ **Save**。

这样 Caddy 能自己签发 HTTPS 证书，也能看到访客的真实地址（登录失败锁定靠它）。DNS 不在 Cloudflare 的话跳过这一步。

如果你非要开代理（橙色云）：SSL/TLS 要选 **Full (strict)**；而且所有访客都会显示成 Cloudflare 的地址，登录失败锁定会把所有人当成同一个人。不推荐。

### Caddy 跑在 Docker 容器里时

**必须**：只有这一条（把 `mcp.example.com` 换成你的 MCP 域名）：

```bash
sudo bash /opt/meta-stats/deploy/mcp-docker-caddy.sh mcp.example.com
```

运行前要做好两件事：上面 `MCP_PASSWORD_HASH` 已填进 `/etc/meta-stats-mcp/config.env`；域名的 A 记录已指向这台服务器（Cloudflare 的话是灰色云）。

它会自动：找到 Caddy 容器和它的 Docker 网络；让 MCP 服务监听这个网络的网关地址（Caddy 在容器里访问不到宿主机的 127.0.0.1；网关地址只在这台服务器上，端口不会暴露到公网），并把 `MCP_DOMAIN`、`MCP_HOST`、`MCP_TRUSTED_PROXIES` 写进配置；ufw 开着就只放行这个网段；生成 Caddy 站点文件（只放行 MCP 的路径，其余返回 404）；先校验再重新加载 Caddy，校验不过就撤回，你的其他站点不受影响；最后从外部检查 `https://<域名>/mcp` 是否返回 401。结尾会告诉你还有没有必须做的事（语言同上，`META_STATS_LANG=zh` 时为中文）。

这个脚本要求 Caddy 容器把站点目录挂载在 `/srv/sites`，并且 Caddyfile 读入 `/srv/sites/*.caddy`。不是这样的话，它什么也不改，会生成站点配置并告诉你贴到哪里、再运行哪条命令。

**可选**：对 Caddy 所在的栈执行过 `docker compose down` 之后，网关可能变化，再运行一次同一条命令即可。

### 让所有客户端退出登录

立即让所有客户端退出登录：

```bash
sudo -u mcpstats /opt/meta-stats/.venv-mcp/bin/meta-stats-mcp revoke-all
```

刷新令牌严格轮换，没有宽限期：刷新时断网的话，重新登录一次即可。对公网开放前请先看 [SECURITY.md](../SECURITY.md)。

## 6. 更新（以后每次都只跑这一条）

```bash
sudo bash /opt/meta-stats/deploy/update.sh
```

**必须**：只有上面这一条。它会依次：

1. 拉取最新代码（服务器上有人改过仓库里的文件时，会停下并告诉你怎么处理，不会覆盖）；
2. 重新安装。已经装过 MCP 服务的会自动带上 `--with-mcp`，不用自己加；配置、数据和定时任务都保留；
3. 健康检查：命令能否启动、Meta 令牌是否有效、定时任务在不在、数据库最近写入时间；装了 MCP 的再查服务是否在运行、本机接口是否返回 401（要求登录，正常）；
4. 最后列出「正常」「必须做」「可选」三栏。「必须做」写着“无”，就到此结束。默认输出英文；想看中文，在 `/etc/meta-stats/config.env` 里加一行 `META_STATS_LANG=zh`（只需加一次）。

**可选**（每一项都可以跳过）：

| 命令 | 做什么 | 什么时候可以跳过 |
| --- | --- | --- |
| `sudo -u metastats /opt/meta-stats/.venv/bin/meta-stats --once` | 现在就采集一次，马上刷新数据库和 CSV | 不急着看今天的数字就跳过：定时任务每天 UTC 15:00（太平洋时间 7:00）自动采集 |
| `sudo bash /opt/meta-stats/deploy/update.sh --with-mcp` | 第一次加装 MCP 服务 | 已经装过 MCP，或者不用 MCP |

如果提示 `deploy/update.sh: No such file or directory`，说明服务器上的代码比这个脚本还旧。只需这一次，改用：

```bash
sudo -u metastats git -C /opt/meta-stats pull && sudo bash /opt/meta-stats/deploy/update.sh
```

安装脚本的详细输出在 `/var/log/meta-stats/update-install.log`，出错时脚本会把最后 40 行直接显示出来。

## 7. 卸载

```bash
sudo systemctl disable --now meta-stats-mcp 2>/dev/null; sudo rm -f /etc/systemd/system/meta-stats-mcp.service; sudo systemctl daemon-reload
sudo crontab -r -u metastats
sudo userdel mcpstats 2>/dev/null; sudo userdel metastats
sudo rm -rf /opt/meta-stats
```

数据和配置默认保留。确定不要了再手动删除：

```bash
sudo rm -rf /etc/meta-stats /var/lib/meta-stats /var/log/meta-stats
sudo rm -rf /etc/meta-stats-mcp /var/lib/meta-stats-mcp /var/log/meta-stats-mcp
```

## 8. 备份

用 SQLite 的 `.backup` 命令，采集正在运行时也能得到一致的副本：

```bash
sudo apt-get install -y sqlite3
sudo -u metastats sqlite3 /var/lib/meta-stats/stats.db ".backup '/var/lib/meta-stats/stats-$(date +%F).db'"
```

`/etc/meta-stats/config.env` 里有你的令牌，也请另存一份到安全的地方。

## 常见问题

- **定时任务时间不对。** Debian/Ubuntu 的 cron 不支持 `CRON_TZ`，按服务器时区执行。脚本安装时会把 UTC 15:00 换算成服务器时间；改了服务器时区后请重新运行一次脚本。
- **venv 里没有 `pip`。** 建 venv 时缺少 `python3.X-venv`。重新运行脚本即可：它会装上这个包并重建 venv。
- **读 `/etc/meta-stats/config.env` 时 `Permission denied`。** 命令要以 `metastats` 运行（`sudo -u metastats ...`），编辑用 `sudoedit`。
