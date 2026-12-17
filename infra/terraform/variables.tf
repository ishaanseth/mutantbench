variable "project_id" {
  description = "Dedicated GCP project ID for MutantBench."
  type        = string
  default     = "mutantbench-ishaanseth"
}

variable "project_number" {
  description = "Numeric GCP project number (required for Budget scope & Eventarc)."
  type        = string
}

variable "billing_account_id" {
  description = "GCP Billing Account ID (pass via gitignored terraform.tfvars; never commit)."
  type        = string
  sensitive   = true
}

variable "region" {
  description = "Single GCP region for all MutantBench resources."
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "Primary Compute Engine zone for Spot worker pool."
  type        = string
  default     = "us-central1-a"
}

variable "github_repo" {
  description = "GitHub repository allowed to deploy via OIDC Workload Identity."
  type        = string
  default     = "ishaanseth/mutantbench"
}

variable "gcp_budget_target_usd" {
  description = "Target GCP spend for MutantBench in USD (Stage 1 fires at 50%, Stage 2 at 75%)."
  type        = number
  default     = 100
}

variable "budget_currency_code" {
  description = "Billing account currency code (e.g. INR, USD); leave empty to inherit from billing account."
  type        = string
  default     = ""
}

variable "gcp_budget_target_units" {
  description = "Target budget amount in native billing currency units (overrides gcp_budget_target_usd when > 0, e.g. 8500 for INR)."
  type        = number
  default     = 0
}

variable "worker_machine_type" {
  description = "Spot VM machine type resolved by preflight_quota.sh."
  type        = string
  default     = "c2d-highcpu-8"
}

variable "worker_target_size" {
  description = "Initial MIG size (keep 0 until kill switch is deployed and preflight passes)."
  type        = number
  default     = 0
}

variable "worker_disk_type" {
  description = "Boot disk type for Spot workers (pd-balanced or pd-standard)."
  type        = string
  default     = "pd-balanced"

  validation {
    condition     = contains(["pd-balanced", "pd-standard"], var.worker_disk_type)
    error_message = "worker_disk_type must be pd-balanced or pd-standard."
  }
}

variable "worker_disk_size_gb" {
  description = "Boot disk size in GB for Spot workers (capped at <= 50 GB)."
  type        = number
  default     = 30

  validation {
    condition     = var.worker_disk_size_gb >= 20 && var.worker_disk_size_gb <= 50
    error_message = "worker_disk_size_gb must be between 20 and 50 GB."
  }
}
