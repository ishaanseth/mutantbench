resource "google_storage_bucket" "artifacts" {
  name                        = "${var.project_id}-mb-artifacts"
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  force_destroy               = false
  labels                      = local.common_labels

  lifecycle_rule {
    condition {
      age            = 90
      matches_prefix = ["raw/", "tmp/"]
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_artifact_registry_repository" "containers" {
  location               = var.region
  repository_id          = "mutantbench"
  format                 = "DOCKER"
  description            = "MutantBench base and layered package environment images."
  labels                 = local.common_labels
  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "delete-old-images"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "604800s"
    }
  }

  cleanup_policies {
    id     = "keep-latest-three"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "mutantbench-gemini-api-key"
  labels    = local.common_labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}
