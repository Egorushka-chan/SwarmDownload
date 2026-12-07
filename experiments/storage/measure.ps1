# Start after the isolated browser is idle, before clicking Start. Stop with Ctrl+C
# after hashing the result. Put both the fresh profile and output on Volume.
param(
    [Parameter(Mandatory)][int]$BrowserPid,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z]$')][string]$Volume,
    [Parameter(Mandatory)][string]$Csv
)
$ErrorActionPreference = 'Stop'
$browser = Get-Process -Id $BrowserPid
$drive = [IO.DriveInfo]::new($Volume + ':\')
$baseline = $drive.AvailableFreeSpace
$writer = [IO.StreamWriter]::new([IO.File]::Open(
    $Csv, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read))
$clock = [Diagnostics.Stopwatch]::StartNew()
try {
    $writer.WriteLine('elapsedMs,processCount,workingSetBytes,volumeDeltaBytes')
    while (!$browser.HasExited) {
        $tree = Get-CimInstance Win32_Process -Filter "Name='$($browser.ProcessName).exe'" |
            Group-Object -Property ParentProcessId -AsHashTable -AsString
        $queue = [Collections.Generic.Queue[int]]::new()
        $queue.Enqueue($BrowserPid)
        $workingSet = 0L
        $count = 0
        while ($queue.Count) {
            $current = $queue.Dequeue()
            $process = Get-Process -Id $current -ErrorAction SilentlyContinue
            if ($process) {
                $workingSet += $process.WorkingSet64
                $count++
            }
            foreach ($child in $tree["$current"]) { $queue.Enqueue($child.ProcessId) }
        }
        $writer.WriteLine(('{0},{1},{2},{3}' -f $clock.ElapsedMilliseconds,
            $count, $workingSet, ($baseline - $drive.AvailableFreeSpace)))
        $writer.Flush()
        Start-Sleep -Milliseconds 250
    }
} finally {
    $writer.Dispose()
}
