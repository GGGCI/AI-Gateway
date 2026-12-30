# AI gateway

OpenAI 相容的 gateway。送往雲端 GPU 前先把敏感值換成代號,回來再換回真實值,並附 log 介面。

要和 Artex 一起跑,直接看下面的「和 Artex 一起啟動」。以下是單獨跑 filter 的方式。

## 啟動

```bash
.venv/bin/python mock_gpu.py     # 沒有真的 GPU 時才需要
.venv/bin/python -m gateway      # 會印出 log 介面的網址
```

第一次啟動會產生 `config.toml`(含 key,權限 600)。接真的 GPU:改 `[upstream] base_url`,重啟。

重建環境:`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`

## Agent 設定

- Base URL:`http://127.0.0.1:8080/v1`
- API key:`config.toml` 的 `[agents]`
- 選用 header `X-Session-Id`:同一個 session 內,同一個值固定用同一個代號。沒帶也能用,每個 request 各自編號。

只支援 `/v1/chat/completions`(含串流和 tool call)和 `/v1/models`。

## 調 filter

改 `rules.toml`,存檔就生效,格式寫在檔案開頭。用介面的「測試 filter」試結果。

## 測試

```bash
.venv/bin/python -m unittest discover tests
```

## 限制

- 人名用 CKIP NER 模型在本機 CPU 判斷,會有漏抓,也會把歷史人物當人名。只抓中文人名,英文名抓不到。
- 地址只認台灣門牌格式。英文地址抓不到。
- 固定的內部名稱用 `terms` 列。
- Log(`data/log.db`)存的是替換後的內容,**規則沒抓到的值會以明文留在裡面**。
- 模型的回覆只還原代號,不做檢查。
- Tool allowlist、人工核准、Prompt Guard 2、Qwen3Guard 都還沒做。

## 人名模型

`models/` 約 110 MB,不進 git。要重建請看 `tools/build_ner.py`。
CKIP 模型是 GPL-3.0 授權,要對外散布這個專案前先確認。

## agentgateway(新的殼)

官方 v1.8.1,還沒加 filter。啟動:`agentgateway/start.sh`

- UI 和 log:http://127.0.0.1:15000/ui
- Agent 的 Base URL:`http://127.0.0.1:4000/v1`,key 在 `agentgateway/config.yaml`
- 接真的 GPU:改 `config.yaml` 最下面的 `baseUrl`

### 接 Artex

Artex 的「LLM 配置」頁這樣填(不用改 Artex 程式):

| 欄位 | 值 |
|---|---|
| 格式 | `openai`(`openai-responses` 經 gateway 串流會收到空回覆,`anthropic` 的 key 會被擋) |
| Base URL | `http://127.0.0.1:8080/v1`(filter,再由它轉給 agentgateway) |
| API key | `config.toml` 裡 `[agents]` 的 `artex` |
| Session header | `X-Session-Id`(log 可依 Artex 會話分組) |

- 每一個 LLM 配置(含備援)都要指到 filter,漏掉的會直連。
- Artex 用 Docker 跑的話,容器裡的 127.0.0.1 不是這台主機,`bindAddress` 和 Base URL 要另外調。
- 網路搜尋、MCP、通知、更新檢查不是 LLM 流量,不經過 gateway。

已知限制(v1.8.1 實測):內建 regex guard 不處理 tool call 參數和 tool 說明;串流回覆的 guard 只能放行或擋下,不能改寫。

### 和 Artex 一起啟動(deploy/)

需要 Docker 28 以上(含 Compose)和約 10 GB 空間。x86_64 和 arm64 都用同一個指令:

```
deploy/up.sh
```

第一次會自動產生 key、下載 Artex 原始碼(已經有就不下載)、建置映像並啟動全部容器。還沒填目標也能啟動,只是連不到任何主機。接著:

```
nano deploy/targets.txt    # 一行一個目標:IP、網段、網域,或「網域 IP」
deploy/up.sh               # 改過目標或 .env、重開機後都重跑這個
```

- 接真的 GPU:改 `config.yaml` 最下面的 `baseUrl`

### 接 Artex

Artex 的「LLM 配置」頁這樣填(不用改 Artex 程式):

| 欄位 | 值 |
|---|---|
| 格式 | `openai`(`openai-responses` 經 gateway 串流會收到空回覆,`anthropic` 的 key 會被擋) |
| Base URL | `http://127.0.0.1:8080/v1`(filter,再由它轉給 agentgateway) |
| API key | `config.toml` 裡 `[agents]` 的 `artex` |
| Session header | `X-Session-Id`(log 可依 Artex 會話分組) |

