$ErrorActionPreference = "Stop"

$CondaHook = "C:\Users\Anaconda\shell\condabin\conda-hook.ps1"
$CondaEnv = "C:\Users\Anaconda\envs\3.11.18"

Set-Location -Path $PSScriptRoot

if (Test-Path $CondaHook) {
    & $CondaHook
    conda activate $CondaEnv
    python main.py
} else {
    & "$CondaEnv\python.exe" main.py
}
