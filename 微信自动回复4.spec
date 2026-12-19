# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = ['voice_sender', 'wechat_local_db', 'pywxauto', 'win32api', 'win32con', 'win32gui', 'win32process', 'pythoncom', 'pywintypes', 'win32clipboard', 'win32event', 'win32file', 'win32console', 'win32security', 'win32ts', 'win32pipe', 'win32job', 'win32print', 'win32wnet', 'win32inet', 'win32crypt', 'win32cred', 'win32evtlog', 'win32help', 'win32lz', 'win32net', 'win32pdh', 'win32profile', 'win32ras', 'win32service', 'win32trace', 'win32transaction', 'winxpgui', 'mmapfile', 'odbc', 'perfmon', 'servicemanager', 'timer', 'winerror', 'commctrl', 'win32com', 'win32com.client', 'comtypes', 'comtypes.client', 'pycaw.pycaw', 'pycaw.constants', 'sounddevice', 'numpy', 'edge_tts', 'cv2', 'pymem', 'pyee', 'psutil', 'requests', 'xmltodict', 'zstandard', 'sqlcipher3', 'uiautomation', 'rapidocr', 'onnxruntime', 'PIL']
for _pkg in ('pywxauto', 'sounddevice', 'pycaw', 'comtypes', 'cv2', 'pymem', 'pyee', 'psutil', 'requests', 'xmltodict', 'zstandard', 'sqlcipher3', 'uiautomation', 'rapidocr', 'onnxruntime', 'PIL'):
    tmp_ret = collect_all(_pkg)
    datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['WeChatAuto4.py'],
    pathex=['wechat-voice-bot'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='微信自动回复4',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='微信自动回复4',
)
