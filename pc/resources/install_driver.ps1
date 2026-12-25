#requires -Version 5.1
<#
  ASR 1803 检测工具 · USB 驱动自动安装
  ---------------------------------------------------------------
  流程：
    1. 把固定清单中的 INF 预装进系统驱动库（pnputil /add-driver，不带
       /install，因此不会把在场的第三方高通 05C6 设备强行绑定）；只对
       VID_1286/257A 的 AT 接口做定向强制绑定
    2. 等串口出现；没出现就找出"该是 AT 口但没绑上"的接口，强制绑定
    3. 绑定后对比串口集合验证，成功即止
    4. 直接绑定失败时，仅定向重启该接口一次再重绑（不做全量设备扫描）
    5. 仍不成功则给出手动步骤

  用法：
    安装 / 修复驱动（程序界面）       （推荐，会弹一次管理员确认）
    powershell -File install_driver.ps1 -Check          只检测，不改系统
    powershell -File install_driver.ps1 -Target MI_04   只绑指定接口
    powershell -File install_driver.ps1 -TestForce <实例ID>
    powershell -File install_driver.ps1 -Remove         从驱动库卸载本工具的驱动包
    powershell -File install_driver.ps1 -ResultFile <结果文件路径>
    powershell -File install_driver.ps1 -ExpectedScriptSha256 <构建清单哈希>

  结果文件 RESULT= 统一为：OK / MANUAL / REBOOT_REQUIRED / ELEVATION_DENIED
  退出码：0=串口就绪   2=仅检测且未安装   3=自动安装未成功（需手动）
          4=驱动已安装但需要重启   5=提权被取消/未安装

  安全说明：
    * 提权不再从磁盘重读本 .ps1：父进程读取脚本内容，压缩后写入随机命名的
      临时负载文件，并把负载 SHA-256 写进 -EncodedCommand 的引导命令；管理员
      子进程只读一次负载并校验哈希后才执行，攻击者替换磁盘上的 .ps1 不再生效。
    * 可用 -ExpectedScriptSha256 传入构建时清单里的本脚本哈希，进一步拦截
      启动前被预替换的脚本（由调用方/打包器提供可信值；PC 客户端已内置）。
    * 只安装固定清单中的 INF，并逐个校验 SHA-256；不再枚举目录下所有 *.inf。
    * 提权安装前用 Get-AuthenticodeSignature 校验随包 .cat 目录签名，发布者
      必须是 WHQL（Microsoft Windows Hardware Compatibility Publisher）或在
      $script:PinnedPublisherThumbprints 中显式固定的厂商证书指纹；校验失败
      一律以 MANUAL 结束，不写入驱动库。
    * 同一时间只允许一个驱动安装（命名互斥量）；-Remove 提供卸载入口。
