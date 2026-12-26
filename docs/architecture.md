# 架构说明

本文档面向公开仓库，描述 ASR 1803 检测工具的整体结构与数据流。文档保持脱敏，只描述通用结构与数据流。

## 目标与约束

- **只读**：工具只读取设备状态，不修改设备配置。允许的设备请求只有状态读取、配置导出（PSM）与只读 AT 查询。
- **仅本地**：所有计算与展示都在本机完成；不依赖任何远端服务、账号或遥测。
- **单一事实来源**：检测项、阈值与文案由 [`shared/rules.json`](../shared/rules.json) 定义，电脑端与 Android 客户端运行时都加载同一份规则。

## 目录结构（公开子集）

```
├─ pc/
│  ├─ asr1803_diag/
│  │  ├─ __init__.py        # 版本号
│  │  ├─ __main__.py        # 命令行入口
│  │  ├─ config.py          # 本地配置读写与地址校验
│  │  ├─ device.py          # 只读设备客户端（登录、状态、配置导出）
│  │  ├─ parsers.py         # XML / PSM 解析（defusedxml）
│  │  ├─ selfcheck.py       # 自检引擎
│  │  ├─ pcc.py             # PCC/QCI 串口监视器（pyserial 可选）
│  │  ├─ driver.py          # USB 驱动状态检测与 UAC 提权安装（Windows）
│  │  ├─ update.py          # 手动检查更新与一键自更新（GitHub Releases）
│  │  ├─ instance.py        # 单实例：启动服务时结束同名的旧本工具实例（Windows 打包版）
│  │  ├─ server.py          # 仅回环的本地 HTTP 服务
│  │  └─ log.py             # 脱敏、轮转的本地日志
│  ├─ resources/            # 驱动安装脚本；驱动负载本地放置、不入库
│  ├─ web/                  # 本地页面（HTML/CSS/JS）
│  ├─ packaging/            # 可选 PyInstaller 打包描述
│  └─ tests/                # 单元测试与测试用伪设备
├─ android/
│  ├─ gradlew*              # Gradle 8.10.2 wrapper（AGP 8.7.3，Java 17）
│  ├─ app/build.gradle      # 版本号与依赖；构建时把 shared/rules.json 复制进 assets
│  └─ app/src/
│     ├─ main/java/com/asr1803/diag/  # 原生壳、设备客户端、解析器、自检引擎、桥
│     ├─ main/assets/web/   # 打包进 APK 的页面（HTML/CSS/JS）
│     └─ test/java/         # JVM 单元测试与共享 expected 的一致性测试
├─ shared/
│  ├─ rules.json            # 检测项、阈值、状态与文案
│  ├─ fixtures/             # 脱敏样本
│  └─ expected/             # 由样本推导的期望自检结果
├─ docs/                    # 公开技术文档
└─ scripts/leak_scan.py     # 泄露关键词扫描
```

## 组件

### 配置与日志（`config.py`、`log.py`）

- 配置只包含设备地址、COM 口、连通性开关、探测目标与 PCC 开关；**不保存账号、密码或任何凭据**。
- 设备地址必须是明文 `http://` 的私有地址或回环地址；校验函数 `validate_device_base` 在创建设备客户端之前执行，防止把设备默认凭据发送到公网主机。
- 配置文件损坏时以友好错误返回，不崩溃。
- 日志写入本地轮转文件，并默认对 15 位 IMEI 与 18–20 位 ICCID 做中段脱敏。

### 只读设备客户端（`device.py`）

