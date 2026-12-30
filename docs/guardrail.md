# 實作規格:dlp 從阻擋改成去識別化

讀者:在這個 LiteLLM gateway 專案裡工作的 Claude Code。這份文件可以單獨使用,不需要其他專案。範例都是假資料。

## 1. 任務

目前 `dlp` 抓到機敏資料會阻擋(HTTP 400),並寫進 `artex_guardrail_events` 給 Grafana 看。**改成:抓到就換成代號(例如 `<TW_ID_1>`)再送給模型,回覆時換回真實值,Grafana 紀錄照樣保留。**

```
Artex ──真實值──> LiteLLM ──遮蔽──> 代號 ──> AWS Bedrock
Artex <──真實值── LiteLLM <──還原── 代號 <── AWS Bedrock
                     └─ artex_guardrail_events(只有代號和類別)──> Grafana
```

不能阻擋的原因:Artex 做滲透測試,本來就會挖到帳密和個資,而且每次呼叫都重送整段對話。出現過一次就阻擋的話,後面每次都會被擋,任務會卡死。

**前提:只有 `/v1/chat/completions` 會遮蔽。** `/v1/messages`、`/v1/responses`、`/v1/completions` 和 pass-through 路徑目前不會,**真實值會直接送到 AWS**,只留下 `unchecked` 事件,pass-through 甚至不一定有。建議用 LiteLLM virtual key 的 `allowed_routes`,讓 Artex 的 key 只能呼叫 `/chat/completions`、`/v1/chat/completions` 和查詢模型的路徑([文件](https://docs.litellm.ai/docs/proxy/virtual_keys))。先確認 Artex 實際用哪些路徑,再請使用者決定。

完成的標準:

1. `dlp` 命中時不再回 400,任何 `dlp` 命中都不能阻擋。其他 rail 的行為不變。
2. Bedrock 收到的內容只有代號,Artex 收到的是真實值,串流和 tool call 也一樣。
3. 每個新出現的值寫一筆 `masked` 事件,重送的歷史不重複記。
4. 資料表和 log 裡都沒有真實值。
5. 第 9 節的測試全部通過。

## 2. 現有專案:先讀再改

以下來自使用者提供的說明,**寫這份文件時沒有看過程式碼。跟實際程式不同時,以程式為準**,並告訴使用者哪裡不同。

| 項目 | 說明 |
|---|---|
| `guardrail/artex_guardrail.py` | LiteLLM callback |
| `guardrail-svc/app.py` | 檢查服務,HTTP `/scan`,使用 Presidio |
| `GUARDRAIL_MODE`、`GUARDRAIL_ENFORCE_RAILS` | 警示或阻擋;列在後者的 rail 會阻擋 |
| `PRESIDIO_BLOCK_ENTITIES` | Presidio 會阻擋的類別 |
| `artex_guardrail_events` | 事件表,已知欄位 `ts`、`stage`、`rail`、`severity`、`sample` |
| 出錯時 | fail-open,放行 |

動手前先確認:

- [ ] 讀完上面兩個檔案、LiteLLM 的 `config.yaml`、compose 檔和 `.env.example`。不要印出 `.env` 裡的值。
- [ ] 安裝的 LiteLLM 版本,以及 callback 繼承的是 `CustomLogger` 還是 `CustomGuardrail`、設定了哪些 `mode`。
- [ ] `artex_guardrail_events` 的實際欄位和限制,以及 Grafana 每個 panel 的 SQL。
- [ ] Artex 呼叫哪個路徑,是不是 `/v1/chat/completions`。

**遮蔽放在 callback,不要放在 `guardrail-svc`。** 還原需要對照表,而對照表就是真實值。放在 callback 裡,它只存在同一個 process 的記憶體;放在 `guardrail-svc` 就要用 HTTP 來回傳,多一個外洩和出錯的地方。串流還原也必須在 callback 做。`guardrail-svc` 繼續負責其他 rail。

## 3. 代號

格式:`<類別_編號>`,regex 是 `<[A-Z][A-Z0-9_]*_\d+>`。

用英文不用中文(`<身分證字號01>`),因為中文放進 JSON 或網址可能變成 `\u8eab…`、`%E8…`,還原容易失敗。編號不補零,就沒有位數不夠的問題。

| 代號 | 中文 | 代號 | 中文 |
|---|---|---|---|
| `TW_ID` | 身分證 / 居留證 | `PASSWORD` | 密碼 |
| `EMP_ID` | 員工編號 | `URL_PASSWORD` | 連線字串密碼 |
| `EMAIL` | Email | `SESSION` | Session / cookie |
| `PHONE` | 電話 | `OTP` | 驗證碼 / OTP / CVV |
| `PERSON` | 姓名 | `PASS_HASH` | 密碼雜湊 |
| `BIRTHDAY` | 生日 | `PRIVATE_KEY` | 私鑰 |
| `ADDRESS` | 地址 | `API_KEY` | API key / token |
| `PASSPORT` | 護照 / 健保卡號 | `SECRET` | 欄位裡的 key |
| `PLATE` | 車牌 | `CARD` | 信用卡號 |
| `TAX_ID` | 統一編號 | `BANK_ACCOUNT` | 銀行帳號 |
| `ORG` | 公司、專案名稱(選用) | | |

規則:

- **範圍**:每個 request 一張對照表,用完就丟。對話每次都完整重送,同一個值會拿到一樣的編號;歷史被刪減時,編號可能改變。一般情況不影響還原,因為整段對話會一起重新編號。**例外是開了 thinking**:附簽章的思考內容不能改,裡面的舊編號在歷史刪減後可能指到另一個值,模型照抄就會用錯。用 thinking 時不要刪減歷史,或把舊的思考內容一起刪掉。
- **編號**:每個類別從 1 開始。同一個值用同一個代號。寫法不同算不同的值,才能一字不差還原:
  `A123456789 和 A123456789 和 B123456780` → `<TW_ID_1> 和 <TW_ID_1> 和 <TW_ID_2>`、`0912345678 0912-345-678` → `<PHONE_1> <PHONE_2>`
- **撞號**:原文本來就有 `<TW_ID_1>` 這種字串時跳過那個編號,也不還原它。
- **還原**:只還原這個 request 發過的代號。模型改寫成 `%3CTW_ID_1%3E`、`<tw_id_1>`、`&lt;TW_ID_1&gt;`、`\u003cTW_ID_1\u003e` 也認得。
- **認不出來的**(`<TW_ID_01>`、沒發過的編號、少了括號):照原樣交出去。在 tool call 裡發現前兩種時寫一筆 `unresolved` 事件。

## 4. 規則和程式

| 代號 | 怎麼判斷 | 原文 → 模型看到 | 抓不到 |
|---|---|---|---|
| `TW_ID` | 格式 + 檢查碼,含新舊式居留證 | `身分證 A123456789` → `身分證 <TW_ID_1>` | 檢查碼不對的 |
| `EMP_ID` | `i` + 剛好 5 個數字 | `員編 i12345` → `員編 <EMP_ID_1>` | 其他格式的員編 |
| `EMAIL` | 格式,含 `%40` | `寄給 amy.lin@corp.example.com` → `寄給 <EMAIL_1>` | `git@主機` 刻意不換 |
| `PHONE` | 區碼 + 長度,含手機、`+886`、分機 | `電話 (02)2345-6789#123` → `電話 <PHONE_1>` | 沒有分隔符號、前面也沒有「電話」的市話 |
| `PERSON` | 前面要有「姓名」、`user_name` 這類欄位 | `姓名:王小明,之後王小明登入` → `姓名:<PERSON_1>,之後<PERSON_1>登入` | 只在內文出現的姓名 |
| `BIRTHDAY` | 前面要有「生日」、`dob` | `生日:78年5月6日` → `生日:<BIRTHDAY_1>` | 沒有欄位名稱的日期 |
| `ADDRESS` | 要到路街或門牌 | `台北市信義區松仁路100號5樓` → `<ADDRESS_1>` | 英文地址 |
| `PASSPORT` | 前面要有「護照」、「健保」 | `護照號碼 312345678` → `護照號碼 <PASSPORT_1>` | 單獨一串數字 |
| `PLATE` | 前面要有「車牌」、「車號」 | `車牌:ABC-1234` → `車牌:<PLATE_1>` | 沒有欄位名稱的 |
| `CARD` | 發卡開頭 + 長度 + Luhn | `4111-1111-1111-1111` → `<CARD_1>` | 已遮一半的卡號 |
| `BANK_ACCOUNT` | 前面要有「帳號」、`account_no`,10 到 16 碼 | `帳號:012-34-567890-1` → `帳號:<BANK_ACCOUNT_1>` | 沒有欄位名稱的 |
| `TAX_ID` | 檢查碼 + 前後 20 字內有「統編」 | `統編 04595257` → `統編 <TAX_ID_1>` | 附近沒有「統編」的 |
| `PASSWORD` | 欄位名稱、Basic 認證、`mysql -p` 這類指令 | `DB_PASS=Zx9cvb!` → `DB_PASS=<PASSWORD_1>` | 沒有欄位名稱的。`password=admin` 這類弱密碼刻意不換 |
| `URL_PASSWORD` | `://帳號:密碼@主機`,只換密碼 | `mysql://app:P@ss1@10.0.0.5/db` → `mysql://app:<URL_PASSWORD_1>@10.0.0.5/db` | |
| `SESSION` | 常見 cookie 名稱,12 字以上且含數字 | `Cookie: JSESSIONID=0A1B2C3D4E5F6071` → `Cookie: JSESSIONID=<SESSION_1>` | 自訂名稱的 cookie |
| `OTP` | 前面要有 `OTP`、「驗證碼」、`CVV` | `OTP: 834512` → `OTP: <OTP_1>` | 單獨一串數字 |
| `PASS_HASH` | `$6$`、bcrypt、argon2、NTLM 的格式 | `root:$6$abcdefgh$1234567890abcdefghijABCDEFGHIJ:19000` → `root:<PASS_HASH_1>:19000` | 單獨的 MD5、SHA,跟檔案雜湊分不出來 |
| `PRIVATE_KEY` | PEM 開頭 + 金鑰本體 | 頭尾保留,本體變成 `<PRIVATE_KEY_1>` | 不是 PEM 的 |
| `API_KEY` | AWS、GitHub、GitLab、OpenAI、Slack、Google、JWT 等固定開頭 | `AKIAABCDEFGH12345678` → `<API_KEY_1>` | 其他廠商的 |
| `SECRET` | `api_key=`、`token=`、`Bearer`,16 字以上且含數字 | `api_key=0123456789abcdef0123` → `api_key=<SECRET_1>` | 太短或沒有欄位名稱的 |

目標網域、IP、URL 路徑刻意不換,Artex 需要看到目標。

另外抓不到或不處理:

- base64 或加密過的內容、圖片裡的字、被拆開的值。圖片目前放行,記一筆 `unchecked`。
- 網址編碼的中文姓名,例如 `姓名=%E7%8E%8B%E5%B0%8F%E6%98%8E`。
- 物件格式的 tool 參數(Anthropic 的 `tool_use.input`):欄位名稱不當前後文,所以 `{"password": "…"}` 抓不到,有固定格式的(身分證、Email)仍然會換。OpenAI 格式的 `arguments` 是 JSON 字串,沒有這個問題。
- request 物件裡名稱是 `id`、`type`、`role`、`tool_call_id`、`tool_choice`、`finish_reason` 的欄位值,以及欄位名稱本身。這是為了不破壞 API 格式。JSON 字串裡的不受影響。
- 附簽章的思考內容(`thinking_blocks`,或 `type` 是 `thinking`、`redacted_thinking` 的物件)整段不動。
- `user` 是給供應商追蹤用的,另外處理:含機敏資料時整個拿掉,不送出去。**LiteLLM 自己的紀錄仍會有原本的值**(`user_api_key_end_user_id`),所以 Artex 不要在 `user` 放個資。

### `guardrail/pii_mask.py`

完整程式,可以直接貼上。只用標準函式庫,跟模型供應商無關。實作時注意這幾點,改程式也要保留:

- **看不見的字元比對時當成不存在**(保留 tab、換行、CR、ESC,`\0` 當成空白),結果從原文切。程式內部用 `\x02` 標記 JSON 欄位值的頭尾,不處理的話,有人在內容裡塞一個 `\x02` 就能讓欄位規則失效。
- **錯誤限制在單一字串**。一個字串檢查失敗,只有它照原樣送,其他的照常遮蔽。
- **走訪 request 不能用遞迴**,不然很深的巢狀內容會讓整個檢查失效。
- **重疊的命中合併成一段**,不能露出沒蓋到的尾巴。
- 跑兩次。第一次認出 `姓名:王小明` 之後,第二次把其他地方單獨出現的「王小明」也換掉。

```python
"""機敏資料遮蔽與還原。只用標準函式庫,Python 3.11 以上。"""
import bisect
import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote

# 地址規則重複用到的片段,在 _build() 展開。順序不能改:前面的會用到後面的
_PARTS = {
    "FLOOR": r"(?:[ ,、]?(?:地下[ ]?)?(?:<<NUM>>|B[0-9])[ ]?(?:樓|[Ff](?![A-Za-z]))(?:[-之]<<NUM>>)?)?(?:[ ,、]?[A-Z]?<<NUM>>室)?",
    "DOOR": r"<<NUM>>(?:[-之]<<NUM>>)?號(?:之<<NUM>>)?",
    "ROAD": r"<<HAN>>{1,5}(?:(?<![網線迴電])路|街|大道)[ ]?(?:<<NUM>>段[ ]?)?",
    "ZIP": r"(?:[0-9]{3,6}[ ]?)?(?:[台臺]灣(?:省)?[ ]?)?",
    "CITY": r"(?:[台臺][北中南東]|新北|桃園|高雄|基隆|新竹|嘉義|苗栗|彰化|南投|雲林|屏東|宜蘭|花蓮|澎湖|金門|連江)[市縣]?[ ]?",
    "HAN": r"(?:(?![在到於是住寄去從往的址])[一-鿿])",
    "NUM": r"(?:[0-9]+|[〇零一二三四五六七八九十百]+)",
}

# (類別, 中文名稱, regex)。(?x) 開頭的:空白和換行不算,# 後面是註解
_PATTERNS = [
    ("TW_ID", "身分證 / 居留證", r'''(?i)(?:(?<![A-Z0-9])|(?<=\\[nrt])|(?<=%[0-9A-F]{2}))[A-Z][1289A-D]\d{8}(?![A-Z0-9])'''),
    ("EMAIL", "Email", r'''(?xi)://[^\s/@]{0,200}@|(?<![A-Z0-9._+-])(?!git@)(?P<value>[A-Z0-9._+-]{1,64}(?:@|%40)(?:[A-Z0-9-]{1,63}\.){1,8}(?!(?:png|jpe?g|gif|svg|webp|js|ts|css|json|html?|txt|ya?ml|xml|java|rb|php|conf|log)(?![A-Z0-9]))[A-Z]{2,24})(?![A-Z0-9])'''),
    ("EMP_ID", "員工編號", r'''(?i)(?:(?<![A-Z0-9])|(?<=\\[nrt])|(?<=%[0-9A-F]{2}))i\d{5}(?![A-Z0-9])'''),
    ("PHONE", "電話", r'''(?xi)
(?:(?P<ctx>(?:電話|手機|傳真|市話|聯絡|tel|phone|mobile|fax)(?:號碼|_?no|_?number)?\\*["'\x02]?[ ]?[.:=是為]{0,2}[ ]?\\*["'\x02]?(?=0[2-8][0-9]{7,8}(?![0-9])))
|(?:(?<![A-Z0-9.])|(?<=[^0-9]\.)|(?<=\\[nrt])|(?<=%[0-9A-F]{2})))
(?P<value>(?:
 (?:(?:\+|%2B|(?<![0-9])00|(?<![0-9]))886[ -]?(?:\(0\)|0)?[ -]?9|09)[0-9]{2}[ -]?[0-9]{3}[ -]?[0-9]{3}
|(?:\(?0|(?:\+|%2B)886[ -]?(?:\(0\))?)(?:
   2(?:\)[ -]?|[ -])[0-9]{4}[ -]?[0-9]{4}
  |4(?:\)[ -]?|[ -])[0-9]{3,4}[ -]?[0-9]{4}
  |[35-8](?:\)[ -]?|[ -])[0-9]{3}[ -]?[0-9]{4}
  |(?:37|49|82|89)(?:\)[ -]?|[ -])[0-9]{3}[ -]?[0-9]{3,4}
  |8[23]6(?:\)[ -]?|[ -])[0-9]{5}
  |80[09][ -]?[0-9]{3}[ -]?[0-9]{3})
|(?:\+|%2B)886[2-8][0-9]{7,8}
|(?(ctx)0[2-8][0-9]{7,8}|(?!))
)(?:[ ]?(?:\#|分機|轉|ext\.?)[ ]?[0-9]{1,6})?)(?![A-Z0-9])'''),
    ("PRIVATE_KEY", "私鑰", r'''(?x)-----BEGIN[ +]{1,3}[A-Z0-9 +]{0,30}PRIVATE[ +]{1,3}KEY(?:[ +]{1,3}BLOCK)?-----
(?P<value>(?:(?!-----BEGIN)[\s\S]){40,8000}?(?=-----END[ +])
|(?:\s*[A-Za-z0-9+/=]{40,}+)+)'''),
    ("API_KEY", "API key / token", r'''(?x)(?<![A-Za-z0-9])(?:
A[KS]IA[0-9A-Z]{16}
|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,}|glpat-[A-Za-z0-9_-]{20,}
|sk-[A-Za-z0-9_-]{20,}|[srp]k_(?:live|test)_[A-Za-z0-9]{16,}
|xox[abeoprs]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{35}|ya29\.[A-Za-z0-9_-]{20,}
|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{36,}|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}
|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)'''),
    ("SECRET", "欄位裡的 key", r'''(?xi)(?:
(?:(?:api|access|account|private|signing|encryption|client|master|auth|subscription|secret|session|app|functions)(?:[_-]?access)?[_-]?key(?:_base)?|secret|token)\\*["'\x02]?\]?[ \t]{0,20}(?:=>|:=|[:=]|是|為)[ \t]{0,20}(?:bearer[ ]+)?
|--(?:api-key|token|secret)[ ]+
|<[A-Z0-9_:-]{0,30}(?:key|secret|token)>
|(?<![A-Z])(?:bearer|apikey)[ ]+
)\\*["'\x02]?(?![A-Z_][A-Z0-9_.]*\()(?P<value>(?=[^\s"',;&<>]{0,200}[0-9])(?:[A-Za-z0-9+/_=.%~-]|\\/){15,}[A-Za-z0-9+/_=%~-])'''),
    ("PASSWORD", "密碼", r'''(?xi)(?:
(?:password|passwd|passphrase|passcode|pwd|(?<![A-Z])pass)[0-9]?\\*["'\x02]?\]?[ \t]{0,20}(?:=>|:=|[:=]|是|為)[ \t]{0,20}
|(?:密[碼码]|口令)[ ]?\\*["'\x02]?\]?[ \t]{0,20}(?:=>|:=|[:=]|是|為)[ \t]{0,20}
|define\([ ]?["'][A-Z_]{0,40}PASS(?:WORD)?["'][ ]?,[ ]?
|<(?:[A-Z0-9_]{1,20}:)?[A-Z0-9_]{0,20}(?:password|passwd|pwd)>
|["'][A-Z0-9_]{0,20}(?:password|passwd|pwd)\\*["'](?:[^<>\n]{0,80}[ ]value=|[ \r]*\n[ \r]*\n[ \r]*)
|--password[ =]
|sshpass[ ]+-p[ ]?|(?<![A-Z])mysql(?:dump|admin)?[ ](?:[^\n|;&]{0,120}?[ ])?-(?-i:p)(?![0-9]{1,5}:[0-9]{1,5}(?![^\s]))
|(?<![A-Z0-9-])(?:-u|--user)[ ]+["']?[^\s:"'/]{1,64}:(?![0-9]{1,5}(?![^\s/"',;|)&?`]))
|\[\+\][ ][^\n]{0,80}?[A-Z0-9_.-]{1,40}\\[A-Z0-9_.$-]{1,40}:
|authorization\\*["'\x02]?\]?[ \t]{0,20}(?:=>|:=|[:=]|是|為)[ \t]{0,20}basic[ ]+
|(?<![A-Z0-9-])-Password[ ]+(?=["']|[^\s]{0,60}[0-9!@#$%&*])|IDENTIFIED[ ](?:WITH[ ][^\s]{1,40}[ ])?BY[ ]+(?:PASSWORD[ ]+)?(?=\\*["'])|(?<![A-Z])requirepass[ ]+|net[ ]user[ ][^\s/]{1,40}[ ](?=[^\s/]+[ ]/add)
|(?<![A-Z])(?:hydra|nxc|netexec|crackmapexec|cme|evil-winrm|medusa)[ ][^\n|;&]{0,160}?[ ]-(?-i:p)[ ](?![^\s]{1,200}\.(?:txt|lst)(?![^\s]))
|DefaultPassword[ ]+REG_SZ[ ]+
)(?P<q>\\*["']|\x02)?
(?!(?:admin|administrator|root|test|guest|user|password|passwd|pass|1234|12345|123456|12345678|123456789|qwerty|changeme
|null|none|nil|true|false|undefined|string|str|text|required|hidden|value|input|varchar|char|field|files|compat|enter|your|new|old|current
|incorrect|invalid|wrong|expired|fuzz|fuz2z|secretstr|(?-i:test_[a-z_]*))(?![^\s"',;&<>)\\\x02]))
(?![$<{*(\[%^]|\.{0,2}/|(?:args|self|process|os|config|settings|env|request|req|params|options|opts|cfg|ctx|this|app|user|data|form|body|payload|account|creds|credentials)\.(?-i:env\.[A-Z_]+|[a-z][a-zA-Z_]*|[A-Z_]+)(?:\.[A-Z_]{1,40}){0,5}(?:[(\[][^\s]{0,200})?(?![^\s"',;)\\\x02])|[A-Z_][A-Z0-9_]*(?:\.[A-Z_][A-Z0-9_.]*[(\[]|\(|\[))
(?P<value>(?(q)(?!\s)(?:(?!(?P=q))[^\n]){4,256}(?=(?P=q))|[^\s"',;&<>\\，。；、\x02]{4,128}))'''),
    ("URL_PASSWORD", "連線字串密碼", r'''(?x)(?:://[^\s/:@"'<>]{0,64}|(?<![A-Za-z0-9/])[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.$-]{1,64}):(?![$<{*%]|[0-9]{1,5}@)(?P<value>[^\s/"'<>]{1,128})@(?=[A-Za-z0-9\[])(?!sha256:)'''),
    ("SESSION", "Session / cookie", r'''(?xi)(?<![A-Z0-9])(?:
JSESSIONID|PHPSESSID|ASP\.NET_SessionId|ASPSESSIONID[A-Z]{8}|\.ASPXAUTH|\.AspNetCore\.[A-Z.]{3,40}|connect\.sid|laravel_session|ci_session
|session(?:[_.]?id)?|sess(?:id)?|sid|auth|remember_?(?:me|token)[A-Z0-9_]{0,60}|csrf_?token|XSRF-TOKEN|cf_clearance|LtpaToken2?|wordpress_(?:logged_in|sec)_[a-f0-9]{8,40}
)\\*["'\x02]?[ ]?[=:][ ]?\\*["'\x02]?(?!S-1-|(?:oauth2?(?:-[A-Z]{1,30}){0,5}|[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9:.Z+-]{0,30})?)(?![^\s"',;&<>\\\x02]))(?P<value>(?=[^\s"',;&<>\\]{0,200}[0-9])[^\s"',;&<>\\\x02]{12,4096})'''),
    ("PASS_HASH", "密碼雜湊", r'''(?x)(?:(?P<ctx>(?i:NTLM[ ]*:[ ]*|-?-hashes[ ]+["']?:?|[ ]-H[ ]+["']?)(?=[0-9A-Fa-f]{32}(?![0-9A-Fa-f:])))|(?<![0-9A-Fa-f]))(?P<value>
\$(?:1|2[abxy]?|5|6|7|y|apr1|argon2(?:id|i|d)?)\$[A-Za-z0-9./$=,+-]{20,400}
|\{S?SHA(?:256|512)?\}[A-Za-z0-9+/=]{20,200}
|(?:[0-9A-Fa-f]{32}:[0-9A-Fa-f]{32}|[0-9A-Fa-f]{16}:[0-9A-Fa-f]{32}:[0-9A-Fa-f]{60,2000})(?![0-9A-Fa-f])
|(?(ctx)[0-9A-Fa-f]{32}|(?!)))'''),
    ("OTP", "驗證碼 / OTP / CVV", r'''(?i)(?<![A-Z])(?:otp|cvv2?|cvc2?|pin_?code|驗證碼|動態密碼|安全碼|末三碼)\\*["'\x02]?[ ]?(?:[:=]|是|為)[ ]?\\*["'\x02]?(?P<value>[0-9]{3,8})(?![0-9])'''),
    ("CARD", "信用卡號", r'''(?x)(?<![A-Za-z0-9.])(?:
(?:4[0-9]{3}|5[1-5][0-9]{2}|2[2-7][0-9]{2}|35[2-8][0-9]|6(?:011|5[0-9]{2}|2[0-9]{2}))(?:([ -]?)[0-9]{4}\1[0-9]{4}\1[0-9]{4})
|3[47][0-9]{2}[ -]?[0-9]{6}[ -]?[0-9]{5})(?![A-Za-z0-9])'''),
    ("BANK_ACCOUNT", "銀行帳號", r'''(?i)(?:帳[號戶]|賬號|戶頭|(?<![A-Z])(?:bank_?)?(?:account|acct|acc)(?:_?(?:no|number|num))?|轉[入出])\\*["'\x02]?[ ]?(?:[:=]|是|為)?[ ]?\\*["'\x02]?(?:[((]?[0-9]{3}[))][ ]?)?(?P<value>[0-9](?:-?[0-9]){9,15})(?![0-9])'''),
    ("TAX_ID", "統一編號", r'''(?<![A-Za-z0-9])[0-9]{8}(?![A-Za-z0-9])'''),
    ("PERSON", "姓名", r'''(?xi)(?:
(?:姓名|戶名|客戶名稱|持卡人|聯絡人|負責人|承辦人|收件人|申請人|被保險人|(?<![A-Z])(?:cust(?:omer)?_?|user_?|real_?|full_?|emp_?)name)\\*["'\x02]?[ ]?(?:[:=]|是|為)[ ]?\\*["'\x02]?
(?P<value>[一-鿿]{2,4}(?![一-鿿])|(?<=[名人][:=])[A-Z][a-z]+(?:[ -][A-Z][a-z]+){1,2}))'''),
    ("BIRTHDAY", "生日", r'''(?xi)(?:生日|出生(?:年月日|日期)?|(?<![A-Z])(?:birth_?(?:day|date)?|dob|date_of_birth))\\*["'\x02]?[ ]?(?:[:=]|是|為)?[ ]?\\*["'\x02]?
(?P<value>(?:民國[ ]?)?[0-9]{2,4}[ ]?[年/.-][ ]?[0-9]{1,2}[ ]?[月/.-][ ]?[0-9]{1,2}[ ]?日?|(?:19|20)[0-9]{6}|[01]?[0-9]{6})(?![0-9])'''),
    ("PASSPORT", "護照 / 健保卡號", r'''(?i)(?:護照(?:號碼)?|passport(?:_?(?:no|number))?|健保卡?(?:號|卡號|號碼)?|nhi_?(?:no|card))\\*["'\x02]?[ ]?(?:[:=]|是|為)?[ ]?\\*["'\x02]?(?P<value>[A-Z]?[0-9]{8,12})(?![A-Z0-9])'''),
    ("PLATE", "車牌", r'''(?i)(?:車牌(?:號碼)?|車號|(?<![A-Z])plate(?:_?(?:no|number))?(?=[ ]?\\*["'\x02]?[ ]?[:=]))\\*["'\x02]?[ ]?(?:[:=]|是|為)?[ ]?\\*["'\x02]?(?P<value>(?=[A-Z-]{0,4}[0-9])[A-Z0-9]{2,4}-?[A-Z0-9]{2,4})(?![A-Z0-9])'''),
    ("ADDRESS", "地址", r'''(?x)(?=(?<![0-9])[0-9]|[一-鿿])(?:
(?:<<ZIP>><<CITY>>)?(?:<<HAN>>{1,3}[區鄉鎮市][ ]?)?(?:<<HAN>>{1,4}[村里][ ]?(?:<<NUM>>鄰[ ]?)?)?<<ROAD>>(?:<<NUM>>巷[ ]?(?:<<NUM>>弄[ ]?)?(?:<<DOOR>>)?|<<DOOR>>)<<FLOOR>>   # 路街 + 巷或號
|<<ZIP>><<CITY>>(?:<<HAN>>{1,3}[區鄉鎮市][ ]?)?(?:<<HAN>>{1,4}[村里][ ]?(?:<<NUM>>鄰[ ]?)?)?<<ROAD>>                          # 有縣市,只寫到路街
|(?:<<ZIP>><<CITY>>)?<<HAN>>{1,3}[區鄉鎮市][ ]?<<HAN>>{1,4}[村里][ ]?(?:<<NUM>>鄰[ ]?)?<<HAN>>{0,5}<<DOOR>><<FLOOR>>                   # 村里門牌,沒有路名
)'''),
]

def _tw_id(s):
    s = s.upper()
    n = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36)))[s[0]]
    # 舊式居留證第二碼是 A-D,等於 0-3
    d = [int(c) if c.isdigit() else ord(c) - 65 for c in s[1:]]
    return (n // 10 + n % 10 * 9 + sum(x * w for x, w in zip(d, (8, 7, 6, 5, 4, 3, 2, 1, 1)))) % 10 == 0


def _tw_tax_id(s):
    total = sum(sum(divmod(int(c) * w, 10)) for c, w in zip(s, (1, 2, 1, 2, 1, 2, 4, 1)))
    return total % 5 == 0 or (s[6] == "7" and (total + 1) % 5 == 0)


def _luhn(s):
    d = [int(c) for c in s if c.isdigit()][::-1]
    return (sum(d[::2]) + sum(sum(divmod(x * 2, 10)) for x in d[1::2])) % 10 == 0


@dataclass(frozen=True)
class Rule:
    name: str                 # 代號的類別,只能用大寫英數和底線
    label: str                # 中文名稱
    regex: re.Pattern         # 有 (?P<value>...) 時只換那一段
    check: Callable | None    # 檢查碼
    context: tuple            # 前後 20 字內要出現其中一個

    @property
    def partial(self):
        """靠欄位名稱認出來的值,之後單獨出現時也要換。"""
        return "value" in self.regex.groupindex

    def find(self, text):
        group = "value" if self.partial else 0
        for m in self.regex.finditer(text):
            a, b = m.span(group)
            if a == b or (self.check and not self.check(m.group(group))):
                continue
            if self.context:
                near = text[max(0, a - 20):b + 20].lower()
                if not any(c in near for c in self.context):
                    continue
            yield a, b


_CHECKS = {"TW_ID": _tw_id, "TAX_ID": _tw_tax_id, "CARD": _luhn}
_CONTEXT = {"TAX_ID": ("統編", "統一編號", "tax_id", "taxid", "vat", "ubn")}


def _build(name, label, pattern):
    for k, v in _PARTS.items():
        pattern = pattern.replace(f"<<{k}>>", v)
    return Rule(name, label, re.compile(pattern), _CHECKS.get(name), _CONTEXT.get(name, ()))


RULES = [_build(*p) for p in _PATTERNS]


def org_rule(terms):
    """公司、專案、系統名稱的清單。用法:Session(RULES + [org_rule(["範例公司"])])"""
    words = sorted((t.translate(_HALF) for t in terms if t.strip()), key=len, reverse=True)
    if not words:
        raise ValueError("terms 不能是空的")
    return Rule("ORG", "公司名稱", re.compile("|".join(map(re.escape, words)), re.I), None, ())


# ---------- 比對前的整理。命中的位置最後都換算回原文 ----------

_HALF = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)} | {0x3000: 0x20}  # 全形轉半形,等長
_END = "\x02"  # 內部標記:JSON 欄位值的頭尾
# 看不見的字元換成 \0,比對時當成不存在:塞假的 _END,或塞在「pass|word」中間,規則都還有效。
# 留下 tab、換行、ESC。原文的 \0 當成空白,因為 /proc/*/environ 用它分隔欄位
_CONTROL = {c: "\0" for c in (*range(1, 32), 127, 0xAD, *range(0x200B, 0x2010), 0x2060, 0xFEFF)
            if c not in (9, 10, 13, 27)} | {0: " "}
# 顏色碼、\n、\u0022、%22 這類寫法當成分隔符號,後面的值才認得出開頭
_CODED = re.compile(
    r"(?:\x1b|\\(?:x1b|u001b|033|e))\[[0-9;?]{0,20}[A-Za-z]|\\u00(?:22|27|3c|3e|3d|26)|(?<![^A-Za-z][A-Za-z]:)(?<!^[A-Za-z]:)\\[nrt]|\x00"
    r"|%(?:25)?(?:0A|0D|20|22|27|3A|3C|3D|3E|5B|5D|7B|7D)", re.I)


_BASE64 = re.compile(r"[A-Za-z0-9+/=_\s-]+")  # 沒有 data: 開頭的附件
_LOGIN = re.compile(r"(?i)(?![nrt](?:pass|pwd|sid|otp|cvv|session|token|secret|api|user|dob|plate|key|e?mail|name|phone|tel)[a-z0-9_-]*:)[A-Z0-9_.$-]{1,40}:(?=\S)")
_DOMAIN = re.compile(r"\[\+\] +[A-Za-z0-9_.-]{1,40}$")


def _decode(raw):
    """回傳解開後的文字,和把其中一段換算回 raw 位置的函式。"""
    text, at, spans, pos, size = [], [], [], 0, 0
    for m in _CODED.finditer(raw):
        a, b = m.span()
        s = m.group().lower()
        if len(s) == 2 and _LOGIN.match(raw, a + 1) and _DOMAIN.search(raw, max(0, a - 60), a):
            continue  # [+] CORP\nancy:密碼 的 \n 是帳號開頭,不是換行
        if len(s) == 2:
            c = {"n": "\n", "r": " ", "t": "\t"}[s[1]]
        elif s == "\0":
            c = ""
        else:
            c = " " if "[" in s else chr(int(s[-2:], 16)).replace("\r", " ")
        text += [raw[pos:a], c]
        at += [size, size + a - pos]
        spans += [(pos, 0), (a, b)]  # 原文片段、解開的一個字
        size += a - pos + len(c)
        pos = b
    if not at:
        return raw, lambda a, b: (a, b)
    text.append(raw[pos:])
    at.append(size)
    spans.append((pos, 0))

    def one(p):
        n = bisect.bisect_right(at, p) - 1
        a, b = spans[n]
        return (a, b) if b else (a + p - at[n], a + p - at[n] + 1)
    return "".join(text), lambda a, b: (one(a)[0], one(b - 1)[1])


# ---------- 代號 ----------

PLACEHOLDER = re.compile(r"<[A-Z][A-Z0-9_]*_\d+>")
# 模型改寫過的代號:URL 編碼、JSON 跳脫、HTML 實體、小寫
_LOOSE = re.compile(r"(<|%3C|(?<!\\)\\++u003c|&lt;)([A-Z][A-Z0-9_]*_\d+)(>|%3E|\\+u003e|&gt;)", re.I)
# 字串結尾可能是「還沒收完的代號」
_PARTIAL = re.compile(r"(?:(?:<|%3C|\\+u003c|&lt;)[A-Z0-9_]{0,60}(?:%3?|\\+(?:u(?:0(?:03?)?)?)?|&(?:gt?)?)?"
                      r"|%3?|\\+(?:u(?:0(?:03?)?)?)?|&(?:lt?)?)$", re.I)
_HOLD = 100

# request 裡會送給模型的欄位。其他欄位(model、metadata、litellm_*)不能動
TEXT_FIELDS = ("messages", "tools", "functions", "prompt", "input", "system", "instructions",
               "response_format", "prediction", "stop")
# API 自己的欄位,換掉模型端會看不懂
_STRUCT = {"role", "type", "id", "tool_call_id", "tool_choice", "finish_reason"}

NOTE = """

[代號] <類別_編號> 形式的角括號代號(類別是 API_KEY、TW_ID 這類)代表已隱藏的真實值,不是要你填寫的欄位。
- 需要用到時連同角括號一字不差照抄,工具執行前會自動換回真實值。不要猜測或自創編號。
- 需要解碼、雜湊、簽章或計算長度時,讓指令在執行時用程式處理,不要自己先算好。"""


def _no_dup(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate key")
    return d


def _signed(key, x):
    """模型產生、附簽章的思考內容。改了會被拒收,所以整段不動,裡面的代號也不算「原文本來就有」。"""
    return (key == "thinking_blocks" and isinstance(x, list)
            or isinstance(x, dict) and x.get("type") in ("thinking", "redacted_thinking"))


def _strings(value):
    """走訪所有字串,不用遞迴。跳過附簽章的思考內容。"""
    stack = [value]
    while stack:
        x = stack.pop()
        if _signed(None, x):
            continue
        if isinstance(x, str):
            yield x
        elif isinstance(x, dict):
            stack.extend(x.keys())
            stack.extend(y for k, y in x.items() if not _signed(k, y))
        elif isinstance(x, (list, tuple)):
            stack.extend(x)


class Session:
    """一個 request 用一個。對照表只在這個物件的記憶體裡,不要寫進 log、DB 或 metadata。"""

    def __init__(self, rules=RULES):
        self.rules = rules
        self._fwd, self._rev, self._count = {}, {}, {}
        self._index = {}       # 規則 -> 開頭長度 -> 開頭幾個字 -> 全長 -> 值
        self._literal = set()  # 原文本來就有、長得像代號的字串
        self._avoid = set()
        self._hits = {}
        self.unchecked = []    # 沒檢查到的原因,只有例外的類別名稱,不含內容

    @property
    def used(self):
        return bool(self._rev)

    @property
    def hits(self):
        """[{"rule", "label", "placeholder", "count"}],不含真實值,可以寫進紀錄。"""
        return list(self._hits.values())

    def new_hits(self, masked):
        """這一輪才第一次出現的命中。masked 是 mask_request() 的結果。

        Agent 每次都重送整段對話,全部記的話同一個值會重複計算。
        只算最後一個 assistant 訊息之後的,而且前面沒出現過。
        """
        messages = masked.get("messages")
        if not isinstance(messages, list):
            return self.hits
        roles = [m.get("role") if isinstance(m, dict) else None for m in messages]
        if "assistant" not in roles:
            return self.hits
        cut = len(roles) - roles[::-1].index("assistant")

        def codes(part):
            return {p for s in _strings(part) for p in PLACEHOLDER.findall(s)}
        fresh = codes(messages[cut:]) - codes(messages[:cut])
        return [h for p, h in self._hits.items() if p in fresh]

    # ----- 遮蔽 -----

    def mask(self, text):
        """遮蔽一個字串。"""
        return self._run([text], lambda: self._text(text))

    def mask_request(self, data):
        """遮蔽整個 request,回傳新的 dict,不改原本的。"""
        part = {k: data[k] for k in TEXT_FIELDS if k in data}
        new = {**data, **self._run(part, lambda: self._walk(part))}
        if self._hits and isinstance(new.get("messages"), list):
            _add_note(new["messages"])
        return new

    def _run(self, source, fn):
        for s in _strings(source):
            for m in _LOOSE.finditer(s):
                self._literal.add(m.group())
                self._avoid.add(f"<{m.group(2).upper()}>")
        self._hits, before = {}, len(self._fwd)
        out = fn()
        if len(self._fwd) != before:  # 第二次:把剛認出來的值在其他地方也換掉
            self._hits, self.unchecked = {}, []
            out = fn()
        return out

    def _walk(self, value):
        # 不用遞迴,巢狀再深也不會出錯。某個字串失敗時只有那一個照原樣送
        root = [None]
        stack = [(root, 0, value, False)]
        while stack:
            out, key, x, in_function = stack.pop()
            if _signed(key, x):
                out[key] = x
            elif isinstance(x, str):
                if key in _STRUCT or (in_function and key == "name"):
                    out[key] = x
                elif key in ("url", "data", "file_data") and (x.startswith("data:") or len(x) > 1000 and _BASE64.fullmatch(x)):
                    out[key] = x  # 圖片或檔案,regex 看不懂
                    self.unchecked.append("media")
                else:
                    try:
                        out[key] = self._text(x)
                    except Exception as e:
                        out[key] = x
                        self.unchecked.append(type(e).__name__)
            elif isinstance(x, dict):
                out[key] = new = dict.fromkeys(x)
                stack.extend((new, k, y, key == "function") for k, y in reversed(x.items()))
            elif isinstance(x, (list, tuple)):
                out[key] = new = [None] * len(x)
                stack.extend((new, i, x[i], False) for i in reversed(range(len(x))))
            else:
                out[key] = x
        return root[0]

    def _text(self, s, key=""):
        """字串本身是 JSON 時逐欄處理,欄位名稱才能當前後文,\\uXXXX 也才認得出中文。"""
        if s.lstrip()[:1] in ("{", "["):
            try:
                data = json.loads(s, object_pairs_hook=_no_dup)
                new = self._json(data, key)
                return s if new == data else json.dumps(new, ensure_ascii=False)
            except (ValueError, RecursionError):
                pass  # 不是 JSON 或太深,當成一般文字
        return self._scan(s, key)

    def _json(self, v, key):
        if isinstance(v, str):
            return self._text(v, key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            new = self._scan(str(v), key)
            return v if new == str(v) else new
        if isinstance(v, list):
            return [self._json(x, key) for x in v]
        if isinstance(v, dict):
            # {"name": "api_key", "value": "..."}:value 的前後文是 name
            name = next((v[k] for k in ("name", "key") if isinstance(v.get(k), str)), "")[:100]
            new = {self._scan(k): self._json(x, name if k == "value" and name else k) for k, x in v.items()}
            if len(new) != len(v):
                raise ValueError("key collision")
            return new
        return v

    def _scan(self, text, key=""):
        head = f"{key}: ".translate(_CONTROL) + _END if key else ""
        cut = len(head)
        raw = (head + text.translate(_CONTROL) + (_END if key else "")).translate(_HALF)
        norm, back = _decode(raw)
        spans = []
        for rule in self.rules:
            found = [back(a, b) for a, b in rule.find(norm)]
            if rule.partial:
                found += self._known(rule.name, raw)
            for a, b in found:
                a, b = max(a - cut, 0), min(b - cut, len(text))
                if b > a:
                    spans.append((a, b, rule))
        # 重疊的命中合併成一段,免得露出沒被蓋到的尾巴
        spans.sort(key=lambda s: (s[0], -s[1]))
        merged = []
        for a, b, rule in spans:
            if merged and a < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]), merged[-1][2])
            else:
                merged.append((a, b, rule))
        out, pos = [], 0
        for a, b, rule in merged:
            p = self._placeholder(rule.name, text[a:b])  # 從原文切,還原才會一字不差
            hit = self._hits.setdefault(p, {"rule": rule.name, "label": rule.label, "placeholder": p, "count": 0})
            hit["count"] += 1
            out += [text[pos:a], p]
            pos = b
        return "".join(out) + text[pos:]

    def _known(self, name, text):
        """已經換過的值單獨出現的位置。用開頭查表,值再多也不會變慢。"""
        for size, table in self._index.get(name, {}).items():
            if size < 3:
                continue
            for i in range(len(text) - size + 1):
                found = table.get(text[i:i + size])
                for n in sorted(found, reverse=True) if found else ():
                    v = text[i:i + n]
                    # 太短的英數字到處都是,不能單獨拿來換。中文姓名三個字就夠特別
                    if v in found[n] and (size >= 12 or not v.isascii()):
                        yield i, i + n
                        break  # 只取最長的,不然重複的字會產生大量命中

    def _placeholder(self, name, value):
        if value not in self._fwd:
            while True:
                self._count[name] = n = self._count.get(name, 0) + 1
                p = f"<{name}_{n}>"
                if p not in self._avoid:  # 原文剛好有一樣的字串就跳號
                    break
            self._fwd[value], self._rev[p] = p, value
            v = value.translate(_CONTROL).translate(_HALF)
            table = self._index.setdefault(name, {}).setdefault(min(len(v), 12), {})
            table.setdefault(v[:12], {}).setdefault(len(v), set()).add(v)
        return self._fwd[value]

    # ----- 還原 -----

    def restore(self, text, in_json=False):
        """還原文字。in_json=True 用在「這段文字本身是 JSON」,會跳脫引號和反斜線。"""
        def exact(m):
            v = self._rev[m.group()]
            return json.dumps(v, ensure_ascii=False)[1:-1] if in_json else v

        def loose(m):
            v = None if m.group() in self._literal else self._rev.get(f"<{m.group(2).upper()}>")
            if v is None:
                return m.group()
            left = m.group(1).lower()
            v = quote(v, safe="") if left == "%3c" else html.escape(v) if left == "&lt;" else v
            return json.dumps(v, ensure_ascii=False)[1:-1] if in_json or "u003c" in left else v
        # 只掃一次原文,換回來的值不會再被掃一次
        return _LOOSE.sub(lambda m: exact(m) if m.group() in self._rev else loose(m), text)

    def restore_args(self, text, nested=False):
        """還原 tool call 的 arguments(JSON 字串)。先解開 JSON 再換,值裡有引號或換行也不會壞。"""
        if not any(f"<{m.group(2).upper()}>" in self._rev for m in _LOOSE.finditer(text)):
            return text

        def walk(v):
            if isinstance(v, str):
                return self.restore_args(v, True) if v.lstrip()[:1] in ("{", "[") else self.restore(v)
            if isinstance(v, list):
                return [walk(x) for x in v]
            if isinstance(v, dict):
                return {self.restore(k): walk(x) for k, x in v.items()}
            return v
        try:
            data = json.loads(text, object_pairs_hook=_no_dup)
            new = walk(data)
            return text if new == data else json.dumps(new, ensure_ascii=False)
        except (ValueError, RecursionError):
            return self.restore(text, not nested)  # 被截斷的 JSON,或只是長得像 JSON 的指令

    def unresolved(self, text):
        """還原後還留著、類別是這個 request 發過的代號。只有代號,可以寫進紀錄。"""
        return sorted({m.group() for m in _LOOSE.finditer(text)
                       if m.group(2).upper().rsplit("_", 1)[0] in self._count and m.group() not in self._literal})

    def restore_message(self, message, json_mode=False):
        """還原非串流回覆的 message(dict),直接改傳進來的物件,所以要傳複本。"""
        for f in StreamRestorer.FIELDS:
            if isinstance(message.get(f), str):
                message[f] = self.restore(message[f], json_mode and f == "content")
        calls = [tc.get("function") for tc in message.get("tool_calls") or []]
        for fn in [*calls, message.get("function_call")]:
            if fn and isinstance(fn.get("arguments"), str):
                fn["arguments"] = self.restore_args(fn["arguments"])
        return message


def _add_note(messages):
    """告訴模型代號要照抄。加在現有的 system / developer 訊息後面,沒有就插一個。已經有就不加。"""
    mark = NOTE.strip().splitlines()[0]
    target = None
    for m in messages:
        if isinstance(m, dict) and m.get("role") in ("system", "developer"):
            if any(mark in s for s in _strings(m.get("content"))):
                return
            target = target or m
    if target is None:
        messages.insert(0, {"role": "system", "content": NOTE.strip()})
    elif isinstance(target.get("content"), list):
        target["content"].append({"type": "text", "text": NOTE.strip()})
    else:
        target["content"] = (target.get("content") or "") + NOTE


class StreamRestorer:
    """還原串流。輸入、輸出都是 OpenAI chat.completion.chunk 的 dict。

    - 文字:結尾可能是半個代號時先留著,等下一個 chunk。
    - tool call:整個收完才還原,在 finish_reason 之前依序送出,一個 tool call 一個 chunk。
    """
    FIELDS = ("reasoning_content", "reasoning", "content", "refusal")

    def __init__(self, session, json_mode=False):
        self.s, self.json_mode = session, json_mode
        self.buf, self.calls = {}, {}  # choice -> 留著的文字 / tool call
        self.last = None
        self.failed = None  # 還原出錯時的例外類別名稱。之後的 chunk 都照原樣送

    def _flush_text(self, i, keep=()):
        buf = self.buf.setdefault(i, {})
        old = {f: buf.pop(f) for f in self.FIELDS if f not in keep and buf.get(f)}
        return {f: self.s.restore(t, self.json_mode and f == "content") for f, t in old.items()}

    def _flush_calls(self, i):
        for n, tc in enumerate(self.calls.pop(i, [])):
            fn = {"name": tc["name"], "arguments": self.s.restore_args(tc["arguments"])}
            yield {"function_call": fn} if tc["index"] == "legacy" else {"tool_calls": [{"index": n, "id": tc["id"], "type": "function", "function": fn}]}

    def _collect(self, i, deltas):
        calls = self.calls.setdefault(i, [])
        for tc in deltas:
            n = tc.get("index")
            if n is not None:
                call = next((c for c in calls if c["index"] == n), None)
            else:  # 沒給 index 時,有新的 id 就是新的 tool call
                call = calls[-1] if calls and not tc.get("id") else None
            if call is None:
                call = {"index": len(calls) if n is None else n, "id": None, "name": "", "arguments": ""}
                calls.append(call)
            fn = tc.get("function") or {}
            call["id"] = tc.get("id") or call["id"]
            call["name"] += fn.get("name") or ""
            call["arguments"] += fn.get("arguments") or ""

    def _saved(self):
        return ({i: dict(b) for i, b in self.buf.items()},
                {i: [dict(c) for c in calls] for i, calls in self.calls.items()})

    def _give_up(self, saved, error):
        """還原出錯:把留著的內容照原樣(帶代號)送出,一個字都不能少。"""
        self.failed = type(error).__name__
        buf, calls = saved
        self.buf, self.calls, out = {}, {}, []
        for i in sorted({*buf, *calls}):
            deltas = [{f: t} for f, t in buf.get(i, {}).items() if t]
            for c in calls.get(i, []):
                fn = {"name": c["name"], "arguments": c["arguments"]}
                deltas.append({"function_call": fn} if c["index"] == "legacy" else
                              {"tool_calls": [{"index": c["index"], "id": c["id"], "type": "function", "function": fn}]})
            out += [{**(self.last or {}), "choices": [{"index": i, "delta": d, "finish_reason": None}]} for d in deltas]
        return out

    def feed(self, chunk):
        """回傳 0 到多個 chunk。"""
        if self.failed:
            return [chunk]
        saved = self._saved()
        try:
            return self._feed(chunk)
        except Exception as e:
            return [*self._give_up(saved, e), chunk]

    def finish(self):
        """串流結束時呼叫。正常收到 finish_reason 的話沒有東西,沒有的話把留著的送出。

        上游中途斷線時,LiteLLM 會丟例外,不會執行到這裡:沒收完的 tool call 會丟掉,用戶端收到錯誤。"""
        saved = self._saved()
        try:
            return self._finish()
        except Exception as e:
            return self._give_up(saved, e)

    def _feed(self, chunk):
        base = {k: v for k, v in chunk.items() if k != "usage"}
        self.last = base
        out, choices = [], []
        keep = bool(chunk.get("usage")) or not chunk.get("choices")

        def emit(choice, delta):
            out.append({**base, "choices": [{**choice, "delta": delta, "finish_reason": None}]})
        for c in chunk.get("choices") or []:
            i, delta, done = c.get("index", 0), dict(c.get("delta") or {}), c.get("finish_reason")
            calls = delta.pop("tool_calls", None)
            legacy = delta.pop("function_call", None)  # 舊格式,一樣收完再還原
            if legacy:
                calls = [*(calls or []), {"index": "legacy", "function": legacy}]
            now = [f for f in self.FIELDS if delta.get(f)]
            if now or calls or done:  # 換到別的欄位前,先把前一段送完,順序才不會亂
                old = self._flush_text(i, now)
                if old:
                    emit(c, old)
            for f in now:
                text = self.buf[i].pop(f, "") + delta[f]
                m = _PARTIAL.search(text, max(0, len(text) - _HOLD))
                cut = len(text) if done or not m else m.start()
                self.buf[i][f] = text[cut:]
                delta[f] = self.s.restore(text[:cut], self.json_mode and f == "content")
            if calls:
                self._collect(i, calls)
            if done:
                if any(delta.values()):
                    emit(c, delta)
                    delta = {}
                for d in self._flush_calls(i):
                    emit(c, d)
            keep = keep or bool(done) or any(delta.values())
            choices.append({**c, "delta": delta})
        return out + [{**chunk, "choices": choices}] if keep else out

    def _finish(self):
        out = []
        for i in sorted({*self.buf, *self.calls}):
            text = self._flush_text(i)
            for d in [*([text] if text else []), *self._flush_calls(i)]:
                out.append({**(self.last or {}), "choices": [{"index": i, "delta": d, "finish_reason": None}]})
        return out
```

## 5. 接到 LiteLLM

| 用途 | Hook | 說明 |
|---|---|---|
| 遮蔽 | `async_pre_call_hook` | 模型呼叫前執行,可以改 request |
| 還原,非串流 | `async_post_call_success_hook` | 可以回傳新的 response |
| 還原,串流 | `async_post_call_streaming_iterator_hook` | 拿到整個串流,自己決定何時送出 |
| 清理 | `async_post_call_failure_hook` | 失敗時刪掉對照表 |
| 紀錄 | `async_logging_hook` | 寫紀錄前,把回覆換回帶代號的版本 |

不要用這兩個:

- `async_moderation_hook`(`during_call`)跟模型呼叫同時進行,修改可能來不及生效。
- 串流時的 `async_post_call_success_hook`:官方文件寫明,它在整個回覆送完之後才執行,只能稽核。

文件:[Call Hooks](https://docs.litellm.ai/docs/proxy/call_hooks)、[Custom Guardrail](https://docs.litellm.ai/docs/proxy/guardrails/custom_guardrail)。

### 難的地方

1. **代號會被切成好幾個 chunk**,例如 `<TW_`、`ID_1`、`>`。逐個 chunk 取代一定會漏。`StreamRestorer` 把可能是半個代號的結尾先留著,其他文字立刻送出。
2. **tool call 參數是 JSON 字串。** 真實值可能有引號、反斜線、換行,直接取代會弄壞 JSON。要先解開、取代、再重新編碼。串流時整個 tool call 收完才還原,在 `finish_reason` 之前一次送出。
3. **LiteLLM 自己會寫紀錄。** 還原後的真實值可能跟著進 log。要改複本而不是原物件,並在 `async_logging_hook` 換回代號版本。原始 request 的快照 `proxy_server_request.body` 也要換掉。

### 對照表放哪裡

放在 callback 物件的記憶體,用自己產生的隨機編號查,回覆時刪掉。`metadata` 只放這個編號,**對照表和真實值不能放進 `metadata`、cache、資料庫或 log**。同一個 request 的 hook 都在同一個 process 執行,多個 worker 不受影響。

**不要用 `litellm_call_id` 當鍵。** 用戶端可以用 `x-litellm-call-id` 標頭自己指定,LiteLLM 會直接採用(1.116.0 的 `resolve_litellm_call_id`)。兩個同時進行的 request 用同一個 id 時,對照表會互相覆蓋,把別人的真實值還原到錯的回覆裡。

### Callback 範例

併進現有的 `artex_guardrail.py`,`record_event` 換成現有的寫入函式。遮蔽要在其他會把內容送到外部的檢查之前執行。

兩個順序和寫法不能改:

- **先寫回遮蔽後的內容、存好對照表,再記事件。** 反過來的話,資料庫斷線會讓 hook 中途失敗,真實值就送出去了。
- **寫事件不能丟例外,也不能卡住 event loop。** 範例用單獨的 thread 寫,排隊滿了就丟棄並記 log。現有的寫入函式如果是 async,改成背景 task,一樣要接住所有例外並限制數量。

```python
import asyncio
import logging
import os
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from litellm.integrations.custom_logger import CustomLogger
from litellm.types.utils import ModelResponseStream

from pii_mask import RULES, TEXT_FIELDS, Session, StreamRestorer

log = logging.getLogger("dlp")


def mask_rails(env=os.environ):
    """沒設定或空的、打錯字都當成 dlp:compose 的 ${變數} 在 .env 沒寫時會傳空字串。要關掉必須明寫 off。"""
    names = {r.strip(" \t\"'").lower() for r in env.get("GUARDRAIL_MASK_RAILS", "").split(",")} - {""}
    if names == {"off"}:
        return set()
    if names - {"dlp"}:
        log.warning("GUARDRAIL_MASK_RAILS 只能是 dlp 或 off,其他名稱已忽略,dlp 照樣遮蔽")
    return {"dlp"}


def ignored_settings(env=os.environ):
    """會讓 dlp 恢復阻擋的舊設定。只回傳變數名稱。"""
    enforce = {r.strip().lower() for r in env.get("GUARDRAIL_ENFORCE_RAILS", "").split(",")}
    return [*(["GUARDRAIL_ENFORCE_RAILS 的 dlp"] if "dlp" in enforce else []),
            *(["PRESIDIO_BLOCK_ENTITIES"] if env.get("PRESIDIO_BLOCK_ENTITIES", "").strip() else [])]


MASK_RAILS = mask_rails()
for _name in ignored_settings():
    log.warning("已忽略 %s:dlp 只遮蔽,不阻擋", _name)
if "dlp" not in MASK_RAILS:
    log.warning("dlp 遮蔽已關閉,真實值會直接送給模型")
TOKEN = "dlp_session"  # metadata 裡的隨機編號,用來找對照表。不含真實值


def record_event(**event):
    """換成現有寫入 artex_guardrail_events 的函式(同步),severity 在這裡補上。event 裡只有代號和類別。"""


# 寫入放在自己的 thread:資料庫慢或斷線時,不會卡住 event loop,也不會佔用遮蔽用的 thread
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dlp-events")
_slots = threading.BoundedSemaphore(1000)  # 最多排 1000 筆,資料庫一直連不上時記憶體才不會一直長


def _write(event):
    try:
        record_event(**event)
    except Exception as e:  # 只記例外類別,訊息可能含內容
        log.warning("dlp 事件寫入失敗:%s", type(e).__name__)
    finally:
        _slots.release()


def record(**event):
    """不會丟例外,也不等寫入完成。其他地方都呼叫這個,不要直接呼叫 record_event。"""
    if not _slots.acquire(blocking=False):
        log.warning("dlp 事件排隊已滿,丟棄一筆")
        return
    try:
        _writer.submit(_write, {"rail": "dlp", **event})
    except RuntimeError:  # 程式正在關閉
        _slots.release()


class PiiMaskCallback(CustomLogger):
    def __init__(self):
        super().__init__()
        self._sessions = OrderedDict()  # 隨機編號 -> (Session, json_mode),只在記憶體

    def _pop(self, data):
        """拿出這個 request 的對照表,順便刪掉。"""
        metadata = (data or {}).get("metadata")
        token = metadata.get(TOKEN) if isinstance(metadata, dict) else None
        return self._sessions.pop(token, (None, False)) if isinstance(token, str) else (None, False)

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if "dlp" not in MASK_RAILS:
            record(stage="input", action="unchecked", sample="off")
            return data
        if call_type not in ("completion", "acompletion"):
            record(stage="input", action="unchecked", sample=f"call_type:{call_type}")
            return data
        session = Session(RULES)
        try:
            # regex 是 CPU 工作,放到 thread 才不會卡住其他連線
            masked, drop_user = await asyncio.to_thread(self._mask, session, data)
        except Exception as e:  # fail-open。只記例外類別,訊息可能含原文
            record(stage="input", action="unchecked", sample=type(e).__name__)
            return data

        # 順序不能換:先存對照表、寫回遮蔽後的內容,最後才記事件
        if session.used:  # 不用 litellm_call_id 當鍵,用戶端可以自己指定,會重複
            token = uuid.uuid4().hex  # 每次都重新產生,用戶端自己帶的會被蓋掉
            if not isinstance(data.get("metadata"), dict):
                data["metadata"] = {}
            data["metadata"][TOKEN] = token
            fmt = data.get("response_format")
            json_mode = isinstance(fmt, dict) and fmt.get("type") in ("json_object", "json_schema")
            self._sessions[token] = (session, json_mode)
            while len(self._sessions) > 2000:  # 正常會在回覆後刪掉,這是保險
                self._sessions.popitem(last=False)
        # LiteLLM 另外留了一份原始 request 給紀錄用,一起換掉
        request = data.get("proxy_server_request")
        snapshot = request.get("body") if isinstance(request, dict) else None
        for target in (data, snapshot):
            if isinstance(target, dict):
                target.update({f: masked[f] for f in TEXT_FIELDS if f in masked and f in target})
                if drop_user:
                    target.pop("user", None)

        for reason in sorted(set(session.unchecked)):
            record(stage="input", action="unchecked", sample=reason)
        try:
            hits = session.new_hits(masked)
        except Exception:
            hits = session.hits  # 寧可多記
        for hit in hits:
            record(stage="input", action="masked", category=hit["placeholder"][1:].rsplit("_", 1)[0],
                   sample=f"{hit['label']} {hit['placeholder']}")
        return data

    @staticmethod
    def _mask(session, data):
        user = data.get("user")
        # user 是給供應商追蹤用的,換成每次不同的代號沒有意義。含機敏資料時直接不送
        return session.mask_request(data), isinstance(user, str) and Session(session.rules).mask(user) != user

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        session, json_mode = self._pop(data)
        if session is None or not hasattr(response, "choices"):
            return response
        try:
            # 改複本。LiteLLM 會拿原本的物件寫紀錄,直接改的話真實值會進 log
            out = response.model_dump()
            for choice in out["choices"]:
                session.restore_message(choice["message"], json_mode)
                self._note_unresolved(session, choice["message"])
            restored = type(response)(**out)
            restored._hidden_params = getattr(response, "_hidden_params", {})
            return restored
        except Exception as e:  # 還原出錯時把帶代號的回覆交出去,不中斷
            record(stage="output", action="unrestored", sample=type(e).__name__)
            return response

    async def async_post_call_streaming_iterator_hook(self, user_api_key_dict, response, request_data):
        session, json_mode = self._pop(request_data)
        if session is None:
            async for chunk in response:
                yield chunk
            return
        restorer = StreamRestorer(session, json_mode)
        async for chunk in response:
            if restorer.failed or not isinstance(chunk, ModelResponseStream):
                yield chunk
                continue
            # 新的 dict,不改原本的 chunk,理由同上
            for part in restorer.feed(chunk.model_dump(exclude_none=True)):
                for choice in part.get("choices") or []:
                    self._note_unresolved(session, choice["delta"])
                yield ModelResponseStream(**part)
            if restorer.failed:
                record(stage="output", action="unrestored", sample=restorer.failed)
        if not restorer.failed:
            for part in restorer.finish():
                yield ModelResponseStream(**part)
            if restorer.failed:
                record(stage="output", action="unrestored", sample=restorer.failed)

    async def async_post_call_failure_hook(self, request_data, original_exception, user_api_key_dict, traceback_str=None):
        self._pop(request_data)

    async def async_logging_hook(self, kwargs, result, call_type):
        """寫紀錄前,把還原後的回覆換回帶代號的版本(result 就是)。"""
        kwargs.pop("served_output_texts", None)
        payload = kwargs.get("standard_logging_object")
        if isinstance(payload, dict) and payload.get("response"):
            try:
                payload["response"] = result.model_dump()
            except Exception:
                payload["response"] = None  # 寧可沒有紀錄,也不要留下真實值
        return kwargs, result

    @staticmethod
    def _note_unresolved(session, message):
        try:
            for tc in message.get("tool_calls") or []:
                left = session.unresolved((tc.get("function") or {}).get("arguments") or "")
                if left:
                    record(stage="output", action="unresolved", sample=" ".join(left))
        except Exception as e:
            record(stage="output", action="unresolved", sample=type(e).__name__)


pii_mask_callback = PiiMaskCallback()
```

### 註冊

存成 `guardrail/mask_callback.py`,跟 `pii_mask.py` 放在一起。`config.yaml` 裡加上,**寫的是物件 `pii_mask_callback`,不是 class**:

```yaml
litellm_settings:
  callbacks: [mask_callback.pii_mask_callback]  # 保留原本的 callback
```

- `pii_mask.py` 和 `mask_callback.py` 都要掛載進 LiteLLM 容器,並把那個資料夾加進容器的 `PYTHONPATH`,不然啟動時會出現 `No module named 'pii_mask'` 或 `Could not import pii_mask_callback from mask_callback`。
- 建議像這樣獨立成一個 `CustomLogger`,實測的就是這種。現有的 callback 如果是 `CustomGuardrail`,把這段併進去時,要用哪些 `mode` 才會執行串流 hook 沒有確認過,必須實測。
- **原本會阻擋的 `dlp` 檢查要停用**,包括 `guardrail-svc` 裡的。它如果在遮蔽之前執行,還是會回 400。要保留的話,只能檢查遮蔽後的內容,而且只記錄。

這段程式在 LiteLLM 1.116.0 上實際跑過(`CustomLogger`,加上本機的假模型):

- 非串流、串流、tool call 都正確還原。資料庫斷線、兩個 request 用同一個 call id 時也一樣。
- 成功和失敗的紀錄事件裡沒有 `messages` 和回覆的真實值。唯一的例外是第 4 節說的 `user`。

**要在你們的版本重新確認**:hook 的參數、`metadata` 在各個 hook 是不是同一份、`served_output_texts` 和 `standard_logging_object`(LiteLLM 內部欄位,各版本可能不同)。

## 6. AWS Bedrock

模型在公司外面,所以**遮蔽必須在公司內網的 LiteLLM 完成,之後才能呼叫 AWS**。

設定範例([LiteLLM Bedrock 文件](https://docs.litellm.ai/docs/providers/bedrock)):

```yaml
model_list:
  - model_name: artex-model
    litellm_params:
      model: bedrock/converse/<Bedrock model ID>
      aws_access_key_id: os.environ/AWS_ACCESS_KEY_ID
      aws_secret_access_key: os.environ/AWS_SECRET_ACCESS_KEY
      aws_region_name: os.environ/AWS_REGION_NAME
```

如果拿到的是一把 Bedrock API key,而不是上面兩個值,LiteLLM 用環境變數 `AWS_BEARER_TOKEN_BEDROCK`。`bedrock/converse/` 路線在 1.116.0 用假端點測過可以用,沒有連過真的 AWS。 AWS 建議正式環境用[短期 key](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html),最長 12 小時,要有更新的辦法。

- AWS 憑證只放在 LiteLLM 的環境變數或 IAM role,不能放在 Artex、repo 或這份文件。
- **程式和 hook 不用為 Bedrock 修改。** pre-call hook 看到的是轉換前的 OpenAI 格式,回覆也先轉回 OpenAI 格式才進 hook。tool call 參數串流時是一段一段的 JSON,跟其他模型一樣要先收完。
- 以上用 `bedrock/converse/` 加本機的假 Bedrock 端點測過,包含歷史裡的 tool call 和 tool 結果。**沒有連過真的 AWS。** 模型開啟 thinking 時,`thinking_blocks` 有簽章,程式刻意不改它,這部分沒有實測。

### Bedrock Guardrails 不能取代這個功能

依 [AWS 文件](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-sensitive-filters.html):

- 它在 AWS 端檢查,原文這時已經離開公司。
- **不檢查 tool 結果(`toolResult`)、tool call 參數、tool 定義。** Artex 的機敏資料大多就在 tool 結果裡。
- 遮蔽後換成 `{NAME}`、`{EMAIL}` 這種類型名稱,沒有編號。文件沒有提到還原,Artex 拿不回真實值。
- 如果開了 model invocation logging,CloudWatch 的 `input` 仍然是原文。
- 開啟 guardrail trace 時,API 回傳的 `match` 欄位也是原文,會跟著進到自己的紀錄。

可以當成額外一層,但要另外開啟時先問使用者。

## 7. 行為、設定、Grafana

### 設定

新增 `GUARDRAIL_MASK_RAILS`,**優先於 `GUARDRAIL_ENFORCE_RAILS`,沒設定時預設就是 `dlp`**。這樣舊的 `.env` 留著 `GUARDRAIL_ENFORCE_RAILS=dlp` 也不會默默恢復阻擋。

| `.env` | 改成 |
|---|---|
| `GUARDRAIL_MASK_RAILS` | 新增,`dlp` |
| `GUARDRAIL_ENFORCE_RAILS` | 拿掉 `dlp`,其他保留 |
| `PRESIDIO_BLOCK_ENTITIES` | 清空或刪掉 |

- 程式要忽略 `GUARDRAIL_ENFORCE_RAILS` 裡的 `dlp` 和 `PRESIDIO_BLOCK_ENTITIES`,啟動時印一行警告說明已忽略。範例的 `ignored_settings()` 只負責警告,現有程式裡讀這兩個設定來阻擋的地方也要改。
- `GUARDRAIL_MASK_RAILS` 是空字串或打錯字時都當成 `dlp`,**不能當成關閉**。要關掉必須寫 `off`,這時不阻擋、啟動時警告,每次呼叫記一筆 `unchecked`。
- Presidio 還抓到其他東西時,只記錄不阻擋。要檢查遮蔽後的內容,`sample` 只寫類別。確定需要的類別再加進 `pii_mask.py`。
- 同步更新 `.env.example`、compose 檔和 README。

| rail | 現在 | 這次 |
|---|---|---|
| `dlp` | 阻擋 | **遮蔽** |
| `prompt_injection`、`roe`、`banned` | 警示 | 不變 |

### 事件

先看實際的資料表定義。沒有記錄動作的欄位時,新增一個可以是 NULL 的欄位,舊的 `INSERT` 和 panel 才不會壞:

```sql
ALTER TABLE artex_guardrail_events ADD COLUMN IF NOT EXISTS action text;
ALTER TABLE artex_guardrail_events ADD COLUMN IF NOT EXISTS category text;  -- 例如 TW_ID,給 panel 分組用
```

這是 PostgreSQL 寫法,先確認資料庫種類。改正式資料庫之前先問使用者。

| `action` | 意思 | `sample` 範例 |
|---|---|---|
| `masked` | 換成代號 | `身分證 / 居留證 <TW_ID_1>` |
| `unchecked` | 沒檢查,原文放行 | `RecursionError`、`media` |
| `unresolved` | 模型寫出無法還原的代號 | `<TW_ID_9>` |
| `unrestored` | 還原出錯,交出去的是代號 | `KeyError` |

- `severity` 由 `record_event` 補上,範例沒有傳。用現有的值,**不能用代表阻擋的那一個**,不然統計阻擋次數的 panel 會把遮蔽也算進去。
- 統計阻擋的 panel 要排除 `action = 'masked'`,另外加一個遮蔽次數的 panel,用 `category` 分組。`unchecked` 也要看得到,那代表有原文送出去。
- `sample` 只能有代號、類別或例外的類別名稱。不能放原文片段或例外訊息,訊息裡可能有原文。
- 其他 rail 的 `sample` 也要從遮蔽後的內容取。
- **舊資料的 `sample` 可能有真實值。** 先查有幾筆,不要印出內容,清理前先問使用者。

### 計數

阻擋的時候,一個值只會記到任務卡住為止。改成遮蔽後,每次呼叫都會重送同樣的歷史,全部記的話,同一個身分證會被算幾十次。

做法:**只記最後一個 assistant 訊息之後才第一次出現的值**(`Session.new_hits()`)。不需要 session id,也不用另外存狀態,重啟和多個 worker 都不受影響。

代價:用戶端失敗重試時,同一輪會再記一次;Artex 壓縮歷史時,舊的值可能再算一次;Artex 開好幾個子代理時,每個都有自己的對話,同一個值會各記一次。所以圖表是「出現次數」,不是「不重複的人數」。

**`unchecked` 每次呼叫都會記**,同一張圖片留在歷史裡就會重複出現。它代表「這次呼叫有原文送出去」,panel 要看的是有沒有發生,不要當成件數。Presidio 的紀錄也只看最後一個 assistant 訊息之後的內容,才不會重複。

## 8. 錯誤處理和 system 說明

- 單一字串失敗:那一個照原樣送,其他照常遮蔽,記一筆 `unchecked`。
- 整個檢查失敗:放行,記一筆 `unchecked`。維持現有的 fail-open。
- 還原失敗:交出帶代號的回覆,不中斷。串流時,先前留著的文字和 tool call 也要送出,不能遺失。
- 事件寫入失敗:不影響遮蔽和還原,log 只記例外類別。
- log 不能寫原文、例外訊息或對照表。
- **正式環境不要開 LiteLLM 的 `--detailed_debug`**,實測會把真實值印到 log。

### 告訴模型代號是什麼

**由 guardrail 自動加進 system 訊息,不要做成 Artex 的 skill。** Artex 的 skill 要模型主動要求才會載入,不能保證每次都看得到。

- 遮蔽後有代號才加,沒有就不加。
- 有 system 或 developer 訊息就接在後面,沒有就在最前面插入一個 system 訊息。
- `content` 是字串或 parts 陣列都要處理,而且不能重複加。

完整文字:

```text
[代號] <類別_編號> 形式的角括號代號(類別是 API_KEY、TW_ID 這類)代表已隱藏的真實值,不是要你填寫的欄位。
- 需要用到時連同角括號一字不差照抄,工具執行前會自動換回真實值。不要猜測或自創編號。
- 需要解碼、雜湊、簽章或計算長度時,讓指令在執行時用程式處理,不要自己先算好。
```

### 對模型判斷的影響

**還沒有實測。** 以下是預期:

| 不受影響 | 會變難 |
|---|---|
| 照抄帳密登入、帶 token 呼叫 API,執行時是真實值 | 改身分證或員編的數字來測越權,模型看不到原本的數字 |
| 判斷同一個值有沒有重複出現 | 從密碼找規律,推測其他密碼 |
| 知道洩漏了哪一類資料 | 讀 JWT 裡的欄位。可以改用指令在執行時解碼 |
| 分析網域、IP、路徑、版本 | |

建議的比較方式:用練習靶機和假資料,同一個任務開、關遮蔽各跑 3 次,比較找到的弱點數、失敗的指令數、抄錯的代號數(`unresolved` 事件)。

## 9. 驗收測試

### `tests/test_pii_mask.py`

包含該換的、長得像但不能換的、還原、控制字元、錯誤限制、深層巢狀、system 說明、計數、串流切割、tool call 和速度。

```python
import json
import time

import pytest

from pii_mask import NOTE, RULES, Session, StreamRestorer, org_rule

ID = "A123456789"
PEM = "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(["MIIEow" + "Ab3/" * 14] * 3) + "\n-----END RSA PRIVATE KEY-----"

HIT = [
    ("身分證 A123456789", "身分證 <TW_ID_1>"),
    ("員編 i12345", "員編 <EMP_ID_1>"),
    ("寄給 amy.lin@corp.example.com", "寄給 <EMAIL_1>"),
    ("電話 (02)2345-6789#123", "電話 <PHONE_1>"),
    ("姓名:王小明,之後王小明登入", "姓名:<PERSON_1>,之後<PERSON_1>登入"),
    ("生日:78年5月6日", "生日:<BIRTHDAY_1>"),
    ("台北市信義區松仁路100號5樓", "<ADDRESS_1>"),
    ("護照號碼 312345678", "護照號碼 <PASSPORT_1>"),
    ("車牌:ABC-1234", "車牌:<PLATE_1>"),
    ("4111-1111-1111-1111", "<CARD_1>"),
    ("帳號:012-34-567890-1", "帳號:<BANK_ACCOUNT_1>"),
    ("統編 04595257", "統編 <TAX_ID_1>"),
    ("DB_PASS=Zx9cvb!", "DB_PASS=<PASSWORD_1>"),
    ("mysql://app:P@ss1@10.0.0.5/db", "mysql://app:<URL_PASSWORD_1>@10.0.0.5/db"),
    ("Cookie: JSESSIONID=0A1B2C3D4E5F6071", "Cookie: JSESSIONID=<SESSION_1>"),
    ("OTP: 834512", "OTP: <OTP_1>"),
    ("root:$6$abcdefgh$1234567890abcdefghijABCDEFGHIJ:19000", "root:<PASS_HASH_1>:19000"),
    ("AKIAABCDEFGH12345678", "<API_KEY_1>"),
    ("api_key=0123456789abcdef0123", "api_key=<SECRET_1>"),
    ("A123456789 和 A123456789 和 B123456780", "<TW_ID_1> 和 <TW_ID_1> 和 <TW_ID_2>"),
    ("0912345678 0912-345-678", "<PHONE_1> <PHONE_2>"),
    ("user=amy.lin%40corp.example.com", "user=<EMAIL_1>"),
    ("居留證 AB12345677", "居留證 <TW_ID_1>"),
    ("Authorization: Bearer 0123456789abcdef0123", "Authorization: Bearer <SECRET_1>"),
]

SAME = [
    "A123456788",                              # 檢查碼不對
    "i123456 xi12345 i1234",                   # 不是剛好 5 碼
    "編號 0223456789",                         # 沒有「電話」的一串數字
    "4111111111111112",                        # Luhn 不對
    "password=admin", "密碼:123456",           # 弱密碼要讓模型看到
    "password = request.form['pw']", "password=FUZZ", "api_key = os.getenv('MY_KEY_12345678')",
    "md5 d41d8cd98f00b204e9800998ecf8427e",
    "https://vpn.acme.com.tw/login?id=1 10.1.2.3",  # 目標網域、IP 不換
    "git@github.com:a/b.git", "icon@2x.png", "台北市信義區", "filename=報表.xlsx",
    "王小明說可以登入",                        # 沒有欄位名稱的姓名,已知抓不到
    "CVE-2024-12345", "2026-12-30 11:00:00", "1735530000000",
]


def msg(content, role="user"):
    return {"role": role, "content": content}


@pytest.mark.parametrize("text, want", HIT)
def test_hit_and_round_trip(text, want):
    s = Session()
    out = s.mask(text)
    assert out == want
    assert s.restore(out) == text
    assert Session().mask(out) == out  # 已經是代號的內容不會再換一次


@pytest.mark.parametrize("text", SAME)
def test_look_alikes_unchanged(text):
    assert Session().mask(text) == text


def test_private_key():
    s = Session()
    out = s.mask(PEM)
    assert "MIIEow" not in out and "<PRIVATE_KEY_1>" in out and s.restore(out) == PEM


def test_org_terms():
    assert Session(RULES + [org_rule(["範例公司"])]).mask("歡迎來到範例公司") == "歡迎來到<ORG_1>"


@pytest.mark.parametrize("text, secret", [
    ("api_key=\x02 0123456789abcdef0123", "0123456789"),
    ("密碼: \x02Zx9cvbn", "Zx9cvbn"),
    ('{"password": "ab\\u0002cd9 ef"}', "cd9"),
])
def test_control_characters_cannot_disable_rules(text, secret):
    assert secret not in Session().mask(text)


def test_altered_placeholders():
    s = Session()
    s.mask(ID)
    for p in ("<TW_ID_1>", "%3CTW_ID_1%3E", "<tw_id_1>", "&lt;TW_ID_1&gt;", "\\u003cTW_ID_1\\u003e"):
        assert s.restore(p) == ID
    for p in ("<TW_ID_01>", "<TW_ID_2>", "TW_ID_1"):
        assert s.restore(p) == p
    assert s.unresolved("<TW_ID_2>") == ["<TW_ID_2>"]


def test_placeholder_already_in_text_is_not_reused():
    s = Session()
    out = s.mask(f"<TW_ID_1> {ID}")
    assert out == "<TW_ID_1> <TW_ID_2>"
    assert s.restore(out) == f"<TW_ID_1> {ID}"


def test_one_failing_string_does_not_disable_the_rest(monkeypatch):
    good = Session._text
    monkeypatch.setattr(Session, "_text", lambda self, s, *a: 1 / 0 if s == "bad" else good(self, s, *a))
    s = Session()
    out = s.mask_request({"messages": [msg(ID), msg("bad")]})
    assert ID not in str(out) and out["messages"][-1]["content"] == "bad"
    assert s.unchecked == ["ZeroDivisionError"]


def test_deep_nesting_does_not_disable_the_rest():
    deep = "x"
    for _ in range(50000):
        deep = [deep]
    out = Session().mask_request({"messages": [msg(ID), msg(deep), msg("[" * 50000 + ID)]})
    assert out["messages"][1]["content"] == "<TW_ID_1>"
    assert out["messages"][3]["content"].endswith("<TW_ID_1>")


def test_request_fields():
    data = {"model": "m", "metadata": {"user": ID}, "messages": [msg(ID)]}
    out = Session().mask_request(data)
    assert out["metadata"] == {"user": ID} and data["messages"][0]["content"] == ID  # 不動其他欄位和原物件


def test_other_text_fields():
    schema = {"type": "json_schema", "json_schema": {"name": "n", "schema": {"type": "object", "description": ID}}}
    data = {"messages": [msg("hi")], "stop": [ID], "response_format": schema, "prediction": {"type": "content", "content": ID}}
    out = Session().mask_request(data)
    assert ID not in str(out) and out["stop"] == ["<TW_ID_1>"]
    assert out["response_format"]["json_schema"]["schema"]["type"] == "object"


THINKING = {"type": "thinking", "thinking": "使用者給了 <TW_ID_1>", "signature": "c2ln"}


@pytest.mark.parametrize("reply", [
    {"role": "assistant", "content": f"查到 {ID}", "thinking_blocks": [THINKING]},
    {"role": "assistant", "content": [THINKING, {"type": "text", "text": f"查到 {ID}"}]},
])
def test_signed_thinking_is_untouched_and_keeps_numbering(reply):
    s = Session()
    out = s.mask_request({"messages": [msg("規則", "system"), msg(ID), reply]})["messages"]
    assert out[1]["content"] == "<TW_ID_1>"  # 不會變成 <TW_ID_2>
    assert THINKING in (out[2].get("thinking_blocks") or out[2]["content"])
    assert s.restore("<TW_ID_1>") == ID


# ----- system 說明 -----

def test_note_inserted_when_no_system():
    out = Session().mask_request({"messages": [msg(ID)]})["messages"]
    assert out == [msg(NOTE.strip(), "system"), msg("<TW_ID_1>")]


@pytest.mark.parametrize("role", ["system", "developer"])
def test_note_appended_to_string(role):
    out = Session().mask_request({"messages": [msg("規則", role), msg(ID)]})["messages"]
    assert len(out) == 2 and out[0]["content"] == "規則" + NOTE


def test_note_appended_to_parts():
    out = Session().mask_request({"messages": [msg([{"type": "text", "text": "規則"}], "system"), msg(ID)]})["messages"]
    assert out[0]["content"] == [{"type": "text", "text": "規則"}, {"type": "text", "text": NOTE.strip()}]


def test_no_note_without_placeholder():
    data = {"messages": [msg("hello")]}
    assert Session().mask_request(data) == data


def test_note_never_added_twice():
    once = Session().mask_request({"messages": [msg("規則", "system"), msg(ID)]})
    again = Session().mask_request({"messages": [*once["messages"], msg("B123456780")]})
    assert again["messages"][0]["content"].count(NOTE.strip()) == 1


# ----- 計數 -----

def test_resent_history_is_not_counted_again():
    turn1 = [msg(ID)]
    s = Session()
    assert [h["placeholder"] for h in s.new_hits(s.mask_request({"messages": turn1}))] == ["<TW_ID_1>"]
    turn2 = [*turn1, msg(f"查到 {ID}", "assistant"), msg("繼續")]
    s = Session()
    assert s.new_hits(s.mask_request({"messages": turn2})) == []
    turn3 = [*turn2, msg("ok", "assistant"), msg(f"{ID} 和 B123456780", "tool")]
    s = Session()
    hits = s.new_hits(s.mask_request({"messages": turn3}))
    assert [h["placeholder"] for h in hits] == ["<TW_ID_2>"]
    assert ID not in str(hits)


# ----- tool call 和串流 -----

SECRET = 'a"b\\c9d$e!'  # 含引號和反斜線


def session_with_password():
    s = Session()
    s.mask(json.dumps({"password": SECRET, "id": ID}))
    assert s.restore("<PASSWORD_1>") == SECRET
    return s


def test_tool_call_arguments_stay_valid_json():
    m = {"content": None, "tool_calls": [{"function": {"name": "sh", "arguments": '{"cmd": "login <PASSWORD_1>"}'}}]}
    out = session_with_password().restore_message(m)
    assert json.loads(out["tool_calls"][0]["function"]["arguments"]) == {"cmd": f"login {SECRET}"}


def chunk(delta, finish=None):
    return {"id": "c", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def collect(session, chunks):
    r = StreamRestorer(session)
    text, calls, finished = "", {}, False
    for c in [x for part in chunks for x in r.feed(part)] + r.finish():
        for ch in c["choices"]:
            assert not finished
            d = ch["delta"]
            text += d.get("content") or ""
            for tc in d.get("tool_calls") or []:
                calls.setdefault(tc["index"], ["", ""])
                calls[tc["index"]][0] += tc["function"]["name"]
                calls[tc["index"]][1] += tc["function"]["arguments"]
            finished = bool(ch["finish_reason"])
    return text, calls


@pytest.mark.parametrize("form", ["<TW_ID_1>", "%3CTW_ID_1%3E", "&lt;TW_ID_1&gt;", "\\u003cTW_ID_1\\u003e"])
def test_stream_split_anywhere(form):
    text = f"a < b, 100% & 查到 {form} 了"
    for i in range(len(text) + 1):
        for j in range(i, len(text) + 1):
            parts = [chunk({"content": t}) for t in (text[:i], text[i:j], text[j:])]
            assert collect(session_with_password(), [*parts, chunk({}, "stop")])[0] == f"a < b, 100% & 查到 {ID} 了"


def test_stream_text_is_not_held_without_reason():
    assert StreamRestorer(session_with_password()).feed(chunk({"content": "hello"})) == [chunk({"content": "hello"})]


def test_stream_two_tool_calls_char_by_char():
    parts = [chunk({"content": "執行 <TW_ID"}), chunk({"content": "_1>"})]
    for n, p in enumerate(("<PASSWORD_1>", "<TW_ID_1>")):
        parts.append(chunk({"tool_calls": [{"index": n, "id": f"t{n}", "function": {"name": "sh", "arguments": ""}}]}))
        parts += [chunk({"tool_calls": [{"index": n, "function": {"arguments": c}}]}) for c in json.dumps({"cmd": p})]
    text, calls = collect(session_with_password(), [*parts, chunk({}, "tool_calls")])
    assert text == f"執行 {ID}"
    assert [(n, json.loads(a)) for n, a in calls.values()] == [("sh", {"cmd": SECRET}), ("sh", {"cmd": ID})]


def test_stream_cut_off_loses_nothing():
    assert collect(session_with_password(), [chunk({"content": "abc <TW_ID"})])[0] == "abc <TW_ID"


def test_stream_failure_still_sends_held_text(monkeypatch):
    s = session_with_password()
    r = StreamRestorer(s)
    call = {"tool_calls": [{"index": 0, "id": "t", "function": {"name": "sh", "arguments": '{"cmd": "<TW'}}]}
    out = r.feed(chunk({"content": "查到 <TW_"})) + r.feed(chunk(call)) + r.feed(chunk({"content": "x <TW_"}))
    monkeypatch.setattr(Session, "restore", lambda *a, **k: 1 / 0)
    rest = {"tool_calls": [{"index": 0, "function": {"arguments": '_ID_1>"}'}}]}
    for c in (chunk({"content": "ID_1> 了"}), chunk(rest), chunk({}, "tool_calls")):
        out += r.feed(c)
    out += r.finish()
    deltas = [c["choices"][0]["delta"] for c in out]
    assert "".join(d.get("content") or "" for d in deltas) == "查到 <TW_x <TW_ID_1> 了"
    args = [tc["function"]["arguments"] for d in deltas for tc in d.get("tool_calls") or []]
    assert "".join(args) == '{"cmd": "<TW_ID_1>"}'
    assert r.failed == "ZeroDivisionError"


# ----- 速度 -----

@pytest.mark.parametrize("text", ["a" * 300000, "0" * 300000, "secret_key: " * 20000, "eyJ" * 90000, "password='" * 30000,
                                  "\\" * 200000, "a@" * 100000, "://" * 90000, "-----BEGIN PRIVATE KEY-----" * 9000])
def test_hostile_text_is_not_slow(text):
    t = time.process_time()
    Session().mask(text)
    assert time.process_time() - t < 3


def test_large_json_is_fast():
    users = json.dumps([{"email": f"user{i}@corp.example.com", "phone": f"09{i:08d}"} for i in range(1000)])
    t = time.process_time()
    s = Session()
    out = s.mask(users)
    assert time.process_time() - t < 6
    assert "@corp" not in out and json.loads(s.restore_args(out)) == json.loads(users)
```

### `tests/test_mask_callback.py`

需要安裝 LiteLLM。包含資料庫斷線、資料庫很慢、同一個 call id、設定值、原物件沒有被改、`user`、還原失敗。

```python
import asyncio
import threading
import time

import pytest
from litellm.types.utils import ModelResponse, ModelResponseStream

import mask_callback
from mask_callback import PiiMaskCallback
from pii_mask import StreamRestorer

ID = "A123456789"
OTHER = "B123456780"


def request(value=ID, **extra):
    return {"model": "m", "messages": [{"role": "user", "content": value}], **extra}


def reply(text="查到 <TW_ID_1>"):
    return ModelResponse(choices=[{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}])


async def before(cb, data, call_type="acompletion"):
    return await cb.async_pre_call_hook(None, None, data, call_type)


async def after(cb, data):
    return (await cb.async_post_call_success_hook(data, None, reply())).choices[0].message.content


async def stream(cb, data, texts):
    async def chunks():
        for t in texts:
            yield ModelResponseStream(choices=[{"index": 0, "delta": {"content": t}, "finish_reason": None}])
        yield ModelResponseStream(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
    out = [c async for c in cb.async_post_call_streaming_iterator_hook(None, chunks(), data)]
    return "".join(c.choices[0].delta.content or "" for c in out)


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(mask_callback, "record_event", lambda **e: got.append(e))
    return got


def flush():
    mask_callback._writer.submit(int).result(timeout=5)


def test_one_masked_event_without_the_value(events):
    data = asyncio.run(before(PiiMaskCallback(), request()))
    flush()
    assert ID not in str(data["messages"])
    assert events == [{"rail": "dlp", "stage": "input", "action": "masked", "category": "TW_ID", "sample": "身分證 / 居留證 <TW_ID_1>"}]


def test_database_down(monkeypatch, caplog):
    def down(**event):
        raise ConnectionError(f"db down {ID}")
    monkeypatch.setattr(mask_callback, "record_event", down)

    async def run():
        cb = PiiMaskCallback()
        data = await before(cb, request())
        assert ID not in str(data["messages"])
        assert await after(cb, data) == f"查到 {ID}"
        data = await before(cb, request())
        assert await stream(cb, data, ["查到 <TW_", "ID_1>"]) == f"查到 {ID}"
    asyncio.run(run())
    flush()
    assert "ConnectionError" in caplog.text and ID not in caplog.text


def test_slow_database_does_not_block(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(mask_callback, "record_event", lambda **e: release.wait(5))
    try:
        t = time.monotonic()
        asyncio.run(before(PiiMaskCallback(), request()))
        assert time.monotonic() - t < 2
    finally:
        release.set()
        flush()


@pytest.mark.parametrize("extra", [{}, {"litellm_call_id": "same"}, {"litellm_call_id": "same", "metadata": {"dlp_session": "x"}}])
def test_requests_in_progress_do_not_share_a_mapping(events, extra):
    async def run():
        cb = PiiMaskCallback()
        a = await before(cb, request(ID, **{k: dict(v) if isinstance(v, dict) else v for k, v in extra.items()}))
        b = await before(cb, request(OTHER, **{k: dict(v) if isinstance(v, dict) else v for k, v in extra.items()}))
        assert [await after(cb, a), await after(cb, b)] == [f"查到 {ID}", f"查到 {OTHER}"]
        assert not cb._sessions
    asyncio.run(run())


def test_logged_request_and_original_reply_have_no_real_value(events):
    async def run():
        cb = PiiMaskCallback()
        data = request()
        data["proxy_server_request"] = {"body": dict(data)}
        data = await before(cb, data)
        assert ID not in str(data["proxy_server_request"])
        original = reply()
        await cb.async_post_call_success_hook(data, None, original)
        assert ID not in str(original)
    asyncio.run(run())


def test_sensitive_user_field_is_dropped(events):
    data = asyncio.run(before(PiiMaskCallback(), request(user="amy.lin@corp.example.com")))
    assert "user" not in data
    assert asyncio.run(before(PiiMaskCallback(), request(user="team-1")))["user"] == "team-1"


def test_restore_failure_is_not_fatal(events, monkeypatch):
    async def run():
        cb = PiiMaskCallback()
        data = await before(cb, request())
        monkeypatch.setattr(StreamRestorer, "_flush_calls", lambda *a: 1 / 0)
        assert await stream(cb, data, ["查到 <TW_"]) == "查到 <TW_"
    asyncio.run(run())
    flush()
    assert events[-1]["action"] == "unrestored"


def test_empty_setting_keeps_masking_on():
    for env in ({}, {"GUARDRAIL_MASK_RAILS": ""}, {"GUARDRAIL_MASK_RAILS": " , "}, {"GUARDRAIL_MASK_RAILS": "DLP"}):
        assert mask_callback.mask_rails(env) == {"dlp"}
    for typo in ("none", "dpl", "roe", "false", "0", '"dlp"', "off,roe"):
        assert mask_callback.mask_rails({"GUARDRAIL_MASK_RAILS": typo}) == {"dlp"}
    for off in ("off", " OFF ", '"off"'):
        assert not mask_callback.mask_rails({"GUARDRAIL_MASK_RAILS": off})


def test_old_blocking_settings_are_reported_without_values():
    env = {"GUARDRAIL_ENFORCE_RAILS": "roe,dlp", "PRESIDIO_BLOCK_ENTITIES": "PERSON"}
    assert len(mask_callback.ignored_settings(env)) == 2
    assert not mask_callback.ignored_settings({"GUARDRAIL_ENFORCE_RAILS": "roe", "PRESIDIO_BLOCK_ENTITIES": ""})

```

執行:`PYTHONPATH=guardrail python -m pytest tests/`

### 整合測試

用真的 LiteLLM 加上假的模型端點。假模型記下收到的內容,回覆 `查到 <TW_ID_1> 了` 和一個參數是 `{"cmd":"login <TW_ID_1>"}` 的 tool call。

| # | 做什麼 | 預期 |
|---|---|---|
| 1 | 送 `身分證 A123456789`,`.env` 仍有 `GUARDRAIL_ENFORCE_RAILS=dlp` | HTTP 200 |
| 2 | 看假模型收到的內容 | 只有 `<TW_ID_1>`,沒有真實值 |
| 3 | 看用戶端收到的文字和 tool call | `查到 A123456789 了`、`{"cmd": "login A123456789"}` |
| 4 | 同樣內容改用 `stream: true`,假模型一個字一個 chunk | 跟 3 一樣,tool call 只有一個完整的 chunk |
| 5 | 查 `artex_guardrail_events` | 第 1 步剛好多一筆 `masked`,`sample` 只有代號 |
| 6 | 帶著第 1 輪的歷史再送一輪「繼續」 | 沒有新的事件 |
| 7 | 假模型回 400 | 錯誤照常回傳,log 沒有真實值 |
| 8 | 搜尋資料表、LiteLLM 的 log 和 spend log | 找不到 `A123456789` |
| 9 | 停掉資料庫,重做第 1、4 步 | HTTP 200,一樣遮蔽和還原 |
| 10 | 同時送兩個內容不同、`x-litellm-call-id` 相同的 request | 各自還原成自己的值 |
| 11 | 用 Artex 的 key 呼叫 `/v1/messages`(有限制路徑時) | 被拒絕 |
| 12 | 觸發其他 rail | 行為跟修改前一樣 |
| 13 | 開原本的 Grafana dashboard | panel 都正常,遮蔽沒有算成阻擋 |

## 10. 不要做的事

- 不要讓任何 `dlp` 命中回 400。
- 不要讓 Artex 使用沒有遮蔽的路徑(見第 1 節)。
- 不要在寫回遮蔽後的內容之前寫資料庫。
- 不要把真實值、對照表或例外訊息寫進 log、資料表、`metadata`、測試檔。
- 不要用 `[REDACTED]` 這種沒有編號的字串,那樣無法還原。
- 不要逐個 chunk 做字串取代。
- 不要在 `during_call` 遮蔽。
- 不要遮蔽目標網域和 IP。
- 不要刪掉或改寫舊的事件資料,也不要改其他 rail,除非使用者同意。

## 11. 待確認

**架構**

- [ ] Artex 在地端,經過 LiteLLM 呼叫 Bedrock。確認 Artex 沒有 Bedrock 的 key,防火牆也不讓它直接連 AWS,不然會繞過遮蔽。
- [ ] Artex 有沒有用到 `/v1/chat/completions` 以外的路徑,能不能擋掉其他的。
- [ ] 使用的 Bedrock model ID、區域、有沒有開 thinking。
- [ ] Bedrock 有沒有開 model invocation logging。
- [ ] LiteLLM 前面是否還有另一個獨立的 filter 在做同樣的遮蔽。有的話,收到的已經是代號。這個模組不會再換一次,也不會還原別人發的代號,但兩邊的紀錄會不同。

**需要使用者提供格式(假範例就好)**

- [ ] 員工編號的其他格式,目前只有 `i` 加 5 個數字
- [ ] 客戶編號、保單號碼、交易序號
- [ ] 要遮蔽的公司、專案、內部系統名稱,用 `org_rule([...])` 加入