#>
[CmdletBinding()]
param(
    [switch]$Check,
    [string]$TestForce = '',
    [string]$Target = '',
    [string]$ResultFile = '',
    [string]$BaseDir = '',
    [string]$ExpectedScriptSha256 = '',
    [switch]$Remove,
    [switch]$Elevated
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# 脚本/驱动包根目录。提权子进程通过 -BaseDir 接收，因为脚本以 scriptblock
# 方式在内存中执行时 $PSScriptRoot/$PSCommandPath 为空。
if ($BaseDir) {
    try { $script:BaseDir = [IO.Path]::GetFullPath($BaseDir) } catch { $script:BaseDir = $BaseDir }
}
elseif ($PSScriptRoot) { $script:BaseDir = $PSScriptRoot }
elseif ($PSCommandPath) { $script:BaseDir = Split-Path -Parent $PSCommandPath }
else { $script:BaseDir = (Get-Location).Path }

# 结果与日志路径。跨账号提权时（标准用户 A 在 UAC 里输入管理员 B 的凭据），
# 提权子进程的 %TEMP% 属于 B，GUI 读不到；调用方可用 -ResultFile 指定 A 可读的路径，
# 日志写到同一目录，便于排查。未提供时保持原来的 %TEMP% 约定。
if ($ResultFile) {
    try { $ResultFile = [IO.Path]::GetFullPath($ResultFile) } catch { }
    $script:ResultFile = $ResultFile
    $logDir = Split-Path -Parent $ResultFile
    if (-not $logDir) { $logDir = (Get-Location).Path }
    $script:LogPath = Join-Path $logDir 'yuga_driver_install.log'
}
else {
    $script:LogPath = Join-Path $env:TEMP 'yuga_driver_install.log'
    $script:ResultFile = Join-Path $env:TEMP 'mifi_driver_result.txt'
}
foreach ($p in @($script:LogPath, $script:ResultFile)) {
    try {
        $d = Split-Path -Parent $p
        if ($d -and -not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    }
    catch { }
}
$script:InfDir = ''
$script:AtInf = ''
$script:PortBefore = @{}

# ============================================================ 安全常量与互斥
# 固定 INF 清单：只预装这两个包，且必须与内置 SHA-256 完全一致。
# 驱动包升级时必须同步更新这里的哈希（由构建/发布环节负责），并同步更新
# pc/app.py 的 INSTALL_DRIVER_PS1_SHA256（tests 会校验两者一致）。
# 注意：qcser.inf 仍声明部分 VID_05C6 硬件 ID（厂商 WHQL 包无法改，改了会
# 破坏 .cat 签名），因此这里只做 /add-driver（不带 /install）：不绑定在场的
# EDL/QFIL/ADB 等第三方设备；随后的 SetupDi 强制绑定只针对 VID_1286/257A。
$script:InfManifest = [ordered]@{
    'qcser.inf'  = 'fc956268174dcc50a60e7daa91d7a0885210b30bc7e81387cc48dc889c14c4eb'
    'qcwwan.inf' = '7d79a55dd4821f1be620f4704d602dc6d1bae269bb924f1047b923704d171b1a'
}
# Authenticode 发布者固定：WHQL 签名者或显式固定的厂商证书指纹（大写十六进制）。
$script:AllowedCatalogPublishers = @(
    'Microsoft Windows Hardware Compatibility Publisher',
    'Microsoft Windows'
)
$script:PinnedPublisherThumbprints = @(
    '1ACC8A981FDE2469C67AD74E39C068E48C5ABDB8', # Qualcomm Technologies, Inc. (qcusbser.sys / qcusbfilter.sys)
    '6C0CBE4B38E2394F9ED6C4E3E8987C3187126497'  # 翱捷科技（上海）有限公司 (mdiagusb.sys)
)
$script:InstallMutex = $null
$script:InstallMutexOwned = $false

function Enter-InstallMutex {
    try {
        $script:InstallMutex = New-Object System.Threading.Mutex($false, 'Global\Asr1803DiagDriverInstall')
        $script:InstallMutexOwned = $script:InstallMutex.WaitOne(0, $false)
    }
    catch {
        # 极端情况下无法创建全局互斥量：记录后继续，单机安装仍可完成。
        Log ('互斥量创建失败，继续执行：' + $_.Exception.Message)
        $script:InstallMutexOwned = $true
        return $true
    }
    return $script:InstallMutexOwned
}

function Exit-InstallMutex {
    if ($script:InstallMutex) {
        if ($script:InstallMutexOwned) {
            try { $script:InstallMutex.ReleaseMutex() } catch { }
        }
        try { $script:InstallMutex.Dispose() } catch { }
        $script:InstallMutexOwned = $false
    }
}

function Complete([string]$Code, [int]$ExitCode) {
    Result $Code
    Exit-InstallMutex
    exit $ExitCode
}

# 清理上次提权被拒绝/失败后遗留的负载文件（只删本脚本命名、超过 1 小时的）。
foreach ($cleanDir in @($env:PUBLIC, $env:TEMP)) {
    if (-not $cleanDir) { continue }
    try {
        Get-ChildItem -LiteralPath $cleanDir -Filter 'asr1803_drv_payload_*.bin' -File -ErrorAction SilentlyContinue |
            Where-Object { $_.LastWriteTime -lt (Get-Date).AddHours(-1) } |
            Remove-Item -Force -ErrorAction SilentlyContinue
    }
    catch { }
}

# ============================================================ 输出与日志
$script:TAGS = @{
    OK   = '【通过】'
    WARN = '【注意】'
    FAIL = '【失败】'
    INFO = '【信息】'
    SKIP = '【跳过】'
}

function Get-CharWidth([int]$Code) {
    if ($Code -ge 0x1100 -and $Code -le 0x115F) { return 2 }
    if ($Code -ge 0x2E80 -and $Code -le 0xA4CF) { return 2 }
    if ($Code -ge 0xAC00 -and $Code -le 0xD7A3) { return 2 }
    if ($Code -ge 0xF900 -and $Code -le 0xFAFF) { return 2 }
    if ($Code -ge 0xFE30 -and $Code -le 0xFE6F) { return 2 }
    if ($Code -ge 0xFF00 -and $Code -le 0xFF60) { return 2 }
    if ($Code -ge 0xFFE0 -and $Code -le 0xFFE6) { return 2 }
    return 1
}

function Get-DW([string]$Text) {
    $n = 0
    foreach ($ch in $Text.ToCharArray()) { $n += Get-CharWidth ([int]$ch) }
    return $n
}

function PadD([string]$Text, [int]$Width) {
    $d = Get-DW $Text
    if ($d -ge $Width) { return $Text }
    return $Text + (' ' * ($Width - $d))
}

function CutD([string]$Text, [int]$Width) {
    if ((Get-DW $Text) -le $Width) { return $Text }
    $out = ''
    $used = 0
    foreach ($ch in $Text.ToCharArray()) {
        $cw = Get-CharWidth ([int]$ch)
        if ($used + $cw -gt ($Width - 1)) { break }
        $out += $ch
        $used += $cw
    }
    return $out + '…'
}

function Log([string]$Message) {
    $line = '[' + (Get-Date -Format 'HH:mm:ss') + '] ' + $Message
    Write-Host $line -ForegroundColor DarkGray
    try { Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8 } catch { }
}

function W([string]$Text, [string]$Color = 'Gray') {
    Write-Host $Text -ForegroundColor $Color
    try { Add-Content -LiteralPath $script:LogPath -Value $Text -Encoding UTF8 } catch { }
}

function Banner {
    param([string]$Title, [string]$Sub = '')
    $line = '═' * 64
    W ''
    W $line 'Cyan'
    W ('  ' + $Title) 'Cyan'
    if ($Sub) { W ('  ' + $Sub) 'DarkCyan' }
    W $line 'Cyan'
}

function Section([string]$Title) {
    W ''
    $head = '── ' + $Title + ' '
    $fill = 64 - (Get-DW $head)
    if ($fill -lt 3) { $fill = 3 }
    W ($head + ('─' * $fill)) 'DarkCyan'
}

function Item {
    param([string]$Name, [string]$Detail = '', [string]$Status = 'INFO', [string]$Color = '')
    if (-not $Color) {
        if ($Status -eq 'OK') { $Color = 'Green' }
        elseif ($Status -eq 'WARN') { $Color = 'Yellow' }
        elseif ($Status -eq 'FAIL') { $Color = 'Red' }
        elseif ($Status -eq 'SKIP') { $Color = 'DarkGray' }
        else { $Color = 'Gray' }
    }
    $tag = $script:TAGS[$Status]
    if (-not $tag) { $tag = $script:TAGS['INFO'] }
    $head = '  ' + $tag + ' ' + (PadD $Name 12) + ' '
    if ($Detail) { W ($head + $Detail) $Color } else { W $head.TrimEnd() $Color }
}

function Note([string]$Text, [string]$Color = 'DarkGray') {
    W ('      ' + $Text) $Color
}

function Result([string]$Code) {
    $payload = 'RESULT=' + $Code + "`r`n" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "`r`nLOG=" + $script:LogPath
    $target = $script:ResultFile
    try {
        [IO.File]::WriteAllText($target, $payload, (New-Object Text.UTF8Encoding($true)))
    }
    catch {
        $fallback = Join-Path $env:TEMP 'mifi_driver_result.txt'
        if ($target -ne $fallback) {
            try {
                [IO.File]::WriteAllText($fallback, $payload, (New-Object Text.UTF8Encoding($true)))
                W ('  结果文件写入失败，已改用：' + $fallback) 'Yellow'
            }
            catch { W ('  结果文件写入失败：' + $_.Exception.Message) 'Yellow' }
        }
        else {
            W ('  结果文件写入失败：' + $_.Exception.Message) 'Yellow'
        }
    }
    $color = 'Green'
    if ($Code -ne 'OK') { $color = 'Yellow' }
    W ('RESULT=' + $Code) $color
}

function Write-ManualHelp {
    W ''
    W '  请手动指定一次（以后插上就自动可用）：' 'Yellow'
    W '    1. 右键「开始」→ 设备管理器'
    W '    2. 找到带黄色感叹号的 YUGA / 未知设备，右键 → 更新驱动程序'
    W '    3. 选「浏览我的电脑」→「让我从计算机上的可用驱动程序列表中选取」'
    W '    4. 点「从磁盘安装」，选择：'
    W ('       ' + $script:AtInf)
    W '    5. 取消勾选「显示兼容硬件」，在列表里选 YUGA HS-USB AT，继续安装'
    W ''
    W ('  详细日志：' + $script:LogPath)
}

# ============================================================ 基础探测
function Is-Admin {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $pr = New-Object Security.Principal.WindowsPrincipal($id)
        return $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch { return $false }
}

function Get-SerialComm {
    $out = @()
    try {
        $v = Get-ItemProperty 'HKLM:\HARDWARE\DEVICEMAP\SERIALCOMM' -ErrorAction Stop
        foreach ($p in $v.PSObject.Properties) {
            if ([string]$p.Name -like 'PS*') { continue }
            $out += [pscustomobject]@{ Device = [string]$p.Name; Port = [string]$p.Value }
        }
    }
    catch { }
    return $out
}

function Get-MifiPorts {
    $hints = 'QCUSB|YUGA|Quectel|4E3C|4E31'
    return @(Get-SerialComm | Where-Object { $_.Device -match $hints })
}

function Get-PortSet {
    $set = @{}
    foreach ($p in (Get-SerialComm)) { if ($p.Port) { $set[$p.Port] = $true } }
    return $set
}

function New-PortSince([hashtable]$Before) {
    # Only accept a newly-created YUGA/Quectel serial port. A random COM port
    # appearing during installation must not be reported as driver success.
    foreach ($p in (Get-MifiPorts)) {
        if ($p.Port -and -not $Before.ContainsKey($p.Port)) { return $p.Port }
    }
    return ''
}

function Get-MifiDevices {
    $list = New-Object System.Collections.ArrayList
    try {
        $pnp = Get-CimInstance -ClassName Win32_PnPEntity -ErrorAction Stop |
            Where-Object { $_.DeviceID -match '^USB\\VID_(1286|257A)' }
        foreach ($d in $pnp) {
            [void]$list.Add([pscustomobject]@{
                    DeviceID = [string]$d.DeviceID
                    Name     = [string]$d.Name
                    Class    = [string]$d.PNPClass
                    Service  = [string]$d.Service
                    ErrCode  = [int]$d.ConfigManagerErrorCode
                })
        }
        return $list
    }
    catch { }

    # 退路：直接读注册表（不需要 WMI）
    try {
        foreach ($vid in @('VID_1286', 'VID_257A')) {
            $root = 'HKLM:\SYSTEM\CurrentControlSet\Enum\USB'
            $keys = Get-ChildItem -Path $root -ErrorAction SilentlyContinue |
                Where-Object { $_.PSChildName -like ($vid + '*') }
            foreach ($k in $keys) {
                foreach ($i in (Get-ChildItem -Path $k.PSPath -ErrorAction SilentlyContinue)) {
                    $v = Get-ItemProperty -Path $i.PSPath -ErrorAction SilentlyContinue
                    if (-not $v) { continue }
                    [void]$list.Add([pscustomobject]@{
                            DeviceID = 'USB\' + $k.PSChildName + '\' + $i.PSChildName
                            Name     = [string]$v.DeviceDesc
                            Class    = [string]$v.ClassGUID
                            Service  = [string]$v.Service
                            ErrCode  = 0
                        })
                }
            }
        }
    }
    catch { }
    return $list
}

function Get-BindCandidates {
    param($Devices, [string]$Target)

    # Force-bind only an interface explicitly identified as AT. Error-code-only
    # matching can select MI_06 diagnostic/RNDIS interfaces on this device.
    $mi = @($Devices | Where-Object {
        $_.DeviceID -match '&MI_' -and $_.Name -match '\bAT\b'
    })
    if ($Target) {
        $hit = @($mi | Where-Object { $_.DeviceID -match [regex]::Escape($Target) })
        if ($hit.Count -gt 0) { return $hit }
        Log ('-Target "' + $Target + '" 没匹配到 AT 接口，按 AT 接口默认顺序继续')
    }

    $scored = @()
    foreach ($d in $mi) {
        $s = 0
        if ($d.ErrCode -ne 0) { $s += 2 }
        if ($d.Name -match '\bAT\b') { $s += 8 }
        if ($d.Name -match 'Diag') { $s -= 6 }
        if ($d.Service -match 'usbrndis6|usb8023|qcusbwwan') { $s += 2 }
        $scored += [pscustomobject]@{ Dev = $d; Score = $s }
    }
    return @($scored | Sort-Object Score -Descending | ForEach-Object { $_.Dev })
}

# ============================================================ 强制绑定组件
$forceSrc = @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class AtForceBinder
{
    const uint SPDIT_CLASSDRIVER = 1;
    // setupapi.h: DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800.
    // 0x00008000 is DI_FLAGSEX_NO_DRVREG_MODIFY, not this flag.
    const uint DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800;
    const uint DI_QUIETINSTALL = 0x00800000;
    const int DEVINFO_SIZE = 32;
    const int INSTALLPARAMS_SIZE = 584;
    const int DRVINFO_SIZE = 1568;

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SetupDiGetINFClass(string inf, out Guid classGuid, StringBuilder className,
                                          uint classNameSize, out uint requiredSize);
    [DllImport("setupapi.dll", SetLastError = true)]
    static extern IntPtr SetupDiCreateDeviceInfoList(IntPtr classGuid, IntPtr hwndParent);
    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SetupDiOpenDeviceInfo(IntPtr set, string instanceId, IntPtr hwndParent,
                                             uint openFlags, IntPtr deviceInfoData);
    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SetupDiSetDeviceInstallParams(IntPtr set, IntPtr deviceInfoData, IntPtr installParams);
    [DllImport("setupapi.dll", SetLastError = true)]
    static extern bool SetupDiBuildDriverInfoList(IntPtr set, IntPtr deviceInfoData, uint driverType);
    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SetupDiEnumDriverInfo(IntPtr set, IntPtr deviceInfoData, uint driverType,
                                             uint memberIndex, IntPtr driverInfoData);
    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SetupDiSetSelectedDriver(IntPtr set, IntPtr deviceInfoData, IntPtr driverInfoData);
    [DllImport("setupapi.dll", SetLastError = true)]
    static extern bool SetupDiDestroyDeviceInfoList(IntPtr set);
    [DllImport("newdev.dll", SetLastError = true)]
    static extern bool DiInstallDevice(IntPtr hwndParent, IntPtr deviceInfoSet, IntPtr deviceInfoData,
                                       IntPtr driverInfoData, uint flags, out bool needReboot);

    static string Err(string step) { int e = Marshal.GetLastWin32Error(); return "ERR " + step + " win32=" + e + " (0x" + unchecked((uint)e).ToString("X8") + ")"; }
    static void Zero(IntPtr p, int n) { for (int i = 0; i < n; i++) Marshal.WriteByte(p, i, 0); }

    public static string Install(string infPath, string instanceId)
    {
        Guid classGuid;
        var clsName = new StringBuilder(256);
        uint required;
        if (!SetupDiGetINFClass(infPath, out classGuid, clsName, 256, out required))
            return Err("GetINFClass");

        // The device can have no class yet (ConfigManagerErrorCode 28). Use an unbound set so OpenDeviceInfo can attach it before driver selection.
        IntPtr set = SetupDiCreateDeviceInfoList(IntPtr.Zero, IntPtr.Zero);
        if (set == IntPtr.Zero || set == (IntPtr)(-1)) return Err("CreateDeviceInfoList");

        IntPtr did = IntPtr.Zero, ip = IntPtr.Zero, chosen = IntPtr.Zero;
        try
        {
            did = Marshal.AllocHGlobal(DEVINFO_SIZE);
            Zero(did, DEVINFO_SIZE);
            Marshal.WriteInt32(did, 0, DEVINFO_SIZE);
            if (!SetupDiOpenDeviceInfo(set, instanceId, IntPtr.Zero, 0, did)) return Err("OpenDeviceInfo");

            ip = Marshal.AllocHGlobal(INSTALLPARAMS_SIZE);
            Zero(ip, INSTALLPARAMS_SIZE);
            Marshal.WriteInt32(ip, 0, INSTALLPARAMS_SIZE);
            Marshal.WriteInt32(ip, 4, (int)DI_QUIETINSTALL);
            Marshal.WriteInt32(ip, 8, (int)DI_FLAGSEX_ALLOWEXCLUDEDDRVS);
            string dir = System.IO.Path.GetDirectoryName(infPath);
            for (int i = 0; i < 259 && i < dir.Length; i++) Marshal.WriteInt16(ip, 60 + i * 2, (short)dir[i]);
            if (!SetupDiSetDeviceInstallParams(set, did, ip)) return Err("SetDeviceInstallParams");
            if (!SetupDiBuildDriverInfoList(set, did, SPDIT_CLASSDRIVER)) return Err("BuildDriverInfoList");

            string chosenDesc = null;
            for (uint idx = 0; idx < 2000; idx++)
            {
                IntPtr cand = Marshal.AllocHGlobal(DRVINFO_SIZE);
                Zero(cand, DRVINFO_SIZE);
                Marshal.WriteInt32(cand, 0, DRVINFO_SIZE);
                Marshal.WriteInt32(cand, 4, (int)SPDIT_CLASSDRIVER);
                if (!SetupDiEnumDriverInfo(set, did, SPDIT_CLASSDRIVER, idx, cand))
                {
                    Marshal.FreeHGlobal(cand);
                    break;
                }
                string d = Marshal.PtrToStringUni(IntPtr.Add(cand, 16));
                bool isAt = d != null && d.IndexOf("AT", StringComparison.OrdinalIgnoreCase) >= 0;
                bool isPid = d != null && (d.IndexOf("4E3C", StringComparison.OrdinalIgnoreCase) >= 0 ||
                                           d.IndexOf("4E31", StringComparison.OrdinalIgnoreCase) >= 0);
                if (isAt && isPid) { chosenDesc = d; chosen = cand; break; }
                if (isAt && chosenDesc == null) { chosenDesc = d; chosen = cand; }
                else { Marshal.FreeHGlobal(cand); }
            }
            if (chosen == IntPtr.Zero) return "ERR no AT model in INF";

            if (!SetupDiSetSelectedDriver(set, did, chosen)) return Err("SetSelectedDriver");
            bool reboot;
            if (!DiInstallDevice(IntPtr.Zero, set, did, chosen, 0, out reboot)) return Err("DiInstallDevice");
            return "OK model=" + chosenDesc + " reboot=" + reboot;
        }
        finally
        {
            if (chosen != IntPtr.Zero) Marshal.FreeHGlobal(chosen);
            if (ip != IntPtr.Zero) Marshal.FreeHGlobal(ip);
            if (did != IntPtr.Zero) Marshal.FreeHGlobal(did);
            SetupDiDestroyDeviceInfoList(set);
        }
    }
}
'@

# ============================================================ 定位 INF
# 校验固定 INF 清单：返回通过哈希校验的 INF 绝对路径；任一缺失/被篡改则抛错。
function Get-InfManifestPaths {
    $dir = Join-Path $script:BaseDir '驱动\YUGE_driver'
    $list = @()
    foreach ($name in @($script:InfManifest.Keys)) {
        $path = Join-Path $dir $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw ('缺少驱动文件：' + $name)
        }
        $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $script:InfManifest[$name]) {
            throw ('驱动文件哈希不匹配：' + $name + '（文件被篡改，或版本与内置清单不一致）')
        }
        $list += (Resolve-Path -LiteralPath $path).Path
    }
    return $list
}

