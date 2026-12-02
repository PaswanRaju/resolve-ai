#!/usr/bin/env bash
# Runs the one-off seeding task on Fargate: generates 2,000 synthetic tickets, loads them into
# MongoDB Atlas and embeds them. Atlas keeps the data, so this is needed once, not per deploy.
# Needs the backend image in ECR, i.e. after the first successful deploy.
set -euo pipefail

TF="terraform -chdir=$(dirname "$0")/../terraform"
REGION="${AWS_REGION:-us-east-1}"
CLUSTER="$($TF output -raw cluster)"
SUBNETS="$($TF output -json subnet_ids | tr -d '[]" \n')"
SG="$($TF output -raw app_security_group_id)"

echo "Starting the seeding task..."
TASK_ARN="$(aws ecs run-task --region "$REGION" --cluster "$CLUSTER" --launch-type FARGATE \
  --task-definition resolve-ai-seed \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=ENABLED}" \
  --query 'tasks[0].taskArn' --output text)"
echo "Task: $TASK_ARN"
echo "Waiting for it to finish (a few minutes). Logs: CloudWatch > /ecs/resolve-ai > seed/..."

aws ecs wait tasks-stopped --region "$REGION" --cluster "$CLUSTER" --tasks "$TASK_ARN"

CODE="$(aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" --tasks "$TASK_ARN" \
  --query 'tasks[0].containers[0].exitCode' --output text)"
if [ "$CODE" = "0" ]; then
  echo "Seeded."
else
  REASON="$(aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" --tasks "$TASK_ARN" \
    --query 'tasks[0].stoppedReason' --output text)"
  echo "Seeding failed (exit code $CODE): $REASON. Check the seed logs in CloudWatch." >&2
  exit 1
fi
