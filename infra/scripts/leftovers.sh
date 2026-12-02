#!/usr/bin/env bash
# After `make deploy-down`: lists anything still tagged Project=resolve-ai, so nothing keeps
# billing quietly. An empty list means everything is gone.
set -euo pipefail
REGION="${AWS_REGION:-us-east-1}"

echo "Resources still tagged Project=resolve-ai in $REGION:"
aws resourcegroupstaggingapi get-resources --region "$REGION" \
  --tag-filters Key=Project,Values=resolve-ai \
  --query 'ResourceTagMappingList[].ResourceARN' --output text | tr '\t' '\n' | sed 's/^/  /'

echo "Load balancers named resolve-ai:"
aws elbv2 describe-load-balancers --region "$REGION" --names resolve-ai \
  --query 'LoadBalancers[].DNSName' --output text 2>/dev/null | sed 's/^/  /' || echo "  none"

echo "SSM parameters under /resolve-ai (free, kept on purpose unless you ran deploy-nuke):"
aws ssm get-parameters-by-path --region "$REGION" --path /resolve-ai \
  --query 'Parameters[].Name' --output text | tr '\t' '\n' | sed 's/^/  /'
