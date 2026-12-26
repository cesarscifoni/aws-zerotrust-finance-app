# Deploy Privado e Endurecido na AWS (EC2 Privada + NAT/FinOps + S3 Endpoint + SSM Secrets + Tailscale)

Esta pasta sobe o **Controle Financeiro** na AWS com arquitetura nível portfólio de Cloud Security:
- **EC2 em Subnet Privada com ZERO IP público** (`use_private_nat = true`, padrão) ou modo FinOps sem NAT (`use_private_nat = false`), sempre com **0 portas de entrada** no Security Group.
- **S3 Gateway VPC Endpoint (`US$ 0,00`)**: backups diários e pacotes de deploy trafegam 100% na rede interna da AWS.
- **AWS SSM Parameter Store (`SecureString` + KMS, `US$ 0,00`)**: zero segredos em texto plano no `user_data` da EC2.
- **Acesso HTTPS privado via Tailscale (WireGuard)** + **login PBKDF2-SHA256** + **alerta AWS Budgets de US$ 5/mês**.

---

## 1. Pré-requisitos (1 vez só — ZERO chaves estáticas!)

1. **AWS CLI v2** *(já instalado no seu PC)* + **AWS IAM Identity Center (SSO + MFA)**:
   - No Console AWS → **IAM Identity Center** → ative na região `us-east-1`.
   - Em **Permission sets → Create permission set → Custom permission set**, cole a política *Least Privilege* de [`iam/deployer_least_privilege_policy.json`](./iam/deployer_least_privilege_policy.json) (Session duration: `1 hour`).
   - Crie seu usuário com **MFA** e associe esse Permission Set à sua conta AWS.
   - No PowerShell, configure o perfil SSO (gera tokens temporários `ASIA...`, **zero chave fixa `AKIA` em disco**):
   ```powershell
   aws configure sso
   # Profile name: financeiro-sso | Default region: us-east-1 | Output: json
   $env:AWS_PROFILE = "financeiro-sso"
   aws sso login --profile financeiro-sso
   aws sts get-caller-identity
   ```
2. **Terraform** e **Tailscale** — instale via WinGet:
   ```powershell
   winget install Hashicorp.Terraform
   winget install Tailscale.Tailscale
   ```
   *(Feche e reabra o PowerShell após instalar para o comando `terraform` aparecer no PATH.)*
3. **Conta gratuita no Tailscale** (plano Personal = US$ 0/mês):
   - Crie sua conta em https://login.tailscale.com e faça login no app do **Tailscale** no seu PC e no seu celular.
   - No painel do Tailscale → aba **DNS**, ative **MagicDNS** e **HTTPS Certificates** (para o link `https://financeiro.<sua-tailnet>.ts.net` ter cadeado HTTPS válido).
   - No painel do Tailscale → **Settings → Keys → Generate auth key** (marque *Reusable* com expiração curta, ex.: 7 dias; copie a chave `tskey-auth-...`).

---

## 2. Configurar variáveis e senha do app

1. Gere o hash seguro da senha que você vai usar na tela de login do navegador:
   ```powershell
   cd web
   .\.venv\Scripts\python.exe -m core.auth
   ```
   Copie o hash `pbkdf2:sha256:600000$...` exibido no terminal.

2. Copie o template de variáveis do Terraform:
   ```powershell
   cd ..\infra\aws\terraform
   Copy-Item terraform.tfvars.example terraform.tfvars
   ```
3. Edite `terraform.tfvars` (este arquivo está no `.gitignore` e nunca sobe para o Git) e preencha:
   - `use_private_nat`:
     - `true` *(padrão)* → **EC2 em Subnet Privada com ZERO IP público** saindo via NAT Gateway (`~US$ 0,045/h` — cerca de `US$ 0,14` para 3h de teste; lembre de dar `terraform destroy` ou trocar para `false` depois para não cobrar `~US$ 32/mês` de NAT 24/7!)
     - `false` → **Modo FinOps (`US$ 0` de NAT)**, mantendo Security Group com 0 portas abertas + S3 Gateway Endpoint + SSM Secrets
   - `instance_type`:
     - `"t3.micro"` → **US$ 0/mês** se sua conta AWS estiver nos primeiros 12 meses do Free Tier
     - `"t4g.nano"` → **~US$ 3,07/mês** On-Demand (ARM64)
   - `tailscale_auth_key`: sua chave `tskey-auth-...` *(guardada criptografada no SSM Parameter Store com KMS)*
   - `app_auth_user` e `app_auth_password_hash`: seu usuário e o hash gerado acima *(também no SSM Parameter Store com KMS)*
   - `alert_email`: seu e-mail para o alerta grátis do AWS Budgets (US$ 5/mês)

---

## 3. Subir a infraestrutura na AWS (1 comando)

```powershell
cd infra\aws\terraform
terraform init
terraform plan
terraform apply
```

Aguarde **~2 minutos** após o `apply` para a EC2 finalizar a instalação do Docker, Tailscale e registro no AWS SSM.

---

## 4. Fazer o deploy do app (sem abrir SSH / porta 22)

```powershell
cd ..\
powershell -ExecutionPolicy Bypass -File .\deploy_to_ec2.ps1
```

Ao final, o script imprime no terminal o **link HTTPS privado** do app:
```text
https://financeiro.<sua-tailnet>.ts.net
```

---

## 5. Trazer os dados da sua planilha atual

1. Abra o link HTTPS no navegador (no PC ou celular conectado ao Tailscale) e faça login.
2. Vá em **Planilha & Dados** e arraste a sua `Planilha Financeira - Nova.xlsx` na área de importação.
   - O app identifica automaticamente a aba **`Lançamentos`**, traz todos os lançamentos com deduplicação e preserva as 19 categorias e parcelas.
3. Sempre que quiser baixar uma cópia atualizada em Excel, clique em **Exportar Excel (.xlsx)** na barra lateral.
4. Todo dia às **03:00 UTC**, a EC2 salva um backup compactado e criptografado do `financeiro.db` no seu bucket S3 privado (com retenção de 30 dias).

---

## 6. Como controlar custos fora de uso (ou destruir o teste)

- **Atenção ao NAT Gateway (`use_private_nat = true`):** dar apenas *Stop* na EC2 para o relógio da instância, mas o **NAT Gateway continua cobrando `US$ 0,045/h`** enquanto existir! Ao terminar os testes do dia:
  - Para manter seus dados gastando quase zero (`~US$ 0,64/mês` só do disco EBS): troque `use_private_nat = false`, rode `terraform apply` (destrói o NAT) e pause a EC2 (`terraform output pause_ec2_command`).
  - **Para zerar 100% do custo (`US$ 0,00`):** destrua o ambiente com um comando:
    ```powershell
    cd infra\aws\terraform
    terraform destroy
    ```
    *(Depois remova o nó `financeiro` na aba Machines do painel do Tailscale.)*
