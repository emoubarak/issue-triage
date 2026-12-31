"use strict";
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const { JSDOM, VirtualConsole } = require("jsdom");

const HTML = fs.readFileSync(path.join(__dirname, "..", "web", "index.html"), "utf8");
const open = [];

function demoData() {
  const now = "2026-12-28T16:30";
  return {
    demo: true,
    repos: {
      "demo/web-shop": {
        on: true, mode: "pr-only", base_branch: "develop", ready_only: true, test: true, private: true, candidates: 2,
        tools: { graphify: true, ui_check: true, browser_profile: "demo", staging_url: "" },
      },
      "demo/cli-tools": {
        on: true, mode: "auto-merge", base_branch: "", ready_only: false, test: true, private: false, candidates: 3,
        tools: { graphify: true, ui_check: false, browser_profile: "", staging_url: "" },
      },
      "demo/legacy-site": {
        on: false, mode: "off", base_branch: "", ready_only: false, test: false, private: true, candidates: 0,
        tools: { graphify: false, ui_check: false, browser_profile: "", staging_url: "" },
      },
    },
    prs: [{
      repo: "demo/cli-tools", n: 42, title: "Stream child stdout so SIGTERM keeps logs", url: "https://github.com/demo/cli-tools/pull/42",
      ci: "ok", model: "opencode-go/deepseek-v4.1-flash",
      review: { verdict: "merge", reviewer: "opencode-go/deepseek-v4.1-flash", summary: "Fixes output loss.", action: "squash merged" },
    }],
    loop: {
      last_run: { started: now, running: true, ended: null },
      candidates: 6,
      candidate_list: ["demo/cli-tools#45", "demo/web-shop#110"],
      blocked: [{
        key: "demo/mobile-app#29", status: "rejected", reason: "proof: new test passes on base commit without the fix",
        url: "https://github.com/demo/mobile-app/issues/29", auto_retries: 0, retry_max: 3, next_retry: now, escalated: false,
      }],
      skipped_blocked: 1,
      week: { rejected: 1, merged: 4 },
      merged_total: 18,
      recent_merged: [{
        key: "demo/cli-tools#40", repo: "demo/cli-tools", n: 40, pr_n: 41,
        url: "https://github.com/demo/cli-tools/pull/41", issue_url: "https://github.com/demo/cli-tools/issues/40",
        model: "local:local-model", when: now,
      }],
      repos: 2,
      fix_chain: "local:local-model, opencode-go/deepseek-v4.1-flash, opencode-go/muse-ember-1.1#high, openrouter/deepseek-flash-latest, agy:gemini-4-carbon-medium",
      review_first_chain: "opencode-go/deepseek-v4.1-flash",
      review_second_chain: "opencode-go/glm-5.4, agy:gemini-4-carbon-medium",
      frontier_daily_limit: 0,
      frontier_used_today: 4,
      external_pr_review: "private",
      external_prs: [{
        repo: "demo/cli-tools", number: 44, author: "contributor", title: "Add --json flag to status subcommand",
        url: "https://github.com/demo/cli-tools/pull/44", verdict: "safe", summary: "Clean stdlib-only addition.", findings: [],
      }],
    },
  };
}

