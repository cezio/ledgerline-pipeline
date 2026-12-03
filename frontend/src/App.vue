<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { parseCsv } from "./csv.js";
import { applyFilters, FILTERS, filterOptions } from "./filters.js";

// The app always calls its own origin; nginx (or the Vite dev server) forwards /api to the backend.
const API = import.meta.env.VITE_API_BASE || "/api";

const csvText = ref("");
const fileName = ref("");
const busy = ref(false);
const elapsed = ref(0);
const error = ref("");
const result = ref(null); // { header, rows, csv, tokens }
const showSource = ref(true);
const filter = ref("");
const collapsed = ref(false); // the input section; collapsed when processing starts
const lastDuration = ref(0);
// Each filter holds a list of chosen values; an empty list means "all".
const selected = reactive(Object.fromEntries(FILTERS.map((f) => [f.key, []])));

function clearFilters() {
  for (const f of FILTERS) selected[f.key] = [];
  filter.value = "";
}

const anyFilter = computed(() => !!filter.value.trim() || FILTERS.some((f) => selected[f.key].length));

function toggleValue(key, value) {
  const list = selected[key];
  const i = list.indexOf(value);
  if (i >= 0) list.splice(i, 1);
  else list.push(value);
}

function filterLabel(key) {
  const list = selected[key];
  return list.length === 0 ? "All" : list.length === 1 ? list[0] : `${list.length} selected`;
}

// Options to show: everything still possible plus any chosen value the other filters have ruled out (count 0),
// so a selection never disappears silently.
function shownOptions(key) {
  const opts = options.value[key] || [];
  const missing = selected[key].filter((v) => !opts.some(([o]) => o === v)).map((v) => [v, 0]);
  return [...opts, ...missing];
}

// ---------------------------------------------------------------- input
function onFile(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    collapsed.value = false;
    csvText.value = String(reader.result || "");
    fileName.value = file.name;
    result.value = null;
    error.value = "";
  };
  reader.onerror = () => (error.value = `Could not read ${file.name}`);
  reader.readAsText(file);
  event.target.value = ""; // allow picking the same file again
}

function onPaste() {
  fileName.value = "";
  result.value = null;
  error.value = "";
}

function clearInput() {
  collapsed.value = false;
  csvText.value = "";
  fileName.value = "";
  result.value = null;
  error.value = "";
}

// One-line status for the input header, visible even when the section is collapsed.
const status = computed(() => {
  if (busy.value) return { text: `Processing… ${elapsed.value}s`, kind: "busy" };
  if (error.value) return { text: "Failed: see the message below", kind: "error" };
  if (result.value) return { text: `Done: ${result.value.rows.length} leads in ${lastDuration.value}s`, kind: "done" };
  if (preview.value?.rows) return { text: "Ready to process", kind: "ready" };
  return { text: "Choose a file or paste CSV", kind: "idle" };
});

const preview = computed(() => {
  if (!csvText.value.trim()) return null;
  const rows = parseCsv(csvText.value);
  const header = rows[0] || [];
  const known = ["lead_id", "email", "company", "message"].filter((c) => header.includes(c));
  return { rows: Math.max(rows.length - 1, 0), columns: header.length, looksRight: known.length > 0 };
});

// ---------------------------------------------------------------- processing
async function startProcessing() {
  collapsed.value = true;
  busy.value = true;
  error.value = "";
  result.value = null;
  elapsed.value = 0;
  const timer = setInterval(() => elapsed.value++, 1000);
  try {
    const res = await fetch(`${API}/classify`, {
      method: "POST",
      headers: { "Content-Type": "text/csv" },
      body: csvText.value,
    });
    const body = await res.text();
    if (!res.ok) {
      let detail = body;
      try {
        detail = JSON.parse(body).detail ?? body;
      } catch {
        /* not JSON */
      }
      throw new Error(`${res.status}: ${detail}`);
    }
    const rows = parseCsv(body);
    clearFilters();
    result.value = {
      header: rows[0] || [],
      rows: rows.slice(1),
      csv: body,
      tokens: Number(res.headers.get("X-Ledgerline-LLM-Tokens") || 0),
    };
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    clearInterval(timer);
    lastDuration.value = elapsed.value;
    busy.value = false;
  }
}

// ---------------------------------------------------------------- results
const separator = computed(() => (result.value ? result.value.header.indexOf("") : -1));
const col = (name) => (result.value ? result.value.header.indexOf(name) : -1);

const visibleColumns = computed(() => {
  if (!result.value) return [];
  const all = result.value.header.map((name, i) => ({ name, i }));
  return showSource.value || separator.value < 0 ? all : all.filter(({ i }) => i > separator.value);
});

const visibleRows = computed(() =>
  result.value ? applyFilters(result.value.rows, result.value.header, selected, filter.value) : [],
);

// Options (with counts) for each dropdown, from the rows that pass the other filters.
const options = computed(() => (result.value ? filterOptions(result.value.rows, result.value.header, selected) : {}));
const availableFilters = computed(() => FILTERS.filter((f) => options.value[f.key]));

// Close open filter menus on a click elsewhere or Escape (a <details> menu otherwise stays open).
function closeMenus(event) {
  for (const d of document.querySelectorAll(".multi details[open]")) {
    if (event.type === "keydown" ? event.key === "Escape" : !d.contains(event.target)) d.open = false;
  }
}
onMounted(() => {
  document.addEventListener("click", closeMenus);
  document.addEventListener("keydown", closeMenus);
});
onBeforeUnmount(() => {
  document.removeEventListener("click", closeMenus);
  document.removeEventListener("keydown", closeMenus);
});

