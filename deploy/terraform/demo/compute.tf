# One spot instance in an Auto Scaling group of one (ADR 0004). Public subnets only: no NAT gateway.
# No SSH: use SSM Session Manager. deploy/boot.sh does the rest at boot.

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "demo" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_hostnames = true
  tags                 = { Name = "suture-demo" }
}

resource "aws_internet_gateway" "demo" {
  vpc_id = aws_vpc.demo.id
}

# Two zones, so a spot shortage in one doesn't stop the replacement.
resource "aws_subnet" "public" {
  count                   = 2
  vpc_id                  = aws_vpc.demo.id
  availability_zone       = data.aws_availability_zones.available.names[count.index]
  cidr_block              = cidrsubnet(aws_vpc.demo.cidr_block, 8, count.index)
  map_public_ip_on_launch = true
  tags                    = { Name = "suture-demo-public-${count.index}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.demo.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.demo.id
  }
}

resource "aws_route_table_association" "public" {
  count          = length(aws_subnet.public)
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

resource "aws_security_group" "instance" {
  name        = "suture-demo"
  description = "HTTP and HTTPS to Caddy only"
  vpc_id      = aws_vpc.demo.id

  ingress {
    description = "HTTP (ACME challenges, redirects)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "Packages, images, S3, SSM, ACME"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# A fixed address for origin.* and superset.*; each new instance takes it over at boot. Costs the
# same as the public IPv4 address ADR 0004 already budgets.
resource "aws_eip" "instance" {
  domain = "vpc"
  tags   = { Name = "suture-demo" }
}

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-${var.architecture}"
}

resource "aws_launch_template" "instance" {
  name_prefix            = "suture-demo-"
  image_id               = nonsensitive(data.aws_ssm_parameter.al2023.value)
  vpc_security_group_ids = [aws_security_group.instance.id]
  update_default_version = true

  iam_instance_profile {
    arn = aws_iam_instance_profile.instance.arn
  }

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_type           = "gp3"
      volume_size           = 20
      encrypted             = true
      delete_on_termination = true
    }
  }

  user_data = base64encode(templatefile("${path.module}/user_data.sh.tftpl", {
    region           = var.region
    artifacts_bucket = aws_s3_bucket.this["artifacts"].id
    public_host      = var.domain
    origin_host      = "origin.${var.domain}"
    superset_host    = "superset.${var.domain}"
    acme_email       = coalesce(var.acme_email, var.alert_email)
    ssm_prefix       = local.ssm_prefix
    eip_allocation   = aws_eip.instance.allocation_id
    repository_url   = var.repository_url
  }))

  tag_specifications {
    resource_type = "instance"
    tags          = { Name = "suture-demo", Project = "suture" }
  }
  tag_specifications {
    resource_type = "volume"
    tags          = { Name = "suture-demo", Project = "suture" }
  }
}

resource "aws_autoscaling_group" "instance" {
  name                = "suture-demo"
  min_size            = 1
  max_size            = 1
  desired_capacity    = 1
  vpc_zone_identifier = aws_subnet.public[*].id
  health_check_type   = "EC2"
  capacity_rebalance  = true

  mixed_instances_policy {
    instances_distribution {
      on_demand_base_capacity                  = 0
      on_demand_percentage_above_base_capacity = 0
      spot_allocation_strategy                 = "price-capacity-optimized"
    }
    launch_template {
      launch_template_specification {
        launch_template_id = aws_launch_template.instance.id
        version            = aws_launch_template.instance.latest_version
      }
      dynamic "override" {
        for_each = var.instance_types
        content {
          instance_type = override.value
        }
      }
    }
  }

  # A new launch template (user data, AMI) replaces the instance. With one instance that means a
  # few minutes of FHIR and Superset downtime; the static portal stays up.
  instance_refresh {
    strategy = "Rolling"
    preferences {
      min_healthy_percentage = 0
    }
  }

  tag {
    key                 = "Name"
    value               = "suture-demo"
    propagate_at_launch = true
  }
}
