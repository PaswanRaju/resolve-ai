terraform {
  required_version = ">= 1.9"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # State is kept in a local file (terraform.tfstate, git-ignored) on the computer that runs
  # `make deploy-up`. Keep that file: it's how `make deploy-down` knows what to delete.
  # Team setup would move it to an S3 bucket with locking instead.
}

provider "aws" {
  region = var.region

  # Every resource gets these tags, so leftovers are easy to find:
  #   aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=resolve-ai
  default_tags {
    tags = {
      Project   = "resolve-ai"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  name       = "resolve-ai"
  account_id = data.aws_caller_identity.current.account_id

  # Where the app's secrets live in SSM Parameter Store (put there by infra/scripts/put-secrets.sh,
  # never by Terraform, so secret values never end up in the Terraform state file).
  ssm_prefix  = "/${local.name}"
  ssm_arn     = "arn:aws:ssm:${var.region}:${local.account_id}:parameter${local.ssm_prefix}"
  backend_ecr = aws_ecr_repository.app["backend"].repository_url
  web_ecr     = aws_ecr_repository.app["frontend"].repository_url
}
