# mineru-pdf-skill

繁體中文 | [English](#english)

兩個給 AI agent（例如 Claude Code）用的 skill：

| skill | 做什麼 |
|---|---|
| **mineru-pdf** | 用 [MinerU](https://github.com/opendatalab/MinerU) 把難搞的 PDF（掃描檔、表格是圖、多欄、公式）轉成精簡 Markdown 工作區加大綱。agent 先讀大綱，再只讀需要的段落，長文件也不用整份塞進 context |
| **pdg-tables** | 接在 mineru-pdf 後面，把 Intel PDG（Platform Design Guide）的表格整批抽成 Excel（走線長度、等長、過孔數、疊構），並比對兩個版本改了哪些數值 |

## 為什麼

一份九百多頁的 PDG 轉成 Markdown 約 33 萬 tokens，整份讀不可能。mineru-pdf 產出的兩層大綱約 1.6k tokens，列出每章的行號範圍與估計 tokens；查一個介面通常只要讀全文的幾個百分比。表格附裁切原圖，數值可以直接對圖核對。

## 資料邊界（先看）

- 預設 `local` 模式：在你自己的機器上跑 MinerU，**文件不出機器**。
- `agent`／`cloud` 模式會把文件上傳到 mineru.net（OpenDataLab 營運的雲端服務）。CLI 對本機檔案要明確加 `--allow-upload` 才會上傳。**公司、客戶、NDA 文件請只用 local。**
- 本 repo **不含任何 PDG 或其他機密文件內容**。pdg-tables 要你自己有 PDG 的 PDF。

## 需要什麼

- 支援 skills 的 agent（例如 Claude Code）。
- Python 3.10 以上。兩支 CLI 只用標準函式庫；`pdg_tables.py` 另需 `openpyxl`。
- local 模式要自己裝 MinerU（作者用 4.2.3，Windows 11 + Python 3.13）：
  1. 建獨立 venv，**不要裝進全域 Python**（MinerU 的相依套件會佔用 `pptx` 模組名）：
     ```bash
     python -m venv mineru-venv
     mineru-venv/Scripts/pip install "mineru==4.2.3"     # 或參考 mineru-pdf/requirements-lock.txt
     ```
  2. 下載模型（basic 約 819 MB）：`mineru-venv/Scripts/mineru-kit models download --tier basic --source huggingface`
     在企業 TLS 檢查後面失敗時，改用 venv 的 python 跑 `mineru-pdf/scripts/kit_truststore.py models download ...`（要先 `pip install truststore`），並設 `HF_HUB_DISABLE_XET=1`。
  3. 設環境變數：
     | 變數 | 用途 |
     |---|---|
     | `MINERU_KIT` | **必填**，指到 venv 裡的 `mineru-kit` 執行檔。CLI 只認這一份，不會改用 PATH 上的版本 |
     | `MINERU_PDF_OUT` | 工作區根目錄，預設 `~/pdf-workspace/mineru` |
     | `MINERU_TELEMETRY_DISABLED` | 建議設 `1`（CLI 呼叫時也會自動帶） |
     | `MINERU_TOKEN` | 只有 cloud 模式要 |

## 安裝

把兩個資料夾放進 skills 目錄，重開 agent：

```
~/.claude/skills/mineru-pdf/
~/.claude/skills/pdg-tables/
```

之後說「用 MinerU 解析這份 PDF」或「把這份 PDG 的走線長度整理成 Excel」就會觸發。

## 直接用 CLI

```bash
python -I mineru-pdf/scripts/mineru_cli.py parse "<pdf>"              # 建工作區（預設 local）
python -I mineru-pdf/scripts/mineru_cli.py compact "<工作區>"          # 重建 slim.md 與大綱
python -I mineru-pdf/scripts/mineru_cli.py stats "<工作區>"            # token 估計
python -I pdg-tables/scripts/pdg_tables.py extract "<工作區>"          # PDG 表格 → Excel
python -I pdg-tables/scripts/pdg_tables.py diff "<舊>" "<新>" -o d.xlsx  # 兩版比對
```

工作區內容：`raw/`（MinerU 原始輸出）、`slim.md`（精簡全文，含頁碼標記與表格原圖路徑）、`outline.md`（先讀這份）、`outline_full.md`（大文件才有）、`manifest.json`。

## 已知限制

- MinerU 的 OCR 會認錯字（例如 `VDD_IO` 變 `VDD_I0`），料號與數值回報前要對原圖。
- 直排表頭的表會解析壞，要看原圖。
- `diff` 只適合同平台的兩個版本；電源去耦章節有大量同名表，會配錯對。
- 只在 Windows 11 實測過。

## 授權與致謝

本 repo 的程式與文件採 [MIT License](LICENSE)。

本 repo **不包含 MinerU**，只呼叫你自己安裝的 `mineru-kit`，或 mineru.net 的 API。MinerU 由 OpenDataLab 開發，授權為 Apache License 2.0 加附加條款（含商業使用門檻與線上服務標示義務），使用前請看 [MinerU 的授權](https://github.com/opendatalab/MinerU)。Intel 與 PDG 為 Intel Corporation 的商標與文件，本專案與 Intel 無關。

---

## English

Two skills for AI agents (e.g. Claude Code):

- **mineru-pdf**: parses hard PDFs (scanned, image tables, multi-column, formulas) with [MinerU](https://github.com/opendatalab/MinerU) into a compact Markdown workspace plus an outline, so the agent reads the outline first and then only the line ranges it needs. Tables come with cropped source images for verification.
- **pdg-tables**: built on top of mineru-pdf. Extracts every table of an Intel Platform Design Guide into Excel (routing segment lengths, length matching, via counts, stackups) and diffs two revisions of the same platform.

**Data boundary.** The default `local` mode runs MinerU on your machine and nothing leaves it. The `agent`/`cloud` modes upload the file to mineru.net and require an explicit `--allow-upload`. Keep confidential or NDA documents on `local`. This repository contains no PDG or other confidential content.

**Setup.** Install MinerU (tested with 4.2.3) in its own venv, download the `basic` models, and set `MINERU_KIT` to the venv's `mineru-kit` executable (required; the CLI never falls back to whatever is on PATH). `MINERU_PDF_OUT` sets the workspace root (default `~/pdf-workspace/mineru`). Copy `mineru-pdf/` and `pdg-tables/` into `~/.claude/skills/`. The skill documents are written in Traditional Chinese.

**License.** MIT for this repository. MinerU is not bundled; it is licensed separately under Apache 2.0 with additional terms. Not affiliated with Intel.
