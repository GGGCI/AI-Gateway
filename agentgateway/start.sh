#!/bin/sh
# 啟動 agentgateway。UI:http://127.0.0.1:15000/ui
cd "$(dirname "$0")" && umask 077 && exec ./bin/agentgateway -f config.yaml
