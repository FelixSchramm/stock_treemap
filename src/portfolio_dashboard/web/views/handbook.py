"""View model of the web Handbuch (#240): ``handbook.md`` split by ``handbook.parse``.

Code references are resolved like in Streamlit (absolute GitHub links with the current line), so the
browser only renders Markdown. Pictures point to ``IMAGE_PATH``, which the server serves.
"""

from pathlib import Path

from portfolio_dashboard import handbook

IMAGE_PATH = "/api/handbook/images/"


def handbook_images(book: handbook.Handbook) -> dict[str, Path]:
    """Return the pictures of the handbook.

    :param book: Parsed handbook.
    :return: Path per file name, the only files the server hands out for the handbook.
    """
    return {
        block.path.name: block.path
        for section in book.sections
        for block in handbook.blocks(section.body)
        if isinstance(block, handbook.Image)
    }


def _body(markdown: str) -> str:
    """Resolve the links of a section and point its pictures to the server.

    :param markdown: Section body as written in ``handbook.md``.
    :return: Markdown for the browser.
    """
    return "\n\n".join(
        f"![{block.alt}]({IMAGE_PATH}{block.path.name})" if isinstance(block, handbook.Image)
        else handbook.resolve_links(block)
        for block in handbook.blocks(markdown)
    )


def handbook_terms(book: handbook.Handbook) -> dict[str, dict[str, str]]:
    """Build the short explanations of the term fields.

    :param book: Parsed handbook.
    :return: Title, text and detail anchor per term anchor.
    """
    return {
        term.anchor: {"title": term.title, "text": term.text, "detail": term.detail}
        for term in handbook.terms(book)
    }


def handbook_view(book: handbook.Handbook) -> dict[str, object]:
    """Build the whole handbook for the browser.

    :param book: Parsed handbook.
    :return: Title, introduction and sections with anchor, level, title and Markdown body.
    """
    return {
        "title": book.title,
        "intro": handbook.resolve_links(book.intro),
        "sections": [
            {"anchor": section.anchor, "level": section.level, "title": section.title, "body": _body(section.body)}
            for section in book.sections
        ],
    }
