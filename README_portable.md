# ReadAloud Portable (Windows)

This project can be packaged as a portable folder that runs on other Windows PCs without requiring Python installation on target machines.

## Build on this machine

Run:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_portable.ps1
```

After success, the portable output is:

`dist\ReadAloud`

## Distribute to another Windows PC

Copy the entire `dist\ReadAloud` folder to target PC, then run:

`Start-ReadAloud.bat`

or directly:

`ReadAloud.exe`

## Notes

- The portable build bundles your local Piper runtime and copies `models\piper` into the output.
- Default model in app is `zh_CN-xiao_ya-medium`.
- If you add more models later, rebuild or manually copy new model files into:
  `dist\ReadAloud\models\piper`
