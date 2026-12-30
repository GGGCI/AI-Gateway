#!/bin/bash
# 只加裝 filter:Artex ──> filter ──> 原本的 AI gateway ──> GPU
# 不會停止、重建或修改現有的 Artex 和 AI gateway。設定在 filter.env,改完重跑。
set -euo pipefail
cd "$(dirname "$0")"
. ./lib.sh
FILTER_URL=http://artex-filter:8080/v1

artex=${1:-$(foreign_artex)}
case $artex in *$'\n'*)
  if [ -f filter.env ]; then artex=$(echo "$artex" | head -1)   # 已經設定好了,名稱只用來顯示
  else echo "找到好幾個 Artex,請指定要接哪一個,例如:./filter.sh $(echo "$artex" | head -1)"; echo "$artex"; exit 1; fi ;;
esac
docker inspect "${artex:-x}" >/dev/null 2>&1 || artex=
now=
if [ -n "$artex" ]; then
  echo "找到 Artex:$artex(不會動它)"
  # 只取這兩項,其他環境變數含 key,不讀
  envs=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$artex" | grep -E '^ARTEX_LLM_(BASE_URL|PROVIDER)=' || true)
  now=$(echo "$envs" | sed -n 's/^ARTEX_LLM_BASE_URL=//p' | head -1)
  case $(echo "$envs" | sed -n 's/^ARTEX_LLM_PROVIDER=//p' | head -1) in ''|openai) ;; *)
    echo "注意:Artex 的 ARTEX_LLM_PROVIDER 不是 openai。filter 只支援 openai 格式,要先改成 openai" ;;
  esac
elif [ -f filter.env ]; then
  echo "現在找不到 Artex 容器,沿用 filter.env 的設定"
else
  echo "這台找不到自己裝的 Artex 容器。要整套安裝請用 ./up.sh --all"; exit 1
fi

