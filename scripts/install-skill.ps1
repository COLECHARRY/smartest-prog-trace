param(
  [string]$SkillRoot = "$env:USERPROFILE/.copilot/skills/smartest-prog-trace"
)

$root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force -Path $SkillRoot | Out-Null

Copy-Item (Join-Path $root "SKILL.md") (Join-Path $SkillRoot "SKILL.md") -Force
Copy-Item (Join-Path $root "README.md") (Join-Path $SkillRoot "README.md") -Force
Copy-Item (Join-Path $root "prompts") (Join-Path $SkillRoot "prompts") -Recurse -Force
Copy-Item (Join-Path $root "scripts") (Join-Path $SkillRoot "scripts") -Recurse -Force
Copy-Item (Join-Path $root "tools") (Join-Path $SkillRoot "tools") -Recurse -Force

Write-Host "Installed skill package to: $SkillRoot"
Write-Host "Tip: invoke it by name in your agent environment after refresh."
