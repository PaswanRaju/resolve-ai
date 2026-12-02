# Application Load Balancer: the app's public address (http://<name>.elb.amazonaws.com).
# It sends traffic only to the frontend container, and only to a task that passes the health check.

resource "aws_lb" "main" {
  name               = local.name
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = aws_subnet.public[*].id

  # Ask AI streams its progress; give a slow model answer room before the connection is cut.
  idle_timeout = 120
}

resource "aws_lb_target_group" "frontend" {
  name        = "${local.name}-web"
  port        = 3000
  protocol    = "HTTP"
  vpc_id      = aws_vpc.main.id
  target_type = "ip" # Fargate tasks are registered by their IP address

  # When a task is replaced, give in-flight requests 30 s to finish (default is 300 s).
  deregistration_delay = 30

  health_check {
    path                = "/api/health" # liveness of the frontend; see frontend/app/api/health
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.frontend.arn
  }
}
