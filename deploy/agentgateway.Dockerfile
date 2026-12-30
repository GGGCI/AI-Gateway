FROM python:3.12-slim-bookworm
COPY fetch.py /tmp/fetch.py
# 1777:volume 第一次建立時會沿用這個權限,一般使用者才寫得進去
RUN python /tmp/fetch.py && mkdir -m 1777 /data
# 每次請求的完整內容都會記下來。啟動時超過 300 MB 就換新的,只留一份舊的
CMD ["sh", "-c", "cd /data; if [ -f agentgateway.db ] && [ $(wc -c < agentgateway.db) -gt 300000000 ]; then for x in '' -wal -shm; do rm -f agentgateway.db.old$x; [ ! -f agentgateway.db$x ] || mv agentgateway.db$x agentgateway.db.old$x; done; fi; exec agentgateway -f /etc/agentgateway.yaml"]
