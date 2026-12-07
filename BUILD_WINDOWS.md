# Building ZapretDesk on Windows

1. Install Python 3.11+ and enable the Python Launcher (`py`).
2. Keep `main.py`, `ZapretDesk_Flowseal_icon.ico`, and `build_windows.bat` in the same folder.
3. Double-click `build_windows.bat`.
4. When it finishes, the portable application folder is `dist\\ZapretDesk\\`.
5. Zip the **entire** `dist\\ZapretDesk` folder for distribution. Do not distribute only `ZapretDesk.exe`.

The build script creates a local virtual environment and installs the Python dependencies.
The build is `onedir` intentionally: it is easier to diagnose and usually starts more
reliably for applications that bundle CustomTkinter, Pillow, and pystray.

## Important release checks

- Test on a Windows account that does not have Python installed.
- Test first launch, icon in the title bar/taskbar, Flowseal folder selection,
  strategy start/stop, tray menu, domain list, backup/restore, and startup task.
- Confirm the generated folder does not contain Flowseal binaries or drivers.
- Do not publish until the clean-machine test passes.

Flowseal itself is not bundled, downloaded, or updated by this build.
