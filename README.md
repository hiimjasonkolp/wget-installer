# WgetInstaller

Lightweight Windows GUI (Python, Tkinter, PyInstaller) combining direct wget downloads, manifest.json overrides, architecture-aware winget search/install, package description popups with confirmation, and adb APK sideloading.

## Build

pyinstaller --noconfirm --onefile --windowed --name WgetInstaller app.py
