"use strict";

/*
 * Local-only UI for the ASR 1803 diagnostic tool.
 *
 * Security rules (design §9.3):
 * - the per-launch token is read once from the URL fragment, kept in
 *   sessionStorage and sent as X-Local-Token on every /api request;
 * - device strings are rendered as DOM text nodes via textContent, never as
 *   markup;
 * - every request targets a relative path on the loopback origin.
 */

(function () {
  const TOKEN_KEY = "asr1803.local-token";
  const THEME_KEY = "asr1803.theme";
  const SELFCHECK_TIMEOUT_MS = 120000;
  const OVERVIEW_POLL_MS = 5000;
  // The serial poll needs ~4.7 s (four bounded AT waits plus settle); re-read
  // the cache-only overview shortly after triggering it so the card updates.
  const PCC_REFRESH_DELAY_MS = 5000;
  const DRIVER_POLL_MS = 2000;
  const DEVICE_PLACEHOLDER = "http://192.168.1.1";
  const DRIVER_STATUS_LABELS = {
    ready: "已就绪",
    installed: "已安装",
    missing: "未安装",
    unsupported: "仅支持 Windows",
  };
  const DRIVER_RESULT_LABELS = {
    OK: "安装成功",
    REBOOT_REQUIRED: "需要重启",
    ELEVATION_DENIED: "已取消授权",
    MANUAL: "自动安装未成功",
    TIMEOUT: "等待结果超时",
  };
  const STATUS_LABELS = {
    pass: "通过",
    info: "良好",
    warn: "注意",
    fail: "异常",
    unknown: "未知",
  };
  const SELFCHECK_STEPS = [
    "读取设备状态",
    "校验身份信息",
    "检查限速与上报配置",
    "连通性探测（仅开启时）",
  ];

  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  }

  const dom = {};
  let progressTimer = null;
  let toastTimer = null;
  let overviewTimer = null;
  let pccRefreshTimer = null;
  let driverPollTimer = null;
  let updateUrl = "";
  let updatePollTimer = null;
  let lastSettingsBase = "";

  function storageGet(key) {
    try {
      return sessionStorage.getItem(key);
    } catch (error) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      sessionStorage.setItem(key, value);
    } catch (error) {
      /* storage can be unavailable; the page still works for this view */
    }
  }

  function takeTokenFromHash() {
    const fragment = location.hash.startsWith("#")
      ? location.hash.slice(1)
      : "";
    if (!fragment) {
      return;
    }
    let token = "";
    try {
      token = new URLSearchParams(fragment).get("token") || "";
    } catch (error) {
      token = "";
    }
    if (token) {
      storageSet(TOKEN_KEY, token);
    }
    history.replaceState(null, "", location.pathname + location.search);
  }

  function getToken() {
    return storageGet(TOKEN_KEY) || "";
  }

  async function api(path, options) {
    const settings = options || {};
    const headers = Object.assign(
      { Accept: "application/json" },
      settings.headers || {}
    );
    const token = getToken();
    if (token) {
      headers["X-Local-Token"] = token;
    }
    let body = settings.body;
    if (settings.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(settings.json);
    }
    const controller = new AbortController();
    const timer = setTimeout(
      () => controller.abort(),
      settings.timeout || 20000
    );
    let response;
    try {
      response = await fetch(path, {
        method: settings.method || "GET",
        headers: headers,
        body: body,
        cache: "no-store",
        keepalive: settings.keepalive === true,
        signal: controller.signal,
      });
    } catch (error) {
      if (error && error.name === "AbortError") {
        throw new ApiError("请求超时，请稍后重试。", 0);
      }
      throw new ApiError("无法连接本地服务，请重新打开程序页面。", 0);
    } finally {
      clearTimeout(timer);
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const message =
        data && typeof data.error === "string"
          ? data.error
          : "请求失败（HTTP " + response.status + "）。";
      throw new ApiError(message, response.status);
    }
    return data;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function textOr(value, fallback) {
    if (value === undefined || value === null) {
      return fallback;
    }
    const text = String(value).trim();
    return text ? text : fallback;
  }

  function safeStatus(status) {
    return Object.prototype.hasOwnProperty.call(STATUS_LABELS, status)
      ? status
      : "unknown";
  }

  function statusLabel(status) {
    return STATUS_LABELS[safeStatus(status)];
  }

  function describeError(error) {
    if (error && error.status === 401) {
      return "本地令牌无效，请从程序重新打开的页面进入。";
    }
    if (error && typeof error.message === "string" && error.message) {
      return error.message;
    }
    return "操作失败，请稍后重试。";
  }

  // -- toast ----------------------------------------------------------
  function showToast(message, tone) {
    dom.toast.textContent = message;
    dom.toast.className =
      "toast" + (tone ? " is-" + tone : "");
    dom.toast.hidden = false;
    if (toastTimer !== null) {
      clearTimeout(toastTimer);
    }
    toastTimer = setTimeout(() => {
      dom.toast.hidden = true;
      toastTimer = null;
    }, 4200);
  }

  // -- theme ----------------------------------------------------------
  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const dark = theme === "dark";
    dom.themeBtn.textContent = dark ? "浅色" : "深色";
    dom.themeBtn.setAttribute("aria-pressed", dark ? "true" : "false");
  }

  function initTheme() {
    let theme = storageGet(THEME_KEY);
    if (theme !== "dark" && theme !== "light") {
      const prefersDark =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-color-scheme: dark)").matches;
      theme = prefersDark ? "dark" : "light";
    }
    applyTheme(theme);
  }

  function toggleTheme() {
    const next =
      document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    storageSet(THEME_KEY, next);
    applyTheme(next);
  }

  // -- device overview ------------------------------------------------
  function emptyDeviceMessage(message) {
    dom.deviceSummary.textContent = "";
    dom.deviceSummary.appendChild(el("p", "empty", message));
    dom.deviceSummary.appendChild(
      el(
        "p",
        "empty-hint",
        "请确认已连接设备，并检查设置中的设备地址是否为默认值。"
      )
    );
  }

  function renderDevice(device) {
    if (!device || typeof device !== "object") {
      emptyDeviceMessage("尚未读取设备信息。请先连接设备，然后点击「刷新设备」。");
      return;
    }
    const signal = Number.isFinite(device.signal_dbm)
      ? device.signal_dbm + " dBm"
      : "未读取";
    const battery =
      Number.isFinite(device.battery_percent) &&
      device.battery_percent >= 0 &&
      device.battery_percent <= 100
        ? device.battery_percent + "%"
        : "未读取";
    const sim =
      device.sim_slot === 1 || device.sim_slot === 2
        ? "SIM 卡 " + device.sim_slot
        : "未知";

    const metrics = [
      ["运营商", textOr(device.operator, "未读取"), !device.operator],
      ["频段", textOr(device.band, "未读取"), !device.band],
      ["信号", signal, !Number.isFinite(device.signal_dbm)],
      ["电量", battery, !Number.isFinite(device.battery_percent)],
      ["SIM 卡", sim, !(device.sim_slot === 1 || device.sim_slot === 2)],
      ["IMEI", textOr(device.imei, "未读取"), !device.imei],
      ["SN", textOr(device.sn, "未读取"), !device.sn],
      ["ICCID", textOr(device.iccid, "未读取"), !device.iccid],
    ];
    // USB 连接时刷新设备会顺带读取 PCC/QCI，把结果展示在设备信息里。
    const pcc = device.pcc && typeof device.pcc === "object" ? device.pcc : null;
    if (pcc && pcc.ok === true) {
      metrics.push(
        ["QCI", Number.isInteger(pcc.qci) ? pcc.qci : "未读取", !Number.isInteger(pcc.qci)],
        ["下行 AMBR", ambrText(pcc.dl_kbps), !Number.isFinite(pcc.dl_kbps)],
        ["上行 AMBR", ambrText(pcc.ul_kbps), !Number.isFinite(pcc.ul_kbps)],
        ["速率档位", textOr(pcc.tier, "未读取"), !pcc.tier]
      );
    }

    dom.deviceSummary.textContent = "";
    const grid = el("div", "metric-grid");
    metrics.forEach((metric) => {
      const cell = el("div", "metric");
      cell.appendChild(el("span", "metric-label", metric[0]));
      const value = el("span", "metric-value", metric[1]);
      if (metric[2]) {
        value.classList.add("is-muted");
      }
      cell.appendChild(value);
      grid.appendChild(cell);
    });
    dom.deviceSummary.appendChild(grid);
  }

  async function refreshDevice() {
    if (!getToken()) {
      showToast("缺少本地令牌，请从程序启动时打开的页面进入。", "error");
      return;
    }
    setBusy(dom.refreshBtn, true, "读取中…");
    try {
      const data = await api("/api/device/refresh", {
        method: "POST",
        timeout: 30000,
      });
      renderDevice(data && data.device);
      showToast("设备信息已刷新。", "ok");
    } catch (error) {
      showToast(describeError(error), "error");
    } finally {
      setBusy(dom.refreshBtn, false, "刷新设备");
    }
  }

  // -- PCC / QCI ------------------------------------------------------
  function qciHint(qci) {
    if (!Number.isInteger(qci)) {
      return "插入 USB 后读取";
    }
    if (qci === 9) {
      return "默认上网承载";
    }
    if (qci === 5) {
      return "IMS 信令承载";
    }
    return "非默认承载（可能被限速）";
  }

  function ambrText(value) {
    return Number.isFinite(value) ? value + " kbps" : "—";
  }

  function renderPcc(pcc) {
    dom.pccSummary.textContent = "";
    dom.pccRaw.textContent = "";
    dom.pccRawDetails.hidden = true;
    dom.pccStatus.className = "pcc-status";

    if (!pcc || typeof pcc !== "object") {
      dom.pccStatus.textContent = "PCC 功能未启用。";
      return;
    }
    if (pcc.enabled !== true) {
      dom.pccStatus.classList.add("is-warn");
      dom.pccStatus.textContent =
        "串口不可用：" + textOr(pcc.error, "缺少 pyserial 组件");
      return;
    }
    if (pcc.error) {
      dom.pccStatus.classList.add("is-warn");
      dom.pccStatus.textContent = "串口状态：" + pcc.error;
      return;
    }
    dom.pccStatus.textContent = pcc.port
      ? "串口：" + pcc.port + " 已连接。"
      : "串口已启用，等待读取。";

    const latest =
      pcc.latest && typeof pcc.latest === "object" && pcc.latest.raw
        ? pcc.latest
        : null;
    if (!latest) {
      dom.pccSummary.appendChild(
        el("p", "empty", "尚未读到 PCC / QCI 数据，点击「立即读取」重试。")
      );
      return;
    }

    const metrics = [
      ["CID", textOr(latest.cid, "—")],
      [
        "QCI",
        Number.isInteger(latest.qci)
          ? latest.qci + "（" + qciHint(latest.qci) + "）"
          : qciHint(undefined),
      ],
      ["下行 AMBR", ambrText(latest.dl_kbps)],
      ["上行 AMBR", ambrText(latest.ul_kbps)],
      ["档位", textOr(latest.tier, "—")],
      [
        "请求 QCI",
        Number.isInteger(latest.requested_qci)
          ? String(latest.requested_qci)
          : "—",
      ],
      ["运营商", textOr(latest.carrier, "未获取")],
      ["TFT", textOr(latest.tft, "—")],
      ["检查时间", formatCheckedAt(pcc.checked_at) || "—"],
    ];
    const grid = el("div", "metric-grid");
    metrics.forEach((metric) => {
      const cell = el("div", "metric");
      cell.appendChild(el("span", "metric-label", metric[0]));
      cell.appendChild(el("span", "metric-value", metric[1]));
      grid.appendChild(cell);
    });
    dom.pccSummary.appendChild(grid);
    if (latest.layout_unverified) {
      dom.pccSummary.appendChild(
        el(
          "p",
          "empty-hint",
          "布局未验证：AMBR 位次为兼容性推断，请对照原始 AT 判断。"
        )
      );
    }
    const rawLines = [latest.raw, latest.tft].filter(Boolean);
    if (rawLines.length > 0) {
      dom.pccRaw.textContent = rawLines.join("\n");
      dom.pccRawDetails.hidden = false;
    }
  }

  function scheduleOverviewRefresh() {
    if (pccRefreshTimer !== null) {
      clearTimeout(pccRefreshTimer);
    }
    pccRefreshTimer = setTimeout(() => {
      pccRefreshTimer = null;
      loadOverview();
    }, PCC_REFRESH_DELAY_MS);
  }

  async function refreshPcc() {
    if (!getToken()) {
      showToast("缺少本地令牌，请从程序启动时打开的页面进入。", "error");
      return;
    }
    setBusy(dom.pccRefreshBtn, true, "读取中…");
    try {
      const data = await api("/api/pcc/refresh", {
        method: "POST",
        timeout: 15000,
      });
      renderPcc(data && data.pcc);
      showToast("已触发读取，正在等待串口返回…", "ok");
      // The monitor reads asynchronously; re-fetch the cached overview once
      // the poll has had time to finish so the card shows the fresh values.
      scheduleOverviewRefresh();
    } catch (error) {
      showToast(describeError(error), "error");
    } finally {
      setBusy(dom.pccRefreshBtn, false, "立即读取");
    }
  }

  function setPccVisible(visible, keepalive) {
    if (!getToken()) {
      return;
    }
    api("/api/pcc/visible", {
      method: "POST",
      json: { visible: visible },
      timeout: 5000,
      keepalive: keepalive === true,
    }).catch(() => {
      /* PCC may be disabled; visibility control is best-effort */
    });
  }

  function startOverviewPoll() {
    if (overviewTimer !== null || document.hidden || !getToken()) {
      return;
    }
    overviewTimer = setInterval(loadOverview, OVERVIEW_POLL_MS);
  }

  function stopOverviewPoll() {
    if (overviewTimer !== null) {
      clearInterval(overviewTimer);
      overviewTimer = null;
    }
  }

  function onVisibilityChange() {
    const visible = !document.hidden;
    setPccVisible(visible);
    if (visible) {
      loadOverview();
      refreshDriverStatus(false);
      startOverviewPoll();
    } else {
      stopOverviewPoll();
    }
  }

  // -- USB driver -----------------------------------------------------
  function driverResultLabel(data) {
    const code = data && typeof data.result === "string" ? data.result : "";
    if (!code) {
      return "—";
    }
    const label = DRIVER_RESULT_LABELS[code];
    return label ? label + "（" + code + "）" : code;
  }

  function stopDriverPoll() {
    if (driverPollTimer !== null) {
      clearTimeout(driverPollTimer);
      driverPollTimer = null;
    }
  }

  function scheduleDriverPoll() {
    stopDriverPoll();
    driverPollTimer = setTimeout(async () => {
      driverPollTimer = null;
      await refreshDriverStatus(false);
    }, DRIVER_POLL_MS);
  }

  function renderDriver(data) {
    if (!data || typeof data !== "object") {
      dom.driverStatus.className = "pcc-status is-warn";
      dom.driverStatus.textContent = "无法读取驱动状态。";
      dom.driverSummary.textContent = "";
      return;
    }
    const installing = data.installing === true;
    let tone = "";
    if (installing) {
      tone = "warn";
    } else if (data.status === "ready") {
      tone = "ok";
    } else if (data.platform !== "win32") {
      tone = "warn";
    } else if (
      data.result === "ELEVATION_DENIED" ||
      data.result === "MANUAL" ||
      data.result === "TIMEOUT"
    ) {
      tone = "fail";
    } else if (data.status === "missing") {
      tone = "warn";
    }
    dom.driverStatus.className = "pcc-status" + (tone ? " is-" + tone : "");
    dom.driverStatus.textContent = textOr(data.message, "驱动状态未知");

    const portText = data.port
      ? textOr(data.port_desc, "")
        ? data.port + "（" + data.port_desc + "）"
        : data.port
      : "未检测到";
    const metrics = [
      ["驱动状态", DRIVER_STATUS_LABELS[data.status] || "未知"],
      ["设备串口", portText],
      [
        "驱动信息",
        textOr(
          data.driver_desc,
          data.status === "ready" ? "设备串口已就绪" : "—"
        ),
      ],
      ["最近安装结果", installing ? "正在安装…" : driverResultLabel(data)],
    ];
    dom.driverSummary.textContent = "";
    const grid = el("div", "metric-grid");
    metrics.forEach((metric) => {
      const cell = el("div", "metric");
      cell.appendChild(el("span", "metric-label", metric[0]));
      const value = el("span", "metric-value", metric[1]);
      if (metric[1] === "未检测到" || metric[1] === "—") {
        value.classList.add("is-muted");
      }
      cell.appendChild(value);
      grid.appendChild(cell);
    });
    dom.driverSummary.appendChild(grid);

    dom.driverInstallBtn.disabled = installing || data.can_install !== true;
    dom.driverInstallBtn.textContent = installing ? "安装中…" : "安装 / 修复驱动";
    if (data.log) {
      dom.driverLog.textContent = data.log;
      dom.driverLogDetails.hidden = false;
    } else {
      dom.driverLog.textContent = "";
      dom.driverLogDetails.hidden = true;
    }
  }

  async function refreshDriverStatus(showError) {
    if (!getToken()) {
      return null;
    }
    try {
      const data = await api("/api/driver/status", { timeout: 10000 });
      renderDriver(data);
      if (data && data.installing === true) {
        scheduleDriverPoll();
      } else {
        stopDriverPoll();
      }
      return data;
    } catch (error) {
      if (showError) {
        showToast(describeError(error), "error");
      }
      return null;
    }
  }

  async function installDriver() {
    if (!getToken() || dom.driverInstallBtn.disabled) {
      return;
    }
    const confirmed = window.confirm(
      "安装 / 修复随身 WiFi USB 驱动？\n\n" +
        "将请求 Windows 管理员权限（UAC 弹窗请选择“是”），" +
        "并安装随包的设备驱动，只绑定本设备的接口。"
    );
    if (!confirmed) {
      return;
    }
    setBusy(dom.driverInstallBtn, true, "启动中…");
    let ok = false;
    let message = "驱动安装未启动。";
    try {
      const data = await api("/api/driver/install", {
        method: "POST",
        json: { confirm: true },
        timeout: 15000,
      });
      ok = data && data.ok === true;
      message = textOr(
        data && (data.message || data.error),
        ok ? "已启动驱动安装。" : "驱动安装未启动。"
      );
    } catch (error) {
      message = describeError(error);
    }
    showToast(message, ok ? "ok" : "error");
    const status = await refreshDriverStatus(false);
    if (!status) {
      setBusy(dom.driverInstallBtn, false, "安装 / 修复驱动");
    }
  }

  // -- software update ------------------------------------------------
  function isGithubUrl(value) {
    if (typeof value !== "string" || !value) {
      return false;
    }
    try {
      const parsed = new URL(value);
      return parsed.protocol === "https:" && parsed.hostname === "github.com";
    } catch (error) {
      return false;
    }
  }

  function renderUpdate(data) {
    stopUpdatePoll();
    updateUrl = "";
    dom.updateSummary.textContent = "";
    dom.updateAssets.textContent = "";
    dom.updateAssets.hidden = true;
    dom.updateNotes.textContent = "";
    dom.updateNotesDetails.hidden = true;
    dom.updateOpenBtn.hidden = true;
    dom.updateDownloadBtn.hidden = true;
    dom.updateDownloadBtn.disabled = false;
    dom.updateDownloadBtn.textContent = "下载并更新";
    dom.updateCheckBtn.disabled = false;
    dom.updateActions.hidden = true;

    if (!data || typeof data !== "object") {
      dom.updateStatus.className = "pcc-status is-ok";
      dom.updateStatus.textContent = "当前已是最新版本。";
      return;
    }
    if (data.current) {
      dom.updateCurrent.textContent = "v" + String(data.current);
    }
    const currentLabel = data.current ? "v" + String(data.current) : "";
    if (data.configured === false) {
      dom.updateStatus.className = "pcc-status is-ok";
      dom.updateStatus.textContent =
        "当前已是最新版本" + (currentLabel ? "（当前版本 " + currentLabel + "）" : "") + "。";
      return;
    }
    if (data.ok !== true) {
      const error = textOr(data.error, "");
      const noRelease =
        !error || error.indexOf("404") >= 0 || error.indexOf("未找到发布版本") >= 0;
      dom.updateStatus.className = "pcc-status " + (noRelease ? "is-ok" : "is-warn");
      dom.updateStatus.textContent = noRelease
        ? "当前已是最新版本" +
          (currentLabel ? "（当前版本 " + currentLabel + "）" : "") +
          "。"
        : "当前已是最新版本" +
          (currentLabel ? "（当前版本 " + currentLabel + "）" : "") +
          "；检查更新未完成：" + error;
      return;
    }

    const current = textOr(data.current, "");
    const latest = textOr(data.latest, "");
    const canAuto =
      data.has_update === true &&
      data.installable === true &&
      data.asset &&
      isGithubUrl(data.asset.url);
    dom.updateStatus.className = "pcc-status is-ok";
    dom.updateStatus.textContent =
      data.has_update === true
        ? "发现新版本 " + latest + "（当前 " + current + "）" +
          (canAuto ? "，正在自动下载并更新…" : "。")
        : latest
          ? "当前已是最新版本（当前 " + current + "，最新 " + latest + "）。"
          : "当前已是最新版本（当前 " + current + "）。";

    const metrics = [
      ["当前版本", current ? "v" + current : "—"],
      ["最新版本", latest || "—"],
      ["发布名称", textOr(data.name, "—")],
      ["发布时间", formatCheckedAt(data.published_at) || "—"],
    ];
    const grid = el("div", "metric-grid");
    metrics.forEach((metric) => {
      const cell = el("div", "metric");
      cell.appendChild(el("span", "metric-label", metric[0]));
      const value = el("span", "metric-value", metric[1]);
      if (metric[1] === "—") {
        value.classList.add("is-muted");
      }
      cell.appendChild(value);
      grid.appendChild(cell);
    });
    dom.updateSummary.appendChild(grid);

    if (data.has_update === true) {
      if (isGithubUrl(data.url)) {
        updateUrl = data.url;
        dom.updateOpenBtn.hidden = false;
        dom.updateActions.hidden = false;
      }
      if (data.installable === true && data.asset && isGithubUrl(data.asset.url)) {
        dom.updateDownloadBtn.hidden = false;
        dom.updateActions.hidden = false;
      }
      const assets = Array.isArray(data.assets) ? data.assets : [];
      const safeAssets = assets.filter(
        (asset) =>
          asset &&
          isGithubUrl(asset.url) &&
          typeof asset.name === "string" &&
          asset.name.length > 0
      );
      if (safeAssets.length > 0) {
        dom.updateAssets.textContent = "";
        safeAssets.forEach((asset) => {
          const item = el("li");
          const link = el("a", "", asset.name);
          link.href = asset.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          item.appendChild(link);
          dom.updateAssets.appendChild(item);
        });
        dom.updateAssets.hidden = false;
      }
    }
    if (typeof data.notes === "string" && data.notes.trim()) {
      dom.updateNotes.textContent = data.notes;
      dom.updateNotesDetails.hidden = false;
    }
  }

  function stopUpdatePoll() {
    if (updatePollTimer !== null) {
      clearTimeout(updatePollTimer);
      updatePollTimer = null;
    }
  }

  function formatUpdateSize(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) {
      return "";
    }
    if (n >= 1024 * 1024) {
      return (n / 1024 / 1024).toFixed(1) + " MB";
    }
    return Math.max(1, Math.round(n / 1024)) + " KB";
  }

  function renderUpdateProgress(progress) {
    if (!progress || typeof progress !== "object") {
      return;
    }
    const version = typeof progress.version === "string" ? progress.version : "";
    if (progress.phase === "connecting") {
      dom.updateStatus.className = "pcc-status";
      dom.updateStatus.textContent = "正在连接更新服务…";
    } else if (progress.phase === "downloading") {
      dom.updateStatus.className = "pcc-status";
      const percent =
        typeof progress.percent === "number" ? " " + progress.percent + "%" : "";
      let sizes = "";
      if (progress.total > 0) {
        sizes =
          "（" + formatUpdateSize(progress.downloaded) + " / " +
          formatUpdateSize(progress.total) + "）";
      } else if (progress.downloaded > 0) {
        sizes = "（" + formatUpdateSize(progress.downloaded) + "）";
      }
      dom.updateStatus.textContent =
        "正在下载" + (version ? " " + version : "更新包") + "…" + percent + sizes;
    } else if (progress.phase === "verifying") {
      dom.updateStatus.className = "pcc-status";
      dom.updateStatus.textContent = "正在校验更新包（SHA-256）…";
    } else if (progress.phase === "error") {
      dom.updateStatus.className = "pcc-status is-fail";
      dom.updateStatus.textContent = textOr(
        progress.error,
        "下载更新包失败，请稍后重试。"
      );
    }
  }

  function resetUpdateButtons() {
    dom.updateCheckBtn.disabled = false;
    dom.updateDownloadBtn.disabled = false;
    dom.updateDownloadBtn.textContent = "下载并更新";
  }

  async function pollUpdateProgress() {
    if (!getToken()) {
      return;
    }
    let progress;
    try {
      progress = await api("/api/update/progress", { timeout: 10000 });
    } catch (error) {
      stopUpdatePoll();
      resetUpdateButtons();
      dom.updateStatus.className = "pcc-status is-fail";
      dom.updateStatus.textContent = describeError(error);
      return;
    }
    renderUpdateProgress(progress);
    if (progress && progress.phase === "done" && progress.ready === true) {
      stopUpdatePoll();
      applyUpdate();
      return;
    }
    if (!progress || progress.phase === "error" || progress.active !== true) {
      stopUpdatePoll();
      resetUpdateButtons();
      return;
    }
    updatePollTimer = setTimeout(pollUpdateProgress, 600);
  }

  async function startUpdateDownload(auto) {
    if (!getToken() || dom.updateDownloadBtn.disabled) {
      return;
    }
    if (auto !== true) {
      const confirmed = window.confirm(
        "下载并安装新版本？\n\n" +
          "程序将从 GitHub Releases 下载更新包并校验 SHA-256，" +
          "随后自动替换并重启本程序。"
      );
      if (!confirmed) {
        return;
      }
    }
    stopUpdatePoll();
    dom.updateCheckBtn.disabled = true;
    dom.updateDownloadBtn.disabled = true;
    dom.updateDownloadBtn.textContent = "下载中…";
    dom.updateStatus.className = "pcc-status";
    dom.updateStatus.textContent = "正在连接更新服务…";
    try {
      await api("/api/update/download", {
        method: "POST",
        json: {},
        timeout: 15000,
      });
    } catch (error) {
      resetUpdateButtons();
      dom.updateStatus.className = "pcc-status is-fail";
      dom.updateStatus.textContent = describeError(error);
      return;
    }
    pollUpdateProgress();
  }

  async function applyUpdate() {
    dom.updateStatus.className = "pcc-status";
    dom.updateStatus.textContent = "正在校验并应用更新…";
    try {
      const data = await api("/api/update/apply", {
        method: "POST",
        json: { confirm: true },
        timeout: 15000,
      });
      dom.updateStatus.className = "pcc-status is-ok";
      dom.updateStatus.textContent = textOr(
        data && data.message,
        "正在更新并重启程序，请稍候…"
      );
      dom.updateCheckBtn.disabled = true;
      dom.updateDownloadBtn.disabled = true;
    } catch (error) {
      resetUpdateButtons();
      dom.updateStatus.className = "pcc-status is-fail";
      dom.updateStatus.textContent = describeError(error);
    }
  }

  async function checkUpdate() {
    if (!getToken()) {
      showToast("缺少本地令牌，请从程序启动时打开的页面进入。", "error");
      return;
    }
    stopUpdatePoll();
    setBusy(dom.updateCheckBtn, true, "检查中…");
    dom.updateStatus.className = "pcc-status";
    dom.updateStatus.textContent = "正在检查更新…";
    let data = null;
    try {
      data = await api("/api/update/check", { timeout: 15000 });
      renderUpdate(data);
    } catch (error) {
      renderUpdate(null);
    } finally {
      setBusy(dom.updateCheckBtn, false, "检查更新");
    }
    if (
      data &&
      data.ok === true &&
      data.has_update === true &&
      data.installable === true &&
      data.asset &&
      isGithubUrl(data.asset.url)
    ) {
      // Newer version detected: download, verify and install it right away.
      startUpdateDownload(true);
    }
  }

  function openUpdatePage() {
    if (!isGithubUrl(updateUrl)) {
      return;
    }
    window.open(updateUrl, "_blank", "noopener,noreferrer");
  }

  // -- self-check -----------------------------------------------------
  function setSummary(text, tone) {
    dom.selfcheckSummary.className = "summary" + (tone ? " is-" + tone : "");
    dom.selfcheckSummary.textContent = text;
  }

  function stopProgress() {
    if (progressTimer !== null) {
      clearInterval(progressTimer);
      progressTimer = null;
    }
  }

  function showProgress() {
    dom.selfcheckItems.textContent = "";
    const nodes = SELFCHECK_STEPS.map((step, index) => {
      const item = el("li", "step" + (index === 0 ? " is-active" : ""));
      item.appendChild(el("span", "step-dot"));
      item.appendChild(el("span", "step-label", step));
      dom.selfcheckItems.appendChild(item);
      return item;
    });
    let index = 0;
    stopProgress();
    progressTimer = setInterval(() => {
      if (index < nodes.length - 1) {
        nodes[index].classList.remove("is-active");
        nodes[index].classList.add("is-done");
        index += 1;
        nodes[index].classList.add("is-active");
      }
    }, 1600);
  }

  function formatCheckedAt(value) {
    if (!value) {
      return "";
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
      return "";
    }
    try {
      return date.toLocaleString("zh-CN", { hour12: false });
    } catch (error) {
      return date.toLocaleString();
    }
  }

  function renderSelfcheckItems(items) {
    dom.selfcheckItems.textContent = "";
    if (!Array.isArray(items) || items.length === 0) {
      dom.selfcheckItems.appendChild(
        el("li", "empty", "没有可显示的检测项。")
      );
      return;
    }
    items.forEach((item) => {
      const status = safeStatus(item.status);
      const row = el("li", "check-item status-" + status);
      const head = el("div", "check-head");
      head.appendChild(el("span", "status-dot"));
      head.appendChild(el("span", "check-label", textOr(item.label, "检测项")));
      head.appendChild(el("span", "check-value", textOr(item.value, "—")));
      head.appendChild(el("span", "status-pill", statusLabel(status)));
      row.appendChild(head);
      if (item.next_action) {
        row.appendChild(el("p", "check-next", item.next_action));
      }
      dom.selfcheckItems.appendChild(row);
    });
  }

  function renderSelfcheckResult(result) {
    const tone =
      result.status === "pass"
        ? "pass"
        : result.status === "warn"
          ? "warn"
          : "fail";
    setSummary(textOr(result.summary, "自检完成。"), tone);
    const checkedAt = formatCheckedAt(result.checked_at);
    if (checkedAt) {
      dom.selfcheckSummary.appendChild(
        el("span", "summary-meta", "自检时间：" + checkedAt)
      );
    }
    renderSelfcheckItems(result.items);
  }

  async function runSelfCheck() {
    if (!getToken()) {
      showToast("缺少本地令牌，请从程序启动时打开的页面进入。", "error");
      return;
    }
    setBusy(dom.selfcheckBtn, true, "自检中…");
    setSummary("正在自检，请稍候…", "running");
    showProgress();
    try {
      const result = await api("/api/selfcheck", {
        method: "POST",
        timeout: SELFCHECK_TIMEOUT_MS,
      });
      renderSelfcheckResult(result);
    } catch (error) {
      dom.selfcheckItems.textContent = "";
      setSummary(describeError(error), "fail");
      showToast(describeError(error), "error");
    } finally {
      stopProgress();
      setBusy(dom.selfcheckBtn, false, "开始自检");
    }
  }

  // -- settings drawer ------------------------------------------------
  function setBusy(button, busy, label) {
    button.disabled = busy;
    button.textContent = label;
    if (busy) {
      button.setAttribute("aria-busy", "true");
    } else {
      button.removeAttribute("aria-busy");
    }
  }

  function showSettingsError(message) {
    dom.settingsError.textContent = message;
    dom.settingsError.hidden = false;
  }

  function fillSettings(data) {
    const values = data || {};
    dom.settingsDeviceBase.value =
      typeof values.device_base === "string" ? values.device_base : "";
    dom.settingsComPort.value =
      typeof values.com_port === "string" ? values.com_port : "";
    dom.settingsConnectivity.checked = values.connectivity_enabled === true;
    dom.settingsConnectivityTarget.value =
      typeof values.connectivity_target === "string"
        ? values.connectivity_target
        : "";
    lastSettingsBase = dom.settingsDeviceBase.value;
  }

  async function loadSettings() {
    dom.settingsError.hidden = true;
    try {
      fillSettings(await api("/api/settings", { timeout: 10000 }));
    } catch (error) {
      showSettingsError(describeError(error));
    }
  }

  function openSettings() {
    if (!dom.settingsPanel.hidden) {
      return;
    }
    dom.settingsPanel.hidden = false;
    dom.settingsPanel.setAttribute("aria-hidden", "false");
    dom.drawerBackdrop.hidden = false;
    document.body.classList.add("drawer-open");
    loadSettings();
    window.requestAnimationFrame(() => dom.settingsDeviceBase.focus());
  }

  function closeSettings() {
    if (dom.settingsPanel.hidden) {
      return;
    }
    dom.settingsPanel.hidden = true;
    dom.settingsPanel.setAttribute("aria-hidden", "true");
    dom.drawerBackdrop.hidden = true;
    document.body.classList.remove("drawer-open");
    dom.settingsBtn.focus();
  }

  async function saveSettings() {
    dom.settingsError.hidden = true;
    const payload = {
      device_base: dom.settingsDeviceBase.value.trim(),
      com_port: dom.settingsComPort.value.trim(),
      connectivity_enabled: dom.settingsConnectivity.checked,
      connectivity_target: dom.settingsConnectivityTarget.value.trim(),
    };
    setBusy(dom.settingsSave, true, "保存中…");
    try {
      const saved = await api("/api/settings", {
        method: "POST",
        json: payload,
        timeout: 15000,
      });
      const previousBase = lastSettingsBase;
      fillSettings(saved);
      closeSettings();
      showToast("设置已保存。", "ok");
      if (saved && saved.device_base !== previousBase) {
        renderDevice(null);
        showToast("设备地址已更新，请重新读取设备信息。", "ok");
      }
    } catch (error) {
      showSettingsError(describeError(error));
    } finally {
      setBusy(dom.settingsSave, false, "保存设置");
    }
  }

  function onSettingsSubmit(event) {
    event.preventDefault();
    saveSettings();
  }

  function onKeyDown(event) {
    if (event.key === "Escape" && !dom.settingsPanel.hidden) {
      closeSettings();
    }
  }

  // -- overview -------------------------------------------------------
  async function loadOverview() {
    try {
      const data = await api("/api/overview", { timeout: 10000 });
      if (data && typeof data.version === "string" && data.version) {
        dom.updateCurrent.textContent = "v" + data.version;
      }
      renderDevice(data && data.device);
      renderPcc(data && data.pcc);
      if (data && data.selfcheck) {
        renderSelfcheckResult(data.selfcheck);
      }
    } catch (error) {
      if (error && error.status === 401) {
        stopOverviewPoll();
        emptyDeviceMessage("缺少或无效的本地令牌，请从程序启动时打开的页面进入。");
      }
      showToast(describeError(error), "error");
    }
  }

  // -- boot -----------------------------------------------------------
  function collectDom() {
    dom.deviceSummary = document.getElementById("deviceSummary");
    dom.refreshBtn = document.getElementById("refreshBtn");
    dom.pccRefreshBtn = document.getElementById("pccRefreshBtn");
    dom.pccStatus = document.getElementById("pccStatus");
    dom.pccSummary = document.getElementById("pccSummary");
    dom.pccRawDetails = document.getElementById("pccRawDetails");
    dom.pccRaw = document.getElementById("pccRaw");
    dom.driverStatus = document.getElementById("driverStatus");
    dom.driverSummary = document.getElementById("driverSummary");
    dom.driverLogDetails = document.getElementById("driverLogDetails");
    dom.driverLog = document.getElementById("driverLog");
    dom.driverRefreshBtn = document.getElementById("driverRefreshBtn");
    dom.driverInstallBtn = document.getElementById("driverInstallBtn");
    dom.updateStatus = document.getElementById("updateStatus");
    dom.updateCurrent = document.getElementById("updateCurrent");
    dom.updateSummary = document.getElementById("updateSummary");
    dom.updateActions = document.getElementById("updateActions");
    dom.updateOpenBtn = document.getElementById("updateOpenBtn");
    dom.updateDownloadBtn = document.getElementById("updateDownloadBtn");
    dom.updateAssets = document.getElementById("updateAssets");
    dom.updateNotesDetails = document.getElementById("updateNotesDetails");
    dom.updateNotes = document.getElementById("updateNotes");
    dom.updateCheckBtn = document.getElementById("updateCheckBtn");
    dom.selfcheckBtn = document.getElementById("selfcheckBtn");
    dom.selfcheckSummary = document.getElementById("selfcheckSummary");
    dom.selfcheckItems = document.getElementById("selfcheckItems");
    dom.settingsBtn = document.getElementById("settingsBtn");
    dom.settingsPanel = document.getElementById("settingsPanel");
    dom.settingsForm = document.getElementById("settingsForm");
    dom.settingsDeviceBase = document.getElementById("settingsDeviceBase");
    dom.settingsComPort = document.getElementById("settingsComPort");
    dom.settingsConnectivity = document.getElementById("settingsConnectivity");
    dom.settingsConnectivityTarget = document.getElementById(
      "settingsConnectivityTarget"
    );
    dom.settingsSave = document.getElementById("settingsSave");
    dom.settingsCancel = document.getElementById("settingsCancel");
    dom.settingsClose = document.getElementById("settingsClose");
    dom.settingsError = document.getElementById("settingsError");
    dom.settingsDeviceBase.placeholder = DEVICE_PLACEHOLDER;
    dom.drawerBackdrop = document.getElementById("drawerBackdrop");
    dom.themeBtn = document.getElementById("themeBtn");
    dom.toast = document.getElementById("toast");
  }

  function bindEvents() {
    dom.refreshBtn.addEventListener("click", refreshDevice);
    dom.pccRefreshBtn.addEventListener("click", refreshPcc);
    dom.selfcheckBtn.addEventListener("click", runSelfCheck);
    dom.driverRefreshBtn.addEventListener("click", () => {
      refreshDriverStatus(true);
    });
    dom.driverInstallBtn.addEventListener("click", installDriver);
    dom.updateCheckBtn.addEventListener("click", checkUpdate);
    dom.updateOpenBtn.addEventListener("click", openUpdatePage);
    dom.updateDownloadBtn.addEventListener("click", startUpdateDownload);
    dom.settingsBtn.addEventListener("click", openSettings);
    dom.settingsClose.addEventListener("click", closeSettings);
    dom.settingsCancel.addEventListener("click", closeSettings);
    dom.drawerBackdrop.addEventListener("click", closeSettings);
    dom.settingsForm.addEventListener("submit", onSettingsSubmit);
    dom.themeBtn.addEventListener("click", toggleTheme);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("visibilitychange", onVisibilityChange);
    // Closing the tab: release the serial port so other instances can use it.
    window.addEventListener("pagehide", () => {
      setPccVisible(false, true);
    });
  }

  function boot() {
    collectDom();
    takeTokenFromHash();
    initTheme();
    bindEvents();
    if (getToken()) {
      loadOverview();
      refreshDriverStatus(false);
      setPccVisible(true);
      startOverviewPoll();
    } else {
      emptyDeviceMessage("缺少本地令牌，请从程序启动时打开的页面进入。");
      dom.pccStatus.textContent = "缺少本地令牌，无法读取 PCC / QCI。";
      dom.driverStatus.textContent = "缺少本地令牌，无法读取驱动状态。";
      dom.driverInstallBtn.disabled = true;
      dom.updateStatus.textContent = "缺少本地令牌，无法检查更新。";
      dom.updateCheckBtn.disabled = true;
      setSummary("缺少本地令牌，无法执行自检。请从程序启动时打开的页面进入。", "fail");
    }
  }

  boot();
})();
