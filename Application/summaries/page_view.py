"""Draws a summary as a page, in the chat or as HTML.

In:  a finished summary
Out: HTML
"""
import re
from html import escape

from reading.annual_report import KIND_OF, NAMES, all_inputs, input_pages, one_rule, same_ebitda
from reading.pdf_text import cell_value, cells
from shared.text_tools import CORE, KINDS, NEW, SPLIT, growth, period_index, plain, settled
from summaries.call_summary import UNKNOWN_BASIS, shown_result
from summaries.company_brief import company_body, stage_name
from summaries.document_summary import CHANGE, row_unit
from summaries.promises import GROUPS, SHOW, counted, counts

CSS = """
.sa{--page:#fff;--tip:#fff6e5;--ink:#1d2733;--soft:#5c6878;--line:#e3e7ed;--wash:#f5f7fa;--good:#0b7a4b;--bad:#c0392b;--warn:#a85b00;--link:#2459b8;
font:15px/1.6 system-ui,'Segoe UI',sans-serif;color:var(--ink);background:var(--page);max-width:1080px;margin:0 auto;padding:24px 16px}
.sa *{box-sizing:border-box}.sa h1{font-size:24px;margin:0}.sa h2{font-size:17px;margin:0 0 10px}.sa .sub{color:var(--soft);margin:2px 0 18px}
.sa .top{display:grid;grid-template-columns:2fr 1fr 1fr 1fr;border:1px solid var(--line);border-radius:10px;margin-bottom:26px}
.sa .top>div{padding:14px 16px;border-left:1px solid var(--line)}.sa .top>div:first-child{border-left:0}
.sa .k{color:var(--soft);font-size:13px;margin-bottom:4px}.sa .v{font-size:18px;font-weight:600}.sa .n{color:var(--soft);font-size:13px;line-height:1.45}
.sa .cols{display:grid;grid-template-columns:minmax(0,1fr) 270px;gap:32px;align-items:start}.sa section{border-bottom:1px solid var(--line);padding-bottom:18px;margin-bottom:20px}
.sa ul{margin:0;padding-left:20px}.sa li{margin:0 0 9px}.sa .good{color:var(--good)}.sa .bad{color:var(--bad)}.sa .warn{color:var(--warn)}
.sa .p{font-size:12px;color:var(--link);white-space:nowrap;text-decoration:none;margin-left:5px}
.sa blockquote{margin:14px 0 0;padding:12px 16px;background:var(--wash);border-radius:8px;font-style:italic}.sa blockquote b{font-style:normal}
.sa .scroll{overflow-x:auto}.sa table{border-collapse:collapse;width:100%;font-size:14px}.sa th{text-align:left;background:var(--wash);font-weight:600}
.sa th,.sa td{padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}.sa .side{border:1px solid var(--line);border-radius:10px;overflow:hidden}
.sa .side h2{padding:12px 14px;margin:0;font-size:15px}.sa .side td,.sa .side th{padding:8px 10px;font-size:13px}.sa .now{font-weight:600}.sa summary{cursor:pointer;color:var(--link);padding:6px 0}
.sa details{margin-bottom:8px}.sa .tip{background:var(--tip);border-radius:8px;padding:9px 14px;margin-bottom:10px;font-size:14px}.sa .tabs{display:flex;gap:4px;overflow-x:auto;border-bottom:1px solid var(--line);margin:0 0 22px}
.sa .tabs button{font:inherit;background:none;border:0;border-bottom:3px solid transparent;padding:10px 14px;color:var(--soft);cursor:pointer;white-space:nowrap}.sa .tabs button[aria-selected=true]{color:var(--ink);font-weight:600;border-color:var(--link)}
@media(max-width:800px){.sa .cols{grid-template-columns:minmax(0,1fr)}.sa .top{grid-template-columns:1fr 1fr}.sa .top>div:first-child{grid-column:1/-1}.sa .top>div:nth-child(2){border-left:0}.sa .top>div+div{border-top:1px solid var(--line)}}
"""
DARK = "--page:#1e1f22;--tip:#3b3222;--ink:#e4e7eb;--soft:#a3acb8;--line:#3a3e45;--wash:#292c31;--good:#4cc38a;--bad:#ff8a7a;--warn:#f0b354;--link:#8ab4f8"
TONE = {"Strong": "good", "Positive": "good", "Achieved": "good", "On track, says management": "good", "Repeated, no result yet": "warn",
        "Weak": "bad", "Negative": "bad", "Missed": "bad", "Target cut": "bad",
        "Cautious": "warn", "Mixed": "warn", "Partly done": "warn", "Delayed": "warn", "At risk": "warn", "Deadline passed, no word": "warn", "Discussed, not settled": "warn"}


