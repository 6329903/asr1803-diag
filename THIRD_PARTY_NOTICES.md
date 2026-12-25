# 第三方组件与许可证

本工具在运行时和（可选）打包时使用以下第三方组件。电脑端版本取自仓库当前虚拟环境的实际安装版本，运行时依赖同时锁定在 [`pc/requirements.txt`](pc/requirements.txt) 与 [`pc/requirements-optional.txt`](pc/requirements-optional.txt)；Android 客户端依赖锁定在 [`android/app/build.gradle`](android/app/build.gradle)。

## 运行时依赖

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [requests](https://pypi.org/project/requests/) | 2.32.3 | Apache-2.0 | 与设备本地 HTTP 接口通信 |
| [urllib3](https://pypi.org/project/urllib3/) | 2.8.0 | MIT | requests 的 HTTP 传输层（间接依赖） |
| [certifi](https://pypi.org/project/certifi/) | 2026.11.20 | MPL-2.0 | CA 根证书包（间接依赖） |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/) | 3.5.3 | MIT | 字符集检测（间接依赖） |
| [idna](https://pypi.org/project/idna/) | 3.21 | BSD-3-Clause | 国际化域名处理（间接依赖） |
| [defusedxml](https://pypi.org/project/defusedxml/) | 0.7.1 | PSF-2.0 | 安全解析设备返回的 XML，抵御 XXE / billion-laughs |

## 可选依赖

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [pyserial](https://pypi.org/project/pyserial/) | 3.5 | BSD-3-Clause | 可选的 AT 串口访问（PCC/QCI 功能）；缺失时该功能降级 |

## 仅打包时使用（不随运行时发布为库）

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [PyInstaller](https://pypi.org/project/pyinstaller/) | 未锁定（按需安装） | GPL-2.0-or-later，含 bootloader 例外 | 可选，用于生成单文件可执行程序；不参与运行时代码 |

## Android 客户端运行时依赖

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [Gson](https://github.com/google/gson) | 2.11.0 | Apache-2.0 | Android 客户端读取 `rules.json` 与生成桥/自检结果 JSON |

## 仅测试时使用（不随发布产物分发）

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [JUnit 4](https://junit.org/junit4/) | 4.13.2 | EPL-1.0 | Android 单元测试框架 |

## 说明

- 各组件版权归其各自作者所有；完整许可证文本以对应上游发布包为准。
- 公开源码仓库不包含厂商 USB 驱动二进制、私有 CA 或签名密钥。Windows 发布包可在 `pc/resources/驱动/` 本地附带厂商驱动包（`YUGE_driver`，版权归原厂商所有），仅在用户通过 UAC 确认后由安装脚本安装。