function page({ data = demoData(), hash = "", failFirst = false } = {}) {
  const errors = [], calls = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", e => errors.push(e.message));
  vc.on("error", e => errors.push(String(e)));
  let failed = false;
  const dom = new JSDOM(HTML, {
    url: "http://127.0.0.1:8560/" + hash,
    runScripts: "dangerously",
    pretendToBeVisual: true,
    virtualConsole: vc,
    beforeParse(w) {
      w.fetch = async (u, o = {}) => {
        const url = new URL(u, "http://127.0.0.1:8560/");
        const method = (o.method || "GET").toUpperCase();
        const body = o.body ? JSON.parse(o.body) : null;
        calls.push({ method, path: url.pathname + url.search, body });
        const res = (status, payload) => ({ ok: status < 400, status, json: async () => payload });
        if (url.pathname === "/api/status") {
          if (failFirst && !failed) { failed = true; return res(500, { error: "status failed" }); }
          return res(200, JSON.parse(JSON.stringify(data)));
        }
        if (method === "POST") return res(200, { ok: true });
        return res(404, { error: "not found" });
      };
    },
  });
  open.push(dom.window);
  return { dom, w: dom.window, d: dom.window.document, errors, calls };
}
const tick = () => new Promise(r => setTimeout(r, 25));
const key = (el, k) => {
  const ev = new el.ownerDocument.defaultView.KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true });
  el.dispatchEvent(ev);
  return ev;
};
const click = el => el.dispatchEvent(new el.ownerDocument.defaultView.MouseEvent("click", { bubbles: true, cancelable: true }));

test.after(() => { for (const w of open) { try { w.close(); } catch {} } });

