# Build with: python -m PyInstaller --noconfirm LineHistory.spec
from PyInstaller.utils.hooks import collect_all

frida_data, frida_bins, frida_imports = collect_all('frida')
a = Analysis(
    ['line_history_gui.py'], pathex=[], binaries=frida_bins, datas=frida_data,
    hiddenimports=frida_imports, hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['tkinter', 'PyQt5', 'PyQt6', 'PySide2'], noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name='LINE History',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LINE History')
