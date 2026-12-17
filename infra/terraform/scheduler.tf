# Hourly VM reaper scheduled job (Layer 3 of 4-layer VM auto-teardown).
resource "google_cloud_scheduler_job" "vm_reaper" {
  name        = "mb-hourly-vm-reaper"
  description = "Deletes Spot VMs labelled app=mutantbench older than 8h and orphaned disks."
  schedule    = "0 * * * *"
  time_zone   = "UTC"
  region      = var.region

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${var.project_id}/jobs/mb-reaper:run"
    oauth_token {
      service_account_email = google_service_account.killswitch.email
    }
  }

  depends_on = [google_project_service.apis]
}
