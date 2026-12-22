"""PyInstaller: the pywinpty helper programs (without `OpenConsole.exe` every terminal dies at once with 0xC000013A)."""
from agenticworkspace._pyinstaller import winpty_helpers

binaries = winpty_helpers()