function Test-TrustedSigner {
    param($Signature)
    if ($null -eq $Signature -or -not $Signature.SignerCertificate) { return $false }
    $subject = [string]$Signature.SignerCertificate.Subject
    $thumb = ([string]$Signature.SignerCertificate.Thumbprint).ToUpperInvariant()
    foreach ($name in $script:AllowedCatalogPublishers) {
        if ($subject -like ('*' + $name + '*')) { return $true }
    }
    if ($thumb) {
        foreach ($pinned in $script:PinnedPublisherThumbprints) {
            if ($thumb -eq $pinned.ToUpperInvariant()) { return $true }
        }
    }
    return $false
}

# 校验驱动包 Authenticode 目录签名并固定发布者（BYOVD/供应链纵深防御）。
# .cat 必须全部 Valid 且签名者在允许列表；.sys 若带内嵌签名也做同样校验
# （WHQL 包里的 .sys 通常由 .cat 覆盖；未预装 .cat 的新机上 Get-AuthenticodeSignature
# 会回退读取 .sys 内嵌的原厂签名，因此需同时校验 AllowedCatalogPublishers 与 PinnedPublisherThumbprints）。
function Test-DriverCatalogTrust {
    $dir = Join-Path $script:BaseDir '驱动\YUGE_driver'
    $cats = @(Get-ChildItem -LiteralPath $dir -Filter *.cat -File -ErrorAction SilentlyContinue)
    if ($cats.Count -eq 0) {
        return @{ Ok = $false; Message = '驱动目录缺少 .cat 目录签名文件' }
    }
    foreach ($cat in $cats) {
        $sig = $null
        try { $sig = Get-AuthenticodeSignature -LiteralPath $cat.FullName -ErrorAction Stop }
        catch { return @{ Ok = $false; Message = ('无法读取签名：' + $cat.Name + ' / ' + $_.Exception.Message) } }
        if ($null -eq $sig -or $sig.Status -ne 'Valid') {
            $state = ''
            if ($null -ne $sig) { $state = [string]$sig.Status }
            return @{ Ok = $false; Message = ('目录签名无效：' + $cat.Name + ' / ' + $state) }
        }
        if (-not (Test-TrustedSigner $sig)) {
            $subject = if ($sig.SignerCertificate) { [string]$sig.SignerCertificate.Subject } else { '' }
            return @{ Ok = $false; Message = ('目录签名发布者不在允许列表：' + $cat.Name + ' / ' + $subject) }
        }
    }
    $sysFiles = @(Get-ChildItem -LiteralPath $dir -Filter *.sys -File -Recurse -ErrorAction SilentlyContinue)
    foreach ($sys in $sysFiles) {
        $ss = $null
        try { $ss = Get-AuthenticodeSignature -LiteralPath $sys.FullName -ErrorAction Stop } catch { continue }
        if ($null -eq $ss -or $ss.Status -eq 'NotSigned') { continue }
        if ($ss.Status -ne 'Valid') {
            return @{ Ok = $false; Message = ('驱动文件签名无效：' + $sys.Name + ' / ' + [string]$ss.Status) }
        }
        if (-not (Test-TrustedSigner $ss)) {
            $sub = if ($ss.SignerCertificate) { [string]$ss.SignerCertificate.Subject } else { '' }
            return @{ Ok = $false; Message = ('驱动文件发布者不在允许列表：' + $sys.Name + ' / ' + $sub) }
        }
    }
    return @{ Ok = $true; Message = ($cats.Count.ToString() + ' 个 .cat 签名有效，发布者已固定') }
}

