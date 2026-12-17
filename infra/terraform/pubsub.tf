resource "google_pubsub_topic" "budget_alerts" {
  name       = "budget-alerts"
  labels     = local.common_labels
  depends_on = [google_project_service.apis]
}

resource "google_pubsub_topic" "grade_jobs_dlq" {
  name       = "grade-jobs-dlq"
  labels     = local.common_labels
  depends_on = [google_project_service.apis]
}

resource "google_pubsub_topic" "grade_jobs" {
  name       = "grade-jobs"
  labels     = local.common_labels
  depends_on = [google_project_service.apis]
}

resource "google_pubsub_subscription" "grade_jobs_worker" {
  name                       = "grade-jobs-worker"
  topic                      = google_pubsub_topic.grade_jobs.id
  ack_deadline_seconds       = 600
  message_retention_duration = "86400s"
  labels                     = local.common_labels

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.grade_jobs_dlq.id
    max_delivery_attempts = 5
  }
}
