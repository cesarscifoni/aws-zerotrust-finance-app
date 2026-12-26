locals {
  is_arm = can(regex("^(t4g|a1|m6g|m7g|c6g|c7g|r6g|r7g)\\.", var.instance_type))
  ami_ssm_param = local.is_arm ? (
    "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
  ) : (
    "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
  )
  ssm_prefix = "/${var.project_name}"
}

data "aws_caller_identity" "current" {}

data "aws_kms_alias" "ssm" {
  name = "alias/aws/ssm"
}

data "aws_ssm_parameter" "al2023_ami" {
  name = local.ami_ssm_param
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "random_id" "bucket_suffix" {
  byte_length = 4
}

resource "random_id" "app_secret_key" {
  byte_length = 32
}

# ==================== REDE ZERO-TRUST (PRIVATE SUBNET + S3 GATEWAY ENDPOINT) ====================
# - use_private_nat = true  (padrão Enterprise): EC2 em Subnet Privada com ZERO IP público,
#   saindo exclusivamente via NAT Gateway na Subnet Pública (~US$ 0,045/h).
# - use_private_nat = false (Modo FinOps): EC2 sem NAT Gateway (US$ 0 de NAT), protegida
#   por Security Group com ZERO regras Inbound + Tailscale.
# - Em ambos os modos, o S3 Gateway VPC Endpoint (US$ 0,00) mantém backups/deploys 100% na rede interna AWS!

resource "aws_vpc" "main" {
  cidr_block                       = "10.42.0.0/24"
  enable_dns_support               = true
  enable_dns_hostnames             = true
  assign_generated_ipv6_cidr_block = true

  tags = {
    Name = "${var.project_name}-vpc"
  }
}

resource "aws_internet_gateway" "igw" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "${var.project_name}-igw"
  }
}

resource "aws_subnet" "public" {
  vpc_id                          = aws_vpc.main.id
  cidr_block                      = "10.42.0.0/26"
  ipv6_cidr_block                 = cidrsubnet(aws_vpc.main.ipv6_cidr_block, 8, 0)
  availability_zone               = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch         = !var.use_private_nat
  assign_ipv6_address_on_creation = !var.use_private_nat

  tags = {
    Name = "${var.project_name}-public-subnet"
    Tier = "Public"
  }
}

resource "aws_subnet" "private" {
  vpc_id                          = aws_vpc.main.id
  cidr_block                      = "10.42.0.64/26"
  availability_zone               = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch         = false
  assign_ipv6_address_on_creation = false

  tags = {
    Name = "${var.project_name}-private-subnet"
    Tier = "Private"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.igw.id
  }

  route {
    ipv6_cidr_block = "::/0"
    gateway_id      = aws_internet_gateway.igw.id
  }

  tags = {
    Name = "${var.project_name}-public-rt"
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

# NAT Gateway (criado apenas quando use_private_nat = true — permite EC2 com 0 IP público sair p/ SSM/Tailscale/Docker)
resource "aws_eip" "nat" {
  count      = var.use_private_nat ? 1 : 0
  domain     = "vpc"
  depends_on = [aws_internet_gateway.igw]

  tags = {
    Name = "${var.project_name}-nat-eip"
  }
}

resource "aws_nat_gateway" "main" {
  count         = var.use_private_nat ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.public.id
  depends_on    = [aws_internet_gateway.igw]

  tags = {
    Name = "${var.project_name}-nat-gw"
  }
}

resource "aws_route_table" "private" {
  count  = var.use_private_nat ? 1 : 0
  vpc_id = aws_vpc.main.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.main[0].id
  }

  tags = {
    Name = "${var.project_name}-private-rt"
  }
}

resource "aws_route_table_association" "private" {
  count          = var.use_private_nat ? 1 : 0
  subnet_id      = aws_subnet.private.id
  route_table_id = aws_route_table.private[0].id
}

# S3 Gateway VPC Endpoint (US$ 0,00 — tráfego de backups/deploy vai pela rede privada AWS, sem tocar a internet nem pagar NAT!)
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids = concat(
    [aws_route_table.public.id],
    aws_route_table.private[*].id
  )

  tags = {
    Name = "${var.project_name}-s3-gateway-endpoint"
  }
}

# Security Group: ZERO portas de entrada abertas (nem 22, nem 80, nem 443!)
resource "aws_security_group" "ec2_private" {
  name        = "${var.project_name}-zero-inbound-sg"
  description = "Bloqueia todo trafego de entrada; acesso somente via Tailscale e AWS SSM"
  vpc_id      = aws_vpc.main.id

  # NENHUM bloco ingress -> 0 portas expostas!

  egress {
    description      = "Saida controlada para Tailscale (WireGuard/DERP), SSM, S3 Endpoint e updates"
    from_port        = 0
    to_port          = 0
    protocol         = "-1"
    cidr_blocks      = ["0.0.0.0/0"]
    ipv6_cidr_blocks = ["::/0"]
  }

  tags = {
    Name = "${var.project_name}-zero-inbound-sg"
  }
}

# ==================== SEGREDOS CRIPTOGRAFADOS (SSM PARAMETER STORE + KMS — US$ 0,00) ====================
# Nenhum segredo vai em texto plano no EC2 user_data; a instância lê e descriptografa em runtime via IAM Role!

resource "aws_ssm_parameter" "tailscale_auth_key" {
  name        = "${local.ssm_prefix}/tailscale_auth_key"
  description = "Chave de autenticacao Tailscale criptografada (KMS)"
  type        = "SecureString"
  tier        = "Standard"
  value       = var.tailscale_auth_key
}

