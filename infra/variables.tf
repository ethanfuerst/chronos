variable "region" {
  description = "DigitalOcean region slug for the Droplet."
  type        = string
  nullable    = false
}

variable "ssh_key_fingerprint" {
  description = "Fingerprint of the SSH public key registered in DigitalOcean."
  type        = string
  nullable    = false
}

variable "bootstrap_ssh_cidr" {
  description = "Public IPv4 address of the workstation as a /32 for temporary bootstrap SSH."
  type        = string
  default     = null

  validation {
    condition     = var.bootstrap_ssh_cidr == null || try(cidrnetmask(var.bootstrap_ssh_cidr) == "255.255.255.255", false)
    error_message = "Set bootstrap_ssh_cidr to a single IPv4 address with a /32 prefix."
  }
}
