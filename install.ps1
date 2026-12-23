# install.ps1 - set up `phone` (and `phone study` = study\study.cmd) in one .venv on this Windows PC.
#   powershell -ExecutionPolicy Bypass -File install.ps1
# Options:
#   -Installer auto|uv|pip  which installer builds .venv (default auto: uv if found, else py + pip)
#   -NoSkill             do not install the /phone and /study skills (= `phone skills sync`)
#   -NoPrompt            ask nothing (do not change Claude's permission settings)
#   -ClaudeSettings FILE Claude settings file to add the permission to (default: ~\.claude\settings.json)
# Both installers target the project's own .venv only (nothing global): first the pinned packages
# (requirements.txt), then the project itself as an editable install without dependencies
# (= pip install --no-deps -e .). Every external command is checked; the first failure stops with exit code 1.
# Running it again is safe: it reuses .venv and reinstalls the same pinned versions.
param(
    [ValidateSet("auto", "uv", "pip")][string]$Installer = "auto",
    [switch]$NoSkill,
    [switch]$NoPrompt,
    [string]$ClaudeSettings = (Join-Path $HOME ".claude\settings.json")
)
$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Set-Location -LiteralPath $Root
function Say($msg) { Write-Host "== $msg" }
function Fail($msg) { Write-Host "ERROR: $msg"; exit 1 }
function Run([string]$what, [string]$exe, [string[]]$argv) {
    & $exe @argv | Out-Host
    if ($LASTEXITCODE -ne 0) { Fail "$what failed (exit $LASTEXITCODE): $exe $($argv -join ' ')" }
}

# 1. Python environment (.venv): pinned packages, then this project (editable, no dependencies)
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($Installer -eq "uv" -and -not $uv) { Fail "uv not found (https://docs.astral.sh/uv/)" }
$useUv = ($Installer -eq "uv") -or ($Installer -eq "auto" -and $uv)
if ($useUv) {
    Say "Python 3.14 environment (uv)"
    if (-not (Test-Path -LiteralPath $venvPy)) { Run "creating .venv" "uv" @("venv", ".venv", "--python", "3.14") }
    Run "installing the pinned packages" "uv" @("pip", "install", "--python", $venvPy, "-r", "requirements.txt")
    Run "installing phone_control (editable)" "uv" @("pip", "install", "--python", $venvPy, "--no-deps", "-e", ".")
} else {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if (-not $py -and -not (Test-Path -LiteralPath $venvPy)) {
        Fail "Python 3.14 not found. Install it from https://www.python.org (or install uv: https://docs.astral.sh/uv/), then run this again."
    }
    Say "Python 3.14 environment (venv + pip)"
    if (-not (Test-Path -LiteralPath $venvPy)) { Run "creating .venv" "py" @("-3.14", "-m", "venv", ".venv") }
    Run "installing the pinned packages" $venvPy @("-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt")
    Run "installing phone_control (editable)" $venvPy @("-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-deps", "-e", ".")
}

# 1b. Check from outside the project, isolated (-I: no PYTHONPATH, no current folder, no user site): the
# distribution's version = the module's version, it is imported from this folder, and its dependencies work.
$check = @'
import importlib.metadata as md, json, pathlib, sys
import phone_control
from phone_control.frame import Frame
from PIL import Image
import av, numpy, psutil, pymobiledevice3, pymupdf, playwright
root = pathlib.Path(sys.argv[1]).resolve()
src = pathlib.Path(phone_control.__file__).resolve().parent
f = Frame.from_image(Image.new("RGB", (64, 48), (10, 200, 30)))
ok = md.version("phone-control") == phone_control.__version__ and src == root / "phone_control" and f.crop((8, 8, 40, 40)).size == (32, 32)
print(json.dumps({"ok": ok, "dist": md.version("phone-control"), "module": phone_control.__version__, "from": str(src), "python": sys.executable}))
sys.exit(0 if ok else 1)
'@
$tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("phone-install-check-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Force $tmpDir | Out-Null
$checkFile = Join-Path $tmpDir "check.py"
[IO.File]::WriteAllText($checkFile, $check, (New-Object Text.UTF8Encoding $false))
Push-Location -LiteralPath $tmpDir
try { Run "checking the installed package" $venvPy @("-I", $checkFile, $Root) }
finally { Pop-Location; Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue }

# 2. The /phone and /study skills for Claude and Codex, from the one source in skill\ (= `phone skills sync`)
$bashDir = "/" + $Root.Substring(0, 1).ToLower() + ($Root.Substring(2) -replace '\\', '/')
if (-not $NoSkill) {
    Say "skills (/phone, /study) for Claude and Codex"
    Run "installing the skills" $venvPy @("-X", "utf8", (Join-Path $Root "phone.py"), "skills", "sync")
}

# 3. Optional: let Claude run `phone` without asking each time (the user decides)
if (-not $NoPrompt) {
    $ans = Read-Host "Let Claude run phone commands without asking you each time? (y/N)"
    if ($ans -match '^(y|yes)$') {
        $rule = "Bash($bashDir/phone:*)"
        $json = if (Test-Path $ClaudeSettings) { Get-Content $ClaudeSettings -Raw -Encoding UTF8 | ConvertFrom-Json } else { New-Object PSObject }
        if ($json.PSObject.Properties.Name -notcontains "permissions") { $json | Add-Member -NotePropertyName permissions -NotePropertyValue (New-Object PSObject) }
        if ($json.permissions.PSObject.Properties.Name -notcontains "allow") { $json.permissions | Add-Member -NotePropertyName allow -NotePropertyValue @() }
        if ($json.permissions.allow -notcontains $rule) {
            Copy-Item $ClaudeSettings "$ClaudeSettings.bak_phone" -ErrorAction SilentlyContinue
            $json.permissions.allow = @($json.permissions.allow) + $rule
            [IO.File]::WriteAllText($ClaudeSettings, ($json | ConvertTo-Json -Depth 20), (New-Object Text.UTF8Encoding $false))
        }
        Say "added permission $rule to $ClaudeSettings"
    }
}

# 4. DeepSeek key (only the optional vision locate / planning need it)
if (-not (Test-Path (Join-Path $Root ".env"))) {
    Say "optional: for DeepSeek vision create .env here with one line: DEEPSEEK_API_KEY=sk-..."
}

Say "done. Next: plug in the iPad / iPhone, unlock it, then run:"
Write-Host "   & `"$Root\phone.cmd`" doctor"
Write-Host "   & `"$venvPy`" `"$Root\examples\first_crop.py`""
Write-Host "   & `"$venvPy`" `"$Root\examples\watch_region.py`" 100 100 400 300 --secs 10"
exit 0