- 设备本地接口的非标准登录流程（基于挑战的摘要认证、独立登录请求）在此实现，细节见 [`device-api.md`](device-api.md)。兼容 LV01 / MF801TC 的 `200` + Digest 挑战形态与登录内层状态行；若被拒绝，再按「ASR 管理后台」固件的 `protected.cgi` 查询摘要形态重试一次。
- 首次登录前先用**不发送凭据**的指纹探测确认目标像受支持的随身 WiFi 设备（`200`/`401`/`403` + Digest 挑战，未认证 `status1` 为 `401/403`、空正文挑战或 `<login_status>` 未授权形态）；非设备或普通路由器会得到 `NotADevice`。
- `fetch_file(name)` 只接受 `[A-Za-z0-9_]+` 的只读 `duster` 文件名（始终 `GET` + `method=get`）；`fetch_status_xml()` 等价于 `fetch_file("status1")`。
- 加固：忽略代理环境变量、拒绝跟随重定向、只联系已校验的私有/回环设备地址；同一时刻只保留一个设备会话。
- 设备地址（默认 `http://192.168.1.1`）既可直连设备，也可经路由器可达（例如设备作为路由器上行、电脑连接该路由器的 Wi-Fi）；客户端只按配置的地址连接，不假定设备与电脑在同一网段。
- 配置导出（PSM）走原始 socket：设备常声明较大的长度后截断（RST），普通 HTTP 客户端会丢弃已收到的数据，因此读取到 EOF/超时为止，并设上限。
- 网络失败映射为明确的设备错误，由上层决定展示方式。

### 解析器（`parsers.py`）

- 使用 `defusedxml` 安全解析状态 XML，禁止 DOCTYPE 与外部实体（抵御 XXE / billion-laughs）。
- 状态文档同时支持 `<status1>`（LV01 / MF801TC）与 `<RGW>`（ASR 管理后台风格）两种根标签；`<RGW>` 的 `wan.cellular`、`lan`、`device_management`、`statistics.WanStatistics`、`sysinfo` 归一化后产出主页指标（信号格、充电状态、已连接设备数、运行时间、已用流量、软硬件版本）。
- 从 PSM 中只提取限速与上报间隔两项；原文解析后立即丢弃。
- 信号强度按固件类型从 RSRP/RSSI/CSQ 换算为 dBm；`<RGW>` 的 0–97 `rssi` 指数按 `rssi - 140` 换算，并映射为 0–5 格；无法识别时留空而非猜测。

### 自检引擎（`selfcheck.py`）

- 读取状态与配置，按 `shared/rules.json` 的固定顺序生成单项结论：`status_read、config_read、device、sn、iccid、signal、battery、limit、interval、sim、connectivity`。
- 单项状态为 `pass / warn / fail / info / unknown`；总体判定：任一 `fail` 即 `fail`，否则任一 `warn` 即 `warn`，否则 `pass`。
- 已知设备/解析失败被逐项吸收，不会让一次读取失败变成程序崩溃；未预期异常向上抛出，避免产生错误诊断。
- 结果文档（`schema=1`、`platform="pc"`）同时供页面与命令行消费。

### PCC/QCI 监视器（`pcc.py`）

- 先按 USB VID/PID 与接口标识定位设备 AT 串口（`MI_03`/`MI_04` 优先），再用只读 `AT` 探测确认；手动 COM 口优先。
- AT 白名单：`AT`、`AT+CGEQOSRDP=1`、`AT+CGEQOS?`、`AT+CGTFTRDP=1`；不存在写、复位或查杀其他进程的操作。
- 串口 I/O 只在后台线程或一次性命令中进行，同一时刻只有一个串口会话；页面不可见（切换标签页或关闭）时停止轮询并关闭串口句柄，把 COM 口让给当前可见的页面或其它程序。
- 端口定位区分三种失败并在页面给出具体原因：没有匹配的设备串口、找到了但被其它程序占用（`PORT_BUSY`）、找到了但 AT 探测无响应（`PORT_NO_REPLY`）。
- 解析 4/6/8 段 AMBR 布局，非标准布局标记为「未验证」并同时展示原始行。
- 缺少 `pyserial` 或 AT 口时优雅降级，页面显示原因，不影响自检。

### 驱动检测与安装（`driver.py`）

