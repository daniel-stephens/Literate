# One small Lightsail server for Literate's production stack, reached by its IP address (docs/DEPLOY.md,
# "Single server on AWS by IP"): a fixed-price plan (small_3_0: 2 GiB, 2 vCPU, 60 GB disk, about
# $12 a month with its IP and traffic), a static IP, a firewall that opens 80 and 443 to all and SSH to
# the admin only, and daily automatic snapshots of the disk as the backup.
#
#   cd deploy/aws/terraform
#   terraform init
#   terraform apply   # reads prod.auto.tfvars: ssh_public_key_file, admin_cidr
#
# State is kept locally (terraform.tfstate, git-ignored): keep it, it is how a later apply or
# destroy finds these resources.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project = "literate"
      Stack   = "prod"
    }
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "bundle_id" {
  description = "Lightsail plan: small_3_0 is 2 GiB and 2 vCPU (x86_64), about $12 a month."
  type        = string
  default     = "small_3_0"
}

variable "ssh_public_key_file" {
  description = "The public half of the key used to reach the server over SSH."
  type        = string
}

variable "admin_cidr" {
  description = "The only address range allowed on SSH, e.g. your own IP with /32."
  type        = string
}

data "aws_availability_zones" "here" {
  state = "available"
}

resource "aws_lightsail_key_pair" "admin" {
  name       = "literate-prod-admin"
  public_key = file(pathexpand(var.ssh_public_key_file))
}

resource "aws_lightsail_instance" "server" {
  name              = "literate-prod"
  availability_zone = data.aws_availability_zones.here.names[0]
  blueprint_id      = "ubuntu_24_04"
  bundle_id         = var.bundle_id
  key_pair_name     = aws_lightsail_key_pair.admin.name

  add_on {
    type          = "AutoSnapshot"
    snapshot_time = "07:00" # UTC: a daily snapshot of the whole disk, the last seven kept
    status        = "Enabled"
  }

  # Docker Engine with the Compose plugin, 2 GiB of swap (the plan has 2 GiB of memory), the proxy
  # network, and the folder the deploy script copies into. Lightsail runs user_data with sh inside
  # its own script, whatever the first line says, so the commands stay POSIX (no pipefail).
  user_data = <<-EOF
    set -eu
    export DEBIAN_FRONTEND=noninteractive
    fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
    apt-get update
    apt-get install -y ca-certificates curl unattended-upgrades
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
    apt-get update
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
    usermod -aG docker ubuntu
    docker network create literate-proxy || true
    install -d -o ubuntu -g ubuntu /opt/literate
    touch /var/lib/cloud/instance/literate-ready
  EOF

  lifecycle {
    ignore_changes = [user_data]
  }
}

resource "aws_lightsail_static_ip" "server" {
  name = "literate-prod-ip"
}

resource "aws_lightsail_static_ip_attachment" "server" {
  static_ip_name = aws_lightsail_static_ip.server.name
  instance_name  = aws_lightsail_instance.server.name
}

resource "aws_lightsail_instance_public_ports" "server" {
  instance_name = aws_lightsail_instance.server.name

  port_info {
    protocol  = "tcp"
    from_port = 80
    to_port   = 80
    cidrs     = ["0.0.0.0/0"]
  }
  port_info {
    protocol  = "tcp"
    from_port = 443
    to_port   = 443
    cidrs     = ["0.0.0.0/0"]
  }
  port_info {
    protocol  = "udp"
    from_port = 443
    to_port   = 443
    cidrs     = ["0.0.0.0/0"]
  }
  port_info {
    protocol  = "tcp"
    from_port = 22
    to_port   = 22
    cidrs     = [var.admin_cidr]
  }
}

output "ip" {
  value = aws_lightsail_static_ip.server.ip_address
}

output "host" {
  description = "The HTTPS name: the IP inside sslip.io, which resolves to the IP itself."
  value       = "${replace(aws_lightsail_static_ip.server.ip_address, ".", "-")}.sslip.io"
}
