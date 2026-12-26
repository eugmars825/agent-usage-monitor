Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = appDir

pythonw = "pythonw.exe"
localPy = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe")
If fso.FileExists(localPy) Then
    pythonw = """" & localPy & """"
End If

shell.Run pythonw & " """ & appDir & "\main.py"" --show", 0, False
