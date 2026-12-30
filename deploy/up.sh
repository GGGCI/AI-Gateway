#!/bin/bash
# 一鍵建置並啟動 Artex + filter + agentgateway。
#   ./up.sh            已經有自己裝的 Artex 就只加 filter(filter.sh),沒有就整套建置並啟動
#   ./up.sh --all      不管有沒有,都裝整套
#   ./up.sh --rebuild  Artex 或 gateway 原始碼改過後重新建置
#   停止:docker compose down(資料會保留)
set -euo pipefail
cd "$(dirname "$0")"
. ./lib.sh
case ${1:-} in ''|--all|--rebuild) ;; *) echo "用法:./up.sh [--all | --rebuild]"; exit 1 ;; esac
# 這台已經有自己裝的 Artex:不動它,只加 filter
# filter.env 存在代表裝過 filter。Artex 正好在重新部署、暫時不在時,也不能改裝整套
if [ -z "${1:-}" ] && { [ -f filter.env ] || { ! docker inspect artex-gateway-artex-1 >/dev/null 2>&1 && [ -n "$(foreign_artex)" ]; }; }; then
  exec bash ./filter.sh
fi

# 整套安裝要用 Docker 28 才有的網路隔離
v=$(docker version --format '{{.Server.Version}}')
[ "${v%%.*}" -ge 28 ] 2>/dev/null || { echo "Docker 版本是 ${v},需要 28 以上"; exit 1; }
command -v curl >/dev/null || { echo "需要 curl"; exit 1; }

# ---- 設定 ----
if [ ! -f .env ]; then
  cat > .env <<EOF
# 雲端 GPU 的 vLLM 位址和模型名稱。改完重跑 ./up.sh
GPU_BASE_URL=http://mock-gpu:9000/v1
GPU_MODEL=mock
GPU_API_KEY=
# Artex 原始碼位置
ARTEX_SRC=../../Artex

# 以下自動產生,不用改
POSTGRES_PASSWORD=$(rand)
ARTEX_KEY=$(rand)
AGW_KEY=$(rand)
UI_TOKEN=$(rand)
HOST_UID=$(id -u)
HOST_GID=$(id -g)
EOF
  echo "已產生 deploy/.env,目前接的是假 GPU。"
fi
grep -q '^PG_ADMIN_PASSWORD=' .env || printf '\n%s\n' "PG_ADMIN_PASSWORD=$(rand)" >> .env
load_env .env
for k in GPU_BASE_URL GPU_MODEL ARTEX_SRC POSTGRES_PASSWORD ARTEX_KEY AGW_KEY UI_TOKEN HOST_UID HOST_GID; do
  [ -n "${!k:-}" ] || { echo ".env 少了 $k"; exit 1; }
done