function toggleCategory(cat) {
  toggleValue("category", cat);
}

const summary = computed(() => {
  if (!result.value) return [];
  const i = col("category");
  const counts = {};
  for (const r of result.value.rows) counts[r[i]] = (counts[r[i]] || 0) + 1;
  return Object.entries(counts).sort((a, b) => b[1] - a[1]);
});

const disagreements = computed(() => {
  const i = col("category_matches_initial");
  return i < 0 ? 0 : result.value.rows.filter((r) => r[i] === "false").length;
});

function categoryClass(value) {
  return "cat-" + (value || "").toLowerCase().replace(/[^a-z]+/g, "-");
}

function download() {
  const url = URL.createObjectURL(new Blob([result.value.csv], { type: "text/csv" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: "outcomes.csv" });
  a.click();
  URL.revokeObjectURL(url);
}
</script>

<template>
  <main>
    <header>
      <h1>Lead classifier</h1>
      <p class="muted">
        Upload or paste leads in the <code>leads.csv</code> format. Every row is described and categorized; nothing
        is sent, created or written to HubSpot.
      </p>
    </header>

    <section class="input" :class="{ collapsed }">
      <div class="input-head">
        <button
          type="button"
          class="toggle"
          :aria-expanded="!collapsed"
          aria-controls="input-body"
          @click="collapsed = !collapsed"
        >
          <span class="caret" aria-hidden="true">{{ collapsed ? "▸" : "▾" }}</span> Input
        </button>
        <span v-if="preview && collapsed" class="muted">
          {{ fileName || "pasted CSV" }} · {{ preview.rows }} rows, {{ preview.columns }} columns
        </span>
        <span :class="['status', status.kind]" role="status">{{ status.text }}</span>
      </div>

      <div v-show="!collapsed" id="input-body">
        <div class="pick">
          <label class="button secondary">
            Choose CSV file
            <input type="file" accept=".csv,text/csv" @change="onFile" hidden />
          </label>
          <span v-if="fileName" class="muted">{{ fileName }}</span>
          <button v-if="csvText" class="link" type="button" @click="clearInput">Clear</button>
        </div>
        <textarea
          v-model="csvText"
          placeholder="…or paste CSV here, header row first: lead_id,created_at,source_form,channel,first_name,…"
          spellcheck="false"
          @input="onPaste"
        ></textarea>

        <div v-if="preview" class="actions">
          <span :class="preview.looksRight ? 'muted' : 'warn'">
            {{ preview.rows }} rows, {{ preview.columns }} columns
            <template v-if="!preview.looksRight"> · this doesn't look like leads.csv</template>
          </span>
          <button class="button" type="button" :disabled="busy || !preview.rows" @click="startProcessing">
            {{ busy ? `Processing… ${elapsed}s` : "Start processing" }}
          </button>
        </div>
      </div>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </section>

    <section v-if="result" class="results">
      <div class="summary">
        <strong>{{ result.rows.length }} leads</strong>
        <button
          v-for="[cat, n] in summary"
          :key="cat"
          type="button"
          :class="['chip', categoryClass(cat), { active: selected.category.includes(cat) }]"
          :title="`Show only ${cat}`"
          @click="toggleCategory(cat)"
        >
          {{ cat }} {{ n }}
        </button>
        <span class="muted">· {{ disagreements }} disagree with their earlier status</span>
        <span v-if="result.tokens" class="muted">· {{ result.tokens.toLocaleString() }} LLM tokens</span>
      </div>
      <div class="filters">
        <div v-for="f in availableFilters" :key="f.key" class="multi">
          <span class="multi-label">{{ f.label }}</span>
          <details>
            <summary :class="{ on: selected[f.key].length }">{{ filterLabel(f.key) }}</summary>
            <div class="multi-menu">
              <label v-for="[value, n] in shownOptions(f.key)" :key="value" :class="{ zero: !n }">
                <input
                  type="checkbox"
                  :checked="selected[f.key].includes(value)"
                  @change="toggleValue(f.key, value)"
                />
                {{ value }} <span class="muted">({{ n }})</span>
              </label>
              <button v-if="selected[f.key].length" class="link" type="button" @click="selected[f.key] = []">
                All
              </button>
            </div>
          </details>
        </div>
        <button v-if="anyFilter" class="link" type="button" @click="clearFilters">Clear filters</button>
      </div>
      <div class="toolbar">
        <input v-model="filter" type="search" placeholder="Search all columns…" />
        <label><input v-model="showSource" type="checkbox" /> Show source columns</label>
        <button class="button secondary" type="button" @click="download">Download outcomes.csv</button>
      </div>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th v-for="c in visibleColumns" :key="c.i" :class="{ sep: c.i === separator }">{{ c.name }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(r, ri) in visibleRows" :key="ri">
              <td
                v-for="c in visibleColumns"
                :key="c.i"
                :class="{
                  sep: c.i === separator,
                  [categoryClass(r[c.i])]: c.name === 'category',
                  mismatch: c.name === 'category_matches_initial' && r[c.i] === 'false',
                  invite: c.name === 'call_invitation' && r[c.i] === 'true',
                  long: r[c.i] && r[c.i].length > 60,
                }"
                :title="r[c.i] && r[c.i].length > 60 ? r[c.i] : null"
              >
                {{ r[c.i] }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="muted rows-shown">{{ visibleRows.length }} of {{ result.rows.length }} rows shown</p>
    </section>
  </main>
</template>