# ============================================================ 提权
# -ExpectedScriptSha256：调用方（PC 客户端）传入构建期固化哈希，在脚本真正
# 执行前核对当前脚本文件。必须放在提权判断之外：PC 客户端经 UAC 启动的管理员
# 进程带 -Elevated 且已是管理员，旧位置的条件会让这项校验永远不执行。
# 以内存脚本块自我提权时 $PSCommandPath 为空（外层已校验脚本/负载哈希），跳过。
if ($ExpectedScriptSha256 -and $PSCommandPath) {
    $actualScriptSha = ''
    try { $actualScriptSha = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant() } catch { }
    if ($actualScriptSha -ne $ExpectedScriptSha256.Replace(':', '').ToLowerInvariant()) {
        W '  脚本哈希与构建清单不一致，拒绝运行（脚本可能已被替换）。' 'Red'
        Result 'MANUAL'
        exit 3
    }
}

# Clear stale UI result before elevation. If UAC is declined, publish that result.
Remove-Item -LiteralPath $script:ResultFile -Force -ErrorAction SilentlyContinue
$needAdmin = (-not $Check) -or ($TestForce -ne '') -or $Remove
if ($needAdmin -and -not (Is-Admin)) {
    W ''
    W '  需要管理员权限，正在请求提权（请在弹出的窗口点「是」）…' 'Yellow'
    $payloadPath = ''
    try {
        # 把脚本内容压缩后写入随机命名的负载文件，并把 SHA-256 写进提权命令。
        # 管理员子进程只读一次负载、校验哈希后才执行；不再从磁盘重读 .ps1。
        $source = [IO.File]::ReadAllText($PSCommandPath)
        $raw = [Text.Encoding]::UTF8.GetBytes($source)
        $ms = New-Object IO.MemoryStream
        $gz = New-Object IO.Compression.GZipStream($ms, [IO.Compression.CompressionMode]::Compress)
        $gz.Write($raw, 0, $raw.Length)
        $gz.Close()
        $payload = $ms.ToArray()
        $payloadSha = [BitConverter]::ToString(
            [Security.Cryptography.SHA256]::Create().ComputeHash($payload)).Replace('-', '').ToLowerInvariant()

        # Public 目录对同机其他管理员账号可读，兼容“标准用户 + 管理员凭据”的 UAC。
        $payloadDirs = @()
        if ($env:PUBLIC) { $payloadDirs += $env:PUBLIC }
        if ($env:TEMP) { $payloadDirs += $env:TEMP }
        foreach ($dir in $payloadDirs) {
            try {
                $candidate = Join-Path $dir ('asr1803_drv_payload_' + [guid]::NewGuid().ToString('N') + '.bin')
                [IO.File]::WriteAllBytes($candidate, $payload)
                $payloadPath = $candidate
                break
            }
            catch { }
        }
        if (-not $payloadPath) { throw '无法写入提权负载文件' }

        $q = {
            param([string]$s)
            return ("'" + ([string]$s).Replace("'", "''") + "'")
        }
        $invoke = '& ([scriptblock]::Create($s)) -Elevated'
        if ($Target) { $invoke += ' -Target ' + (& $q $Target) }
        if ($TestForce) { $invoke += ' -TestForce ' + (& $q $TestForce) }
        if ($Remove) { $invoke += ' -Remove' }
        if ($ResultFile) { $invoke += ' -ResultFile ' + (& $q $script:ResultFile) }
        $invoke += ' -BaseDir ' + (& $q $script:BaseDir)

        $loader = @(
            ('$p=' + (& $q $payloadPath)),
            ('$h=' + (& $q $payloadSha)),
            '$b=[IO.File]::ReadAllBytes($p)',
            'try { [IO.File]::Delete($p) } catch {}',
            'if (-not $b) { exit 9 }',
            '$sha=[Security.Cryptography.SHA256]::Create()',
            '$a=[BitConverter]::ToString($sha.ComputeHash($b)).Replace("-","").ToLowerInvariant()',
            'if ($a -ne $h) { exit 9 }',
            '$ms=New-Object IO.MemoryStream(,$b)',
            '$g=New-Object IO.Compression.GZipStream($ms,[IO.Compression.CompressionMode]::Decompress)',
            '$r=New-Object IO.StreamReader($g,[Text.Encoding]::UTF8)',
            '$s=$r.ReadToEnd()',
            $invoke
        ) -join ';'
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($loader))
        if ($encoded.Length -gt 30000) { throw '提权命令过长（超过 Windows 命令行限制）' }
        Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded
        ) -ErrorAction Stop | Out-Null
        W '  已在新窗口以管理员身份继续安装，请到新窗口看进度；本窗口可以直接关闭。' 'DarkGray'
        W '  注意：本窗口退出码 0 只表示“已成功启动管理员安装窗口”，不代表驱动已经安装成功；' 'Yellow'
        W '        安装结果请以管理员窗口和结果文件为准。' 'Yellow'
    }
    catch {
        if ($payloadPath) { try { Remove-Item -LiteralPath $payloadPath -Force -ErrorAction SilentlyContinue } catch { } }
        W '  提权被取消或失败，驱动未安装。' 'Red'
        W '  如果没看到提权弹窗：请重新点击程序里的「安装 / 修复驱动」，并在 Windows 确认窗口选择「是」。' 'Yellow'
        Result 'ELEVATION_DENIED'
        exit 5
    }
    exit 0
}

