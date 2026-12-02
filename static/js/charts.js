/* 图表渲染：纯字符串拼 SVG，无第三方依赖。
   逻辑与 Python 版一致（累计曲线 / 每日柱 / 币种条形 / 星期×小时热力）。
   可在 Node 里直接 require 做快照测试：window 不存在时挂到 globalThis。 */
(function (global) {
  "use strict";

  var FONT = "'Noto Sans CJK SC','PingFang SC','Microsoft YaHei','Hiragino Sans GB',system-ui,-apple-system,'Segoe UI',sans-serif";
  var UP = "#2fd3a8", DOWN = "#ff5d6c", ACC = "#4cc2ff", GRID = "#222e3a", MUTED = "#7d8b99";
  var uid = 0;

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function num(v) {
    var n = typeof v === "number" ? v : parseFloat(v);
    return isFinite(n) ? n : 0;
  }

  function fmt(v, nd) {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    nd = nd == null ? 2 : nd;
    var sign = v < 0 ? "-" : "";
    var s = Math.abs(v).toFixed(nd);
    var parts = s.split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return sign + parts.join(".");
  }

  function fmtUsd(v, nd) {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    return (v < 0 ? "-$" : "$") + fmt(Math.abs(v), nd);
  }

  function fmtK(v) {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    var a = Math.abs(v), sign = v < 0 ? "-" : "";
    if (a >= 1e9) return sign + "$" + (a / 1e9).toFixed(2) + "B";
    if (a >= 1e6) return sign + "$" + (a / 1e6).toFixed(2) + "M";
    if (a >= 1e3) return sign + "$" + (a / 1e3).toFixed(1) + "K";
    return sign + "$" + Math.round(a);
  }

  /* ---------------- 累计净盈亏曲线 ---------------- */
  function equity(cum, w, h) {
    w = w || 1060; h = h || 300;
    if (!cum || cum.length < 2) return '<p class="muted">数据不足以绘制曲线</p>';
    var pl = 74, pr = 26, pt = 26, pb = 34;
    var iw = w - pl - pr, ih = h - pt - pb;
    var vals = cum.map(function (r) { return num(r[1]); });
    var vmin = Math.min.apply(null, vals.concat([0]));
    var vmax = Math.max.apply(null, vals.concat([0]));
    if (vmax - vmin < 1e-9) vmax = vmin + 1;
    var n = cum.length;

    function X(i) { return pl + iw * i / (n - 1); }
    function Y(v) { return pt + ih * (1 - (v - vmin) / (vmax - vmin)); }

    var gid = "eq" + (++uid);
    var parts = ['<svg viewBox="0 0 ' + w + " " + h + '" width="100%" role="img" preserveAspectRatio="xMidYMid meet">'];
    parts.push('<defs><linearGradient id="' + gid + '" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0" stop-color="' + UP + '" stop-opacity="0.32"/>' +
      '<stop offset="1" stop-color="' + UP + '" stop-opacity="0.02"/></linearGradient></defs>');

    for (var k = 0; k < 5; k++) {
      var v = vmin + (vmax - vmin) * k / 4;
      var y = Y(v);
      parts.push('<line x1="' + pl + '" y1="' + y.toFixed(1) + '" x2="' + (pl + iw) + '" y2="' + y.toFixed(1) +
        '" stroke="' + GRID + '" stroke-width="1"/>');
      parts.push('<text x="' + (pl - 8) + '" y="' + (y + 4).toFixed(1) + '" fill="' + MUTED +
        '" font-size="11" font-family="' + FONT + '" text-anchor="end">' + esc(fmtK(v)) + "</text>");
    }
    if (vmin < 0 && vmax > 0) {
      parts.push('<line x1="' + pl + '" y1="' + Y(0).toFixed(1) + '" x2="' + (pl + iw) + '" y2="' + Y(0).toFixed(1) +
        '" stroke="#41505f" stroke-width="1" stroke-dasharray="4 4"/>');
    }

    var pts = cum.map(function (r, i) { return X(i).toFixed(1) + "," + Y(num(r[1])).toFixed(1); }).join(" ");
    parts.push('<polygon fill="url(#' + gid + ')" points="' +
      X(0).toFixed(1) + "," + Y(vmin).toFixed(1) + " " + pts + " " +
      X(n - 1).toFixed(1) + "," + Y(vmin).toFixed(1) + '"/>');
    var last = num(cum[n - 1][1]);
    var color = last >= 0 ? UP : DOWN;
    parts.push('<polyline fill="none" stroke="' + color + '" stroke-width="2.2" stroke-linejoin="round" points="' + pts + '"/>');

    parts.push('<circle cx="' + X(n - 1).toFixed(1) + '" cy="' + Y(last).toFixed(1) + '" r="3.5" fill="' + color + '"/>');
    parts.push('<text x="' + (X(n - 1) - 4).toFixed(1) + '" y="' + (Y(last) - 10).toFixed(1) +
      '" fill="' + color + '" font-size="12" font-family="' + FONT + '" text-anchor="end">' +
      esc(fmtUsd(last)) + "</text>");

    [0, Math.floor(n / 2), n - 1].forEach(function (idx) {
      var anchor = idx === 0 ? "start" : (idx === n - 1 ? "end" : "middle");
      parts.push('<text x="' + X(idx).toFixed(1) + '" y="' + (h - 12) + '" fill="' + MUTED +
        '" font-size="11" font-family="' + FONT + '" text-anchor="' + anchor + '">' +
        esc(cum[idx][0]) + "</text>");
    });
    parts.push("</svg>");
    return parts.join("");
  }

  /* ---------------- 每日净盈亏（首末成交日之间补零，不截断） ---------------- */
  function isoAddDays(iso, days) {
    var p = iso.split("-");
    var d = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  }

  function fillGaps(daily) {
    if (!daily || daily.length < 2) return daily || [];
    var d0 = daily[0][0], d1 = daily[daily.length - 1][0];
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d0) || !/^\d{4}-\d{2}-\d{2}$/.test(d1)) return daily;
    var span = Math.round((Date.parse(d1) - Date.parse(d0)) / 86400000) + 1;
    if (!isFinite(span) || span <= daily.length) return daily;
    var have = {};
    daily.forEach(function (r) { have[r[0]] = [num(r[1]), num(r[2])]; });
    var out = [], cur = d0, guard = 0;
    while (cur <= d1 && guard++ < 4000) {
      var hit = have[cur];
      out.push([cur, hit ? hit[0] : 0, hit ? hit[1] : 0]);
      cur = isoAddDays(cur, 1);
    }
    return out;
  }

  function dailyChart(rawDaily, w, h) {
    w = w || 1060; h = h || 230;
    if (!rawDaily || !rawDaily.length) return { svg: '<p class="muted">无数据</p>', note: "" };
    var active = rawDaily.filter(function (r) { return num(r[2]) > 0 || Math.abs(num(r[1])) > 1e-9; }).length;
    var rows = fillGaps(rawDaily);
    var span = rows.length;
    if (!rows.length) return { svg: '<p class="muted">无数据</p>', note: "" };

    var pl = 74, pr = 26, pt = 20, pb = 30;
    var iw = w - pl - pr, ih = h - pt - pb;
    var vals = rows.map(function (r) { return num(r[1]); });
    var vmax = Math.max.apply(null, vals.concat([0]));
    var vmin = Math.min.apply(null, vals.concat([0]));
    if (vmax - vmin < 1e-9) vmax = vmin + 1;
    var bw = iw / rows.length;
    var bar = Math.max(0.8, bw * 0.66);
    var rx = bar >= 2.5 ? 1 : 0;

    function Y(v) { return pt + ih * (1 - (v - vmin) / (vmax - vmin)); }

    var parts = ['<svg viewBox="0 0 ' + w + " " + h + '" width="100%" role="img" preserveAspectRatio="xMidYMid meet">'];
    for (var k = 0; k < 3; k++) {
      var v = vmin + (vmax - vmin) * k / 2;
      var y = Y(v);
      parts.push('<line x1="' + pl + '" y1="' + y.toFixed(1) + '" x2="' + (pl + iw) + '" y2="' + y.toFixed(1) +
        '" stroke="' + GRID + '"/>');
      parts.push('<text x="' + (pl - 8) + '" y="' + (y + 3).toFixed(1) + '" fill="' + MUTED +
        '" font-size="10" font-family="' + FONT + '" text-anchor="end">' + esc(fmtK(v)) + "</text>");
    }
    var y0 = Y(0);
    rows.forEach(function (r, i) {
      var val = num(r[1]);
      if (Math.abs(val) < 1e-9) return;
      var x = pl + bw * i + (bw - bar) / 2;
      var top = Y(Math.max(val, 0)), bot = Y(Math.min(val, 0));
      if (bot - top < 1) { if (val > 0) { top = bot - 1; } else { bot = top + 1; } }
      parts.push('<rect x="' + x.toFixed(2) + '" y="' + top.toFixed(2) + '" width="' + bar.toFixed(2) +
        '" height="' + (bot - top).toFixed(2) + '" fill="' + (val >= 0 ? UP : DOWN) +
        '" opacity="0.85" rx="' + rx + '"><title>' + esc(r[0] + " " + fmtUsd(val)) + "</title></rect>");
    });
    parts.push('<line x1="' + pl + '" y1="' + y0.toFixed(1) + '" x2="' + (pl + iw) + '" y2="' + y0.toFixed(1) +
      '" stroke="#41505f"/>');

    var step = Math.max(1, Math.round(rows.length / 6));
    var ticks = [];
    for (var i2 = 0; i2 < rows.length; i2 += step) ticks.push(i2);
    if (ticks[ticks.length - 1] !== rows.length - 1) ticks.push(rows.length - 1);
    ticks.forEach(function (idx) {
      parts.push('<text x="' + (pl + bw * idx + bw / 2).toFixed(1) + '" y="' + (h - 10) + '" fill="' + MUTED +
        '" font-size="10" font-family="' + FONT + '" text-anchor="middle">' + esc(rows[idx][0].slice(5)) + "</text>");
    });
    parts.push("</svg>");

    var note = span > 1
      ? "全部 " + span + " 天（" + rows[0][0] + " ~ " + rows[rows.length - 1][0] + "），其中 " + active +
        " 天有成交；一天一根柱，鼠标悬停可看当日金额"
      : "仅 1 个交易日";
    return { svg: parts.join(""), note: note };
  }

  /* ---------------- 按币种净盈亏条形 ---------------- */
  function coinBars(coins, w) {
    w = w || 500;
    var rows = (coins || []).slice(0, 10);
    if (!rows.length) return '<p class="muted">无数据</p>';
    var rowh = 30, top = 8, left = 92, right = 96;
    var h = top * 2 + rowh * rows.length;
    var iw = w - left - right;
    var mx = Math.max.apply(null, rows.map(function (r) { return Math.abs(num(r.net)); }).concat([1]));
    var xm = left + iw * 0.42;
    var parts = ['<svg viewBox="0 0 ' + w + " " + h + '" width="100%" role="img" preserveAspectRatio="xMidYMid meet">'];
    parts.push('<line x1="' + xm.toFixed(1) + '" y1="0" x2="' + xm.toFixed(1) + '" y2="' + h +
      '" stroke="' + GRID + '"/>');
    rows.forEach(function (r, i) {
      var y = top + rowh * i + 7;
      var v = num(r.net);
      var len = Math.abs(v) / mx * iw * 0.55;
      var x = v >= 0 ? xm : xm - len;
      parts.push('<text x="' + (left - 12) + '" y="' + (y + 9).toFixed(1) + '" fill="#c9d4de" font-size="12" font-family="' +
        FONT + '">' + esc(r.coin) + "</text>");
      parts.push('<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + Math.max(len, 1.5).toFixed(1) +
        '" height="14" rx="2" fill="' + (v >= 0 ? UP : DOWN) + '" opacity="0.9"><title>' +
        esc(r.coin + " " + fmtUsd(v)) + "</title></rect>");
      var tx = v >= 0 ? xm + len + 8 : xm - len - 8;
      parts.push('<text x="' + tx.toFixed(1) + '" y="' + (y + 8).toFixed(1) + '" fill="' + (v >= 0 ? UP : DOWN) +
        '" font-size="11.5" font-family="' + FONT + '" text-anchor="' + (v >= 0 ? "start" : "end") + '">' +
        esc(fmtUsd(v)) + "</text>");
    });
    parts.push("</svg>");
    return parts.join("");
  }

  /* ---------------- 星期 × 小时成交热力 ---------------- */
  function heatmap(matrix, w) {
    w = w || 1060;
    if (!matrix || !matrix.length) return '<p class="muted">无数据</p>';
    var cellW = 32, cellH = 26, gap = 3, left = 46, top = 26;
    var h = top + 7 * (cellH + gap) + 26;
    var mx = 0;
    matrix.forEach(function (row) { row.forEach(function (v) { if (v > mx) mx = v; }); });
    if (!mx) mx = 1;
    var names = ["一", "二", "三", "四", "五", "六", "日"];
    var parts = ['<svg viewBox="0 0 ' + w + " " + h + '" width="100%" role="img" preserveAspectRatio="xMidYMid meet">'];
    for (var hour = 0; hour < 24; hour += 3) {
      var hx = left + hour * (cellW + gap);
      parts.push('<text x="' + (hx + cellW / 2).toFixed(1) + '" y="14" fill="' + MUTED +
        '" font-size="10" font-family="' + FONT + '" text-anchor="middle">' +
        (hour < 10 ? "0" + hour : hour) + "</text>");
    }
    for (var d = 0; d < 7; d++) {
      var y = top + d * (cellH + gap);
      parts.push('<text x="' + (left - 20) + '" y="' + (y + 17).toFixed(1) + '" fill="' + MUTED +
        '" font-size="11" font-family="' + FONT + '" text-anchor="middle">周' + names[d] + "</text>");
      for (var hr = 0; hr < 24; hr++) {
        var val = num(matrix[d][hr]);
        var ratio = val ? Math.pow(val / mx, 0.55) : 0;
        var fill;
        if (!val) {
          fill = "#161f28";
        } else {
          var r1 = 47, g1 = 211, b1 = 168;
          fill = "rgb(" + Math.round(22 + (r1 - 22) * ratio) + "," +
            Math.round(31 + (g1 - 31) * ratio) + "," +
            Math.round(40 + (b1 - 40) * ratio) + ")";
        }
        var x = left + hr * (cellW + gap);
        parts.push('<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + cellW + '" height="' + cellH +
          '" rx="2" fill="' + fill + '"><title>周' + names[d] + " " +
          (hr < 10 ? "0" + hr : hr) + ":00 · " + val + " 笔</title></rect>");
        if (val && ratio > 0.55) {
          parts.push('<text x="' + (x + cellW / 2).toFixed(1) + '" y="' + (y + 17).toFixed(1) +
            '" fill="#08211b" font-size="9.5" font-family="' + FONT + '" text-anchor="middle">' + val + "</text>");
        }
      }
    }
    parts.push('<text x="' + left + '" y="' + (h - 4) + '" fill="' + MUTED + '" font-size="10" font-family="' +
      FONT + '">色块越亮 = 该时段成交越多（东八区），仅高密度格标注笔数</text>');
    parts.push("</svg>");
    return parts.join("");
  }

  /* ---------------- 总资产曲线（折线 + 淡填充，不强制包含 0） ---------------- */
  function assets(rows, w, h) {
    w = w || 1060; h = h || 280;
    if (!rows || rows.length < 2) return '<p class="muted">数据不足以绘制总资产曲线</p>';
    var pl = 78, pr = 30, pt = 26, pb = 34;
    var iw = w - pl - pr, ih = h - pt - pb;
    var vals = rows.map(function (r) { return num(r[1]); });
    var vmin = Math.min.apply(null, vals);
    var vmax = Math.max.apply(null, vals);
    var pad = (vmax - vmin) * 0.12 || Math.abs(vmax) * 0.05 || 1;
    /* 总资产不会是负数：下边界压到 0，避免轴出现 -$1.0K 这种误导刻度 */
    vmin = Math.max(0, vmin - pad);
    vmax += pad;
    if (vmax - vmin < 1e-9) vmax = vmin + 1;
    var n = rows.length;

    function X(i) { return pl + iw * i / (n - 1); }
    function Y(v) { return pt + ih * (1 - (v - vmin) / (vmax - vmin)); }

    var first = vals[0], last = vals[n - 1];
    var color = last >= first ? UP : DOWN;
    var gid = "as" + (++uid);
    var parts = ['<svg viewBox="0 0 ' + w + " " + h + '" width="100%" role="img" preserveAspectRatio="xMidYMid meet">'];
    parts.push('<defs><linearGradient id="' + gid + '" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0" stop-color="' + color + '" stop-opacity="0.26"/>' +
      '<stop offset="1" stop-color="' + color + '" stop-opacity="0.02"/></linearGradient></defs>');

    for (var k = 0; k < 5; k++) {
      var v = vmin + (vmax - vmin) * k / 4;
      var y = Y(v);
      parts.push('<line x1="' + pl + '" y1="' + y.toFixed(1) + '" x2="' + (pl + iw) + '" y2="' + y.toFixed(1) +
        '" stroke="' + GRID + '" stroke-width="1"/>');
      parts.push('<text x="' + (pl - 8) + '" y="' + (y + 4).toFixed(1) + '" fill="' + MUTED +
        '" font-size="11" font-family="' + FONT + '" text-anchor="end">' + esc(fmtK(v)) + "</text>");
    }

    var pts = rows.map(function (r, i) { return X(i).toFixed(1) + "," + Y(num(r[1])).toFixed(1); }).join(" ");
    parts.push('<polygon fill="url(#' + gid + ')" points="' +
      X(0).toFixed(1) + "," + Y(vmin).toFixed(1) + " " + pts + " " +
      X(n - 1).toFixed(1) + "," + Y(vmin).toFixed(1) + '"/>');
    parts.push('<polyline fill="none" stroke="' + color + '" stroke-width="2.2" stroke-linejoin="round" points="' + pts + '"/>');

    parts.push('<circle cx="' + X(0).toFixed(1) + '" cy="' + Y(first).toFixed(1) + '" r="2.8" fill="' + MUTED + '"/>');
    parts.push('<text x="' + (X(0) + 5).toFixed(1) + '" y="' + (Y(first) + 15).toFixed(1) +
      '" fill="' + MUTED + '" font-size="11" font-family="' + FONT + '">起点 ' + esc(fmtUsd(first)) + "</text>");

    parts.push('<circle cx="' + X(n - 1).toFixed(1) + '" cy="' + Y(last).toFixed(1) + '" r="3.5" fill="' + color + '"/>');
    parts.push('<text x="' + (X(n - 1) - 4).toFixed(1) + '" y="' + (Y(last) - 10).toFixed(1) +
      '" fill="' + color + '" font-size="12" font-family="' + FONT + '" text-anchor="end">' +
      esc(fmtUsd(last)) + "</text>");

    /* 只标绝对变化：起点资金是倒推出来的，算百分比容易误导 */
    var delta = last - first;
    parts.push('<text x="' + pl + '" y="' + (pt - 8) + '" fill="' + color + '" font-size="11.5" font-family="' + FONT + '">' +
      (delta >= 0 ? "区间 +" : "区间 −") + esc(fmtUsd(Math.abs(delta))) + "</text>");

    [0, Math.floor(n / 2), n - 1].forEach(function (idx) {
      var anchor = idx === 0 ? "start" : (idx === n - 1 ? "end" : "middle");
      parts.push('<text x="' + X(idx).toFixed(1) + '" y="' + (h - 12) + '" fill="' + MUTED +
        '" font-size="11" font-family="' + FONT + '" text-anchor="' + anchor + '">' +
        esc(rows[idx][0]) + "</text>");
    });
    parts.push("</svg>");
    return parts.join("");
  }

  global.HLCharts = {
    esc: esc, num: num, fmt: fmt, fmtUsd: fmtUsd, fmtK: fmtK,
    equity: equity, assets: assets, daily: dailyChart, coinBars: coinBars, heatmap: heatmap,
    fillGaps: fillGaps
  };
})(typeof window !== "undefined" ? window : globalThis);