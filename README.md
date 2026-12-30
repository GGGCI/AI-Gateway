# Artex Filter

在 Artex 和 AI gateway 中間加一層 filter:**個資、帳密和 key 送到 GPU 前換成代號,回來再換回真實值。** 不用重裝或修改現有的 Artex。

```
Artex ──> filter ──> 原本的 AI gateway(LiteLLM)──> GPU
         換代號       用量、圖表照舊
```

例如 `api_key=0123456789abcdef0123`,GPU 看到的是 `api_key=<SECRET_1>`。模型寫出用到 `<SECRET_1>` 的指令時,Artex 拿到的是真實的 key,指令照樣能執行。

## 安裝

在跑 Artex 的那台電腦執行。需要 Docker(含 Compose)、`git` 和 GitHub 的 `gh`。Mac 用 Docker Desktop 也可以。

```
gh auth login
gh auth setup-git
git clone https://github.com/GGGCI/AI-Gateway.git
cd AI-Gateway/deploy
./up.sh
```

`up.sh` 偵測到已經有 Artex 時只會加裝 filter,**不會停止、重建或修改它**。看的是映像內容,改過 docker-compose 或映像名稱也認得。原本 AI gateway 的位址和 Docker 網路會自動帶入。

**最後一步要自己做**:把 Artex 的 `.env` 改成下面這行,再用原本的方式重新部署 Artex。

```
ARTEX_LLM_BASE_URL=http://artex-filter:8080/v1
```

- `OPENAI_API_KEY` 和模型名稱不用改。filter 直接轉送 Artex 帶的 key,自己不保存。
- 在 Artex「LLM 配置」頁存過設定的話以那頁為準,每一個配置的 Base URL 都要改。
- 重新部署會中斷進行中的任務。
- 格式要是 `openai`(Chat Completions)。`anthropic` 和 `openai-responses` 不支援。

這台沒有 Artex 時,`up.sh` 會裝整套,見 [docs/full-stack.md](docs/full-stack.md)。

## 確認有沒有生效

打開安裝時印出的 8081 網址(含 token,不要外傳),在 Artex 跑一個任務。**「GPU 往來」有出現紀錄,才代表有經過 filter。** 點進去看到的就是 GPU 實際收到的內容。

想先試規則,用「測試 filter」分頁貼上文字,不會送到 GPU。

## 會換什麼

全部寫在 `rules-artex.toml`,用 regular expression,有檢查碼的再驗一次,容易誤判的要有前後文才換。

| 分類 | 換什麼 | 怎麼判斷 |
|---|---|---|
| 個人資料 | 身分證、居留證(新舊式) | 格式 + 檢查碼 |
| | 員工編號 | `i` 加 5 個數字 |
| | Email | 整個換掉,含 `%40` 寫法 |
| | 台灣電話 | 手機、市話、`+886`、`0800`、分機。沒有分隔符號的市話要前面有「電話」、`tel` 這類字 |
| | 姓名、生日、護照、健保卡號、車牌 | 前面要有欄位名稱 |
| | 地址 | 要到路街或門牌,只有縣市區不換 |
| 金融 | 信用卡號 | 發卡開頭 + 檢查碼 |
| | 銀行帳號、統一編號 | 前後要有「帳號」、「統編」這類字,統編再驗檢查碼 |
| 帳密 | 密碼、連線字串裡的密碼、Basic 認證 | 欄位名稱。`admin`、`123456` 這類弱密碼不換,模型才看得出是弱密碼 |
| | Session / cookie、驗證碼、CVV | 欄位名稱 |
| | 密碼雜湊 | `/etc/shadow`、bcrypt、argon2、NTLM、NetNTLMv2 |
| key | 私鑰 | PEM 格式的內容 |
| | API key / token | AWS、GitHub、GitLab、OpenAI、Stripe、Slack、Google、Hugging Face、npm、SendGrid、JWT |
| | 欄位裡的 key | `api_key=`、`client_secret`、`Authorization: Bearer` 後面,16 字以上且含數字 |
| 選用 | 公司、專案名稱 | 在 8081 的「規則」分頁填 |

**不會換**:目標網域、IP、網址路徑、base64 之類編碼過的內容、沒有欄位名稱的姓名、單獨一段 MD5 或 SHA。

要加規則,編輯 `deploy/rules/rules-artex.toml`,存檔就生效,寫法見 `rules.toml` 開頭。要連網域一起換,見 [docs/hosts.md](docs/hosts.md)。

## 出錯時會怎樣

| 狀況 | 結果 |
|---|---|
| 檢查程式出錯,或啟動時規則檔就壞了 | **原文直接放行**,8081 的紀錄標示「沒檢查」 |
| 規則檔改到一半寫錯 | 沿用上一版規則,8081 上方顯示錯誤 |
| 模型把代號寫錯 | 要求重寫,最多 2 次,再不行就照原樣交給 Artex |
| 圖片等看不懂的內容 | 擋下,回 403 |
| filter 容器停掉 | Artex 連不到模型,重跑 `./up.sh` |

## 日常操作

在 `deploy/` 執行:

| 要做什麼 | 指令 |
|---|---|
| 更新 filter 和規則 | `git pull`,再 `./up.sh`。公司名稱會保留;手動改過的規則不會被覆蓋,會提醒你 |
| 改上游位址或網路 | 改 `filter.env`,再 `./up.sh` |
| 看錯誤訊息 | `docker logs artex-filter` |
| 移除 | 先把 Artex 的 `ARTEX_LLM_BASE_URL` 改回原本的位址,再 `docker rm -f artex-filter` |

## 和 LiteLLM guardrail 一起用

- filter 在前面,所以它的 `dlp` 檢查到的是代號,不會因為身分證或 key 擋下請求。它可以當第二層檢查。
- 用量、成本和 Grafana 不受影響。

## 限制

- **沒有防火牆**:有人把 Artex 的 LLM 位址改掉,或 Artex 執行的指令自己連出去,就不會經過 filter。要擋這個得用整套安裝。
- 認不出沒有固定格式、前面也沒有欄位名稱的 key。
- JWT 換成代號後,模型看不到裡面的欄位,要用指令解開才能分析。
- 回覆會收完整則才送出,Artex 看不到逐字輸出。
- `deploy/filter.env`、`deploy/run/` 有登入 token,不要外傳。

## 開發

測試:`.venv/bin/python -m unittest discover tests`(人名規則的測試需要模型,見 [docs/standalone.md](docs/standalone.md))。
