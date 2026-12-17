param(
    [string]$Region = "us-central1",
    [string]$Zone = "us-central1-a",
    [string]$MigName = "mb-workers-mig"
)

$ErrorActionPreference = "Continue"

Write-Host "==> 1. Resizing and deleting worker MIG $MigName ($Zone)"
gcloud compute instance-groups managed resize $MigName --zone=$Zone --size=0
gcloud compute instance-groups managed delete $MigName --zone=$Zone --quiet

Write-Host "==> 2. Deleting all Compute Engine instances with label app=mutantbench"
$instances = gcloud compute instances list --filter="labels.app=mutantbench" --format="value(name,zone)"
foreach ($line in $instances) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $parts = $line -split "\s+"
    gcloud compute instances delete $parts[0] --zone=$parts[1] --quiet
}

Write-Host "==> 3. Deleting orphaned persistent disks with label app=mutantbench"
$disks = gcloud compute disks list --filter="labels.app=mutantbench" --format="value(name,zone)"
foreach ($line in $disks) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $parts = $line -split "\s+"
    gcloud compute disks delete $parts[0] --zone=$parts[1] --quiet
}

Write-Host "==> 4. Cancelling active Cloud Run Job executions in $Region"
$execs = gcloud run jobs executions list --region=$Region --filter="status.runningCount>0" --format="value(name)"
foreach ($execName in $execs) {
    if ([string]::IsNullOrWhiteSpace($execName)) { continue }
    gcloud run jobs executions cancel $execName --region=$Region --quiet
}

Write-Host "==> Teardown complete."
