# 设备本地 API 协议（只读）

本文记录「ASR 1803 检测工具」与随身 WiFi 设备本地 Web 服务之间的报文级协议。实现位于 `pc/asr1803_diag/device.py`，测试用的伪设备位于 `pc/tests/fake_device.py`。本文只描述读取状态与导出配置所需的请求；工具不提供、也不调用任何写接口。

## 1. 连接与安全约束

| 项目 | 约定 |
|---|---|
| 设备地址 | 默认 `http://192.168.1.1`，只允许私有地址或回环地址，不允许路径、查询参数或片段 |
| 协议 | 明文 HTTP（设备本地 LAN 接口） |
| 凭据 | 设备固件默认值 `sysadmin / sysadmin`；文档示例写 `sysadmin/<默认密码>` |
| 系统代理 | 忽略。HTTP 客户端设置 `trust_env = False`，不发往系统代理 |
| 重定向 | 不跟随。所有请求 `allow_redirects = False`；收到 3xx 立即报错 |
| 连接 | 每个请求带 `Connection: close` |
| 超时 | 默认 6 秒 |
| 并发 | 设备只维持一个登录会话；工具进程内串行化登录与请求 |

192.168.1.1 也是常见家用路由器的网关。**发送凭据前必须先做设备指纹**（§2），指纹失败时不登录、不重试。

`fetch_status_xml()`（以及后续的 `export_psm()`）在首次登录前会自动执行一次完整指纹，并按 `(设备地址, 账号)` 缓存成功结果；指纹失败时抛 `NotADevice`，不会发送 Authorization。`fingerprint()` 也可以单独调用，行为相同，但不缓存、不登录。

## 2. 设备指纹

指纹只读取挑战与未认证响应，不发送账号、密码或 Authorization。

### 2.1 挑战

```http
GET /login.cgi HTTP/1.1
Host: 192.168.1.1
Connection: close
```

通过条件：响应为 `401`（或 `403`），或为 `200` 但带有完整 Digest 挑战头，且 `WWW-Authenticate` 包含 `realm` 与 `nonce`：

```http
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Digest realm="<realm>", nonce="<nonce>", qop="auth"
Content-Length: 0
Connection: close
```

实测 LV01 / MF801TC 固件返回的是 `200` + `WWW-Authenticate: Digest realm="<realm>", nonce="<nonce>", qop="auth"`（正文为空）。普通路由器返回的无挑战 `200` HTML 页面仍判定为非设备。

### 2.2 未认证状态请求

```http
GET /xml_action.cgi?method=get&module=duster&file=status1 HTTP/1.1
Host: 192.168.1.1
Connection: close
```

通过条件为以下任一“未认证拒绝”形态：

- 响应为 `401` 或 `403`；
- 响应为 `200` 且正文为空并带 `WWW-Authenticate` 头；
- 响应为 `200` 且正文含 `<login_status>` 为 `UNAUTHORIZED` / `TIMEOUT` / `KICKOFF` / `0`（实测 LV01 返回 `<RGW><login_status>UNAUTHORIZED</login_status></RGW>`）。

若返回普通 `200`/`404`/HTML 管理页或其他状态（没有 `login_status` 标记），则判定为“不是已识别的随身 WiFi 设备”。

### 2.3 判定

| 观察结果 | 结论 |
|---|---|
| `/login.cgi` 返回 401/403/200 且带 Digest 挑战，未认证 `status1` 为未认证拒绝形态 | 是设备，可以登录 |
| `/login.cgi` 不是 Digest 挑战（例如 Basic、200 HTML） | 不是设备 |
| 未认证 `status1` 返回 HTML、404 或其他无 `login_status` 标记的 200 | 不是设备 |
| 连接失败或超时 | 指纹返回失败；调用方提示“未连接设备” |
| 指纹任一条件不满足（`fetch_status_xml`/`export_psm`） | 抛 `NotADevice`，不登录、不发凭据 |

`fingerprint()` 任何网络异常都返回 `False`，且不产生登录请求。

## 3. 厂商自定义 Digest 登录

**这不是 RFC 2617 Digest。** 响应哈希固定针对 `/cgi/xml_action.cgi` 计算，登录使用单独的 `GET /login.cgi` 与 `temp=asr` 查询参数。首次登录前会先执行 §2 的完整指纹；指纹失败时不进入本节流程。

### 3.1 计算

```text
HA1      = MD5("sysadmin:<realm>:<默认密码>")
HA2      = MD5("GET:/cgi/xml_action.cgi")
response = MD5("<HA1>:<nonce>:<nc>:<cnonce>:<qop>:<HA2>")
```

