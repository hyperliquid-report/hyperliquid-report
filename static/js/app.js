/* 看板前端：拉 /api/report → 渲染。无框架、无构建步骤。 */
(function () {
  "use strict";

  var C = window.HLCharts;
  var cfg = window.HL_CONFIG || { since: "2026-09-18", tz: 8, cacheTtl: 60 };
  var $ = function (id) { return document.getElementById(id); };

  var state = {
    args: null,          // 最近一次查询参数
    loading: false,
    payload: null
  };

  var esc = C.esc, fmt = C.fmt, fmtUsd = C.fmtUsd, fmtK = C.fmtK;

  function cls(v) { return (v || 0) > 0 ? "up" : ((v || 0) < 0 ? "down" : ""); }
  function isNum(v) { return v !== null && v !== undefined && isFinite(v); }

  function pad(n) { return n < 10 ? "0" + n : "" + n; }

  /* 毫秒时间戳 → 指定时区的 "YYYY-MM-DD HH:MM" */
  function dts(ms, tz, withTime) {
    if (!ms) return "—";
    var d = new Date(ms + (tz || 8) * 3600 * 1000);
    var s = d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate());
    if (withTime === false) return s;
    return s + " " + pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes());
  }

  function shortAddr(a) {
    a = (a || "").trim();
    return a.length < 14 ? a : a.slice(0, 8) + "…" + a.slice(-4);
  }

  /* ---------------- 通用表格 ---------------- */
  function table(headers, rows, rightFrom) {
    rightFrom = rightFrom == null ? 1 : rightFrom;
    var th = headers.map(function (h, i) {
      return "<th" + (i >= rightFrom ? ' class="r"' : "") + ">" + h + "</th>";
    }).join("");
    var body = rows.map(function (r) {
      var tds = r.map(function (cell, i) {
        var isRight = i >= rightFrom ? " r" : "";
        if (cell && typeof cell === "object" && !(cell instanceof Array)) {
          if (cell.html) return '<td class="' + (cell.cls || "") + isRight + '">' + cell.html + "</td>";
          return '<td class="' + (cell.cls || "") + isRight + '">' + esc(cell.text) + "</td>";
        }
        return "<td" + (isRight ? ' class="r"' : "") + ">" + esc(cell) + "</td>";
      }).join("");
      return "<tr>" + tds + "</tr>";
    }).join("");
    return '<div class="tbl"><table><thead><tr>' + th + "</tr></thead><tbody>" + body + "</tbody></table></div>";
  }

  /* ---------------- 渲染：KPI ---------------- */
  function kpiGrid(d) {
    var s = d.stats, ac = d.account, multi = d.mode === "multi";
    var items = [
      ["净盈亏", fmtUsd(s.net_pnl), "已实现 − 手续费 + 资金费", cls(s.net_pnl)],
      ["毛已实现盈亏", fmtUsd(s.realized_pnl), "不含费用", cls(s.realized_pnl)],
      ["手续费", fmtUsd(s.fee), "占毛盈亏 " + fmt(s.fee_ratio || 0, 1) + "%", ""],
      ["资金费", fmtUsd(s.funding), "正=收取 负=支付", cls(s.funding)],
      ["成交额", fmtK(s.volume), "名义金额合计", ""],
      ["成交笔数", String(s.fills), "平仓类 " + s.closing_trades + " 笔", ""],
      ["胜率", isNum(s.win_rate) ? fmt(s.win_rate, 1) + "%" : "—", s.winners + " 胜 / " + s.losers + " 负", ""],
      ["盈亏比(PF)", s.payoff ? fmt(s.payoff, 2) : "—", "总盈利 ÷ 总亏损", ""],
      ["均单笔盈亏比", (s.avg_win && s.avg_loss) ? fmt(s.avg_win / s.avg_loss, 2) : "—", "均盈利 ÷ 均亏损", ""],
      ["总资产", fmtUsd(ac.total_assets), "界面「总余额」" + (multi ? "（" + d.accounts.length + " 个子账户合计）" : ""), ""],
      ["可用余额", fmtUsd(ac.avail), "总余额 − 合约抵押", ""],
      ["合约权益", fmtUsd(ac.account_value), "含未实现盈亏", ""],
      ["占用保证金", fmtUsd(ac.margin_used), "持仓占用", ""],
      ["合约可提", fmtUsd(ac.withdrawable), "合约账户可提取额", ""]
    ];
    return '<div class="kpis">' + items.map(function (k) {
      return '<div class="kpi"><div class="k">' + k[0] + '</div><div class="v ' + k[3] + '">' + k[1] +
        '</div><div class="n">' + k[2] + "</div></div>";
    }).join("") + "</div>";
  }

  /* ---------------- 渲染：子账户对比 ---------------- */
  function accountTable(d) {
    if (d.mode !== "multi") return "";
    var rows = d.accounts.slice().sort(function (a, b) {
      return (b.stats.net_pnl || 0) - (a.stats.net_pnl || 0);
    }).map(function (a) {
      var st = a.stats, ac = a.account;
      return [
        { html: esc(a.label) + '<div class="mini" title="' + esc(a.address) + '">' + esc(shortAddr(a.address)) + "</div>" },
        fmtUsd(ac.total_assets), fmtUsd(ac.avail), fmtUsd(ac.account_value),
        fmtUsd(ac.margin_used), fmtUsd(ac.withdrawable), fmtUsd(ac.pos_value),
        { text: fmtUsd(st.net_pnl), cls: cls(st.net_pnl) },
        fmtUsd(st.realized_pnl), fmtUsd(st.fee), fmtK(st.volume), String(st.fills),
        isNum(st.win_rate) ? fmt(st.win_rate, 1) + "%" : "—",
        st.payoff ? fmt(st.payoff, 2) : "—",
        String(a.positions)
      ];
    });
    var s = d.stats, ac = d.account;
    rows.push([
      { html: "<b>合计</b>" },
      fmtUsd(ac.total_assets), fmtUsd(ac.avail), fmtUsd(ac.account_value),
      fmtUsd(ac.margin_used), fmtUsd(ac.withdrawable), fmtUsd(ac.pos_value),
      { text: fmtUsd(s.net_pnl), cls: cls(s.net_pnl) },
      fmtUsd(s.realized_pnl), fmtUsd(s.fee), fmtK(s.volume), String(s.fills),
      isNum(s.win_rate) ? fmt(s.win_rate, 1) + "%" : "—",
      s.payoff ? fmt(s.payoff, 2) : "—",
      String(d.positions.length)
    ]);
    return "<h2>子账户对比</h2>" + table(
      ["账户", "总资产（总余额）", "可用余额", "合约权益", "占用保证金", "合约可提", "仓位价值",
       "净盈亏", "毛盈亏", "手续费", "成交额", "笔数", "胜率", "PF", "持仓"], rows, 1);
  }

  /* ---------------- 渲染：持仓 / 币种 / 单笔 ---------------- */
  function positionSection(d) {
    if (!d.positions.length) return '<h2>当前持仓与风险</h2><div class="card muted">当前无持仓</div>';
    var multi = d.mode === "multi";
    var addrOf = {};
    d.accounts.forEach(function (a) { addrOf[a.label] = a.address; });
    var headers = (multi ? ["账户"] : []).concat(
      ["币种", "数量", "开仓价", "标记价", "名义价值", "未实现盈亏", "收益率", "杠杆", "强平价", "距强平"]);
    var rows = d.positions.map(function (p) {
      var row = [];
      if (multi) {
        var pa = addrOf[p.account] || "";
        row.push({ html: esc(p.account || "—") + '<div class="mini">' + esc(shortAddr(pa)) + "</div>" });
      }
      return row.concat([
        { html: esc(p.coin) + " <span class='tag'>" + esc(p.side) + "</span>" },
        fmt(p.size, 4), fmt(p.entry, 4), fmt(p.mark, 4), fmtK(Math.abs(p.value)),
        { text: fmtUsd(p.upnl), cls: cls(p.upnl) },
        p.roe ? fmt(p.roe, 1) + "%" : "—",
        p.leverage ? p.leverage + "x" : "—",
        p.liq ? fmt(p.liq, 4) : "—",
        { text: isNum(p.liq_dist) ? fmt(p.liq_dist, 1) + "%" : "—",
          cls: (p.liq_dist == null || p.liq_dist >= 15) ? "" : "down" }
      ]);
    });
    return "<h2>当前持仓与风险</h2>" + table(headers, rows, 1);
  }

  /* ---------------- 渲染：当前挂单 ---------------- */
  function orderSection(d) {
    var sum = d.order_summary || { n: 0, buy: 0, sell: 0, notional: 0, by_account: [], ok: true };
    var orders = d.orders || [];
    var multi = d.mode === "multi";
    var addrOf = {};
    (d.accounts || []).forEach(function (a) { addrOf[a.label] = a.address; });

    /* 每个账户挂了几单：0 单的账户也列出来，一眼看出谁没挂单 */
    var chips = (sum.by_account || []).map(function (x) {
      var detail = x.n ? "（买 " + x.buy + " / 卖 " + x.sell + "）" : "";
      return '<div class="b acc">' + esc(x.label) +
        '<span class="mini">' + esc(shortAddr(x.address || addrOf[x.label] || "")) + "</span>" +
        "<b>" + x.n + " 单" + detail + "</b></div>";
    }).join("");

    var head = '<h2>当前挂单<span class="hint">未成交的限价单 / 触发单，按名义金额从大到小</span></h2>' +
      '<div class="ostat">' +
      '<div class="b">挂单总数<b>' + sum.n + " 笔</b></div>" +
      '<div class="b">买入 / 卖出<b>' + sum.buy + " / " + sum.sell + "</b></div>" +
      '<div class="b">挂单名义金额<b>' + fmtUsd(sum.notional) + "</b></div>" +
      '<div class="b">条件单 / 只减仓<b>' + (sum.triggers || 0) + " / " + (sum.reduce_only || 0) + "</b></div>" +
      chips + "</div>";

    if (sum.ok === false && !orders.length) {
      return head + '<div class="card muted">挂单接口这次没返回数据，无法确认是否有挂单（不代表没有挂单）。</div>';
    }
    if (!orders.length) {
      return head + '<div class="card muted">当前没有未成交的挂单。</div>';
    }

    var headers = (multi ? ["账户"] : []).concat(
      ["币种", "方向", "类型", "剩余数量", "原始数量", "委托价", "触发价", "名义价值", "标记", "下单时间"]);
    var rows = orders.map(function (o) {
      var row = [];
      if (multi) {
        var pa = addrOf[o.account] || "";
        row.push({ html: esc(o.account || "—") + '<div class="mini">' + esc(shortAddr(pa)) + "</div>" });
      }
      var marks = [];
      if (o.reduce_only) marks.push('<span class="tag warn">只减仓</span>');
      if (o.tpsl) marks.push('<span class="tag tpsl">持仓保护</span>');
      if (o.tif && o.tif !== "Gtc") marks.push('<span class="tag">' + esc(o.tif) + "</span>");
      var filled = (o.filled || 0) > 0;
      return row.concat([
        { html: esc(o.coin) },
        { html: '<span class="' + (o.side === "B" ? "side-b" : "side-s") + '">' + esc(o.side_cn) + "</span>" },
        { html: esc(o.otype) },
        { html: fmt(o.sz, 4) },
        { html: fmt(o.orig_sz, 4) + (filled
            ? '<div class="mini">已成交 ' + fmt(o.filled, 4) + "</div>" : "") },
        { html: o.limit > 0 ? fmt(o.limit, 4) : '<span class="muted">市价</span>' },
        { html: o.is_trigger && o.trigger > 0
            ? fmt(o.trigger, 4) + (o.trigger_cond
                ? '<div class="mini">' + esc(o.trigger_cond) + "</div>" : "")
            : '<span class="muted">—</span>' },
        { html: o.notional != null ? fmtUsd(o.notional) : '<span class="muted">—</span>' },
        { html: marks.length ? marks.join(" ") : '<span class="muted">—</span>' },
        { html: o.ts ? dts(o.ts, d.tz).slice(5) : '<span class="muted">—</span>' }
      ]);
    });
    return head + table(headers, rows, multi ? 4 : 3);
  }

  function coinSection(d) {
    var rows = d.coins.map(function (c) {
      return [c.coin, String(c.n), fmtK(c.vol),
              isNum(c.win_rate) ? fmt(c.win_rate, 1) + "%" : "—",
              fmtUsd(c.fee), fmtUsd(c.funding),
              { text: fmtUsd(c.realized), cls: cls(c.realized) },
              { text: fmtUsd(c.net), cls: cls(c.net) }];
    });
    return "<h2>币种表现明细</h2>" + table(
      ["币种", "笔数", "成交额", "胜率", "手续费", "资金费", "毛盈亏", "净盈亏"], rows, 1);
  }

  function tradeSection(d) {
    var multi = d.mode === "multi";
    var addrOf = {};
    d.accounts.forEach(function (a) { addrOf[a.label] = a.address; });
    var headers = (multi ? ["账户"] : []).concat(["币种", "方向", "成交额", "时间", "盈亏"]);
    function rows(items) {
      return items.map(function (t) {
        var row = [];
        if (multi) {
          var pa = addrOf[t.account] || "";
          row.push({ html: esc(t.account || "—") + '<div class="mini">' + esc(shortAddr(pa)) + "</div>" });
        }
        return row.concat([
          esc(t.coin), t.dir || "—", fmtUsd(t.vol),
          dts(t.time, d.tz).slice(5),
          { text: fmtUsd(t.pnl), cls: cls(t.pnl) }
        ]);
      });
    }
    return '<h2>单笔表现</h2><div class="grid2">' +
      '<div><div class="cap">最大盈利</div>' + table(headers, rows(d.top), 2) + "</div>" +
      '<div><div class="cap">最大亏损</div>' + table(headers, rows(d.bottom), 2) + "</div></div>";
  }

  /* ---------------- 渲染：整体 ---------------- */
  function render(d) {
    state.payload = d;
    var s = d.stats, multi = d.mode === "multi";
    var html = [];

    // 头部信息
    var syncTxt = "";
    if (d.sync) {
      syncTxt = "　|　<span class='tag live' title='只下载库里没有的那一段'>增量 +" +
        (d.sync.added_fills || 0) + " 笔" +
        (d.sync.added_funding ? " / +" + d.sync.added_funding + " 条资金费" : "") +
        "，库内 " + (d.sync.stored_fills || 0) + " 笔</span>" +
        (d.sync.errors ? "　|　<span class='tag warn'>" + d.sync.errors + " 个账户同步失败</span>" : "");
    }
    var meta = "数据区间 " + d.period.first + " ~ " + d.period.last +
      "　|　生成于 " + d.generated_at + "（UTC+" + d.tz + "）　|　" +
      (multi ? d.accounts.length + " 个子账户汇总" : "单账户") +
      "　|　共 " + s.fills + " 笔成交" + syncTxt +
      (d.cached ? "　|　<span class='tag live'>缓存 " + (d.age != null ? d.age : "?") + "s</span>" : "") +
      (d.warnings && d.warnings.length
        ? "　|　<span class='tag warn' title='" + esc(d.warnings.join("；")) + "'>数据提示 " + d.warnings.length + " 条</span>"
        : "");
    $("meta").innerHTML = meta;

    html.push(kpiGrid(d));
    html.push(accountTable(d));

    html.push('<h2>累计净盈亏曲线<span class="hint">已实现净盈亏（含手续费与资金费）</span></h2><div class="card">' +
      C.equity(d.cum) + "</div>");

    html.push('<h2>总资产曲线<span class="hint">按当前总资产与每日累计净盈亏反推，未剔除出入金</span></h2><div class="card">' +
      C.assets(d.assets_curve) +
      '<p class="muted" style="font-size:12px;margin:6px 0 0">' +
      "终点为当前总资产 " + esc(fmtUsd(d.assets_now)) +
      "；历史点为「当前总资产 − 其后累计净盈亏」，因此转入/转出当天会跳变</p></div>");

    var day = C.daily(d.daily);
    html.push('<h2>每日净盈亏</h2><div class="card">' + day.svg +
      (day.note ? '<p class="muted" style="font-size:12px;margin:6px 0 0">' + esc(day.note) + "</p>" : "") +
      "</div>");

    var dirRows = d.dirs.map(function (x) {
      return [x.dir, String(x.n), { text: fmtUsd(x.pnl), cls: cls(x.pnl) }];
    });
    html.push('<h2>盈亏归因</h2><div class="grid2">' +
      '<div class="card"><div class="cap">按币种净盈亏</div>' + C.coinBars(d.coins) + "</div>" +
      '<div class="card"><div class="cap">按交易方向</div>' +
      table(["方向", "笔数", "已实现盈亏"], dirRows, 1) + "</div></div>");

    html.push(positionSection(d));
    html.push(orderSection(d));
    html.push(coinSection(d));
    html.push(tradeSection(d));

    $("report").innerHTML = html.join("");
    $("report").hidden = false;
    $("empty").hidden = true;
  }

  /* ---------------- 状态条 ---------------- */
  function status(msg, kind) {
    var el = $("status");
    if (!msg) { el.hidden = true; el.innerHTML = ""; return; }
    el.hidden = false;
    el.className = "status" + (kind === "err" ? " err" : "");
    el.innerHTML = '<span class="dot"></span><span>' + msg + "</span>";
  }

  function setBusy(busy) {
    state.loading = busy;
    $("query").querySelectorAll("button").forEach(function (b) { b.disabled = busy; });
  }

  /* ---------------- 取数 ---------------- */
  function requestUrl(args) {
    var q = args.addresses.map(function (a) { return "address=" + encodeURIComponent(a); }).join("&");
    return "/api/report?" + q + "&since=" + encodeURIComponent(args.since) +
      "&tz=" + encodeURIComponent(args.tz) + (args.force ? "&force=1" : "");
  }

  function load(args, opts) {
    opts = opts || {};
    if (state.loading) return;
    setBusy(true);
    status(opts.silent ? "" : "正在拉取数据并计算…首次分析大账户可能需要几十秒（分页抓全量成交）。");
    fetch(requestUrl(args))
      .then(function (r) {
        return r.json().then(function (j) { return { ok: r.ok, body: j }; });
      })
      .then(function (res) {
        if (!res.ok || !res.body || res.body.ok === false) {
          throw new Error((res.body && res.body.error) || "请求失败（HTTP " + res.status + "）");
        }
        state.args = args;
        render(res.body);
        status("");
        markBook(args.addresses);
        if (res.body.sync) refreshBook();
        syncUrl();
      })
      .catch(function (err) {
        status("取数失败：" + err.message, "err");
        if (!state.payload) { $("empty").hidden = false; }
      })
      .then(function () { setBusy(false); });
  }

  /* ---------------- URL 同步 ---------------- */
  function syncUrl() {
    var p = [];
    var a = state.args;
    if (a) {
      a.addresses.forEach(function (x) { p.push("address=" + encodeURIComponent(x)); });
      p.push("since=" + encodeURIComponent(a.since));
      p.push("tz=" + encodeURIComponent(a.tz));
    }
    var url = location.pathname + (p.length ? "?" + p.join("&") : "");
    try { history.replaceState(null, "", url); } catch (e) { /* 忽略 */ }
  }

  /* ---------------- 地址簿 ---------------- */
  function markBook(addresses) {
    var want = {};
    (addresses || []).forEach(function (a) {
      var hit = /=/.exec(a);
      want[(hit ? a.slice(hit.index + 1) : a).trim().toLowerCase()] = true;
    });
    document.querySelectorAll("#book .chip[data-address]").forEach(function (el) {
      var a = (el.getAttribute("data-address") || "").toLowerCase();
      el.classList.toggle("on", !!want[a]);
    });
  }

  function bindBook() {
    var book = document.getElementById("book");
    if (!book) return;
    book.addEventListener("click", function (ev) {
      var chip = ev.target.closest ? ev.target.closest(".chip") : null;
      if (!chip) return;
      if (chip.getAttribute("data-all") === "1") {
        var all = (cfg.accounts || []).map(function (a) {
          return (a.label ? a.label + "=" : "") + a.address;
        });
        $("addr").value = all.join(" ");
      } else {
        var label = chip.getAttribute("data-label") || "";
        var addr = chip.getAttribute("data-address") || "";
        $("addr").value = (label ? label + "=" : "") + addr;
      }
      onQuery();
    });
  }

  /* ---------------- 事件 ---------------- */
  function parseInput() {
    var raw = $("addr").value.trim();
    if (!raw) return null;
    return raw.split(/\s+/).filter(Boolean);
  }

  function onQuery(e, force) {
    e && e.preventDefault && e.preventDefault();
    var addrs = parseInput();
    if (!addrs) { status("先填一个钱包地址，或点右上角「地址簿」添加。", "err"); return; }
    var tz = cfg.tz || 8;
    load({ addresses: addrs, since: $("since").value || cfg.since, tz: tz,
           force: force !== false });
  }

  /* 返回首页：清掉当前报告与地址，回到初始空态（不重新请求、不刷新页面） */
  function onHome(e) {
    e && e.preventDefault && e.preventDefault();
    state.args = null;
    state.payload = null;
    $("addr").value = "";
    $("report").innerHTML = "";
    $("report").hidden = true;
    $("empty").hidden = false;
    $("meta").innerHTML = "";
    status("");
    markBook([]);
    try { history.replaceState(null, "", location.pathname); } catch (err) { /* 忽略 */ }
  }

  /* ---------------- 邮件报告 ---------------- */
  function mailStatus(msg, err) {
    var el = $("mailStatus");
    if (!el) return;
    el.textContent = msg;
    el.className = "mini" + (err ? " err" : "");
  }

  function readMailForm() {
    var raw = ($("mailTo").value || "").trim();
    var to = raw.split(/[\s,;，；]+/).filter(Boolean);
    var addrs = ($("mailAddr").value || "").trim().split(/\s+/).filter(Boolean);
    return {
      enabled: $("mailEnabled").checked,
      mode: $("mailMode").value === "interval" ? "interval" : "daily",
      daily_time: $("mailTime").value || "08:30",
      interval_hours: parseInt($("mailHours").value, 10) || 6,
      recipients: to,
      since: $("mailSince").value || cfg.since,
      addresses: addrs
    };
  }

  function fillMailForm(s) {
    $("mailEnabled").checked = !!s.enabled;
    $("mailMode").value = s.mode === "interval" ? "interval" : "daily";
    $("mailTime").value = s.daily_time || "08:30";
    $("mailHours").value = s.interval_hours || 6;
    $("mailTo").value = (s.recipients || []).join(", ");
    $("mailSince").value = s.since || cfg.since;
    $("mailAddr").value = (s.addresses || []).join(" ");
    var parts = [];
    parts.push(s.smtp_configured ? "SMTP 已配置（" + s.smtp_from + "）"
                                 : "SMTP 未配置（在 config.env 的 HL_SMTP_* 里配）");
    if (s.last_sent) parts.push("上次发送 " + s.last_sent);
    if (s.next_at) parts.push("下次发送 " + s.next_at);
    if (s.last_error) parts.push("上次错误：" + s.last_error);
    mailStatus(parts.join("　|　"), !!s.last_error);
  }

  function loadMailSettings() {
    fetch("/api/email/settings")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok !== false) fillMailForm(d);
        else mailStatus((d && d.error) || "加载失败", true);
      })
      .catch(function (e) { mailStatus("加载失败：" + e.message, true); });
  }

  function saveMailSettings() {
    var body = readMailForm();
    fetch("/api/email/settings", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d && d.ok !== false) { fillMailForm(d); mailStatus("已保存。" + ($("mailStatus").textContent || ""), false); }
      else mailStatus((d && d.error) || "保存失败", true);
    })
    .catch(function (e) { mailStatus("保存失败：" + e.message, true); });
  }

  function mailAction(path, label) {
    var body = readMailForm();
    mailStatus(label + "中…");
    fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
                  body: JSON.stringify(body) })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d && d.ok !== false) mailStatus(label + "成功：" + (d.message || ""));
      else mailStatus(label + "失败：" + ((d && d.error) || ""), true);
    })
    .catch(function (e) { mailStatus(label + "失败：" + e.message, true); });
  }

  function bindMailPanel() {
    var btn = $("mailBtn"), panel = $("mailPanel");
    if (!btn || !panel) return;
    btn.addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      panel.open = !panel.hidden;
      if (!panel.hidden && !panel.dataset.loaded) {
        panel.dataset.loaded = "1";
        loadMailSettings();
      }
    });
    var mode = $("mailMode");
    function syncModeFields() {
      var daily = mode.value !== "interval";
      $("mailTime").disabled = !daily;
      $("mailHours").disabled = daily;
    }
    mode.addEventListener("change", syncModeFields);
    syncModeFields();
    $("mailSave").addEventListener("click", saveMailSettings);
    $("mailTest").addEventListener("click", function () { mailAction("/api/email/test", "测试邮件"); });
    $("mailNow").addEventListener("click", function () { mailAction("/api/email/send-now", "报告发送"); });
  }

  /* ---------------- 系统设置：SMTP（只读） / 登录密码 ---------------- */
  function smtpStatus(msg, err) {
    var el = $("smtpStatus");
    if (!el) return;
    el.textContent = msg;
    el.className = "mini" + (err ? " err" : "");
  }

  /* SMTP 只在配置文件里配，这里只显示状态，没有可编辑控件 */
  function showSmtp(s) {
    s = s || {};
    if (s.configured) {
      smtpStatus("已配置（来自配置文件）：" + (s.desc || s.host) + "。要修改请改 config.env 的 HL_SMTP_* 后重启服务。", false);
    } else {
      smtpStatus("尚未配置。请在 config.env 里写 HL_SMTP_HOST / HL_SMTP_USER / HL_SMTP_PASS 等后重启服务；未配置时邮件报告与验证码不可用。", true);
    }
  }

  function loadSmtp() {
    fetch("/api/smtp")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok !== false) showSmtp(d.smtp);
        else smtpStatus((d && d.error) || "加载失败", true);
      })
      .catch(function (e) { smtpStatus("加载失败：" + e.message, true); });
  }

  function changePassword() {
    var el = $("pwStatus");
    fetch("/api/password", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ old_password: $("pwOld").value, new_password: $("pwNew").value })
    })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d && d.ok !== false) {
        $("pwOld").value = ""; $("pwNew").value = "";
        el.textContent = d.message || "密码已更新"; el.className = "mini";
      } else { el.textContent = (d && d.error) || "修改失败"; el.className = "mini err"; }
    })
    .catch(function (e) { el.textContent = "修改失败：" + e.message; el.className = "mini err"; });
  }


  /* ---------------- 个人资料 / 用户管理 ---------------- */
  var meRole = "";

  function meStatus(msg, err) {
    var el = $("meStatus");
    if (el) { el.textContent = msg; el.className = "mini" + (err ? " err" : ""); }
  }

  function userStatus(msg, err) {
    var el = $("userStatus");
    if (el) { el.textContent = msg; el.className = "mini" + (err ? " err" : ""); }
  }

  function fillMe(d) {
    if (!d || !d.me) return;
    meRole = d.me.role || "user";
    if ($("meName")) $("meName").value = d.me.display_name || d.me.username;
    if ($("meEmail")) $("meEmail").value = d.me.email || "";
    meStatus("当前账号 " + d.me.username + "（" + (meRole === "admin" ? "管理员" : "普通用户") +
             "，地址簿 " + (d.me.accounts || 0) + " 个账户）");
    var admin = meRole === "admin";
    if ($("smtpBlock")) $("smtpBlock").hidden = !admin;
    if ($("userBlock")) $("userBlock").hidden = !admin;
    if ($("userSep")) $("userSep").hidden = !admin;
  }

  function loadMe() {
    fetch("/api/me").then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.ok) fillMe(d); else meStatus((d && d.error) || "加载失败", true); })
      .catch(function (e) { meStatus("加载失败：" + e.message, true); });
  }

  function saveMe() {
    var body = { display_name: ($("meName").value || "").trim(),
                 email: ($("meEmail").value || "").trim() };
    meStatus("保存中…");
    fetch("/api/me", { method: "POST", headers: { "Content-Type": "application/json" },
                       body: JSON.stringify(body) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok !== false) { fillMe(d); meStatus("已保存。", false); }
        else meStatus((d && d.error) || "保存失败", true);
      })
      .catch(function (e) { meStatus("保存失败：" + e.message, true); });
  }

  function renderUsers(list) {
    var box = $("userList");
    if (!box) return;
    if (!list || !list.length) { box.innerHTML = '<p class="mini">还没有其他用户。</p>'; return; }
    var html = "";
    (list || []).forEach(function (u) {
      html += '<div class="user-row" data-user="' + esc(u.username) + '">' +
        "<b>" + esc(u.username) + "</b>" +
        '<span class="mini">' + esc(u.display_name || "") + "</span>" +
        '<span class="mini">' + esc(u.email || "") + "</span>" +
        '<span class="mini">' + (u.role === "admin" ? "管理员" : "普通用户") + "</span>" +
        '<span class="mini">最近登录 ' + esc(fmtTime(u.last_login_at)) + "</span>" +
        '<span class="grow"></span>' +
        '<button type="button" class="ghost" data-uact="reset">重置密码</button>' +
        (u.is_self ? "" : '<button type="button" class="ghost" data-uact="del">删除</button>') +
        "</div>";
    });
    box.innerHTML = html;
  }

  function loadUsers() {
    userStatus("加载中…");
    fetch("/api/users").then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) { renderUsers(d.users); userStatus("共 " + (d.users || []).length + " 个用户。"); }
        else userStatus((d && d.error) || "加载失败", true);
      })
      .catch(function (e) { userStatus("加载失败：" + e.message, true); });
  }

  function addUser() {
    var body = { username: ($("nuName").value || "").trim(),
                 email: ($("nuEmail").value || "").trim(),
                 password: $("nuPass").value,
                 role: $("nuRole").value };
    if (!body.username || !body.password) { userStatus("用户名和初始密码必填", true); return; }
    userStatus("创建中…");
    fetch("/api/users", { method: "POST", headers: { "Content-Type": "application/json" },
                          body: JSON.stringify(body) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok !== false) {
          renderUsers(d.users);
          $("nuName").value = ""; $("nuEmail").value = ""; $("nuPass").value = "";
          userStatus("已创建。把用户名和初始密码告诉对方，首次登录后可自行改密码。");
        } else userStatus((d && d.error) || "创建失败", true);
      })
      .catch(function (e) { userStatus("创建失败：" + e.message, true); });
  }

  function userAction(user, act) {
    if (act === "reset") {
      var pw = window.prompt("给 " + user + " 设置新密码（至少 8 位）：", "");
      if (pw === null) return;
      if (pw.length < 8) { userStatus("密码至少 8 位", true); return; }
      userStatus("重置中…");
      fetch("/api/users/" + encodeURIComponent(user) + "/password", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pw })
      }).then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && d.ok !== false) { renderUsers(d.users); userStatus("已重置 " + user + " 的密码。"); }
          else userStatus((d && d.error) || "重置失败", true);
        })
        .catch(function (e) { userStatus("重置失败：" + e.message, true); });
    } else if (act === "del") {
      if (!window.confirm("确定删除用户 " + user + "？其个人邮件设置会一并清掉（历史数据保留）。")) return;
      userStatus("删除中…");
      fetch("/api/users/" + encodeURIComponent(user), { method: "DELETE" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && d.ok !== false) { renderUsers(d.users); userStatus("已删除 " + user + "。"); }
          else userStatus((d && d.error) || "删除失败", true);
        })
        .catch(function (e) { userStatus("删除失败：" + e.message, true); });
    }
  }

  /* ---------------- 注销账号 / API 限速 ---------------- */
  function delStatus(msg, err) {
    var el = $("delStatus");
    if (el) { el.textContent = msg; el.className = "mini" + (err ? " err" : ""); }
  }

  function deregister() {
    var pw = $("delPass").value;
    if (!pw) { delStatus("请先输入登录密码确认。", true); return; }
    if (!window.confirm("确定注销账号？\n你的账号、邮箱设置、地址归属等一切痕迹都会清除；" +
                        "地址数据只有在所有用户都不再持有时才会彻底删除。\n操作不可恢复。")) return;
    delStatus("注销中…");
    fetch("/api/deregister", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: pw })
    }).then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          window.alert(d.message || "账号已注销");
          window.location.href = "/login";
        } else { delStatus((d && d.error) || "注销失败", true); }
      })
      .catch(function (e) { delStatus("注销失败：" + e.message, true); });
  }

  function rateStatus(msg, err) {
    var el = $("rateStatus");
    if (el) { el.textContent = msg; el.className = "mini" + (err ? " err" : ""); }
  }

  /* 限速只在配置文件里设（HL_API_RATE_MIN_MS），这里只显示当前生效值 */
  function loadRateLimit() {
    fetch("/api/rate-limit").then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          var m = d.rate_limit.max_requests_per_second;
          rateStatus("当前限速（只读）：相邻请求最小间隔 " + d.rate_limit.min_interval_ms +
                     " ms（约 " + (m == null ? "不限速" : m + " 次/秒") +
                     "）。要修改请改 config.env 的 HL_API_RATE_MIN_MS 后重启服务。", false);
        } else rateStatus((d && d.error) || "加载失败", true);
      })
      .catch(function (e) { rateStatus("加载失败：" + e.message, true); });
  }

  function loadInfra() {
    var el = $("infraStatus");
    if (!el) return;
    fetch("/api/config").then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || d.ok === false || !d.infra) return;
        var i = d.infra;
        var cache = i.cache ? ("已启用 " + i.cache.driver) : "未配置（只用进程内缓存）";
        var queue = i.queue ? ("已启用 " + i.queue.driver) : "未配置（同步在请求内原地执行）";
        var worker = i.worker ? ("worker 已处理 " + i.worker.jobs_done + " 个任务" +
                                 (i.worker.jobs_failed ? "，失败 " + i.worker.jobs_failed : "")) : "";
        el.textContent = "缓存：" + cache + "；消息队列：" + queue +
                         (worker ? "；" + worker : "") + "。";
      })
      .catch(function () { /* 状态行不强制 */ });
  }

  function bindSettingsPanel() {
    var btn = $("setBtn"), panel = $("setPanel");
    if (!btn || !panel) return;
    btn.addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      panel.open = !panel.hidden;
      if (!panel.hidden && !panel.dataset.loaded) {
        panel.dataset.loaded = "1";
        loadMe();
        loadSmtp();
        loadInfra();
      }
      if (!panel.hidden && meRole === "admin") { loadUsers(); loadRateLimit(); }
    });
    $("meSave").addEventListener("click", saveMe);
    $("pwSave").addEventListener("click", changePassword);
    $("nuAdd").addEventListener("click", addUser);
    if ($("delMe")) $("delMe").addEventListener("click", deregister);
    $("userList").addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("button[data-uact]") : null;
      if (!b) return;
      var row = b.closest(".user-row");
      if (!row) return;
      userAction(row.getAttribute("data-user"), b.getAttribute("data-uact"));
    });
  }

  /* ---------------- 地址簿 / 增量同步 ---------------- */
  function acctStatus(msg, err) {
    var el = $("acctStatus");
    if (!el) return;
    el.textContent = msg;
    el.className = "mini" + (err ? " err" : "");
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    var t = Date.parse(iso);
    return isNaN(t) ? "—" : dts(t, cfg.tz, true);
  }

  /* 用最新账户列表重画顶部地址簿按钮（DOM 结构与后端模板一致，样式不变） */
  function renderChips(list) {
    var book = document.getElementById("book");
    cfg.accounts = list || [];
    if (!book) return;
    var html = '<span class="book-label">地址簿</span>';
    (list || []).forEach(function (a) {
      html += '<button type="button" class="chip" data-address="' + esc(a.address) +
        '" data-label="' + esc(a.label) + '" title="' + esc(a.address) + '">' +
        esc(a.label) + '<span class="mini">' + esc(shortAddr(a.address)) + "</span></button>";
    });
    if ((list || []).length > 1) {
      html += '<button type="button" class="chip all" data-all="1">全部 ' + list.length + " 个账户</button>";
    }
    book.innerHTML = html;
    book.hidden = !(list && list.length);
  }

  function renderAccounts(list) {
    var box = $("acctList");
    if (!box) return;
    if (!list || !list.length) {
      box.innerHTML = '<p class="mini">地址簿是空的，在上面填地址添加一个。</p>';
      return;
    }
    box.innerHTML = list.map(function (a) {
      var tag = a.last_error
        ? '<span class="tag warn" title="' + esc(a.last_error) + '">同步失败</span>'
        : (a.last_sync_at ? '<span class="tag live">已同步</span>' : '<span class="tag">未同步</span>');
      return '<div class="acct-row" data-address="' + esc(a.address) + '" data-label="' + esc(a.label) +
        '" title="' + esc(a.address) + '">' +
        '<div class="acct-id"><b>' + esc(a.label) + '</b><span class="mini">' + esc(shortAddr(a.address)) + "</span></div>" +
        '<div class="acct-num"><b>' + (a.fills || 0) + '</b><span class="mini">笔成交</span></div>' +
        '<div class="acct-num"><b>' + (a.funding || 0) + '</b><span class="mini">条资金费</span></div>' +
        '<div class="acct-time"><span class="mini">' + esc(fmtTime(a.last_sync_at)) + "</span>" + tag + "</div>" +
        '<div class="acct-act"><button type="button" class="ghost" data-act="sync">同步</button>' +
        '<button type="button" class="ghost" data-act="del">删除</button></div>' +
        "</div>";
    }).join("");
  }

  function applyAccounts(d) {
    if (!d || d.ok === false) return;
    renderChips(d.accounts || []);
    renderAccounts(d.accounts || []);
  }

  function loadAccounts() {
    acctStatus("加载中…");
    return fetch("/api/accounts")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok !== false) {
          applyAccounts(d);
          var total = (d.accounts || []).reduce(function (n, a) { return n + (a.fills || 0); }, 0);
          acctStatus("共 " + (d.accounts || []).length + " 个账户，库内 " + total + " 笔成交。");
        } else {
          acctStatus((d && d.error) || "加载失败", true);
        }
      })
      .catch(function (e) { acctStatus("加载失败：" + e.message, true); });
  }

  /* 分析完一遍后静默刷新笔数与地址簿（新地址会自动入库） */
  function refreshBook() {
    fetch("/api/accounts")
      .then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.ok !== false) applyAccounts(d); })
      .catch(function () { /* 静默失败，不影响报告 */ });
  }

  function addAccount() {
    var addr = ($("acctAddr").value || "").trim();
    var label = ($("acctLabel").value || "").trim();
    if (!addr) { acctStatus("先填钱包地址", true); return; }
    acctStatus("保存中…");
    fetch("/api/accounts", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ address: addr, label: label })
    })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d && d.ok !== false) {
        applyAccounts(d);
        $("acctAddr").value = "";
        $("acctLabel").value = "";
        if (d.created && d.shared) {
          acctStatus("已添加。该地址同时被 " + d.owners + " 个用户持有：数据只存一份，各自管各自的别名。");
        } else if (d.created) {
          acctStatus("已添加，点「同步」或直接「分析」拉取数据。");
        } else {
          acctStatus("已更新别名。");
        }
      } else {
        acctStatus((d && d.error) || "保存失败", true);
      }
    })
    .catch(function (e) { acctStatus("保存失败：" + e.message, true); });
  }

  function removeAccount(addr, label) {
    if (!window.confirm("从地址簿移除「" + (label || shortAddr(addr)) +
      "」？该地址的交易数据只有在所有用户都不再持有时才会彻底清除，" +
      "其他人还持有时会继续保留（对你是彻底移除）。")) return;
    acctStatus("删除中…");
    fetch("/api/accounts/" + encodeURIComponent(addr), { method: "DELETE" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok !== false) {
          applyAccounts(d);
          acctStatus(d.purged ? "已移除：该地址无人持有，历史数据已彻底清除。"
                              : "已移除你的地址簿；该地址还有其他用户持有，数据继续保留。");
        } else acctStatus((d && d.error) || "删除失败", true);
      })
      .catch(function (e) { acctStatus("删除失败：" + e.message, true); });
  }

  function syncAccounts(addr, label) {
    acctStatus((addr ? "同步「" + (label || shortAddr(addr)) + "」" : "同步全部账户") + "中…");
    fetch("/api/accounts/sync", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(addr ? { address: addr } : {})
    })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d && d.ok !== false) {
        applyAccounts(d);
        if (d.queued != null) {
          acctStatus(d.message || ("已加入同步队列 " + d.queued + " 个任务。"));
        } else {
          acctStatus("新增成交 " + (d.added_fills || 0) + " 笔、资金费 " + (d.added_funding || 0) +
            " 条" + (d.errors ? "，失败 " + d.errors + " 个账户" : "") + "。");
        }
      } else {
        acctStatus((d && d.error) || "同步失败", true);
      }
    })
    .catch(function (e) { acctStatus("同步失败：" + e.message, true); });
  }

  function bindBookPanel() {
    var btn = $("bookBtn"), panel = $("bookPanel");
    if (!btn || !panel) return;
    btn.addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      panel.open = !panel.hidden;
      if (!panel.hidden && !panel.dataset.loaded) {
        panel.dataset.loaded = "1";
        loadAccounts();
      }
    });
    $("acctAdd").addEventListener("click", addAccount);
    $("acctReload").addEventListener("click", function () { loadAccounts(); });
    $("acctSyncAll").addEventListener("click", function () { syncAccounts(null, null); });
    $("acctAddr").addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); addAccount(); }
    });
    $("acctList").addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("button[data-act]") : null;
      if (!b) return;
      var row = b.closest(".acct-row");
      if (!row) return;
      var addr = row.getAttribute("data-address");
      var label = row.getAttribute("data-label") || "";
      if (b.getAttribute("data-act") === "sync") syncAccounts(addr, label);
      else removeAccount(addr, label);
    });
  }

  /* ---------------- 事件 ---------------- */

  function bootFromUrl() {
    var qs = new URLSearchParams(location.search);
    var addrs = qs.getAll("address");
    if (qs.get("addresses")) {
      qs.get("addresses").split(",").forEach(function (a) { if (a.trim()) addrs.push(a.trim()); });
    }
    if (qs.get("since")) $("since").value = qs.get("since");
    if (addrs.length) {
      $("addr").value = addrs.join(" ");
    }
    if (addrs.length) { onQuery(); return; }
    if (cfg.autoload && cfg.accounts && cfg.accounts.length) {
      var all = cfg.accounts.map(function (a) {
        return (a.label ? a.label + "=" : "") + a.address;
      });
      $("addr").value = all.join(" ");
      onQuery(null, false);   // 打开首页走缓存，避免每次刷新都重新抓全量
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindBook();
    bindBookPanel();
    bindMailPanel();
    bindSettingsPanel();
    $("query").addEventListener("submit", onQuery);
    $("homeBtn").addEventListener("click", onHome);
    $("brandHome").addEventListener("click", onHome);
    bootFromUrl();
  });

  // 便于快照导出/自检：tools/snapshot.js 直接调用 render()，与浏览器走同一套渲染代码
  window.HLApp = { render: render, dts: dts, shortAddr: shortAddr, state: state };
})();
