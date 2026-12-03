# Secrets the instance reads at boot (deploy/boot.sh). Generated here so nothing is made by hand,
# which means their values are in the state file: the state bucket is private and encrypted.
# Standard SecureString parameters with the AWS-managed key cost nothing.

locals {
  ssm_prefix = "/suture"
}

resource "random_password" "superset_secret" {
  length  = 64
  special = false
}

resource "random_password" "superset_admin" {
  length  = 32
  special = false
}

# CloudFront sends this to the instance on every request; Caddy refuses requests without it.
resource "random_password" "origin_secret" {
  length  = 48
  special = false
}

resource "aws_ssm_parameter" "secret" {
  for_each = {
    superset-secret         = random_password.superset_secret.result
    superset-admin-password = random_password.superset_admin.result
    origin-secret           = random_password.origin_secret.result
  }
  name  = "${local.ssm_prefix}/${each.key}"
  type  = "SecureString"
  value = each.value
}
