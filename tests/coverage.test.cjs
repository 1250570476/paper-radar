const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const app = fs.readFileSync(path.join(__dirname, "../app.js"), "utf8");
const start = app.indexOf("function incompleteCoverage(");
const end = app.indexOf("function renderPapers(", start);
const context = vm.createContext({ state: { journalStatus: {}, journalErrors: {} } });
vm.runInContext(app.slice(start, end), context);
const journals = [{ id: "a" }, { id: "b" }];

test("healthy selected journals do not display a warning", () => {
  context.state.journalStatus = { a: { status: "ok" }, b: { status: "ok" } };
  assert.equal(context.incompleteCoverage(journals), "");
});

test("partial and stale refreshes are flagged only for selected journals", () => {
  context.state.journalStatus = { a: { status: "degraded" }, b: { status: "ok" }, c: { status: "stale" } };
  assert.match(context.incompleteCoverage(journals), /1 of 2 selected journals/);
  assert.equal(context.incompleteCoverage([{ id: "b" }]), "");
});

test("legacy snapshots still warn on known failed journals", () => {
  context.state.journalStatus = {};
  context.state.journalErrors = { a: "503", b: "503" };
  assert.match(context.incompleteCoverage(journals), /2 of 2 selected journals/);
});
