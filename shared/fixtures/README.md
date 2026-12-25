# 共享样本（fixtures）

本目录只存放**合成或严格脱敏**的样本，供两端（电脑端 `pc/`、Android `android/`）共用做解析与判定回归。所有值均为占位数据，不对应任何真实设备、SIM 卡或用户。

## 样本清单

| 文件 | 来源 | 脱敏方式 | 预期场景 |
|---|---|---|---|
| `status1_lv01_ok.xml` | 依据 LV01/MF801TC 实测 `status1` 的结构合成；标签与层级与真机一致，数值为虚构 | 全部字段人工填写为占位值（IMEI/SN/ICCID 均为合成号），运营商用通用名称 | `shared/expected/selfcheck_ok.json`：`status_read` 及 8 个判定项全部 `pass`，总体 `pass` |
| `mifi_device_lv01_ok.cfg` | 依据 PSM 导出中 `WMG88.wlan_settings.*` 两行的格式合成 | 只保留 `elink_interval` 一行；不含 `elink_limit_speed`（缺键 = 未限速）；不含任何 SSID/PSK/管理员/TR-069 字段 | 与上面的 status1 组合：`interval` = 1800 分钟，`limit` = 未读取到（正常，未限速），均 `pass` |
| `status1_lv01_battery_fail.xml` | 同 `status1_lv01_ok.xml`，仅 `Battery_voltage` 为 5 | 同左（数值为虚构） | 与配置读取失败组合：`shared/expected/selfcheck_fail_config_unread.json`（`battery` fail，总体 fail） |
| `status1_lv01_battery_warn.xml` | 同 `status1_lv01_ok.xml`，仅 `Battery_voltage` 为 20 | 同左（数值为虚构） | 与配置读取失败组合：`shared/expected/selfcheck_warn_config_unread.json`（`battery` warn，总体 warn） |
| `status1_rgw_ok.xml` | 依据「ASR 管理后台」风格固件（`<RGW>`）实测 `status1` 的结构合成；标签与层级与真机一致，数值为虚构 | 全部字段人工填写为占位值（IMEI/SN/ICCID 为合成号，运营商用英文通用名） | `shared/expected/selfcheck_rgw_ok.json`：`<RGW>` 状态文档解析与自检期望结果（`status_read` 及判定项）；同时覆盖信号格/充电/流量等换算 |
| `at_cgeqosrdp_4seg.txt` | 依据 PC 端 PCC/QCI 检测的 AT 返回合成，4 段格式 | 无敏感字段；AMBR 为示例数值 | 仅用于电脑端串口解析测试（Task 5 / Task 10），不参与自检期望结果 |

样本入库前的处理要求：人工复核 + `scripts/leak_scan.py` 扫描通过。

## 脱敏矩阵

以下信息**绝不**进入本仓库的样本、期望文件、测试或文档：

| 字段 | 处理方式 |
|---|---|
| IMEI | 替换为合成号（如 `860000000000001`） |
| ICCID | 替换为合成号（如 `89860000000000000001`） |
| SN | 替换为占位串（如 `SNTEST0001`） |
| MSISDN（手机号） | 全部删除，不保留 |
| MAC / BSSID | 全部删除，不保留 |
| SSID | 全部删除，不保留 |
| 公网 IP | 全部删除；仅保留允许的本机/设备/探测目标地址 |
| Wi-Fi PSK | 全部删除，不保留 |
| 管理员凭据 | 全部删除，不保留 |
| TR-069 凭据与服务器信息 | 全部删除，不保留 |

PSM 配置**只提交提取后的两行**（`elink_limit_speed`、`elink_interval`），绝不提交完整配置；原始 PSM 文本只在内存中解析，提取后立即丢弃，不落盘、不写日志、不进样本。
