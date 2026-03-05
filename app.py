# -*- coding: utf-8 -*-
"""
MOJOIN 小說自動拆書工具 — Streamlit 版
依 epub_split_by_chapter_number+name.py 邏輯：拆書後打包成 ZIP 供下載。
"""

import io
import re
import tempfile
import zipfile
from pathlib import Path

import streamlit as st

try:
    import ebooklib
    from ebooklib import epub
    from bs4 import BeautifulSoup
except ImportError:
    st.error("請安裝依賴：`pip install ebooklib beautifulsoup4`")
    st.stop()

# 章節標題辨識（可選）
CHAPTER_PATTERNS = [
    re.compile(r"^[\s　]*第[一二三四五六七八九十百零〇0-9]+章"),
    re.compile(r"^[\s　]*\d+[、．.]"),
]
ALLOWED_TAGS = {"p", "br", "b", "i"}
SPLIT_FILE_PATTERN = re.compile(r"index_split_\d+\.(html?|xhtml?)", re.I)


def _clean_inner_html(html_str):
    """
    清理單一段落內層：移除 span/div，只保留 b, i, br 並移除屬性。
    回傳純淨的內層 HTML 字串（供放進 <p>...</p>）。
    """
    if not html_str or not str(html_str).strip():
        return ""
    try:
        frag = BeautifulSoup(str(html_str), "html.parser")
        for tag in list(frag.find_all(["span", "div"])):
            try:
                tag.unwrap()
            except Exception:
                pass
        for tag in reversed(list(frag.find_all(True))):
            if tag.name not in {"b", "i", "br"}:
                try:
                    tag.unwrap()
                except Exception:
                    pass
        for tag in frag.find_all(["b", "i", "br"]):
            tag.attrs = {}
        inner = "".join(str(c) for c in frag.children)
        # 去掉開頭與結尾的半形空白與全形空白（\u3000），避免每段前後殘留縮排
        inner = inner.strip(" 　")
        return inner
    except Exception:
        return ""


def clean_body_html(soup):
    """
    重新整理 body 內文字，套用排版規則：
    - 第一行（標題）：<p>標題文字</p> <br> </br>
    - 第二行起（內文）：<p>段落內容</p><br>
    清理時移除 span/div 與屬性，段落內只保留 b, i, br。
    若抓不到 <body> 或發生錯誤，回傳最小合法內容（例如一個空的 <p>），不報錯中斷。
    """
    try:
        if soup is None:
            return "<p></p>"
        body = soup.find("body")
        if body is None:
            return "<p></p>"
        paragraphs = body.find_all("p")
        if not paragraphs:
            return "<p></p>"
        parts = []
        for i, p in enumerate(paragraphs):
            inner = "".join(str(c) for c in p.children)
            cleaned = _clean_inner_html(inner)
            if not cleaned.strip():
                continue
            if i == 0:
                parts.append(f"<p>{cleaned}</p> <br> </br>")
            else:
                parts.append(f"<p>{cleaned}</p><br>")
        html = "\n".join(parts)
        return html if html.strip() else "<p></p>"
    except Exception:
        return "<p></p>"


def build_full_xhtml(title, body_inner_html):
    """組出標準完整 XHTML，供寫入 item 的 content。"""
    safe = (
        title.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" lang="zh-TW">\n'
        "<head>\n"
        '  <meta charset="utf-8"/>\n'
        f"  <title>{safe}</title>\n"
        "</head>\n"
        "<body>\n"
        f"{body_inner_html}\n"
        "</body>\n"
        "</html>"
    )


def get_ordered_document_items(book):
    """依 spine 順序回傳 (item, file_name) 列表（僅 DOCUMENT）。"""
    items_by_id = {item.get_id(): item for item in book.get_items()}
    spine = getattr(book, "spine", None) or []
    order = (
        [items_by_id.get(sid) for sid, _ in spine]
        if spine
        else [it for it in book.get_items() if it.get_type() == ebooklib.ITEM_DOCUMENT]
    )
    return [
        (it, it.get_name() or it.get_id() or "")
        for it in order
        if it and it.get_type() == ebooklib.ITEM_DOCUMENT
    ]


