' Run once: puts a Plan Cleanup icon on the desktop.
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
Set lnk = sh.CreateShortcut(sh.SpecialFolders("Desktop") & "\Plan Cleanup.lnk")
lnk.TargetPath = here & "\python\pythonw.exe"
lnk.Arguments = """" & here & "\app\run_plancleanup.py"""
lnk.WorkingDirectory = here & "\app"
lnk.IconLocation = here & "\app\assets\icon.ico"
lnk.Description = "Plan Cleanup"
lnk.Save
MsgBox "Plan Cleanup is on your desktop.", 64, "Plan Cleanup"
