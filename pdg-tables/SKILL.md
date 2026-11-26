---
name: pdg-tables
description: Intel PDG（Platform Design Guide）表格整批抽成 Excel，以及兩份 PDG 改版比對。走線長度（BO/M/BI 分段）、等長、過孔數、疊構、Tline Spec 一次轉出，新版 PDG 改了哪些數值直接列出。觸發：PDG、Platform Design Guide、這份 PDG 的走線長度、DDR5／LPDDR5x／PCIe 長度限制整理成 Excel、constraint 要設多少、新版 PDG 改了什麼、兩版 PDG 比對、Intel 平台的 layout guide。只是問 PDG 某一段在講什麼，照 mineru-pdf 讀大綱就好，不必抽整份表格。
---

# pdg-tables

腳本：本 skill 資料夾的 `scripts/pdg_tables.py`（標準函式庫＋openpyxl，不連網）。下文用 `<skill>` 代表這個資料夾、`<mineru-pdf>` 代表 mineru-pdf skill 的資料夾。執行時加 `-I`。

建在 **mineru-pdf** 之上，**先有 MinerU 工作區才能跑**。PDG 是 Intel 依 NDA 提供的機密文件，只能用 mineru-pdf 的 `local` 模式，禁止 agent／cloud。本 repo 不含任何 PDG 內容，PDF 要自己準備。

## 流程

1. 解析（沒有工作區才做；928 頁約 15 分鐘，大文件丟背景跑）：
   ```bash
   python -I "<mineru-pdf>/scripts/mineru_cli.py" parse "<pdg.pdf>"
   ```
   工作區預設在 `~/pdf-workspace/mineru/<檔名>/`。
2. 抽表格：
   ```bash
   python -I "<skill>/scripts/pdg_tables.py" extract "<工作區>"
   ```
   產出 `<工作區>/pdg_tables.json` 與 `pdg_tables.xlsx`。
3. 改版比對（兩份都要先 extract）：
   ```bash
   python -I "<skill>/scripts/pdg_tables.py" diff "<舊工作區>" "<新工作區>" -o "<輸出.xlsx>"
   ```
   不給 `-o` 時存在工作區的上一層，檔名 `diff_<舊>__<新>.xlsx`。

## 產出的 Excel

| 工作表 | 內容 |
|---|---|
| 表格索引 | 每張表的表號、標題、章節、頁、類型、原圖路徑 |
| 走線長度 | routing 表拆成長表：拓撲、訊號、通道、層（Inner/Outer）、Segment、Tline、Max (mm)、備註 |
| 等長 | Signal Group／Reference／Within／Min／Max 等欄位對齊 |
| 過孔數 | 各訊號群最多幾個過孔 |
| 疊構 | 參考疊構逐層（厚度、介電常數、損耗） |
| 全部表格 | 所有表原樣攤開，找不到分類的也在這裡 |

比對檔：摘要、數值變更（舊值、新值、兩版頁碼與原圖）、新增列、刪除列、新增表、刪除表、表頭變更。

## 判讀規則（重要）

- **空白格是 PDG 原文沒填，不是 0**。例如某段 Max Length 是空的，代表沒有分段上限，要看等長規則與參考設計。
- 數值由 MinerU 解析，**訂 constraint 或回報給人之前，Read「原圖」欄的裁切圖核對**。
- 直排表頭（旋轉）的表會解析壞，文字變成一個字一個空格，這種表直接看原圖。
- 表號抓得到的比例約 99%，少數表號落在圖片或頁首裡抓不到。
- 比對怎麼配對：
  - 表格依文件順序用標題序列做 diff 對齊，不靠章節編號，因為改版會插章節、編號會位移。
  - 列以非數值格配對；列文字也改了的，再用相似度配一次，標「（列文字也改）」。
  - 頁碼、表號、圖號、空白的差異不算。Revision History 表不比。
- 已知的假差異：
  - **電源去耦（decoupling）章節**有大量同名表，新版插入新 SKU 時會配錯對。這一章的差異以「新增表」「刪除表」為準，數值變更當參考。
  - 同一張表兩版解析得不一樣（某版把整列擠進一格），會出現在新增列／刪除列。
  - **數值變更一律點兩邊原圖確認**再回報。
- `diff` 是給同平台不同版本用的。跨平台的標題寫法不同，配對不起來，改成把兩份的「走線長度」工作表並排篩選。

## 作者實測

在三份 Intel PDG（同一平台的兩個版本、加上另一個平台）上測過：每份約 900 頁、約 1000 張表，表號抓到約 99%，每份抽出二百多張 routing 表。兩版比對抓到的數值變更（段長上限、等長要求、疊構層用途）逐項對過兩版原圖，並和新版文件自己的 Revision History 吻合。

## 回答問題的方式

使用者問「某介面長度限制多少」：先用 `pdg_tables.xlsx` 的「走線長度」「等長」篩出那個章節，再 Read 原圖核對，回答時附表號與頁碼。不要整份讀 slim.md。