# ============================================================ 页头
$now = Get-Date
$modeText = '自动安装'
if ($Check) { $modeText = '仅检测（不改系统）' }
if ($TestForce) { $modeText = '测试强制安装' }
Banner 'ASR 1803 检测工具 · USB 驱动自动安装' ($now.ToString('yyyy-MM-dd HH:mm:ss') + '    模式：' + $modeText)
Log ('脚本目录 ' + $script:BaseDir)

# ============================================================ 端口现状
$script:PortBefore = Get-PortSet
$ports = @(Get-MifiPorts)

if ($Check) {
    if ($ports.Count -gt 0) {
        Item '串口' ('已就绪：' + (($ports | ForEach-Object { $_.Port }) -join '、')) 'OK'
        Result 'OK'
        exit 0
    }
    Item '串口' '未检测到 YUGA/QCUSB 串口' 'WARN'
    Result 'MANUAL'
    exit 2
}

# 互斥：同一时间只允许一个驱动安装/绑定流程，避免 pnputil 并发互相破坏。
if (-not $Check) {
    if (-not (Enter-InstallMutex)) {
        W ''
        Item '安装状态' '另一个驱动安装正在进行，本次已跳过；请等它结束后重试' 'WARN'
        Complete 'MANUAL' 3
    }
}

