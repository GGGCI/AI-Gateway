# 選用:連目標網域也換成代號

預設不換網域。要換的話,把根目錄 `rules-hosts.toml` 的內容加進 `deploy/rules/rules-artex.toml`,存檔就生效。加了之後,更新時規則檔不會自動換新版,`up.sh` 會提醒你怎麼合併。

流程:Artex → filter(8080)→ agentgateway(4000)→ GPU。

- `targets.txt` 裡的網域會先登記,少見的網域結尾、檔名裡的 `acme_com` 也認得。編碼過或拆開的仍然認不出來。
- `ebank.bank.com.tw` 會變成 `sXXXXXX.tXXXXXX.masked`(隨機碼),交給 Artex 前還原。IP、路徑、參數不動。
- 子網域裡的通用名稱保留原文:`vpn.acme.com` 變成 `vpn.tXXXXXX.masked`。清單是規則檔的 `keep`,整段都是清單裡的字才保留,`hr-portal` 這種會整段換掉。
- 只還原「這次 request 換過」的代號,其他任務的代號不會還原。
- Tool call 還原後仍有殘留代號時不會交給 Artex,會請模型重寫,最多 2 次,再不行就回 422。
- 回覆會收完整則才送出,所以 Artex 看不到逐字輸出;等待時每 10 秒送一次 keep-alive。
- 有換過網域時,system prompt 後面會加一段代號使用說明(`gateway/proxy.py` 的 `NOTE`)。
- 規則檔空白或拼錯時沿用上一版;啟動時就有錯則照樣啟動,原文全部放行。
- 抓不到:base64 或壓縮過的內容、中文網域、公司名稱(用 `terms` 補)、不在 URL 裡又是少見 TLD 的主機名,以及第一次出現就寫成 `acme_com`、`acme.pl`、`xxx.cc` 這類的名稱。註冊網域大小寫混用時還原後變小寫;子網域照原樣。
- `FUZZ`、`$SUB` 這類掃描工具的佔位字會保留,不換成代號。
