"""plugins/excel_rapor.py - An Excel report routine, by voice, through Excel itself:

  paste_report   the newest downloaded report goes into the open workbook
  export_values  a sheet goes to an empty workbook as values (the "123" paste), then
                 its formats and column widths, and is saved to a folder
  save_flow / run_flow / list_flows   both steps under one name, with a template

The cells never reach the assistant: it hears only file names, row counts and
column headings that do not match."""
import json
import re
import shutil
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
FLOWS = ROOT / "is_akislari.json"
BACKUPS = ROOT / "excel_yedek"
VALUES, FORMATS, WIDTHS, VALUES_AND_NUMBERS = -4163, -4122, 8, 12
KINDS = (".xlsx", ".xls", ".xlsm", ".csv")

PLUGIN = {
    "name": "excel_report",
    "description": (
        "Does the user's report work in Excel. paste_report: paste the newest downloaded report "
        "(Salesforce export) into the workbook open in Excel. export_values: copy a sheet to an empty "
        "workbook as values ('1 2 3 \u015feklinde', 'de\u011fer olarak yap\u0131\u015ft\u0131r'), then its formats, "
        "and save it to a folder. run_flow: run a saved routine by name, start to finish. save_flow: remember "
        "a routine; ask for its name, template file, target sheet and cell, output sheet and folder first. "
        "list_flows: names of the saved ones. To only start Excel use open_app. Works in the background and "
        "reports by itself. Never read out or ask for the data in the cells."),
    "parameters": {"type": "OBJECT", "properties": {
        "action": {"type": "STRING", "description": "paste_report | export_values | run_flow | save_flow | list_flows"},
        "name": {"type": "STRING", "description": "Name of the routine"},
        "template": {"type": "STRING", "description": "save_flow: full path of the workbook with the usual layout"},
        "file_filter": {"type": "STRING", "description": "Part of the report's file name, such as 'report'"},
        "report_link": {"type": "STRING", "description": "save_flow: address of the Salesforce report, optional"},
        "sheet": {"type": "STRING", "description": "Sheet the report is pasted into. Empty: the active one"},
        "cell": {"type": "STRING", "description": "Cell where the DATA starts, under the headings. Default A2"},
        "output_sheet": {"type": "STRING", "description": "Sheet exported as values. Empty: the active one"},
        "folder": {"type": "STRING", "description": "Folder to save to: full path, desktop, documents"},
        "file_name": {"type": "STRING", "description": "Name of the saved file, without extension"}},
        "required": ["action"]},
}
_busy = threading.Lock()


class Stop(Exception):
    """A reason to stop, in Turkish, for the user."""


def norm(v) -> str:
    return " ".join(str(v if v is not None else "").replace("\u0130", "i").replace("I", "\u0131").lower().split())


def newest(folder: Path, part: str = "", after: float = 0.0):
    found = [p for p in folder.glob("*") if p.is_file() and p.suffix.lower() in KINDS
             and not p.name.startswith("~$") and norm(part) in norm(p.name) and p.stat().st_mtime > after]
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def heading_row(rows, wanted) -> int:
    """Index of the row of `rows` that carries the headings `wanted`, in the same order; -1 if none."""
    want = [norm(w) for w in wanted]
    for i, r in enumerate(rows):
        if [norm(c) for c in list(r)[:len(want)]] == want:
            return i
    return -1


def free_name(folder: Path, stem: str) -> Path:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", stem).strip(" .") or "Rapor"
    p, n = folder / f"{stem}.xlsx", 2
    while p.exists():
        p, n = folder / f"{stem} ({n}).xlsx", n + 1
    return p


def place(raw: str, must_exist=True, writable=False) -> Path:
    from actions import file_controller as fc
    p = fc._to_look_at(fc._resolve_path(raw))
    if not (fc._is_safe_path(p) if writable else fc._is_readable_path(p)):
        raise Stop(f"{p} korumal\u0131 bir konum")
    if must_exist and not p.exists():
        raise Stop(f"{p} bulunamad\u0131")
    return p.resolve()


