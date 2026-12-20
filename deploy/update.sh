#!/usr/bin/env bash
# meta-stats 一键更新（Debian / Ubuntu）。在服务器上只需复制这一条：
#
#   sudo bash /opt/meta-stats/deploy/update.sh
#
# 它会：拉取最新代码 -> 重新安装（已装 MCP 服务就自动带上 --with-mcp）
# -> 健康检查 -> 用中文列出「必须做」和「可选」的事。
# 配置、数据和定时任务都保留，可以重复运行。
#
# 选项：
#   --with-mcp   第一次加装只读 MCP 服务时才用；已经装过的会自动检测，不用加
#   -h, --help   显示本说明

set -euo pipefail

# Everything runs inside main(), which bash reads completely before running it,
# so the git pull below can safely replace this file while it runs.
main() {
  local APP_DIR CONF_FILE DATA_DIR LOG_DIR VENV MCP_VENV MCP_UNIT MCP_CONF_FILE
  APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
  CONF_FILE="/etc/meta-stats/config.env"
  DATA_DIR="/var/lib/meta-stats"
  LOG_DIR="/var/log/meta-stats"
  VENV="${APP_DIR}/.venv"
  MCP_VENV="${APP_DIR}/.venv-mcp"
  MCP_UNIT="/etc/systemd/system/meta-stats-mcp.service"
  MCP_CONF_FILE="/etc/meta-stats-mcp/config.env"

  local WITH_MCP=0 PULLED_FROM=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --with-mcp) WITH_MCP=1 ;;
      --pulled-from) PULLED_FROM="${2:-}"; shift ;;  # internal: set when re-run after a pull
      -h|--help) usage; return 0 ;;
      *) printf '未知选项：%s\n\n' "$1" >&2; usage >&2; return 2 ;;
    esac
    shift
  done

  # ------------------------------------------------------------ 0. checks
  [[ "${EUID}" -eq 0 ]] || die "请加 sudo 运行：sudo bash ${APP_DIR}/deploy/update.sh"
  [[ -f "${APP_DIR}/deploy/install.sh" ]] || die "${APP_DIR} 不像 meta-stats 的安装目录。"
  command -v git >/dev/null 2>&1 || die "没有 git。先装：sudo apt-get install -y git"
  [[ -d "${APP_DIR}/.git" ]] || die "${APP_DIR} 不是 git 克隆，没法自动拉取代码。请按 docs/install.zh-CN.md 第 2 节用 git clone 重新安装。"

  # The checkout belongs to the user that runs the collector (install.sh sets that up).
  local OWNER RUN_USER
  OWNER="$(stat -c '%U' "${APP_DIR}")"
  if [[ "${OWNER}" == "root" ]]; then
    RUN_USER="${META_STATS_USER:-metastats}"
  else
    RUN_USER="${OWNER}"
    # Keep the same user on reinstall if it is not the default one.
    [[ "${RUN_USER}" == "metastats" ]] || export META_STATS_USER="${RUN_USER}"
  fi

  # ------------------------------------------------------------ 1. pull
  local OLD NEW
  if [[ -z "${PULLED_FROM}" ]]; then
    step "1/3 拉取最新代码"
    if [[ -n "$(as_user "${OWNER}" git -C "${APP_DIR}" status --porcelain --untracked-files=no)" ]]; then
      as_user "${OWNER}" git -C "${APP_DIR}" status --short --untracked-files=no | sed 's/^/    /'
      die "${APP_DIR} 里有人改过上面这些文件，为了不覆盖它们，本次没有更新。
       看改了什么：sudo -u ${OWNER} git -C ${APP_DIR} diff
       确定不要这些改动：sudo -u ${OWNER} git -C ${APP_DIR} checkout -- .   然后重新运行本命令"
    fi
    OLD="$(as_user "${OWNER}" git -C "${APP_DIR}" rev-parse HEAD)"
    as_user "${OWNER}" git -C "${APP_DIR}" pull --ff-only -q \
      || die "拉取代码失败（见上面 git 的报错）。常见原因：服务器连不上 GitHub，或本地分支和远端分叉。"
    NEW="$(as_user "${OWNER}" git -C "${APP_DIR}" rev-parse HEAD)"
    if [[ "${NEW}" != "${OLD}" ]]; then
      # Continue with the freshly pulled version of this script.
      local args=(--pulled-from "${OLD}")
      [[ ${WITH_MCP} -eq 0 ]] || args+=(--with-mcp)
      exec bash "${APP_DIR}/deploy/update.sh" "${args[@]}"
    fi
  else
    OLD="${PULLED_FROM}"
    NEW="$(as_user "${OWNER}" git -C "${APP_DIR}" rev-parse HEAD)"
  fi
  if [[ "${NEW}" == "${OLD}" ]]; then
    info "代码已是最新（$(short "${NEW}")）。仍会重新安装一遍，确保环境完整。"
  else
    info "已更新：$(short "${OLD}") -> $(short "${NEW}")，新提交："
    as_user "${OWNER}" git -C "${APP_DIR}" log --oneline --no-decorate -n 15 "${OLD}..${NEW}" | sed 's/^/      /'
  fi

  # ------------------------------------------------------------ 2. reinstall
  step "2/3 重新安装（通常 1–2 分钟）"
  if [[ ${WITH_MCP} -eq 0 ]] && [[ -f "${MCP_UNIT}" || -d "${MCP_VENV}" ]]; then
    WITH_MCP=1
    info "检测到已装 MCP 服务，自动带上 --with-mcp"
  fi
  local INSTALL_LOG="${LOG_DIR}/update-install.log"
  mkdir -p "${LOG_DIR}"
  local install_args=()
  [[ ${WITH_MCP} -eq 0 ]] || install_args+=(--with-mcp)
  if ! bash "${APP_DIR}/deploy/install.sh" "${install_args[@]}" > "${INSTALL_LOG}" 2>&1; then
    tail -n 40 "${INSTALL_LOG}" | sed 's/^/    | /'
    die "重新安装失败，上面是最后 40 行。完整日志：${INSTALL_LOG}"
  fi
  info "完成。安装脚本的完整输出在 ${INSTALL_LOG}"

  # ------------------------------------------------------------ 3. health check
  step "3/3 健康检查"
  local OK=() MUST=() OPTIONAL=()
  local CRON_HOUR
  CRON_HOUR="$(date -d '15:00 UTC' +%-H)"

  if (cd / && as_user "${RUN_USER}" "${VENV}/bin/meta-stats" --help >/dev/null 2>&1); then
    OK+=("meta-stats 命令能正常启动")
  else
    MUST+=("meta-stats 命令启动失败。看原因：sudo -u ${RUN_USER} ${VENV}/bin/meta-stats --help")
  fi

  local missing=() key
  for key in META_APP_ID META_APP_SECRET META_TOKEN FB_PAGE_ID; do
    cfg_filled "${CONF_FILE}" "${key}" || missing+=("${key}")
  done
  local TOKEN_OK=0
  if [[ ${#missing[@]} -gt 0 ]]; then
    MUST+=("填写 Meta 配置（还缺 ${missing[*]}）：sudoedit ${CONF_FILE}，填完再运行一次本命令")
  else
    local out rc=0
    out="$(cd / && as_user "${RUN_USER}" "${VENV}/bin/meta-stats" --check-token 2>&1)" || rc=$?
    if [[ ${rc} -eq 0 ]]; then
      TOKEN_OK=1
      OK+=("Meta 令牌有效（到期：$(sed -n 's/^expires_at: //p' <<<"${out}" | head -n 1)）")
    else
      MUST+=("Meta 令牌有问题，按 docs/meta-setup.zh-CN.md 换新令牌后填进 ${CONF_FILE}。检查输出：
         ${out//$'\n'/$'\n'         }")
    fi
  fi

  if grep -q 'meta-stats --once' <<<"$(crontab -u "${RUN_USER}" -l 2>/dev/null || true)"; then
    OK+=("定时任务在：每天服务器时间 ${CRON_HOUR}:00 自动采集（= UTC 15:00，太平洋时间 7:00，夏令时 8:00）")
  else
    MUST+=("没找到定时任务。重新运行一次本命令；还不行就看 ${INSTALL_LOG}")
  fi

  if [[ -f "${DATA_DIR}/stats.db" ]]; then
    OK+=("数据库最近一次写入：$(date -d "@$(stat -c '%Y' "${DATA_DIR}/stats.db")" '+%F %H:%M %Z')")
  fi

  if [[ ${WITH_MCP} -eq 1 ]]; then
    check_mcp
  fi

  # ------------------------------------------------------------ summary
  printf '\n==================== 更新完成 ====================\n'
  if [[ "${NEW}" == "${OLD}" ]]; then
    printf '版本：%s（没有新代码）\n' "$(short "${NEW}")"
  else
    printf '版本：%s -> %s\n' "$(short "${OLD}")" "$(short "${NEW}")"
  fi
  printf '\n正常：\n'
  local line
  for line in "${OK[@]}"; do printf '  ✓ %s\n' "${line}"; done
  printf '\n必须做：\n'
  if [[ ${#MUST[@]} -eq 0 ]]; then
    printf '  无。到这里就结束了，不用再执行别的命令。\n'
  else
    local i=1
    for line in "${MUST[@]}"; do printf '  %d. %s\n' "${i}" "${line}"; i=$((i + 1)); done
  fi
  if [[ ${TOKEN_OK} -eq 1 ]]; then
    OPTIONAL+=("想马上看到最新数字，就现在采集一次（不跑也行，每天 ${CRON_HOUR}:00 会自动采集）：
       sudo -u ${RUN_USER} ${VENV}/bin/meta-stats --once")
  fi
  if [[ ${#OPTIONAL[@]} -gt 0 ]]; then
    printf '\n可选（不做也没关系）：\n'
    for line in "${OPTIONAL[@]}"; do printf '  - %s\n' "${line}"; done
  fi
  return 0
}

# Adds the MCP server's state to OK / MUST (uses main's variables).
check_mcp() {
  if ! { cfg_filled "${MCP_CONF_FILE}" MCP_DOMAIN && cfg_filled "${MCP_CONF_FILE}" MCP_PASSWORD_HASH; }; then
    MUST+=("MCP 服务装好了但还没配置，所以没有启动：按 docs/install.zh-CN.md 第 5 节填 ${MCP_CONF_FILE}")
    return 0
  fi
  if ! command -v systemctl >/dev/null 2>&1 || [[ ! -d /run/systemd/system ]]; then
    OK+=("MCP 已配置（这台机器没有 systemd，跳过服务检查）")
    return 0
  fi
  if ! systemctl is-active --quiet meta-stats-mcp; then
    MUST+=("MCP 服务没在运行。看原因：sudo journalctl -u meta-stats-mcp -n 50 --no-pager")
    return 0
  fi
  local host port code="" _
  host="$(cfg_value "${MCP_CONF_FILE}" MCP_HOST)"; host="${host:-127.0.0.1}"
  port="$(cfg_value "${MCP_CONF_FILE}" MCP_PORT)"; port="${port:-8787}"
  if ! command -v curl >/dev/null 2>&1; then
    OK+=("MCP 服务在运行（没有 curl，跳过接口检查）")
    return 0
  fi
  # Freshly restarted: give it a few seconds to bind.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://${host}:${port}/mcp" || true)"
    [[ "${code}" == "000" ]] || break
    sleep 1
  done
  if [[ "${code}" == "401" ]]; then
    OK+=("MCP 服务在运行，本机接口正常（${host}:${port} 返回 401 = 要求登录，这是对的）")
  else
    MUST+=("MCP 服务在运行，但本机接口 http://${host}:${port}/mcp 返回 ${code}（应为 401）。看原因：sudo journalctl -u meta-stats-mcp -n 50 --no-pager")
  fi
}

usage() { sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n错误：%s\n' "$*" >&2; exit 1; }
short() { printf '%s' "${1:0:7}"; }
as_user() {  # as_user <user> <command...>
  local u="$1"; shift
  if [[ "${u}" == "root" ]]; then "$@"; else runuser -u "${u}" -- "$@"; fi
}
cfg_filled() { [[ -f "$1" ]] && grep -Eq "^${2}=[\"']?[^[:space:]\"']" "$1"; }
cfg_value() { [[ -f "$1" ]] || return 0; grep -E "^${2}=" "$1" | tail -n 1 | cut -d= -f2- | tr -d "\"' "; }

main "$@"
exit $?
