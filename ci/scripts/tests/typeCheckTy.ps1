(uv run ty check) -Join "`n" | Tee-Object -Variable tyOutput
if ($LastExitCode -ne 0) {
	Write-Output @"
FAIL: Static type analysis. ty exited with exit code $LastExitCode.
<details>
<summary>Type analysis errors</summary>

``````
$tyOutput
``````

</details>

"@ >> $env:GITHUB_STEP_SUMMARY
	exit $LastExitCode
}
# After a clean check, updating the baseline can only remove entries.
$baselineHash = (Get-FileHash ty-baseline.json).Hash
uv run ty check --update-baseline
if ($LastExitCode -ne 0) {
	exit $LastExitCode
}
if ((Get-FileHash ty-baseline.json).Hash -ne $baselineHash) {
	Write-Output @"
FAIL: ty-baseline.json has entries for diagnostics ty no longer reports.
Run ``uv run ty check --update-baseline``.

"@ >> $env:GITHUB_STEP_SUMMARY
	exit 1
}
