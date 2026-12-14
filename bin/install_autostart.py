import os
import subprocess
from pathlib import Path

def setup_autostart():
    vbs_path = Path(os.environ.get("APPDATA")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "StudyLifeAnkiSync.vbs"
    print("VBS path:", vbs_path)
    
    # 1. Ensure Startup VBS exists (dynamically uses current project root)
    root_dir = Path(__file__).resolve().parent.parent

    def _to_vbs_string(val: str) -> str:
        parts = []
        buf = []
        for ch in val:
            if ord(ch) < 128 and ch != '"':
                buf.append(ch)
            else:
                if buf:
                    parts.append('"' + "".join(buf) + '"')
                    buf = []
                parts.append(f"ChrW({ord(ch)})")
        if buf:
            parts.append('"' + "".join(buf) + '"')
        return " & ".join(parts) if parts else '""'

    vbs_root = _to_vbs_string(str(root_dir))
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'rootDir = {vbs_root}\n'
        'pythonwPath = rootDir & "\\.venv\\Scripts\\pythonw.exe"\n'
        'agentPath = rootDir & "\\bin\\anki_sync_agent.py"\n'
        'WshShell.CurrentDirectory = rootDir\n'
        'WshShell.Run """" & pythonwPath & """ """ & agentPath & """", 0, False\n'
    )
    vbs_path.write_text(vbs_content, encoding="ascii")
    print(f"Startup folder VBS updated to {root_dir}.")

    # 2. Also register a Windows Scheduled Task as a watchdog
    cmd = [
        "schtasks", "/create",
        "/tn", "StudyLifeAnkiSync",
        "/tr", f'wscript.exe "{vbs_path}"',
        "/sc", "ONLOGON",
        "/f"
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    print("schtasks code:", res.returncode, "stdout:", res.stdout.strip(), "stderr:", res.stderr.strip())

if __name__ == "__main__":
    setup_autostart()
