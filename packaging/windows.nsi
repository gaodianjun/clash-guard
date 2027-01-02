Unicode true
Name "Clash Guard"
VIProductVersion "2.1.3.0"
VIAddVersionKey "ProductName" "Clash Guard"
VIAddVersionKey "FileDescription" "Clash Guard Setup"
VIAddVersionKey "FileVersion" "2.1.3"
VIAddVersionKey "ProductVersion" "2.1.3"
VIAddVersionKey "LegalCopyright" "MIT License"
OutFile "ClashGuard-Windows.exe"
RequestExecutionLevel user
ShowInstDetails show
!include "MUI2.nsh"
!define MUI_WELCOMEPAGE_TITLE "安装 Clash Guard 订阅守护"
!define MUI_WELCOMEPAGE_TEXT "首次使用：在 Clash Verge Rev 下载并选中订阅，在订阅扩展设置中选一个空白的「脚本（Script）」，不用写代码。保持 Clash Verge Rev 运行即可；安装器自动连接本机控制通道，不用设置端口或密钥。以前已配好？直接点「下一步」。$\r$\n$\r$\n向导会试运行节点分组规则。更新规则前会自动留一份原件，方便恢复；不会清空你的节点。本安装包适用于 64 位（x64）Windows，所需软件已经随包提供，不会另外下载。"
Var SetupTitle
Var SetupResult
!define MUI_FINISHPAGE_TITLE "$SetupTitle"
!define MUI_FINISHPAGE_TEXT "$SetupResult"
!define MUI_FINISHPAGE_BUTTON "关闭"
!define MUI_FINISHPAGE_NOREBOOTSUPPORT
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
Var UnTitle
Var UnResult
!insertmacro MUI_UNPAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "$UnTitle"
!define MUI_FINISHPAGE_TEXT "$UnResult"
!define MUI_FINISHPAGE_BUTTON "关闭"
!define MUI_FINISHPAGE_NOREBOOTSUPPORT
!insertmacro MUI_UNPAGE_FINISH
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
  StrCpy $SetupTitle "安装未完成"
  StrCpy $SetupResult "未能确认守护安装成功（返回码 $0）。请确认客户端和内核已运行、当前远程订阅已绑定空白脚本，然后重试。"
  StrCmp $0 "81" 0 +2
  StrCpy $SetupResult "无法连接本机 Clash Verge Rev。请打开客户端并启动内核再重试；不需要手动配置控制器端口。"
  StrCmp $0 "75" 0 +2
  StrCpy $SetupResult "守护正在维护节点，本次安装暂缓。若上一次已经安装成功，无需再装。"
  SetErrorLevel 1
  Goto setup_done
success:
  SetShellVarContext current
  ; Current-user Programs and Features entry, in the native x64 registry view.
  SetRegView 64
  SetOutPath "$LOCALAPPDATA\ClashGuard-Uninstall"
  ClearErrors
  WriteUninstaller "$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\卸载 Clash Guard.lnk" "$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "DisplayName" "Clash Guard 订阅守护"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "DisplayIcon" "$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe"
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "NoRepair" 1
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "DisplayVersion" "2.1.3"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "UninstallString" '"$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe"'
  IfErrors unentry_failed
  IfFileExists "$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe" 0 unentry_failed
  IfFileExists "$SMPROGRAMS\卸载 Clash Guard.lnk" 0 unentry_failed
  ReadRegStr $1 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "DisplayName"
  StrCmp $1 "Clash Guard 订阅守护" 0 unentry_failed
  ReadRegStr $1 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "UninstallString"
  StrCmp $1 '"$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe"' 0 unentry_failed
  StrCpy $SetupTitle "安装成功"
  StrCpy $SetupResult "Clash Guard 已生效：订阅监听已启动，每日检查任务已注册，卸载入口已创建。可从控制面板「程序和功能」卸载。首次分组在后台进行，点击「关闭」即可。"
  SetErrorLevel 0
  Goto setup_done
unentry_failed:
  StrCpy $SetupTitle "守护已安装，卸载入口未就绪"
  StrCpy $SetupResult "后台任务和监听已通过检查。只有卸载入口创建失败；关闭后可重新运行安装包以补齐。"
  SetErrorLevel 2
setup_done:
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  IfSilent cancel_uninstall
  MessageBox MB_YESNOCANCEL|MB_ICONQUESTION|MB_DEFBUTTON1 "要保留历史节点池吗？$\r$\n是：卸载并保留，重装可复用（推荐）。$\r$\n否：卸载并删除当前节点池。$\r$\n取消：不修改。原始订阅、Clash Verge Rev 和既有备份不会删除。" IDYES keep_pool IDNO confirm_purge
  Goto cancel_uninstall
confirm_purge:
  MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "确定卸载并删除当前历史候选、地区快照和淘汰记录？此操作不能自动撤销。" IDYES purge_pool
  Goto cancel_uninstall
purge_pool:
  StrCpy $0 "delete-pool"
  Goto uninstall_now
keep_pool:
  StrCpy $0 "keep-pool"
uninstall_now:
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "/oname=guard-uninstall-core.exe" "payload/bin/guard-core.exe"
  ; Use the exit status only: narrow console output is not Unicode UI text.
  nsExec::Exec '"$PLUGINSDIR\guard-uninstall-core.exe" uninstall $0'
  Pop $1
  StrCmp $1 "0" un_ok
  StrCpy $UnTitle "卸载未完成"
  StrCpy $UnResult "卸载入口已保留。请稍后重试（返回码 $1）。"
  StrCmp $1 "75" 0 +2
  StrCpy $UnResult "守护正在维护节点，本次没有卸载。请等维护结束后再试。"
  SetErrorLevel 1
  Goto un_done
un_ok:
  ClearErrors
  Delete "$SMPROGRAMS\卸载 Clash Guard.lnk"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard"
  Delete "$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe"
  RMDir "$LOCALAPPDATA\ClashGuard-Uninstall"
  StrCpy $UnTitle "卸载完成"
  StrCpy $UnResult "守护后台任务已移除，历史节点池已保留。"
  StrCmp $0 "delete-pool" 0 +2
  StrCpy $UnResult "守护后台任务已移除，当前历史节点池已删除。"
  StrCpy $UnResult "$UnResult$\r$\n原始订阅、既有备份和用户修改过的脚本不受影响。请在 Clash Verge Rev 重新加载配置。"
  IfFileExists "$SMPROGRAMS\卸载 Clash Guard.lnk" un_partial
  IfFileExists "$LOCALAPPDATA\ClashGuard-Uninstall\Uninstall.exe" un_partial
  ReadRegStr $3 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClashGuard" "DisplayName"
  StrCmp $3 "" 0 un_partial
  SetErrorLevel 0
  Goto un_done
un_partial:
  StrCpy $UnTitle "守护已卸载，卸载入口未清理完"
  SetErrorLevel 2
  Goto un_done
cancel_uninstall:
  StrCpy $UnTitle "已取消卸载"
  StrCpy $UnResult "未对守护或节点池进行更改。"
  SetErrorLevel 2
un_done:
SectionEnd
