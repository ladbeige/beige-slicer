' Only needed if the Beige Slicer shortcut stops working (say, the folder moved
' to a new PC). Double-click this once: it opens the app and fixes the shortcut.
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "pythonw """ & here & "\server.py"" --app", 0, False
