variable "region" {
  description = "Region for everything but the CloudFront certificate (ADR 0004 assumes us-east-1)."
  type        = string
  default     = "us-east-1"
}

variable "domain" {
  description = "The demo's host name, e.g. suture.example.com. Gets its own Route 53 zone; superset.<domain> and origin.<domain> live in it."
  type        = string
}

variable "parent_zone_id" {
  description = "Route 53 zone of the parent domain, if it's in this account: the NS delegation is then made here. Otherwise add the zone's name servers (output) at the parent's DNS host."
  type        = string
  default     = null
}

variable "alert_email" {
  description = "Gets the budget alerts."
  type        = string
}

variable "acme_email" {
  description = "Let's Encrypt account email for the instance's certificates. Defaults to alert_email."
  type        = string
  default     = null
}

variable "monthly_budget_usd" {
  description = "Critical budget alert (ADR 0004: $20). A warning goes out at 75% ($15)."
  type        = number
  default     = 20
}

variable "instance_types" {
  description = "Spot instance types, most preferred first. All must share one architecture."
  type        = list(string)
  default     = ["t4g.medium"]
}

variable "architecture" {
  description = "arm64 for t4g (ADR 0004), x86_64 for the t3a fallback."
  type        = string
  default     = "arm64"
  validation {
    condition     = contains(["arm64", "x86_64"], var.architecture)
    error_message = "architecture must be arm64 or x86_64."
  }
}

variable "github_repository" {
  description = "owner/name of the repository whose publish workflow may write the buckets."
  type        = string
  default     = "laroccaconsulting/suture"
}

variable "github_environment" {
  description = "GitHub environment the publish job runs in; only that job can assume the role."
  type        = string
  default     = "demo"
}

variable "create_github_oidc_provider" {
  description = "An account has one OIDC provider for GitHub. Set false if it already exists."
  type        = bool
  default     = true
}

variable "repository_url" {
  description = "Where the instance clones the deploy files from (public)."
  type        = string
  default     = "https://github.com/laroccaconsulting/suture.git"
}
