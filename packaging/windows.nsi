Unicode true
Name "Clash Guard"
VIProductVersion "2.0.1.0"
VIAddVersionKey "ProductName" "Clash Guard"
VIAddVersionKey "FileDescription" "Clash Guard Setup"
VIAddVersionKey "FileVersion" "2.0.1"
VIAddVersionKey "ProductVersion" "2.0.1"
VIAddVersionKey "LegalCopyright" "MIT License"
OutFile "ClashGuard-Windows.exe"
RequestExecutionLevel user
ShowInstDetails show
!include "MUI2.nsh"
!define MUI_WELCOMEPAGE_TITLE "安装 Clash Guard 订阅守护"
!define MUI_WELCOMEPAGE_TEXT "首次使用：在 Clash Verge Rev 下载并选中订阅，在订阅扩展设置中选一个空白的「脚本（Script）」，不用写代码。Windows 还需开启仅限本机的控制器。以前已配好？直接点「下一步」。$\r$\n$\r$\n向导会试运行节点分组规则。更新规则前会自动留一份原件，方便恢复；不会清空你的节点。本安装包适用于 64 位（x64）Windows，所需软件已经随包提供，不会另外下载。"
!define MUI_FINISHPAGE_TEXT "安装完成。Windows 将在登录后监听订阅文件变化，并在每天 12:30 检查。原有配置与历史节点池会保留。"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"
!insertmacro MUI_PAGE_WELCOME
Var BackupRoot
Var BackupInput
Function .onInit
  ReadEnvStr $BackupRoot "CLASH_GUARD_STATE"
  ${If} $BackupRoot == ""
    ReadEnvStr $0 "USERPROFILE"
    StrCpy $BackupRoot "$0\.local\share\clash-guard-state"
  ${EndIf}
FunctionEnd
Page custom BackgroundPage
Page custom BackupPage BackupLeave
!insertmacro MUI_PAGE_LICENSE "payload/LICENSE"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "SimpChinese"
Function BackgroundPage
  !insertmacro MUI_HEADER_TEXT "后台任务与触发条件" "安装前请确认以下行为。取消即可退出。"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateLabel} 0 0 100% 92% "本程序为当前登录用户注册两个计划任务，不安装系统级服务。$\r$\n$\r$\nClashGuardWatch：登录后等待订阅文件变化通知；空闲时不轮询、不测速。连续写入会合并。$\r$\n$\r$\nClashGuard：订阅内容变更时维护，每日 12:30 检查；距上次成功满 7 天才做周期完整重测。内核离线则跳过。实测节点会产生网络流量。$\r$\n$\r$\n可用控制脚本的「状态」「日志」检查，用「停用」关闭两项任务。原订阅、节点池不会因停用而删除。"
  Pop $0
  nsDialogs::Show
FunctionEnd
Function BackupPage
  !insertmacro MUI_HEADER_TEXT "安装备份放在哪里？" "保留默认位置即可，也可以选择自己的文件夹。"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateLabel} 0 0 100% 54u "安装前会保存原有分组规则和即将替换的程序文件。每次单独建一个子文件夹，不覆盖以前的备份。建议选择只有自己能访问的位置。此设置不影响日志和日常维护。"
  Pop $0
  ${NSD_CreateDirRequest} 0 62u 76% 15u "$BackupRoot"
  Pop $BackupInput
  ${NSD_CreateBrowseButton} 78% 61u 22% 16u "浏览…"
  Pop $0
  ${NSD_OnClick} $0 BackupBrowse
  nsDialogs::Show
FunctionEnd
Function BackupBrowse
  Pop $0
  ${NSD_GetText} $BackupInput $1
  nsDialogs::SelectFolderDialog "选择安装备份文件夹" "$1"
  Pop $0
  ${If} $0 != error
    ${NSD_SetText} $BackupInput "$0"
  ${EndIf}
FunctionEnd
Function BackupLeave
  ${NSD_GetText} $BackupInput $BackupRoot
  ${If} $BackupRoot == ""
    MessageBox MB_OK "请选择备份文件夹。"
    Abort
  ${EndIf}
FunctionEnd
Section
  StrCpy $1 $BackupRoot
  System::Call 'kernel32::SetEnvironmentVariableW(w "CLASH_GUARD_BACKUP_DIR", w r1)i.r0'
  ${If} $0 == 0
    SetErrorLevel 1
    Abort "无法设置备份位置。"
  ${EndIf}
  InitPluginsDir
  SetOutPath "$PLUGINSDIR\payload"
  File /r "payload/*"
  DetailPrint "Installing the native core; no software will be downloaded."
  nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File "$PLUGINSDIR\payload\bootstrap.ps1"'
  Pop $0
  StrCmp $0 "0" success
  DetailPrint "Setup failed ($0). Expand Details for the cause. Your previous backups are kept."
  SetErrorLevel 1
  Abort
success:
  DetailPrint "Clash Guard deployed. Scheduled task: ClashGuard."
SectionEnd