def painter(pdf_url):
    """Small helpers shared by both page layouts."""
    e = lambda s: escape(str(s if s is not None else ""))

    def pages(x):
        chip = lambda p: f'<a class="p" target="_blank" href="{e(pdf_url)}#page={p}">p. {p}</a>' if pdf_url else f'<span class="p">p. {p}</span>'
        return "".join(chip(p) for p in x["pages"][:3])

    def rich(s):
        s = re.sub(r"\{\+(.+?)\+\}", r'<span class="good">\1</span>', e(s))
        return plain(re.sub(r"\{[-−–](.+?)[-−–]\}", r'<span class="bad">\1</span>', s))

    bullets = lambda xs: "<ul>" + "".join(f"<li><b>{rich(x['lead']).rstrip(':')}:</b> {rich(x['text'])}{pages(x)}</li>" for x in xs) + "</ul>"
    part = lambda title, body: f"<section><h2>{e(title)}</h2>{body}</section>"
    table = lambda head, rows: '<div class="scroll"><table><tr>' + "".join(f"<th>{h}</th>" for h in head) + "</tr>" + "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows) + "</table></div>"
    return e, pages, rich, bullets, part, table


def new_section(b, tools):
    """What is new. Older saved summaries were made before this section existed, so they show nothing here."""
    if "new" not in b:
        return []
    e, pages, rich, bullets, part, table = tools
    colour = {"done": "good", "underway": "good", "planned": "warn", "exploring": "warn"}
    body = table(["What", "Details", "Stage"], [[f"<b>{e(x['what'])}</b><br><span class='n'>{e(NEW[x['type']])}</span>", e(x["text"]) + pages(x),
                 f"<b class='{colour.get(x['stage'], '')}'>{e('Order received' if b.get('kind') == 'order' and x['stage'] == 'done' else stage_name(x))}</b>" + (f"<br><span class='n'>An update: already discussed in {e(x['earlier'][0])}, p. {x['earlier'][1]}</span>" if x.get("earlier") else "")] for x in b["new"]]) if b["new"] else "<p class='n'>" + ("The AI model confirmed nothing new here, but check the sentences below." if b.get("more_new") else "Nothing new was found in this document.") + "</p>"
    if b.get("more_new"):
        body += f"<details><summary>{len(b['more_new'])} more sentence{'s' if len(b['more_new']) > 1 else ''} that may be about something new, copied from the call</summary><ul>" + "".join(
            f"<li><b>{e(w)}:</b> {e(t)}{pages(dict(pages=[n]))}</li>" for n, w, t in b["more_new"]) + "</ul></details>"
    return [part("What's new", body)]


