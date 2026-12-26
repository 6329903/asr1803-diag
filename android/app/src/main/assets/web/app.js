(function () {
  "use strict";

  var STATUS_TEXT = {
    pass: "正常",
    warn: "注意",
    info: "提示",
    fail: "异常",
    unknown: "未知"
  };

  var SUMMARY_FIELDS = [
    "field-operator",
    "field-band",
    "field-signal",
    "field-battery",
    "field-sim",
    "field-imei",
    "field-sn",
    "field-iccid"
  ];

  var DEFAULT_TIMEOUT_MS = 30000;
  var SELF_CHECK_TIMEOUT_MS = 90000;
  var CALLBACK_SEQ = 0;
  var pending = Object.create(null);

  var state = {
    settings: null,
    autoChecked: false,
    checking: false
  };

  // -- native bridge ---------------------------------------------------

  // The native side calls this with a JSON string; never eval it.
  window.onNativeResult = function (id, payloadJson) {
    var entry = pending[id];
    if (!entry) {
      return;
    }
    delete pending[id];
    var data;
    try {
      data = JSON.parse(payloadJson);
    } catch (error) {
      entry.reject(new Error("返回数据无法解析"));
      return;
    }
    entry.resolve(data);
  };

  function native(method, args, timeoutMs) {
    return new Promise(function (resolve, reject) {
      var bridge = window.AsrBridge;
      if (!bridge || typeof bridge[method] !== "function") {
        reject(new Error("原生接口不可用，请重启应用"));
        return;
      }
      CALLBACK_SEQ += 1;
      var id = "cb-" + CALLBACK_SEQ;
      var timer = window.setTimeout(function () {
        if (pending[id]) {
          delete pending[id];
          reject(new Error("操作超时，请重试"));
        }
      }, timeoutMs || DEFAULT_TIMEOUT_MS);
      pending[id] = {
        resolve: function (data) {
          window.clearTimeout(timer);
          resolve(data);
        },
        reject: function (error) {
          window.clearTimeout(timer);
          reject(error);
        }
      };
      try {
        if (args === undefined || args === null) {
          bridge[method](id);
        } else {
          bridge[method](args, id);
        }
      } catch (error) {
        delete pending[id];
        window.clearTimeout(timer);
        reject(error);
      }
    });
  }

  // -- DOM helpers -----------------------------------------------------

  function byId(id) {
    return document.getElementById(id);
  }

  function setText(id, text) {
    var node = byId(id);
    if (!node) {
      return;
    }
    node.textContent = text === null || text === undefined ? "" : String(text);
  }

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function statusKey(status) {
    return STATUS_TEXT[status] ? status : "unknown";
  }

  function statusBadge(node, status) {
    var key = statusKey(status);
    node.className = "badge badge-" + key;
    node.textContent = STATUS_TEXT[key];
  }

  function failureMessage(data) {
    if (data && data.notConnected) {
      return "请先连接随身 WiFi 的 Wi-Fi";
    }
    if (data && data.error) {
      return String(data.error);
    }
    return "操作失败，请重试";
  }

  function deviceValue(value) {
    if (value === null || value === undefined || value === "") {
      return "未读取到";
    }
    return String(value);
  }

  // -- device summary --------------------------------------------------

  function initAppearance() {
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    const picker = document.getElementById("appearance");
    const buttons = picker.querySelectorAll("button");
    let choice = "auto";
    try {
      const saved = sessionStorage.getItem("asr1803.theme");
      if (saved === "light" || saved === "dark") choice = saved;
    } catch (error) { /* Storage is optional in a WebView. */ }

    function apply() {
      const theme = choice === "auto" ? (system.matches ? "dark" : "light") : choice;
      document.documentElement.dataset.theme = theme;
      picker.dataset.mode = choice;
      buttons.forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.mode === choice));
      });
    }
    buttons.forEach((button) => {
      button.addEventListener("click", () => {
        choice = button.dataset.mode;
        try {
          sessionStorage.setItem("asr1803.theme", choice);
        } catch (error) { /* Keep the in-memory choice. */ }
        apply();
      });
    });
    if (system.addEventListener) system.addEventListener("change", apply);
    else if (system.addListener) system.addListener(apply);
    apply();
  }

  let previousDevice = "";
  let previousSignal = null;

  function updateDelta(device, dbm) {
    const delta = document.getElementById("signalDelta");
    const key = device && (device.imei || device.sn);
    if (!key || key !== previousDevice || !Number.isFinite(dbm)) {
      delta.hidden = true;
    } else if (Number.isFinite(previousSignal) && previousSignal !== dbm) {
      const diff = dbm - previousSignal;
      delta.textContent = "较上次 " + (diff > 0 ? "+" : "−") + Math.abs(diff) + " dB";
      delta.hidden = false;
    } else {
      delta.hidden = true;
    }
    previousDevice = key;
    previousSignal = dbm;
  }

  // A fixed display scale, independent of the shared diagnostic thresholds.
  function updateMeter(device) {
    const dbm = device && device.signal_dbm;
    updateDelta(device, dbm);
    const battery = device && device.battery_percent;
    const valid = Number.isFinite(dbm);
    const charged = Number.isFinite(battery) && battery >= 0 && battery <= 100;
    const minDbm = -120;
    const maxDbm = -50;
    const level = valid
      ? Math.max(0, Math.min(100, (dbm - minDbm) * 100 / (maxDbm - minDbm)))
      : 0;
    const pointer = document.getElementById("pointer");
    pointer.setAttribute("visibility", valid ? "visible" : "hidden");
    pointer.setAttribute("transform", "rotate(" + (level * 2.2 - 110) + ")");
    document.getElementById("level").setAttribute("visibility", level ? "visible" : "hidden");
    document.getElementById("level").setAttribute("stroke-dashoffset", 100 - level);
    document.getElementById("power").setAttribute("width", charged ? battery * 2 : 0);
    showReading("field-signal", valid ? String(dbm) : "—");
    showReading("field-battery", charged ? battery + "%" : "—");
  }

  function showReading(id, value) {
    const node = document.getElementById(id);
    if (node.textContent === value) return;
    const rising = parseFloat(value) > parseFloat(node.textContent);
    node.textContent = value;
    // Keep the measured value exact. Only animate the changed glyphs.
    if (node.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      node.animate([
        { opacity: 0.4, transform: rising ? "translateY(8px)" : "translateY(-8px)" },
        { opacity: 1, transform: "translateY(0)" }
      ], { duration: 340, easing: "cubic-bezier(.22,.78,.23,1)" });
    }
  }

  var summaryRequest = 0;
  var reportGeneration = 0;

  function clearSummaryFields() {
    reportGeneration += 1;
    byId("result").hidden = true;
    setText("selfcheck-progress", "设备信息已失效，请连接后重新自检。");
    updateMeter(null);
    for (var i = 0; i < SUMMARY_FIELDS.length; i += 1) {
      setText(SUMMARY_FIELDS[i], "—");
    }
  }

  function hideConnectivity() {
    var chip = byId("connectivity-chip");
    chip.hidden = true;
    chip.className = "chip";
    chip.textContent = "";
  }

  function renderSummary(data) {
    var badge = byId("summary-status");
    if (!data || data.ok !== true) {
      badge.className = "badge badge-warn";
      badge.textContent = data && data.notConnected ? "未连接" : "未识别";
      setText("summary-hint", failureMessage(data));
      clearSummaryFields();
      hideConnectivity();
      return false;
    }

    var device = data.device || {};
    badge.className = "badge badge-pass";
    badge.textContent = "已连接";
    setText("summary-hint", "");
    setText("field-operator", deviceValue(device.operator));
    setText("field-band", deviceValue(device.band));
    updateMeter(device);
    setText("field-sim",
      device.sim_slot === 1 || device.sim_slot === 2
        ? "SIM 卡 " + device.sim_slot
        : "卡槽未知");
    setText("field-imei", deviceValue(device.imei));
    setText("field-sn", deviceValue(device.sn));
    setText("field-iccid", deviceValue(device.iccid));

    probeConnectivity();
    if (!state.autoChecked) {
      state.autoChecked = true;
      runSelfCheck(true);
    }
    return true;
  }

  function loadSummary() {
    var request = ++summaryRequest;
    var badge = byId("summary-status");
    badge.className = "badge badge-info";
    badge.textContent = "读取中";
    setText("summary-hint", "正在读取设备概览…");
    var refresh = byId("summary-refresh");
    refresh.disabled = true;
    return native("getDeviceSummary").then(function (data) {
      if (request === summaryRequest) renderSummary(data);
    }).catch(function (error) {
      if (request !== summaryRequest) return;
      badge.className = "badge badge-warn";
      badge.textContent = "读取失败";
      setText("summary-hint", error.message || "读取设备概览失败");
      clearSummaryFields();
      hideConnectivity();
    }).then(function () {
      if (request === summaryRequest) refresh.disabled = false;
    });
  }

  // -- connectivity ----------------------------------------------------

  function probeConnectivity() {
    var request = summaryRequest;
    var chip = byId("connectivity-chip");
    if (!state.settings || state.settings.connectivityEnabled !== true) {
      hideConnectivity();
      return;
    }
    chip.hidden = false;
    chip.className = "chip";
    chip.textContent = "联网连通性：探测中…";
    native("probeConnectivity").then(function (data) {
      if (request !== summaryRequest) return;
      if (!data || data.ok !== true) {
        chip.className = "chip chip-warn";
        chip.textContent = "联网连通性：" + failureMessage(data);
        return;
      }
      var result = data.result || {};
      if (result.ok === true) {
        chip.className = "chip chip-pass";
        chip.textContent = "联网连通性：连通（" + result.ms + " ms）";
      } else {
        chip.className = "chip chip-warn";
        // The native probe already reports the shared Chinese reason text
        // (超时 / 连接被拒绝 / 网络不可达 / 探测失败); pass it through.
        chip.textContent = "联网连通性：探测失败（"
          + String(result.reason || "失败")
          + "，" + result.ms + " ms）";
      }
    }).catch(function (error) {
      if (request !== summaryRequest) return;
      chip.className = "chip chip-warn";
      chip.textContent = "联网连通性：" + (error.message || "探测失败");
    });
  }

  // -- self-check ------------------------------------------------------

  function renderItem(item) {
    var key = statusKey(item.status);
    var row = element("article", "check-item status-" + key);
    var head = element("div", "check-head");
    head.appendChild(element("span", "check-label", item.label || item.id || "检查项"));
    var badge = element("span", "badge badge-" + key, STATUS_TEXT[key]);
    head.appendChild(badge);
    row.appendChild(head);
    row.appendChild(element("p", "check-value", item.value || "—"));
    if (item.next_action) {
      row.appendChild(element("p", "check-next", item.next_action));
    }
    return row;
  }

  function renderResult(result) {
    var card = byId("result");
    card.hidden = false;
    statusBadge(byId("result-status"), result.status);
    setText("result-summary", result.summary || "自检已完成");
    var checked = new Date(result.checked_at);
    var time = isNaN(checked.getTime()) ? result.checked_at : checked.toLocaleString("zh-CN", { hour12: false });
    setText("result-time", result.checked_at ? "检测时间：" + time : "");

    var list = byId("result-items");
    clearChildren(list);
    var items = Array.isArray(result.items) ? result.items : [];
    for (var i = 0; i < items.length; i += 1) {
      list.appendChild(renderItem(items[i]));
    }
    byId("report-details").querySelector("summary").textContent = "检测明细 · " + items.length + " 项";
    if (items.length === 0) {
      list.appendChild(element("p", "hint", "没有可显示的检查项。"));
    }
  }

  function runSelfCheck(auto) {
    if (state.checking) {
      return;
    }
    var generation = reportGeneration;
    state.checking = true;
    var button = byId("selfcheck-button");
    button.disabled = true;
    byId("result").hidden = true;
    button.textContent = "自检中…";
    setText("selfcheck-progress",
      auto ? "已读取设备，正在自动自检…" : "正在读取设备状态与配置…");

    native("runSelfCheck", undefined, SELF_CHECK_TIMEOUT_MS).then(function (data) {
      if (generation !== reportGeneration) return;
      if (!data || data.ok === false) {
        setText("selfcheck-progress", failureMessage(data));
        return;
      }
      setText("selfcheck-progress", "");
      renderResult(data);
    }).catch(function (error) {
      if (generation !== reportGeneration) return;
      setText("selfcheck-progress", error.message || "自检失败，请重试");
    }).then(function () {
      state.checking = false;
      button.textContent = "开始自检";
      button.disabled = false;
    });
  }

  // -- update ----------------------------------------------------------

  var updateUrl = "";

  function isGithubUrl(value) {
    if (typeof value !== "string" || !value) {
      return false;
    }
    try {
      var parsed = new URL(value);
      return parsed.protocol === "https:" && parsed.hostname === "github.com";
    } catch (error) {
      return false;
    }
  }

  function versionLabel(value) {
    if (!value) {
      return "—";
    }
    var text = String(value);
    return /^[vV]/.test(text) ? text : "v" + text;
  }

  function renderUpdate(data) {
    var resultBox = byId("update-result");
    var openButton = byId("update-open-button");
    var installButton = byId("update-install-button");
    var assetsList = byId("update-assets");
    var notesBox = byId("update-notes-details");
    updateUrl = "";
    resultBox.hidden = true;
    openButton.hidden = true;
    installButton.hidden = true;
    installButton.disabled = false;
    installButton.textContent = "下载并安装更新";
    assetsList.hidden = true;
    clearChildren(assetsList);
    notesBox.hidden = true;
    setText("update-notes", "");
    setText("update-detail", "");

    if (data && data.current) {
      setText("update-current", "v" + String(data.current));
    }
    if (!data || data.configured === false || data.ok !== true) {
      setText("update-status", data && data.configured === false
        ? "未配置更新来源，无法检查更新。"
        : "检查更新未完成：" + failureMessage(data));
      return;
    }
    setText("update-status", "");
    resultBox.hidden = false;
    var current = versionLabel(data.current);
    var latest = versionLabel(data.latest);
    var canAuto = data.hasUpdate === true && data.installable === true
      && data.asset && isGithubUrl(data.asset.url);
    setText("update-detail",
      data.hasUpdate === true
        ? "发现新版本 " + latest + "（当前 " + current + "）"
          + (canAuto ? "，正在自动下载更新…" : "。")
        : (data.latest
            ? "当前已是最新版本（当前 " + current + "，最新 " + latest + "）。"
            : "当前已是最新版本（当前 " + current + "）。"));
    if (data.hasUpdate === true) {
      if (isGithubUrl(data.url)) {
        updateUrl = data.url;
        openButton.hidden = false;
      }
      if (data.installable === true && data.asset
          && isGithubUrl(data.asset.url)) {
        installButton.hidden = false;
      }
      var assets = Array.isArray(data.assets) ? data.assets : [];
      var added = 0;
      for (var i = 0; i < assets.length; i += 1) {
        var asset = assets[i];
        if (!asset || !isGithubUrl(asset.url)
            || typeof asset.name !== "string" || !asset.name) {
          continue;
        }
        (function (url, name) {
          var item = element("li");
          var button = element("button", "", name);
          button.type = "button";
          button.addEventListener("click", function () {
            openUpdateUrl(url);
          });
          item.appendChild(button);
          assetsList.appendChild(item);
        }(asset.url, asset.name));
        added += 1;
      }
      if (added > 0) {
        assetsList.hidden = false;
      }
    }
    if (typeof data.notes === "string" && data.notes.trim()) {
      setText("update-notes", data.notes);
      notesBox.hidden = false;
    }
  }

  function loadAppVersion() {
    native("getAppVersion").then(function (data) {
      if (data && data.ok === true && data.version) {
        setText("update-current", "v" + String(data.version));
      }
    }).catch(function () {
      /* the version label is informational only */
    });
  }

  function checkUpdate() {
    var button = byId("update-check-button");
    button.disabled = true;
    byId("update-result").hidden = true;
    setText("update-status", "正在检查更新…");
    native("checkUpdate", undefined, 20000).then(function (data) {
      renderUpdate(data);
      if (data && data.ok === true && data.hasUpdate === true
          && data.installable === true && data.asset
          && isGithubUrl(data.asset.url)) {
        // Newer version detected: download and hand it to the installer.
        return installUpdate();
      }
    }).catch(function (error) {
      setText("update-status", error.message || "检查更新失败，请重试");
    }).then(function () {
      button.disabled = false;
    });
  }

  function openUpdateUrl(url) {
    if (!isGithubUrl(url)) {
      return;
    }
    native("openUpdatePage", url).then(function (data) {
      if (!data || data.ok !== true) {
        setText("update-status", failureMessage(data));
      }
    }).catch(function (error) {
      setText("update-status", error.message || "无法打开发布页");
    });
  }

  function openUpdatePage() {
    openUpdateUrl(updateUrl);
  }

  function installUpdate() {
    var button = byId("update-install-button");
    button.disabled = true;
    button.textContent = "下载中…";
    setText("update-status", "正在下载更新包并校验…");
    return native("downloadAndInstallUpdate", undefined, 180000).then(function (data) {
      if (!data || data.ok !== true) {
        setText("update-status", failureMessage(data));
        return;
      }
      setText("update-status",
        data.message || "更新包已下载，请在系统安装界面确认安装");
    }).catch(function (error) {
      setText("update-status", error.message || "下载更新包失败，请重试");
    }).then(function () {
      button.disabled = false;
      button.textContent = "下载并安装更新";
    });
  }

  // -- settings --------------------------------------------------------

  function fillSettings(settings) {
    byId("settings-address").value = settings.deviceAddress;
    byId("settings-connectivity").checked = settings.connectivityEnabled === true;
  }

  function openSettings() {
    var settings = state.settings || {
      deviceAddress: "192.168.1.1",
      connectivityEnabled: false
    };
    fillSettings(settings);
    setText("settings-message", "");
    document.querySelector(".page").inert = true;
    byId("settings-sheet").hidden = false;
    byId("settings-address").focus();
  }

  function closeSettings() {
    byId("settings-sheet").hidden = true;
    document.querySelector(".page").inert = false;
    byId("settings-open").focus();
    setText("settings-message", "");
  }

  function loadSettings() {
    return native("getSettings").then(function (data) {
      if (data && data.ok === true && data.settings) {
        state.settings = data.settings;
      }
    }).catch(function () {
      state.settings = null;
    });
  }

  function saveSettings() {
    var address = byId("settings-address").value.trim();
    var connectivity = byId("settings-connectivity").checked === true;
    var save = byId("settings-save");
    save.disabled = true;
    setText("settings-message", "");
    var payload = JSON.stringify({
      deviceAddress: address,
      connectivityEnabled: connectivity
    });
    native("saveSettings", payload).then(function (data) {
      if (!data || data.ok !== true) {
        setText("settings-message", failureMessage(data));
        return;
      }
      if (!state.settings || state.settings.deviceAddress !== data.settings.deviceAddress) {
        clearSummaryFields();
        hideConnectivity();
      }
      state.settings = data.settings;
      closeSettings();
      loadSummary();
    }).catch(function (error) {
      setText("settings-message", error.message || "保存失败，请重试");
    }).then(function () {
      save.disabled = false;
    });
  }

  // -- wiring ----------------------------------------------------------

  function bindEvents() {
    byId("settings-open").addEventListener("click", openSettings);
    byId("settings-close").addEventListener("click", closeSettings);
    byId("settings-cancel").addEventListener("click", closeSettings);
    byId("settings-save").addEventListener("click", saveSettings);
    byId("settings-sheet").addEventListener("click", function (event) {
      if (event.target === byId("settings-sheet")) {
        closeSettings();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !byId("settings-sheet").hidden) {
        closeSettings();
      }
    });
    byId("summary-refresh").addEventListener("click", loadSummary);
    byId("selfcheck-button").addEventListener("click", function () {
      runSelfCheck(false);
    });
    byId("update-check-button").addEventListener("click", checkUpdate);
    byId("update-open-button").addEventListener("click", openUpdatePage);
    byId("update-install-button").addEventListener("click", installUpdate);
  }

  function init() {
    initAppearance();
    bindEvents();
    loadAppVersion();
    loadSettings().then(loadSummary);
  }

  document.addEventListener("DOMContentLoaded", init);
}());
