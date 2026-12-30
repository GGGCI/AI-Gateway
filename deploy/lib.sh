# up.sh 和 filter.sh 共用。macOS 內建的是 bash 3.2,也沒有 GNU 工具,這裡只用兩邊都有的寫法
umask 077
rand() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }

docker info >/dev/null 2>&1 || { echo "Docker 沒有在跑,或目前的使用者沒有權限使用"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "找不到 docker compose"; exit 1; }

# 逐行讀,不當成 shell 執行。奇怪的字元直接拒絕,免得寫進設定檔後變成別的意思
load_env() {
  local line k v pat
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    case $line in ''|\#*) continue ;; esac
    k=${line%%=*} v=${line#*=}
    case $v in \"*\"|\'*\') v=${v:1:${#v}-2} ;; esac
    case $k in
      GPU_BASE_URL|UPSTREAM_URL) pat='^https?://[A-Za-z0-9._-]+(:[0-9]+)?(/[A-Za-z0-9._~/-]*)?$' ;;
      GPU_API_KEY) pat='^[A-Za-z0-9._~+/=:@-]*$' ;;
      GPU_MODEL) pat='^[A-Za-z0-9._:/@+-]+$' ;;
      ARTEX_SRC) pat='^[^"$\\`#]+$'; case $v in \~/*) v=$HOME/${v#\~/} ;; esac ;;
      EDGE_NETWORK) pat='^[A-Za-z0-9][A-Za-z0-9_.-]*$' ;;
      POSTGRES_PASSWORD|PG_ADMIN_PASSWORD|ARTEX_KEY|AGW_KEY|UI_TOKEN|HOST_UID|HOST_GID) pat='^[A-Za-z0-9]+$' ;;
      *) echo "$1 有不認得的設定:$k"; exit 1 ;;
    esac
    [[ $v =~ $pat ]] || { echo "$1 的 $k 是空的、格式不對,或含有不支援的字元"; exit 1; }
    export "$k=$v"
  done < "$1"
}

# 另外裝的 Artex 用內容認,不看名稱,所以改過 docker-compose 或映像名稱也找得到:
# 對外開 8787,能在這台執行,而且 Artex 的檔案都在。輸出映像 ID
is_artex() {
  docker image inspect -f '{{.Architecture}} {{json .Config.ExposedPorts}}' "$1" 2>/dev/null |
    grep -q "^$(docker version --format '{{.Server.Arch}}') .*\"8787/tcp\"" &&
    docker run --rm --network none --entrypoint sh "$1" -c 'test -x /app/artex && test -x /app/start.sh && command -v python3' >/dev/null 2>&1
}
# 不屬於這個專案的容器:名稱 映像ID。$1 是 docker ps 的參數
others() {
  local ids; ids=$(docker ps $1 -q)
  [ -z "$ids" ] || docker inspect -f '{{.Name}} {{.Image}} {{index .Config.Labels "com.docker.compose.project"}}' $ids | awk '$3 != "artex-gateway" && $3 != "artex-filter" {print substr($1, 2), $2}'
}
foreign_artex() {  # 自己裝的 Artex 容器名稱,一行一個。有執行中的就只列執行中的
  local found
  found=$(others "" | while read -r name id; do if is_artex "$id"; then echo "$name"; fi; done)
  [ -n "$found" ] || found=$(others -a | while read -r name id; do if is_artex "$id"; then echo "$name"; fi; done)
  [ -z "$found" ] || echo "$found"
}

# 把新版規則放進 rules/。頁面上填的公司名稱會保留;規則本身被手動改過就不覆蓋,只提醒。要先建好 filter 映像
sync_rules() {
  local new=../rules-artex.toml cur=rules/rules-artex.toml base=rules/.shipped.toml
  mkdir -p rules
  if [ ! -f "$cur" ] || cmp -s "$cur" "$new"; then cp "$new" "$cur"; cp "$new" "$base"; rm -f "$cur.new"; return; fi
  if [ -f "$base" ] && cmp -s "$base" "$new"; then return; fi
  # 早期版本(只有網域規則)沒有留 .shipped.toml。內容沒動過就當成沒改過
  if [ ! -f "$base" ] && [ "$(cksum < "$cur" | cut -d' ' -f1)" = 3414253066 ]; then cp "$cur" "$base"; fi
  rm -f "$cur.new"
  local hosts=; ! grep -q '^detector = "hosts"' "$cur" || hosts=1
  if docker run --rm --network none -u "$(id -u):$(id -g)" -v "$PWD/rules:/rules" -v "$PWD/$new:/new.toml:ro" \
       artex-gateway/filter:local python -m gateway.edit /rules /new.toml 2>/dev/null; then
    cp "$new" "$base"; echo "規則已更新成新版,你填的公司名稱有保留"
    [ -z "$hosts" ] || echo "注意:新版預設不換網域代號,網域會原文送出。要繼續換請看 docs/hosts.md"
  else
    [ -f "$cur.new" ] || cp "$new" "$cur.new"
    echo "注意:規則檔有手動改過的地方(或不確定是哪一版),沒有自動更新,新規則還沒生效。"
    echo "  新版在 deploy/$cur.new,頁面上填的公司名稱已帶入。自己加的或改過的規則(包括 rules-hosts.toml 和它的清單)要先搬過去,再執行:"
    echo "  cd deploy && cp $cur.new $cur && cp $new $base"
  fi
}
