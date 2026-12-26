/**
 * DCF editor in the detail sheet of Innerer Wert (#239): the fields of the Streamlit editor, a preview of the
 * unsaved input and saving to the Pi.
 *
 * The server validates and calculates (`POST /api/dcf/preview`); the browser collects the input, shows the
 * answer and follows the run that values the saved assumptions.
 */
import { post } from "./api.js";
import { el } from "./dom.js";
import { lines } from "./positions.js";
import { followRequest } from "./refresh.js";
import { textButton } from "./term.js";
import { note } from "./view.js";

const DEBOUNCE = 600;

// Per stock, as long as the page lives: the unsaved input on one stored state and the last save.
const stocks = new Map();

/** Name an input by the mark that opens its help; it is no `<label>`, so a tap leaves the input alone. */
export function helpName(text, help) {
  return el("p", { class: "field-label" }, textButton(text, text, help));
}

/** Drop the unsaved input kept under a key, for a stock the page forgets. */
export function forgetDraft(key) {
  stocks.delete(key);
}

/**
 * Put calculated input into the editor of a stock as if it had been typed; nothing is saved.
 *
 * @param {string} key Key the editor keeps its input under.
 * @param {object} proposal Forms of all scenarios with their `base_revision` and `data_version`; an editor on
 *   another state drops them.
 */
export function applyDrafts(key, { base_revision: revision, data_version: version, scenarios }) {
  const drafts = Object.fromEntries(scenarios.map(({ key: scenario, state, ...input }) => (
    [scenario, { input, state, edited: true }]
  )));
  stocks.set(key, { basis: `${revision}/${version}`, open: true, run: {}, drafts });
}

/** Take over the stored forms; what was typed on the same stored state stays. */
function stockState(identity, { base_revision: revision, data_version: version, scenarios }) {
  const basis = `${revision}/${version}`;
  const previous = stocks.get(identity);
  // Another stored state settles a conflict.
  const run = previous?.run.conflict && previous.basis !== basis ? {} : previous?.run ?? {};
  const stock = { basis, open: previous?.open, run, drafts: {} };
  for (const { key, values, first_year_end, confirmed, investment_phase, state } of scenarios) {
    const typed = previous?.basis === basis && previous.drafts[key].edited;
    stock.drafts[key] = typed ? previous.drafts[key] : {
      input: { values: { ...values }, first_year_end, confirmed, investment_phase }, state,
    };
  }
  // A running save keeps reporting into the object it started with.
  if (previous) Object.assign(previous, stock);
  else stocks.set(identity, stock);
  return previous ?? stock;
}

/**
 * Build the editor of one scenario.
 *
 * @param {string} identity `detail_key` of the stock.
 * @param {object} editor `editor` of `GET /api/valuation/<identity>`.
 * @param {string} label Name of the chosen scenario.
 * @param {function(?object): void} showPreview Draws the preview of unsaved input, or the stored scenario.
 * @param {function(): void} reload Loads the stored detail again.
 * @param {object} [options]
 * @param {string} [options.key] Keeps the unsaved input apart from other forms on the same stock.
 * @param {boolean} [options.savable] Without it there is no button to save, only the preview.
 * @param {object} [options.basis] What the preview is calculated on, by default the stored stock.
 * @param {function(): object} [options.headers] Further headers of the preview request.
 * @returns {Element} Collapsed form, or the note why there is none.
 */
