Option Explicit

Dim shell, fso, root, command
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

root = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = root

' start_external_electron.bat owns configuration loading from .env and never
' embeds host credentials or machine-specific checkout paths in this helper.
command = "cmd.exe /d /s /c """ & root & "\start_external_electron.bat"""
shell.Run command, 0, False
