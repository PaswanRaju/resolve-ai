# Two roles for the running app, each allowed only what it needs.
#
#   execution role: used by ECS itself to start the task (pull images, read secrets, write logs)
#   task role:      used by our code at runtime (call Claude on Bedrock, nothing else)
#
# No AWS access keys exist anywhere: the AWS SDK in the container gets short-lived credentials
# for the task role automatically.

data "aws_iam_policy_document" "ecs_tasks_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    # Only ECS tasks in this account (protects against the "confused deputy" problem).
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# ---- Execution role

resource "aws_iam_role" "execution" {
  name               = "${local.name}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

data "aws_iam_policy_document" "execution" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"] # this action has no resource-level scoping
    resources = ["*"]
  }
  statement {
    sid       = "PullOurImages"
    actions   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [for r in aws_ecr_repository.app : r.arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.app.arn}:*"]
  }
  statement {
    sid       = "ReadOurSecrets"
    actions   = ["ssm:GetParameters"]
    resources = ["${local.ssm_arn}/*"]
  }
}

resource "aws_iam_role_policy" "execution" {
  name   = "start-task"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution.json
}

# ---- Task role (what the backend code may do)

resource "aws_iam_role" "task" {
  name               = "${local.name}-ecs-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

locals {
  bedrock_models = compact([var.llm_model_id, var.llm_fallback_model_id])
}

data "aws_iam_policy_document" "task" {
  # Claude through Bedrock's Messages API endpoint (bedrock-mantle), only our models.
  statement {
    sid       = "InvokeClaude"
    actions   = ["bedrock-mantle:CreateInference"]
    resources = ["arn:aws:bedrock-mantle:${var.region}:${local.account_id}:project/*"]

    dynamic "condition" {
      for_each = var.restrict_bedrock_models ? [1] : []
      content {
        test     = "StringLike"
        variable = "bedrock-mantle:Model"
        # "*" in front also matches the value if AWS reports it as a full model ARN.
        values = [for m in local.bedrock_models : "*${m}"]
      }
    }
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "call-claude"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}
