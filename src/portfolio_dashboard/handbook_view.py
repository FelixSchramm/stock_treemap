"""«Handbuch» view and the quiet info hints that lead into it.

The view shows the whole analysis handbook (``handbook.md``) with a table of
contents. A hint is a small tertiary popover next to a complex figure: it shows
the definition and the core formula of the matching handbook section and jumps
to exactly that section. Navigation runs through session keys only; the
dashboard shell asks :func:`navigate` which area to show.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import streamlit as st

from portfolio_dashboard import handbook

AREA = "Handbuch"
TARGET_KEY = "handbook.target"  # section to scroll to once, set by a hint
ORIGIN_KEY = "handbook.origin"  # (area, anchor) for «Zurück» while the Handbuch is open
BACK_KEY = "handbook.back"
_DETAILED = 2  # hints with more sections list only their titles
_SCROLL = (
    "<script>(() => {{"
    "const go = () => document.querySelector({selector})?.scrollIntoView({{block: 'start'}});"
    "go(); setTimeout(go, 400);"
    "}})();</script>"
)


def navigate(current: str | None) -> str | None:
    """Tell the dashboard which area a hint or back button asked for.

    Leaving the Handbuch any other way forgets the way back.

    :param current: Area selected before this run.
    :return: ``AREA`` after a hint click, the remembered area after «Zurück»,
        otherwise None.
    """
    target = st.session_state.get(TARGET_KEY)
    if target:
        if current != AREA:
            st.session_state[ORIGIN_KEY] = (current, target)
        return AREA
    origin = st.session_state.get(ORIGIN_KEY)
    if st.session_state.pop(BACK_KEY, False):
        st.session_state.pop(ORIGIN_KEY, None)
        return origin[0] if origin else None
    if current != AREA:
        st.session_state.pop(ORIGIN_KEY, None)
    return None


def _open(anchor: str) -> None:
    """Remember the section a hint asked for.

    :param anchor: Section anchor.
    """
    st.session_state[TARGET_KEY] = anchor


def _back() -> None:
    """Ask the dashboard to return to the area the hint came from."""
    st.session_state[BACK_KEY] = True


def hint(*anchors: str, key: str) -> None:
    """Render a quiet info icon that explains handbook sections.

    One or two sections show title, definition, formula and a jump button;
    more sections show a list of jump buttons.

    :param anchors: Section anchors in ``handbook.md``.
    :param key: Suffix that makes the widget keys unique on the page.
    :raises KeyError: If an anchor does not exist.
    """
    book = handbook.load()
    summaries = [handbook.summary(book.section(anchor)) for anchor in anchors]
    label = "Erklärung im Handbuch: " + ", ".join(s.title for s in summaries)
    with st.container(key=f"handbook-hint-{key}", width="content"):
        with st.popover(label, icon=":material/info:", type="tertiary",
                        key=f"handbook-popover-{key}"):
            detailed = len(summaries) <= _DETAILED
            if not detailed:
                st.markdown("**Im Handbuch erklärt**")
            for summary in summaries:
                if detailed:
                    st.markdown(f"**{summary.title}**")
                    st.markdown(summary.text)
                    if summary.formula:
                        st.markdown(f"$$\n{summary.formula}\n$$")
                st.button(
                    f"Im Handbuch: {summary.label}" if detailed else summary.label,
                    key=f"handbook-open-{key}-{summary.anchor}",
                    on_click=_open,
                    args=(summary.anchor,),
                    type="tertiary",
                    icon=":material/menu_book:",
                )


@contextmanager
def hinted(*anchors: str, key: str) -> Iterator[None]:
    """Place a hint right after the content rendered inside the block.

    Render the content with ``width="content"`` so the icon follows the text.

    :param anchors: Section anchors in ``handbook.md``.
    :param key: Suffix that makes the widget keys unique on the page.
    """
    with st.container(horizontal=True, vertical_alignment="center", gap="small",
                      wrap=False, key=f"handbook-row-{key}"):
        yield
        hint(*anchors, key=key)


def contents(book: handbook.Handbook) -> str:
    """Build the table of contents as a nested Markdown list of in-page links.

    :param book: Parsed handbook.
    :return: Markdown list of chapters and sections.
    """
    indent = {2: "", 3: "    "}
    return "\n".join(
        f"{indent[section.level]}- [{section.title}](#{section.anchor})"
        for section in book.sections
        if section.level in indent
    )


def render() -> None:
    """Render the whole handbook and scroll to a section a hint asked for."""
    book = handbook.load()
    target = st.session_state.pop(TARGET_KEY, None)
    origin, back_anchor = st.session_state.get(ORIGIN_KEY) or (None, None)
    st.markdown(f"**{book.title}.** " + handbook.resolve_links(book.intro))
    with st.expander("Inhalt", expanded=True):
        st.markdown(contents(book))
    for section in book.sections:
        with st.container(key=f"handbook-section-{section.anchor}"):
            if section.anchor == back_anchor and origin:
                st.button(f"Zurück zu {origin}", key="handbook-back", on_click=_back,
                          type="tertiary", icon=":material/arrow_back:")
            if section.level == 2:
                st.header(section.title, anchor=section.anchor)
            elif section.level == 3:
                st.subheader(section.title, anchor=section.anchor)
            for block in handbook.blocks(section.body):
                if isinstance(block, handbook.Image):
                    st.image(str(block.path), alt=block.alt)
                else:
                    st.markdown(handbook.resolve_links(block))
    if target is not None and any(s.anchor == target for s in book.sections):
        selector = json.dumps(f".st-key-handbook-section-{target}")
        st.html(_SCROLL.format(selector=selector), unsafe_allow_javascript=True)
