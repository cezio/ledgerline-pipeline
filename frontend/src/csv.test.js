import { test } from "node:test";
import assert from "node:assert/strict";
import { parseCsv } from "./csv.js";

test("plain rows", () => {
  assert.deepEqual(parseCsv("a,b\n1,2\n"), [["a", "b"], ["1", "2"]]);
});

test("quoted commas, quotes and line breaks", () => {
  const text = 'id,message\nL1,"We bill by retainer, ""mostly"".\nDemo?"\r\nL2,hi';
  assert.deepEqual(parseCsv(text), [["id", "message"], ["L1", 'We bill by retainer, "mostly".\nDemo?'], ["L2", "hi"]]);
});

test("empty fields, empty header column, BOM, blank lines", () => {
  assert.deepEqual(parseCsv("﻿a,,b\n\n1,,\n"), [["a", "", "b"], ["1", "", ""]]);
});
