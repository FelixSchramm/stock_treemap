/**
 * Detail sheet for the views: the modal `<dialog id="sheet">`, which slides up on phones and sits on
 * the right on desktop. Escape and "Schließen" close it natively.
 */

/**
 * Open the sheet, or replace what an open sheet shows.
 *
 * @param {string} title Heading.
 * @param {...Node} content Nodes built with `el()`.
 */
export function openSheet(title, ...content) {
  const sheet = document.getElementById("sheet");
  document.getElementById("sheet-title").textContent = title;
  document.getElementById("sheet-body").replaceChildren(...content);
  // An open sheet only gets the new content.
  if (!sheet.open) sheet.showModal();
  // A dialog keeps its scroll position, even while closed; only an open one can be scrolled back.
  sheet.scrollTop = 0;
}

/**
 * Close the sheet; nothing happens when it is closed already.
 */
export function closeSheet() {
  // The page may already be empty after a sign-out, while the history buttons still work.
  document.getElementById("sheet")?.close();
}