def call_body(r, pdf_url=None, note=""):
    """Summary of the latest call. History and promises appear only when several calls were uploaded."""
    b, tools = r["latest"], painter(pdf_url)
    e, pages, rich, bullets, part, table = tools
    tone = lambda s: f'<span class="{TONE.get(s, "")}">{e(s)}</span>'
    grade = shown_result(b["result"], b["metrics"], b["quarter"])
    cg, s = b["congrats"], b["sentiment"] or dict(label="Not assessed", why="")
    out = [f"<h1>{e(b['company'])}</h1><div class='sub'>{e(b['quarter'])}{' compared with ' + e(', '.join(h['quarter'] for h in r['history'][1:])) if r.get('track') else ''}{' · ' + e(b['call_date']) if b['call_date'] else ''}</div>"]
    if note:
        out.append(f"<div class='sub warn'>{e(note)}</div>")
    news = "".join(f"<li class='{'good' if x.get('tone') == 'good' else 'bad'}'>{e(plain(x['text']))}</li>" for x in b["card"])
    out.append(f"<div class='top'><div><div class='k'>Highlights</div><ul>{news}</ul></div>"
               f"<div><div class='k'>Congrats index</div><div class='v'>{cg['count']} of {cg['analysts']}</div><div class='n'>analysts congratulated management</div></div>"
               f"<div><div class='k'>Result quality</div><div class='v'>{tone(grade['label'])}</div><div class='n'>{e(grade['why'])}</div></div>"
               f"<div><div class='k'>Management sentiment</div><div class='v'>{tone(s['label'])}</div><div class='n'>{e(s['why'])}</div></div></div>" + SPLIT)

    main = [part("Key takeaways", bullets(b["takeaways"]))] if b["takeaways"] else []
    main += new_section(b, tools)
    t = r.get("track")
    if t:
        body = "<p>No checkable promises were found in the earlier calls.</p>"
        if t["rows"]:
            total, areas, count = counts(t["rows"]), counted(t["rows"]), len(t["rows"])
            body = f"<p><b>{count} commitment{'' if count == 1 else 's'} from the earlier calls:</b> " + ", ".join(f"{n} {e(k[:1].lower() + k[1:])}" for k, n in total.items() if n) + ". These are counts, not a rating.</p>"
            body += table(["Area", *GROUPS], [[e(a)] + [str(n) if n else "–" for n in c.values()] for a, c in areas]) + "<br>"
        rank = {k: n for n, k in enumerate(("missed", "lowered", "delayed", "silent", "at_risk", "partly", "open", "achieved", "on_track", "reaffirmed", "not_due", "no_update"))}
        body += table(["What they said", "What happened", "Verdict"], [[
            f"<b>{e(x['topic'])}</b><br>{e(x['promise'])}<br><span class='n'>{e(x['made'])}, p. {x['made_pages'][0]} · {e(x['timeline'])}{' (until ' + e(x['by_date']) + ')' if x.get('by_date') else ''}{'<br>Depends on: ' + e(x['condition']) if x.get('condition') else ''}{''.join('<br>' + e(a) for a in x.get('again', []))}</span>",
            e(x["outcome"]) + (f" <span class='n'>{e(x['later_part'])}</span>" if x.get("later_part") else "") + (f"<br><span class='n'>{e('; '.join(f'{q}, p. {p}' for q, p in x['where'][:3]))}</span>" if x["where"] else ""),
            f"<b>{tone(SHOW[x['status']])}</b>"] for x in sorted(t["rows"], key=lambda x: rank[x["status"]])])
        main.insert(0, part("Did management keep its word?", body))      # it was asked for, so it comes first
    for sec in b["sections"]:
        q = sec["quote"]
        main.append(part(sec["title"], bullets(sec["bullets"]) + (f"<blockquote><b>{e(q['speaker'])}:</b> “{e(q['text'])}”{pages(q)}</blockquote>" if q else "")))
    if b["commitments"]:
        main.append(part("Guidance and commitments", ("" if len(r["history"]) > 1 else "<p class='n'>This is what management said in this call. Nothing here has been judged as kept or missed yet: add another quarter and ask to compare.</p>") + table(["Commitment", "Specifics", "Timeline"],
                    [[e(x["topic"]), e(plain(x["promise"])) + pages(x), e(x["timeline"])] for x in b["commitments"]])))

    when = sorted({m["period"] for m in b["metrics"]}, key=lambda p: (p[:1].upper() != "Q", -period_index(p)))
    grid = {}
    for m in settled(b["metrics"]):
        fair, g = m.get("fair") or {}, growth(m)
        if fair.get("prior") and m["unit"] != "%":
            g = (m["value"] / fair["prior"] - 1) * 100
        elif "gap" in fair:
            g = fair["gap"]
        unit = "%" if m["unit"] == "%" else ""
        cell = f"<b>{'' if unit else '₹' if 'INR' in str(m['unit']) else ''}{m['value']:,.6g}{unit}</b>" if m["value"] < 1e6 else f"<b>{m['value']:,.0f}</b>"
        cell += {"INR crore": " cr", "INR million": " mn", "INR lakh": " lakh"}.get(m["unit"], "")
        if g is not None:
            cell += f", <span class='{'good' if g > 0 else 'bad' if g < 0 else ''}'>{g:+.1f}{' pp' if unit else '%'}</span> YoY"
        if fair.get("note"):
            cell += f"<br><span class='n'>{e(fair['note'])}</span>"
        if m.get("conflict"):
            cell += f"<br><span class='n warn'>{e(m['conflict'].replace(', so no growth is shown', '') if fair.get('prior') else m['conflict'])}</span>"
        if m.get("calculated"):
            cell += "<br><span class='n'>calculated from EBITDA and revenue</span>"
        grid.setdefault((m["metric"], m["basis"]), {}).setdefault(m["period"], []).append(cell + pages(m))
    if grid:
        order = list(CORE)
        rows = [[e(CORE[k[0]]) + (f"<br><span class='n'>{k[1]}</span>" if k[1] != "unspecified" else "")] + ["<br>".join(v.get(p, ["–"])) for p in when]
                for k, v in sorted(grid.items(), key=lambda kv: (order.index(kv[0][0]), kv[0][1]))]
        main.append(part("Key metrics", table(["Metric"] + [e(p) for p in when], rows)))
    if b["facts"]:
        main.append(part("Business numbers", table(["Item", "Number"], [[e(plain(x["label"])), e(plain(x["value"])) + pages(x)] for x in b["facts"]])))
    if b["one_offs"]:
        main.append(part("Unusual items in this quarter", "<ul>" + "".join(f"<li>{e(plain(x['text']))} <span class='n'>({x['effect']} profit)</span>{pages(x)}</li>" for x in b["one_offs"]) + "</ul>"))
    if b["unanswered"]:
        main.append(part("Unclear or unanswered", "<ul>" + "".join(f"<li>{rich(x['text'])}{pages(x)}</li>" for x in b["unanswered"]) + "</ul>"))
    if b["withheld"]:
        main.append(f"<details><summary>{len(b['withheld'])} item(s) left out because the source did not fully support them</summary><ul>" + "".join(f"<li>{e(w)}</li>" for w in b["withheld"]) + "</ul></details>")

    if b.get("said"):
        main.append(f"<details><summary>{len(b['said'])} more management sentences with numbers, copied from the call</summary><ul>" + "".join(f"<li><b>{e(w)}:</b> {e(t)}{pages(dict(pages=[n]))}</li>" for n, w, t in b["said"]) + "</ul></details>")

    side = "<div class='side'><h2>Quarter history</h2>" + table(["Quarter", "Result", "Sentiment"], [
        [f"<span class='{'now' if n == 0 else ''}'>{e(h['quarter'])}</span>", tone(shown_result(dict(label=h["result"], why=h.get("why")))["label"]), tone(h["sentiment"])] for n, h in enumerate(r["history"])]) + "</div>"
    out.append(f"<div class='cols'><main>{''.join(main)}</main><aside>{side}</aside></div>" if len(r["history"]) > 1 else f"<main>{''.join(main)}</main>")
    out.append("<p class='n'>Automated summary of the company's own call. It can miss or simplify details. Outlook is management's, not a forecast. Not investment advice.</p>")
    return "".join(out)


