"""Turns one PDF page into clean text: table rows become "name | number | number", hidden characters are left out.

In:  a page
Out: text
"""
import re
from pathlib import Path

import pymupdf

from shared.text_tools import HISTORY

def as_text(passages, ids=None, tag=""):
    out, last = [], None
    for i, p in passages.items():
        if ids is None or i in ids:
            who = (p["page"], p["speaker"])
            if who != last:
                out.append(f"-- page {p['page']} | {p['side']} {p['speaker']}")
                last = who
            out.append(f"[{tag}{i}] {p['text']}")
    return "\n".join(out)


COMMON = re.compile(r"\b(?:the|and|of|to|in|for|with|is|on|from|by|as|at|are|our|company|limited|report|year|revenue)\b", re.I)
NUM = r"\(?-?\s?\d[\d,]*(?:\.\d+)?\s?%?\)?"


def hidden_chars(page):
    """Old text left under a newer box or picture. People cannot see it, so it must not be read."""
    trace = page.get_texttrace()
    boxes = {g["seqno"] for g in page.get_drawings() if g.get("fill") and g.get("fill_opacity") == 1 and [i[0] for i in g["items"]] == ["re"]}
    top = [(i, pymupdf.Rect(b[1]), b[0]) for i, b in enumerate(page.get_bboxlog()) if b[0] == "fill-image" or i in boxes]
    out, pix, z = set(), None, 100 / 72
    for t in trace:
        r = pymupdf.Rect(t["bbox"])
        cover = [(i, k) for i, b, k in top if i > t["seqno"] and not r.is_empty and abs(b & r) >= .8 * abs(r)]
        if not cover:
            continue
        hid = any(k != "fill-image" for _, k in cover)
        if not hid:                      # a picture can be see-through: look for the text's colour on the page
            pix = pix or page.get_pixmap(dpi=100, alpha=False)
            want = [int(255 * x) for x in (tuple(t["color"]) * 3)[:3]]
            dots = [pix.pixel(x, y) for y in range(max(0, int(r.y0 * z)), min(pix.height, int(r.y1 * z)))
                    for x in range(max(0, int(r.x0 * z)), min(pix.width, int(r.x1 * z)))]
            ink = sum(all(abs(a - b) < 48 for a, b in zip(d, want)) for d in dots) / max(1, len(dots))
            hid = ink < .05 or any(u["seqno"] > cover[0][0] and abs(pymupdf.Rect(u["bbox"]) & r) > .2 * abs(r) for u in trace)
        if hid:
            out |= {(round(c[2][0], 1), round(c[2][1], 1)) for c in t["chars"]}
    return out


def page_words(page):
    """Visible words with their place on the page, plus the same words as blocks of lines."""
    hide, flat, blocks = hidden_chars(page), [], []
    flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    for b in page.get_text("rawdict", flags=flags)["blocks"]:
        lines = []
        for l in b.get("lines", []):
            if abs(l["dir"][1]) > .5:
                continue
            cur, line = [], []
            for ch in [c for s in l["spans"] for c in s["chars"]] + [None]:
                if ch is None or ch["c"] == "\x03" or (ch["c"].isspace() and ord(ch["c"]) > 31):
                    if cur:
                        x0, y0, x1, y1 = zip(*(c["bbox"] for c in cur))
                        line.append((min(x0), min(y0), max(x1), max(y1), "".join(c["c"] for c in cur)))
                    cur = []
                elif (round(ch["origin"][0], 1), round(ch["origin"][1], 1)) not in hide:
                    cur.append(ch)
            if line:
                flat += line
                lines.append(sorted(line))
        if lines:
            blocks.append(lines)
    text = " ".join(w[4] for w in flat)
    if len(flat) > 8:                    # some PDFs store each letter 29 places away from the real one
        shift = lambda t: "".join(chr(ord(c) + 29) if 3 <= ord(c) <= 97 else c for c in t)
        if len(COMMON.findall(shift(text))) > 2 + 2 * len(COMMON.findall(text)):
            flat = [(*w[:4], shift(w[4])) for w in flat]
            blocks = [[[(*w[:4], shift(w[4])) for w in l] for l in b] for b in blocks]
    return flat, blocks, bool(hide)


