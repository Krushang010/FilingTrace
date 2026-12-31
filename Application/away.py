"""Your own app on another device of yours: phone, tablet, other laptop.

On this computer nothing changes. Opened under another address, a page link would point to the backend, which only this computer can reach.
So there the page is shown inside the app, and paid calls can be allowed with a button instead of the black window.
"""
import re

import httpx
import pymupdf
import streamlit as st

import app.report_presentation_source_v3 as links

HERE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$")
sign = None                                          # online: adds a signature, so that a page opens in a new tab without the password
ONCE = 30                                            # calls for one press


def is_away():
    try:
        host = st.context.headers.get("Host") or "localhost"
    except Exception:                                # a test without a browser
        return False
    return not HERE.match(host)


def install():
    """Page links know where they are opened."""
    if hasattr(links.source_link, "inside"):
        return
    real = links.source_link

    def link(base, chat_id, package, page=None):
        url = real(base, chat_id, package, page)
        if not url or not is_away():
            return url
        return f"?chat={chat_id}&doc={package}&page={page if type(page) is int and page > 0 else 1}" + (f"&key={sign(chat_id, package)}" if sign else "")
    link.inside = real
    links.source_link = link


@st.cache_data(show_spinner=False, max_entries=6)
def pdf(url):
    r = httpx.get(url, timeout=60, trust_env=False)
    r.raise_for_status()
    return r.content


@st.cache_data(show_spinner=False, max_entries=60)
def picture(url, page):
    with pymupdf.open(stream=pdf(url), filetype="pdf") as doc:
        page = min(max(page, 1), len(doc))
        return doc[page - 1].get_pixmap(dpi=130).tobytes("png"), page, len(doc)


def show_page(base):
    """?chat=..&doc=..&page=..: one page of a PDF. Without these words in the address it does nothing."""
    q = st.query_params
    if "doc" not in q:
        return
    url, wanted = links.source_link.inside(base, q.get("chat", ""), q["doc"]), q.get("page", "1")
    if not url:
        st.error("This link is not complete. Please open the page again from the answer.")
        st.stop()
    try:
        image, page, pages = picture(url, int(wanted) if wanted.isdigit() else 1)
    except (httpx.HTTPError, RuntimeError, ValueError):
        st.error("This PDF is not in your chats any more, or the app on your computer is closed.")
        st.stop()
    a, b, c = st.columns([1, 1, 4], vertical_alignment="center")
    if a.button("Page before", disabled=page == 1):
        q["page"] = str(page - 1)
        st.rerun()
    if b.button("Next page", disabled=page == pages):
        q["page"] = str(page + 1)
        st.rerun()
    c.markdown(f"Page {page} of {pages}")
    st.image(image, width="stretch")
    st.stop()


def money(base):
    """How many paid calls are left, and a button for more. The backend takes this only with its own header, so no other website can press it."""
    def ask(method, **kw):
        r = httpx.request(method, base + "/owner/calls", headers={"X-FilingTrace": "owner"}, timeout=15, trust_env=False, **kw)
        r.raise_for_status()
        return r.json()["left"]
    try:
        left = ask("GET")
        st.caption(f"Paid AI calls allowed: {left}")
        if left < ONCE and st.button(f"Allow {ONCE} paid calls", icon=":material/payments:", width="stretch", help="A question usually takes 3 to 9 calls, about 1 to 4 cents."):
            ask("POST", params=dict(number=ONCE))
            st.rerun()
    except httpx.HTTPError:
        pass
