import { test } from "node:test";
import assert from "node:assert/strict";
import { applyFilters, columnIndex, filterOptions, filterValue, FILTERS } from "./filters.js";

const header = ["lead_id", "", "category", "new_status", "initial_status", "status_changed", "reason_changed"];
const rows = [
  ["L1", "", "ICP-LEAD", "Working", "Nurture", "true", "false"],
  ["L2", "", "ICP-LEAD", "Working", "Working", "false", "false"],
  ["L3", "", "NO-GO LEAD", "Disqualified", "Disqualified", "false", "true"],
  ["L4", "", "REVIEW", "Working", "", "true", "false"],
];
const none = { category: [], reason: [], sourceReason: [], initial: [], final: [], statusMatch: [], reasonMatch: [], invitation: [] };
const ids = (rs) => rs.map((r) => r[0]);
const byKey = (k) => FILTERS.find((f) => f.key === k);

test("match filters read the *_changed columns", () => {
  assert.equal(filterValue(byKey("statusMatch"), rows[0], header), "changed");
  assert.equal(filterValue(byKey("statusMatch"), rows[1], header), "matches");
  assert.equal(filterValue(byKey("initial"), rows[3], header), "(none)");
});

test("filters combine with each other and with the text query", () => {
  assert.deepEqual(ids(applyFilters(rows, header, { ...none, category: ["ICP-LEAD"] })), ["L1", "L2"]);
  assert.deepEqual(ids(applyFilters(rows, header, { ...none, category: ["ICP-LEAD"], statusMatch: ["matches"] })), ["L2"]);
  assert.deepEqual(ids(applyFilters(rows, header, { ...none, reasonMatch: ["changed"] })), ["L3"]);
  assert.deepEqual(ids(applyFilters(rows, header, { ...none, final: ["Working"] }, "nurture")), ["L1"]);
  assert.deepEqual(ids(applyFilters(rows, header, none)), ["L1", "L2", "L3", "L4"]);
});

test("options count rows that pass the other filters", () => {
  const opts = filterOptions(rows, header, { ...none, final: ["Working"] });
  assert.deepEqual(opts.category, [["ICP-LEAD", 2], ["REVIEW", 1]]);
  assert.deepEqual(opts.final, [["Working", 3], ["Disqualified", 1]]); // its own selection doesn't narrow it
});

test("a missing column disables that filter instead of hiding every row", () => {
  const short = ["lead_id", "category"];
  assert.equal(filterOptions([["L1", "X"]], short, none).initial, undefined);
  assert.deepEqual(ids(applyFilters([["L1", "X"]], short, { ...none, initial: ["Working"] })), ["L1"]);
});

test("several values in one filter are alternatives; filters still combine", () => {
  assert.deepEqual(ids(applyFilters(rows, header, { ...none, category: ["ICP-LEAD", "REVIEW"] })), ["L1", "L2", "L4"]);
  assert.deepEqual(
    ids(applyFilters(rows, header, { ...none, category: ["ICP-LEAD", "NO-GO LEAD"], initial: ["Nurture", "Disqualified"] })),
    ["L1", "L3"],
  );
  assert.deepEqual(ids(applyFilters(rows, header, { ...none, statusMatch: ["matches", "changed"] })), ["L1", "L2", "L3", "L4"]);
});

test("disqualified_reason reads the pipeline's column, not the source column of the same name", () => {
  const h = ["lead_id", "disqualified_reason", "", "category", "disqualified_reason"];
  const data = [
    ["L1", "Too small", "", "NO-GO LEAD", "spam"],
    ["L2", "Vendor pitch", "", "NO-GO LEAD", "vendor pitch"],
    ["L3", "", "", "ICP-LEAD", ""],
  ];
  assert.equal(columnIndex(h, "disqualified_reason"), 4);
  assert.equal(columnIndex(h, "lead_id"), 0); // only in the source part: still found
  assert.deepEqual(ids(applyFilters(data, h, { ...none, reason: ["spam", "vendor pitch"] })), ["L1", "L2"]);
  assert.deepEqual(ids(applyFilters(data, h, { ...none, reason: ["(none)"] })), ["L3"]);
  assert.deepEqual(filterOptions(data, h, none).reason, [["(none)", 1], ["spam", 1], ["vendor pitch", 1]]);
});

test("the source disqualified_reason filter reads the uploaded file's column", () => {
  const h = ["lead_id", "disqualified_reason", "", "category", "disqualified_reason"];
  const data = [
    ["L1", "Too small", "", "ICP-LEAD", ""],
    ["L2", "Vendor pitch", "", "NO-GO LEAD", "vendor pitch"],
    ["L3", "", "", "REVIEW", ""],
  ];
  assert.equal(columnIndex(h, "disqualified_reason", { source: true }), 1);
  assert.deepEqual(ids(applyFilters(data, h, { ...none, sourceReason: ["Too small"] })), ["L1"]);
  assert.deepEqual(ids(applyFilters(data, h, { ...none, sourceReason: ["Too small", "(none)"] })), ["L1", "L3"]);
  // Source reason and pipeline reason filter independently.
  assert.deepEqual(ids(applyFilters(data, h, { ...none, sourceReason: ["Vendor pitch"], reason: ["vendor pitch"] })), ["L2"]);
  assert.deepEqual(filterOptions(data, h, none).sourceReason, [["(none)", 1], ["Too small", 1], ["Vendor pitch", 1]]);
  // A column that exists only after the separator is not a source column.
  assert.equal(columnIndex(["lead_id", "", "category"], "category", { source: true }), -1);
});

test("the call invitation filter reads call_invitation as yes / no", () => {
  const h = ["lead_id", "", "category", "call_invitation"];
  const data = [["L1", "", "ICP-LEAD", "true"], ["L2", "", "ICP-LEAD", "false"], ["L3", "", "REVIEW", "false"]];
  assert.deepEqual(ids(applyFilters(data, h, { ...none, invitation: ["yes"] })), ["L1"]);
  assert.deepEqual(filterOptions(data, h, none).invitation, [["no", 2], ["yes", 1]]);
});
