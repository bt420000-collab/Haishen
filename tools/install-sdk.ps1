$ErrorActionPreference = 'Stop'
$sdk = Join-Path $PSScriptRoot '../sdk/python'
python -m pip install $sdk
exit $LASTEXITCODE