host_of() { local h=${1#*://}; h=${h%%/*}; echo "${h%%:*}" | tr A-Z a-z; }
find_edge() {  # 結果放在 edge
  local up=$1 old=${2:-} host first n
  host=$(host_of "$up")
  edge= first=
  # 選看得到原本 AI gateway 的那個網路。它剛好停著也找得到。預設的 bridge 不能用名稱互連,跳過
  for n in $(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$artex"); do
    case $n in host|none|bridge) continue ;; esac
    [ -n "$first" ] || first=$n
    if docker inspect -f "{{with index .NetworkSettings.Networks \"$n\"}}{{slice \$.Name 1}} {{.IPAddress}} {{join .Aliases \" \"}}{{end}}" $(docker ps -aq) 2>/dev/null |
         tr ' ' '\n' | grep -xF "$host" >/dev/null; then edge=$n; break; fi
  done
  edge=${edge:-${old:-$first}}   # gateway 不是容器時,保留原本設定的網路
  [ -n "$edge" ] || { echo "Artex 沒有使用自訂的 Docker 網路,filter 接不上去。請先在它的 docker-compose 加一個網路"; exit 1; }
}
url() { case $1 in *://*) echo "$1" ;; *) echo "http://$1" ;; esac; }
if [ -n "${UPSTREAM_URL:-}" ]; then
  UPSTREAM_URL=$(url "$UPSTREAM_URL")
  case $(host_of "$UPSTREAM_URL") in artex-filter) echo "UPSTREAM_URL 不能指到 filter 自己"; exit 1 ;; esac
fi
if [ ! -f filter.env ]; then
  up=${UPSTREAM_URL:-$now}
  case $up in "$FILTER_URL"*|'')
    echo "不知道原本的 AI gateway 在哪。請指定後重跑,例如:"
    echo "  UPSTREAM_URL=http://ai-gateway:4000/v1 ./filter.sh"
    exit 1 ;;
  esac
  up=$(url "$up")
  find_edge "$up"
  cat > filter.env.new <<EOF
# 原本的 AI gateway(filter 處理完轉送到這裡)
UPSTREAM_URL=$up
# Artex 和 AI gateway 共用的 Docker 網路
EDGE_NETWORK=$edge

# 以下自動產生,不用改
UI_TOKEN=$(rand)
HOST_UID=$(id -u)
HOST_GID=$(id -g)
EOF
  (load_env filter.env.new) || { rm -f filter.env.new; exit 1; }   # 先確認格式才存
  mv filter.env.new filter.env
elif [ -n "${UPSTREAM_URL:-}" ]; then
  edge=$(sed -n 's/^EDGE_NETWORK=//p' filter.env)
  [ -z "$artex" ] || find_edge "$UPSTREAM_URL" "$edge"
  grep -vE '^(UPSTREAM_URL|EDGE_NETWORK)=' filter.env > filter.env.new || true
  printf 'UPSTREAM_URL=%s\nEDGE_NETWORK=%s\n' "$UPSTREAM_URL" "$edge" >> filter.env.new
  (load_env filter.env.new) || { rm -f filter.env.new; exit 1; }
  mv filter.env.new filter.env
fi
unset UPSTREAM_URL
load_env filter.env
for k in UPSTREAM_URL EDGE_NETWORK UI_TOKEN HOST_UID HOST_GID; do
  [ -n "${!k:-}" ] || { echo "filter.env 少了 $k"; exit 1; }
done
docker network inspect "$EDGE_NETWORK" >/dev/null 2>&1 || { echo "找不到 Docker 網路 $EDGE_NETWORK,請改 filter.env"; exit 1; }

mkdir -p run/filter-only/data
cat > run/filter-only/config.toml <<EOF
# filter.sh 產生,改 filter.env 才有效。這裡沒有 GPU 或 AI gateway 的 key:直接轉送 Artex 帶來的
[upstream]
base_url = "$UPSTREAM_URL"
passthrough_key = true
timeout_seconds = 600
[gateway]
host = "0.0.0.0"
port = 8080
[agents]
[ui]
host = "0.0.0.0"
port = 8081
token = "$UI_TOKEN"
[log]
max_rows = 2000
EOF

dc() { docker compose -f filter.yaml --env-file filter.env "$@"; }
dc build -q
sync_rules
out=$(dc up -d --force-recreate --wait 2>&1) || { echo "filter 啟動失敗:"; echo "$out" | tail -5; dc logs --tail 20; exit 1; }

echo
echo "filter 已啟動"
echo "  轉送到           $UPSTREAM_URL(網路 $EDGE_NETWORK)"
echo "  換了什麼、改規則 http://127.0.0.1:8081/#token=$UI_TOKEN"
docker exec -i artex-filter python - <<'EOF' || true
import httpx, tomllib
url = tomllib.load(open("/conf/config.toml", "rb"))["upstream"]["base_url"]
try:
    r = httpx.get(url + "/models", timeout=5, trust_env=False)
    print(f"  連線測試         連得到原本的 AI gateway(HTTP {r.status_code},沒帶 key 時 401 是正常的)")
except httpx.HTTPError as e:
    print(f"  連線測試         連不到原本的 AI gateway:{type(e).__name__}。請檢查 filter.env 的 UPSTREAM_URL 和 EDGE_NETWORK")
EOF
echo
if [ "${now%/}" = "$FILTER_URL" ]; then
  echo "Artex 的環境變數已經指到 filter。"
elif [ -n "$artex" ]; then
  echo "還差一步:把 Artex 的 .env 改成下面這行,再用你原本的方式重新部署 Artex"
  echo "  ARTEX_LLM_BASE_URL=$FILTER_URL"
  echo "OPENAI_API_KEY 和模型名稱都不用改。"
fi
echo "在 Artex「LLM 配置」頁存過設定的話,以那一頁為準,Base URL 也要改成 $FILTER_URL。"
echo "確認方式:在 Artex 跑一個任務,8081 頁面出現紀錄才代表有經過 filter。"
