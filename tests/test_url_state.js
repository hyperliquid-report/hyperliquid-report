#!/usr/bin/env node
/* URL 状态与地址簿自检（无浏览器依赖）。
   验证三件事：
   1) 带 address 参数打开 → 查询后 URL 仍带地址，不会丢
   2) 点「返回首页」/ 标题 → 清空报告与地址，URL 回到 "/"
   3) 没有任何参数但配了地址簿 → 自动加载全部账户

   用法：node tests/test_url_state.js
*/
"use strict";

const fs = require("fs");
const path = require("path");
const ROOT = path.resolve(__dirname, "..");
const REPORT = JSON.parse(fs.readFileSync(process.argv[2] || path.join(ROOT, "tests/fixtures/report.json"), "utf8"));

function el(init) {
  return Object.assign({
    innerHTML: "", hidden: false, value: "", textContent: "", className: "",
    disabled: false, _listeners: {},
    addEventListener(t, f) { (this._listeners[t] = this._listeners[t] || []).push(f); },
    querySelectorAll() { return []; },
    getAttribute() { return "0"; },
    setAttribute() {}, classList: { toggle() {} }
  }, init || {});
}

async function scenario(name, opts) {
  // 每个场景重建一份干净的全局环境，并重新加载脚本
  const els = {
    meta: el(), report: el(), empty: el(), status: el(), addr: el(), since: el({ value: "2023-01-01" }),
    homeBtn: el(), brandHome: el(), query: el(),
    mailBtn: el(), mailPanel: el({ open: false, dataset: {} }), mailEnabled: el(), mailMode: el({ value: "daily" }),
    mailTime: el({ value: "08:30" }), mailHours: el({ value: "6" }), mailTo: el(), mailSince: el(),
    mailAddr: el(), mailSave: el(), mailTest: el(), mailNow: el(), mailStatus: el(),
    book: el()
  };
  const docListeners = {};
  global.document = {
    getElementById(id) { return els[id] || (els[id] = el()); },
    querySelectorAll() { return []; },
    addEventListener(t, f) { (docListeners[t] = docListeners[t] || []).push(f); }
  };
  const seen = { url: null, calls: [] };
  global.window = global;
  global.location = { search: opts.search || "", hash: opts.hash || "", pathname: "/" };
  global.history = { replaceState(_s, _t, url) { seen.url = url; } };
  global.URLSearchParams = URLSearchParams;
  global.fetch = (url) => {
    seen.calls.push(url);
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(REPORT) });
  };
  global.HL_CONFIG = { since: "2023-01-01", tz: 8, cacheTtl: 60, autoload: opts.autoload !== false,
                       accounts: opts.accounts || [] };

  delete require.cache[require.resolve(path.join(ROOT, "static/js/charts.js"))];
  delete require.cache[require.resolve(path.join(ROOT, "static/js/app.js"))];
  require(path.join(ROOT, "static/js/charts.js"));
  require(path.join(ROOT, "static/js/app.js"));

  (docListeners.DOMContentLoaded || []).forEach((f) => f());
  await new Promise((r) => setTimeout(r, 60));

  return { els, seen, state: global.HLApp.state };
}

function check(label, cond, detail) {
  if (cond) { console.log("  ✓ " + label); return 0; }
  console.log("  ✗ " + label + (detail ? "  " + detail : ""));
  return 1;
}

(async function main() {
  let bad = 0;
  const A = "0x" + "a".repeat(40);
  const B = "0x" + "b".repeat(40);

  console.log("[1] 带 address 参数打开");
  let r = await scenario("url", { search: "?address=" + A + "&since=2024-01-01" });
  bad += check("发起了真实查询", r.seen.calls[0] && r.seen.calls[0].indexOf("/api/report") === 0, String(r.seen.calls[0]));
  bad += check("URL 仍含地址", !!r.seen.url && r.seen.url.indexOf("address=" + A) >= 0, String(r.seen.url));
  bad += check("URL 保留 since", !!r.seen.url && r.seen.url.indexOf("since=2024-01-01") >= 0, String(r.seen.url));
  bad += check("渲染出内容", r.els.report.innerHTML.length > 1000);
  bad += check("记录查询参数", !!r.state.args && r.state.args.addresses[0] === A);
  bad += check("报告可见、空态隐藏", r.els.report.hidden === false && r.els.empty.hidden === true);

  console.log("[2] 返回首页按钮");
  r.els.homeBtn._listeners.click.forEach((f) => f({ preventDefault() {} }));
  bad += check("报告被清空并隐藏", r.els.report.innerHTML === "" && r.els.report.hidden === true);
  bad += check("回到空态提示", r.els.empty.hidden === false);
  bad += check("地址输入框被清空", r.els.addr.value === "");
  bad += check("URL 回到首页", r.seen.url === "/", String(r.seen.url));
  bad += check("标题链接也绑定回首页",
    (r.els.brandHome._listeners.click || []).length === 1);

  console.log("[3] 无参数 + 地址簿 → 自动加载");
  r = await scenario("book", {
    search: "",
    accounts: [{ label: "主力", address: A }, { label: "波段", address: B }]
  });
  const q = r.seen.calls[0] || "";
  bad += check("自动发起查询", q.indexOf("/api/report") === 0, q);
  bad += check("带上全部两个账户", q.indexOf(A) >= 0 && q.indexOf(B) >= 0, q);
  bad += check("别名一起带上", q.indexOf("%E4%B8%BB%E5%8A%9B") >= 0, q);

  console.log("[4] 无参数 + 关闭自动加载");
  r = await scenario("noauto", { search: "", autoload: false, accounts: [{ label: "主力", address: A }] });
  bad += check("不自动请求", r.seen.calls.length === 0, String(r.seen.calls));

  console.log(bad === 0 ? "\n全部通过" : "\n失败 " + bad + " 项");
  process.exit(bad === 0 ? 0 : 1);
})();