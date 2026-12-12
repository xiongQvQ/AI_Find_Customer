#!/usr/bin/env bash
# AI Hunter backend launcher
# - 注入宿主机代理（WSL 直连 r.jina.ai 等被墙域名会失败；httpx 自动读环境变量）
# - 代理不可用时自动回退直连，MiniMax 等国内服务不受影响
# - 搜索通道多开（brave/exa/firecrawl/tavily/maps，key 为空的通道自动跳过）
cd "$(dirname "$0")"

# Export QF_TWPROXY_TOKEN from .env into os.environ for tooling/twenty_graphql.py.
# We grep-extract rather than sourcing the full .env, because .env contains
# JSON values (e.g. CORS_ORIGINS=[...]) that break set -a; source .env.
if [ -f ".env" ]; then
  _twproxy=$(grep -m1 '^QF_TWPROXY_TOKEN=' .env | cut -d= -f2-)
  [ -n "$_twproxy" ] && export QF_TWPROXY_TOKEN="$_twproxy"
fi

GW=$(ip route show default | awk '/default/ {print $3}')
if [ -n "$GW" ] && curl -sS -m 3 -x "http://$GW:7897" -o /dev/null https://r.jina.ai 2>/dev/null; then
  export HTTP_PROXY="http://$GW:7897"
  export HTTPS_PROXY="http://$GW:7897"
  export NO_PROXY="localhost,127.0.0.1,::1"
  echo "[start_backend] proxy enabled via $GW:7897"
else
  echo "[start_backend] proxy unavailable, running direct"
fi

# WORKBUDDY PATCH: 搜索通道，可临时覆盖，如 SEARCH_CHANNELS=brave,tavily ./start_backend.sh
#
# treg_people 通道已停用（2026-11-29）。它只调 treg.people.search
# （exa people search，$0.007/次），是 treg 账单里最贵的单项 —— 实测占
# 30 天花费的 62%（$0.056 / 8 笔），但产出的记录只有 phone、没有邮箱/
# 网站，match_score 恒为 0.5，无法进入 CRM。属于纯烧钱。
#
# 注意：邮箱验证走的是另一个 endpoint（treg.people.email.verify，由
# lead_extract_agent 调用），与本通道无关，关闭它不会影响邮箱校验。
# 真实邮箱仍来自 free 通道的 tomba.companies.emails.list。
export SEARCH_CHANNELS="${SEARCH_CHANNELS:-brave,exa,firecrawl,tavily,maps,youcom,treg,free}"

exec .venv/bin/uvicorn api.app:app --host 0.0.0.0 --port 8000
