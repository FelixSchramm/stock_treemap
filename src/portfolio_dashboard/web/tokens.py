"""Design tokens of ``ci.json`` for the web app: the CSS variables and the web app manifest.

``ci.json`` stays the only source of colours; the server generates both documents
from it, so no stylesheet repeats a hex value.
"""

import json
from collections.abc import Iterator
from pathlib import Path

# Read directly: ``portfolio_dashboard.design`` would pull Plotly into the web server.
CI = json.loads((Path(__file__).resolve().parents[1] / "ci.json").read_text(encoding="utf-8"))
MODES = ("dark", "light")


def _colours(
    node: object, path: tuple[str, ...], mode: str | None = None
) -> Iterator[tuple[str | None, str, str]]:
    """Walk one ``ci.json`` subtree and yield every colour with its variable name.

    A key ``dark`` or ``light`` (or a pair such as ``returns_dark``/``returns_light``)
    selects the mode and is left out of the name; ``brand.forest_dark`` has no light
    sibling and therefore stays an ordinary colour of both modes.

    :param node: Colour string, list of colours or mapping.
    :param path: Name parts collected so far.
    :param mode: ``dark``, ``light`` or ``None`` for both.
    :return: Iterator of ``(mode, variable name, colour)``.
    """
    if isinstance(node, str):
        if node.startswith(("#", "rgb")):
            yield mode, "-".join(path).replace("_", "-"), node
    elif isinstance(node, list):
        for index, item in enumerate(node, 1):
            slot = item.get("slot", index) if isinstance(item, dict) else index
            yield from _colours(item, (*path, str(slot)), mode)
    elif isinstance(node, dict):
        if "hex" in node:  # ``{hex, role, source}``: the other fields are prose
            yield from _colours(node["hex"], path, mode)
            return
        for key, child in node.items():
            stem, _, suffix = key.rpartition("_")
            if key in MODES:
                yield from _colours(child, path, key)
            elif suffix in MODES and all(f"{stem}_{other}" in node for other in MODES):
                yield from _colours(child, (*path, stem), suffix)
            else:
                yield from _colours(child, (*path, key), mode)


def tokens_css(ci: dict) -> str:
    """Build ``tokens.css``: a dark block (default) and a light block of CSS variables.

    :param ci: Parsed ``ci.json``.
    :return: Stylesheet; the light block applies to ``<html data-theme="light">``.
    """
    colours = list(_colours(ci["color"], ()))
    shared = [f"--font-family: {ci['typography']['font_family']['stack_css']};"]
    shared += [f"--space-{key}: {value}px;" for key, value in ci["spacing_px"].items()]
    shared += [f"--radius-{key}: {value}px;" for key, value in ci["radius_px"].items()]
    blocks = []
    for selector, mode in ((":root", "dark"), (':root[data-theme="light"]', "light")):
        lines = [f"color-scheme: {mode};"]
        lines += shared if mode == "dark" else []
        lines += [f"--{name}: {value};" for own, name, value in colours if own in (None, mode)]
        blocks.append("\n".join([f"{selector} {{", *(f"  {line}" for line in lines), "}"]))
    return "/* Generated from ci.json by portfolio_dashboard.web.tokens. */\n" + "\n".join(blocks) + "\n"


def web_manifest(ci: dict) -> dict[str, object]:
    """Build the web app manifest that puts "Depot" on the home screen.

    :param ci: Parsed ``ci.json``.
    :return: Manifest mapping; colours are the page colour of the default mode.
    """
    page = ci["color"]["neutral"][ci["meta"]["default_mode"]]["page"]
    return {
        "name": "Depot",
        "short_name": "Depot",
        "lang": "de",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": page,
        "theme_color": page,
        "icons": [
            {"src": "/static/icons/icon.svg", "sizes": "any", "type": "image/svg+xml"},
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
