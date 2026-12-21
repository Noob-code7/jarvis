"""Phase 2 everyday local automation helpers:
- Safe file ops (rename, move, Recycle-Bin delete, organize_folder with dry-run)
- PDF reading & creation (pypdf + fpdf2)
- Headless web search (DuckDuckGo), page fetching/text extraction, and arXiv paper research
"""
from __future__ import annotations

import datetime as _dt
import html
import os
import re
import shutil
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

import httpx

NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_NAMED_FOLDERS = {
    "desktop": "Desktop",
    "documents": "Documents",
    "docs": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "photos": "Pictures",
    "videos": "Videos",
    "music": "Music",
    "onedrive": "OneDrive",
}

_EXT_CATEGORIES = {
    "PDFs": {".pdf"},
    "Documents": {".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".csv", ".xls", ".xlsx", ".ppt", ".pptx"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".ico"},
    "Videos": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv"},
    "Audio": {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2"},
    "Code": {".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".html", ".css", ".json", ".yaml", ".yml", ".sql", ".ps1", ".sh"},
    "Installers": {".exe", ".msi", ".msix", ".bat", ".dmg"},
}


def resolve_user_path(raw: str, default_dir: str = "") -> Path:
    """Expand named folders ('Downloads', 'Desktop', ...), '~', or relative names."""
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return Path("")
    low = s.lower().rstrip("\\/")
    home = Path(os.path.expanduser("~"))
    if low in _NAMED_FOLDERS:
        return home / _NAMED_FOLDERS[low]
    if low in ("home", "user", "user folder"):
        return home
    # Check "downloads/foo.pdf" style prefix
    m = re.match(r"^(desktop|documents|docs|downloads|pictures|photos|videos|music|onedrive)[\\/](.+)$", s, re.I)
    if m:
        return home / _NAMED_FOLDERS[m.group(1).lower()] / m.group(2)
    p = Path(os.path.expanduser(s))
    if not p.is_absolute() and default_dir:
        return home / _NAMED_FOLDERS.get(default_dir.lower(), default_dir) / p
    return p


def _find_unique_dest(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(1, 500):
        cand = dest.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists():
            return cand
    return dest


# ---------------------------------------------------------------------------
# File management
# ---------------------------------------------------------------------------
def rename_file_op(path: str, new_name: str) -> str:
    src = resolve_user_path(path)
    if not src or not src.exists():
        return f"File or folder not found: {path}"
    nn = str(new_name or "").strip().strip('"').strip("'")
    if not nn or any(ch in nn for ch in '\\/:*?"<>|'):
        return f"Invalid new name: {new_name!r}"
    # Keep original extension if user omitted it on a file
    if src.is_file() and src.suffix and Path(nn).suffix == "":
        nn = nn + src.suffix
    dst = src.with_name(nn)
    if dst.exists():
        return f"Cannot rename: '{dst.name}' already exists in {src.parent}."
    try:
        src.rename(dst)
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't rename '{src.name}': {exc}"
    if dst.exists() and not src.exists():
        return f"Renamed '{src.name}' to '{dst.name}' in {dst.parent}."
    return f"Tried to rename '{src.name}', but verification failed."


def move_file_op(source: str, destination: str) -> str:
    src = resolve_user_path(source)
    if not src or not src.exists():
        return f"Source not found: {source}"
    dst_raw = resolve_user_path(destination)
    if not dst_raw:
        return f"Invalid destination: {destination}"
    if dst_raw.exists() and dst_raw.is_dir():
        dst = _find_unique_dest(dst_raw / src.name)
    elif not dst_raw.suffix and not dst_raw.exists():
        dst_raw.mkdir(parents=True, exist_ok=True)
        dst = _find_unique_dest(dst_raw / src.name)
    else:
        dst_raw.parent.mkdir(parents=True, exist_ok=True)
        dst = _find_unique_dest(dst_raw)
    try:
        final = Path(shutil.move(str(src), str(dst)))
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't move '{src.name}': {exc}"
    if final.exists():
        return f"Moved '{src.name}' to '{final}'."
    return f"Tried to move '{src.name}', but verification failed."


def send_to_recycle_bin(target: Path) -> str:
    """Safely send a file or folder to the Windows Recycle Bin (never permanent rm)."""
    if not target.exists():
        return f"Not found: {target}"
    escaped = str(target.resolve()).replace("'", "''")
    if target.is_dir():
        ps = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory('{escaped}', 'OnlyErrorDialogs', 'SendToRecycleBin')"
        )
    else:
        ps = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile('{escaped}', 'OnlyErrorDialogs', 'SendToRecycleBin')"
        )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=NO_WINDOW,
        )
        if r.returncode != 0:
            err = (r.stderr or r.stdout).strip()[:200]
            return f"Couldn't move '{target.name}' to Recycle Bin: {err}"
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't delete '{target.name}': {exc}"
    if not target.exists():
        return f"Moved '{target.name}' to the Recycle Bin."
    return f"Tried to move '{target.name}' to the Recycle Bin, but it still exists."


def _category_for(p: Path) -> str:
    ext = p.suffix.lower()
    for cat, exts in _EXT_CATEGORIES.items():
        if ext in exts:
            return cat
    return "Other"


def plan_organize_folder(folder: str) -> tuple[Path | None, dict[str, list[Path]], str]:
    root = resolve_user_path(folder)
    if not root or not root.exists() or not root.is_dir():
        return None, {}, f"Folder not found: {folder}"
    plan: dict[str, list[Path]] = {}
    for item in root.iterdir():
        if not item.is_file() or item.name.startswith(".") or item.name.lower() in ("desktop.ini", "thumbs.db"):
            continue
        cat = _category_for(item)
        plan.setdefault(cat, []).append(item)
    if not plan:
        return root, {}, f"No loose files to organize in {root}."
    return root, plan, ""


def execute_organize_folder(root: Path, plan: dict[str, list[Path]]) -> str:
    moved = 0
    errors = 0
    for cat, files in plan.items():
        dest_dir = root / cat
        dest_dir.mkdir(exist_ok=True)
        for f in files:
            if not f.exists():
                continue
            try:
                dst = _find_unique_dest(dest_dir / f.name)
                shutil.move(str(f), str(dst))
                if dst.exists():
                    moved += 1
                else:
                    errors += 1
            except Exception:
                errors += 1
    summary = f"Organized {moved} file(s) into {len(plan)} category folder(s) inside {root}."
    if errors:
        summary += f" ({errors} failed.)"
    return summary


# ---------------------------------------------------------------------------
# PDF reading & creation
# ---------------------------------------------------------------------------
def read_pdf_op(path: str, max_pages: int = 10, max_chars: int = 4000) -> str:
    from pypdf import PdfReader

    p = resolve_user_path(path, default_dir="Documents")
    if not p.exists() or not p.is_file():
        return f"PDF not found: {path}"
    try:
        reader = PdfReader(str(p))
        total = len(reader.pages)
        take = max(1, min(total, int(max_pages or 10)))
        parts: list[str] = []
        used = 0
        for i in range(take):
            txt = (reader.pages[i].extract_text() or "").strip()
            if not txt:
                continue
            chunk = f"[Page {i + 1}]\n{txt}"
            parts.append(chunk)
            used += len(chunk)
            if used >= max_chars:
                break
        if not parts:
            return f"PDF '{p.name}' has {total} page(s), but no extractable text was found (it may be scanned images)."
        joined = "\n\n".join(parts)
        trunc = " ...[truncated]" if len(joined) > max_chars or take < total else ""
        return f"PDF '{p.name}' ({total} page(s)):\n{joined[:max_chars]}{trunc}"
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't read PDF '{p.name}': {exc}"


def _pdf_safe_text(text: str) -> str:
    """Convert smart quotes/dashes/bullets and strip unsupported chars for built-in PDF fonts."""
    trans = str.maketrans(
        {
            "\u2018": "'",
            "\u2019": "'",
            "\u201c": '"',
            "\u201d": '"',
            "\u2013": "-",
            "\u2014": "--",
            "\u2026": "...",
            "\u2022": "-",
            "\u00a0": " ",
        }
    )
    return str(text or "").translate(trans).encode("latin-1", "replace").decode("latin-1")


def create_pdf_op(path: str, title: str, content: str) -> str:
    from fpdf import FPDF

    raw = str(path or "").strip()
    if not raw:
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", (title or "document").strip())[:40].strip("_") or "document"
        raw = f"{slug}.pdf"
    if not raw.lower().endswith(".pdf"):
        raw += ".pdf"
    p = resolve_user_path(raw, default_dir="Documents")
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()
        if title:
            pdf.set_font("Helvetica", "B", 16)
            pdf.multi_cell(0, 9, _pdf_safe_text(title))
            pdf.ln(3)
        pdf.set_font("Helvetica", "", 11)
        for para in str(content or "").splitlines():
            line = _pdf_safe_text(para)
            if not line.strip():
                pdf.ln(4)
            else:
                pdf.multi_cell(0, 6.2, line)
        pdf.output(str(p))
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't create PDF '{p}': {exc}"
    if p.exists() and p.stat().st_size > 0:
        return f"Created PDF '{p.name}' ({p.stat().st_size} bytes) at {p}."
    return f"Tried to create PDF '{p}', but verification failed."


# ---------------------------------------------------------------------------
# Web search, page fetch & arXiv paper research
# ---------------------------------------------------------------------------
class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._skip = 0
        self._in_title = False
        self.title: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif t == "title":
            self._in_title = True
        elif t in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg") and self._skip > 0:
            self._skip -= 1
        elif t == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._skip > 0:
            return
        if self._in_title:
            self.title.append(data)
        self.parts.append(data)


def _strip_html(raw_html: str) -> tuple[str, str]:
    ext = _TextExtractor()
    ext.feed(raw_html)
    title = " ".join("".join(ext.title).split()).strip()
    body = "".join(ext.parts)
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n", body).strip()
    return title, body


def _unwrap_ddg_url(href: str) -> str:
    if "uddg=" in href:
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            if qs.get("uddg"):
                return qs["uddg"][0]
        except Exception:
            pass
    if href.startswith("//"):
        return "https:" + href
    return href


def web_search_op(query: str, max_results: int = 5) -> str:
    q = str(query or "").strip()
    if not q:
        return "No search query was given."
    n = max(1, min(10, int(max_results or 5)))
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        r = httpx.post(
            "https://html.duckduckgo.com/html/",
            data={"q": q},
            headers=headers,
            timeout=12.0,
            follow_redirects=True,
        )
        if r.status_code != 200:
            return f"Web search failed: HTTP {r.status_code}"
        text = r.text
        blocks = re.findall(
            r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
            r'(?:<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>)?',
            text,
            re.S | re.I,
        )
        if not blocks:
            return f"No web results found for {q!r}."
        lines = [f"Web search results for {q!r}:"]
        for i, (href, raw_title, sn1, sn2) in enumerate(blocks[:n], 1):
            url = _unwrap_ddg_url(html.unescape(href))
            title = " ".join(re.sub(r"<[^>]+>", "", html.unescape(raw_title)).split())
            snip_raw = sn1 or sn2 or ""
            snip = " ".join(re.sub(r"<[^>]+>", "", html.unescape(snip_raw)).split())
            line = f"{i}. {title} — {url}"
            if snip:
                line += f"\n   {snip[:220]}"
            lines.append(line)
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001
        return f"Web search failed: {exc}"


def fetch_page_op(url: str, max_chars: int = 3500) -> str:
    u = str(url or "").strip()
    if not u:
        return "No URL was given."
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        r = httpx.get(u, headers=headers, timeout=14.0, follow_redirects=True)
        if r.status_code != 200:
            return f"Couldn't fetch {u}: HTTP {r.status_code}"
        ctype = (r.headers.get("content-type") or "").lower()
        if "pdf" in ctype:
            return f"{u} is a PDF file ({len(r.content)} bytes). Download it or open it in the browser to read."
        title, body = _strip_html(r.text)
        if not body:
            return f"Fetched {u} ({title!r}), but no readable text was found."
        trunc = " ...[truncated]" if len(body) > max_chars else ""
        return f"{title!r} ({u}):\n{body[:max_chars]}{trunc}"
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't fetch {u}: {exc}"


def search_papers_op(query: str, max_results: int = 5, save_as: str = "") -> str:
    q = str(query or "").strip()
    if not q:
        return "No research topic was given."
    n = max(1, min(10, int(max_results or 5)))
    url = (
        "https://export.arxiv.org/api/query?search_query=all:"
        + urllib.parse.quote_plus(q)
        + f"&sortBy=relevance&sortOrder=descending&max_results={n}"
    )
    try:
        r = httpx.get(url, timeout=15.0, headers={"User-Agent": "JarvisLocalAssistant/0.1"})
        if r.status_code != 200:
            return f"arXiv search failed: HTTP {r.status_code}"
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        root = ET.fromstring(r.text)
        entries = root.findall("atom:entry", ns)
        if not entries:
            return f"No papers found on arXiv for {q!r}."
        papers: list[dict] = []
        for e in entries:
            title = " ".join((e.findtext("atom:title", "", ns) or "").split())
            summary = " ".join((e.findtext("atom:summary", "", ns) or "").split())
            pub = (e.findtext("atom:published", "", ns) or "")[:10]
            authors = [a.findtext("atom:name", "", ns) for a in e.findall("atom:author", ns) if a.findtext("atom:name", "", ns)]
            link = (e.findtext("atom:id", "", ns) or "").strip()
            pdf_link = ""
            for lk in e.findall("atom:link", ns):
                if lk.attrib.get("title") == "pdf":
                    pdf_link = lk.attrib.get("href", "")
                    break
            papers.append({"title": title, "authors": authors, "date": pub, "summary": summary, "link": link, "pdf": pdf_link})

        lines = [f"Research papers for {q!r} (arXiv, {_dt.date.today().isoformat()}):"]
        for i, pp in enumerate(papers, 1):
            auth = ", ".join(pp["authors"][:4]) + (" et al." if len(pp["authors"]) > 4 else "")
            lines.append(
                f"{i}. {pp['title']} ({pp['date']})\n"
                f"   Authors: {auth}\n"
                f"   Link: {pp['link']}" + (f" | PDF: {pp['pdf']}" if pp["pdf"] else "") + "\n"
                f"   Summary: {pp['summary'][:320]}"
            )
        report = "\n\n".join(lines)

        saved_msg = ""
        if str(save_as or "").strip():
            sa = str(save_as).strip()
            if sa.lower().endswith(".pdf"):
                saved_msg = "\n\n" + create_pdf_op(sa, f"Research Brief: {q}", report)
            else:
                if not sa.lower().endswith(".md") and not sa.lower().endswith(".txt"):
                    sa += ".md"
                out_p = resolve_user_path(sa, default_dir="Documents")
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(report + "\n", encoding="utf-8")
                saved_msg = f"\n\nSaved research brief to {out_p}."
        return report + saved_msg
    except Exception as exc:  # noqa: BLE001
        return f"arXiv search failed: {exc}"
