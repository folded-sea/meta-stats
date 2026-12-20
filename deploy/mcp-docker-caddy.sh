#!/usr/bin/env bash
# Put the meta-stats MCP server behind Caddy running in a Docker container. One command:
#
#   sudo bash /opt/meta-stats/deploy/mcp-docker-caddy.sh mcp.example.com
#
# Replace mcp.example.com with your MCP host (its DNS A record points at this server).
# Needs: install.sh --with-mcp already run and MCP_PASSWORD_HASH filled in
# /etc/meta-stats-mcp/config.env (docs/install.md, section 5).
#
# Output language: English, or Chinese when META_STATS_LANG=zh is set in
# /etc/meta-stats/config.env (or in the environment), or the locale is zh_*.

set -euo pipefail

main() {
  ui_lang_init
  local DOMAIN="${1:-}"
  local APP_DIR MCP_CONF TEMPLATE
  APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  MCP_CONF="/etc/meta-stats-mcp/config.env"
  TEMPLATE="${APP_DIR}/deploy/meta-stats-mcp.caddy.example"
  local CADDYFILE="/etc/caddy/Caddyfile"   # path inside the official caddy image
  local PORT=8787

  case "${DOMAIN}" in
    -h|--help|"") usage; [[ -n "${DOMAIN}" ]]; return $? ;;
  esac
  [[ "${DOMAIN}" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ && "${DOMAIN}" == *.* ]] \
    || die "$(t "域名格式不对：${DOMAIN}。只写主机名，例如 mcp.example.com（不要带 https://）" "Not a valid host name: ${DOMAIN}. Give the host only, e.g. mcp.example.com (no https://)")"
  [[ "${EUID}" -eq 0 ]] || die "$(t '请加 sudo 运行：' 'Run it with sudo: ')sudo bash ${APP_DIR}/deploy/mcp-docker-caddy.sh ${DOMAIN}"
  command -v docker >/dev/null 2>&1 || die "$(t '没有 docker 命令。这个脚本只用于 Caddy 跑在 Docker 容器里的情况。' 'docker is not installed. This script is only for Caddy running in a Docker container.')"
  [[ -f "${MCP_CONF}" ]] || die "$(t "没找到 ${MCP_CONF}。先运行：" "${MCP_CONF} not found. First run: ")sudo bash ${APP_DIR}/deploy/install.sh --with-mcp"
  cfg_filled "${MCP_CONF}" MCP_PASSWORD_HASH \
    || die "$(t "${MCP_CONF} 里还没有 MCP_PASSWORD_HASH。先按 ${DOC_INSTALL} 第 5 节生成并填好，再运行本命令。" "${MCP_CONF} has no MCP_PASSWORD_HASH yet. Create and fill it in as in section 5 of ${DOC_INSTALL}, then run this command again.")"

  # ---------------------------------------------------------- 1. Caddy container + network
  step "1/5 $(t '找 Caddy 容器和它的 Docker 网络' 'Find the Caddy container and its Docker network')"
  local CADDY="${CADDY_CONTAINER:-}"
  if [[ -z "${CADDY}" ]]; then
    local found
    found="$(docker ps --format '{{.Names}} {{.Image}}' | awk 'tolower($0) ~ /caddy/ {print $1}')"
    case "$(grep -c . <<<"${found}" || true)" in
      1) CADDY="${found}" ;;
      0) die "$(t "没找到正在运行的 Caddy 容器（sudo docker ps 里名字或镜像带 caddy 的）。Caddy 不在容器里的话，按 ${DOC_INSTALL} 第 5 节的 Caddy 或 nginx 做法。" "No running Caddy container found (one whose name or image contains caddy in sudo docker ps). If Caddy is not in a container, follow the Caddy or nginx steps in section 5 of ${DOC_INSTALL}.")" ;;
      *) die "$(t '找到多个 Caddy 容器：' 'Several Caddy containers found: ')$(tr '\n' ' ' <<<"${found}")$(t '。指定一个再运行：' '. Pick one and run again: ')sudo CADDY_CONTAINER=<name> bash $0 ${DOMAIN}" ;;
    esac
  fi
  docker inspect "${CADDY}" >/dev/null 2>&1 || die "$(t "容器 ${CADDY} 不存在。" "Container ${CADDY} does not exist.")"
  local NET GW SUBNET
  NET="$(docker inspect "${CADDY}" -f '{{range $n, $v := .NetworkSettings.Networks}}{{$n}}{{"\n"}}{{end}}' | head -n 1)"
  [[ -n "${NET}" && "${NET}" != "host" ]] || die "$(t "容器 ${CADDY} 用的是 host 网络或没有网络，这时不需要本脚本：按第 5 节普通 Caddy 的做法（反代 127.0.0.1:${PORT}）。" "Container ${CADDY} uses the host network or none, so this script is not needed: follow the plain Caddy steps in section 5 (proxy to 127.0.0.1:${PORT}).")"
  # Take the IPv4 entry: a network with IPv6 on can list the IPv6 one first.
  local V4
  V4="$(docker network inspect "${NET}" -f '{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}}{{"\n"}}{{end}}' \
    | awk '$1 ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+\/[0-9]+$/ {print; exit}')"
  SUBNET="${V4%% *}"
  GW="${V4#* }"
  [[ -n "${V4}" && "${GW}" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "$(t "读不到网络 ${NET} 的 IPv4 网关或网段。" "Could not read the IPv4 gateway or subnet of network ${NET}.")"
  info "$(t 'Caddy 容器：' 'Caddy container: ')${CADDY}   $(t '网络：' 'network: ')${NET}   $(t '网关：' 'gateway: ')${GW}   $(t '网段：' 'subnet: ')${SUBNET}"

  # The site file goes to the host folder mounted at /srv/sites, which the Caddyfile imports.
  local SITES
  SITES="$(docker inspect "${CADDY}" -f '{{range .Mounts}}{{if eq .Destination "/srv/sites"}}{{.Source}}{{end}}{{end}}')"
  if [[ -z "${SITES}" ]] || ! docker exec "${CADDY}" grep -q '/srv/sites/' "${CADDYFILE}" 2>/dev/null; then
    local OUT="/etc/meta-stats-mcp/caddy-site.caddy"
    render > "${OUT}"
    die "$(t "你的 Caddy 没有挂载 /srv/sites，或它的 Caddyfile 没有读入 /srv/sites/*.caddy，所以脚本不去改你的 Caddyfile，什么也没动。
       站点配置已生成在 ${OUT}，把它的内容贴到你的 Caddyfile 末尾，然后运行：
         sudo docker exec ${CADDY} caddy reload --config ${CADDYFILE} --adapter caddyfile
       再把 MCP_HOST=${GW}、MCP_TRUSTED_PROXIES=${SUBNET} 写进 ${MCP_CONF}，sudo systemctl restart meta-stats-mcp" \
"Your Caddy does not mount /srv/sites, or its Caddyfile does not import /srv/sites/*.caddy, so the script leaves your Caddyfile alone and changed nothing.
       The site config is in ${OUT}. Append it to your Caddyfile, then run:
         sudo docker exec ${CADDY} caddy reload --config ${CADDYFILE} --adapter caddyfile
       Then set MCP_HOST=${GW} and MCP_TRUSTED_PROXIES=${SUBNET} in ${MCP_CONF} and run: sudo systemctl restart meta-stats-mcp")"
  fi

  # ---------------------------------------------------------- 2. MCP listens on the gateway
  step "2/5 $(t 'MCP 服务改为监听网关 ' 'Make the MCP server listen on the gateway ')${GW}:${PORT}"
  local OLD_GW OLD_SUBNET
  OLD_GW="$(cfg_value "${MCP_CONF}" MCP_HOST)"
  OLD_SUBNET="$(cfg_value "${MCP_CONF}" MCP_TRUSTED_PROXIES)"
  cp -p "${MCP_CONF}" "${MCP_CONF}.bak"
  set_kv "${MCP_CONF}" MCP_DOMAIN "${DOMAIN}"
  set_kv "${MCP_CONF}" MCP_HOST "${GW}"
  set_kv "${MCP_CONF}" MCP_TRUSTED_PROXIES "${SUBNET}"
  info "$(t "已写入 ${MCP_CONF}（原文件备份为 ${MCP_CONF}.bak）" "Wrote ${MCP_CONF} (backup in ${MCP_CONF}.bak)")"
  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl restart meta-stats-mcp
    local ok=0 _
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      if grep -qF "${GW}:${PORT}" <<<"$(ss -ltn)"; then ok=1; break; fi
      sleep 1
    done
    [[ ${ok} -eq 1 ]] || die "$(t "MCP 服务没有在 ${GW}:${PORT} 上监听。看原因：" "The MCP server is not listening on ${GW}:${PORT}. See why: ")sudo journalctl -u meta-stats-mcp -n 50 --no-pager"
    info "$(t 'meta-stats-mcp 已重启，正在监听 ' 'meta-stats-mcp restarted, listening on ')${GW}:${PORT}"
  else
    info "$(t '这台机器没有 systemd，跳过重启。' 'No systemd on this machine, restart skipped.')"
  fi

  # ---------------------------------------------------------- 3. firewall
  step "3/5 $(t '防火墙' 'Firewall')"
  # The gateway changed (e.g. after docker compose down): drop the rule for the old one.
  if command -v ufw >/dev/null 2>&1 && [[ -n "${OLD_GW}" && -n "${OLD_SUBNET}" ]] \
    && [[ "${OLD_GW}" != "${GW}" || "${OLD_SUBNET}" != "${SUBNET}" ]] \
    && [[ "${OLD_GW}" != "127.0.0.1" && "${OLD_SUBNET}" != "127.0.0.1" ]]; then
    if ufw delete allow from "${OLD_SUBNET}" to "${OLD_GW}" port "${PORT}" proto tcp >/dev/null 2>&1; then
      info "$(t "已删除旧网关的 ufw 规则（${OLD_SUBNET} -> ${OLD_GW}:${PORT}），如果有的话" "Removed the ufw rule for the old gateway (${OLD_SUBNET} -> ${OLD_GW}:${PORT}), if there was one")"
    fi
  fi
  if command -v ufw >/dev/null 2>&1 && grep -q 'Status: active' <<<"$(ufw status 2>/dev/null || true)"; then
    ufw allow from "${SUBNET}" to "${GW}" port "${PORT}" proto tcp >/dev/null
    info "$(t "ufw 开着：只放行 ${SUBNET} 访问 ${GW}:${PORT}" "ufw is active: only ${SUBNET} may reach ${GW}:${PORT}")"
  else
    info "$(t 'ufw 没开，跳过。' 'ufw is not active, skipped.')"
  fi

  # ---------------------------------------------------------- 4. Caddy site
  step "4/5 $(t '生成 Caddy 站点并重新加载 Caddy' 'Write the Caddy site and reload Caddy')"
  local SITE="${SITES}/meta-stats-mcp.caddy" OLD_SITE=""
  [[ -f "${SITE}" ]] && OLD_SITE="$(cat "${SITE}")"
  render > "${SITE}"
  chmod 644 "${SITE}"
  local VLOG
  VLOG="$(mktemp)"
  if ! docker exec "${CADDY}" caddy validate --config "${CADDYFILE}" --adapter caddyfile >"${VLOG}" 2>&1; then
    if [[ -n "${OLD_SITE}" ]]; then printf '%s\n' "${OLD_SITE}" > "${SITE}"; else rm -f "${SITE}"; fi
    tail -n 15 "${VLOG}" | sed 's/^/    | /'
    rm -f "${VLOG}"
    die "$(t 'Caddy 配置校验没通过（上面是报错），已撤回刚生成的站点文件，线上 Caddy 没有改动。' 'Caddy rejected the config (error above). The new site file was rolled back; the running Caddy is unchanged.')"
  fi
  rm -f "${VLOG}"
  docker exec "${CADDY}" caddy reload --config "${CADDYFILE}" --adapter caddyfile >/dev/null 2>&1 \
    || die "$(t 'Caddy 重新加载失败。看原因：' 'Caddy reload failed. See why: ')sudo docker logs --tail 50 ${CADDY}"
  info "$(t "已写入 ${SITE}，Caddy 已重新加载（其他站点不受影响）" "Wrote ${SITE} and reloaded Caddy (other sites untouched)")"

  # ---------------------------------------------------------- 5. external check
  step "5/5 $(t '从外部检查 ' 'Check from outside: ')https://${DOMAIN}/mcp"
  local code="000" _n
  for _n in 1 2 3 4 5 6; do   # a new certificate can take a little while
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "https://${DOMAIN}/mcp" || true)"
    [[ "${code}" == "401" ]] && break
    sleep 5
  done

  printf '\n==================== %s ====================\n' "$(t '完成' 'Done')"
  if [[ "${code}" == "401" ]]; then
    printf '  ✓ https://%s/mcp %s\n' "${DOMAIN}" "$(t '返回 401（要求登录，这是对的）' 'returns 401 (sign-in required, as expected)')"
    printf '\n%s\n' "$(t '必须做：' 'Must do:')"
    t "  1. 在 Claude 里添加连接器：Customize → Connectors → Add custom connector，
     URL 填 https://${DOMAIN}/mcp，按 ${DOC_INSTALL} 第 5 节登录。已经添加过的不用再做。
" "  1. Add the connector in Claude: Customize → Connectors → Add custom connector,
     URL https://${DOMAIN}/mcp, and sign in as in section 5 of ${DOC_INSTALL}. Skip this if you already added it.
"
  else
    printf '  ✗ https://%s/mcp %s %s%s\n' "${DOMAIN}" "$(t '返回' 'returns')" "${code}" "$(t '（应为 401）' ' (expected 401)')"
    printf '\n%s\n' "$(t '必须做：' 'Must do:')"
    t "  1. 确认 DNS：${DOMAIN} 的 A 记录指向这台服务器；在 Cloudflare 的话要是灰色云（仅 DNS）。
  2. 刚改过 DNS 或第一次签证书，等一两分钟后再运行一次本命令。
  3. 还不行就看 Caddy 日志：sudo docker logs --tail 50 ${CADDY}
" "  1. Check DNS: the A record of ${DOMAIN} points at this server; on Cloudflare it must be the grey cloud (DNS only).
  2. If you just changed DNS or this is the first certificate, wait a minute or two and run this command again.
  3. Still failing? See Caddy's log: sudo docker logs --tail 50 ${CADDY}
"
  fi
  printf '\n%s\n' "$(t '可选：' 'Optional:')"
  t '  - docker compose down 过 Caddy 所在的栈之后，网关可能变化：再运行一次本命令即可。
' '  - After a docker compose down of the stack Caddy runs in, the gateway may change: just run this command again.
'
}

usage() {
  ui_lang_init
  t '用法：sudo bash /opt/meta-stats/deploy/mcp-docker-caddy.sh mcp.example.com

把 mcp.example.com 换成你的 MCP 域名（DNS 的 A 记录已指向这台服务器）。
前提：已运行 install.sh --with-mcp，并在 /etc/meta-stats-mcp/config.env 里填好
MCP_PASSWORD_HASH（见 docs/install.zh-CN.md 第 5 节）。

它会：找到 Caddy 容器和它的 Docker 网络 -> 让 MCP 服务监听这个网络的网关
（端口不会暴露到公网）-> ufw 开着就只放行这个网段 -> 生成 Caddy 站点文件 ->
先校验再重新加载 Caddy（校验失败就撤回，线上 Caddy 不受影响）-> 从外部检查。
可以重复运行；docker compose down 之后网关变了，再运行一次同一条命令即可。

可选环境变量：CADDY_CONTAINER=<容器名>（自动找不到或找到多个 Caddy 容器时用）
' 'Usage: sudo bash /opt/meta-stats/deploy/mcp-docker-caddy.sh mcp.example.com

Replace mcp.example.com with your MCP host (its DNS A record points at this server).
Needs: install.sh --with-mcp already run and MCP_PASSWORD_HASH filled in
/etc/meta-stats-mcp/config.env (docs/install.md, section 5).

It finds the Caddy container and its Docker network -> makes the MCP server listen
on that network gateway (the port stays off the internet) -> when ufw is active,
allows only that subnet -> writes the Caddy site -> validates, then reloads Caddy
(rolled back if validation fails, so the running Caddy is untouched) -> checks
from outside. Safe to re-run; after docker compose down changes the gateway, run
the same command again.

Optional environment variable: CADDY_CONTAINER=<name> (when no Caddy container,
or several, are found automatically)

Output is in English; set META_STATS_LANG=zh in /etc/meta-stats/config.env for Chinese.
'
}
step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n%s %s\n' "$(t '错误：' 'Error:')" "$*" >&2; exit 1; }
# Output language: META_STATS_LANG from the environment, else from the collector's
# config.env, else the locale; zh* gives Chinese, anything else English.
ui_lang_init() {
  [[ -z "${UI_LANG:-}" ]] || return 0
  local v="${META_STATS_LANG:-}"
  [[ -n "${v}" || ! -f /etc/meta-stats/config.env ]] || v="$(cfg_value /etc/meta-stats/config.env META_STATS_LANG)"
  [[ -n "${v}" ]] || v="${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"
  if [[ "${v}" == zh* ]]; then UI_LANG=zh; DOC_INSTALL=docs/install.zh-CN.md; else UI_LANG=en; DOC_INSTALL=docs/install.md; fi
}
t() { if [[ "${UI_LANG:-en}" == zh ]]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }
cfg_filled() { grep -Eq "^${2}=[\"']?[^[:space:]\"']" "$1"; }
cfg_value() { grep -E "^${2}=" "$1" | tail -n 1 | cut -d= -f2- | tr -d "\"' " || true; }
set_kv() {  # set_kv <file> <key> <value>: replace the key's line, or append it
  if grep -q "^${2}=" "$1"; then
    sed -i "s#^${2}=.*#${2}=${3}#" "$1"
  else
    printf '%s=%s\n' "$2" "$3" >> "$1"
  fi
}
render() {  # the site template with this server's domain and gateway
  sed -e "s/mcp\.example\.com/${DOMAIN}/g" -e "s/172\.18\.0\.1/${GW}/g" "${TEMPLATE}"
}

main "$@"
exit $?