def doc_body(b, pdf_url=None, note=""):
    """Same look as the call summary, for one presentation, annual report, rating or results file."""
    e, pages, rich, bullets, part, table = tools = painter(pdf_url)
    b = all_inputs(one_rule(b)) if b.get("kind") == "annual_report" else b
    page = lambda n: pages(dict(pages=n if isinstance(n, list) else [n]))
    owed = lambda x: "Debt to equity (borrowings only)" if b.get("kind") == "annual_report" and re.fullmatch(r"debt[ -/]*(?:to[ -])?equity", x.strip(), re.I) else x
    out = [f"<h1>{e(b['company'])}</h1><div class='sub'>{e(' · '.join(x for x in (KINDS[b['kind']], b['period'], b['date']) if x))}</div>"]
    if note:
        out.append(f"<div class='sub warn'>{e(note)}</div>")
    tiles = [(owed(x["label"]), f"<span class='{x.get('tone') if x.get('tone') in ('good', 'bad') else ''}'>{e(x['value'])}</span>", e(x.get("note")) + pages(x)) for x in b["tiles"]]
    grade = shown_result(b["result"], b.get("metrics") or [], b["period"]) if b["result"] else None
    if grade and (grade["label"] != "Not assessed" or UNKNOWN_BASIS in grade["why"]):
        tiles = [("Result quality", f"<span class='{TONE.get(grade['label'], '')}'>{e(grade['label'])}</span>", e(grade["why"]))] + tiles[:2]
    news = "".join(f"<li class='{'good' if x.get('tone') == 'good' else 'bad'}'>{e(plain(x['text']))}</li>" for x in b["card"])
    out.append(f"<div class='top'><div><div class='k'>Highlights</div><ul>{news}</ul></div>" + "".join(
        f"<div><div class='k'>{e(k)}</div><div class='v'>{v}</div><div class='n'>{n}</div></div>" for k, v, n in tiles) + "</div>" + SPLIT)
    main = [part("Key takeaways", bullets(b["takeaways"]))] if b["takeaways"] else []
    main += new_section(b, tools)

    st = same_ebitda(b["statements"])
    if st:
        rows = []
        for k, (now, old) in st["rows"].items():
            u = KIND_OF.get(k, " cr")
            f = lambda x: f"₹{x:,.2f}" if u == "₹" else f"{'−' if x < 0 else ''}₹{abs(x):,.2f} cr" if u == " cr" else f"{x:.0f} days" if u == "days" else f"{x:.2f}{u}"
            gap = f"{now - old:+.2f} pp" if u == "%" else f"{(now / old - 1) * 100:+.1f}%" if u in (" cr", "₹") and old > 0 and now >= 0 else f"{now - old:+.0f} days" if u == "days" else "–"
            rows.append([f"{e(owed(NAMES[k]))}", f"<b>{f(now)}</b>{page(input_pages(st, k))}", f(old), gap])
        main.append(part("Main numbers from the audited statements", f"<p class='n'>{st['basis'].capitalize()}. Copied and calculated by code, not by the AI model.</p>" + table(["Item", *map(e, st["cols"]), "Change"], rows)
            + "<p class='n'>EBITDA with other income = profit before tax + exceptional items + finance costs + depreciation, the same rule as for the quarters. Debt here = borrowings only. The company's own ratios can include leases or supplier's credit, so they can differ.</p>"))
    elif b["kind"] == "annual_report":
        main.append("<p class='warn'>The three main statements could not be read safely by code. Check them in the PDF.</p>")

    for t in b["tables"]:
        when, rows, any_lakh = [period_index(x) for x in t["columns"]], [], False
        for r in t["rows"]:
            v, unit = [cell_value(x) for x in r["values"]], row_unit(t, r)
            percent, lakh, line = unit == "%", unit == "INR lakh", []
            any_lakh |= lakh
            own_change = any(CHANGE.search(c) for c in t["columns"])      # the document gives its own change
            for i, x in enumerate(r["values"]):
                moves = bool(CHANGE.search(t["columns"][i]))      # a column of changes is copied as printed, never converted
                cell = f"{v[i] / 100:,.2f}" if lakh and v[i] and "%" not in x and not moves else e(x)
                j = next((j for j, q in enumerate(when) if when[i] and q == when[i] - 4 and t["columns"][j][:1] == t["columns"][i][:1]), None)
                ratio = b["kind"] == "rating" and not percent and re.search(r"/|coverage|times", r["label"], re.I)      # 0.1x to 0.2x is not "+100%"
                noise = re.search(r"cash flow", t["title"], re.I) or re.search(r"share capital|face value", r["label"], re.I)      # "+3178.8%" for a new loan says nothing
                if j is not None and not ratio and not noise and not own_change and v[i] is not None and v[j] and v[j] > 0 and v[i] >= 0:
                    g = v[i] - v[j] if percent or unit == "x" else (v[i] / v[j] - 1) * 100
                    cell = f"<b>{cell}</b><br><span class='n'>{g:+.{2 if percent or unit == 'x' else 1}f}{' pp' if percent else 'x' if unit == 'x' else '%'} YoY</span>"
                line.append(cell)
            name = re.sub(r"[,(]?\s*(?:INR|Rs\.?|₹)\s*(?:in\s+)?lakhs?\)?", "", r["label"]) if lakh else r["label"]
            if b.get("kind") == "annual_report" and re.match(r"debt[ -/]*(?:to[ -])?equity", name, re.I):
                name += " (the company's own definition)"
            rows.append([e(name) + pages(r)] + line)
        unit = {"INR crore": "₹ crore", "INR lakh": "₹ crore, converted from lakh", "INR million": "₹ million", "mixed": "Money in ₹ crore, converted from lakh" if any_lakh else ""}.get(t["unit"], t["unit"])
        main.append(part(t["title"], (f"<p class='warn'>{e(t['gap'])}</p>" if t.get("gap") else "") + (f"<p class='n'>{e(t['proof'])}</p>" if t.get("proof") else "") + (f"<p class='n'>{e(' · '.join(x for x in (unit, t['basis'] if t['basis'] != 'unspecified' else '') if x))}</p>" if unit or t["basis"] != "unspecified" else "") + table([""] + [e(x) for x in t["columns"]], rows)))
    for sec in b["sections"]:
        main.append(part(sec["title"], bullets(sec["bullets"])))
    if b["plans"]:
        main.append(part("Plans and dates to track", table(["Topic", "Plan", "Timeline"], [[e(x["topic"]), e(plain(x["promise"])) + pages(x), e(x["timeline"])] for x in b["plans"]])))
    if b["flags"]:
        main.append(part("Red flags and open questions", "<ul>" + "".join(f"<li>{rich(x['text'])}{pages(x)}</li>" for x in b["flags"]) + "</ul>"))
    fold = lambda title, inner: f"<details><summary>{title}</summary>{inner}</details>"
    full = b.get("sheets_full") or []
    if full:
        whole = len(full) == 3 and all(x["complete"] for x in full)
        main.append(fold("The three statements in full" if whole else "Rows from the audited statements (not complete, see the pages)", "".join(
            f"<h3>{e(x['title'])}</h3><p class='n'>{e(x['basis'].capitalize())}, {e(x['unit'])}, per-share rows in ₹. Copied as printed.{'' if x['complete'] else ' Some rows could not be read safely, so open the page.'}{page(x['page'])}</p>"
            + table(["Note", "Item", *map(e, x["columns"])], [[e(c) for c in r] if r[2] else ["", f"<b>{e(r[1])}</b>", "", ""] for r in x["rows"]]) for x in full)))
    if b["rows"]:
        name = "Selected rows from the three statements" if b["kind"] == "annual_report" else f"{len(b['rows'])} more table lines, copied from the PDF"
        main.append(fold(name, "<div class='scroll'><table>" + "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in cells(l)) + f"<td>{page(n)}</td></tr>" for n, l in b["rows"]) + "</table></div>"))
    if b["said"]:
        main.append(fold(f"{len(b['said'])} more sentence{'s' if len(b['said']) > 1 else ''} with numbers, copied from the PDF", "<ul>" + "".join(f"<li>{e(s)}{page(n)}</li>" for n, s in b["said"]) + "</ul>"))
    if b["withheld"]:
        main.append(fold(f"{len(b['withheld'])} item(s) left out because the source did not fully support them", "<ul>" + "".join(f"<li>{e(w)}</li>" for w in b["withheld"]) + "</ul>"))
    foot = []
    if b.get("scans") and b["kind"] != "results":
        foot.append(f"Page{'s' if len(b['scans']) > 1 else ''} {', '.join(map(str, b['scans'][:12]))}: a scan. Its text was made by a machine, so check important numbers on the page.")
    if len(b["used"]) < b["pages"]:
        foot.append(f"The AI model read {len(b['used'])} of {b['pages']} pages, chosen by code: {', '.join(map(str, b['used']))}.")
    if b["images"]:
        foot.append(f"Pages that are only a picture and could not be read: {', '.join(map(str, b['images']))}.")
    if b["skipped"]:
        foot.append("In the document but not in this summary: " + "; ".join(f"{k} (p. {n})" for k, n in b["skipped"]) + ".")
    out.append("<main>" + "".join(main) + "</main>" + "".join(f"<p class='n'>{e(x)}</p>" for x in foot))
    out.append("<p class='n'>Automated summary of this one document. It can miss or simplify details. Not investment advice.</p>")
    return "".join(out)


def wrap(title, body, theme="auto"):
    body = body.replace(SPLIT, "")
    # In a notebook this CSS shares the page with the notebook, so it only styles its own box (.sa).
    look = {"light": "", "dark": f".sa{{{DARK}}}"}.get(theme, f"@media(prefers-color-scheme:dark){{.sa{{{DARK}}}}}body.vscode-dark .sa{{{DARK}}}body.vscode-light .sa{{--page:#fff;--tip:#fff6e5;--ink:#1d2733;--soft:#5c6878;--line:#e3e7ed;--wash:#f5f7fa;--good:#0b7a4b;--bad:#c0392b;--warn:#a85b00;--link:#2459b8}}")
    return ("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{CSS}{look}</style><div class='sa'>{body}</div></html>")


def to_html(r, pdf_url=None, note="", theme="auto"):
    """One self-contained page for the result of analyse() or analyse_upload().
    theme: "auto" (follows VS Code or the computer), "light" or "dark".
    pdf_url: a link, or {file name: link}, so page numbers open the original PDF."""
    if "results" not in r:
        return wrap(f"{r['latest']['company']} {r['latest']['quarter']}", call_body(r, pdf_url, note), theme)
    tabs, link = [], lambda x: pdf_url.get(x["files"][-1]) if isinstance(pdf_url, dict) and len(x["files"]) == 1 else None
    for x in r["results"]:
        body = f"<h1>{escape(x['title'])}</h1><p class='bad'>This document was not summarised: {escape(x['error'])}</p>" if x["kind"] == "error" else \
            call_body(x["data"], link(x), note) if x["kind"] == "call" else doc_body(x["data"], link(x), note)
        tabs.append((x["title"], body))
    top = "".join(f"<div class='tip'>{escape(n)}</div>" for n in r["notes"])
    if len(tabs) == 1:
        return wrap(tabs[0][0], top + tabs[0][1], theme)
    bar = "".join(f"<button type='button' role='tab' aria-selected='{str(not n).lower()}' onclick=\"document.querySelectorAll('.sa .tab').forEach((t,i)=>t.hidden=i!={n});"
                  f"document.querySelectorAll('.sa .tabs button').forEach((t,i)=>t.setAttribute('aria-selected',i=={n}))\">{escape(t)}</button>" for n, (t, _) in enumerate(tabs))
    return wrap("Document summaries", top + f"<div class='tabs' role='tablist'>{bar}</div>" + "".join(f"<div class='tab' role='tabpanel'{' hidden' if n else ''}>{b}</div>" for n, (_, b) in enumerate(tabs)), theme)


def fragment(item, pdf_url=None, theme="light", part="all", quarters=()):
    """One summary as HTML for a chat message. part: "top" (the band with highlights and scores), "rest" or "all"."""
    body = (company_body(item["data"], pdf_url) if item["kind"] == "company" else call_body(item["data"], pdf_url) if item["kind"] == "call" else doc_body(item["data"], pdf_url)).replace(" vs last year (unspecified)", " vs last year")
    top, rest = body.split(SPLIT, 1)
    if item["kind"] == "call" and len(quarters) > 1:
        tone = lambda x: f"<b class='{TONE.get(x, '')}'>{escape(str(x))}</b>"
        now = item["data"]["latest"]["quarter"]
        top += "<div class='qh'><div class='k'>Quarter history</div><div class='scroll'><table><tr><th>Quarter</th><th>Results</th><th>Management</th><th>Growth against last year</th></tr>" + "".join(
            f"<tr{' class=now' if h['quarter'] == now else ''}><td>{escape(h['quarter'])}</td><td>{tone(h['result'])}</td><td>{tone(h['sentiment'])}</td><td class='n'>{escape(h.get('why') or '')}</td></tr>" for h in quarters) + "</table></div></div>"
    dark = f".sa{{{DARK}}}" if theme == "dark" else ""
    extra = ".sa{padding:4px 0;background:transparent;max-width:none}.sa aside{display:none}.sa .cols{grid-template-columns:minmax(0,1fr)}.sa .top{margin-bottom:14px}.sa .qh{border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin-bottom:22px}.sa .qh .k{margin-bottom:6px}.sa .qh tr:last-child td{border-bottom:0}"
    return f"<style>{CSS}{dark}{extra}</style><div class='sa'>{dict(top=top, rest=rest, all=top + rest)[part]}</div>"


def show_in_chat(report, link, history=(), packages=(), short=False):
    """report: the saved summary. link(package) -> address of the original PDF. short: band only, details on a click."""
    import streamlit as st
    theme = "dark" if getattr(getattr(st.context, "theme", None), "type", None) == "dark" else "light"
    rows = quarter_rows(history, packages)

    def draw(item):
        if item["kind"] == "error":
            st.warning(f"{item['title']} was not summarised: {item['error']}")
            return
        url = link if item["kind"] == "company" else link(item.get("package"))
        mine = [h for c, h in rows if item["kind"] == "call" and c == item["data"]["latest"]["company"]]
        if not short:
            st.html(fragment(item, url, theme, "all", mine))
        else:
            st.html(fragment(item, url, theme, "top", mine))
            with st.expander("Read the full " + ("comparison" if item["kind"] == "call" and item["data"].get("track") else "answer" if item["kind"] == "company" else "summary")):
                st.html(fragment(item, url, theme, "rest"))
    items = report["results"]
    if len(items) == 1:
        draw(items[0])
    else:
        for tab, item in zip(st.tabs([x["title"] for x in items]), items):
            with tab:
                draw(item)
    u = report["usage"]
    notes = [n for n in report.get("notes", [])]
    st.caption(" ".join(notes + [f"{u['calls']} paid model calls, about ${u['cost_usd']:.3f}, {u['seconds']:.0f} seconds." if u["calls"] else "Shown from saved results. No paid calls."]))


def quarter_rows(history, packages=()):
    """Quarter history from the summaries saved in this chat. Newest answer wins."""
    rows = {}
    for _, turn in history:
        for item in ((((turn or {}).get("response") or {}).get("summary_report") or {}).get("results") or []):
            if item["kind"] == "call" and (not packages or item.get("package") in packages):
                latest = item["data"]["latest"]
                for h in item["data"]["history"]:
                    old = rows.get((latest["company"], h["quarter"]), {})
                    grade = shown_result(latest["result"], latest["metrics"], latest["quarter"]) if h["quarter"] == latest["quarter"] else shown_result(dict(label=h["result"], why=old.get("why", "")))
                    rows[(latest["company"], h["quarter"])] = dict(h, result=grade["label"], why=grade["why"].replace(" vs last year", ""))
    return sorted(((c, h) for (c, _), h in rows.items()), key=lambda x: (x[0], -period_index(x[1]["quarter"])))


def show_quarter_history(history, documents):
    """Used only by the older screen's sidebar."""
    import streamlit as st
    rows = quarter_rows(history, {d.get("package_sha256") for d in documents or []})
    if not rows:
        return False
    with st.expander("Quarter history", expanded=True):
        st.table([{"Quarter": h["quarter"], "Results": h["result"], "Management": h["sentiment"]} for _, h in rows])
    return True
