# One EC2 server for Literate's production stack, reached by its IP address (docs/DEPLOY.md,
# "Single server on AWS by IP"). Creates: an SSH key pair, a security group, an arm64 Ubuntu 24.04
# instance with an encrypted gp3 disk, an Elastic IP, a private versioned S3 bucket for backups,
# and an instance role that may write to that bucket only.
#
#   cd deploy/aws/terraform
#   terraform init
#   terraform apply -var "ssh_public_key_file=~/.ssh/literate_aws.pub" -var "admin_cidr=<your IP>/32"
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

variable "instance_type" {
  description = "arm64 (Graviton) type: t4g.medium is 2 vCPU and 4 GiB."
  type        = string
  default     = "t4g.medium"
}

variable "disk_gib" {
  type    = number
  default = 50
}

variable "ssh_public_key_file" {
  description = "The public half of the key used to reach the server over SSH."
  type        = string
}

variable "admin_cidr" {
  description = "The only address range allowed on SSH, e.g. your own IP with /32."
  type        = string
}

data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical
  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*"]
  }
  filter {
    name   = "architecture"
    values = ["arm64"]
  }
}

# Its own small network: the account's default VPC may have no internet gateway.
data "aws_availability_zones" "here" {
  state = "available"
}

resource "aws_vpc" "main" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = {
    Name = "literate-prod"
  }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags = {
    Name = "literate-prod"
  }
}

resource "aws_subnet" "public" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.42.1.0/24"
  availability_zone = data.aws_availability_zones.here.names[0]
  tags = {
    Name = "literate-prod-public"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }
  tags = {
    Name = "literate-prod-public"
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

data "aws_caller_identity" "me" {}

resource "aws_key_pair" "admin" {
  key_name   = "literate-prod-admin"
  public_key = file(pathexpand(var.ssh_public_key_file))
}

resource "aws_security_group" "web" {
  name        = "literate-prod"
  description = "Literate: HTTP and HTTPS from anywhere, SSH from the admin only"
  vpc_id      = aws_vpc.main.id

  ingress {
    description      = "HTTP (redirect to HTTPS, ACME challenge)"
    from_port        = 80
    to_port          = 80
    protocol         = "tcp"
    cidr_blocks      = ["0.0.0.0/0"]
    ipv6_cidr_blocks = ["::/0"]
  }
  ingress {
    description      = "HTTPS"
    from_port        = 443
    to_port          = 443
    protocol         = "tcp"
    cidr_blocks      = ["0.0.0.0/0"]
    ipv6_cidr_blocks = ["::/0"]
  }
  ingress {
    description      = "HTTP/3"
    from_port        = 443
    to_port          = 443
    protocol         = "udp"
    cidr_blocks      = ["0.0.0.0/0"]
    ipv6_cidr_blocks = ["::/0"]
  }
  ingress {
    description = "SSH from the admin only"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }
  egress {
    from_port        = 0
    to_port          = 0
    protocol         = "-1"
    cidr_blocks      = ["0.0.0.0/0"]
    ipv6_cidr_blocks = ["::/0"]
  }
}

resource "aws_s3_bucket" "backups" {
  bucket = "literate-prod-backups-${data.aws_caller_identity.me.account_id}"
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Both rules, or old backups are billed for ever (docs/DEPLOY.md, "S3 bucket").
resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    id     = "expire-prod-backups"
    status = "Enabled"
    filter {
      prefix = "prod/"
    }
    expiration {
      days = 30
    }
    noncurrent_version_expiration {
      noncurrent_days = 7
    }
  }
  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}
    expiration {
      expired_object_delete_marker = true
    }
  }
}

resource "aws_iam_role" "server" {
  name = "literate-prod-server"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "backups" {
  name = "literate-prod-backups"
  role = aws_iam_role.server.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:GetObject", "s3:ListBucket"]
      Resource = [aws_s3_bucket.backups.arn, "${aws_s3_bucket.backups.arn}/*"]
    }]
  })
}

resource "aws_iam_instance_profile" "server" {
  name = "literate-prod-server"
  role = aws_iam_role.server.name
}

resource "aws_instance" "server" {
  ami                    = data.aws_ami.ubuntu.id
  instance_type          = var.instance_type
  key_name               = aws_key_pair.admin.key_name
  subnet_id              = aws_subnet.public.id
  vpc_security_group_ids = [aws_security_group.web.id]
  iam_instance_profile   = aws_iam_instance_profile.server.name

  root_block_device {
    volume_type = "gp3"
    volume_size = var.disk_gib
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required" # IMDSv2 only
  }

  # Docker Engine with the Compose plugin, the AWS CLI for backups, and the proxy network.
  user_data = <<-EOF
    #!/bin/bash
    set -euo pipefail
    apt-get update
    apt-get install -y ca-certificates curl unattended-upgrades
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
    apt-get update
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    snap install aws-cli --classic
    usermod -aG docker ubuntu
    docker network create literate-proxy || true
    install -d -o ubuntu -g ubuntu /opt/literate
    touch /var/lib/cloud/instance/literate-ready
  EOF

  tags = {
    Name = "literate-prod"
  }

  lifecycle {
    ignore_changes = [ami, user_data]
  }
}

resource "aws_eip" "server" {
  instance   = aws_instance.server.id
  domain     = "vpc"
  depends_on = [aws_internet_gateway.main]
  tags = {
    Name = "literate-prod"
  }
}

output "ip" {
  value = aws_eip.server.public_ip
}

output "host" {
  description = "The HTTPS name: the IP inside sslip.io, which resolves to the IP itself."
  value       = "${replace(aws_eip.server.public_ip, ".", "-")}.sslip.io"
}

output "backup_bucket" {
  value = aws_s3_bucket.backups.bucket
}
