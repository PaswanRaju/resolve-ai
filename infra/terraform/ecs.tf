# The app on ECS Fargate: one task with four containers that talk over localhost, exactly like
# Docker Compose but without MongoDB (that's Atlas).
#
#   frontend :3000  <- the load balancer sends traffic here
#   backend  :8000  <- only the frontend calls it (http://localhost:8000)
#   worker          <- embeds new tickets from the Redis job stream
#   redis    :6379  <- cache, rate limits, job queue (in memory; losing it on restart is harmless)
#
# One task means one public IP and no service discovery to pay for. The trade-off: the parts
# can't be scaled separately. Splitting them into services is the next step at real traffic.

resource "aws_ecs_cluster" "main" {
  name = local.name

  setting {
    name  = "containerInsights"
    value = "disabled" # extra CloudWatch metrics cost money; the demo doesn't need them
  }
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${local.name}"
  retention_in_days = var.log_retention_days
}

locals {
  log_config = {
    logDriver = "awslogs"
    options = {
      awslogs-group         = aws_cloudwatch_log_group.app.name
      awslogs-region        = var.region
      awslogs-stream-prefix = "app"
    }
  }

  # Settings shared by the backend and the worker (see backend/app/config.py).
  backend_env = {
    ENVIRONMENT                   = "production"
    MONGO_DB                      = "resolve_ai"
    REDIS_URL                     = "redis://localhost:6379/0"
    LLM_PROVIDER                  = "bedrock"
    AWS_REGION                    = var.region
    BEDROCK_LLM_MODEL_ID          = var.llm_model_id
    BEDROCK_LLM_FALLBACK_MODEL_ID = var.llm_fallback_model_id
    LLM_INPUT_USD_PER_MTOK        = tostring(var.llm_input_usd_per_mtok)
    LLM_OUTPUT_USD_PER_MTOK       = tostring(var.llm_output_usd_per_mtok)
    DAILY_AI_BUDGET_USD           = tostring(var.daily_ai_budget_usd)
    # The small local embedding model is baked into the image: free, and the same model the
    # search quality numbers in the README were measured with.
    EMBEDDING_PROVIDER = "local"
    BACKGROUND_JOBS    = "redis"
    DEMO_LOGIN_ENABLED = "true"
    LOG_JSON           = "true"
  }

  # Secrets: ECS reads them from SSM Parameter Store when the task starts and passes them in as
  # environment variables. They never appear in the image, the task definition or GitHub.
  backend_secrets = ["MONGO_URI", "JWT_SECRET", "DEMO_REQUESTER_PASSWORD", "DEMO_ENGINEER_PASSWORD", "DEMO_ADMIN_PASSWORD"]

  # Images: ":latest" is only a starting point. The deploy pipeline registers a new revision of
  # this task definition with images tagged by commit SHA.
  backend_image = "${local.backend_ecr}:latest"
  web_image     = "${local.web_ecr}:latest"

  redis_container = {
    name      = "redis"
    image     = "public.ecr.aws/docker/library/redis:7-alpine" # ECR Public: no Docker Hub rate limits
    essential = true
    # No disk persistence. Only keys with a TTL (caches, rate limits) may be evicted, so queued
    # jobs in the stream are never thrown away to make room.
    command          = ["redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "128mb", "--maxmemory-policy", "volatile-lru"]
    healthCheck      = { command = ["CMD", "redis-cli", "ping"], interval = 10, timeout = 3, retries = 5, startPeriod = 5 }
    logConfiguration = local.log_config
  }

  backend_container = {
    name        = "backend"
    image       = local.backend_image
    essential   = true
    environment = [for k, v in local.backend_env : { name = k, value = v }]
    secrets     = [for s in local.backend_secrets : { name = s, valueFrom = "${local.ssm_arn}/${s}" }]
    dependsOn   = [{ containerName = "redis", condition = "HEALTHY" }]
    healthCheck = {
      command     = ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"]
      interval    = 15
      timeout     = 5
      retries     = 3
      startPeriod = 60 # loading the embedding model and creating demo users takes a moment
    }
    logConfiguration = local.log_config
  }

  worker_container = {
    name             = "worker"
    image            = local.backend_image
    essential        = false # if the worker dies, keep serving pages; ECS restarts it (below)
    command          = ["python", "-m", "app.worker"]
    environment      = [for k, v in merge(local.backend_env, { CREATE_SEARCH_INDEXES = "false" }) : { name = k, value = v }]
    secrets          = [{ name = "MONGO_URI", valueFrom = "${local.ssm_arn}/MONGO_URI" }]
    dependsOn        = [{ containerName = "redis", condition = "HEALTHY" }]
    restartPolicy    = { enabled = true, restartAttemptPeriod = 60 }
    logConfiguration = local.log_config
  }

  frontend_container = {
    name         = "frontend"
    image        = local.web_image
    essential    = true
    portMappings = [{ containerPort = 3000, protocol = "tcp" }]
    environment = [
      { name = "BACKEND_URL", value = "http://localhost:8000" },
      # Browsers drop "Secure" cookies on plain HTTP, which would make logging in impossible.
      { name = "COOKIE_SECURE", value = tostring(var.cookie_secure) },
    ]
    dependsOn = [{ containerName = "backend", condition = "HEALTHY" }]
    healthCheck = {
      command     = ["CMD-SHELL", "wget -q -O /dev/null http://localhost:3000/api/health || exit 1"]
      interval    = 15
      timeout     = 5
      retries     = 3
      startPeriod = 20
    }
    logConfiguration = local.log_config
  }
}

resource "aws_ecs_task_definition" "app" {
  family                   = local.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc" # all containers share one network: they reach each other on localhost
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  # Graviton (ARM) is about 20% cheaper than x86 on Fargate. Images are built for linux/arm64.
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([
    local.redis_container,
    local.backend_container,
    local.worker_container,
    local.frontend_container,
  ])
}

resource "aws_ecs_service" "app" {
  name            = local.name
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.app.arn
  launch_type     = "FARGATE"

  # Starts with no tasks: the images don't exist until the deploy pipeline pushes them. The first
  # deploy sets it to 1. After that, Terraform leaves the count and the running revision alone
  # (the pipeline owns them; `make deploy-pause` / `deploy-resume` change the count).
  desired_count = 0

  # Rolling deploy: start the new task next to the old one, move traffic, then stop the old one.
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200

  # If new tasks keep failing their health checks, stop the deploy and go back to the last
  # version that worked.
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  health_check_grace_period_seconds = 120

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = true # needed to reach the internet without a NAT gateway
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.frontend.arn
    container_name   = "frontend"
    container_port   = 3000
  }

  lifecycle {
    ignore_changes = [task_definition, desired_count]
  }

  depends_on = [aws_lb_listener.http]
}

# ---- One-off seeding task: generates the 2,000 synthetic tickets, loads them into Atlas and
# embeds them. Run with `make deploy-seed`. Uses the newest backend image (":latest").

resource "aws_ecs_task_definition" "seed" {
  family                   = "${local.name}-seed"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name      = "seed"
    image     = local.backend_image
    essential = true
    command = ["sh", "-c", join(" && ", [
      "python -m seed.generate --n 2000 --seed 42 --out /tmp/tickets.jsonl",
      "python -m seed.load /tmp/tickets.jsonl --replace",
      "python -m scripts.reembed",
    ])]
    environment      = [for k, v in local.backend_env : { name = k, value = v }]
    secrets          = [{ name = "MONGO_URI", valueFrom = "${local.ssm_arn}/MONGO_URI" }]
    logConfiguration = merge(local.log_config, { options = merge(local.log_config.options, { awslogs-stream-prefix = "seed" }) })
  }])
}
