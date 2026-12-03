// Column filters for the outcomes table. Pure functions, so they can be tested without a browser.

// Each filter reads one outcomes.csv column. "match" filters turn a *_changed column into matches / changed,
// "yesNo" filters turn a true/false column into yes / no.
export const FILTERS = [
  { key: "category", label: "Category", column: "category" },
  { key: "reason", label: "Disqualified reason (pipeline)", column: "disqualified_reason" },
  { key: "sourceReason", label: "disqualified_reason (source)", column: "disqualified_reason", source: true },
  { key: "initial", label: "Initial status", column: "initial_status" },
  { key: "final", label: "Final status", column: "new_status" },
  { key: "statusMatch", label: "Status match", column: "status_changed", match: true },
  { key: "reasonMatch", label: "Reason match", column: "reason_changed", match: true },
  { key: "invitation", label: "Call invitation", column: "call_invitation", yesNo: true },
];

const EMPTY = "(none)";

/**
 * Index of a column, preferring the outcome part of outcomes.csv (after the empty separator column): the source
 * part can repeat a name, e.g. `disqualified_reason` is both the rep's original reason and the pipeline's.
 */
export function columnIndex(header, name, { source = false } = {}) {
  const sep = header.indexOf("");
  if (source) {
    // The uploaded file's own column: before the separator (or anywhere if there is no separator).
    const i = header.indexOf(name);
    return sep < 0 || i < sep ? i : -1;
  }
  if (sep >= 0) {
    const i = header.indexOf(name, sep + 1);
    if (i >= 0) return i;
  }
  return header.indexOf(name);
}

/** The value a row shows for a filter: "matches"/"changed" for match filters, "(none)" for blanks. */
export function filterValue(filter, row, header) {
  const i = columnIndex(header, filter.column, filter);
  if (i < 0) return undefined;
  const v = row[i] ?? "";
  if (filter.match) return v === "false" ? "matches" : v === "true" ? "changed" : EMPTY;
  if (filter.yesNo) return v === "true" ? "yes" : v === "false" ? "no" : EMPTY;
  return v === "" ? EMPTY : v;
}

// `selected` maps each filter key to an array of chosen values: [] = any value. Within one filter the values are
// alternatives (OR); different filters must all match (AND).

/** Options for each filter, with counts, from the rows that pass all the *other* filters. */
export function filterOptions(rows, header, selected) {
  const out = {};
  for (const f of FILTERS) {
    if (columnIndex(header, f.column, f) < 0) continue;
    const others = { ...selected, [f.key]: [] };
    const counts = new Map();
    for (const row of applyFilters(rows, header, others)) {
      const v = filterValue(f, row, header);
      counts.set(v, (counts.get(v) || 0) + 1);
    }
    out[f.key] = [...counts.entries()].sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0])));
  }
  return out;
}

/** Rows passing every filter (any of its selected values) and the free-text query. */
export function applyFilters(rows, header, selected, query = "") {
  const active = FILTERS.filter((f) => selected[f.key]?.length && columnIndex(header, f.column, f) >= 0);
  const q = query.trim().toLowerCase();
  return rows.filter(
    (row) =>
      active.every((f) => selected[f.key].includes(filterValue(f, row, header))) &&
      (!q || row.some((cell) => cell.toLowerCase().includes(q))),
  );
}
