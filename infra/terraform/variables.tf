variable "region" {
  description = "AWS region for everything. us-east-1 has the widest Bedrock model choice."
  type        = string
  default     = "us-east-1"
}

variable "github_repo" {
  description = "owner/name of the GitHub repository allowed to deploy (case-sensitive)."
  type        = string
  default     = "PaswanRaju/resolve-ai"
}

variable "github_environment" {
  description = "GitHub environment the deploy job runs in. Only jobs in it can assume the deploy role."
  type        = string
  default     = "production"
}

variable "create_github_oidc_provider" {
  description = "An AWS account can have only one GitHub OIDC provider. Set false if it already exists."
  type        = bool
  default     = true
}

# Fargate sizes must be valid pairs: 0.5 vCPU (512) allows 1-4 GB; 1 vCPU (1024) allows 2-8 GB.
variable "task_cpu" {
  description = "CPU units for the whole task (frontend + backend + worker + Redis). 1024 = 1 vCPU."
  type        = number
  default     = 512
}

variable "task_memory" {
  description = "Memory (MiB) for the whole task."
  type        = number
  default     = 2048
}

variable "llm_model_id" {
  description = "Claude model on Bedrock for Ask AI. Haiku keeps the demo cheap."
  type        = string
  default     = "anthropic.claude-haiku-5-5"
}

variable "llm_fallback_model_id" {
  description = "Model retried once if the main one declines to answer. Empty turns it off."
  type        = string
  default     = "anthropic.claude-haiku-4-5"
}

variable "llm_input_usd_per_mtok" {
  description = "Input price per million tokens, for the app's cost estimate. Check Bedrock's price page."
  type        = number
  default     = 0.10
}

variable "llm_output_usd_per_mtok" {
  description = "Output price per million tokens, for the app's cost estimate."
  type        = number
  default     = 0.50
}

variable "daily_ai_budget_usd" {
  description = "Ask AI pauses for the day once the estimated model spend reaches this."
  type        = number
  default     = 0.50
}

variable "restrict_bedrock_models" {
  description = "Allow the task to call only llm_model_id and llm_fallback_model_id. Set false only to debug an AccessDenied."
  type        = bool
  default     = true
}

variable "cookie_secure" {
  description = "Mark the login cookie Secure (HTTPS only). Keep false while the demo is served over plain HTTP."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "How long CloudWatch keeps container logs."
  type        = number
  default     = 7
}
