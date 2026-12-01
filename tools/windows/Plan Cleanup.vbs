' Opens Plan Cleanup without a black command window.
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = here & "\app"
sh.Run """" & here & "\python\pythonw.exe"" """ & here & "\app\run_plancleanup.py""", 1, False
