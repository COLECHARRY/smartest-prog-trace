param(
  [string]$UserPrompts = "$env:APPDATA/Code/User/prompts"
)

$root = Split-Path -Parent $PSScriptRoot
$src = Join-Path $root "prompts"
$dst = $UserPrompts

New-Item -ItemType Directory -Force -Path $dst | Out-Null
Copy-Item (Join-Path $src "efuse-judge-trace.prompt.md") (Join-Path $dst "efuse-judge-trace.prompt.md") -Force
Copy-Item (Join-Path $src "prog-execution-tree.prompt.md") (Join-Path $dst "prog-execution-tree.prompt.md") -Force

Write-Host "Installed prompts to: $dst"
Write-Host "- efuse-judge-trace.prompt.md"
Write-Host "- prog-execution-tree.prompt.md"