def get_book_metadata(book):
    meta = {}
    try:
        t = book.get_metadata("DC", "title")
        meta["title"] = t[0][0] if t else "未知書名"
    except Exception:
        meta["title"] = "未知書名"
    try:
        c = book.get_metadata("DC", "creator")
        meta["author"] = c[0][0] if c else ""
    except Exception:
        meta["author"] = ""
    try:
        i = book.get_metadata("DC", "identifier")
        meta["id"] = i[0][0] if i else "id"
    except Exception:
        meta["id"] = "id"
    return meta


def sanitize_filename_from_title(title: str) -> str:
    """將章節標題轉成安全的檔名片段。"""
    if not isinstance(title, str):
        title = str(title or "")
    safe = re.sub(r'[\\/:*?"<>|]', "_", title)
    safe = safe.strip().strip("._")
    return safe or "章節"


def extract_title_from_item(item, index: int) -> str:
    """
    依章節 HTML 內容取得標題：
    - 優先取 <body> 裡第一個 <p> 的純文字。
    - 若無 <body>/<p>，退回原始檔名去除附檔名。
    """
    try:
        raw = item.get_content()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        soup = BeautifulSoup(raw, "html.parser")
        body = soup.find("body")
        if body:
            first_p = body.find("p")
            if first_p and first_p.get_text(strip=True):
                return first_p.get_text(strip=True)[:50]
    except Exception:
        pass
    name = item.get_name() or item.get_id() or ""
    base = name.replace(".html", "").replace(".xhtml", "").strip()
    return base or f"章節{index}"


def get_plain_text_length(item) -> int:
    """計算單一 HTML item 的純文字字數，供過濾空白或封面頁使用。"""
    try:
        raw = item.get_content()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        soup = BeautifulSoup(raw, "html.parser")
        text = soup.get_text(separator="", strip=True)
        return len(text)
    except Exception:
        return 0


def create_one_epub_from_html_item(meta, index, item, output_path, keep_filename=True):
    """
    將單一 HTML item 的 body 擷取、清理（clean_body_html）後，存成一本 EPUB。
    精華保留：
    - 內部檔名強制為 .html（chapter.html）
    - 補回 epub.EpubNcx()
    - 不加入 epub.EpubNav()
    - spine 裡只有 [chapter_item]
    - clean_body_html 含 <p> 首尾空白清除等防呆
    """
    raw = item.get_content()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    soup = BeautifulSoup(raw, "html.parser")
    title = extract_title_from_item(item, index)

    body_html = clean_body_html(soup)
    text = soup.get_text(separator="", strip=True)
    char_count = len(text)

    # 內部檔名強制為 .html（EPUB 2 相容）
    file_name = "chapter.html"
    full_xhtml = build_full_xhtml(title, body_html)

    new_book = epub.EpubBook()
    new_book.set_identifier(f"{meta.get('id', 'book')}-part{index}")
    new_book.set_title(title)
    if meta.get("author"):
        new_book.add_author(meta["author"])
    new_book.set_language("zh-TW")

    # 唯一的內容章節（強制 .html）
    chapter_item = epub.EpubHtml(title=title, file_name=file_name, lang="zh-TW")
    chapter_item.set_content(full_xhtml.encode("utf-8"))
    new_book.add_item(chapter_item)

    # 加入 EPUB 2 相容的 NCX 目錄（舊系統依賴 toc.ncx）
    ncx = epub.EpubNcx()
    new_book.add_item(ncx)
    # 不加入 epub.EpubNav()

    new_book.toc = [chapter_item]
    # spine 僅包含當前章節
    new_book.spine = [chapter_item]

    epub.write_epub(output_path, new_book, {})

    return char_count


