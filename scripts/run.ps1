param(
  [Parameter(Mandatory = $true, Position = 0)]
  [ValidateSet("tree", "trace")]
  [string]$Mode,

  [Parameter(Mandatory = $true, Position = 1)]
  [string]$Prog,

  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]]$ExtraArgs
)

$root = Split-Path -Parent $PSScriptRoot
$py = "python"

Push-Location $root
try {
  & $py "scripts/run.py" $Mode $Prog @ExtraArgs
  exit $LASTEXITCODE
} finally {
  Pop-Location
}
