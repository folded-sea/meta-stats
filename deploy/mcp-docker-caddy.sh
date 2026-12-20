#!/usr/bin/env bash
# 让跑在 Docker 容器里的 Caddy 给 meta-stats 的 MCP 服务加上 HTTPS 站点。一条命令：
#
#   sudo bash /opt/meta-stats/deploy/mcp-docker-caddy.sh mcp.example.com
#
# 把 mcp.example.com 换成你的 MCP 域名（DNS 的 A 记录已指向这台服务器）。
# 前提：已运行 install.sh --with-mcp，并在 /etc/meta-stats-mcp/config.env 里填好
# MCP_PASSWORD_HASH（见 docs/install.zh-CN.md 第 5 节）。
#
# 它会：找到 Caddy 容器和它的 Docker 网络 -> 让 MCP 服务监听这个网络的网关
# （端口不会暴露到公网）-> ufw 开着就只放行这个网段 -> 生成 Caddy 站点文件 ->
# 先校验再重新加载 Caddy（校验失败就撤回，线上 Caddy 不受影响）-> 从外部检查。
# 可以重复运行；docker compose down 之后网关变了，再运行一次同一条命令即可。
#
# 可选环境变量：CADDY_CONTAINER=<容器名>（自动找不到或找到多个 Caddy 容器时用）

set -euo pipefail