- 每一個 LLM 配置(含備援)都要指到 filter,漏掉的會直連。
- Artex 用 Docker 跑的話,容器裡的 127.0.0.1 不是這台主機,`bindAddress` 和 Base URL 要另外調。
- 網路搜尋、MCP、通知、更新檢查不是 LLM 流量,不經過 gateway。

已知限制(v1.8.1 實測):內建 regex guard 不處理 tool call 參數和 tool 說明;串流回覆的 guard 只能放行或擋下,不能改寫。

### 和 Artex 一起啟動(deploy/)

```
nano deploy/targets.txt    # 一行一個目標:IP、網段、網域,或「網域 IP」
deploy/up.sh               # 建置並啟動,不用 sudo。改過目標或 .env、重開機後都重跑這個
```

- 接真的 GPU:改 `deploy/.env` 的 `GPU_BASE_URL`、`GPU_MODEL`、`GPU_API_KEY`,再跑 `deploy/up.sh`。
- 防火牆在 `guard` 容器裡,Artex 共用它的網路但改不了規則,只連得到 filter、資料庫和目標。`up.sh` 會實際試連,不符就不啟動 Artex。guard 停掉時 Artex 會斷網。
- LLM 位址鎖在資料庫(`deploy/pg/init.sh`),在 Artex 介面改成別的位址會存檔失敗。
- DNS 只處理目標網域和它的子網域,其他一律拒絕,看 `docker compose logs dns`(在 `deploy/` 執行)。
- 停止:在 `deploy/` 執行 `docker compose --profile mock down`。資料會保留。
- 規則檔是 `deploy/rules/rules-artex.toml`。`deploy/run/` 有 key 和目標,真實網域對照表和 log 在 Docker volume 裡,都不要外傳。
- agentgateway 的 log 超過 300 MB 時,下次執行 `up.sh` 會換新檔,只留一份舊的。

限制:

- 被入侵的 Artex 仍可能把資料送給清單內的目標。一次只放一個客戶的目標。
- 沒有 nmap 的 SYN、UDP 掃描和作業系統辨識(`-sS`、`-sU`、`-O`)。
- 清單外的 IP 連不到,新找到的子網域如果在別的 IP 要先加進清單。不能把連不到當成目標沒開。

### 網域 filter

流程:Artex → filter(8080)→ agentgateway(4000)→ GPU。規則在 `rules-artex.toml`。

- `targets.txt` 裡的網域會先登記,少見的網域結尾、檔名裡的 `acme_com` 也認得。編碼過或拆開的仍然認不出來。
- `ebank.bank.com.tw` 會變成 `sXXXXXX.tXXXXXX.masked`(隨機碼),交給 Artex 前還原。IP、路徑、參數不動。
- 子網域裡的通用名稱保留原文:`vpn.acme.com` 變成 `vpn.tXXXXXX.masked`。清單是規則檔的 `keep`,整段都是清單裡的字才保留,`hr-portal` 這種會整段換掉。
- 只還原「這次 request 換過」的代號,其他任務的代號不會還原。
- Tool call 還原後仍有殘留代號時不會交給 Artex,會請模型重寫,最多 2 次,再不行就回 422。
- 回覆會收完整則才送出,所以 Artex 看不到逐字輸出;等待時每 10 秒送一次 keep-alive。
- 有換過網域時,system prompt 後面會加一段代號使用說明(`gateway/proxy.py` 的 `NOTE`)。
- 對照表在 `data/hosts.db`,是真實網域清單,不要外傳。
- 規則檔空白或拼錯時沿用上一版;啟動時就有錯則不啟動。
- 抓不到:base64 或壓縮過的內容、中文網域、公司名稱(用 `terms` 補)、不在 URL 裡又是少見 TLD 的主機名,以及第一次出現就寫成 `acme_com`、`acme.pl`、`xxx.cc` 這類的名稱。註冊網域大小寫混用時還原後變小寫;子網域照原樣。
- `FUZZ`、`$SUB` 這類掃描工具的佔位字會保留,不換成代號。
- 不用 Docker 時的啟動方式:`agentgateway/start.sh` 和 `.venv/bin/python -m gateway`,沒有真 GPU 時再加 `.venv/bin/python mock_gpu.py`。
