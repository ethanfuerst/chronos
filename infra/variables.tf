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
