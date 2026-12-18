resource "google_service_account" "miner" {
  account_id   = "mb-miner"
  display_name = "MutantBench Package Miner"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "generator" {
  account_id   = "mb-generator"
  display_name = "MutantBench Gemini Generator"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "worker" {
  account_id   = "mb-worker"
  display_name = "MutantBench Sandboxed Execution Worker"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "killswitch" {
  account_id   = "mb-killswitch"
  display_name = "MutantBench Budget Kill Switch"
  depends_on   = [google_project_service.apis]
}

# Only mb-generator can access the Gemini API key secret; workers never hold it.
resource "google_secret_manager_secret_iam_member" "generator_secret_access" {
  secret_id = google_secret_manager_secret.gemini_api_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.generator.email}"
}

resource "google_project_iam_member" "worker_ar_reader" {
  project = var.project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "worker_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_storage_bucket_iam_member" "worker_artifacts_admin" {
  bucket = google_storage_bucket.artifacts.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_pubsub_subscription_iam_member" "worker_subscriber" {
  subscription = google_pubsub_subscription.grade_jobs_worker.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${google_service_account.worker.email}"
}

# Kill switch permissions: compute, Cloud Run, Eventarc, Scheduler, GCS lock, and Billing unlink.
resource "google_project_iam_member" "killswitch_roles" {
  for_each = toset([
    "roles/compute.instanceAdmin.v1",
    "roles/run.admin",
    "roles/run.invoker",
    "roles/eventarc.eventReceiver",
    "roles/cloudscheduler.admin",
    "roles/storage.objectAdmin",
    "roles/billing.projectManager",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.killswitch.email}"
}

# Billing-account-level role required alongside projectManager for updateProjectBillingInfo("").
resource "google_billing_account_iam_member" "killswitch_billing_admin" {
  billing_account_id = var.billing_account_id
  role               = "roles/billing.admin"
  member             = "serviceAccount:${google_service_account.killswitch.email}"
}

# GitHub Actions OIDC Workload Identity Federation (no long-lived SA JSON keys).
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github-actions"
  display_name              = "GitHub Actions OIDC Pool"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC Provider"

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }
  attribute_condition = "assertion.repository == '${var.github_repo}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}
