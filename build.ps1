$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$py = 'D:\程序\AUTO-MAS\runtime\environment\venv\Scripts\python.exe'
$uv = 'D:\程序\AUTO-MAS\runtime\tools\uv\0.12.3\uv.exe'

if (-not (Test-Path $py)) {
  throw "找不到 AUTO-MAS 的 Python 3.12：$py"
}

if (Test-Path $uv) {
  & $uv build --python $py
} else {
  & $py -m build
}

if ($LASTEXITCODE -ne 0) {
  throw "构建失败，退出码 $LASTEXITCODE"
}

Get-ChildItem (Join-Path $root 'dist') -Filter *.whl | Select-Object Name, Length