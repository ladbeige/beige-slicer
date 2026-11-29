' Starts Beige Slicer: runs server.py in the background and opens the app window.
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "pythonw """ & here & "\server.py"" --app", 0, False
