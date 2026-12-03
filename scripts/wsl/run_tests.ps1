$distribution = 'Ubuntu-24.04'
$pytestArgs = $args
# Keep pytest options such as -v and -p out of PowerShell parameter binding.
if ($args.Count -gt 0 -and $args[0] -eq '-Distribution') {
    if ($args.Count -lt 2 -or [string]::IsNullOrWhiteSpace($args[1])) {
        throw '-Distribution <Ubuntu-24.04>'
    }
    $distribution = $args[1]
    $pytestArgs = @($args | Select-Object -Skip 2)
}

$wsl = Get-Command wsl.exe -CommandType Application -TotalCount 1 -ErrorAction Stop
& $wsl.Source -d $distribution --cd $PSScriptRoot --exec bash ./run_tests.sh @pytestArgs
exit $LASTEXITCODE
