terraform {
  required_version = "= 1.14.9"

  backend "s3" {
    region                      = "us-east-1"
    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_s3_checksum            = true
    use_lockfile                = true
  }

  required_providers {
    digitalocean = {
      source  = "digitalocean/digitalocean"
      version = "~> 2.109.0"
    }
  }
}

resource "digitalocean_tag" "chronos" {
  name = "chronos-private-host"
}

resource "digitalocean_firewall" "chronos" {
  name = "chronos"
  tags = [digitalocean_tag.chronos.name]

  dynamic "inbound_rule" {
    for_each = var.bootstrap_ssh_cidr == null ? [] : [var.bootstrap_ssh_cidr]

    content {
      protocol         = "tcp"
      port_range       = "22"
      source_addresses = [inbound_rule.value]
    }
  }

  outbound_rule {
    protocol              = "tcp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }

  outbound_rule {
    protocol              = "udp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }

  outbound_rule {
    protocol              = "icmp"
    destination_addresses = ["0.0.0.0/0", "::/0"]
  }
}

resource "digitalocean_droplet" "chronos" {
  name       = "chronos"
  image      = "ubuntu-24-04-x64"
  region     = var.region
  size       = "s-1vcpu-2gb"
  ssh_keys   = [var.ssh_key_fingerprint]
  tags       = [digitalocean_tag.chronos.name]
  backups    = true
  monitoring = true
  user_data  = file("${path.module}/cloud-init.yaml")

  backup_policy {
    plan    = "weekly"
    weekday = "SUN"
    hour    = 4
  }

  lifecycle {
    # The provider infers this flag from an incomplete feature list.
    # The production plan gate checks the backup policy API directly.
    ignore_changes = [backups]
  }

  # Create the firewall before launching the tagged Droplet.
  depends_on = [digitalocean_firewall.chronos]
}
