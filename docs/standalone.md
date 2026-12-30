# 不用 Docker,單獨執行 filter

一般情況請用 `deploy/up.sh`(見 README)。這份是開發和調整個資規則時用的,**沒有防火牆,擋不住 Artex 繞過 filter**。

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

## agentgateway

官方 v1.8.1。執行檔要自己下載到 `agentgateway/bin/`,`config.yaml` 含 key,不在 git 裡。啟動:`agentgateway/start.sh`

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

- 不用 Docker 時的啟動方式:`agentgateway/start.sh` 和 `.venv/bin/python -m gateway`,沒有真 GPU 時再加 `.venv/bin/python mock_gpu.py`。
