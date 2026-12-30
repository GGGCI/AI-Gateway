# 整套安裝:Artex + 防火牆 + filter + agentgateway

這台還沒有 Artex,或需要防止 Artex 繞過 filter 時用。需要 Docker 28 以上和約 10 GB 空間。

```
Artex ──> filter ──> agentgateway ──> 雲端 GPU
  └──> 測試目標(只有 targets.txt 裡的)
```

```
deploy/up.sh --all
```

會產生 key、準備 Artex、建置並啟動。一開始接的是**假 GPU**,只能確認流程。Artex 裝過就不重裝:先找 `up.sh` 建過的映像,再找這台其他的 Artex 映像(看內容判斷,改過名稱也認得),都沒有才用原始碼建置或下載。沿用別的映像時,舊的任務、設定和 docker-compose 的改動不會帶過來,而且那一套要先停掉。

## 設定

以下都在 `deploy/`,改完重跑 `./up.sh`。

**測試目標** `targets.txt`,一行一個:

```
203.0.113.7
198.51.100.0/24
portal.example.com
intranet.example.com 203.0.113.8
```

最後一種是內部網域,直接指定 IP,不會拿去問外面的 DNS。

**真的 GPU** `.env`:

```
GPU_BASE_URL=https://你的vLLM網址/v1
GPU_MODEL=模型名稱
GPU_API_KEY=vLLM 的 key,沒有就留空
```

網址要用 HTTPS 或走 VPN。網域、路徑和沒被規則認出的內容仍是原文。

## 頁面

| 頁面 | 網址 |
|---|---|
| Artex | http://127.0.0.1:8787 ,第一次會要求設定管理員密碼 |
| filter | `up.sh` 最後印出的 8081 網址 |
| agentgateway | http://127.0.0.1:15000/ui |

在 Artex 選「任务」→「新建任务」,填「描述」和「目标」。目標要在 `targets.txt` 裡,否則連不到。

## 日常操作

| 要做什麼 | 指令(在 `deploy/` 執行) |
|---|---|
| 改過目標或 `.env`、重開機後 | `./up.sh`(可能會重啟 Artex,任務進行中不要跑) |
| 停止,資料保留 | `docker compose --profile mock down` |
| 更新 Artex | 在 `Artex` 資料夾 `git pull`,再 `./up.sh --rebuild`。頁面上的一鍵更新不能用 |
| 看哪些網域被拒絕查詢 | `docker compose logs dns` |

## 限制

- 被入侵的 Artex 仍可能把資料送給清單內的目標。一次只放一個客戶的目標。
- 清單外的 IP 一律連不到,不能當成目標沒開。
- nmap 的 `-sS`、`-sU`、`-O` 不能用,`-sT` 可以。
- 存 LLM 配置時,位址只能是 `http://172.31.253.11:8080/v1`,代理要留空。

## 容器

| 容器 | 用途 |
|---|---|
| artex、postgres | Artex 和它的資料庫。LLM 位址鎖在資料庫裡 |
| guard | Artex 的防火牆。停掉時 Artex 會斷網 |
| dns | 只查目標網域 |
| filter | 換代號和還原 |
| agentgateway | 記 log、保管 GPU key。log 超過 300 MB 會在下次啟動時換新檔,只留一份舊的 |
| mock-gpu | 假 GPU,接上真的就不會啟動 |
