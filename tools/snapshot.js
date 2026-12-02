#!/usr/bin/env node
/* 把 /api/report 的 JSON 渲染成单文件静态快照（用于归档 / 无服务预览 / 自检）。
   与浏览器共用 static/js/app.js 的 render()，保证快照和线上页面长得一样。

   用法：
     node tools/snapshot.js tmp/report.json out.html
     curl -s 'localhost:8000/api/report?address=0x...' -b cookie.txt | node tools/snapshot.js - out.html
*/
"use strict";

const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");

/* ---- 最小 DOM 桩：只满足 app.js render() 会用到的接口 ---- */
function makeEl() {
  return {
    innerHTML: "", hidden: false, value: "", textContent: "",
    className: "", disabled: false,
    addEventListener() {}, setAttribute() {}, getAttribute() { return "0"; },
    querySelectorAll() { return []; }
  };
}

const els = { meta: makeEl(), report: makeEl(), empty: makeEl(), status: makeEl(), rf: makeEl() };
global.document = {
  getElementById(id) { return els[id] || (els[id] = makeEl()); },
  addEventListener() {}
};
global.window = global;
global.location = { search: "", hash: "", pathname: "/" };
global.history = { replaceState() {} };
global.window.HL_CONFIG = { since: "2026-09-18", tz: 8, cacheTtl: 60 };

require(path.join(ROOT, "static/js/charts.js"));
require(path.join(ROOT, "static/js/app.js"));

function fail(msg) {
  console.error("SNAPSHOT FAILED: " + msg);
  process.exit(1);
}

function main() {
  const [src, out] = process.argv.slice(2);
  if (!src || !out) fail("用法：node tools/snapshot.js <report.json|-> <out.html>");

  const raw = src === "-" ? fs.readFileSync(0, "utf8") : fs.readFileSync(src, "utf8");
  let data;
  try { data = JSON.parse(raw); } catch (e) { fail("JSON 解析失败：" + e.message); }
  if (!data.ok) fail("接口返回失败：" + (data.error || "未知错误"));
  if (!data.cum || !data.stats) fail("缺少 cum/stats 字段，不是 /api/report 的返回体");

  window.HLApp.render(data);
  const reportHtml = els.report.innerHTML;
  const metaHtml = els.meta.innerHTML;
  if (!reportHtml) fail("render() 没有产出内容");
  if (/NaN|undefined|\[object Object\]/.test(reportHtml)) {
    const hit = reportHtml.match(/.{60}(NaN|undefined|\[object Object\]).{60}/);
    fail("渲染结果含非法值：" + (hit ? hit[0] : ""));
  }
  if (!/<svg/.test(reportHtml)) fail("渲染结果里没有图表 SVG");

  const css = fs.readFileSync(path.join(ROOT, "static/css/app.css"), "utf8");
  const title = "Hyperliquid 交易分析看板";
  const html = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${title}（静态快照）</title>
<style>${css}</style></head>
<body><div class="wrap">
  <header class="top">
    <div class="brand"><h1>Hyperliquid 交易分析<span>看板</span></h1>
      <div class="sub" id="meta">${metaHtml}</div></div>
    <div class="ctrl"><span class="tag">静态快照 · ${data.generated_at || ""}</span></div>
  </header>
  <main>${reportHtml}</main>
  <footer class="page-foot">本页由 tools/snapshot.js 用与线上同样的渲染代码生成的静态快照，数据为生成时刻的结果。
  动态数据请运行 app.py。</footer>
</div></body></html>`;

  fs.writeFileSync(out, html, "utf8");
  console.log("SNAPSHOT OK → " + out + "  (" + Math.round(html.length / 1024) + " KB, " +
    (reportHtml.match(/<svg/g) || []).length + " 个图表, " +
    (reportHtml.match(/<table/g) || []).length + " 个表格)");
}

main();
