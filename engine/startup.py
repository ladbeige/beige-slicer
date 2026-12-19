"""Start Beige in the tray when Windows starts (this user only, off unless asked)."""
import sys
from pathlib import Path

KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "BeigeSlicer"


def command(server_py):
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.is_file() else Path(sys.executable)
    return f'"{exe}" "{server_py}" --background'


def is_on():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            winreg.QueryValueEx(k, NAME)
        return True
    except (ImportError, OSError):
        return False


def set_on(on, server_py):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, command(server_py))
        else:
            try:
                winreg.DeleteValue(k, NAME)
            except OSError:
                pass