- 只读状态检测：优先用 pyserial 枚举匹配 YUGA/Quectel 的串口（无 pyserial 时回退 Windows `SERIALCOMM`），再按端口类注册表与驱动服务判断驱动是否已注册；对外给出 `ready / installed / missing / unsupported`。
- 安装：`POST /api/driver/install` 必须带 `confirm: true`；先校验 `install_driver.ps1` 的构建期 SHA-256、固定 INF 清单哈希以及必需驱动文件（顶层 `.cat`、x64 的 `.sys`）是否存在，再用 `ShellExecuteW(..., "runas")` 启动管理员 PowerShell 运行脚本；管理员进程会再次核对脚本 SHA-256。结果写入结果文件并展示，同一时刻只允许一个安装任务，带冷却时间；取消 UAC 记为 `ELEVATION_DENIED`。
- 安装脚本只把固定清单中的 WHQL 驱动加入驱动库，并只对 `VID_1286/257A` 的 AT 接口做定向绑定；不做全量设备扫描，也不绑定第三方设备（绑定失败时仅定向重启当前接口重试一次）。
- 驱动负载（`pc/resources/驱动`）被 `.gitignore` 忽略、不进入源码仓库；缺失时状态接口仍可用，但 `can_install` 为 `false`。

### 更新检查与一键自更新（`update.py` / `UpdateChecker.java`）

- 仅手动触发：PC 通过带令牌的 `GET /api/update/check`、`POST /api/update/download`、`GET /api/update/progress` 与 `POST /api/update/apply`（需 `confirm: true`）；Android 通过 `AsrBridge.checkUpdate` 与 `downloadAndInstallUpdate`。启动与后台都不请求网络。
- 更新源默认为 `6329903/asr1803-diag`。检查请求固定为 `GET https://api.github.com/repos/<owner>/<repo>/releases?per_page=100`：HTTPS、固定主机 `api.github.com`、不跟随重定向、忽略代理环境变量；留空或占位值时直接返回「未配置更新源」。PC 只取 `pc-vX.Y.Z` 标签、Android 只取 `android-vX.Y.Z` 标签的稳定 Release（跳过草稿与 pre-release），各自取最高版本比较，因此两端可以独立发版、互不触发更新；某端还没有对应 Release 时按当前已是最新版本处理。版本比较是纯函数（支持 `v` 前缀、缺位补 0，非法版本返回失败）；超时、403 限流、404、5xx、非法 JSON 均友好降级。
- 一键更新（PC）：下载 `.exe` 附件，只允许 `github.com` / `*.githubusercontent.com` 的 HTTPS 地址并手动跟随重定向；Windows 上 `download_asset` 会读取系统「Internet 设置」里已启用的系统代理（`ProxyEnable`/`ProxyServer`）并显式传给请求，代理环境变量仍然忽略；按 Release 附件的 `digest`（SHA-256）校验；后台线程下载，进度经 `/api/update/progress` 轮询；校验通过后把旧 exe 改名为 `*.old-<ts>`、写入新版并启动（清理 `_PYI_*` 环境变量），旧进程退出并在下次启动时清理旧文件；替换/启动失败回滚原版本。仅打包后的 Windows exe 支持自替换。
- 一键更新（Android）：下载 `.apk` 附件（同样只允许 GitHub 下载主机、手动跟随重定向、SHA-256 校验）到应用缓存，再提交给系统安装界面让用户确认；未授予「安装未知应用」时引导到系统设置。系统安装器为 MIUI 的 `com.miui.packageinstaller` 时走标准 `ACTION_VIEW` + `content://` 安装意图（只读的 `ApkFileProvider` 仅按次授权缓存目录 `updates` 下的更新包），因为 MIUI 5.5.x 在 Android 14 及以下会静默关闭 `PackageInstaller` 会话的确认界面（`blocked session install because sdk version too low`）；其它系统仍走 `PackageInstaller` 会话。
- 页面行为：点击「检查更新」后，成功读取列表且无更高版本时提示「当前已是最新版本」。超时、404 等错误单独提示检查未完成；检测到可自动安装的新版本时直接进入下载 → 校验 → 安装/重启流程，缺少检验值或不是打包版时退回发布页手动下载。
- 发布页/附件链接只接受 `https://github.com/...`。Android 端检查与下载走系统默认网络（临时解除设备 Wi-Fi 绑定后恢复），打开链接前再次校验主机并用系统浏览器 Intent 打开。

### 本地 HTTP 服务（`server.py`）

