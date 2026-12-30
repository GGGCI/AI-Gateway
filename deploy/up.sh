#!/bin/bash
# 一鍵建置並啟動 Artex + filter + agentgateway。
#   ./up.sh            啟動,第一次會自動建置
#   ./up.sh --rebuild  Artex 或 gateway 原始碼改過後重新建置
#   停止:docker compose down(資料會保留)
set -euo pipefail
cd "$(dirname "$0")"
umask 077
rand() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }

# macOS 內建的是 bash 3.2,也沒有 GNU 工具。這裡只用兩邊都有的寫法
docker info >/dev/null 2>&1 || { echo "Docker 沒有在跑。請先啟動 Docker Desktop"; exit 1; }
v=$(docker version --format '{{.Server.Version}}')
[ "${v%%.*}" -ge 28 ] 2>/dev/null || { echo "Docker 版本是 ${v},需要 28 以上"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "找不到 docker compose"; exit 1; }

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
chmod 644 targets.txt
mkdir -p run/filter/data run/net rules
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
have() { docker image inspect "artex-gateway/$1:local" >/dev/null 2>&1; }
docker compose build -q filter agentgateway guard   # 沒改過的話幾秒就好

HOST_IPS=$( (hostname -I 2>/dev/null || ifconfig 2>/dev/null | awk '$1 == "inet" {print $2}') | tr '\n' ' ') || HOST_IPS=   # 查不到也沒關係,沒列在清單裡的本來就連不到
export HOST_IPS
echo "測試目標:"
docker compose run --rm -T --no-deps targets 2>&1 | { grep -vE '^ *(Network|Container|Volume) |level=warning' || true; }
[ "${PIPESTATUS[0]}" = 0 ] || exit 1

if [ "${1:-}" = --rebuild ] || ! have artex; then
  if [ ! -f "$ARTEX_SRC/Dockerfile" ]; then
    echo "下載 Artex 原始碼到 $ARTEX_SRC"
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
docker compose restart -t 3 filter agentgateway >/dev/null 2>&1   # 讓 .env 和目標的改動生效
docker compose up -d --wait filter guard postgres >/dev/null 2>&1 || { echo "有服務啟動失敗:"; docker compose ps -a; docker compose logs --tail 5 guard filter postgres; exit 1; }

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
