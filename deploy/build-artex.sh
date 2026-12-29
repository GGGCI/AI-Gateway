#!/bin/bash
# 從原始碼編譯 Artex 並包成映像。在暫存資料夾進行,不改動原始碼。
set -euo pipefail
SRC=$(cd "$1" && pwd)
cd "$(dirname "$0")"
umask 022
free=$(df --output=avail -BM . | tail -1 | tr -dc 0-9)
[ "$free" -ge 4500 ] || { echo "磁碟只剩 ${free} MB,建置 Artex 至少要 4500 MB"; exit 1; }
B=$PWD/.build
rm -rf "$B"; mkdir "$B"
trap 'rm -rf "$B"' EXIT
tar -C "$SRC" --exclude=.git --exclude=node_modules --exclude=./data --exclude=.env --exclude=./config.json -cf - . | tar -C "$B" -xf -

echo "== 1/3 前端"
node_run() {
  if command -v node >/dev/null && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 20 ]; then
    (cd "$B/web" && npm_config_cache="$B/.npm" NEXT_TELEMETRY_DISABLED=1 sh -c "$1")
  else
    docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -e npm_config_cache=/w/.npm -e NEXT_TELEMETRY_DISABLED=1 \
      -v "$B:/w" -w /w/web node:20-alpine sh -c "$1"
  fi
}
node_run "npm ci --no-audit --no-fund && npm run build:static"
mkdir -p "$B/server/webui"; rm -rf "$B/server/webui/dist"; cp -r "$B/web/out" "$B/server/webui/dist"
rm -rf "$B/web" "$B/.npm"

echo "== 2/3 後端"
go_build='CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags "-s -w" -tags embedui -o dist/amd64/artex ./cmd/artex'
if command -v go >/dev/null; then
  (cd "$B" && sh -c "$go_build")
else
  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -e GOCACHE=/tmp/c -e GOPATH=/tmp/go -v "$B:/w" -w /w golang:1.26 sh -c "$go_build"
fi

echo "== 3/3 映像(含 Chromium、nmap,第一次要下載較久)"
docker build --build-arg TARGETARCH=amd64 -t artex-gateway/artex:local "$B"
