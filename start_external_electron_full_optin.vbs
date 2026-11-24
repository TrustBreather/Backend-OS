Option Explicit

Dim shell, fso, root, command, fullConfig
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

root = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = root

' Full mode is an explicit opt-in. Credentials and Electron checkout location
' remain owned by start_external_electron.bat/.env rather than this helper.
shell.Environment("PROCESS")("BACKENDOS_CODEX_CHATGPT_RUNTIME_MODE") = "full"
shell.Environment("PROCESS")("BACKENDOS_ELECTRON_PROVIDERS") = "chatgpt,gemini,deepseek,qwen"

fullConfig = shell.Environment("PROCESS")("BACKENDOS_CODEX_CHATGPT_FULL_CONFIG")
If Len(fullConfig) = 0 Then
  fullConfig = shell.ExpandEnvironmentStrings("%USERPROFILE%\.codex-chatgpt-web\config.json")
  shell.Environment("PROCESS")("BACKENDOS_CODEX_CHATGPT_FULL_CONFIG") = fullConfig
End If

command = "cmd.exe /d /s /c """ & root & "\start_external_electron.bat"""
shell.Run command, 0, False
