# ReadAloud (Windows, Offline Chinese TTS)

A simple desktop text-to-speech tool for Windows.

- Paste text and click `Read`
- Supports built-in Windows voice engine and local Piper engine
- Chinese-friendly defaults
- No server required for local use

## Features

- Desktop UI (`tkinter`) with Read / Stop / Clear
- CLI mode for quick terminal usage
- Local Piper model support (`models/piper`)
- Paragraph-based batching (reduces long-text latency and quality drop)
- Default Piper model: `zh_CN-xiao_ya-medium`

## Project Structure

- `read_aloud.py`: Main app (UI + CLI)
- `build_portable.ps1`: Build a portable `.exe` folder with PyInstaller
- `README_portable.md`: Portable package notes

## Requirements

- Windows 10/11
- Python 3.10+ (for source run)

## Quick Start (Source Run)

1. Create venv and install dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install piper-tts==1.4.1 g2pw unicode-rbnf sentence-stream
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
```

2. Download a Piper Chinese model (example):

```powershell
.\.venv\Scripts\python.exe -m piper.download_voices zh_CN-xiao_ya-medium --data-dir models\piper
```

3. Launch UI:

```powershell
.\.venv\Scripts\python.exe .\read_aloud.py --gui
```

## CLI Usage

```powershell
.\.venv\Scripts\python.exe .\read_aloud.py --engine piper --piper-model zh_CN-xiao_ya-medium "你好，这是测试。"
```

Common options:

- `--gui`: open desktop UI
- `--engine windows|piper`
- `--rate -10..10`
- `--volume 0..100` (Windows engine only)
- `--piper-model <model_name>`
- `--piper-data-dir models\piper`

## Portable Build

Build:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_portable.ps1
```

Output:

- `dist\ReadAloud\ReadAloud.exe`
- `dist\ReadAloud\Start-ReadAloud.bat`

Copy the whole `dist\ReadAloud` folder to another Windows PC and run it directly.

## Notes

- For best Chinese quality, use Piper engine with a Mandarin model.
- This repository does not include model binaries by default; download models into `models\piper`.