- 只绑定 `127.0.0.1`，端口随机；每次启动生成一次性本地令牌。
- 所有 `/api/*` 请求校验令牌；同时校验 `Host` 与 `Origin` 为回环来源，抵御 DNS 重绑定与跨站请求。
- 响应附带严格 CSP、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Cache-Control: no-store` 与 `X-Content-Type-Options: nosniff`。
- 服务自身不主动联系设备：概览只读进程内缓存；设备操作串行化，并在创建客户端前重新校验设备地址。
- 可选的联网连通性探测会把 socket 绑定到路由到设备地址所用的本地地址：设备直连时即设备网卡，设备经路由器可达时即通往该路由器的网卡，从而沿访问设备的路径发起探测而不是落到电脑的其它接口上。
- `POST /api/device/refresh` 在读取设备状态之外，如配置了 PCC 监视器（USB AT 串口可用），会额外执行一次只读 PCC/QCI 读取并把结果附在设备概览的 `pcc` 字段（QCI、上下行 AMBR、速率档位等），供设备监测区展示；串口不可用或读取失败不影响刷新。

### 本地页面（`pc/web`）

- 单页 HTML/CSS/JS，无外部链接、无内联脚本，所有设备字符串用 `textContent` 渲染，避免注入。
- 令牌从 URL 片段读取一次后存入 `sessionStorage`，并立即从地址栏清除。
- 设备监测区显示只读概览和信号仪表。工作区可切换自检报告（可下载 JSON）、USB 驱动、串口质量与软件更新。设备设置包括地址、COM 口、连通性与 PCC 开关。外观偏好只存于本次浏览会话。

### Android 客户端（`android/`）

- Gradle 8.10.2 + AGP 8.7.3，Java 17；`minSdk 24`（Android 7.0）、`targetSdk 35`。运行时第三方依赖只有 Gson（JSON），测试依赖 JUnit 4。
- 与电脑端共用契约：构建时把 `shared/rules.json` 复制进 APK assets；解析器（同时支持 `<status1>` 与 `<RGW>` 状态文档）、自检引擎与连通性探测是同一套规则的 Java 实现，`shared/expected/` 的期望结果（含 RGW 黄金用例）用于跨端一致性测试。
- 设备访问：只用固件自带的默认凭据，且不发送给任何其它主机；首次登录前先做**不发送凭据**的指纹探测（接受 401/403 或 200 + Digest 挑战作为挑战形态，未认证 status1 接受 401/403、200 空正文带挑战或 200 含失效 `login_status`；挑战缓存 + TTL），非受支持设备返回 `NotADevice`；登录同时兼容 Mongoose 内层状态行（`HTTP/1.1 200 OK` / 内层 500 拒绝）与一次性的 `GET:/cgi/protected.cgi` 查询摘要回退；会话失效矩阵与电脑端一致（401/403、空 body 带挑战、登录状态异常、PSM 标记、HTML 应答），清缓存后只重登一次。
- 设备读写绑定到能路由到设备地址的 `Network`：在 Wi-Fi/以太网网络中按路由前缀匹配设备地址（优先最具体的子网路由，其次默认路由），因此既支持手机直连设备热点，也支持手机连接路由器 Wi-Fi 而设备地址（默认 `192.168.1.1`）经路由器可达；蜂窝与 VPN 网络不会被选中。没有可用网络时提示「请先连接随身 WiFi 的 Wi-Fi」，不尝试读取。连通性探测使用同一 `Network` 的 `SocketFactory`。
- 页面运行在单个 WebView 中，由 `WebViewClient` 从合成来源 `https://appassets.asr1803.invalid/` 提供打包在 assets 里的页面；文件/内容访问关闭、混合内容一律禁止，来源之外的请求与外部导航全部拦截。设备接口是明文 HTTP，因此只信任系统 CA，不内置任何自定义 CA。
- 页面只通过 `AsrBridge` 调用原生方法（自检、概览、连通性、设置、版本、检查更新、下载并安装更新与打开 GitHub 发布页）；每个方法都校验调用页面的受信来源（受信状态由 `WebViewClient` 在 UI 线程的 `onPageStarted`/`onPageFinished` 回调更新，桥方法所在的 JavaBridge 线程不调用 `WebView.getUrl()`），结果以 JSON 返回并用 `textContent` 渲染，页面自身不发起任何网络请求。
- 设置只有设备地址与连通性开关；无账号/密码输入、无服务器、无遥测，除设备地址与用户显式开启的探测目标外不发起任何连接。
- 单元测试全部在 JVM 上运行（无需真机或模拟器）；真机手机与设备 Wi-Fi 的冒烟步骤见 [`hardware-checklist.md`](hardware-checklist.md)。

