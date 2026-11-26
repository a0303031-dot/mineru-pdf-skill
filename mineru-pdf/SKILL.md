---
name: mineru-pdf
description: 用 MinerU 解析難搞的 PDF（掃描檔、表格是圖片、多欄排版、公式多、版面複雜的 datasheet 或論文），產出精簡 Markdown 工作區加大綱，之後只讀需要的段落，省 token。觸發：這份 PDF 是掃描的、表格抓不出來、一般 PDF 工具轉出來亂掉、用 MinerU 解析、mineru。能選取文字的一般 PDF 先用普通的 PDF 讀取方式，不必走這裡。
---

# mineru-pdf

CLI：本 skill 資料夾的 `scripts/mineru_cli.py`（純 Python 標準函式庫，不用裝套件）。下文用 `<skill>` 代表這個資料夾，例如 `~/.claude/skills/mineru-pdf`。
執行時加 `-I`（隔離模式，避免目前資料夾的同名模組被載入）。

## 先選工具

| 狀況 | 用哪個 |
|---|---|
| 一般文字型 PDF（能選取文字） | 普通的 PDF 讀取或轉文字工具。表格直接讀文字層最準，也最省事 |
| 掃描檔、表格是圖、多欄、公式、一般工具轉出來亂 | 本 skill |
| Intel PDG 要整批抽表格成 Excel、或比對兩版 | 本 skill 解析後接 **pdg-tables** |

作者實測同一份 3 頁測試 PDF：一般 PDF 轉文字約 1258 tokens（保留頁首頁尾）；MinerU 本機 basic 約 811 tokens（丟掉頁首頁尾，另加頁碼標記與表格原圖路徑），表格全對；MinerU 雲端輕量 API 約 752 tokens，但把 `VDD_IO` 認成 `VDD_I0`。**料號、腳位名、數值這類要準的東西，回答前 Read 表格原圖核對。**

## 三種模式與資料邊界

| 模式 | 文件去哪 | 限制 |
|---|---|---|
| `local`（預設） | 不出機器 | 要自己裝 MinerU（見下方），預設 `--tier basic`，3 頁約 18 秒，928 頁約 15 分鐘（有 GPU） |
| `agent` | 上傳 mineru.net | 免 token，10 MB、20 頁，只回 Markdown，依 IP 限頻 |
| `cloud` | 上傳 mineru.net | 需環境變數 `MINERU_TOKEN`，200 MB、200 頁，回圖片與 content_list（作者未實測） |

- mineru.net 由 OpenDataLab 營運，隱私政策沒有寫明保存期限與是否拿去訓練。
- **公司內部文件、客戶資料、NDA 文件一律只用 `local`**。CLI 對本機檔案要加 `--allow-upload` 才會上傳，**這個旗標只在使用者這次明確說「這份可以外傳」時才加**，不能自己判斷。
- 公開文件（官網公開的 datasheet、論文）可以用雲端模式。輕量 API 抓某些境外網址會回誤導的 `-60007 model service is temporarily unavailable`，其實是抓不到網址；先下載到本機，再用檔案模式上傳。

## local 模式的安裝條件

- MinerU 裝在**獨立 venv**，不要裝進全域 Python（它的相依套件 `pypptx-with-oxml` 會佔用 `pptx` 模組名，弄壞其他工具）。只裝基本版，不裝 `[torch]`／`[full]`。可參考 `<skill>/requirements-lock.txt`（Windows 11 + Python 3.13 實測組合）。
- 設環境變數 `MINERU_KIT` 指到 venv 裡的 `mineru-kit` 執行檔。CLI **只認這一份**，不會改用 PATH 上的其他版本。
- 建議設 `MINERU_TELEMETRY_DISABLED=1`。CLI 呼叫時也會自動帶上。
- **只用 `mineru-kit parse`**。不要跑 `mineru server`、`mineru parse`、`mineru telemetry`，那些走 doclib server，會定期連到 mineru.net。
- 不加 `--remote`／`--remote-url`，不設定 `llm_aided`（會把內容送到第三方 LLM）。
- 模型第一次要下載（basic 約 819 MB，來源 Hugging Face）：`mineru-kit models download --tier basic --source huggingface`。在企業 TLS 檢查後面下載失敗（`CERTIFICATE_VERIFY_FAILED`、`Missing Subject Key Identifier`）時，改跑 `<skill>/scripts/kit_truststore.py models download ...`，並設 `HF_HUB_DISABLE_XET=1`。
- agent 在沙箱裡跑時可能讀不到家目錄的模型，解析要在沙箱外執行。
- MinerU 升版前，建議先自己審過再換。

## 流程

1. 解析（工作區預設在 `~/pdf-workspace/mineru/<檔名>/`，可用環境變數 `MINERU_PDF_OUT` 改；已存在就直接讀，不要重跑）：
   ```bash
   python -I "<skill>/scripts/mineru_cli.py" parse "<pdf>"
   ```
   預設就是 `--mode local --tier basic`。大文件丟背景跑。
   常用旗標：`--pages "1-5"`、`--ocr`（掃描檔）、`--force`（重跑，會刪掉該工作區的 `raw/`）；雲端模式另有 `--lang en`、`--model pipeline|vlm`、`--no-table`、`--no-formula`（local 模式忽略這四個）。
2. **先讀 `outline.md`**：每個章節的行號範圍、頁碼、估計 tokens。
3. 用 Read 的 `offset`／`limit` 只讀 `slim.md` 裡需要的段落，或先 Grep 關鍵字。不要整份讀。
4. 要看圖或核對表格：`slim.md` 裡的 `🖼 [[img:...]]` 與「表格原圖」括號是裁切好的圖檔，路徑相對於工作區（local／cloud 才有），直接 Read 那張圖，不用整頁渲染。agent 模式沒有圖檔，要看圖時另外把那一頁渲染成圖片。

## 工作區

```
<檔名>/
├── raw/             MinerU 原始輸出（local：markdown.md、structured_content.json、images/；cloud：full.md、content_list.json、images/；agent：full.md）
├── slim.md          精簡版：丟頁首頁尾頁碼、HTML 表格轉 pipe 表格、合併格填「〃」、刪重複 4 次以上的短行、加 <!-- p.N --> 頁碼
├── outline.md       大綱，先讀這份（標題超過 150 個時只列兩層編號章節，928 頁的文件約 1.6k tokens）
├── outline_full.md  大文件才有，全部標題（不要整份讀，用 Grep 找）
└── manifest.json    原始與精簡的 token 估計
```

改了精簡規則後用 `compact <工作區>` 重建，不用重新解析。`stats <工作區>` 印出 token 估計。

省 token 的重點在「照大綱分段讀」：MinerU 本身已經丟掉頁首頁尾，slim.md 對大文件只再省約 5%，但查一個章節通常只要讀全文的幾個百分比。
