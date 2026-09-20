/**
 * trade-ai dashboard pane.
 *
 * Contract (web/src/plugins/registry.ts): a bundle calls
 * window.__HERMES_PLUGINS__.register(name, Component) with a React component,
 * and gets React + helpers from window.__HERMES_PLUGIN_SDK__ so it never
 * bundles its own copy.
 *
 * The pane shows live account/gate state from the desk and embeds the desk's
 * own GUI, so there is exactly one trading UI to keep correct.
 */
(function () {
  "use strict";
  var SDK = window.__HERMES_PLUGIN_SDK__;
  var REG = window.__HERMES_PLUGINS__;
  if (!SDK || !REG) return;

  var React = SDK.React;
  var h = React.createElement;
  var useState = SDK.hooks.useState;
  var useEffect = SDK.hooks.useEffect;
  var useCallback = SDK.hooks.useCallback;
  var fetchJSON = SDK.fetchJSON;

  var API = "/api/plugins/trade-ai";

  function money(v) {
    if (v == null) return "—";
    return (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 2 });
  }

  function Chip(props) {
    return h("span", {
      style: {
        padding: "2px 8px", borderRadius: 4, fontSize: 11, fontWeight: 700,
        letterSpacing: ".4px", background: props.bg, color: props.fg,
        border: "1px solid " + props.fg + "55",
      },
    }, props.text);
  }

  function TradeAIPane() {
    var st = useState(null), data = st[0], setData = st[1];
    var bs = useState(false), busy = bs[0], setBusy = bs[1];

    var load = useCallback(function () {
      fetchJSON(API + "/status")
        .then(setData)
        .catch(function (e) { setData({ up: false, error: String(e) }); });
    }, []);

    useEffect(function () {
      load();
      var t = setInterval(load, 15000);
      return function () { clearInterval(t); };
    }, [load]);

    var start = useCallback(function () {
      setBusy(true);
      fetchJSON(API + "/start", { method: "POST" })
        .then(function () { setTimeout(function () { setBusy(false); load(); }, 1500); })
        .catch(function () { setBusy(false); });
    }, [load]);

    if (!data) {
      return h("div", { style: { padding: 24, opacity: 0.6, font: "13px system-ui" } },
        "Loading trading desk…");
    }

    var bar = [h("span", {
      key: "dot",
      style: { fontWeight: 600, color: data.up ? "#3fb950" : "#8b949e" },
    }, data.up ? "● desk running" : "○ desk stopped")];

    if (data.up) {
      bar.push(h(Chip, {
        key: "mode", text: String(data.mode || "").toUpperCase(),
        bg: data.mode === "live" ? "#f8514922" : "#1f6feb22",
        fg: data.mode === "live" ? "#f85149" : "#58a6ff",
      }));
      bar.push(h(Chip, {
        key: "gate",
        text: data.live_armed ? "LIVE ARMED" : data.paper_open ? "PAPER OPEN" : "GATES SHUT",
        bg: data.live_armed ? "#f8514922" : data.paper_open ? "#3fb95022" : "#6e768122",
        fg: data.live_armed ? "#f85149" : data.paper_open ? "#3fb950" : "#8b949e",
      }));
      if (data.equity != null) {
        bar.push(h("span", {
          key: "eq",
          style: { marginLeft: "auto", fontFamily: "ui-monospace,monospace", fontSize: 13 },
        }, money(data.equity)));
      }
      if (data.day_pl != null) {
        bar.push(h("span", {
          key: "pl",
          style: {
            fontFamily: "ui-monospace,monospace", fontSize: 13,
            color: data.day_pl >= 0 ? "#3fb950" : "#f85149",
          },
        }, (data.day_pl >= 0 ? "+" : "") + Number(data.day_pl).toFixed(2)));
      }
    } else {
      bar.push(h("button", {
        key: "start", onClick: start, disabled: busy,
        style: {
          marginLeft: "auto", padding: "5px 14px", borderRadius: 6,
          cursor: busy ? "default" : "pointer", background: "#1f6feb",
          color: "#fff", border: "none", fontWeight: 600, opacity: busy ? 0.6 : 1,
        },
      }, busy ? "starting…" : "Start desk"));
    }

    var body = data.up
      ? h("iframe", {
          key: "frame", src: data.url, title: "Alpaca Options Desk",
          style: { flex: "1 1 auto", width: "100%", border: 0, minHeight: 560 },
        })
      : h("div", {
          key: "msg",
          style: { padding: 40, textAlign: "center", color: "#8b949e", font: "14px system-ui" },
        }, [
          h("div", { key: "a" }, "The trading desk is not running."),
          h("div", {
            key: "b",
            style: { marginTop: 14, fontFamily: "ui-monospace,monospace", fontSize: 12 },
          }, "hermes trade.ai serve"),
          data.error
            ? h("div", { key: "c", style: { marginTop: 14, color: "#f85149", fontSize: 12 } },
                String(data.error))
            : null,
        ]);

    return h("div", {
      style: { display: "flex", flexDirection: "column", height: "100%", minHeight: 620 },
    }, [
      h("div", {
        key: "bar",
        style: {
          display: "flex", alignItems: "center", gap: 12, padding: "8px 14px",
          borderBottom: "1px solid #2a313c", font: "13px system-ui", flex: "0 0 auto",
        },
      }, bar),
      body,
    ]);
  }

  REG.register("trade-ai", TradeAIPane);
})();
