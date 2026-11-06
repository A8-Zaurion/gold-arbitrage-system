' ============================================================
'  Gold ETF Arbitrage Dashboard - Launcher
'  Double-click this file to start.
'  It runs server.py with no console window, waits until the
'  service answers, then opens the dashboard in your browser.
' ============================================================

Option Explicit

Dim fso, shell, baseDir, py, script, url, port, ok, i

Set fso   = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

' Resolve folder from this script's own path (handles non-ASCII dirs)
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
script  = baseDir & "\server.py"

py = "C:\Users\44924\AppData\Local\Programs\Python\Python311\python.exe"
If Not fso.FileExists(py) Then
    py = "C:\Users\44924\.workbuddy\binaries\python\versions\3.13.12\python.exe"
End If
If Not fso.FileExists(py) Then
    py = "python"
End If

port = 8899
url  = "http://127.0.0.1:" & port & "/"

If Not fso.FileExists(script) Then
    MsgBox "server.py not found:" & vbCrLf & baseDir, 16, "Dashboard"
    WScript.Quit
End If

' Already running? Just open the page.
If IsAlive(url & "api/gold") Then
    shell.Run url, 1, False
    WScript.Quit
End If

' Start the server with window style 0 (hidden)
shell.Run """" & py & """ """ & script & """", 0, False

' Wait up to 10s for it to answer
ok = False
For i = 1 To 40
    WScript.Sleep 250
    If IsAlive(url & "api/gold") Then
        ok = True
        Exit For
    End If
Next

If ok Then
    shell.Run url, 1, False
Else
    MsgBox "Server did not start within 10s." & vbCrLf & _
           "See server.log in:" & vbCrLf & baseDir, 16, "Dashboard"
End If


' ------------------------------------------------------------
Function IsAlive(u)
    Dim h
    IsAlive = False
    On Error Resume Next
    Set h = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    If Err.Number = 0 Then
        h.setTimeouts 400, 400, 700, 700
        h.open "GET", u, False
        h.send
        If Err.Number = 0 Then
            If h.status = 200 Then IsAlive = True
        End If
    End If
    Err.Clear
    On Error GoTo 0
End Function