- `nc` 为 8 位十六进制计数，首次 `00000001`，之后每次请求递增。
- `cnonce` 为每次挑战生成的随机十六进制串。
- `qop` 取挑战中的 `auth`。
- `HA2` 的方法与 URI 固定为 `GET:/cgi/xml_action.cgi`，**不是** `/login.cgi` 或 `/xml_action.cgi`。

### 3.2 登录请求

```http
GET /login.cgi?Action=Digest&username=sysadmin&realm=<realm>&nonce=<nonce>&response=<response>&qop=auth&cnonce=<cnonce>&temp=asr HTTP/1.1
Host: 192.168.1.1
Connection: close
Authorization: Digest username="sysadmin", realm="<realm>", nonce="<nonce>", uri="/cgi/xml_action.cgi", response="<response>", qop=auth, nc=00000001, cnonce="<cnonce>"
```

登录成功返回 `200`（伪设备返回正文 `OK`）。`401`/`403` 视为登录被拒绝；`3xx` 不跟随。

### 3.2.1 兼容「ASR 管理后台」固件的登录回退

部分固件校验的是登录查询串里的 `response`：HA2 取 `GET:/cgi/protected.cgi`、`nc` 为 `00000001`，而 `Authorization` 头仍使用 `uri="/cgi/xml_action.cgi"`。工具先按 §3.2 的已验证形态登录；只有被拒绝时才用该形态重试一次，两次都拒绝才报 `DeviceAuthError`。

### 3.2.2 登录响应正文中的内层状态行

实测 LV01 / MF801TC（Mongoose）固件的 `/login.cgi` 外层始终是 HTTP `200`，真正的结果在正文的内层状态行里：

- 成功：正文 `HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nServer: Mongoose/3.0\r\n\r\n`；
- 凭据错误：正文 `HTTP/1.1 500 OK\r\n...`（有时外层状态也是 `500`）。

客户端因此把外层 `401/403/500` 或内层状态行 `401/403/500` 都视为登录被拒绝（`DeviceAuthError("设备登录被拒绝：账号或密码错误")`）；外层 `2xx` 且内层状态行不是 `200` 也视为登录被拒绝。没有内层状态行的普通 `200 OK` 响应仍按成功处理。

### 3.3 状态请求

登录成功后读取 `status1`：

```http
GET /xml_action.cgi?method=get&module=duster&file=status1 HTTP/1.1
Host: 192.168.1.1
Connection: close
Authorization: Digest username="sysadmin", realm="<realm>", nonce="<nonce>", uri="/cgi/xml_action.cgi", response="<response>", qop=auth, nc=00000002, cnonce="<cnonce>"
```

注意：

- 实际请求路径是 `/xml_action.cgi`，但 `Authorization` 的 `uri` 固定写 `/cgi/xml_action.cgi`。
- 每次请求 `nc` 递增；同一个挑战（`nonce`）由进程内所有客户端实例共享。
- 挑战缓存 5 分钟。设备重启或会话被踢后，缓存会在下一次失效响应时被清除并重新登录。

## 4. 只读接口

### 4.1 `status1`

`GET /xml_action.cgi?method=get&module=duster&file=status1` 返回 XML。工具支持两种根标签：

- `<status1>`（LV01 / MF801TC）：包含 `<sysinfo>` 与 `<wan>`。示例字段：`IMEI`、`SN`、`ICCID`、`ISP_name`、`rsrp`、`Battery_voltage`、`version_flag`、`sys_mode`。
- `<RGW>`（「ASR 管理后台」风格固件）：`<wan>` 内包含 `network_name`、`cellular.rssi`、`ICCID`、`IMEI`、`Battery_connect`、`Battery_charge`、`Battery_voltage`、`Battery_charging`（频段回退按 `B<n>` 处理）、`version_flag`；另有 `<lan>`（`run_days`/`run_hours`/`run_minutes`/`run_seconds`）、`<device_management>`（`nr_connected_dev`）、`<statistics><WanStatistics>`（`rx_byte_all`/`tx_byte_all`）与 `<sysinfo>`（`version_num`/`hardware_version`）。

`<RGW>` 字段换算（与示例 APK 一致）：

