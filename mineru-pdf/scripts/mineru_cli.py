#!/usr/bin/env python3
"""MinerU PDF 解析 CLI，產出省 token 的 Markdown 工作區。

三種解析模式：
  agent  mineru.net 輕量 API，免 token，限 10 MB、20 頁，只回 Markdown
  cloud  mineru.net 精準 API v4，需 MINERU_TOKEN，限 200 MB、200 頁，回 zip（含圖片、content_list）
  local  本機開源版 mineru-kit（自行裝在獨立 venv，路徑用環境變數 MINERU_KIT 指定），文件不出機器

本機檔案走 agent／cloud 會上傳到 mineru.net，必須加 --allow-upload 才會送出。

環境變數：
  MINERU_KIT      mineru-kit 執行檔路徑（local 模式必填，不會自動改用 PATH 上的版本）
  MINERU_PDF_OUT  工作區根目錄，預設 ~/pdf-workspace/mineru
  MINERU_TOKEN    cloud 模式的 API token

子指令：
  parse   <PDF 或 URL>   解析並建立工作區（自動接著做 compact）
  compact <工作區>       從原始輸出重建 slim.md 與 outline.md
  stats   <工作區>       比較原始與精簡版的 token 估計
"""
from __future__ import annotations

import argparse
import html
import http.client
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

BASE = "https://mineru.net"
DEFAULT_OUT = Path(os.environ.get("MINERU_PDF_OUT") or Path.home() / "pdf-workspace" / "mineru")
AGENT_MAX_MB, AGENT_MAX_PAGES = 10, 20
CLOUD_MAX_MB = 200


# ---------------------------------------------------------------- 網路
def _ssl_ctx() -> ssl.SSLContext:
    # 企業網路常有 TLS 檢查（中間人憑證），根憑證裝在系統憑證存放區；
    # create_default_context 會讀系統存放區，清掉 STRICT 才過得了缺擴充欄位的中繼憑證。憑證驗證本身仍開著。
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


CTX = _ssl_ctx()


def _req(method: str, url: str, body: dict | None = None, token: str | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "*/*")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, context=CTX, timeout=60) as r:
            payload = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")[:500]
        if e.code == 429:
            die(f"HTTP 429，輕量 API 依 IP 限頻，稍後再試。{text}")
        die(f"HTTP {e.code} {url}\n{text}")
    if payload.get("code") not in (0, None):
        die(f"API 錯誤 code={payload.get('code')} msg={payload.get('msg')} trace_id={payload.get('trace_id')}")
    return payload.get("data") or {}


def _put_file(signed_url: str, path: Path) -> None:
    # OSS 簽名網址：不能帶 Content-Type（urllib 會自動補，所以改用 http.client）
    u = urllib.parse.urlsplit(signed_url)
    conn = http.client.HTTPSConnection(u.netloc, context=CTX, timeout=600)
    target = u.path + (f"?{u.query}" if u.query else "")
    body = path.read_bytes()
    conn.putrequest("PUT", target, skip_accept_encoding=True)
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders()
    conn.send(body)
    resp = conn.getresponse()
    txt = resp.read().decode("utf-8", "replace")[:300]
    conn.close()
    if resp.status not in (200, 201):
        die(f"上傳失敗 HTTP {resp.status}: {txt}")


def _download(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url), context=CTX, timeout=600) as r:
        return r.read()


def die(msg: str, code: int = 1):
    print(f"[錯誤] {msg}", file=sys.stderr)
    sys.exit(code)


