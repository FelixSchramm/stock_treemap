/**
 * «Handbuch»: the whole `handbook.md` with its table of contents (#240). `#/handbuch/<anchor>` scrolls to
 * that section and puts «Zurück» above it.
 */
import { api } from "./api.js";
import { el } from "./dom.js";
import { markdown } from "./markdown.js";
import { note } from "./view.js";

/** Build the table of contents of chapters and sections; passages without heading are left out. */
function contents(sections, open) {
  return el(
    "details",
    { class: "contents", open },
    el("summary", null, "Inhalt"),
    el("ul", null, sections.filter(({ level }) => level > 0).map(({ anchor, level, title }) => el(
      "li", { class: level === 3 ? "sub" : null }, el("a", { href: `#/handbuch/${anchor}` }, title),
    ))),
  );
}

/** Scroll a section to just below the sticky status bar. */
function jumpTo(section) {
  // The bar has no fixed height: its text wraps and the state of a refresh comes and goes.
  const bar = document.querySelector(".statusbar")?.offsetHeight ?? 0;
  section.setAttribute("style", `scroll-margin-top: ${bar}px`);
  section.scrollIntoView();
}

/**
 * Build the handbook.
 *
 * @param {?string} anchor Section to open, `null` for the top.
 * @param {?{href: string, name: string}} origin Route «Zurück» leads to, `null` without one.
 * @returns {Element} View that fills itself once the server has answered.
 */
export function handbookView(anchor, origin) {
  const view = el("div", { class: "handbook depot" }, note("Handbuch wird geladen …"));
  const back = origin && el("p", { class: "back" }, el("a", { href: origin.href }, `Zurück zu ${origin.name}`));

  /** Draw all sections and scroll to the asked one. */
  async function load() {
    const { title, intro, sections } = await api("/api/handbook");
    const index = sections.findIndex((section) => section.anchor === anchor);
    const parts = sections.map((section, at) => el(
      "section",
      // The browser puts off the layout of the sections below. Those above the asked one need their real
      // height at once, or the text would jump when the reader scrolls up.
      { class: at > index && "below" },
      at === index && back,
      section.level > 0 && el(`h${section.level}`, null, section.title),
      markdown(section.body),
    ));
    view.replaceChildren(...[
      // Without the asked section the way back stays on top.
      index < 0 && back,
      markdown(`**${title}.** ${intro}`),
      contents(sections, index < 0),
      parts,
    ].flat().filter(Boolean));
    if (index >= 0) jumpTo(parts[index]);
  }

  load().catch((error) => view.replaceChildren(note(error.message)));
  return view;
}
