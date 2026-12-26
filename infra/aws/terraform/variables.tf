variable "aws_region" {
  description = "Região AWS (us-east-1 tem o menor custo em quase todos os serviços)."
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Prefixo curto usado para nomear recursos na AWS."
  type        = string
  default     = "app-financeiro"
}

variable "use_private_nat" {
  description = "true (padrão Enterprise): EC2 em Subnet Privada com ZERO IP público saindo via NAT Gateway (~US$ 0,045/h). false (Modo FinOps): EC2 em Subnet Pública com Security Group zero-inbound (US$ 0 de NAT)."
  type        = bool
  default     = true
}

variable "instance_type" {
  description = "Tipo da EC2. Use 't3.micro' se estiver no Free Tier 12m, ou 't4g.nano' para menor custo On-Demand (~US$ 3/mês)."
  type        = string
  default     = "t4g.nano"
}

variable "tailscale_auth_key" {
  description = "Chave de autenticação gerada no Tailscale Admin Console (Settings -> Keys -> Generate auth key)."
  type        = string
  sensitive   = true
}

variable "tailscale_hostname" {
  description = "Nome do host dentro da sua tailnet (gera o link https://<hostname>.<tailnet>.ts.net)."
  type        = string
  default     = "financeiro"
}

variable "app_auth_user" {
  description = "Usuário da tela de login do app na AWS (defesa em profundidade mesmo dentro da rede Tailscale)."
  type        = string
  default     = "admin"
}

variable "app_auth_password_hash" {
  description = "Hash PBKDF2-SHA256 da senha gerado via 'python -m core.auth' dentro da pasta web/."
  type        = string
  sensitive   = true
}

variable "alert_email" {
  description = "E-mail para receber alerta do AWS Budgets se o gasto mensal se aproximar do limite (deixe vazio para desativar)."
  type        = string
  default     = ""
}

variable "budget_limit_usd" {
  description = "Limite mensal em dólares para o alerta do AWS Budgets."
  type        = number
  default     = 5
}

variable "s3_force_destroy" {
  description = "Permite que 'terraform destroy' remova o bucket S3 mesmo contendo backups (útil em ambiente de teste)."
  type        = bool
  default     = true
}
