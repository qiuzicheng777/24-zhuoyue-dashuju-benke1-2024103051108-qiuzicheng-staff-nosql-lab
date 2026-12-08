"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const nodes = new Map();
const pending = new Map();
let timers = [];
const classes = () => ({ add() {}, remove() {} });
const document = {
  getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, { value: "", classList: classes(), textContent: "", innerHTML: "" });
    return nodes.get(id);
  },
  querySelectorAll() { return []; },
};
const context = { document, console, URLSearchParams,
  fetch(url) {
    if (url === "/api/outbox/status") return Promise.resolve({ ok: true, json: async () => ({ pending: 0, failed: 1, done: 9 }) });
    return new Promise(resolve => pending.set(url, data => resolve({ ok: true, json: async () => data })));
  },
  setTimeout(fn) { timers.push(fn); return timers.length; },
  clearTimeout() {},
};
let source = fs.readFileSync("src/static/js/app.js", "utf8");
source = source.replace('document.addEventListener("DOMContentLoaded", init);',
  'globalThis.ui = { state, populateEditForm, collectProfileFromForm, readProfileControls, startAsyncProjectionWatch };');
vm.runInNewContext(source, context);
const { ui } = context;
const el = id => document.getElementById(id);

(async () => {
  ui.state.modalMode = "edit";
  ui.state.editingEmpNo = "E000001";
  const slow = ui.populateEditForm("E000001");
  ui.state.editingEmpNo = "E000002";
  const fast = ui.populateEditForm("E000002");
  assert.equal(el("btnSubmitEmployee").disabled, true);
  pending.get("/api/employees/E000002")({ version: 2, name: "乙", dept_id: "D001",
    profile: { skills: ["Python"], metadata: { source: "fixture" } } });
  await fast;
  pending.get("/api/employees/E000001")({ version: 1, name: "甲" });
  await slow;
  assert.equal(el("fName").value, "乙");
  assert.equal(ui.state.editingVersion, 2);
  assert.equal(el("btnSubmitEmployee").disabled, false);
  assert.equal(ui.collectProfileFromForm(), undefined);
  el("fCertificates").value = "样本证书";
  assert.equal(JSON.stringify(ui.collectProfileFromForm()),
    '{"skills":["Python"],"metadata":{"source":"fixture"},"certificates":["样本证书"]}');

  ui.startAsyncProjectionWatch("已提交");
  // The failed status must remain clearly visible even when pending=0.
  void timers[0]();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(el("asyncBannerText").textContent, /不能确认本次投影完成/);
  console.log("PASS stale edit response, unchanged profile, preservation of profile metadata, failed projection indicator");
})().catch(err => { console.error(err); process.exitCode = 1; });
