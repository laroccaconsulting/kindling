output "portal_url" {
  value = "https://${var.domain}"
}

output "superset_url" {
  value = "https://superset.${var.domain}"
}

output "name_servers" {
  description = "Delegate var.domain to these at the parent domain's DNS host (unless parent_zone_id did it)."
  value       = aws_route53_zone.demo.name_servers
}

output "artifacts_bucket" {
  value = aws_s3_bucket.this["artifacts"].id
}

output "portal_bucket" {
  value = aws_s3_bucket.this["portal"].id
}

output "distribution_id" {
  value = aws_cloudfront_distribution.portal.id
}

output "publish_role_arn" {
  description = "For the publish workflow: aws-actions/configure-aws-credentials role-to-assume."
  value       = aws_iam_role.publish.arn
}

output "autoscaling_group" {
  value = aws_autoscaling_group.instance.name
}

output "ssm_prefix" {
  value = local.ssm_prefix
}
