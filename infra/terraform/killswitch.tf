data "archive_file" "killswitch_zip" {
  type        = "zip"
  source_dir  = "${path.module}/../functions/killswitch"
  output_path = "${path.module}/.build/killswitch.zip"
  excludes    = ["test_main.py", "__pycache__"]
}

resource "google_storage_bucket_object" "killswitch_source" {
  name   = "functions/killswitch-${data.archive_file.killswitch_zip.output_md5}.zip"
  bucket = google_storage_bucket.artifacts.name
  source = data.archive_file.killswitch_zip.output_path
}

resource "google_cloudfunctions2_function" "killswitch" {
  name        = "mb-budget-killswitch"
  location    = var.region
  description = "Stage 1 (50% / $50) soft-stop + Stage 2 (75% / $75) billing unlink."
  labels      = local.common_labels

  build_config {
    runtime     = "python311"
    entry_point = "handle_budget_event"
    source {
      storage_source {
        bucket = google_storage_bucket.artifacts.name
        object = google_storage_bucket_object.killswitch_source.name
      }
    }
  }

  service_config {
    max_instance_count    = 1
    available_memory      = "256M"
    timeout_seconds       = 120
    service_account_email = google_service_account.killswitch.email
    environment_variables = {
      GCP_PROJECT_ID = var.project_id
      MB_BUCKET      = google_storage_bucket.artifacts.name
      GCP_REGION     = var.region
      GCP_ZONE       = var.zone
      MB_MIG_NAME    = "mb-workers-mig"
    }
  }

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.budget_alerts.id
    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.killswitch.email
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.killswitch_roles,
  ]
}
