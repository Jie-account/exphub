# Windows 下 PowerShell 执行策略受限导致脚本无法运行

首次运行本地 `.ps1` 脚本提示 `PSSecurityException`（「在此系统上禁止运行脚本」）时，仅在 `CurrentUser` 作用域放宽本地策略，不要全局关闭签名校验。

## 判断与处理

1. 运行 `Get-ExecutionPolicy -List` 核对各作用域策略是否被域策略覆盖。
2. 执行 `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`，仅对当前用户放行本地脚本。
3. 单次临时执行使用 `powershell -ExecutionPolicy Bypass -File ./script.ps1`。

## 来源与适用条件

- 适用条件：Windows PowerShell 5.1 / PowerShell 7（非域控强制 `MachinePolicy`），已验证生效。
来源：ExpHub 演示经验库 | 更新：2026-12-06