# ============================================================ 卸载模式
if ($Remove) {
    Section '卸载驱动包'
    $enum = ''
    try { $enum = (& pnputil /enum-drivers 2>&1 | Out-String) } catch { $enum = '' }
    $removed = 0
    $failed = 0
    $seen = @{}
    $pub = ''
    foreach ($line in ($enum -split "\r?\n")) {
        $pubMatch = [regex]::Match($line, '(?i)\b(oem\d+\.inf)\b')
        if ($pubMatch.Success -and ($line -match '(?i)发布名称|Published Name')) {
            $pub = $pubMatch.Groups[1].Value
            continue
        }
        if (-not $pub) { continue }
        if ($line -match '(?i)原始名称|Original Name') {
            $nameMatch = [regex]::Match($line, '(?i)(qcser\.inf|qcwwan\.inf)')
            if ($nameMatch.Success -and -not $seen.ContainsKey($pub)) {
                $seen[$pub] = $true
                $out = & pnputil /delete-driver $pub /uninstall /force 2>&1
                $code = $LASTEXITCODE
                if ($code -eq 0 -or $code -eq 259 -or $code -eq 3010) {
                    $removed++
                    Note ('已卸载 ' + $pub + '（' + $nameMatch.Groups[1].Value + '）') 'DarkGray'
                    Log ('pnputil /delete-driver ' + $pub + ' 成功，退出码 ' + $code)
                }
                else {
                    $failed++
                    Note ('卸载失败 ' + $pub + '（退出码 ' + $code + '）') 'Yellow'
                    Log ('pnputil /delete-driver ' + $pub + ' 失败：' + (($out | Out-String).Trim()))
                }
            }
            $pub = ''
        }
    }
    if ($removed -eq 0 -and $failed -eq 0) {
        Item '卸载结果' '驱动库中没有找到本工具的驱动包（qcser.inf / qcwwan.inf）' 'INFO'
        Complete 'OK' 0
    }
    if ($failed -gt 0) {
        Item '卸载结果' ($removed.ToString() + ' 个已卸载，' + $failed.ToString() + ' 个失败') 'WARN'
        Complete 'MANUAL' 3
    }
    Item '卸载结果' ($removed.ToString() + ' 个驱动包已卸载') 'OK'
    Note '如设备仍显示为 YUGA 串口，请拔插 USB 或重启后再检查。'
    Complete 'OK' 0
}