main() {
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
    || die "域名格式不对：${DOMAIN}。只写主机名，例如 mcp.example.com（不要带 https://）"
  [[ "${EUID}" -eq 0 ]] || die "请加 sudo 运行：sudo bash ${APP_DIR}/deploy/mcp-docker-caddy.sh ${DOMAIN}"
  command -v docker >/dev/null 2>&1 || die "没有 docker 命令。这个脚本只用于 Caddy 跑在 Docker 容器里的情况。"
  [[ -f "${MCP_CONF}" ]] || die "没找到 ${MCP_CONF}。先运行：sudo bash ${APP_DIR}/deploy/install.sh --with-mcp"
  cfg_filled "${MCP_CONF}" MCP_PASSWORD_HASH \
    || die "${MCP_CONF} 里还没有 MCP_PASSWORD_HASH。先按 docs/install.zh-CN.md 第 5 节生成并填好，再运行本命令。"

  # ---------------------------------------------------------- 1. Caddy container + network
  step "1/5 找 Caddy 容器和它的 Docker 网络"
  local CADDY="${CADDY_CONTAINER:-}"
  if [[ -z "${CADDY}" ]]; then
    local found
    found="$(docker ps --format '{{.Names}} {{.Image}}' | awk 'tolower($0) ~ /caddy/ {print $1}')"
    case "$(grep -c . <<<"${found}" || true)" in
      1) CADDY="${found}" ;;
      0) die "没找到正在运行的 Caddy 容器（sudo docker ps 里名字或镜像带 caddy 的）。Caddy 不在容器里的话，按 docs/install.zh-CN.md 第 5 节的 Caddy 或 nginx 做法。" ;;
      *) die "找到多个 Caddy 容器：$(tr '\n' ' ' <<<"${found}")。指定一个再运行：sudo CADDY_CONTAINER=<容器名> bash $0 ${DOMAIN}" ;;
    esac
  fi
  docker inspect "${CADDY}" >/dev/null 2>&1 || die "容器 ${CADDY} 不存在。"
  local NET GW SUBNET
  NET="$(docker inspect "${CADDY}" -f '{{range $n, $v := .NetworkSettings.Networks}}{{$n}}{{"\n"}}{{end}}' | head -n 1)"
  [[ -n "${NET}" && "${NET}" != "host" ]] || die "容器 ${CADDY} 用的是 host 网络或没有网络，这时不需要本脚本：按第 5 节普通 Caddy 的做法（反代 127.0.0.1:${PORT}）。"
  # Take the IPv4 entry: a network with IPv6 on can list the IPv6 one first.
  local V4
  V4="$(docker network inspect "${NET}" -f '{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}}{{"\n"}}{{end}}' \
    | awk '$1 ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+\/[0-9]+$/ {print; exit}')"
  SUBNET="${V4%% *}"
  GW="${V4#* }"
  [[ -n "${V4}" && "${GW}" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "读不到网络 ${NET} 的 IPv4 网关或网段。"
  info "Caddy 容器：${CADDY}   网络：${NET}   网关：${GW}   网段：${SUBNET}"

  # The site file goes to the host folder mounted at /srv/sites, which the Caddyfile imports.
  local SITES
  SITES="$(docker inspect "${CADDY}" -f '{{range .Mounts}}{{if eq .Destination "/srv/sites"}}{{.Source}}{{end}}{{end}}')"
  if [[ -z "${SITES}" ]] || ! docker exec "${CADDY}" grep -q '/srv/sites/' "${CADDYFILE}" 2>/dev/null; then
    local OUT="/etc/meta-stats-mcp/caddy-site.caddy"
    render > "${OUT}"
    die "你的 Caddy 没有挂载 /srv/sites，或它的 Caddyfile 没有读入 /srv/sites/*.caddy，所以脚本不去改你的 Caddyfile，什么也没动。
       站点配置已生成在 ${OUT}，把它的内容贴到你的 Caddyfile 末尾，然后运行：
         sudo docker exec ${CADDY} caddy reload --config ${CADDYFILE} --adapter caddyfile
       再把 MCP_HOST=${GW}、MCP_TRUSTED_PROXIES=${SUBNET} 写进 ${MCP_CONF}，sudo systemctl restart meta-stats-mcp"
  fi

  # ---------------------------------------------------------- 2. MCP listens on the gateway
  step "2/5 让 MCP 服务监听网关 ${GW}:${PORT}"
  local OLD_GW OLD_SUBNET
  OLD_GW="$(cfg_value "${MCP_CONF}" MCP_HOST)"
  OLD_SUBNET="$(cfg_value "${MCP_CONF}" MCP_TRUSTED_PROXIES)"
  cp -p "${MCP_CONF}" "${MCP_CONF}.bak"
  set_kv "${MCP_CONF}" MCP_DOMAIN "${DOMAIN}"
  set_kv "${MCP_CONF}" MCP_HOST "${GW}"
  set_kv "${MCP_CONF}" MCP_TRUSTED_PROXIES "${SUBNET}"
  info "已写入 ${MCP_CONF}（原文件备份为 ${MCP_CONF}.bak）"
  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl restart meta-stats-mcp
    local ok=0 _
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      if grep -qF "${GW}:${PORT}" <<<"$(ss -ltn)"; then ok=1; break; fi
      sleep 1
    done
    [[ ${ok} -eq 1 ]] || die "MCP 服务没有在 ${GW}:${PORT} 上监听。看原因：sudo journalctl -u meta-stats-mcp -n 50 --no-pager"
    info "meta-stats-mcp 已重启，正在监听 ${GW}:${PORT}"
  else
    info "这台机器没有 systemd，跳过重启。"
  fi

  # ---------------------------------------------------------- 3. firewall
  step "3/5 防火墙"
  # The gateway changed (e.g. after docker compose down): drop the rule for the old one.
  if command -v ufw >/dev/null 2>&1 && [[ -n "${OLD_GW}" && -n "${OLD_SUBNET}" ]] \
    && [[ "${OLD_GW}" != "${GW}" || "${OLD_SUBNET}" != "${SUBNET}" ]] \
    && [[ "${OLD_GW}" != "127.0.0.1" && "${OLD_SUBNET}" != "127.0.0.1" ]]; then
    if ufw delete allow from "${OLD_SUBNET}" to "${OLD_GW}" port "${PORT}" proto tcp >/dev/null 2>&1; then
      info "已删除旧网关的 ufw 规则（${OLD_SUBNET} -> ${OLD_GW}:${PORT}），如果有的话"
    fi
  fi
  if command -v ufw >/dev/null 2>&1 && grep -q 'Status: active' <<<"$(ufw status 2>/dev/null || true)"; then
    ufw allow from "${SUBNET}" to "${GW}" port "${PORT}" proto tcp >/dev/null
    info "ufw 开着：只放行 ${SUBNET} 访问 ${GW}:${PORT}"
  else
    info "ufw 没开，跳过。"
  fi

  # ---------------------------------------------------------- 4. Caddy site
  step "4/5 生成 Caddy 站点并重新加载 Caddy"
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
    die "Caddy 配置校验没通过（上面是报错），已撤回刚生成的站点文件，线上 Caddy 没有改动。"
  fi
  rm -f "${VLOG}"
  docker exec "${CADDY}" caddy reload --config "${CADDYFILE}" --adapter caddyfile >/dev/null 2>&1 \
    || die "Caddy 重新加载失败。看原因：sudo docker logs --tail 50 ${CADDY}"
  info "已写入 ${SITE}，Caddy 已重新加载（其他站点不受影响）"

  # ---------------------------------------------------------- 5. external check
  step "5/5 从外部检查 https://${DOMAIN}/mcp"
  local code="000" _n
  for _n in 1 2 3 4 5 6; do   # a new certificate can take a little while
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "https://${DOMAIN}/mcp" || true)"
    [[ "${code}" == "401" ]] && break
    sleep 5
  done

  printf '\n==================== 完成 ====================\n'
  if [[ "${code}" == "401" ]]; then
    printf '  ✓ https://%s/mcp 返回 401（要求登录，这是对的）\n' "${DOMAIN}"
    printf '\n必须做：\n  1. 在 Claude 里添加连接器：Customize → Connectors → Add custom connector，\n     URL 填 https://%s/mcp，按 docs/install.zh-CN.md 第 5 节登录。已经添加过的不用再做。\n' "${DOMAIN}"
  else
    printf '  ✗ https://%s/mcp 返回 %s（应为 401）\n' "${DOMAIN}" "${code}"
    printf '\n必须做：\n'
    printf '  1. 确认 DNS：%s 的 A 记录指向这台服务器；在 Cloudflare 的话要是灰色云（仅 DNS）。\n' "${DOMAIN}"
    printf '  2. 刚改过 DNS 或第一次签证书，等一两分钟后再运行一次本命令。\n'
    printf '  3. 还不行就看 Caddy 日志：sudo docker logs --tail 50 %s\n' "${CADDY}"
  fi
  printf '\n可选：\n  - docker compose down 过 Caddy 所在的栈之后，网关可能变化：再运行一次本命令即可。\n'
}

usage() { sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n错误：%s\n' "$*" >&2; exit 1; }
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