def flows() -> dict:
    try:
        return json.loads(FLOWS.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ── Excel itself ─────────────────────────────────────────────────────────────
def rows_of(value):
    return value if isinstance(value, tuple) else ((value,),)


def get_excel(start: bool):
    import win32com.client as w
    try:
        return w.GetActiveObject("Excel.Application")
    except Exception:
        if not start:
            raise Stop("a\u00e7\u0131k bir Excel dosyas\u0131 yok")
        xl = w.Dispatch("Excel.Application")
        xl.Visible = True
        return xl


def sheet_of(wb, name):
    if not name:
        return wb.ActiveSheet
    for s in wb.Worksheets:
        if norm(s.Name) == norm(name):
            return s
    raise Stop(f"{name} adl\u0131 sayfa yok; sayfalar: " + ", ".join(s.Name for s in wb.Worksheets))


def open_report(xl, path: Path, tmp: list):
    if path.suffix.lower() != ".csv":
        return xl.Workbooks.Open(str(path), UpdateLinks=0, ReadOnly=True)
    # Opened as .csv, Excel guesses the alphabet and spoils Turkish letters.
    raw = path.read_bytes()
    try:
        raw.decode("utf-8")
        origin = 65001
    except UnicodeDecodeError:
        origin = 1254
    first = raw.split(b"\n", 1)[0]
    copy = Path(tempfile.mkdtemp(prefix="jarvis_")) / (path.stem + ".txt")
    shutil.copy(path, copy)
    tmp.append(copy.parent)
    semi = first.count(b";") > first.count(b",")
    xl.Workbooks.OpenText(str(copy), Origin=origin, DataType=1, TextQualifier=1, Semicolon=semi, Comma=not semi,
                          Tab=False, Space=False)
    return xl.ActiveWorkbook


def paste_report(xl, wb, path: Path, sheet: str, cell: str) -> int:
    ws = sheet_of(wb, sheet)
    if not re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,6}", cell):
        raise Stop(f"{cell} ge\u00e7erli bir h\u00fccre de\u011fil")
    start = ws.Range(cell)
    if start.Row < 2:
        raise Stop("veri, ba\u015fl\u0131klar\u0131n alt\u0131ndan ba\u015flamal\u0131; \u00f6rne\u011fin A2")
    tmp, src = [], None
    try:
        src = open_report(xl, path, tmp)
        s = src.Worksheets(1)
        used = s.UsedRange
        last_r, last_c = used.Row + used.Rows.Count - 1, used.Column + used.Columns.Count - 1
        top = rows_of(s.Range(s.Cells(1, 1), s.Cells(min(25, last_r), last_c)).Value)
        above = rows_of(ws.Range(ws.Cells(start.Row - 1, start.Column),
                                 ws.Cells(start.Row - 1, start.Column + last_c - 1)).Value)[0]
        width = next((i for i, h in enumerate(above) if not norm(h)), len(above))
        if not width:
            raise Stop(f"{ws.Name} sayfas\u0131nda {cell} h\u00fccresinin \u00fcst\u00fcnde ba\u015fl\u0131k yok")
        head = heading_row(top, above[:width])
        if head < 0:
            theirs = {norm(c) for r in top for c in r}
            missing = [str(h) for h in above[:width] if norm(h) not in theirs]
            raise Stop("rapordaki s\u00fctunlar \u015fablonla ayn\u0131 de\u011fil; "
                       + ("raporda olmayanlar: " + ", ".join(missing[:8]) if missing else "s\u0131ralar\u0131 farkl\u0131"))
        count = last_r - (head + 1)
        if count < 1:
            raise Stop("raporda veri yok")
        # what is about to be replaced is kept first, then only these columns are emptied
        BACKUPS.mkdir(exist_ok=True)
        wb.SaveCopyAs(str(BACKUPS / f"{datetime.now():%Y%m%d_%H%M%S}_{wb.Name}"))
        old_last = ws.UsedRange.Row + ws.UsedRange.Rows.Count - 1
        if old_last >= start.Row:
            ws.Range(start, ws.Cells(old_last, start.Column + width - 1)).ClearContents()
        s.Range(s.Cells(head + 2, 1), s.Cells(last_r, width)).Copy()
        start.PasteSpecial(VALUES_AND_NUMBERS)
        xl.CutCopyMode = False
        return count
    finally:
        if src is not None:
            src.Close(False)
        for d in tmp:
            shutil.rmtree(d, ignore_errors=True)