resource "aws_ssm_parameter" "app_auth_user" {
  name        = "${local.ssm_prefix}/app_auth_user"
  description = "Usuario da tela de login do Controle Financeiro"
  type        = "SecureString"
  tier        = "Standard"
  value       = var.app_auth_user
}

resource "aws_ssm_parameter" "app_auth_password_hash" {
  name        = "${local.ssm_prefix}/app_auth_password_hash"
  description = "Hash PBKDF2-SHA256 da senha do Controle Financeiro"
  type        = "SecureString"
  tier        = "Standard"
  value       = var.app_auth_password_hash
}

resource "aws_ssm_parameter" "app_secret_key" {
  name        = "${local.ssm_prefix}/app_secret_key"
  description = "Chave criptografica de sessao Flask (256-bit)"
  type        = "SecureString"
  tier        = "Standard"
  value       = random_id.app_secret_key.hex
}

# ==================== S3 PRIVADO (BACKUPS + DEPLOY VIA SSM) ====================

resource "aws_s3_bucket" "backups" {
  bucket        = "${var.project_name}-backups-${random_id.bucket_suffix.hex}"
  force_destroy = var.s3_force_destroy

  tags = {
    Name = "${var.project_name}-backups"
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    id     = "expire-old-backups-30d"
    status = "Enabled"

    filter {
      prefix = "backups/"
    }

    expiration {
      days = 30
    }

    noncurrent_version_expiration {
      noncurrent_days = 15
    }
  }
}

# ==================== IAM LEAST PRIVILEGE (SEM CHAVES FIXAS) ====================

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ec2_role" {
  name               = "${var.project_name}-ec2-role-${random_id.bucket_suffix.hex}"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

# Permite AWS SSM Session Manager (terminal e deploy remoto sem abrir porta 22)
resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.ec2_role.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "s3_backups_access" {
  statement {
    sid       = "ListOwnBackupBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.backups.arn]
  }
  statement {
    sid       = "ReadWriteOwnBackupObjects"
    actions   = ["s3:PutObject", "s3:GetObject"]
    resources = ["${aws_s3_bucket.backups.arn}/*"]
  }
}

resource "aws_iam_role_policy" "s3_backups" {
  name   = "${var.project_name}-s3-backups-policy"
  role   = aws_iam_role.ec2_role.id
  policy = data.aws_iam_policy_document.s3_backups_access.json
}

# Acesso restrito aos segredos deste projeto no SSM Parameter Store + KMS AWS-managed
data "aws_iam_policy_document" "ssm_secrets_access" {
  statement {
    sid       = "ReadOwnAppSecrets"
    actions   = ["ssm:GetParameter", "ssm:GetParameters"]
    resources = ["arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter${local.ssm_prefix}/*"]
  }
  statement {
    sid       = "DecryptViaSsmKms"
    actions   = ["kms:Decrypt"]
    resources = [data.aws_kms_alias.ssm.target_key_arn]
  }
}

resource "aws_iam_role_policy" "ssm_secrets" {
  name   = "${var.project_name}-ssm-secrets-policy"
  role   = aws_iam_role.ec2_role.id
  policy = data.aws_iam_policy_document.ssm_secrets_access.json
}

resource "aws_iam_instance_profile" "ec2_profile" {
  name = "${var.project_name}-ec2-profile-${random_id.bucket_suffix.hex}"
  role = aws_iam_role.ec2_role.name
}

# ==================== INSTÂNCIA EC2 ENDURECIDA (PRIVADA POR PADRÃO) ====================

resource "aws_instance" "app" {
  ami                         = data.aws_ssm_parameter.al2023_ami.value
  instance_type               = var.instance_type
  subnet_id                   = var.use_private_nat ? aws_subnet.private.id : aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.ec2_private.id]
  iam_instance_profile        = aws_iam_instance_profile.ec2_profile.name
  associate_public_ip_address = !var.use_private_nat

  # Garante rota de saída (NAT/IGW), S3 Endpoint, IAM e segredos prontos antes do boot da EC2!
  depends_on = [
    aws_route_table_association.public,
    aws_route_table_association.private,
    aws_nat_gateway.main,
    aws_vpc_endpoint.s3,
    aws_iam_role_policy.s3_backups,
    aws_iam_role_policy.ssm_secrets,
    aws_ssm_parameter.tailscale_auth_key,
    aws_ssm_parameter.app_auth_user,
    aws_ssm_parameter.app_auth_password_hash,
    aws_ssm_parameter.app_secret_key,
  ]

  # IMDSv2 obrigatório (proteção contra SSRF / roubo de credenciais da IAM Role)
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  # Disco EBS gp3 mínimo (8 GB) criptografado em repouso
  root_block_device {
    volume_type           = "gp3"
    volume_size           = 8
    encrypted             = true
    delete_on_termination = true
  }

  user_data_replace_on_change = false
  user_data = templatefile("${path.module}/templates/user_data.sh.tftpl", {
    aws_region         = var.aws_region
    ssm_prefix         = local.ssm_prefix
    tailscale_hostname = var.tailscale_hostname
    s3_backup_bucket   = aws_s3_bucket.backups.bucket
    backup_script_b64  = filebase64("${path.module}/../scripts/backup_s3.py")
  })

  tags = {
    Name = "${var.project_name}-ec2"
    Tier = var.use_private_nat ? "Private" : "ZeroInbound"
  }
}

# ==================== ALERTA DE CUSTO (AWS BUDGETS — GRÁTIS) ====================

resource "aws_budgets_budget" "monthly_guard" {
  count        = var.alert_email != "" ? 1 : 0
  name         = "${var.project_name}-monthly-budget"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}