| 指标 | 来源与换算 |
|---|---|
| 信号格 `signal_bars` | `wan.cellular.rssi`（0–97）：`<25 → 0`，`25–33 → 2`，`34–42 → 3`，`43–54 → 4`，`55–97 → 5`，其它为空 |
| 信号 `signal_dbm` | 缺失 RSRP 时：`rssi - 140`（`rssi` 为 0–97 时） |
| 电量 `battery_percent` | `Battery_connect == "1"` 时取 `Battery_voltage`（否则为空） |
| 充电 `battery_charging` | `Battery_connect == "1"` 时取 `Battery_charge`（`1` 充电中、`2` 已充满） |
| 已用流量 `traffic_gb` | `ceil(((rx_byte_all + tx_byte_all) / 1024 / 1024) / 10.24) / 100` |
| 运行时间 `uptime_seconds` | `run_days*86400 + run_hours*3600 + run_minutes*60 + run_seconds` |
| 已连接设备数 | `device_management.nr_connected_dev` |
| 软硬件版本 | `sysinfo.version_num` / `sysinfo.hardware_version` |

`ISP_name` 为空时（真实 LV01 状态中常见 `<ISP_name/>`）回退取 `network_name`。

响应没有声明 `charset` 时按 UTF-8 解码。

### 4.2 PSM 配置导出

```http
POST /upload/Mifi_device.cfg?Action=Digest&username=sysadmin&realm=<realm>&nonce=<nonce>&response=<response>&qop=auth&cnonce=<cnonce>&temp=asr HTTP/1.1
Host: 192.168.1.1
Content-Type: application/x-www-form-urlencoded
Content-Length: 40
Connection: close
Authorization: Digest username="sysadmin", realm="<realm>", nonce="<nonce>", uri="/cgi/xml_action.cgi", response="<response>", qop=auth, nc=00000003, cnonce="<cnonce>"

filename=config_save&format=xml&content=
```

PSM 导出的 Digest 方法为 `POST`，但 `uri` 仍固定为 `/cgi/xml_action.cgi`。`DeviceClient.export_psm()` 使用原始 socket 读取该响应，原因见 §4.3。

### 4.3 PSM 截断

设备常在响应头声明 `Content-Length: 65536`，随后在正文末尾直接 RST，实际只发送一小段 PSM 文本。普通 HTTP 客户端会把这种响应判为不完整并丢弃已收到的数据。

实现要求：

- 使用原始 socket 或 `http.client` 的 `IncompleteRead.partial`，读到 EOF、RST 或超时为止；
- 已收到的文本即使短于 `Content-Length` 也必须返回并解析；
- 响应上限 1 MiB，最多尝试两次；
- 只有确认会话失效时才重新登录，网络或格式错误不重登；
- 解析后只保留 `WMG88.wlan_settings.elink_limit_speed` 与 `WMG88.wlan_settings.elink_interval` 两个键，原始 PSM 文本立即丢弃，不落盘、不写日志、不加入任何 fixture。

实现位于 `asr1803_diag.device.DeviceClient.export_psm()`：原始 socket 读取后按 `\r\n\r\n` 分离响应头与正文并返回正文文本；自检层随后用 `asr1803_diag.parsers.parse_psm_elink()` 只取出两个 eLink 键，原始文本随即丢弃，调用方不应保存或记录它。

### 4.4 通用只读文件请求

`DeviceClient.fetch_file(file)` 只接受 `[A-Za-z0-9_]+` 的文件名，始终发 `GET` 且 `method=get`；会话失效矩阵与 §5 相同（清缓存、重登一次、重发一次）。`fetch_status_xml()` 等价于 `fetch_file("status1")`。

## 5. 会话失效与重试

满足任一条件即判定会话失效：

| 形态 | 判定 |
|---|---|
| HTTP `401` 或 `403` | 失效 |
| HTTP `200` 且带 `WWW-Authenticate` 且正文为空 | 失效 |
| 正文含 `<login_status>`，值为 `TIMEOUT`、`KICKOFF`、`UNAUTHORIZED` 或 `0` | 失效 |
| 正文含 `<psm_check` | 失效（返回了登录/配置页） |
| 正文含 `<html` | 失效（返回了 HTML 登录页） |

处理顺序：

1. 清空当前挑战缓存；
2. 重新获取挑战并登录一次；
3. 重发原请求一次；
4. 若仍失效，抛出 `DeviceAuthError`，不得循环重登。

`3xx` 不进入失效重试，直接报错；其他非 `200` 状态按通信错误处理。

## 6. 错误类型

| 异常 | 含义 |
|---|---|
| `DeviceError` | 设备通信错误基类 |
| `DeviceUnreachable` | 连接失败、拒绝或超时 |
| `DeviceAuthError` | 登录被拒绝，或重新登录一次后会话仍失效 |
| `NotADevice` | 没有 Digest 挑战，或未认证 `status1` 不是未认证拒绝形态（完整指纹失败） |

`fingerprint()` 是例外：它把上述所有失败都折叠为 `False`，不抛异常。

## 7. 伪设备测试矩阵

`pc/tests/fake_device.py` 使用 `ThreadingHTTPServer` 监听 `127.0.0.1:0`，仅用于测试，不属于产品代码。

