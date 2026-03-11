param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSCommandPath
Set-Location $projectRoot

$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Missing .venv\Scripts\python.exe. Please create the virtual environment first."
}

if (-not $SkipInstall) {
    $hasPyInstaller = $false
    try {
        & $python -m PyInstaller --version | Out-Null
        $hasPyInstaller = $true
    }
    catch {
        $hasPyInstaller = $false
    }

    if (-not $hasPyInstaller) {
        & $python -m pip install pyinstaller
    }
}

# Ensure local tokenizer files exist for fully-offline portable build.
@"
from pathlib import Path
from transformers import BertTokenizer

out_dir = Path("models/piper/g2pW/bert-base-chinese")
out_dir.mkdir(parents=True, exist_ok=True)
tok = BertTokenizer.from_pretrained("bert-base-chinese")
tok.save_pretrained(str(out_dir))
print("Tokenizer files prepared at", out_dir)
"@ | & $python -

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name ReadAloud `
    --collect-all piper `
    --collect-all g2pw `
    --collect-all sentence_stream `
    --collect-all unicode_rbnf `
    --collect-all transformers `
    --collect-all tokenizers `
    --collect-all huggingface_hub `
    --collect-submodules onnxruntime `
    read_aloud.py

$distRoot = Join-Path $projectRoot "dist\ReadAloud"
if (-not (Test-Path $distRoot)) {
    throw "Build failed: $distRoot not found"
}

$targetModelDir = Join-Path $distRoot "models\piper"
New-Item -ItemType Directory -Force -Path $targetModelDir | Out-Null
robocopy (Join-Path $projectRoot "models\piper") $targetModelDir /E /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "robocopy failed with code $LASTEXITCODE"
}

Copy-Item (Join-Path $projectRoot "README_portable.md") (Join-Path $distRoot "README_portable.md") -Force

@"
@echo off
cd /d "%~dp0"
start "" "ReadAloud.exe"
"@ | Set-Content -Path (Join-Path $distRoot "Start-ReadAloud.bat") -Encoding ASCII

Write-Host ""
Write-Host "Portable build ready: $distRoot"
Write-Host "Copy the whole 'dist\ReadAloud' folder to another Windows PC and run Start-ReadAloud.bat."