if ($TestForce) {
    Section '测试强制安装'
    $inf0 = ''
    try {
        $inf0 = @(Get-InfManifestPaths | Where-Object { $_ -like '*\qcser.inf' } | Select-Object -First 1)[0]
    }
    catch {
        Item '驱动包' $_.Exception.Message 'FAIL'
    }
    if (-not $inf0) { Item 'INF' '找不到或校验失败 qcser.inf' 'FAIL'; Complete 'MANUAL' 3 }
    $trust0 = Test-DriverCatalogTrust
    if (-not $trust0.Ok) {
        Item '签名校验' $trust0.Message 'FAIL'
        Complete 'MANUAL' 3
    }
    try { Add-Type -TypeDefinition $forceSrc -Language CSharp -ErrorAction Stop | Out-Null }
    catch { Item '组件' ('加载失败：' + $_.Exception.Message) 'FAIL'; Complete 'MANUAL' 3 }
    $r = [AtForceBinder]::Install($inf0, $TestForce)
    $rOk = $r -like 'OK*'
    $rReboot = $r -match 'reboot=True'
    Item '结果' $r $(if ($rOk) { 'OK' } else { 'WARN' })
    Log ('TestForce 返回：' + $r)
    if (-not $rOk) {
        Complete 'MANUAL' 3
    }
    if ($rReboot) {
        Note '驱动已安装，但系统提示需要重启电脑后才会生效。' 'Yellow'
        Note ('详细日志：' + $script:LogPath)
    }
    Complete 'OK' 0
}

if ($ports.Count -gt 0) {
    Item '串口' ('已就绪：' + (($ports | ForEach-Object { $_.Port }) -join '、') + '，无需安装') 'OK'
    Complete 'OK' 0
}

# ============================================================ 1 预装
Section '1. 预装驱动包'

$infs = @()
try {
    $infs = @(Get-InfManifestPaths)
}
catch {
    Item '驱动包' $_.Exception.Message 'FAIL'
    Note '驱动包缺失或被篡改，已拒绝安装；请重新获取完整安装包。'
    Complete 'MANUAL' 3
}
$infPath = @($infs | Where-Object { $_ -like '*\qcser.inf' } | Select-Object -First 1)[0]
if (-not $infPath) {
    Item '驱动包' '固定清单中没有 qcser.inf' 'FAIL'
    Complete 'MANUAL' 3
}
$script:AtInf = $infPath
$script:InfDir = Split-Path -Parent $infPath
Item 'INF' ('固定清单 ' + $infs.Count.ToString() + ' 个，SHA-256 校验通过') 'OK'

# 提权写入驱动库前固定 Authenticode 发布者；签名缺失/不匹配一律拒绝。
$trust = Test-DriverCatalogTrust
if (-not $trust.Ok) {
    Item '签名校验' $trust.Message 'FAIL'
    Note '驱动包目录签名缺失或发布者不匹配，已拒绝写入驱动库。'
    Complete 'MANUAL' 3
}
Item '签名校验' $trust.Message 'OK'

$okCount = 0
$rebootNeeded = $false
foreach ($infFull in $infs) {
    $inf = Get-Item -LiteralPath $infFull
    # 不带 /install：只把驱动包加入驱动库，不绑定当前在场的匹配设备
    # （qcser.inf 仍声明第三方 VID_05C6 EDL/ADB 硬件 ID，不能 /install）。
    $out = & pnputil /add-driver $inf.FullName 2>&1
    $code = $LASTEXITCODE
    $outText = (($out | Out-String).Trim())
    if ($code -eq 0 -or $code -eq 259 -or $code -eq 3010) {
        $okCount++
        if ($code -eq 3010) {
            $rebootNeeded = $true
            Note ('预装成功（需要重启后生效）  ' + $inf.Name) 'Yellow'
            Log ('pnputil 3010：' + $inf.FullName + ' 已预装，需重启后生效')
        }
        else {
            Note ('预装成功  ' + $inf.Name) 'DarkGray'
        }
        if ($outText -and $code -ne 0) {
            Log ('pnputil 输出（' + $inf.Name + '，退出码 ' + $code + '）：' + "`r`n" + $outText)
        }
    }
    else {
        Note ('预装失败  ' + $inf.Name + '（退出码 ' + $code + '）') 'Yellow'
        Log ('pnputil 预装失败（' + $inf.Name + '，退出码 ' + $code + '）：' + "`r`n" + $outText)
        if ($outText) {
            foreach ($line in @($outText -split "`r?`n")) {
                if ($line.Trim()) { Note ('  ' + $line.Trim()) 'DarkGray' }
            }
        }
    }
}
Item '预装结果' ($okCount.ToString() + '/' + $infs.Count.ToString() + ' 个 INF') 'INFO'
if ($rebootNeeded) { Note '有驱动返回 3010：已安装，但需要重启电脑后才会完全生效。' 'Yellow' }

