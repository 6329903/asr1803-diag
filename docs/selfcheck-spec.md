# 自检引擎规范

本文件是自检引擎的**文字说明**。机器可读的唯一事实来源是 [`shared/rules.json`](../shared/rules.json)；两端（电脑端与 Android）运行时必须加载该文件，阈值、检测项顺序、标签与文案都以它为准。本文件与 `rules.json` 不一致时，以 `rules.json` 为准并修正本文件。

## 1. 结果结构

```json
{
  "schema": 1,
  "tool": "asr1803-diag",
  "platform": "pc",
  "checked_at": "2026-12-09T12:34:56Z",
  "status": "pass",
  "summary": "未发现异常，设备状态正常",
  "device": {
    "imei": "...", "sn": "...", "iccid": "...",
    "operator": "...", "band": "B41", "signal_dbm": -67,
    "battery_percent": 82, "sim_slot": 1
  },
  "items": [
    {"id": "status_read", "label": "设备状态", "status": "pass",
     "value": "已读取", "next_action": "设备状态已读取，可继续查看其他项目"}
  ]
}
```

- 单项 `status` 取值：`pass | warn | fail | info | unknown`。`info` 与 `unknown` 不参与总体判定。
- 总体判定：任一 `fail` → `fail`；否则任一 `warn` → `warn`；否则 `pass`。
- 结果同时供界面展示与脚本消费（CLI 输出同一 JSON）。

## 2. 检测项与判定

按固定顺序输出：

`status_read, config_read, device, sn, iccid, signal, battery, limit, interval, sim, connectivity`

`config_read` 仅在配置读取失败时出现；`connectivity` 仅在用户开启连通性探测时出现。

### 2.1 status_read 设备状态读取

- `pass`：`status1` 解析成功，且 IMEI/SN/ICCID/运营商至少一项非空；value「已读取」。
- `fail`：读取或解析失败；value「读取失败」；建议见 `messages["status_read.fail.next"]`。
- 设备指纹失败（设计 §6.7，`NotADevice`）：单独呈现，不重试、不登录。仅输出这一项：`status` 为 `fail`，value 取 `messages["status_read.not_device.value"]`（「未识别的设备」），建议取 `messages["status_read.not_device.next"]`；总体摘要取 `messages["summary.not_device"]`（「这不是已识别的随身WiFi设备，未发送账号密码」），优先于通用的 status_read 失败摘要。

### 2.2 config_read 配置读取（仅失败时）

- `unknown`；value「未读取到」；建议见 `messages["config_read.unknown.next"]`。

### 2.3 device IMEI

- 非空 `pass`，否则 `fail`。建议提示对照设备背面核对。

### 2.4 sn SN

- 非空 `pass`，否则 `fail`。

### 2.5 iccid ICCID

- 非空 `pass`，否则 `fail`；建议检查 SIM 卡。

### 2.6 signal 信号质量

阈值见 `rules.json` 的 `thresholds.signal_pass_dbm`（-75）与 `thresholds.signal_info_dbm`（-95）：

- 缺失：`warn`，value「未提供」，建议人工确认。
- ≥ -75 dBm：`pass`，value 形如「-67 dBm（优）」。
- -95 ≤ x < -75：`info`，value 形如「-84 dBm（良）」。
- < -95：`fail`，value 形如「-103 dBm（差）」，建议调整设备位置后重试。

### 2.7 battery 设备电量

阈值见 `thresholds.battery_pass_percent`（30）与 `thresholds.battery_warn_percent`（10）：

- 缺失或超出 0–100：`warn`，value「未提供」。
- ≥ 30：`pass`，value 形如「82%」。
- 10–29：`warn`，建议先充电。
- < 10：`fail`，建议先充电。

### 2.8 limit 限速字段

- 配置不可读：`unknown`，value「未读取到」，附“不代表设备异常”。
- 字段缺失：`pass`，value「未读取到（正常，未限速）」。
- 值 0：`pass`，value「0（未限速）」。
- 值 > 0：`warn`，value 为数字本身，建议留意网速。

### 2.9 interval 上报间隔

阈值见 `thresholds.interval_pass_minutes`（1440）：

