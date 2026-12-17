# Private Google Access subnet avoids Cloud NAT and external IPv4 fees.
resource "google_compute_network" "mb_vpc" {
  name                    = "mb-vpc"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_subnetwork" "mb_subnet" {
  name                     = "mb-workers-subnet"
  ip_cidr_range            = "10.20.0.0/24"
  region                   = var.region
  network                  = google_compute_network.mb_vpc.id
  private_ip_google_access = true
}

resource "google_compute_instance_template" "worker" {
  name_prefix  = "mb-worker-tmpl-"
  machine_type = var.worker_machine_type
  labels       = local.common_labels

  disk {
    source_image = "projects/cos-cloud/global/images/family/cos-stable"
    auto_delete  = true
    boot         = true
    disk_size_gb = var.worker_disk_size_gb
    disk_type    = var.worker_disk_type
  }

  # No access_config block => no external IPv4 address.
  network_interface {
    subnetwork = google_compute_subnetwork.mb_subnet.id
  }

  scheduling {
    provisioning_model          = "SPOT"
    preemptible                 = true
    automatic_restart           = false
    on_host_maintenance         = "TERMINATE"
    instance_termination_action = "DELETE"
    max_run_duration {
      seconds = 21600 # 6 hours hard VM ceiling (Layer 1 auto-teardown)
    }
  }

  service_account {
    email  = google_service_account.worker.email
    scopes = ["cloud-platform"]
  }

  metadata = {
    mb_bucket = google_storage_bucket.artifacts.name
  }

  lifecycle {
    create_before_destroy = true
  }
}

# Ephemeral Spot VMs are launched on-demand from `google_compute_instance_template.worker`
# (`--source-instance-template`) without a MIG so `instance_termination_action = "DELETE"`,
# `max_run_duration = 6h`, and idle `poweroff` delete both VM and boot disk without auto-respawn.
output "worker_instance_template" {
  description = "Self link of the hardened Spot worker instance template."
  value       = google_compute_instance_template.worker.self_link
}

output "artifacts_bucket" {
  description = "MutantBench artifacts and control-lock GCS bucket."
  value       = google_storage_bucket.artifacts.name
}