def run_split(epub_bytes, log_lines):
    """
    執行拆書邏輯，回傳 (zip_bytes, 錯誤訊息)。
    成功時 zip_bytes 為 ZIP 二進位，失敗時為 None 且 err 有訊息。
    """
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            input_path = tmpdir / "input.epub"
            input_path.write_bytes(epub_bytes)

            log_lines.append("正在讀取 EPUB…")
            book = epub.read_epub(str(input_path))

            meta = get_book_metadata(book)
            ordered = get_ordered_document_items(book)
            split_items = [(item, name) for item, name in ordered if SPLIT_FILE_PATTERN.search(name)]

            chapter_idx = 1
            out_files = []

            if split_items:
                log_lines.append(f"偵測到 {len(split_items)} 個 index_split_xxx 檔案，採「每檔一 EPUB」模式。")
                for item, name in split_items:
                    length = get_plain_text_length(item)
                    if length < 10:
                        log_lines.append(f"  略過：{name}（純文字僅 {length} 字，視為封面或空白頁）")
                        continue
                    title_for_name = extract_title_from_item(item, chapter_idx)
                    safe_title = sanitize_filename_from_title(title_for_name)[:50]
                    out_name = f"{chapter_idx:04d}_{safe_title}.epub"
                    out_path = tmpdir / out_name
                    create_one_epub_from_html_item(meta, chapter_idx, item, str(out_path), keep_filename=True)
                    log_lines.append(f"  已寫入：{out_name}")
                    out_files.append((out_path, out_name))
                    chapter_idx += 1
            else:
                log_lines.append("未偵測到 index_split_xxx，改以「每檔一 EPUB」處理所有章節。")
                if not ordered:
                    return None, "EPUB 內沒有任何 HTML 章節。"
                for item, name in ordered:
                    length = get_plain_text_length(item)
                    if length < 10:
                        log_lines.append(f"  略過：{name}（純文字僅 {length} 字）")
                        continue
                    title_for_name = extract_title_from_item(item, chapter_idx)
                    safe_title = sanitize_filename_from_title(title_for_name)[:50]
                    out_name = f"{chapter_idx:04d}_{safe_title}.epub"
                    out_path = tmpdir / out_name
                    create_one_epub_from_html_item(meta, chapter_idx, item, str(out_path), keep_filename=True)
                    log_lines.append(f"  已寫入：{out_name}")
                    out_files.append((out_path, out_name))
                    chapter_idx += 1

            if not out_files:
                return None, "沒有產出任何章節 EPUB（可能全部被略過）。"

            log_lines.append("正在打包 ZIP…")
            zip_buffer = io.BytesIO()
            with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                for path, arcname in out_files:
                    zf.write(path, arcname=arcname)
            zip_buffer.seek(0)
            log_lines.append("拆書完成！")
            return zip_buffer.getvalue(), None

    except Exception as e:
        log_lines.append(f"錯誤：{e}")
        return None, str(e)


# ----- Streamlit UI -----
st.set_page_config(page_title="MOJOIN 小說自動拆書工具", layout="centered")
st.title("MOJOIN 小說自動拆書工具")

uploaded = st.file_uploader("上傳單一 EPUB 檔案", type=["epub"], help="僅支援 .epub 格式")

if uploaded is not None and st.button("開始拆分", type="primary"):
    log_lines = []
    epub_bytes = uploaded.read()

    with st.status("正在拆分…", expanded=True) as status:
        zip_bytes, err = run_split(epub_bytes, log_lines)
        for line in log_lines:
            st.text(line)
        if err:
            status.update(label="拆分失敗", state="error")
            st.error(err)
        else:
            status.update(label="拆分完成", state="complete")

    if zip_bytes and not err:
        base_name = Path(uploaded.name).stem
        zip_name = f"{base_name}_拆分.zip"
        st.download_button(
            "下載 ZIP 壓縮檔",
            data=zip_bytes,
            file_name=zip_name,
            mime="application/zip",
            type="primary",
        )
