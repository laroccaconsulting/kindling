# A zone of its own for the demo (ADR 0004 budgets $0.50 for it), so the parent domain's DNS can be
# anywhere: delegate with one NS record there, or let parent_zone_id do it.

resource "aws_route53_zone" "demo" {
  name = var.domain
}

resource "aws_route53_record" "delegation" {
  count   = var.parent_zone_id == null ? 0 : 1
  zone_id = var.parent_zone_id
  name    = var.domain
  type    = "NS"
  ttl     = 3600
  records = aws_route53_zone.demo.name_servers
}

# The portal: suture.<domain> → CloudFront.
resource "aws_route53_record" "portal" {
  for_each = toset(["A", "AAAA"])
  zone_id  = aws_route53_zone.demo.zone_id
  name     = var.domain
  type     = each.key
  alias {
    name                   = aws_cloudfront_distribution.portal.domain_name
    zone_id                = aws_cloudfront_distribution.portal.hosted_zone_id
    evaluate_target_health = false
  }
}

# The instance: Superset, and the origin CloudFront sends /fhir/* to.
resource "aws_route53_record" "instance" {
  for_each = toset(["superset", "origin"])
  zone_id  = aws_route53_zone.demo.zone_id
  name     = "${each.key}.${var.domain}"
  type     = "A"
  ttl      = 300
  records  = [aws_eip.instance.public_ip]
}

resource "aws_acm_certificate" "portal" {
  provider          = aws.us_east_1
  domain_name       = var.domain
  validation_method = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "certificate_validation" {
  for_each = {
    for o in aws_acm_certificate.portal.domain_validation_options : o.domain_name => o
  }
  zone_id         = aws_route53_zone.demo.zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  ttl             = 300
  records         = [each.value.resource_record_value]
  allow_overwrite = true
}

# Waits until the zone is delegated: on a first apply without parent_zone_id, apply the zone
# alone first (-target=aws_route53_zone.demo), delegate it, then apply the rest.
resource "aws_acm_certificate_validation" "portal" {
  provider                = aws.us_east_1
  certificate_arn         = aws_acm_certificate.portal.arn
  validation_record_fqdns = [for r in aws_route53_record.certificate_validation : r.fqdn]
}
