# Container image repositories. The worker uses the backend image with a different command,
# so two repositories are enough. Images are tagged with the git commit SHA by the deploy pipeline.

resource "aws_ecr_repository" "app" {
  for_each = toset(["backend", "frontend"])

  name                 = "${local.name}-${each.key}"
  image_tag_mutability = "MUTABLE" # the pipeline also moves a "latest" tag, used by the seed task
  force_delete         = true      # `make deploy-down` deletes the images too

  image_scanning_configuration {
    scan_on_push = true # free basic scan for known vulnerabilities
  }
}

# Keep only the 5 newest images, so storage stays at a few cents.
resource "aws_ecr_lifecycle_policy" "app" {
  for_each   = aws_ecr_repository.app
  repository = each.value.name

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last 5 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 5
      }
      action = { type = "expire" }
    }]
  })
}