def log(msg: str):
    print(f"[mineru] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- 工作區
def make_workspace(src: str, out_dir: Path, force: bool) -> Path:
    stem = Path(urllib.parse.urlsplit(src).path).stem if is_url(src) else Path(src).stem
    stem = re.sub(r'[<>:"/\\|?*]', "_", stem) or "document"
    ws = out_dir / stem
    if ws.exists() and any(ws.iterdir()):
        if not force:
            die(f"工作區已存在：{ws}\n直接讀裡面的 slim.md；要重跑請加 --force（會刪掉 raw/ 重建）")
        shutil.rmtree(ws / "raw", ignore_errors=True)
    (ws / "raw").mkdir(parents=True, exist_ok=True)
    return ws


def is_url(s: str) -> bool:
    return s.lower().startswith(("http://", "https://"))


def safe_extract(zbytes: bytes, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(io.BytesIO(zbytes)) as z:
        for m in z.infolist():
            target = (dest / m.filename).resolve()
            if not str(target).startswith(str(dest)):
                die(f"zip 內含越界路徑，拒絕解壓：{m.filename}")
            if m.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as fsrc, open(target, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)


def poll(fn, interval=3, timeout=1800):
    t0 = time.time()
    last = None
    while True:
        done, info = fn()
        if done:
            return info
        if info != last:
            log(info)
            last = info
        if time.time() - t0 > timeout:
            die("等待逾時")
        time.sleep(interval)


# ---------------------------------------------------------------- 模式：agent
def parse_agent(src: str, ws: Path, a) -> None:
    opts = {
        "language": a.lang, "enable_table": not a.no_table,
        "is_ocr": a.ocr, "enable_formula": not a.no_formula,
    }
    if a.pages:
        opts["page_range"] = a.pages
    if is_url(src):
        d = _req("POST", f"{BASE}/api/v1/agent/parse/url", {"url": src, **opts})
    else:
        p = Path(src)
        mb = p.stat().st_size / 1e6
        if mb > AGENT_MAX_MB:
            die(f"檔案 {mb:.1f} MB 超過輕量 API 上限 {AGENT_MAX_MB} MB，改用 --mode cloud 或 local")
        d = _req("POST", f"{BASE}/api/v1/agent/parse/file", {"file_name": p.name, **opts})
        log("上傳中")
        _put_file(d["file_url"], p)
    tid = d["task_id"]
    log(f"task_id={tid}")

    def check():
        r = _req("GET", f"{BASE}/api/v1/agent/parse/{tid}")
        st = r.get("state")
        if st == "done":
            return True, r
        if st == "failed":
            die(f"解析失敗 {r.get('err_code')}: {r.get('err_msg')}")
        prog = r.get("extract_progress") or {}
        return False, f"state={st} {prog.get('extracted_pages', '')}/{prog.get('total_pages', '')}"

    r = poll(check)
    md = _download(r["markdown_url"]).decode("utf-8")
    (ws / "raw" / "full.md").write_text(md, encoding="utf-8")


# ---------------------------------------------------------------- 模式：cloud
def parse_cloud(src: str, ws: Path, a) -> None:
    token = os.environ.get("MINERU_TOKEN", "").strip()
    if not token:
        die("cloud 模式需要環境變數 MINERU_TOKEN（到 mineru.net 的 API 管理頁建立）")
    fopts = {"is_ocr": a.ocr, "enable_formula": not a.no_formula,
             "enable_table": not a.no_table, "language": a.lang}
    if a.pages:
        fopts["page_ranges"] = a.pages
    if is_url(src):
        d = _req("POST", f"{BASE}/api/v4/extract/task/batch",
                 {"files": [{"url": src, "data_id": "cli", **fopts}], "model_version": a.model}, token)
    else:
        p = Path(src)
        if p.stat().st_size / 1e6 > CLOUD_MAX_MB:
            die(f"超過 {CLOUD_MAX_MB} MB 上限")
        d = _req("POST", f"{BASE}/api/v4/file-urls/batch",
                 {"files": [{"name": p.name, "data_id": "cli", **fopts}], "model_version": a.model}, token)
        log("上傳中")
        _put_file(d["file_urls"][0], p)
    bid = d["batch_id"]
    log(f"batch_id={bid}")

    def check():
        r = _req("GET", f"{BASE}/api/v4/extract-results/batch/{bid}", token=token)
        res = (r.get("extract_result") or [{}])[0]
        st = res.get("state")
        if st == "done":
            return True, res
        if st == "failed":
            die(f"解析失敗：{res.get('err_msg')}")
        prog = res.get("extract_progress") or {}
        return False, f"state={st} {prog.get('extracted_pages', '')}/{prog.get('total_pages', '')}"

    res = poll(check, interval=5)
    log("下載結果 zip")
    safe_extract(_download(res["full_zip_url"]), ws / "raw")


# ---------------------------------------------------------------- 模式：local
def local_kit() -> str:
    # 只用 MINERU_KIT 明確指定的那一份（你自己審過、釘好版本的獨立 venv），不退回 PATH 上其他版本
    kit = os.environ.get("MINERU_KIT", "").strip()
    if not kit or not Path(kit).is_file():
        die("local 模式要先設環境變數 MINERU_KIT，指到獨立 venv 裡的 mineru-kit 執行檔"
            "（Windows 例：<venv>\\Scripts\\mineru-kit.exe）。不會自動改用 PATH 上的版本。")
    return str(Path(kit))


def parse_local(src: str, ws: Path, a) -> None:
    exe = local_kit()
    if is_url(src):
        die("local 模式只吃本機檔案")
    out_zip = ws / "raw" / "result.zip"
    # 不加 --remote／--remote-url：本機解析，文件不出機器
    cmd = [exe, "parse", str(Path(src).resolve()), "-o", str(out_zip), "-f", "zip", "--tier", a.tier]
    if a.pages:
        cmd += ["--pages", a.pages]
    if a.ocr:
        cmd += ["--ocr-mode", "ocr"]
    log(" ".join(cmd))
    env = dict(os.environ, MINERU_TELEMETRY_DISABLED="1", PYTHONUTF8="1")
    r = subprocess.run(cmd, env=env)
    if r.returncode != 0:
        die(f"mineru-kit 結束碼 {r.returncode}")
    if out_zip.exists():
        safe_extract(out_zip.read_bytes(), ws / "raw")
        out_zip.unlink()


# ---------------------------------------------------------------- 精簡化
class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[list[tuple[str, int, int]]] = []
        self._cell = None
        self._span = (1, 1)

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self._cell = []
            self._span = (int(d.get("rowspan", 1) or 1), int(d.get("colspan", 1) or 1))
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            if not self.rows:
                self.rows.append([])
            txt = re.sub(r"\s+", " ", "".join(self._cell)).strip().replace("|", "\\|")
            self.rows[-1].append((txt, *self._span))
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def html_table_to_md(tbl: str) -> str:
    """HTML 表格轉 pipe 表格。rowspan／colspan 展開後，被合併的格子填「〃」避免重複長字串。"""
    p = _TableParser()
    p.feed(tbl)
    grid: list[list[str]] = []
    pending: dict[tuple[int, int], str] = {}
    for r, row in enumerate(p.rows):
        out, c = [], 0
        cells = iter(row)
        while True:
            while (r, c) in pending:
                out.append(pending.pop((r, c)))
                c += 1
            try:
                txt, rs, cs = next(cells)
            except StopIteration:
                break
            for j in range(cs):
                out.append(txt if j == 0 else "〃")
                for i in range(1, rs):
                    pending[(r + i, c + j)] = "〃"
            c += cs
        while (r, c) in pending:
            out.append(pending.pop((r, c)))
            c += 1
        grid.append(out)
    if not grid:
        return ""
    width = max(len(g) for g in grid)
    grid = [g + [""] * (width - len(g)) for g in grid]
    lines = ["| " + " | ".join(grid[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(g) + " |" for g in grid[1:]]
    return "\n".join(lines)


TABLE_RE = re.compile(r"<table.*?</table>", re.S | re.I)
IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def _clean_text(md: str) -> str:
    md = TABLE_RE.sub(lambda m: "\n" + html_table_to_md(m.group(0)) + "\n", md)
    md = html.unescape(md)
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip() + "\n"


def _drop_repeated_lines(md: str, min_repeat: int = 4) -> tuple[str, int]:
    """刪掉重複出現 min_repeat 次以上的短行（頁首頁尾、機密標語、版權行）。"""
    lines = md.split("\n")
    cnt: dict[str, int] = {}
    for ln in lines:
        s = ln.strip()
        if s and len(s) <= 80 and not s.startswith(("|", "#", "🖼", "<!--")):
            cnt[s] = cnt.get(s, 0) + 1
    rep = {s for s, n in cnt.items() if n >= min_repeat}
    kept = [ln for ln in lines if ln.strip() not in rep]
    return "\n".join(kept), len(lines) - len(kept)


def _find(raw: Path, pattern: str) -> Path | None:
    hits = sorted(raw.rglob(pattern))
    return hits[0] if hits else None


def build_from_content_list(cl_path: Path) -> str:
    items = json.loads(cl_path.read_text(encoding="utf-8"))
    out, cur_page, nimg = [], None, 0
    img_root = cl_path.parent
    for it in items:
        pg = it.get("page_idx")
        if pg is not None and pg != cur_page:
            cur_page = pg
            out.append(f"\n<!-- p.{pg + 1} -->")
        t = it.get("type")
        if t == "text":
            txt = (it.get("text") or "").strip()
            if not txt:
                continue
            lvl = it.get("text_level")
            out.append(("#" * min(int(lvl), 6) + " " + txt) if lvl else txt)
        elif t == "equation":
            out.append((it.get("text") or "").strip())
        elif t == "table":
            cap = " ".join(it.get("table_caption") or [])
            if cap:
                out.append(f"**{cap}**")
            body = it.get("table_body") or ""
            out.append(html_table_to_md(body) if "<table" in body.lower() else body)
            fn = " ".join(it.get("table_footnote") or [])
            if fn:
                out.append(f"_{fn}_")
        elif t == "image":
            nimg += 1
            cap = " ".join(it.get("image_caption") or it.get("img_caption") or [])
            path = it.get("img_path") or ""
            full = (img_root / path) if path else None
            loc = str(full) if full and full.exists() else path
            out.append(f"🖼 [[img:p{(pg or 0) + 1}:{nimg}]] {cap}".rstrip() + (f"  ({loc})" if loc else ""))
    return "\n\n".join(out)


# index 是目錄頁的條目，outline.md 已取代它，留著只是重複吃 token
SKIP_BLOCKS = {"header", "footer", "page_number", "page_footnote", "discarded", "index"}


def _joined(items) -> str:
    """captions／footnotes 可能是字串或 {bbox, content} 物件。"""
    parts = []
    for it in items or []:
        s = it.get("content", "") if isinstance(it, dict) else str(it)
        s = s.strip()
        if s and s.lower() not in ("continued...", "continued"):
            parts.append(s)
    return " ".join(parts)


def build_from_structured(sc_path: Path) -> str:
    """本機 mineru-kit 的 structured_content.json：有頁碼、標題層級、表格與圖的裁切檔。"""
    data = json.loads(sc_path.read_text(encoding="utf-8"))
    out, nimg = [], 0
    for page in data.get("pages", []):
        pg = int(page.get("page_idx", 0)) + 1
        out.append(f"<!-- p.{pg} -->")
        for b in page.get("blocks", []):
            t = b.get("type", "")
            if t in SKIP_BLOCKS:
                continue
            content = (b.get("content") or "").strip()
            caps = _joined(b.get("captions"))
            src = b.get("image_source")
            full = (sc_path.parent / src) if src else None
            loc = str(full) if full and full.exists() else (src or "")
            if t.endswith("title"):
                lvl = int(b.get("level") or 1)
                out.append("#" * min(max(lvl, 1), 6) + " " + content)
            elif t == "table":
                if caps:
                    out.append(f"**{caps}**")
                out.append(html_table_to_md(content) if "<table" in content.lower() else content)
                if loc:
                    out.append(f"（表格原圖：{loc}）")
                fn = _joined(b.get("footnotes"))
                if fn:
                    out.append(f"_{fn}_")
            elif t in ("image", "figure", "chart"):
                nimg += 1
                caps = caps or _joined(b.get("footnotes"))
                line = f"🖼 [[img:p{pg}:{nimg}]] {caps}".rstrip()
                if content:
                    line += f"：{content}"
                out.append(line + (f"  ({loc})" if loc else ""))
            elif content:
                out.append(content)
    return "\n\n".join(out)


def build_from_md(md_path: Path) -> str:
    md = md_path.read_text(encoding="utf-8")
    n = [0]

    def rep(m):
        n[0] += 1
        alt, path = m.group(1).strip(), m.group(2).strip()
        full = md_path.parent / path
        loc = str(full) if full.exists() else path
        return f"🖼 [[img:{n[0]}]] {alt}  ({loc})".replace("  ()", "")

    return IMG_RE.sub(rep, md)


def est_tokens(s: str) -> int:
    """粗估：CJK 一字約 1 token，其他字元約 4 字 1 token。只用來比大小，不是精確值。"""
    cjk = len(re.findall(r"[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]", s))
    return cjk + (len(s) - cjk) // 4


def build_outline(slim: str, full: bool = False) -> str:
    lines = slim.split("\n")
    heads = []
    page = None
    for i, ln in enumerate(lines, 1):
        m = re.match(r"<!-- p\.(\d+) -->", ln.strip())
        if m:
            page = int(m.group(1))
            continue
        h = re.match(r"(#{1,6})\s+(.*)", ln)
        if h:
            heads.append((i, len(h.group(1)), h.group(2).strip(), page))
    rows = ["| 行號 | 頁 | 估計 tokens | 標題 |", "|---|---|---|---|"]
    for k, (ln, lvl, title, pg) in enumerate(heads):
        end = heads[k + 1][0] - 1 if k + 1 < len(heads) else len(lines)
        sec = "\n".join(lines[ln - 1:end])
        rows.append(f"| {ln}-{end} | {pg or ''} | {est_tokens(sec)} | {'  ' * (lvl - 1)}{title[:80]} |")
    if not heads:
        rows.append("| 1 | | | （沒有偵測到標題，直接用 Grep 搜關鍵字） |")
    imgs = re.findall(r"🖼 \[\[img:[^\]]+\]\][^\n]*", slim)
    if len(heads) > 150 and not full:
        # 大文件：outline.md 只留編號兩層以內的章節（如 4.0、4.3），完整版另存 outline_full.md
        rows = ["| 行號 | 頁 | 估計 tokens | 章節 |", "|---|---|---|---|"]
        top = [(ln, title, pg) for ln, lvl, title, pg in heads
               if (m := re.match(r"(\d+(?:\.\d+)*)\s", title)) and m.group(1).count(".") <= 1]
        for k, (ln, title, pg) in enumerate(top):
            end = top[k + 1][0] - 1 if k + 1 < len(top) else len(lines)
            rows.append(f"| {ln}-{end} | {pg or ''} | {est_tokens(chr(10).join(lines[ln - 1:end]))} | {title[:70]} |")
        head = [
            "# 大綱（精簡版，只列兩層章節；細節小節查 outline_full.md 或直接 Grep slim.md）",
            "",
            f"- slim.md 共 {len(lines)} 行，估計 {est_tokens(slim)} tokens；完整大綱 {len(heads)} 個標題在 outline_full.md",
            f"- 圖片 {len(imgs)} 張，需要看圖或核對表格數值時 Read 括號裡的圖檔（路徑相對於本工作區）",
            "",
        ]
        return "\n".join(head + rows) + "\n"
    head = [
        "# 大綱（先讀這份，再用 Read 的 offset/limit 只讀需要的段落）",
        "",
        f"- slim.md 共 {len(lines)} 行，估計 {est_tokens(slim)} tokens",
        f"- 圖片 {len(imgs)} 張，需要看圖或核對表格數值時 Read 括號裡的圖檔（路徑相對於本工作區，已是裁切好的圖，不必整頁渲染）",
        "",
    ]
    return "\n".join(head + rows) + "\n"


def compact(ws: Path) -> dict:
    raw = ws / "raw"
    sc = _find(raw, "structured_content.json")
    cl = _find(raw, "*content_list.json")
    md = _find(raw, "full.md") or _find(raw, "*.md")
    if sc:
        body, source = build_from_structured(sc), sc.name
    elif cl:
        body, source = build_from_content_list(cl), cl.name
    elif md:
        body, source = build_from_md(md), md.name
    else:
        die(f"{raw} 裡沒有 full.md 或 content_list.json")
    # 圖檔路徑改成相對工作區，每個路徑省約 40 tokens
    body = body.replace(str(ws.resolve()) + os.sep, "").replace(str(ws) + os.sep, "")
    body = _clean_text(body)
    body, dropped = _drop_repeated_lines(body)
    body = _clean_text(body)
    (ws / "slim.md").write_text(body, encoding="utf-8")
    (ws / "outline.md").write_text(build_outline(body), encoding="utf-8")
    full_outline = build_outline(body, full=True)
    if full_outline != (ws / "outline.md").read_text(encoding="utf-8"):
        (ws / "outline_full.md").write_text(full_outline, encoding="utf-8")
    orig = md.read_text(encoding="utf-8") if md else ""
    info = {
        "workspace": str(ws), "source": source,
        "orig_tokens_est": est_tokens(orig), "slim_tokens_est": est_tokens(body),
        "repeated_lines_dropped": dropped,
        "read_first": str(ws / "outline.md"),
    }
    (ws / "manifest.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return info


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("parse", help="解析 PDF 或 URL")
    p.add_argument("src")
    p.add_argument("--mode", choices=["agent", "cloud", "local"], default="local")
    p.add_argument("--allow-upload", action="store_true", help="允許把本機檔案上傳到 mineru.net")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    p.add_argument("--pages", help='頁碼範圍，例如 "1-5" 或 "2,4-6"')
    p.add_argument("--lang", default="ch", help="ch（中英繁）、en、chinese_cht、japan、korean")
    p.add_argument("--ocr", action="store_true", help="強制 OCR（掃描檔）")
    p.add_argument("--no-table", action="store_true")
    p.add_argument("--no-formula", action="store_true")
    p.add_argument("--model", default="vlm", choices=["pipeline", "vlm"], help="cloud 模式的模型")
    p.add_argument("--tier", default="basic", choices=["flash", "basic", "standard", "advanced"],
                   help="local 模式的解析層級")
    p.add_argument("--force", action="store_true", help="工作區已存在時重跑")

    c = sub.add_parser("compact", help="從 raw/ 重建 slim.md 與 outline.md")
    c.add_argument("workspace", type=Path)
    s = sub.add_parser("stats", help="顯示 token 估計")
    s.add_argument("workspace", type=Path)

    a = ap.parse_args()

    if a.cmd == "parse":
        local_file = not is_url(a.src)
        if local_file and not Path(a.src).is_file():
            die(f"找不到檔案：{a.src}")
        if a.mode in ("agent", "cloud") and local_file and not a.allow_upload:
            die("agent／cloud 模式會把這份檔案上傳到 mineru.net（第三方雲端，隱私條款未載明保存與訓練用途）。\n"
                "確認檔案可以外傳後再加 --allow-upload；公司或客戶機密文件請用 --mode local。")
        if a.mode == "local":
            local_kit()  # 建工作區之前先確認，免得留下空工作區擋住下一次
        ws = make_workspace(a.src, a.out_dir, a.force)
        {"agent": parse_agent, "cloud": parse_cloud, "local": parse_local}[a.mode](a.src, ws, a)
        info = compact(ws)
        info["mode"] = a.mode
        print(json.dumps(info, ensure_ascii=False, indent=2))
    elif a.cmd == "compact":
        print(json.dumps(compact(a.workspace), ensure_ascii=False, indent=2))
    elif a.cmd == "stats":
        m = json.loads((a.workspace / "manifest.json").read_text(encoding="utf-8"))
        o, s_ = m["orig_tokens_est"], m["slim_tokens_est"]
        print(f"原始 {o}，精簡 {s_}，省 {100 * (o - s_) / max(o, 1):.0f}%")


if __name__ == "__main__":
    main()
