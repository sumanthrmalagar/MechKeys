' Launch MechKeys without a console window.
Option Explicit
Dim shell, fso, root, pythonw, script
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = root & "\.venv\Scripts\pythonw.exe"
script = root & "\main.py"
If Not fso.FileExists(pythonw) Then
    MsgBox "MechKeys is not installed yet." & vbCrLf & vbCrLf & _
           "Run install.ps1 first, or start it with:" & vbCrLf & _
           "python main.py", vbExclamation, "MechKeys"
    WScript.Quit 1
End If
shell.CurrentDirectory = root
shell.Run """" & pythonw & """ """ & script & """", 0, False
