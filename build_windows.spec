# -*- mode: python ; coding: utf-8 -*-

import os

block_cipher = None
datas = [("glasgow_core.py", ".")]

publisher_oauth_config = os.path.join(SPECPATH, "client_secret.json")
if os.path.isfile(publisher_oauth_config):
    datas.append((publisher_oauth_config, "."))


a = Analysis(
    ["desktop_app.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=["googleapiclient.discovery"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="GlasgowCommunityCalendar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
)