- 配置不可读：`unknown`，与限速字段同一口径。
- 未限速且读到间隔：`pass`，value 形如「1800 分钟」（黄金用例固定为此值，不带“仅供参考”后缀）。
- 未限速且字段缺失：`pass`，value「未读取到（正常）」。
- 有限速且 ≥ 1440 分钟：`pass`，value 形如「1440 分钟（仅供参考）」。
- 有限速且 < 1440 分钟：`warn`，建议「上报间隔较短，建议在低功耗场景保持 1440 分钟左右」（见 `messages["interval.warn.next"]`）。

### 2.10 sim 当前 SIM 卡

`status1.wan.version_flag` 为 `1`/`2` 时显示「SIM 卡 1/2」，否则「卡槽未知」。

- 状态读取成功：`pass`，value「SIM 卡 1/2」或「卡槽未知」。
- 读取失败：`warn`，建议刷新后重试。

### 2.11 connectivity 联网连通性（可选，默认关闭）

- 从**设备网络**发起 TCP 连接，目标与超时来自 `rules.json` 的 `connectivity`（默认 `223.5.5.5:443`，超时 4000 毫秒；主机可在设置中修改）。这是第三方目标，README 需注明。
- 电脑端必须把探测 socket 绑定到访问设备所用的本地地址（先对设备地址 `connect` 一次 UDP 取得本地 IP，再 `bind`），否则 Windows 会走默认路由，测到的是电脑而不是设备。设备经路由器可达（电脑连的是路由器 Wi-Fi）时，该本地地址就是通往路由器的网卡；Android 端同理选择能路由到设备地址的 Wi-Fi/以太网网络并绑定，不要求设备与手机在同一网段。
- 连通：`pass`；超时/拒绝：`warn`（永不 `fail`）。
- value 格式（跨端一致，Android 必须照抄）：`pass` 为「`<ms> ms`」（如「123 ms」）；`warn` 为「`<ms> ms（<reason>）`」（如「4000 ms（超时）」）；`reason` 为空时退化为「`<ms> ms`」。
- 关闭时该项不出现。

## 3. 总体摘要文案（修正优先级，避免掩盖故障）

按以下顺序取第一条命中的规则，追加部分取自 `rules.json` 的 `messages`：

1. `status_read` 失败 →「设备状态读取失败，请连接设备后重试」。
2. 否则若总体 `fail` →「存在异常项目，请按提示处理」；若配置未读取，追加「；另有配置未读取，不影响异常判定」。
3. 否则若总体 `warn` →「有项目需要关注，请按提示处理」；若配置未读取，追加「；配置未读取到，不代表设备异常」。
4. 否则 →「未发现异常，设备状态正常」；若配置未读取，追加「；配置未读取到，不代表设备异常」。

必须为「有 fail + 配置未读」和「有 warn + 配置未读」各保留黄金用例。

## 4. 文案

所有单项建议（`next_action`）与部分 value 文案都从 `rules.json` 的 `messages` 读取，键为扁平的 `<id>.<status>.<field>`（如 `signal.fail.next`、`limit.pass_missing.value`）。两端不得在代码里另写字面文案，以免漂移。

## 5. 黄金用例

- 通过样本：`shared/fixtures/status1_lv01_ok.xml` + `shared/fixtures/mifi_device_lv01_ok.cfg`。
  期望：`shared/expected/selfcheck_ok.json`（恰好 9 项，不含 `config_read` 与 `connectivity`）。
- 「有 fail + 配置未读」：`shared/fixtures/status1_lv01_battery_fail.xml`（电量 5%）+ 配置读取失败。
  期望：`shared/expected/selfcheck_fail_config_unread.json`（`fail`，摘要「存在异常项目，请按提示处理；另有配置未读取，不影响异常判定」）。
- 「有 warn + 配置未读」：`shared/fixtures/status1_lv01_battery_warn.xml`（电量 20%）+ 配置读取失败。
  期望：`shared/expected/selfcheck_warn_config_unread.json`（`warn`，摘要「有项目需要关注，请按提示处理；配置未读取到，不代表设备异常」）。
- 两端测试必须逐项比较 `id/status/value`（以及 `label`），并比较总体 `status` 与 `summary`；`checked_at` 使用 `Z` 后缀的 UTC 时间（如 `2026-12-09T12:34:56Z`），不参与逐字比较。