export function draftEditor(
  identity, editor, label, showPreview, reload,
  { key = identity, savable = true, basis = { identity }, headers = () => ({}) } = {},
) {
  if (editor.note) return note(editor.note);
  const scenario = editor.scenarios.find((one) => one.label === label);
  const stock = stockState(key, editor);
  const draft = stock.drafts[scenario.key];
  const { input } = draft;
  const fields = new Map();
  let timer;

  const body = () => ({
    scenario: scenario.key, ...input, base_revision: editor.base_revision, data_version: editor.data_version,
  });

  /** Take over one input and ask for the preview once the typing pauses. */
  function change(apply) {
    apply();
    draft.edited = true;
    clearTimeout(timer);
    timer = setTimeout(preview, DEBOUNCE);
  }

  /** Ask for the preview of the current input; only the newest answer is shown. */
  async function preview() {
    draft.request = (draft.request ?? 0) + 1;
    const { request } = draft;
    try {
      const answer = await post("/api/dcf/preview", { ...basis, draft: body() }, headers());
      if (request !== draft.request) return;
      if (!answer.available) throw new Error(answer.message);
      draft.state = answer;
    } catch (error) {
      if (request !== draft.request) return;
      // The shown figures no longer belong to the input.
      draft.state = { ...draft.state, status: error.message, preview: null, gaps: null };
      // An own save also changes the stored state, and a newer editor may already have replaced this input.
      if (error.status === 409 && !stock.run.busy && stock.drafts[scenario.key] === draft) {
        stock.run = { message: error.message, conflict: true };
        stock.showRun();
      }
    }
    draft.show();
  }

  /** Save the shown scenario and follow the run that values it. */
  async function save() {
    const started = Date.now();
    stock.run = { busy: true };
    stock.showRun();
    try {
      const { id, label: state } = await post(`/api/assumptions/${encodeURIComponent(identity)}`, body());
      stock.run = { busy: true, message: `Bewertung ${state}` };
      stock.showRun();
      await followRequest(id, started, (answer) => {
        const conflict = answer.status === "conflict";
        let message = answer.error?.message ?? `Bewertung ${answer.label}`;
        if (conflict) message = answer.label;
        stock.run = { busy: !answer.final, message, conflict };
        stock.showRun();
        if (answer.reload) stock.reload();
      });
      stock.run.busy = false;
    } catch (error) {
      stock.run = { message: error.message, conflict: error.status === 409 };
      if (error.body?.errors) {
        // As in Streamlit, empty fields show their error once saving was tried.
        draft.attempted = true;
        draft.state = { ...draft.state, errors: error.body.errors };
        draft.show();
      }
    }
    stock.showRun();
  }

  /** Build one labelled input with its error below. */
  function field(id) {
    const { label: text, help, multiline, max_length: maxLength, inputmode } = editor.fields[id];
    const control = el(multiline ? "textarea" : "input", {
      id: `draft-${id}`,
      type: multiline ? null : "text",
      value: multiline ? null : input.values[id],
      rows: multiline ? 3 : null,
      maxlength: maxLength,
      inputmode,
      autocomplete: "off",
      title: help,
      "aria-label": text,
      "aria-describedby": `draft-${id}-error`,
      oninput: (event) => change(() => {
        input.values[id] = event.target.value;
      }),
    }, multiline ? input.values[id] : null);
    const error = el("p", { id: `draft-${id}-error`, class: "field-error" });
    fields.set(id, { control, error });
    return el("div", { class: "field" }, helpName(text, help), control, error);
  }

  /** Build one checkbox over a boolean of the form; with a help its text is the mark, not the label. */
  function checkbox(key, text, help, then) {
    const onchange = (event) => change(() => {
      input[key] = event.target.checked;
      then?.();
    });
    const box = el("input", {
      type: "checkbox", checked: input[key], onchange, title: help, "aria-label": help ? text : null,
    });
    return help
      ? el("div", { class: "switch" }, el("label", null, box), textButton(text, text, help))
      : el("label", { class: "switch" }, box, text);
  }

  const { period, rates, terminal, phase, help } = editor;
  const dateError = el("p", { class: "field-error" });
  const date = el("input", {
    id: "draft-first-year-end",
    type: "date",
    value: input.first_year_end,
    min: period.min,
    max: period.max,
    title: period.help,
    "aria-label": period.label,
    onchange: (event) => change(() => {
      input.first_year_end = event.target.value;
    }),
  });
  const years = editor.years.map((ids) => {
    const legend = el("legend");
    return { legend, node: el("fieldset", null, legend, ids.map(field)) };
  });
  const terminalNote = el("p", { class: "note" });
  const capex = el("div");
  const terminalFields = el("fieldset", null, el("legend", null, terminal.title), terminalNote, terminal.fields.map(field), capex);
  const rationale = [field("rationale"), field("t.rationale")];
  const phaseReason = field("phase_reason");
  const showPhase = () => {
    if (input.investment_phase) phaseReason.removeAttribute("hidden");
    else phaseReason.setAttribute("hidden", "");
  };
  showPhase();
  const formError = el("p", { class: "field-error" });
  const status = el("p", { class: "note", role: "status" });
  const gaps = el("div");
  const button = el("button", { type: "button", onclick: save }, scenario.save_label);
  const message = el("p", { class: "notice", role: "status" });
  const conflict = el("div");

  /** Show everything that follows the input. */
  function showState() {
    const { errors, year_titles: titles, terminal_note: text, capex: copy, gaps: missing } = draft.state;
    for (const [id, { control, error }] of fields) {
      const shown = errors[id] && (draft.attempted || input.values[id].trim()) ? `Fehler: ${errors[id]}` : "";
      error.replaceChildren(shown);
      control.setAttribute("aria-invalid", Boolean(shown));
    }
    dateError.replaceChildren(errors.first_year_end ? `Fehler: ${errors.first_year_end}` : "");
    formError.replaceChildren(errors._form ? `Fehler: ${errors._form}` : "");
    years.forEach(({ legend }, index) => legend.replaceChildren(titles[index]));
    terminalNote.replaceChildren(text ?? "");
    capex.replaceChildren(...(copy ? [
      note(copy.text),
      el("button", {
        type: "button",
        onclick: () => change(() => {
          input.values["t.capex"] = copy.input;
          fields.get("t.capex").control.value = copy.input;
        }),
      }, copy.label),
    ] : []));
    status.replaceChildren(draft.state.status);
    gaps.replaceChildren(...(missing ? [note(missing.title), lines(missing.lines)] : []));
  }

  /** Show the last save; a conflict offers to drop the input and load what is stored now. */
  function showRun() {
    const { busy, message: text, conflict: stale } = stock.run;
    button.disabled = Boolean(busy || editor.save_disabled);
    message.replaceChildren(text ?? "");
    if (text) message.removeAttribute("hidden");
    else message.setAttribute("hidden", "");
    const onclick = () => {
      forgetDraft(key);
      reload();
    };
    conflict.replaceChildren(...(stale ? [el("button", { type: "button", onclick }, "Gespeicherten Stand neu laden")] : []));
  }

  // The newest editor of this draft and stock draws what arrives later.
  draft.show = () => {
    showState();
    showPreview(draft.state.preview);
  };
  stock.showRun = showRun;
  stock.reload = reload;
  draft.show();
  showRun();

  return el(
    "details",
    {
      class: "editor",
      open: stock.open,
      ontoggle: (event) => {
        stock.open = event.target.open;
      },
    },
    el("summary", null, editor.title),
    el(
      "div",
      { class: "position" },
      editor.intro.map(note),
      el("details", null, el("summary", null, help.label), note(help.caption), lines(help.lines)),
      scenario.notices.map((text) => el("p", { class: "notice" }, text)),
      el("h4", null, period.title),
      el("div", { class: "field" }, helpName(period.label, period.help), date, dateError),
      note(period.caption),
      years.map(({ node }) => node),
      el("fieldset", null, el("legend", null, rates.title), rates.fields.map(field)),
      terminalFields,
      rationale,
      checkbox("investment_phase", phase.label, phase.help, showPhase),
      phaseReason,
      checkbox("confirmed", editor.confirm_label),
      formError,
      status,
      gaps,
      savable && [button, editor.save_disabled && note(editor.save_disabled)],
      message,
      conflict,
    ),
  );
}
