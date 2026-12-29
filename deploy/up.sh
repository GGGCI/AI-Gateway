#!/bin/bash
# 一鍵建置並啟動 Artex + filter + agentgateway。
#   ./up.sh            啟動,第一次會自動建置
#   ./up.sh --rebuild  Artex 或 gateway 原始碼改過後重新建置
#   停止:docker compose down(資料會保留)
set -euo pipefail
cd "$(dirname "$0")"
umask 077
rand() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }

AGW_VERSION=v1.8.1
AGW_SHA256=69ed119d794b772eaeab84e7384043a8557c3b336c7a1988284ad682549bb191
[ "$(uname -m)" = x86_64 ] || { echo "目前只支援 x86_64"; exit 1; }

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
grep -q '^PG_ADMIN_PASSWORD=' .env || echo "PG_ADMIN_PASSWORD=$(rand)" >> .env
# 逐行讀,不當成 shell 執行。奇怪的字元直接拒絕,免得寫進設定檔後變成別的意思
while IFS= read -r line || [ -n "$line" ]; do
  line=${line%$'\r'}
  case $line in ''|\#*) continue ;; esac
  k=${line%%=*} v=${line#*=}
  case $v in \"*\"|\'*\') v=${v:1:${#v}-2} ;; esac
  case $k in
    GPU_BASE_URL) ok='^https?://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~/-]*)?$' ;;
    GPU_API_KEY) ok='^[A-Za-z0-9._~+/=:@-]*$' ;;
    GPU_MODEL) ok='^[A-Za-z0-9._:/@+-]+$' ;;
    ARTEX_SRC) ok='^[^"$\\`#]+$' ;;
    POSTGRES_PASSWORD|PG_ADMIN_PASSWORD|ARTEX_KEY|AGW_KEY|UI_TOKEN|HOST_UID|HOST_GID) ok='^[A-Za-z0-9]+$' ;;
    *) echo ".env 有不認得的設定:$k"; exit 1 ;;
  esac
  [[ $v =~ $ok ]] || { echo ".env 的 $k 是空的、格式不對,或含有不支援的字元"; exit 1; }
  export "$k=$v"
done < .env
for k in GPU_BASE_URL GPU_MODEL ARTEX_SRC POSTGRES_PASSWORD ARTEX_KEY AGW_KEY UI_TOKEN HOST_UID HOST_GID; do
  [ -n "${!k:-}" ] || { echo ".env 少了 $k"; exit 1; }
done

[ -f targets.txt ] || cp targets.example.txt targets.txt
echo "測試目標:"
python3 -I net/targets.py

mkdir -p run/filter run/agentgateway rules
[ -f rules/rules-artex.toml ] || cp ../rules-artex.toml rules/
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
AGW=../agentgateway/bin/agentgateway
if ! echo "$AGW_SHA256  $AGW" | sha256sum -c --status 2>/dev/null; then
  mkdir -p "$(dirname "$AGW")"
  curl -fL -o "$AGW.new" "https://github.com/agentgateway/agentgateway/releases/download/$AGW_VERSION/agentgateway-linux-amd64"
  echo "$AGW_SHA256  $AGW.new" | sha256sum -c
  mv "$AGW.new" "$AGW"
fi
chmod 755 "$AGW"

have() { docker image inspect "artex-gateway/$1:local" >/dev/null 2>&1; }
if [ "${1:-}" = --rebuild ] || ! have artex; then
  ./build-artex.sh "$ARTEX_SRC"
fi
docker compose build -q filter agentgateway guard   # 沒改過的話幾秒就好

# ---- 啟動 ----
case $GPU_BASE_URL in *//mock-gpu:*) export COMPOSE_PROFILES=mock ;; *) docker compose --profile mock rm -sf mock-gpu >/dev/null 2>&1 || true ;; esac
# 每次請求的完整內容都會記在這裡,太大就換一個新的,只留一份舊的
LOG=run/agentgateway/agentgateway.db
if [ -f $LOG ] && [ "$(stat -c %s $LOG)" -gt 300000000 ]; then
  docker compose stop agentgateway >/dev/null 2>&1
  for x in "" -wal -shm; do rm -f "$LOG.old$x"; [ ! -f "$LOG$x" ] || mv "$LOG$x" "$LOG.old$x"; done
fi
# guard 停過的話,Artex 會留在沒有網路的舊環境裡,要一起重來
if [ "$(docker inspect -f '{{.State.Health.Status}}' artex-gateway-guard-1 2>/dev/null)" != healthy ]; then
  docker compose rm -sf artex guard >/dev/null 2>&1 || true
fi
docker compose up -d --quiet-pull postgres agentgateway filter dns guard ${COMPOSE_PROFILES:+mock-gpu}
docker compose restart -t 3 filter agentgateway >/dev/null 2>&1   # 讓 .env 和目標的改動生效
docker compose up -d --wait filter guard postgres >/dev/null 2>&1 || { echo "有服務啟動失敗:"; docker compose ps -a; docker compose logs --tail 5 guard filter postgres; exit 1; }

# ---- 確認 Artex 繞不過 filter,才啟動 Artex ----
port=$(mktemp)
python3 -c '
import socket, time
s = socket.create_server(("0.0.0.0", 0)); print(s.getsockname()[1], flush=True); time.sleep(60)' > "$port" &
listener=$!
trap 'kill $listener 2>/dev/null; rm -f "$port"' EXIT
for _ in $(seq 50); do [ -s "$port" ] && break; sleep 0.1; done
PROBE=$(python3 -I - "$(cat "$port")" "$GPU_BASE_URL" "$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$(docker compose ps -q agentgateway)")" \
  "$(docker network inspect -f '{{(index .IPAM.Config 0).Gateway}}' artex-gateway_target) $(hostname -I)" <<'EOF'
import json, socket, sys
from urllib.parse import urlsplit
port, url, agw, host = sys.argv[1:]
u, gpu = urlsplit(url), []
if u.hostname != "mock-gpu":
    p = u.port or (443 if u.scheme == "https" else 80)
    gpu = sorted({(x[4][0], p) for x in socket.getaddrinfo(u.hostname, p, socket.AF_INET, socket.SOCK_STREAM)})
print(json.dumps({"host_port": int(port), "agentgateway": agw.split(), "gpu": gpu, "host": [h for h in host.split() if ":" not in h]}))
EOF
)
export PROBE
echo "檢查 Artex 能連到哪裡:"
if ! docker compose run --rm -T --no-deps probe 2>/dev/null; then
  docker compose stop artex >/dev/null 2>&1 || true
  echo; echo "有項目不符,Artex 沒有啟動。"
  exit 1
fi
docker compose up -d --wait artex >/dev/null 2>&1 || true
for _ in $(seq 40); do  # 等到網頁真的有回應才算啟動完成
  curl -s -o /dev/null -m 2 http://127.0.0.1:8787/ && ok=1 && break
  sleep 1
done
if [ -z "${ok:-}" ]; then
  echo "Artex 啟動失敗:"; docker compose logs --tail 20 artex; docker compose stop artex >/dev/null 2>&1; exit 1
fi

cat <<EOF

啟動完成
  Artex            http://127.0.0.1:8787
  GPU 收到什麼     http://127.0.0.1:15000/ui
  filter 換了什麼  http://127.0.0.1:8081/?token=$UI_TOKEN
  規則檔           deploy/rules/rules-artex.toml(存檔就生效)
EOF
