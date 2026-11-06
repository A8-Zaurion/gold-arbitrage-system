' ============================================================
'  Gold ETF Arbitrage Dashboard - Stop
'  Reads server.pid and stops ONLY that one process.
'  It first verifies the PID really belongs to python.exe,
'  so it will not touch your other Python programs.
' ============================================================

Option Explicit

Dim fso, shell, baseDir, pidFile, f, pid, chk, e

Set fso   = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pidFile = baseDir & "\server.pid"

If Not fso.FileExists(pidFile) Then
    MsgBox "Dashboard is not running." & vbCrLf & "(server.pid not found)", 64, "Dashboard"
    WScript.Quit
End If

Set f = fso.OpenTextFile(pidFile, 1)
pid = Trim(f.ReadLine)
f.Close

If pid = "" Or Not IsNumeric(pid) Then
    MsgBox "server.pid is invalid." & vbCrLf & "Delete it manually and try again.", 16, "Dashboard"
    WScript.Quit
End If

' Safety: confirm this PID is python.exe before killing
chk = ""
On Error Resume Next
Set e = shell.Exec("cmd /c tasklist /FI ""PID eq " & pid & """ /NH")
If Err.Number = 0 Then chk = LCase(e.StdOut.ReadAll)
Err.Clear
On Error GoTo 0

If InStr(chk, "python") = 0 Then
    MsgBox "PID " & pid & " is not a python process (or already gone)." & vbCrLf & _
           "Nothing was killed. You can delete server.pid manually.", 48, "Dashboard"
    WScript.Quit
End If

shell.Run "taskkill /PID " & pid & " /F", 0, True
WScript.Sleep 400

If fso.FileExists(pidFile) Then
    On Error Resume Next
    fso.DeleteFile pidFile, True
    Err.Clear
    On Error GoTo 0
End If

MsgBox "Dashboard stopped." & vbCrLf & "(PID " & pid & ")", 64, "Dashboard"
