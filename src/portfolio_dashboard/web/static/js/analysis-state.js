/**
 * URL representation of the controls shared by Technik, Fundamental and Sentiment.
 */

export const MAX_COMPARISONS = 3;
export const CURRENCIES = ["EUR", "USD"];
export const RETURN_BASES = { true: "Gesamtrendite-Näherung", false: "Kursrendite" };
export const WINDOWS = { 6: "6 Monate", 12: "1 Jahr", 36: "3 Jahre", 60: "5 Jahre" };

/**
 * Read the choices from the query inside the fragment, using the API defaults. `compare` is `null` while the
 * address says nothing about it; an empty value is the choice to compare with nobody.
 */
export function readAnalysisChoice(query) {
  const params = new URLSearchParams(query);
  const company = params.get("c") ?? "";
  const compare = params.has("compare") ? [...new Set(params.get("compare").split(","))]
    .filter((key) => key && key !== company)
    .slice(0, MAX_COMPARISONS) : null;
  const currency = params.get("cur");
  const months = params.get("months");
  return {
    company,
    compare,
    currency: CURRENCIES.includes(currency) ? currency : "EUR",
    total: params.get("total") === "false" ? "false" : "true",
    months: Object.hasOwn(WINDOWS, months) ? months : "12",
  };
}

/** Build a shareable route with the non-default choices. */
export function analysisHash(tab, sub, choice) {
  const path = sub ? `#/${tab}/${sub}` : `#/${tab}`;
  if (!choice) return path;
  const params = new URLSearchParams();
  if (choice.company) params.set("c", choice.company);
  if (choice.currency !== "EUR") params.set("cur", choice.currency);
  if (choice.total !== "true") params.set("total", choice.total);
  if (choice.months !== "12") params.set("months", choice.months);
  if (choice.compare) params.set("compare", choice.compare.filter(Boolean).join(","));
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

/** Translate the shared choices to the analysis endpoint's parameters. */
export function analysisPath(tab, sub, { company, currency, total, months, compare }) {
  const params = new URLSearchParams({ tab, sub, currency, total, months, compare: compare.filter(Boolean).join(",") });
  return `/api/analysis/${encodeURIComponent(company)}?${params}`;
}