### 7.1 端点

| 路径 | 行为 |
|---|---|
| `GET /login.cgi`（无 `Action`） | `401` + `WWW-Authenticate: Digest realm="mifi", nonce="abc", qop="auth"` |
| `GET /login.cgi`（`login_html=True`） | `200` HTML 管理页，无 Digest 挑战（模拟普通路由器） |
| `GET /login.cgi?Action=Digest` | 校验 Authorization 中的 Digest；成功返回 `200 OK`，失败返回 `401` |
| `GET /xml_action.cgi`（无 Authorization） | 返回 `status_without_auth`（默认 `401`；`200`/`404` 返回 HTML 正文） |
| `GET /xml_action.cgi`（有 Authorization） | 按开关返回失效、重定向或 `shared/fixtures/status1_lv01_ok.xml` |
| `GET /evil` | 返回明显不同的 HTML，用于证明客户端没有跟随重定向 |
| `POST /upload/Mifi_device.cfg` | 已认证的 PSM 导出：响应头声明 `Content-Length: 65536`，只写入 PSM 片段后立即关闭连接，模拟设备 RST/截断；`invalidate_next_psm=True` 时下一次请求返回 `200 <login_status>TIMEOUT</login_status>`，用于验证只重登一次 |
| 其他 GET 路径 | `404` |

### 7.2 开关与计数

| 名称 | 用途 |
|---|---|
| `status_without_auth` | 未认证状态请求返回的 HTTP 状态；设为 `404` 模拟家用路由器 |
| `invalidate_next_status` | 下一次已认证状态请求返回 `200 <login_status>TIMEOUT</login_status>`，随后自动复位 |
| `invalidate_next_psm` | 下一次已认证 PSM 请求返回 `200 <login_status>TIMEOUT</login_status>`，随后自动复位；用于验证 PSM 只重登一次 |
| `next_status_response` | 一次性覆盖下一次已认证状态响应 `(status, body, headers)`，用于逐个覆盖失效形态 |
| `always_invalid_status` | 每次已认证状态请求都返回失效，用于验证“只重试一次” |
| `redirect_status` | 已认证状态请求返回 `302 Location: /evil` |
| `login_html` | 为真时 `/login.cgi` 一律返回 `200` HTML，模拟普通路由器 |
| `real_device_shapes` | 为真时模拟 LV01 / MF801TC 固件形态：`/login.cgi` 返回 `200` + Digest 挑战、未认证 `status1` 返回 `200 <RGW><login_status>UNAUTHORIZED</login_status></RGW>`、登录结果为内层状态行、已认证 `status1` 返回 `status1_rgw_ok.xml` |
| `login_requires_query_protected` | 为真时登录查询串的 `response` 必须按 `protected.cgi` + `nc=00000001` 计算（ASR 管理后台固件形态） |
| `last_status_query` | 最近一次状态请求的原始查询串（用于验证 `file=<name>` 只读查询） |
| `login_count` | `Action=Digest` 登录请求次数（含 Digest 校验失败的登录） |
| `status_count` | 状态请求次数（含未认证请求） |
| `psm_count` | PSM 导出请求次数 |
| `last_psm_auth` | 最近一次 PSM 请求的 Authorization 头，应包含 `uri="/cgi/xml_action.cgi"` |
| `challenge_count` | `/login.cgi` 无 `Action` 的请求次数（首次登录前的指纹一次、获取挑战一次） |
| `unauth_status_count` | 未认证 `/xml_action.cgi` 请求次数（指纹第二条件） |
| `evil_count` | `/evil` 被访问次数；客户端不跟随跳转时应保持 `0` |
| `last_login_query` | 最近一次登录的原始查询串，应包含 `Action=Digest` 与 `temp=asr` |
| `last_login_auth` | 最近一次登录的 Authorization 头，应包含 `uri="/cgi/xml_action.cgi"` |
| `last_status_auth` | 最近一次状态请求的 Authorization 头；指纹阶段必须为空 |
| `status_auths` | 每次已认证状态请求的 Authorization 头列表，用于检查 `nc` 递增与跨客户端实例共享 |

伪设备会按 §3.1 重算登录 response；不一致时返回 `401`。状态请求只检查 Authorization 是否存在，不重算 response。

## 8. 隐私

- 工具不包含服务器、遥测、账号或云端凭据。
- IMEI、SN、ICCID 只在本地展示；日志默认脱敏。
- PSM 原始文本只在内存中解析，提取两个键后立即丢弃，不写入 fixture、日志或磁盘。
- 除设备地址外不发起任何外部连接；连通性探测默认关闭。
