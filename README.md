# ASR 1803 检测工具

一个**只读**的随身 WiFi 状态检测工具，支持 Windows 电脑和 Android 手机。连接设备后，它会读取设备信息、SIM 状态、信号、电量、限速参数等并给出自检结论；设备通过 USB 连接时，还可以读取 LTE 的 PCC/QCI 与速率档位。

- **只读**：不修改设备配置，不提供改密码、刷机或改参数的功能。
- **本地**：无账号、无遥测、无远端日志，不自动检查更新。
- **开源**：[MIT](LICENSE)。

适用于 ASR 1803 平台的 **LV01 / MF801TC** 等机型。本项目是独立的第三方工具，与翱捷科技（ASR Microelectronics）无关联，也未经其授权或认可。

## 下载安装

从 [GitHub Releases](https://github.com/6329903/asr1803-diag/releases) 下载。电脑版与手机版分开发布，请选版本号最高的**正式版**。

| 平台 | 标签前缀 | 文件 | 说明 |
| --- | --- | --- | --- |
| Windows 10/11 x64 | `pc-v` | `asr1803-diag.exe` | 单文件免安装，双击运行（未做代码签名） |
| Android 7.0+ | `android-v` | `asr1803-diag.apk` | 由系统确认安装，首次需允许「安装未知应用」 |

- 下载后核对 SHA-256（PowerShell：`Get-FileHash .\asr1803-diag.exe -Algorithm SHA256`），与该版本 Release 附件的摘要一致再运行。
- 软件内「检查更新」只在手动点击时访问 GitHub，有新版本时自动下载、校验 SHA-256 并安装。
- 各版本改动见 [更新日志](CHANGELOG.md)。

## 界面

| 电脑版 | 手机版 |
| --- | --- |
| ![电脑版](docs/desktop.png) | <img src="docs/mobile.png" alt="手机版" width="225"> |

截图为本地模拟页面，设备标识与读数均为示例。

## 使用

1. 电脑或手机连上设备的 Wi-Fi，或连到能访问设备地址的局域网（默认 `http://192.168.1.1`，可在设置中修改）。
2. 电脑端点「刷新设备」，手机端点「刷新」，查看设备概览。
3. 点「开始自检」生成报告，查看逐项结论与明细。

设备本地接口使用固件默认账号 `sysadmin` / `sysadmin`；如果改过设备密码，需要先恢复默认值。

## 功能

- **自检**：检查设备状态、IMEI/SN/ICCID、信号、电量、限速字段、上报间隔、SIM 卡槽与可选的连通性，给出 `pass / warn / fail / info / unknown` 结论。规则见 [`shared/rules.json`](shared/rules.json)，兼容 `<status1>` 与 `<RGW>` 两种固件格式。
- **PCC/QCI（可选）**：设备以 USB 复合模式连接且已安装厂商串口驱动时，读取 QCI、上下行 AMBR 与速率档位；缺少依赖或串口时自动跳过，不影响自检。
- **驱动安装（Windows）**：页面显示 USB 驱动状态，可一键「安装 / 修复驱动」（需在 UAC 弹窗确认），只安装清单内的 WHQL 驱动。
- **检查更新**：手动检查 GitHub Releases，自动下载、校验并更新。
- **命令行**：`--selfcheck --json` 输出结构化结果，方便脚本调用。

## 从源码运行（PC）

环境：Windows 10/11 x64、Python 3.10+（运行时依赖 `requests` 与 `defusedxml`，`pyserial` 为可选）。

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r pc/requirements.txt
# 需要 PCC/QCI 时再安装：.venv/Scripts/python.exe -m pip install -r pc/requirements-optional.txt
cd pc
../.venv/Scripts/python.exe -m asr1803_diag
```

常用命令：

```bash
# 只启动本地页面，不自动打开浏览器
../.venv/Scripts/python.exe -m asr1803_diag --serve --no-browser
# 命令行自检并输出 JSON
../.venv/Scripts/python.exe -m asr1803_diag --selfcheck --json
# 指定设备地址
../.venv/Scripts/python.exe -m asr1803_diag --selfcheck --json --device-url http://192.168.1.1
# 从 AT 串口读取一次 PCC/QCI
../.venv/Scripts/python.exe -m asr1803_diag --pcc
```

其他参数：`--config PATH`（指定配置文件）、`--version`（显示版本）。配置文件默认在 `%APPDATA%/asr1803-diag/config.json`，只保存设备地址等设置，不保存账号或密码。

### 打包为 exe

```bash
pip install pyinstaller
pyinstaller pc/packaging/asr1803_diag.spec --noconfirm
```

产物为 `dist/asr1803-diag.exe`。要带驱动安装功能，需先把厂商驱动包里的 `YUGE_driver` 目录放到 `pc/resources/驱动/YUGE_driver`（驱动二进制不入库）。

## Android 客户端

功能与电脑版一致，手机连上设备 Wi-Fi 或可访问设备的局域网即可自检；读取固定在通往设备的 Wi-Fi/以太网网络上进行，不会走蜂窝数据。

构建需要 JDK 17 与 Android SDK Platform 35，并在 `android/local.properties` 中写入 `sdk.dir=...`。

```bash
cd android
gradlew.bat :app:assembleDebug        # Windows；macOS / Linux 用 ./gradlew
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

仓库不包含签名密钥；已发布 APK 沿用原调试证书签名，覆盖安装需要相同的签名证书。发布前用 `apksigner` 核对证书指纹和版本号。

## 隐私与联网

- 默认只访问设备地址；读到的 IMEI/SN/ICCID 只在本地展示，日志默认脱敏，不写入配置。
- 可选的联网连通性探测（默认关闭，默认探测 `223.5.5.5:443`）只建立一次 TCP 连接，不发送任何数据。
- 只有手动点击「检查更新」时才访问 `api.github.com` / `github.com`，不发送设备数据。

## 发布说明

电脑版与手机版独立发版：电脑版标签为 `pc-vX.Y.Z`，手机版为 `android-vX.Y.Z`，互不影响。Release 附件需带 SHA-256 摘要（通过 GitHub 网页或 API 上传时会自动生成）。

## 版本

源码当前版本：Windows **0.1.12**，Android **0.1.10**（versionCode 10）。可下载版本以 [Releases](https://github.com/6329903/asr1803-diag/releases) 为准。

## 许可证

本项目基于 [MIT 许可证](LICENSE) 开源。更多技术细节见 [docs/](docs/)。