[ -f targets.txt ] || cp targets.example.txt targets.txt
chmod 644 targets.txt net/*.py pg/init.sh   # 容器裡不是同一個使用者,要讀得到
mkdir -p run/filter/data run/net rules
cat > run/filter/config.toml <<EOF
# up.sh 產生,改 .env 才有效
[upstream]
base_url = "http://agentgateway:4000/v1"
api_key = "$AGW_KEY"
timeout_seconds = 600
[gateway]
host = "0.0.0.0"
port = 8080
[agents]
artex = "$ARTEX_KEY"
[ui]
host = "0.0.0.0"
port = 8081
token = "$UI_TOKEN"
[admin_proxy]
upstream = "http://agentgateway:15000"
host = "0.0.0.0"
port = 15000
[log]
max_rows = 2000
EOF
{
cat <<EOF
# up.sh 產生,改 .env 才有效
config:
  adminAddr: 0.0.0.0:15000
  statsAddr: "off"
  readinessAddr: "off"
  storage: {mode: readOnly}      # UI 沒有登入,所以不讓它改設定
  standardAttributes:
    session: 'request.headers["x-session-id"]'
  database:
    url: sqlite:///data/agentgateway.db
frontendPolicies:
  accessLog: {database: {llm: full}}
gateways:
  default: {port: 4000}
llm:
  gateways: default
  policies:
    apiKey:
      mode: strict
      keys:
      - key: "$AGW_KEY"
        metadata: {name: filter}
  models:
  - name: '*'
    provider: {custom: {formats: [{type: completions}]}}
    params:
      baseUrl: "$GPU_BASE_URL"
EOF
[ -z "$GPU_API_KEY" ] || echo "      apiKey: \"$GPU_API_KEY\""
} > run/agentgateway.yaml

# ---- 建置 ----
docker compose build -q filter agentgateway guard   # 沒改過的話幾秒就好
sync_rules

HOST_IPS=$( (hostname -I 2>/dev/null || ifconfig 2>/dev/null | awk '$1 == "inet" {print $2}') | tr '\n' ' ') || HOST_IPS=   # 查不到也沒關係,沒列在清單裡的本來就連不到
export HOST_IPS
echo "測試目標:"
docker compose run --rm -T --no-deps targets 2>&1 | { grep -vE '^ *(Network|Container|Volume) |level=warning' || true; }
[ "${PIPESTATUS[0]}" = 0 ] || exit 1

# ---- Artex:裝過就不重裝 ----
ARTEX_IMAGE=artex-gateway/artex:local
find_artex() {  # 先看容器正在用或用過的,再看其他映像(新的在前)
  local id
  for id in $( { others -a | awk '{print $2}'; docker images -q --no-trunc; } | awk '!seen[$0]++'); do
    if is_artex "$id"; then echo "$id"; return; fi
  done
}
# 另外裝的 Artex 還在跑的話,它沒有經過 filter,也會佔住 8787
old=$(others "" | while read -r name id; do if is_artex "$id"; then printf '%s ' "$name"; fi; done)
if [ -n "$old" ]; then
  echo "另一套 Artex 正在執行:$old"
  echo "它不會經過 filter。請先停掉再重跑(資料會保留):docker stop $old"
  exit 1
fi
if [ "${1:-}" != --rebuild ] && docker image inspect "$ARTEX_IMAGE" >/dev/null 2>&1; then
  echo "Artex:已經裝好,不重裝"
elif [ "${1:-}" != --rebuild ] && found=$(find_artex) && [ -n "$found" ]; then
  echo "Artex:這台已經裝過,直接使用 $(docker image inspect -f '{{if .RepoTags}}{{index .RepoTags 0}}{{else}}{{.Id}}{{end}}' "$found"),不重裝"
  echo "  舊的任務、設定和 docker-compose 的改動不會帶過來"
  docker tag "$found" "$ARTEX_IMAGE"
else
  if [ -f "$ARTEX_SRC/Dockerfile" ]; then
    echo "Artex:用已有的原始碼建置($ARTEX_SRC)"
  else
    echo "Artex:沒有安裝過,下載原始碼到 $ARTEX_SRC"
    git clone --depth 1 https://github.com/GGGCI/Artex.git "$ARTEX_SRC" || { echo "下載失敗。這是私人 repo,請先執行 gh auth login 和 gh auth setup-git"; exit 1; }
  fi
  bash ./build-artex.sh "$ARTEX_SRC"
fi

# ---- 啟動 ----
case $GPU_BASE_URL in *//mock-gpu:*) export COMPOSE_PROFILES=mock ;; *) docker compose --profile mock rm -sf mock-gpu >/dev/null 2>&1 || true ;; esac
# guard 停過的話,Artex 會留在沒有網路的舊環境裡,要一起重來
if [ "$(docker inspect -f '{{.State.Health.Status}}' artex-gateway-guard-1 2>/dev/null)" != healthy ]; then
  docker compose rm -sf artex guard >/dev/null 2>&1 || true
fi
docker compose up -d --quiet-pull postgres agentgateway filter dns guard ${COMPOSE_PROFILES:+mock-gpu}
docker compose restart -t 3 filter agentgateway >/dev/null 2>&1 || true   # 讓 .env 和目標的改動生效。失敗的話下一行會抓到
docker compose up -d --wait agentgateway filter guard postgres >/dev/null 2>&1 || { echo "有服務啟動失敗:"; docker compose ps -a; docker compose logs --tail 5 agentgateway guard filter postgres; exit 1; }

# ---- 確認 Artex 繞不過 filter,才啟動 Artex ----
AGW_IPS=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$(docker compose ps -q agentgateway)")
export AGW_IPS
echo "檢查 Artex 能連到哪裡:"
if ! docker compose run --rm -T --no-deps probe 2>/dev/null; then
  docker compose stop artex >/dev/null 2>&1 || true
  echo; echo "有項目不符,Artex 沒有啟動。"
  exit 1
fi
docker compose up -d --wait artex >/dev/null 2>&1 || true
up=
for _ in $(seq 40); do  # 等到網頁真的有回應才算啟動完成
  curl -s -o /dev/null -m 2 http://127.0.0.1:8787/ && up=1 && break
  sleep 1
done
if [ -z "$up" ]; then
  echo "Artex 啟動失敗:"; docker compose logs --tail 20 artex; docker compose stop artex >/dev/null 2>&1; exit 1
fi

cat <<EOF

啟動完成
  Artex            http://127.0.0.1:8787
  GPU 收到什麼     http://127.0.0.1:15000/ui
  filter 換了什麼  http://127.0.0.1:8081/#token=$UI_TOKEN
  規則檔           deploy/rules/rules-artex.toml(存檔就生效)
EOF