def export_values(xl, wb, sheet: str, folder: Path, stem: str) -> tuple:
    ws = sheet_of(wb, sheet)
    xl.Calculate()
    used = ws.UsedRange
    new = xl.Workbooks.Add(-4167)                  # one empty sheet
    try:
        out = new.Worksheets(1)
        out.Name = ws.Name
        spot = out.Cells(used.Row, used.Column)
        used.Copy()
        for kind in (VALUES, FORMATS, WIDTHS):     # 1 2 3, then the formats, then the widths
            spot.PasteSpecial(kind)
        xl.CutCopyMode = False
        try:
            bad = out.UsedRange.SpecialCells(2, 16).Count   # constants that are errors: #YOK, #BA\u015eV!
        except Exception:
            bad = 0
        try:
            from memory.config_manager import load_api_keys
            new.BuiltinDocumentProperties("Author").Value = load_api_keys().get("user_name") or ""
        except Exception:
            pass
        target = free_name(folder, stem)
        new.SaveAs(str(target), 51)
        return target, used.Rows.Count, bad
    except Exception:
        new.Close(False)
        raise


def saved_text(target, rows, bad) -> str:
    return (f"{rows} sat\u0131r de\u011fer ve bi\u00e7im olarak kaydedildi: {target}"
            + (f". D\u0130KKAT: {bad} h\u00fccrede form\u00fcl hatas\u0131 var" if bad else ""))


def run_flow(flow: dict) -> str:
    downloads = Path.home() / "Downloads"
    report = None
    if flow.get("report_link"):
        started = time.time()
        webbrowser.open(flow["report_link"])       # the user's own browser, signed in as themselves
        while time.time() - started < 300:
            time.sleep(2)
            report = newest(downloads, flow.get("file_filter", ""), started)
            if report:
                time.sleep(2)
                break
        if not report:
            raise Stop("be\u015f dakika i\u00e7inde \u0130ndirilenler'e yeni rapor gelmedi")
    report = report or newest(downloads, flow.get("file_filter", ""))
    if not report:
        raise Stop("\u0130ndirilenler'de uygun rapor yok")
    age = (time.time() - report.stat().st_mtime) / 3600
    if age > 24:
        raise Stop(f"en yeni rapor {report.name} ama {age / 24:.0f} g\u00fcnl\u00fck; \u00f6nce yenisini indir")
    folder = place(flow["folder"], writable=True)
    template = place(flow["template"])
    xl = get_excel(True)
    wb = xl.Workbooks.Open(str(template), UpdateLinks=0, ReadOnly=True)     # the template itself never changes
    try:
        count = paste_report(xl, wb, report, flow.get("sheet", ""), flow.get("cell") or "A2")
        done = export_values(xl, wb, flow.get("output_sheet", ""), folder,
                             f"{flow['file_name']} {datetime.now():%d.%m.%Y}")
    finally:
        wb.Close(False)
    return f"{report.name} raporundan {count} sat\u0131r \u015fablona yap\u0131\u015ft\u0131r\u0131ld\u0131. " + saved_text(*done)