test("Activity renders neutral summary, blocked retry, PRs, external reviews and merged rows", async () => {
  const p = page();
  await tick();
  const v = p.d.querySelector("#view").textContent;
  assert.deepStrictEqual(p.errors, []);
  assert.match(p.d.querySelector("#stats").textContent, /Active repos/);
  assert.match(p.d.querySelector("#stats").textContent, /Merged 7d/);
  assert.match(v, /Blocked/);
  assert.match(v, /Auto-retry 1\/3, queued/);
  assert.match(v, /Open pull requests/);
  assert.match(v, /Stream child stdout so SIGTERM keeps logs/);
  assert.match(v, /External PR reviews/);
  assert.match(v, /Recently merged/);
  assert.match(v, /4 in 7 days, 18 total/);
  assert.match(v, /Review external PRs/);
  assert.match(p.d.querySelector("#statePill").textContent, /Running/);
  assert.strictEqual(p.d.querySelectorAll("select").length, 0);
  assert.ok(!p.d.body.textContent.includes("—"), "no em dash in UI copy");
  assert.ok(p.d.querySelector("#extBtn"));
  click(p.d.querySelector("#extBtn"));
  await tick();
  assert.ok(p.calls.some(c => c.method === "POST" && c.path === "/api/external-review"));
  // Retry in demo mode removes the blocked row locally
  click(p.d.querySelector("[data-retry]"));
  await tick();
  assert.ok(p.calls.some(c => c.method === "POST" && c.path === "/api/retry" && c.body.key === "demo/mobile-app#29"));
  assert.doesNotMatch(p.d.querySelector("#view").textContent, /demo\/mobile-app#29/);
});

test("Projects: custom picker opens with keyboard, arrows/Enter select, Escape closes; search keeps focus", async () => {
  const p = page({ hash: "#projects" });
  await tick();
  assert.strictEqual(p.d.querySelectorAll("select").length, 0);
  const pick = p.d.querySelector(".pick[data-pick='mode:demo/web-shop']");
  assert.ok(pick, "mode picker rendered");
  assert.strictEqual(pick.querySelector(".pv").textContent, "PR only");
  pick.focus();
  const ev = key(pick, "Enter");
  assert.strictEqual(ev.defaultPrevented, true);
  const menu = p.d.querySelector("#pickMenu");
  assert.ok(menu);
  assert.strictEqual(menu.getAttribute("role"), "listbox");
  const opts = [...menu.querySelectorAll(".popt")];
  assert.deepStrictEqual(opts.map(o => o.textContent.trim()), ["Auto-merge", "PR only", "Off"]);
  assert.strictEqual(opts[1].getAttribute("aria-selected"), "true");
  assert.strictEqual(menu.getAttribute("aria-activedescendant"), "pickOpt-1");
  key(menu, "ArrowDown");
  assert.strictEqual(menu.getAttribute("aria-activedescendant"), "pickOpt-2");
  key(menu, "Enter");
  assert.strictEqual(p.d.querySelector("#pickMenu"), null);
  await tick();
  assert.strictEqual(p.d.querySelector(".pick[data-pick='mode:demo/web-shop'] .pv").textContent, "Off");
  const saved = p.calls.find(c => c.path === "/api/repo");
  assert.deepStrictEqual(saved.body, { repo: "demo/web-shop", mode: "off" });

  const pick2 = p.d.querySelector(".pick[data-pick='mode:demo/web-shop']");
  pick2.focus();
  key(pick2, "ArrowDown");
  assert.ok(p.d.querySelector("#pickMenu"));
  const esc = key(p.d.querySelector("#pickMenu"), "Escape");
  assert.strictEqual(esc.defaultPrevented, true);
  assert.strictEqual(p.d.querySelector("#pickMenu"), null);
  assert.strictEqual(p.d.activeElement, pick2);

  const q = p.d.querySelector("#rq");
  q.focus();
  q.value = "web";
  q.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  assert.strictEqual(p.d.activeElement, q, "search input keeps focus while filtering");
  assert.strictEqual(p.d.querySelectorAll(".repo").length, 1);
  assert.match(p.d.querySelector(".repo").textContent, /demo\/web-shop/);
  q.value = "zzz";
  q.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  assert.match(p.d.querySelector("#repoList").textContent, /No repositories match these filters/);
  click(p.d.querySelector("[data-clear-repo]"));
  await tick();
  assert.strictEqual(p.d.querySelector("#rq").value, "");
  assert.strictEqual(p.d.querySelectorAll(".repo").length, 3);
});

test("Models: grouped picker, dirty state, add/remove with Undo, save payload", async () => {
  const p = page({ hash: "#models" });
  await tick();
  const save = p.d.querySelector("#saveChains");
  assert.ok(save.disabled, "save is disabled when clean");
  assert.match(p.d.querySelector("#saveState").textContent, /No unsaved changes/);
  const pick = p.d.querySelector(".pick[data-pick='model:fix_chain:0']");
  pick.focus();
  key(pick, "ArrowDown");
  const menu = p.d.querySelector("#pickMenu");
  assert.ok(menu);
  assert.deepStrictEqual([...menu.querySelectorAll(".pgrp")].map(g => g.textContent), ["Local GPU", "OpenCode Go", "OpenRouter", "Claude", "ChatGPT (Codex)", "Grok", "Antigravity"]);
  key(menu, "End");
  assert.strictEqual(menu.getAttribute("aria-activedescendant"), "pickOpt-18");
  key(menu, "Enter");
  await tick();
  assert.strictEqual(p.d.querySelector(".pick[data-pick='model:fix_chain:0'] .pv").textContent, "Gemini 4 Neon");
  assert.strictEqual(p.d.querySelector("#saveChains").disabled, false);
  assert.match(p.d.querySelector("#saveState").textContent, /Unsaved changes/);

  const level = p.d.querySelector(".pick[data-pick='level:fix_chain:0']");
  assert.strictEqual(level.querySelector(".pv").textContent, "High");
  level.focus();
  key(level, "ArrowDown");
  key(p.d.querySelector("#pickMenu"), "Home");
  key(p.d.querySelector("#pickMenu"), "Enter");
  await tick();
  assert.strictEqual(p.d.querySelector(".pick[data-pick='level:fix_chain:0'] .pv").textContent, "Low");

  const stepsBefore = p.d.querySelectorAll("[data-cdel='fix_chain']").length;
  click(p.d.querySelector("[data-cadd='fix_chain']"));
  assert.strictEqual(p.d.querySelectorAll("[data-cdel='fix_chain']").length, stepsBefore + 1);
  click(p.d.querySelectorAll("[data-cdel='fix_chain']")[stepsBefore]);
  const undo = p.d.querySelector(".toast-btn");
  assert.ok(undo && /Undo/.test(undo.textContent));
  click(undo);
  assert.strictEqual(p.d.querySelectorAll("[data-cdel='fix_chain']").length, stepsBefore + 1);

  click(p.d.querySelector("#saveChains"));
  await tick();
  const call = p.calls.find(c => c.path === "/api/chains");
  assert.ok(call.body.fix_chain.startsWith("agy:gemini-4-neon-low, "));
  assert.strictEqual(call.body.review_first_chain, "opencode-go/deepseek-v4.1-flash");
  assert.strictEqual(call.body.frontier_daily_limit, 0);
  assert.strictEqual(p.d.querySelector("#saveChains").disabled, true);
  assert.match(p.d.querySelector("#saveState").textContent, /No unsaved changes/);
});

test("Tabs: arrows move selection and update aria/hash", async () => {
  const p = page();
  await tick();
  const a = p.d.querySelector("#tab-activity");
  a.focus();
  key(a, "ArrowRight");
  await tick();
  assert.strictEqual(p.d.querySelector("#tab-projects").getAttribute("aria-selected"), "true");
  assert.strictEqual(p.d.activeElement, p.d.querySelector("#tab-projects"));
  assert.strictEqual(p.w.location.hash, "#projects");
  key(p.d.querySelector("#tab-projects"), "End");
  await tick();
  assert.strictEqual(p.d.querySelector("#tab-models").getAttribute("aria-selected"), "true");
  key(p.d.querySelector("#tab-models"), "Home");
  await tick();
  assert.strictEqual(p.d.querySelector("#tab-activity").getAttribute("aria-selected"), "true");
  assert.strictEqual(p.d.querySelector("#view").getAttribute("aria-labelledby"), "tab-activity");
});

test("Load error shows a repairable Retry state and recovers", async () => {
  const p = page({ failFirst: true });
  await tick();
  assert.match(p.d.querySelector("#view").textContent, /Could not load status/);
  assert.match(p.d.querySelector("#view").textContent, /status failed/);
  const retry = p.d.querySelector("#retryLoad");
  assert.ok(retry);
  click(retry);
  await tick();
  assert.match(p.d.querySelector("#view").textContent, /Activity/);
  assert.ok(p.calls.filter(c => c.path.startsWith("/api/status")).length >= 2,
    JSON.stringify({ calls: p.calls, errors: p.errors }));
});

test("Empty dataset shows the Day-1 state with CLI hint and a refresh action", async () => {
  const empty = {
    demo: true, prs: [],
    repos: { "demo/only": { on: true, mode: "off", base_branch: "", ready_only: false, test: false, private: true, candidates: 0, tools: {} } },
    loop: { last_run: null, candidates: 0, candidate_list: [], blocked: [], skipped_blocked: 0, week: { merged: 0 }, merged_total: 0,
      recent_merged: [], fix_chain: "", review_first_chain: "", review_second_chain: "", frontier_daily_limit: 0, frontier_used_today: 0,
      external_pr_review: "off", external_prs: [] },
  };
  const p = page({ data: empty });
  await tick();
  const v = p.d.querySelector("#view").textContent;
  assert.match(v, /No loop activity yet/);
  assert.match(v, /issue-triage loop/);
  assert.ok(p.d.querySelector("#emptyRefresh"));
  assert.match(p.d.querySelector("#stats").textContent, /Cloud runs today/);
});

test("Hub theme message from the parent frame applies light/dark, then restores system", async () => {
  const p = page();
  await tick();
  p.w.dispatchEvent(new p.w.MessageEvent("message", { data: { hub: "theme", theme: "dark" }, source: p.w }));
  assert.strictEqual(p.d.documentElement.dataset.theme, "dark");
  p.w.dispatchEvent(new p.w.MessageEvent("message", { data: { hub: "theme", theme: "light" }, source: p.w }));
  assert.strictEqual(p.d.documentElement.dataset.theme, "light");
  p.w.dispatchEvent(new p.w.MessageEvent("message", { data: { hub: "theme", theme: null }, source: p.w }));
  assert.strictEqual(p.d.documentElement.dataset.theme, undefined);
});