def table_rows(ws):
    """Words on the same height become one line. A wide gap becomes ' | ', so table columns stay apart."""
    lines = []
    for w in sorted(ws, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        mid, h = (w[1] + w[3]) / 2, w[3] - w[1]
        if lines and abs(lines[-1][0] - mid) < max(2.5, min(h, lines[-1][2]) * .4):
            lines[-1][1].append(w)
        else:
            lines.append([mid, [w], h])
    out = []
    for _, r, h in lines:
        r.sort()
        out.append(r[0][4] + "".join((" | " if b[0] - a[2] > max(6, h * .9) else " ") + b[4] for a, b in zip(r, r[1:])))
    return out


def cells(line):
    return [c.strip() for c in line.split("|")]


def cell_value(c):
    """'1,19,890' -> 119890, '(5.2)%' -> -5.2, '-' -> 0, words -> None."""
    c = re.sub(r"(?:₹|Rs\.?|INR|times|x|%|\s|,)", "", str(c), flags=re.I)
    if c in ("-", "–", "—", "Nil", "nil"):
        return 0.0
    m = re.fullmatch(r"(\()?([-+]?\d+(?:\.\d+)?)(\))?", c)
    return None if not m else -abs(float(m[2])) if m[1] and m[3] else float(m[2])


def is_table_line(line):
    c = cells(line)
    return len(c) > 2 and re.search(r"[A-Za-z]{3}", c[0]) and sum(cell_value(x) is not None and bool(re.search(r"\d", x)) for x in c[1:]) >= 2


def history_lines(page, words):
    """The rating history table, cell by cell from the place of each word. -> (lines, top, bottom) or None"""
    heads = [w for w in words if re.fullmatch(r"FY\W?(?:20)?\d\d", w[4])]
    rows = [[h for h in heads if abs(h[1] - x[1]) < 4] for x in heads]
    head = sorted(max(rows, key=len), key=lambda w: w[0]) if rows else []
    title = next((w for w in words if w[4].lower() == "history"), None)
    if len(head) < 3 or not title or title[1] > head[0][1]:
        return None
    centre = [(w[0] + w[2]) / 2 for w in head]
    rules = sorted({round(r.y0, 0) for d in page.get_drawings() for r in [d["rect"]] if r.height < 2.5 and r.width > 15 and r.y0 > head[0][3]})
    rules = [y for n, y in enumerate(rules) if not n or y - rules[n - 1] > 3]
    dates = [w for w in words if w[4].lower() == "date" and w[1] > head[0][1]]      # each older year is a Date and a Rating column
    edges = []
    for a, b in zip(centre, centre[1:]):
        left = [d[0] for d in dates if a < d[0] < b]
        edges.append(max(left) - 12 if left else (a + b) / 2)
    names = [w for w in words if w[4].lower() == "type" and w[1] > head[0][1]]
    split = names[0][0] - 20 if names else head[0][0] - 60
    out, last = [], None
    for top, bottom in zip(rules, rules[1:]):
        here = [w for w in words if top - 1 <= (w[1] + w[3]) / 2 <= bottom + 1]
        cells = [[] for _ in range(len(head) + 1)]
        for w in sorted(here, key=lambda w: (round(w[1]), w[0])):
            x = (w[0] + w[2]) / 2
            cells[0 if x < split else 1 + sum(x > e for e in edges)].append(w[4])
        name = " ".join(cells[0])
        if not name or name.lower().startswith("instrument") or not any(re.search(r"\d|-", " ".join(x)) for x in cells[1:]):
            if out:
                break
            continue
        year = [re.search(r"(\d\d)$", h[4])[1] for h in head]
        out.append(HISTORY + name.replace("- ", "-") + " | " + " | ".join(f"FY{y}: {' '.join(x)}" for y, x in zip(year, cells[1:])))
        last = bottom
    return (out, title[1] - 3, last) if out else None


def page_text(page):
    flat, blocks, hid = page_words(page)
    history = history_lines(page, flat) if re.search(r"rating history", " ".join(w[4] for w in flat), re.I) else None
    if history:                          # a word order that mixes the years must not reach the model
        lines, top, bottom = history
        out = lambda w: not top <= (w[1] + w[3]) / 2 <= bottom
        flat, blocks = [w for w in flat if out(w)], [[k for l in b for k in [[w for w in l if out(w)]] if k] for b in blocks]
        rest, hid = words_text(flat, blocks, hid)
        return "Rating history for the past years\n" + "\n".join(lines) + "\n" + rest, hid
    return words_text(flat, blocks, hid)


def half_texts(page):
    """An annual report often shows two printed pages side by side. The text of the left one and of the right one."""
    flat, blocks, hid = page_words(page)
    blocks = sorted(blocks, key=lambda b: min(w[1] for l in b for w in l))      # the heading can be stored last in the file
    middle, out = (page.rect.x0 + page.rect.x1) / 2, []
    for left in (True, False):
        mine = lambda w: ((w[0] + w[2]) / 2 < middle) == left
        out.append(words_text([w for w in flat if mine(w)], [[k for l in b for k in [[w for w in l if mine(w)]] if k] for b in blocks], hid)[0])
    return out


def words_text(flat, blocks, hid):
    icon = lambda ws: [w for w in ws if not re.fullmatch(r"[\ue000-\uf8ff]+", w[4])]      # bullets drawn as symbols
    flat, blocks = icon(flat), [[icon(l) for l in b if icon(l)] for b in blocks]
    rows = table_rows(flat)
    many = lambda ls: sum(len(re.findall(rf"(?<!\S){NUM}(?!\S)", l)) >= 2 for l in ls)
    lines = [table_rows([w for l in b for w in l]) for b in blocks if b]     # bold words often sit in a separate piece
    if sum(bool(is_table_line(r)) for r in rows) >= 4 and many(rows) > 1.2 * many([l for b in lines for l in b]):
        return "\n".join(rows), hid
    return "\n".join("\n".join(b) if many(b) * 3 >= len(b) else " ".join(b).replace(" | ", " ") for b in lines), hid


def clean_title(name):
    return re.sub(r"[_\s]+", " ", Path(str(name)).stem).strip()


def is_scan(page):
    """A photo of a page with a hidden text layer. That text was guessed by a machine: 1,19,890 became "1,159,850"."""
    area = abs(page.rect)
    return any(abs(pymupdf.Rect(r) & page.rect) > .7 * area for x in page.get_images(full=True) for r in page.get_image_rects(x[0]))