def _job(player, work):
    ok, text = True, ""
    try:
        import pythoncom
        pythoncom.CoInitialize()
        try:
            text = work()
        finally:
            pythoncom.CoUninitialize()
    except Stop as e:
        ok, text = False, f"\u0130\u015flem yap\u0131lmad\u0131: {e}."
    except ImportError:
        ok, text = False, "Excel ba\u011flant\u0131s\u0131 i\u00e7in pywin32 paketi eksik."
    except Exception as e:
        ok, text = False, f"Excel hata verdi: {str(e)[:200]}. H\u00fccre d\u00fczenleme a\u00e7\u0131k kald\u0131ysa Esc'e bas."
    finally:
        _busy.release()
    if player:
        try:
            player.show_content("EXCEL", text)
        except Exception:
            pass
        say = getattr(player, "request_say", None)
        if say:
            say("[TOOL_RESULT] The Excel job " + ("finished" if ok else "did NOT succeed")
                + ". Tell the user in one or two short Turkish sentences. Do not call any tools.\n" + text)


def run(parameters: dict, player=None, session_memory=None) -> str:
    g = lambda k, d="": str(parameters.get(k) or d).strip()
    action, name = g("action").lower(), g("name")
    try:
        if action == "list_flows":
            return "Saved routines: " + (", ".join(flows()) or "none yet")
        if action == "save_flow":
            missing = [k for k in ("name", "template", "folder") if not g(k)]
            if missing:
                return "Ask the user for: " + ", ".join(missing)
            link = g("report_link")
            if link and (urlparse(link).scheme != "https" or not re.search(
                    r"(^|\.)(salesforce|force)\.com$", urlparse(link).hostname or "")):
                return "The link must be an https address on salesforce.com or force.com."
            template = place(g("template"))
            if template.suffix.lower() not in (".xlsx", ".xlsm"):
                return "The template must be an .xlsx or .xlsm file."
            data = flows()
            data[name] = {"template": str(template), "folder": str(place(g("folder"), writable=True)),
                          "file_filter": g("file_filter"), "report_link": link, "sheet": g("sheet"),
                          "cell": g("cell", "A2").upper(), "output_sheet": g("output_sheet"),
                          "file_name": g("file_name", name)}
            FLOWS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return f"Saved. From now on '{name}' runs the whole routine."
        if action == "run_flow":
            flow = next((f for n, f in flows().items() if norm(n) == norm(name)), None)
            if flow is None:
                return "No routine of that name. Saved ones: " + (", ".join(flows()) or "none")
            work = lambda: run_flow(flow)
        elif action == "paste_report":
            def work():
                report = newest(Path.home() / "Downloads", g("file_filter"))
                if not report:
                    raise Stop("\u0130ndirilenler'de uygun rapor yok")
                xl = get_excel(False)
                if xl.ActiveWorkbook is None:
                    raise Stop("a\u00e7\u0131k bir Excel dosyas\u0131 yok")
                n = paste_report(xl, xl.ActiveWorkbook, report, g("sheet"), g("cell", "A2"))
                return f"{report.name} raporundan {n} sat\u0131r yap\u0131\u015ft\u0131r\u0131ld\u0131, dosya hen\u00fcz kaydedilmedi"
        elif action == "export_values":
            folder = place(g("folder", "desktop"), writable=True)

            def work():
                xl = get_excel(False)
                if xl.ActiveWorkbook is None:
                    raise Stop("a\u00e7\u0131k bir Excel dosyas\u0131 yok")
                stem = g("file_name") or f"{Path(xl.ActiveWorkbook.Name).stem} {datetime.now():%d.%m.%Y}"
                return saved_text(*export_values(xl, xl.ActiveWorkbook, g("output_sheet") or g("sheet"), folder, stem))
        else:
            return "Unknown action."
    except Stop as e:
        return f"Not done: {e}"
    if not _busy.acquire(blocking=False):
        return "Excel is still busy with the previous job."
    threading.Thread(target=_job, args=(player, work), daemon=True, name="excel-rapor").start()
    return "Started; the result comes by itself. Say so in a few words."
