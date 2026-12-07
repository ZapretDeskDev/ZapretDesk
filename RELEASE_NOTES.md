# Release notes

## ZapretDesk v1.0.2 (test)

- Updated the BAT strategy launcher to request a hidden startup window.
- Intended to prevent a separate console/taskbar window from appearing when a Flowseal strategy starts `winws2.exe`.
- No changes to Flowseal strategy files or binaries.
- Starts Flowseal strategies through a temporary same-folder BAT copy using `start /b` for winws2, preventing the minimized strategy console from appearing on the taskbar. Original Flowseal BAT files are not modified.
