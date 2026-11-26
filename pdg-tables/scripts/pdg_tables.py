"""Intel PDG 表格抽取與改版比對。

讀 mineru-pdf 工作區的 raw/structured_content.json（mineru_cli.py parse 的產出），
把表格整批抽成 JSON 與 Excel，並能比對兩份 PDG 的數值差異。

用法：
  python -I pdg_tables.py extract <工作區>            產出 <工作區>/pdg_tables.json、pdg_tables.xlsx
  python -I pdg_tables.py diff <舊工作區> <新工作區> [-o 輸出.xlsx]

只用標準函式庫加 openpyxl。不連網。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

SKIP = {"header", "footer", "page_number", "page_footnote", "discarded", "index"}
NUM_HEAD = re.compile(r"^(\d+(?:\.\d+)*)\s+\S")
TABLE_NO = re.compile(r"^\s*Table\s+(\d+)\.?\s*(.*)$", re.I)
CONT = re.compile(r"\s*continued\s*\.{2,}\s*$", re.I)


# ---------- HTML 表格 → 方格（合併格填實際值） ----------
class _TP(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self._cell, self._span = [], None, (1, 1)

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
            self.rows[-1].append((re.sub(r"\s+", " ", "".join(self._cell)).strip(), *self._span))
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def html_grid(tbl: str) -> list[list[str]]:
    p = _TP()
    p.feed(tbl or "")
    grid, pending = [], {}
    for r, row in enumerate(p.rows):
        out, c, cells = [], 0, iter(row)
        while True:
            while (r, c) in pending:
                out.append(pending.pop((r, c))); c += 1
            try:
                txt, rs, cs = next(cells)
            except StopIteration:
                break
            for j in range(cs):
                out.append(txt)
                for i in range(1, rs):
                    pending[(r + i, c + j)] = txt
            c += cs
        while (r, c) in pending:
            out.append(pending.pop((r, c))); c += 1
        grid.append(out)
    if not grid:
        return []
    w = max(len(g) for g in grid)
    return [g + [""] * (w - len(g)) for g in grid]


def md_grid(txt: str) -> list[list[str]]:
    rows = []
    for line in (txt or "").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append([re.sub(r"\s+", " ", c) for c in cells])
    if not rows:
        return []
    w = max(len(r) for r in rows)
    return [r + [""] * (w - len(r)) for r in rows]


def any_grid(content: str) -> list[list[str]]:
    return html_grid(content) if "<table" in (content or "").lower() else md_grid(content)


def _items(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        try:
            v = ast.literal_eval(v)
        except Exception:
            return [v]
    out = []
    for x in v if isinstance(v, list) else [v]:
        out.append(x.get("content", "") if isinstance(x, dict) else str(x))
    return [s for s in out if s.strip()]


def norm(s: str) -> str:
    s = re.sub(r"\s*/\s*", "/", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_rows(grid: list[list[str]]) -> list[list[str]]:
    out = []
    for row in grid:
        row = [CONT.sub("", c).strip() for c in row]
        if not any(row):
            continue
        if row[0].lower().startswith("continued"):
            continue
        out.append(row)
    return out


# ---------- 分類 ----------
def classify(header: list[str], title: str) -> str:
    h = " ".join(header).lower()
    t = title.lower()
    if "segment" in h and "max length" in h:
        return "routing"
    if "number of vias" in h:
        return "vias"
    if ("signal group" in h and ("min" in h or "max" in h)) or "matching group" in h or "length/dela" in h:
        return "matching"
    if "routing layer" in h and "thickness" in h:
        return "stackup"
    if (h.startswith("trace") and ("trace width" in h or "routing layers" in h)) or "impedance" in h \
            or "z diff" in h or "zdiff" in h:
        return "tline"
    if h.startswith("parameter") and "details" in h:
        return "topology"
    if "component placement" in h or "form factor" in h:
        return "placement"
    if t in ("notes", "note") or t.endswith(" notes") or h in ("note", "note detail", "notes"):
        return "notes"
    return "other"


def split_routing_title(title: str) -> dict:
    t = norm(re.sub(r"\s*Routing Guidelines\s*$", "", title, flags=re.I))
    parts = [p.strip() for p in t.split(",")]
    topo = re.sub(r"\s+(Mainstream|Premium|Value|Performance)$", "", parts[0] if parts else "", flags=re.I)
    d = {"拓撲": topo, "訊號": "", "通道": "", "層": ""}
    rest = parts[1:]
    rest = [p for p in rest if not re.search(r"loss|\(pml\)|\(sml\)|\(ml\)", p, re.I)]
    if rest and re.fullmatch(r"inner|outer|all|ms|sl|dsl", rest[-1], re.I):
        d["層"] = rest.pop()
    for p in rest:
        if re.match(r"^(CH-?\d|CH\d)", p, re.I) or p.upper() in ("MISC",):
            d["通道"] = p
        elif not d["訊號"]:
            d["訊號"] = p
        else:
            d["訊號"] += ", " + p
    return d


# ---------- 抽取 ----------
def extract(ws: Path) -> list[dict]:
    sc = json.loads((ws / "raw" / "structured_content.json").read_text(encoding="utf-8"))
    tables: list[dict] = []
    section, chapter = "", ""
    recent: list[tuple[str, str]] = []  # 最近幾個非表格區塊 (type, content)
    for page in sc["pages"]:
        pno = page["page_idx"] + 1
        for b in page.get("blocks", []):
            typ = b.get("type", "")
            if typ in SKIP:
                continue
            content = b.get("content", "") or ""
            if typ == "paragraph_title":
                txt = norm(re.sub(r"[*#_]", "", content))
                m = NUM_HEAD.match(txt)
                if m and not TABLE_NO.match(txt):
                    section = txt
                    if "." not in m.group(1):
                        chapter = txt
            if typ != "table":
                recent = (recent + [(typ, norm(re.sub(r"[*_]", "", content)))])[-3:]
                continue

            grid = clean_rows(any_grid(content))
            caps = _items(b.get("captions"))
            no, title, extra = "", "", []
            for c in caps:
                m = TABLE_NO.match(norm(c))
                if m and not no:
                    no, title = m.group(1), m.group(2)
                else:
                    extra.append(norm(c))
            if not no:  # 標號跑到前面的標題或文字區塊
                for i, (rt, rc) in enumerate(recent):
                    m = TABLE_NO.match(rc)
                    if m:
                        no, title = m.group(1), m.group(2)
                        if not title:
                            title = " ".join(x[1] for x in recent[i + 1:] if x[1])
                        break
            if not title and extra:
                title = extra.pop(0)
            had_title_block = any(rt == "paragraph_title" for rt, _ in recent)
            recent = []
            img = b.get("image_source", "")
            img = ("raw/" + img) if img else ""

            prev = tables[-1] if tables else None
            same_shape = prev and grid and (
                len(grid[0]) == len(prev["header"])
                or norm(" ".join(grid[0])) == norm(" ".join(prev["header"])))
            if (not no and not title and not had_title_block and same_shape
                    and 0 <= pno - prev["page_end"] <= 1):
                # 跨頁續表：重複的表頭丟掉，其餘列接上
                rows = grid[1:] if norm(" ".join(grid[0])) == norm(" ".join(prev["header"])) else grid
                prev["rows"].extend(r + [""] * (len(prev["header"]) - len(r)) for r in rows)
                prev["page_end"] = pno
                prev["images"].append(img)
                continue
            if not grid:
                continue
            title = norm(title)
            header, rows = grid[0], grid[1:]
            tables.append({
                "no": no, "title": title, "chapter": chapter, "section": section,
                "page": pno, "page_end": pno, "kind": classify(header, title),
                "header": header, "rows": rows, "images": [img], "caption_extra": extra,
            })
    # 表格鍵：章節名稱（去編號）＋標題＋出現次序，改版時章節編號會變
    seen = Counter()
    for t in tables:
        sec = re.sub(r"^\d+(?:\.\d+)*\s+", "", t["section"]).lower()
        base = f'{sec}||{t["title"].lower()}'
        seen[base] += 1
        t["key"] = f"{base}||{seen[base]}"
    return tables


# ---------- Excel ----------
def _wb():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    return Workbook(), Font, PatternFill, Alignment


def _sheet(wb, name, header, rows, widths=None):
    from openpyxl.styles import Font, PatternFill
    ws = wb.create_sheet(name)
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    for i, w in enumerate(widths or [], start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    return ws


def _num(s: str):
    try:
        return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s.strip()) else s
    except Exception:
        return s


MATCH_COLS = ["signal group", "plus/minus", "reference group", "within/group",
              "up to memory/connector", "length/delay", "min/max/range", "min", "max"]


def write_xlsx(tables: list[dict], out: Path, src_name: str):
    wb, *_ = _wb()
    wb.remove(wb.active)
    kinds = Counter(t["kind"] for t in tables)
    info = [["來源", src_name], ["表格總數", len(tables)]] + [[f"類型 {k}", v] for k, v in kinds.most_common()]
    info += [["說明", "數值由 MinerU 解析，訂 constraint 前請對照「原圖」欄的裁切圖。空白格代表 PDG 原文沒有填，不是 0。"]]
    _sheet(wb, "說明", ["項目", "內容"], info, [16, 100])

    _sheet(wb, "表格索引", ["表號", "標題", "章節", "頁", "類型", "列數", "原圖"],
           [[t["no"], t["title"], t["section"], t["page"], t["kind"], len(t["rows"]), t["images"][0]] for t in tables],
           [7, 80, 45, 6, 10, 6, 40])

    rr = []
    for t in tables:
        if t["kind"] != "routing":
            continue
        d = split_routing_title(t["title"])
        h = [x.lower() for x in t["header"]]
        ci = lambda key: next((i for i, x in enumerate(h) if key in x), None)
        iseg, itl, imax, inote = ci("segment"), ci("tline"), ci("max length"), ci("note")
        for r in t["rows"]:
            g = lambda i: r[i] if i is not None and i < len(r) else ""
            rr.append([t["section"], t["no"], t["page"], d["拓撲"], d["訊號"], d["通道"], d["層"],
                       g(iseg), g(itl), _num(g(imax)), g(inote), t["images"][0]])
    _sheet(wb, "走線長度", ["章節", "表號", "頁", "拓撲", "訊號", "通道", "層", "Segment", "Tline",
                         "Max (mm)", "備註", "原圖"], rr, [40, 6, 6, 40, 14, 22, 7, 9, 8, 9, 45, 36])

    mr = []
    for t in tables:
        if t["kind"] != "matching":
            continue
        h = [norm(x).lower() for x in t["header"]]
        for r in t["rows"]:
            vals, extra = {}, []
            for i, x in enumerate(h):
                if x in MATCH_COLS and x not in vals:
                    vals[x] = r[i] if i < len(r) else ""
                else:
                    extra.append(f"{t['header'][i]}={r[i] if i < len(r) else ''}")
            mr.append([t["section"], t["no"], t["page"], t["title"]]
                      + [_num(vals.get(c, "")) for c in MATCH_COLS] + ["; ".join(extra), t["images"][0]])
    _sheet(wb, "等長", ["章節", "表號", "頁", "標題", "Signal Group", "+/-", "Reference", "Within",
                     "Up to", "Length/Delay", "Min/Max/Range", "Min", "Max", "其他欄", "原圖"], mr,
           [36, 6, 6, 40, 14, 5, 14, 14, 16, 12, 12, 8, 8, 30, 36])

    vr = [[t["section"], t["no"], t["page"], t["title"], r[0], _num(r[1] if len(r) > 1 else ""), t["images"][0]]
          for t in tables if t["kind"] == "vias" for r in t["rows"]]
    _sheet(wb, "過孔數", ["章節", "表號", "頁", "標題", "訊號群", "最多過孔", "原圖"], vr, [36, 6, 6, 40, 20, 10, 36])

    sr = []
    for t in tables:
        if t["kind"] == "stackup":
            for r in t["rows"]:
                sr.append([t["no"], t["title"], t["page"]] + [_num(x) for x in r])
    hdr = next((t["header"] for t in tables if t["kind"] == "stackup"), [])
    _sheet(wb, "疊構", ["表號", "疊構", "頁"] + hdr, sr, [6, 60, 6] + [12] * len(hdr))

    ws = wb.create_sheet("全部表格")
    from openpyxl.styles import Font
    for t in tables:
        ws.append([f'Table {t["no"]}. {t["title"]}', f'p.{t["page"]}', t["section"], t["kind"], t["images"][0]])
        ws.cell(ws.max_row, 1).font = Font(bold=True, color="305496")
        ws.append(t["header"])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
        for r in t["rows"]:
            ws.append([_num(x) for x in r])
        ws.append([])
    ws.column_dimensions["A"].width = 40
    wb.save(out)


# ---------- 比對 ----------
def _is_val(s: str) -> bool:
    return bool(re.fullmatch(r"[-+]?\d+(?:\.\d+)?\s*(?:mm|um|mil|ohm|ps|%)?", s.strip(), re.I))


REF = re.compile(r"\b(on\s*page|page|table|figure)\s*\d+", re.I)


def _refnorm(s: str) -> str:
    """頁碼、表號、圖號改版必變，比對前抹掉；空白也不算差異。"""
    return re.sub(r"\s+", "", REF.sub(r"\1#", s or "")).lower()


def _row_keys(t: dict) -> dict:
    """列鍵：該列所有非數值的格子。數值改了列鍵不變，就能逐格比。"""
    out, seen = {}, Counter()
    for r in t["rows"]:
        k = " | ".join(norm(c) for c in r if c and not _is_val(c)) or "(純數值列)"
        k = REF.sub(r"\1 #", k)
        seen[k] += 1
        out[f"{k} #{seen[k]}" if seen[k] > 1 else k] = r
    return out


def _sig(t: dict) -> str:
    return norm(t["title"]).lower() or "#" + norm(" ".join(t["header"])).lower()


def align(A: list[dict], B: list[dict]):
    """依文件順序對齊兩版表格。改版會插入新章節、章節編號會位移，
    所以不用章節當鍵，改用標題序列做 diff 對齊；重複的通用標題（Notes、Max Number of vias）靠前後文定位。"""
    from difflib import SequenceMatcher
    sa, sb = [_sig(t) for t in A], [_sig(t) for t in B]
    pairs, gone, new = [], [], []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, sa, sb, autojunk=False).get_opcodes():
        if op == "equal":
            pairs += list(zip(range(i1, i2), range(j1, j2)))
            continue
        used = set()
        for i in range(i1, i2):  # 區塊內找最像的（標題小改也算同一張）
            best, score = None, 0.0
            for j in range(j1, j2):
                if j in used:
                    continue
                s = SequenceMatcher(None, sa[i], sb[j]).ratio()
                if A[i]["kind"] == B[j]["kind"] and s > score:
                    best, score = j, s
            if best is not None and score >= 0.85:
                pairs.append((i, best)); used.add(best)
            else:
                gone.append(i)
        new += [j for j in range(j1, j2) if j not in used]
    return pairs, gone, new


def diff(a_ws: Path, b_ws: Path, out: Path):
    A = json.loads((a_ws / "pdg_tables.json").read_text(encoding="utf-8"))
    B = json.loads((b_ws / "pdg_tables.json").read_text(encoding="utf-8"))
    pairs, gone_i, new_i = align(A, B)
    absimg = lambda ws, t: str((ws / t["images"][0]).resolve()) if t["images"][0] else ""
    changes, add_rows, del_rows, hdr_chg = [], [], [], []
    is_hist = lambda t: "revision history" in t["title"].lower() or re.search(
        r"revision\s*number|release\s*date", " ".join(t["header"]), re.I)
    for i, j in pairs:
        ta, tb = A[i], B[j]
        if is_hist(ta) or is_hist(tb):
            continue
        imgs = [absimg(a_ws, ta), absimg(b_ws, tb)]
        if [_refnorm(x) for x in ta["header"]] != [_refnorm(x) for x in tb["header"]]:
            hdr_chg.append([tb["section"], tb["title"], ta["page"], tb["page"],
                            " | ".join(ta["header"]), " | ".join(tb["header"])])
            continue
        # 表外附註只比總長度這類數值行，其他附註 MinerU 歸屬不穩定，比了全是假差異
        tl = lambda t: [x for x in t.get("caption_extra", []) if re.search(r"total.*\d", x, re.I)]
        ca, cb = tl(ta), tl(tb)
        if ca and cb and [_refnorm(x) for x in ca] != [_refnorm(x) for x in cb]:
            changes.append([tb["section"], tb["no"], tb["title"], "（表外總長）", "caption",
                            " / ".join(ca), " / ".join(cb), ta["page"], tb["page"], *imgs])
        ra, rb = _row_keys(ta), _row_keys(tb)

        def cmp(ka, kb, label):
            seen_pair = set()
            for i, (x, y) in enumerate(zip(ra[ka], rb[kb])):
                if _refnorm(x) != _refnorm(y) and (x, y) not in seen_pair:
                    seen_pair.add((x, y))  # 合併格展開後同一段字會重複出現在好幾欄
                    changes.append([tb["section"], tb["no"], tb["title"], label, tb["header"][i], x, y,
                                    ta["page"], tb["page"], *imgs])

        for rk in ra.keys() & rb.keys():
            cmp(rk, rk, rk)
        # 列的文字也改了（例如 Tline Spec 的適用介面清單多一項），再用相似度配對一次，數值才不會被埋進新增／刪除列
        from difflib import SequenceMatcher
        left_a = [k for k in ra if k not in rb]
        left_b = [k for k in rb if k not in ra]
        for ka in list(left_a):
            fa = norm(ra[ka][0]).lower()
            best, score = None, 0.0
            for kb in left_b:
                if norm(rb[kb][0]).lower() != fa:
                    continue
                s = SequenceMatcher(None, ka, kb).ratio()
                if s > score:
                    best, score = kb, s
            if best is not None and score >= 0.6:
                cmp(ka, best, f"{best}（列文字也改）")
                left_a.remove(ka); left_b.remove(best)
        for rk in left_b:
            add_rows.append([tb["section"], tb["title"], tb["page"], rk, " | ".join(rb[rk])])
        for rk in left_a:
            del_rows.append([ta["section"], ta["title"], ta["page"], rk, " | ".join(ra[rk])])
    new_t = [[B[j]["section"], B[j]["no"], B[j]["title"], B[j]["page"], B[j]["kind"]] for j in new_i]
    gone_t = [[A[i]["section"], A[i]["no"], A[i]["title"], A[i]["page"], A[i]["kind"]] for i in gone_i]
    for lst in (changes, add_rows, del_rows, new_t, gone_t, hdr_chg):
        lst.sort(key=lambda r: (str(r[0]), str(r[1]), str(r[2])))

    wb, *_ = _wb()
    wb.remove(wb.active)
    summ = [["舊版", a_ws.name, len(A)], ["新版", b_ws.name, len(B)],
            ["數值變更（格）", len(changes), ""], ["新增列", len(add_rows), ""], ["刪除列", len(del_rows), ""],
            ["新增表", len(new_t), ""], ["刪除表", len(gone_t), ""], ["表頭變更", len(hdr_chg), ""],
            ["說明", "表格以「章節名稱＋標題＋出現次序」配對，列以非數值格配對。文字改寫會顯示成刪除＋新增；"
                    "兩版解析結果不同也會造成假差異，數值變更請點原圖確認。", ""]]
    _sheet(wb, "摘要", ["項目", "值", "表格數"], summ, [16, 60, 10])
    _sheet(wb, "數值變更", ["章節", "新表號", "標題", "列", "欄", "舊值", "新值", "舊頁", "新頁", "舊原圖", "新原圖"],
           changes, [34, 7, 50, 30, 16, 12, 12, 6, 6, 30, 30])
    _sheet(wb, "新增列", ["章節", "標題", "新頁", "列鍵", "內容"], add_rows, [34, 50, 6, 30, 60])
    _sheet(wb, "刪除列", ["章節", "標題", "舊頁", "列鍵", "內容"], del_rows, [34, 50, 6, 30, 60])
    _sheet(wb, "新增表", ["章節", "表號", "標題", "頁", "類型"], new_t, [34, 7, 60, 6, 10])
    _sheet(wb, "刪除表", ["章節", "表號", "標題", "頁", "類型"], gone_t, [34, 7, 60, 6, 10])
    _sheet(wb, "表頭變更", ["章節", "標題", "舊頁", "新頁", "舊表頭", "新表頭"], hdr_chg, [34, 50, 6, 6, 50, 50])
    wb.save(out)
    return {"changes": len(changes), "add_rows": len(add_rows), "del_rows": len(del_rows),
            "new_tables": len(new_t), "gone_tables": len(gone_t), "header_changed": len(hdr_chg)}


def main():
    ap = argparse.ArgumentParser(description="Intel PDG 表格抽取與改版比對")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract"); e.add_argument("ws")
    d = sub.add_parser("diff"); d.add_argument("old"); d.add_argument("new"); d.add_argument("-o", "--out")
    a = ap.parse_args()
    if a.cmd == "extract":
        ws = Path(a.ws)
        tables = extract(ws)
        (ws / "pdg_tables.json").write_text(json.dumps(tables, ensure_ascii=False, indent=1), encoding="utf-8")
        write_xlsx(tables, ws / "pdg_tables.xlsx", ws.name)
        k = Counter(t["kind"] for t in tables)
        print(f"{len(tables)} 個表格 → {ws / 'pdg_tables.xlsx'}")
        print("  " + "，".join(f"{x} {n}" for x, n in k.most_common()))
    else:
        old, new = Path(a.old), Path(a.new)
        out = Path(a.out) if a.out else new.parent / f"diff_{old.name}__{new.name}.xlsx"
        r = diff(old, new, out)
        print(f"→ {out}")
        print("  " + "，".join(f"{k} {v}" for k, v in r.items()))


if __name__ == "__main__":
    main()
