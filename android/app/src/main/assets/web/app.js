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

  function clearSummaryFields() {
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
    setText("summary-hint", "已读取设备概览，仅在本机显示。");
    setText("field-operator", deviceValue(device.operator));
    setText("field-band", deviceValue(device.band));
    setText("field-signal",
      device.signal_dbm === null || device.signal_dbm === undefined
        ? "未提供"
        : device.signal_dbm + " dBm");
    setText("field-battery",
      device.battery_percent === null || device.battery_percent === undefined
        ? "未提供"
        : device.battery_percent + "%");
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
    var badge = byId("summary-status");
    badge.className = "badge badge-info";
    badge.textContent = "读取中";
    setText("summary-hint", "正在读取设备概览…");
    return native("getDeviceSummary").then(function (data) {
      renderSummary(data);
    }).catch(function (error) {
      badge.className = "badge badge-warn";
      badge.textContent = "读取失败";
      setText("summary-hint", error.message || "读取设备概览失败");
      clearSummaryFields();
      hideConnectivity();
    });
  }

  // -- connectivity ----------------------------------------------------

  function probeConnectivity() {
    var chip = byId("connectivity-chip");
    if (!state.settings || state.settings.connectivityEnabled !== true) {
      hideConnectivity();
      return;
    }
    chip.hidden = false;
    chip.className = "chip";
    chip.textContent = "联网连通性：探测中…";
    native("probeConnectivity").then(function (data) {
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
    setText("result-time", result.checked_at ? "检测时间：" + result.checked_at : "");

    var list = byId("result-items");
    clearChildren(list);
    var items = Array.isArray(result.items) ? result.items : [];
    for (var i = 0; i < items.length; i += 1) {
      list.appendChild(renderItem(items[i]));
    }
    if (items.length === 0) {
      list.appendChild(element("p", "hint", "没有可显示的检查项。"));
    }
  }

  function runSelfCheck(auto) {
    if (state.checking) {
      return;
    }
    state.checking = true;
    var button = byId("selfcheck-button");
    button.disabled = true;
    byId("result").hidden = true;
    setText("selfcheck-progress",
      auto ? "已读取设备，正在自动自检…" : "正在读取设备状态与配置…");

    native("runSelfCheck", undefined, SELF_CHECK_TIMEOUT_MS).then(function (data) {
      if (!data || data.ok === false) {
        setText("selfcheck-progress", failureMessage(data));
        return;
      }
      setText("selfcheck-progress", "");
      renderResult(data);
    }).catch(function (error) {
      setText("selfcheck-progress", error.message || "自检失败，请重试");
    }).then(function () {
      state.checking = false;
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

    if (!data || typeof data !== "object") {
      setText("update-status", "当前已是最新版本");
      return;
    }
    if (data.current) {
      setText("update-current", "v" + String(data.current));
    }
    if (data.configured === false) {
      setText("update-status", "当前已是最新版本");
      return;
    }
    if (data.ok !== true) {
      var error = data.error || "";
      var noRelease = !error || error.indexOf("404") >= 0
        || error.indexOf("未找到发布版本") >= 0;
      setText("update-status",
        noRelease
          ? "当前已是最新版本"
          : "当前已是最新版本（检查更新未完成：" + error + "）");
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
        installUpdate();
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
    native("downloadAndInstallUpdate", undefined, 180000).then(function (data) {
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
    byId("settings-sheet").hidden = false;
    byId("settings-address").focus();
  }

  function closeSettings() {
    byId("settings-sheet").hidden = true;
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
    bindEvents();
    loadAppVersion();
    loadSettings().then(loadSummary);
  }

  document.addEventListener("DOMContentLoaded", init);
}());
