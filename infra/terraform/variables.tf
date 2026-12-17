variable "project_id" {
  description = "Dedicated GCP project ID for MutantBench."
  type        = string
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
  description = "Target GCP spend for MutantBench (Stage 1 kill switch fires at 50%, Stage 2 at 75%)."
  type        = number
  default     = 100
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
