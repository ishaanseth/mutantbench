resource "google_bigquery_dataset" "mutantbench" {
  dataset_id                  = "mutantbench"
  friendly_name               = "MutantBench Results"
  location                    = var.region
  default_table_expiration_ms = null
  labels                      = local.common_labels

  depends_on = [google_project_service.apis]
}

locals {
  bq_tables = [
    "packages",
    "tasks",
    "task_variants",
    "mutants",
    "generations",
    "executions",
    "mutant_results",
    "llm_ledger",
  ]
}

resource "google_bigquery_table" "tables" {
  for_each   = toset(local.bq_tables)
  dataset_id = google_bigquery_dataset.mutantbench.dataset_id
  table_id   = each.value
  labels     = local.common_labels
  schema     = file("${path.module}/../../src/mutantbench/store/schemas/${each.value}.json")

  time_partitioning {
    type  = "DAY"
    field = "run_date"
  }

  clustering = contains(["generations", "executions", "mutant_results", "llm_ledger"], each.value) ? ["model"] : []

  deletion_protection = false
}