# 不做全量 /scan-devices：扫描会让 Windows 自动为在场的所有匹配设备
# （包括第三方 VID_05C6 EDL/ADB）安装刚入库的驱动包。这里只等待已经
# 绑定好的串口出现，未出现时走下面的 SetupDi 定向强制绑定（只限
# VID_1286/257A 且名字含 AT 的接口）。
Item '重新扫描' '跳过全量扫描（避免绑定第三方 05C6 设备）；等待串口…' 'INFO'

# ============================================================ 2 等待串口
Section '2. 等待串口'

$found = ''
for ($i = 0; $i -lt 6; $i++) {
    Start-Sleep -Milliseconds 1500
    $found = (Get-MifiPorts | Select-Object -First 1).Port
    if (-not $found) { $found = New-PortSince $script:PortBefore }
    if ($found) { break }
}

if ($found) {
    Item '串口' ('已出现：' + $found) 'OK'
    Complete 'OK' 0
}
Item '串口' '预装后仍未出现，转入强制绑定' 'WARN'

# ============================================================ 3 强制绑定
Section '3. 强制绑定 AT 驱动'

try { Add-Type -TypeDefinition $forceSrc -Language CSharp -ErrorAction Stop | Out-Null }
catch {
    Item '绑定组件' ('加载失败：' + $_.Exception.Message) 'FAIL'
    Complete 'MANUAL' 3
}

$devs = @(Get-MifiDevices)
if ($devs.Count -eq 0) {
    Item '设备' '系统里没有 VID_1286 / VID_257A 设备' 'FAIL'
    Note '设备没插好或没枚举出来，请插好后再试'
    Write-ManualHelp
    Complete 'MANUAL' 3
}

$cands = @(Get-BindCandidates -Devices $devs -Target $Target)
Item '候选接口' ($cands.Count.ToString() + ' 个') 'INFO'
foreach ($c in $cands) {
    $why = ''
    if ($c.Name -match '\bAT\b') { $why = '  ← 名字是 AT，优先' }
    elseif ($c.Service -match 'usbrndis6|usb8023|qcusbwwan') { $why = '  ← 现被网卡驱动占用' }
    Note ($c.DeviceID + '  [' + $c.Name + ']' + $why)
}

$okPort = ''
$rebootPending = $false
foreach ($c in $cands) {
    W ''
    Item '尝试绑定' $c.DeviceID 'INFO' 'Cyan'

    $r = ''
    try { $r = [AtForceBinder]::Install($script:AtInf, $c.DeviceID) }
    catch { $r = 'EX ' + $_.Exception.Message }
    $rOk = $r -like 'OK*'
    $rReboot = $r -match 'reboot=True'
    Note ('直接绑定：' + $r) $(if ($rOk) { 'Green' } else { 'Yellow' })
    if ($rReboot) { Note '绑定组件报告：需要重启电脑后才会生效。' 'Yellow' }

    for ($k = 0; $k -lt 6; $k++) {
        Start-Sleep -Milliseconds 1000
        $okPort = New-PortSince $script:PortBefore
        if ($okPort) { break }
    }

    $r2Ok = $false
    $r2Reboot = $false
    if (-not $okPort -and -not $rOk) {
        # 直接绑定失败：只定向重启当前这个接口节点再重绑一次。
        # 不做全量 pnputil /scan-devices：那会让 Windows 自动为在场的所有匹配
        # 设备（包括第三方 VID_05C6 EDL/ADB）安装刚入库的驱动包。
        Note '直接绑定失败，尝试定向重启该接口后重来…' 'Yellow'
        $restartOut = & pnputil /restart-device $c.DeviceID 2>&1
        $restartCode = $LASTEXITCODE
        Log ('pnputil /restart-device ' + $c.DeviceID + ' 退出码 ' + $restartCode + '：' + (($restartOut | Out-String).Trim()))
        if ($restartCode -eq 0 -or $restartCode -eq 3010) {
            Start-Sleep -Milliseconds 1500
            try { $r2 = [AtForceBinder]::Install($script:AtInf, $c.DeviceID) }
            catch { $r2 = 'EX ' + $_.Exception.Message }
            $r2Ok = $r2 -like 'OK*'
            $r2Reboot = $r2 -match 'reboot=True'
            Note ('重绑结果：' + $r2) $(if ($r2Ok) { 'Green' } else { 'Yellow' })
            if ($r2Reboot) { Note '绑定组件报告：需要重启电脑后才会生效。' 'Yellow' }
        }
        else {
            Note ('定向重启设备失败（退出码 ' + $restartCode + '），继续下一个接口') 'DarkGray'
        }
        for ($k = 0; $k -lt 6; $k++) {
            Start-Sleep -Milliseconds 1000
            $okPort = New-PortSince $script:PortBefore
            if ($okPort) { break }
        }
    }

    if ($okPort) { break }
    # 驱动已写入但系统要求重启：重启前串口可能暂时不出现，
    # 不能据此判成 MANUAL，也不要继续移除其它接口。
    if (($rOk -and $rReboot) -or ($r2Ok -and $r2Reboot)) {
        $rebootPending = $true
        break
    }
}

# ============================================================ 4 结果
Section '4. 结果'

if ($okPort) {
    Item '驱动安装' ('成功，串口已就绪：' + $okPort) 'OK'
    Note '回到程序点「刷新」，选中该 COM 口，再点「连接」'
    Complete 'OK' 0
}

if ($rebootPending -or $rebootNeeded) {
    Item '驱动安装' '驱动已写入系统，但需要重启电脑后串口才会出现' 'WARN'
    Note '请重启电脑，重启后再插上设备并运行本工具检查串口。'
    Note ('详细日志：' + $script:LogPath)
    Complete 'REBOOT_REQUIRED' 4
}

Item '结果' '自动安装没有成功' 'FAIL'
Write-ManualHelp
Complete 'MANUAL' 3

