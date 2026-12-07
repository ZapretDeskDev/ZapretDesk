# ZapretDesk

A lightweight Windows GUI manager for Flowseal.

ZapretDesk provides a convenient graphical interface for managing an existing Flowseal installation on Windows.

## Features

- Start and stop Flowseal
- Select and launch BAT strategies
- System tray integration
- Event logging
- Domain management
- Process monitoring and statistics
- Automatic startup with Windows
- Backup and restore
- Configurable Flowseal installation directory

## Requirements

- Windows 10/11
- An existing Flowseal installation

**Important:** ZapretDesk does not include Flowseal, its executables, drivers, or strategy files. Flowseal must be installed separately.

ZapretDesk does not automatically download or update Flowseal.

## Installation

1. Download the latest Windows portable ZIP from the [Releases](../../releases) page.
2. Extract the entire archive into a folder.
3. Run `ZapretDesk.exe`.

Keep the extracted application folder intact.

## Building from source

1. Install Python and the required dependencies.
2. Run `build_windows.bat`.
3. The portable application will be generated in the `dist` directory.

See `BUILD_WINDOWS.md` for additional instructions.

## Disclaimer

ZapretDesk is an independent third-party project and is not officially affiliated with the Flowseal project.
