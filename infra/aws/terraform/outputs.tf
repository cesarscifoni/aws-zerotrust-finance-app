output "network_mode" {
  description = "Modo de rede ativo na infraestrutura."
  value       = var.use_private_nat ? "Enterprise (Subnet Privada + NAT Gateway — EC2 com ZERO IP público)" : "FinOps (Zero-Inbound Security Group — US$ 0 de NAT)"
}

output "instance_id" {
  description = "ID da instância EC2 criada."
  value       = aws_instance.app.id
}

output "ec2_private_ip" {
  description = "IP privado interno da EC2 dentro da VPC."
  value       = aws_instance.app.private_ip
}

output "ec2_has_public_ip" {
  description = "Indica se a EC2 possui IP público associado (false = 100% privada)."
  value       = !var.use_private_nat
}

output "s3_backup_bucket" {
  description = "Nome do bucket S3 privado para backups diários e pacotes de deploy."
  value       = aws_s3_bucket.backups.bucket
}

output "s3_vpc_endpoint_id" {
  description = "ID do S3 Gateway VPC Endpoint (US$ 0 — tráfego S3 100% privado na rede AWS)."
  value       = aws_vpc_endpoint.s3.id
}

output "ssm_secrets_prefix" {
  description = "Prefixo no AWS SSM Parameter Store onde os segredos criptografados (KMS) ficam guardados."
  value       = local.ssm_prefix
}

output "ssm_connect_command" {
  description = "Comando para abrir terminal seguro na EC2 via AWS SSM (sem porta 22 aberta)."
  value       = "aws ssm start-session --target ${aws_instance.app.id} --region ${var.aws_region}"
}

output "tailscale_expected_url" {
  description = "Endereço privado no navegador (substitua <sua-tailnet> pelo sufixo exibido no painel do Tailscale)."
  value       = "https://${var.tailscale_hostname}.<sua-tailnet>.ts.net"
}

output "pause_ec2_command" {
  description = "Comando para PAUSAR a EC2 (nota: se use_private_nat = true, o NAT Gateway continua cobrando US$ 0,045/h até desligá-lo com use_private_nat = false ou terraform destroy)."
  value       = "aws ec2 stop-instances --instance-ids ${aws_instance.app.id} --region ${var.aws_region}"
}

output "resume_ec2_command" {
  description = "Comando para RELIGAR a EC2 quando for usar."
  value       = "aws ec2 start-instances --instance-ids ${aws_instance.app.id} --region ${var.aws_region}"
}
