#!/usr/bin/env bash
# Stores the app's secrets in AWS SSM Parameter Store as encrypted SecureString parameters.
#   - Free (standard parameters, encrypted with the AWS-managed key).
#   - Done here, not in Terraform, so the values never end up in the Terraform state file.
#   - Run once. They survive `make deploy-down`, so the next `make deploy-up` needs nothing new.
#     `make deploy-nuke` deletes them.
set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
PREFIX="/resolve-ai"

put() { # name value
  aws ssm put-parameter --region "$REGION" --name "$PREFIX/$1" --type SecureString \
    --value "$2" --overwrite >/dev/null
  echo "  saved $PREFIX/$1"
}

echo "Account: $(aws sts get-caller-identity --query Account --output text), region: $REGION"
echo
echo "Paste your MongoDB Atlas connection string (mongodb+srv://...). It won't be shown."
read -r -s -p "MONGO_URI: " mongo_uri
echo
case "$mongo_uri" in
  mongodb+srv://* | mongodb://*) ;;
  *) echo "That doesn't look like a MongoDB connection string." >&2; exit 1 ;;
esac
put MONGO_URI "$mongo_uri"

# Signs login tokens. Random and long; nobody needs to know it.
put JWT_SECRET "$(openssl rand -base64 48 | tr -d '\n')"

echo
echo "Demo account passwords. Press Enter to generate a random one (it's printed once)."
for role in REQUESTER ENGINEER ADMIN; do
  read -r -s -p "DEMO_${role}_PASSWORD: " pw
  echo
  if [ -z "$pw" ]; then
    pw="$(openssl rand -base64 18 | tr -d '\n/+=')"
    echo "  generated demo.$(echo "$role" | tr '[:upper:]' '[:lower:]') password: $pw"
  fi
  put "DEMO_${role}_PASSWORD" "$pw"
done

echo
echo "Done. A running app picks up changed values the next time a task starts"
echo "(make deploy-pause && make deploy-resume, or the next deploy)."