### 命令行入口（`__main__.py`）

- `main(argv=None) -> int`，参数：`--selfcheck`、`--json`、`--device-url`、`--pcc`、`--serve`、`--no-browser`、`--config`、`--version`。
- 无参数等价于 `--serve` 并打开浏览器；`--selfcheck --json` 输出与页面一致的结果 JSON。
- 运行时从仓库根目录加载 `shared/rules.json`；打包为单文件时从解包目录（`sys._MEIPASS`）加载同一路径。
- 说明：命令行自检不发起联网连通性探测（该探测仅在本地页面按配置开启时执行）。
- 单实例（`instance.py`）：启动本地服务前（默认 / `--serve`），Windows 打包版会调用 `close_previous_instances()`，只结束映像名为 `asr1803-diag.exe` 的其它进程：先结束持有 COM 口的子进程，等待 PyInstaller 父进程自行退出并清理解包目录（滞留则补杀），再等待子进程完全退出以释放串口与 exe 文件锁；`--selfcheck`/`--pcc` 不触发；`ASR1803_KEEP_OLD_INSTANCES=1` 可禁用。其它名称的进程一律不触碰。

## 数据流

```
页面 ──POST /api/selfcheck──▶ 本地服务 ──▶ 设备客户端 ──▶ 设备本地接口
  ▲                               │                └──▶ 解析器 ──▶ 自检引擎（rules.json）
  └──────── 结果 JSON ────────────┘
页面 ──POST /api/pcc/refresh──▶ 本地服务 ──▶ PCC 监视器（后台线程）──▶ AT 串口
页面 ──POST /api/driver/install──▶ 本地服务 ──▶ 驱动管理器 ──UAC(runas)──▶ install_driver.ps1
页面 ──GET /api/update/check──▶ 本地服务 ──▶ 更新检查（仅手动）──HTTPS──▶ api.github.com
页面 ──POST /api/update/download + apply──▶ 本地服务 ──▶ 下载并校验 SHA-256 ──▶ 替换 exe 并重启
```

Android 端不经过本地服务，直接在进程内完成同样的链路：

```
WebView 页面 ──AsrBridge──▶ 原生桥 ──▶ 设备客户端（绑定设备 Wi-Fi）──▶ 设备本地接口
                                     └──▶ 解析器 ──▶ 自检引擎（rules.json）
```

## 共享规范与测试

- `shared/rules.json`：检测项顺序、阈值、状态与全部文案。
- `shared/fixtures/`：脱敏的状态 XML、PSM 摘录与 AT 响应样本。
- `shared/expected/`：由样本推导的期望结果，用于跨端一致性测试。
- `pc/tests/`：解析、判定、串口定位、网络加固、本地服务安全与命令行测试；伪设备以真实 HTTP 会话驱动设备客户端。
- `android/app/src/test/`：同一批解析/自检规则与共享 `expected/` 的一致性测试，另含设备客户端会话矩阵、网络绑定、WebView 受信来源与页面静态安全扫描；无需真机。
- CI 运行电脑端测试、Android 单元测试（JDK 17）与泄露扫描，全部通过才允许合并。

## 隐私与安全摘要

本地运行；无账号、无遥测、无远端日志、不自动检查更新。电脑端可能的外部连接只有设备地址、用户显式开启的连通性探测目标（默认关闭），以及用户手动点击「检查更新」/「下载并更新」时触发的 GitHub Releases 查询与更新包下载（校验 SHA-256）；Android 端相同。详见 [`SECURITY.md`](../SECURITY.md)。
