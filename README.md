# ASR 1803 检测工具

ASR 1803 检测工具（ASR1803 Diagnostic Tool）用于对 ASR 1803 平台随身 WiFi 设备做**只读**状态检测：读取设备信息、SIM 状态、信号、电量与限速/上报间隔等参数，给出自检结论；在安装了厂商 USB 串口驱动的前提下，还可以读取 LTE 的 PCC/QCI 与速率档位。Android 客户端在手机上通过设备 Wi-Fi 或能访问设备的局域网完成同样的自检，结果与 PC 端一致。

- **只读**：不修改设备配置，不提供账号/密码修改界面，也不包含刷机或修改设备参数的功能。
- **本地优先**：无账号、无遥测、无远端日志、不自动检查更新；只有你手动点击「检查更新」时才访问 GitHub Releases（未配置更新源时不发请求）。
- 许可证：[MIT](LICENSE)。

## 下载安装

从 [GitHub Releases](https://github.com/6329903/asr1803-diag/releases) 下载。两个平台独立发版，请按平台前缀选择版本号最高的**正式版**。源码版本可能先于安装包，只有带对应附件的正式 Release 才可安装。

| 平台 | 标签前缀 | 下载与安装 |
| --- | --- | --- |
| Windows 10/11 x64 | `pc-v` | 下载 `asr1803-diag.exe`。单文件免安装，核对摘要后双击运行。历史版本的 EXE 没有代码签名。 |
| Android 7.0+ | `android-v` | 下载 [0.1.10 安装包](https://github.com/6329903/asr1803-diag/releases/download/android-v0.1.10/asr1803-diag.apk)，由系统确认安装。覆盖安装需要相同应用 ID 和签名证书。若提示签名冲突，请停止安装并核对来源。 |

- 校验下载文件时，可在 PowerShell 运行 `Get-FileHash .\asr1803-diag.exe -Algorithm SHA256`，APK 换用相应文件名。将结果与该版本 Release 附件的 SHA-256 逐位比对。不一致时请勿运行。
- 在软件内选择「软件更新」→「检查更新」。如有可自动安装的新版本，会启动下载与摘要校验。Windows 打包版替换后重启，Android 需在系统界面确认。检查失败时请重试或查看发布页，不能据此判断已是最新版。
- [更新日志](CHANGELOG.md) 记录各平台改动。遇到新版本尚无正式附件时，可继续使用上一个正式版。

从源码运行与自行打包见下文「安装」「运行」「Android 客户端」。

## 功能

- **自检**：按固定顺序检查设备状态、IMEI/SN/ICCID、信号、电量、限速字段、上报间隔与 SIM 卡槽，输出 `pass / warn / fail / info / unknown` 单项结论与总体结论。阈值与文案来自共享规则文件 [`shared/rules.json`](shared/rules.json)。状态读取兼容 `<status1>`（LV01 / MF801TC）与 `<RGW>`（ASR 管理后台风格）两种固件文档。
- **PCC/QCI（可选）**：通过设备 USB AT 串口读取 `AT+CGEQOSRDP` 等只读查询，显示 QCI、上下行 AMBR 与速率档位。点击「刷新设备」时如果设备通过 USB 连在电脑上（AT 串口可用），也会自动读取一次 PCC/QCI，并把 QCI、上下行 AMBR 与速率档位直接显示在设备监测区。缺少 `pyserial` 或 AT 口时自动降级，不影响自检。
- **驱动状态与自动安装（Windows）**：页面检测本机 USB 驱动状态（串口已就绪 / 驱动已安装 / 未安装）与最近安装结果，可一键「安装 / 修复驱动」：请求 Windows 管理员权限（UAC 弹窗点“是”）后运行随包安装脚本，只安装固定清单中的 WHQL 驱动并绑定本设备的 AT 接口。
- **检查更新与一键更新**：PC 与 Android 页面都有「检查更新」按钮；点击后查询 GitHub Releases 的最新版本并与当前版本比较。成功获取列表且没有检测到新版本时提示「当前已是最新版本」；检测到新版本时自动开始下载并更新：PC 下载 `asr1803-diag.exe`、校验 SHA-256 后替换自身并重启；Android 下载 APK、校验 SHA-256 后调起系统安装确认。也可打开发布页/附件手动下载。只在点击时访问 GitHub（`api.github.com` / `github.com`），不在启动或后台自动检查。
- **本地页面**：只监听 `127.0.0.1` 的极简页面，每次启动生成一次性本地令牌，校验 `Host`/`Origin`，带 CSP 等安全响应头。
- **单实例**：打包版在 Windows 上启动时会自动结束其它仍在运行的本工具实例（只匹配同名的 `asr1803-diag.exe`，不触碰其它程序），避免旧窗口占着 COM 串口或旧 exe 文件；命令行自检（`--selfcheck` / `--pcc`）不会结束其它实例；设置环境变量 `ASR1803_KEEP_OLD_INSTANCES=1` 可禁用此行为。
- **命令行**：`--selfcheck --json` 输出设计约定的结果 JSON，方便脚本消费。

## 诊断操作台

| 电脑版 | 手机版 |
| --- | --- |
| ![电脑端的设备监测和自检报告](docs/desktop.png) | <img src="docs/mobile.png" alt="手机端仪表、报告和底部操作栏" width="225"> |

以上为源码版的本地模拟页面。截图中的设备标识、读数与串口数据均为示例。

1. 连接设备 Wi-Fi 或可访问设备的局域网。默认设备地址为 `http://192.168.1.1`。如需更改，打开右上角设置。
2. 电脑端点击「刷新设备」，手机端点击底部「刷新」。仪表左端 −120 dBm 较弱，右端 −50 dBm 较强，−85 dBm 居中。量程外保留原始数字，指针停在端点。缺失时显示「—」并隐藏指针。同一设备的两次有效读数发生变化时，下方显示差值（dB）。
3. 「刷新」只更新设备概览。请点击「开始自检」获取新报告，按报告时间判断结果。手机首次成功读取后会自动自检一次，点「检测明细」展开各项。电脑端在右侧切换自检报告、USB 驱动、串口质量和软件更新。
4. 顶部三个图标从左到右为跟随系统、浅色、深色。选择在本次浏览会话中保存。浏览器或 WebView 报告减少动态效果时，界面会关闭动效。

仪表量程不改变[自检规则](shared/rules.json)。信号 ≥ −75 dBm 为优，−95 dBm 至低于 −75 dBm 为良，低于 −95 dBm 为差。缺失读数提示未提供。

## 环境要求

- Windows 10/11 x64。
- Python 3.10+（运行时仅需 `requests` 与 `defusedxml`）。
- `pyserial` 为可选依赖，仅在读取 PCC/QCI 时需要。
- PCC/QCI 需要设备处于 USB 复合模式并已安装厂商 USB 串口驱动。Windows 电脑端可在页面「USB 驱动」页一键安装 / 修复驱动（需在 UAC 弹窗点“是”）。

## 安装

```bash
cd 随身WiFi开源工具
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r pc/requirements.txt
# 需要 PCC/QCI 时再安装可选依赖：
.venv/Scripts/python.exe -m pip install -r pc/requirements-optional.txt
```

## 运行

在 `pc` 目录下运行（该目录包含 `asr1803_diag` 包）：

```bash
cd pc

# 默认：启动本地页面并自动打开浏览器
../.venv/Scripts/python.exe -m asr1803_diag

# 只启动服务、不打开浏览器
../.venv/Scripts/python.exe -m asr1803_diag --serve --no-browser

# 命令行自检并输出 JSON（脚本友好）
../.venv/Scripts/python.exe -m asr1803_diag --selfcheck --json

# 指定设备地址（测试/高级用途，仅允许私有地址或回环地址）
../.venv/Scripts/python.exe -m asr1803_diag --selfcheck --json --device-url http://192.168.1.1

# 从 AT 串口读取一次 PCC/QCI
../.venv/Scripts/python.exe -m asr1803_diag --pcc
```

默认设备地址是 `http://192.168.1.1`。设备直连电脑，或设备经路由器/局域网可达（电脑连的是路由器的 Wi-Fi）时都可以直接使用，不要求电脑连接设备自身的热点。

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--selfcheck` | 执行一次自检后退出 |
| `--json` | 自检结果以 JSON 输出（配合 `--selfcheck`） |
| `--device-url URL` | 覆盖配置中的设备地址 |
| `--pcc` | 从 AT 串口读取一次 PCC/QCI 后退出 |
| `--serve` | 启动本地页面服务（默认行为） |
| `--no-browser` | 启动服务时不自动打开浏览器 |
| `--config PATH` | 使用指定的配置文件路径 |
| `--version` | 显示版本号 |

配置文件默认位于用户目录（Windows 为 `%APPDATA%/asr1803-diag/config.json`），只包含设备地址、COM 口、连通性开关与 PCC 开关，**不保存任何账号或密码**。

### 可选打包

需要在没有 Python 环境的机器上运行时，可用 PyInstaller 打包：

```bash
pip install pyinstaller
pyinstaller pc/packaging/asr1803_diag.spec --noconfirm
```

生成的 `dist/asr1803-diag.exe` 为无控制台窗口的窗口版程序：双击后启动本地页面并打开浏览器。命令行/JSON 输出请从源码以 `python -m asr1803_diag` 运行，或自行把 spec 中的 `console=False` 改为 `True` 后重新打包。打包会一并带上 `pc/resources/install_driver.ps1` 和本地放置的驱动负载（见下节）。

### 发布更新（GitHub Releases）

更新源默认为本仓库 `6329903/asr1803-diag`（`pc/asr1803_diag/update.py` 的 `GITHUB_REPO` 与 `android/app/src/main/java/com/asr1803/diag/UpdateChecker.java` 的 `REPO`，换仓库时两处同步修改）。

**电脑版与手机版分开更新、互不影响**：两端按标签前缀区分 Release——电脑版只看 `pc-vX.Y.Z`，手机版只看 `android-vX.Y.Z`（草稿和 pre-release 会被忽略）。手动「检查更新」读取 `GET https://api.github.com/repos/6329903/asr1803-diag/releases?per_page=100`（仅 `https://api.github.com`、不跟随重定向、忽略代理环境变量），从自己前缀的 Release 里取版本号最高的一项与当前版本比较。Windows 电脑版下载更新包时，如果系统「Internet 设置」里启用了系统代理（常见于 VPN/代理软件），会自动通过该系统代理访问 `github.com` 与下载主机（代理环境变量仍然忽略）；Android 端下载走系统默认网络。

1. **只发电脑版**：创建 Release，标签如 `pc-v0.1.11`，上传附件 `asr1803-diag.exe`。手机端忽略它，不会提示更新。
2. **只发手机版**：创建 Release，标签如 `android-v0.1.10`，上传附件 `asr1803-diag.apk`（文件名以 `.apk` 结尾即可）。电脑端忽略它，不会提示更新。
3. 成功取得发布列表但某一端还没有对应的 Release 时，该端点「检查更新」按「当前已是最新版本」提示；一键更新优先选 `asr1803-diag.exe` 和第一个 `.apk` 附件。
4. 一键更新要求附件带有 SHA-256 摘要（GitHub API 的 `assets[].digest`，通过网页/API 上传附件会自动带 `sha256:...`）；缺失或校验不一致时阻止自动安装，只能打开发布页手动下载。
5. 下载只允许 `github.com` / `*.githubusercontent.com` 的 HTTPS 地址并手动跟随重定向。PC 在替换前再次校验 SHA-256，替换或启动失败会回滚原版本（仅打包后的 exe 支持自替换）；Android 首次需在系统设置中允许本应用「安装未知应用」，安装仍需在系统安装界面确认。
6. 发布页与附件链接只接受 `https://github.com/...`；超时、403 限流、404、5xx 或无效数据会提示检查未完成。发布前应先确认测试通过，核对版本、平台签名和附件摘要，再公开相应平台的 Release。

### 驱动状态与自动安装（Windows）

页面「USB 驱动」页会只读检测本机驱动状态（设备串口 / 已注册驱动 / 未安装）、最近一次安装结果与安装日志，并提供「安装 / 修复驱动」按钮。点击并确认后，程序通过 Windows UAC 以管理员身份运行随包的 `pc/resources/install_driver.ps1`，把 `pc/resources/驱动/YUGE_driver` 中的驱动加入驱动库，并只对 `VID_1286/257A` 的 AT 接口做定向绑定；取消 UAC 则不会做任何修改。

- 安装脚本的 SHA-256 固化在 `pc/asr1803_diag/driver.py` 中，提权前校验；修改脚本后需同步更新该常量。脚本自身还会校验固定 INF 清单哈希与驱动包 Authenticode 发布者。
- 驱动二进制不入库（`.gitignore` 忽略 `pc/resources/驱动/`）。要打包带驱动安装功能的 exe，先把厂商驱动包里的 `YUGE_driver` 目录放到 `pc/resources/驱动/YUGE_driver` 再按「可选打包」构建；缺少该目录时程序仍可运行，但驱动页会提示安装不可用。

## Android 客户端

手机连接随身 WiFi 的 Wi-Fi（或连接能访问设备地址的局域网，例如设备挂在路由器下时连接该路由器的 Wi-Fi）后即可在手机上完成自检，无需把设备接到电脑，也无需登录或任何远端服务。支持与 PC 端相同的机型：**LV01 / MF801TC**（ASR 1803 平台）。

- **只读、本地**：只调用设备的只读状态接口，不修改设备配置；不提供账号/密码输入或修改界面。
- **固定默认凭据**：访问设备只使用固件自带的默认账号 `sysadmin` / `sysadmin`，与 PC 端一致；不内置任何云端凭据或厂商密钥。若你修改过设备密码，需要先恢复设备默认值。
- **无账号、无服务器**：没有注册/登录，不上传数据，无遥测、无远端日志、不自动检查更新。
- **检查更新与一键更新**：点击「检查更新」时经原生通道访问 `api.github.com`（使用系统默认网络，不经过设备 Wi-Fi 绑定）；没有新版本时提示「当前已是最新版本」，检测到新版本时自动下载 APK、校验 SHA-256 后调起系统安装界面（首次需允许本应用「安装未知应用」）。也可打开发布页在系统浏览器手动下载。
- **网络**：仅访问设备地址（默认 `192.168.1.1`）和用户显式开启的连通性探测目标（默认关闭，默认目标 `223.5.5.5:443`）；设备状态读取与探测固定在路由到设备地址的 Wi-Fi/以太网网络上（直连设备热点或经路由器访问均可，不会落到蜂窝数据）。
- **系统要求**：Android 7.0（API 24）及以上。

### 构建环境

- JDK 17（推荐 Eclipse Temurin 17）。AGP 8.7.3 的 Lint 在 JDK 25 上无法运行，请勿使用更高版本。
- Android SDK：Platform 35 与对应 Build-Tools；无需单独安装 Gradle，仓库已包含 Gradle 8.10.2 wrapper。
- 在 `android/local.properties` 中写入本机 SDK 路径（该文件因机器而异，已被 `.gitignore` 忽略，不会提交）：

```properties
# Windows 示例（反斜杠需转义）
sdk.dir=E\:\\path\\to\\android-sdk
# macOS / Linux 示例
# sdk.dir=/path/to/android-sdk
```

### 构建与安装（debug）

```bash
cd android

# Windows
gradlew.bat :app:assembleDebug
# macOS / Linux
./gradlew :app:assembleDebug
```

产物：`android/app/build/outputs/apk/debug/app-debug.apk`。安装到已开启 USB 调试的手机：

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

也可以直接在 Android Studio 中打开 `android/` 目录运行。

### 发布签名

仓库**不包含**签名密钥。`android-v0.1.9` 使用原构建环境的调试证书。为保证覆盖安装，需要在持有原签名的受信构建环境中构建，勿在新环境生成替代证书来发布更新。不要上传或提交密钥。

发布前，分别对上版和新版 APK 执行 `apksigner verify --verbose --print-certs 文件名.apk`，确认签名验证通过且证书 SHA-256 完全一致。用 `apkanalyzer manifest application-id` 和 `apkanalyzer manifest version-code` 核对包名 `com.asr1803.diag` 与递增的 versionCode。文件摘要与证书指纹用途不同，二者都需核对。

### 使用

1. 手机连接随身 WiFi 的 Wi-Fi，或连接能访问设备地址的局域网/路由器 Wi-Fi（无需关闭蜂窝数据；自检绑定在通往设备地址的 Wi-Fi/以太网网络上发起，不会走蜂窝数据）。
2. 打开「ASR 1803 检测工具」，等待设备概览加载。
3. 点按底部「开始自检」可重新检测，展开「检测明细」查看逐项结论。

## PCC/QCI 前提

- 已安装厂商 USB 串口驱动，设备以 USB 复合模式连接；缺少驱动时可在页面「USB 驱动」页点击「安装 / 修复驱动」，在 UAC 弹窗确认后自动安装。
- PCC 读取只按 VID/PID 识别设备 AT 接口（`MI_03`/`MI_04` 优先），并用只读的 `AT` 探测确认；找不到 AT 口、AT 无响应或串口被占用（例如还开着另一个本工具页面或串口助手）时只在页面提示具体原因，不会杀进程或抢占他人串口，也不会在后台自动触发驱动安装。页面隐藏（切换标签页）或关闭时会释放串口，让当前可见的页面能正常读取。
- 串口允许的命令仅为 `AT`、`AT+CGEQOSRDP=1`、`AT+CGEQOS?`、`AT+CGTFTRDP=1`。

## 默认凭据

设备本地管理接口使用固件自带的默认账号 `sysadmin` / `sysadmin`。本工具不内置任何云端凭据或厂商密钥，也**不提供修改账号/密码的界面**；若你修改过设备密码，需要先恢复设备默认值再使用。

## 隐私

- 本地运行：无账号、无遥测、无远端日志、不自动检查更新。
- 读到的 IMEI/SN/ICCID 等只在本地页面展示；日志默认脱敏；不写入配置文件。
- 配置导出（PSM）原文只在内存中解析，提取所需字段后立即丢弃，不落盘、不进日志。
- 唯一可能的外部连接：设备地址（默认 `http://192.168.1.1`），以及用户**显式开启**的联网连通性探测目标（默认关闭，默认目标 `223.5.5.5:443`）。探测从设备所在网卡发起，只做一次 TCP 连接，不发送任何用户数据。此外，只有用户手动点击「检查更新」/「下载并更新」时，才会向 `https://api.github.com` 查询一次最新 Release，并在有新版本时从 `github.com` 下载更新包（不发送设备数据，下载后校验 SHA-256）。

## 版本

- 采用语义化版本（`MAJOR.MINOR.PATCH`），每次改动递增末位。
- 本仓库源码版本为 Windows **0.1.11** 和 Android **0.1.10**（versionCode 10）。两端独立递增，实际可下载版本见 [Releases](https://github.com/6329903/asr1803-diag/releases)。

## 许可证

本项目基于 [MIT 许可证](LICENSE) 开源。

## 声明

本项目为独立的第三方开源工具，与翱捷科技（ASR Microelectronics）无任何关联，也未经其授权或认可。名称使用前请自行确认不侵犯相关商标权。
