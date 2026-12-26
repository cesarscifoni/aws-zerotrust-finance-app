# Controle Financeiro — Arquitetura Cloud Zero-Trust na AWS

![AWS](https://img.shields.io/badge/AWS-Zero--Trust%20VPC-FF9900?style=flat-square&logo=amazonaws&logoColor=white)
![Terraform](https://img.shields.io/badge/Terraform-IaC-7B42BC?style=flat-square&logo=terraform&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Hardened%20Container-2496ED?style=flat-square&logo=docker&logoColor=white)
![Tailscale](https://img.shields.io/badge/Tailscale-WireGuard%20HTTPS-111827?style=flat-square&logo=tailscale&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12%20%7C%20Flask-3776AB?style=flat-square&logo=python&logoColor=white)
![FinOps](https://img.shields.io/badge/FinOps-AWS%20Budgets%20%245%2Fmo-10B981?style=flat-square)

Aplicação web de controle financeiro pessoal projetada e implantada na **AWS** com arquitetura **Zero-Trust ponta a ponta**: instância EC2 ARM64 em **Subnet Privada com zero IP público**, **zero portas de entrada** no Security Group, acesso HTTPS privado via **Tailscale (WireGuard)**, gestão de segredos via **AWS SSM Parameter Store (KMS)**, backups atômicos pelo backbone privado via **S3 Gateway VPC Endpoint**, **IAM Least Privilege com Explicit Deny** via SSO/MFA e governança **FinOps** com custo real validado de **US$ 0,07** no laboratório.

> **Privacidade:** Todos os dados financeiros exibidos nas capturas abaixo são **100% sintéticos (modo demonstração)** e todos os identificadores sensíveis de conta/rede foram sanitizados.

![Dashboard Controle Financeiro rodando em AWS Privado](docs/evidencias/10-app-dashboard-aws-privado.png)

---

## Sumário

1. [Problema e Decisões Arquiteturais](#1-problema-e-decisões-arquiteturais)
2. [Arquitetura Zero-Trust na AWS](#2-arquitetura-zero-trust-na-aws)
3. [Controles de Segurança (Defense in Depth)](#3-controles-de-segurança-defense-in-depth)
4. [FinOps e Trade-offs de Custo](#4-finops-e-trade-offs-de-custo)
5. [Galeria de Evidências (Validação Real em Nuvem)](#5-galeria-de-evidências-validação-real-em-nuvem)
6. [Funcionalidades da Aplicação Web](#6-funcionalidades-da-aplicação-web)
7. [Estrutura do Repositório](#7-estrutura-do-repositório)
8. [Como Executar Localmente e na AWS](#8-como-executar-localmente-e-na-aws)
9. [Roadmap — Fase 2 (IA Privada com Amazon Bedrock)](#9-roadmap--fase-2-ia-privada-com-amazon-bedrock)

---

## 1. Problema e Decisões Arquiteturais

Dados financeiros pessoais são informações altamente sensíveis. Em implantações tradicionais em nuvem, expor uma aplicação em uma EC2 com IP público (portas `22/SSH`, `80/HTTP` ou `443/HTTPS` abertas para `0.0.0.0/0`) gera superfície de ataque imediata para varreduras automatizadas, força bruta e exploração de vulnerabilidades.

Este projeto demonstra como operar uma aplicação real em nuvem com **postura de segurança corporativa** e **custo mínimo**:

- **Zero exposição pública:** a aplicação não possui Load Balancer público, não possui IP público na EC2 e possui **0 regras de entrada** no Security Group.
- **Zero chaves estáticas (`AKIA`) e zero SSH:** tanto o provisionamento (Terraform) quanto o deploy e diagnóstico ocorrem via **AWS IAM Identity Center (SSO + MFA)** e **AWS Systems Manager (SSM)**, sem abrir porta `22` e sem armazenar chaves permanentes em disco.
- **Zero segredos em código ou `user_data`:** todas as credenciais são armazenadas criptografadas com **KMS** no **AWS SSM Parameter Store** e carregadas em tempo de execução pela *Instance Profile* da EC2.
- **Infraestrutura 100% reprodutível e efêmera (IaC + FinOps):** todo o ambiente sobe e é destruído via Terraform com um único comando, zerando custos fora de uso.

---

## 2. Arquitetura Zero-Trust na AWS

```mermaid
flowchart LR
    subgraph User["Dispositivos Autorizados (PC / Mobile)"]
        Browser["Browser (HTTPS Privado)"]
        Admin["CLI / Terraform (SSO + MFA)"]
    end

    subgraph IAM["Governanca & Identidade"]
        SSO["IAM Identity Center (Tokens ASIA temporarios)"]
        Policy["Policy Least Privilege (Explicit Deny Guardrails)"]
        Budget["AWS Budgets (Alerta US$ 5/mes)"]
    end

    subgraph VPC["AWS VPC 10.42.0.0/24 (us-east-1)"]
        subgraph PubSub["Public Subnet 10.42.0.0/26"]
            IGW["Internet Gateway"]
            NAT["NAT Gateway (Somente Egress)"]
        end

        subgraph PrivSub["Private Subnet 10.42.0.64/26 (ZERO IP Publico)"]
            subgraph EC2["EC2 t4g.nano ARM64 - SG: 0 Inbound - IMDSv2 Required"]
                TS["Tailscale Daemon + Serve (TLS Let's Encrypt)"]
                Docker["Docker Container (non-root, read-only, cap_drop ALL)"]
                EBS[("EBS gp3 Criptografado + SQLite")]
                Cron["Cron Diario 03:00 UTC (backup_s3.py atomico)"]
            end
        end

        VPCE["S3 Gateway VPC Endpoint (US$ 0,00 - Backbone Privado)"]
    end

    subgraph AWSServices["Servicos Gerenciados AWS"]
        S3[("Amazon S3 Privado (Block Public Access, SSE-AES256, 30d)")]
        SSM["AWS SSM (Parameter Store KMS + Run Command / Session Manager)"]
    end

    Browser -- "Tunel WireGuard + HTTPS" --> TS
    TS -- "127.0.0.1:5000 (Loopback)" --> Docker
    Docker <--> EBS
    Cron -- "sqlite3.backup() + gzip" --> VPCE
    VPCE -- "Trafego 100% Privado" --> S3

    EC2 -- "Egress 0.0.0.0/0 (SSM / Tailscale)" --> NAT --> IGW
    Admin --> SSO --> Policy
    Admin -- "Deploy sem SSH (S3 + SSM)" --> SSM
    SSM -. "Pull / Comandos" .-> EC2
    Budget -. "Monitora Custos" .-> VPC
```

---

## 3. Controles de Segurança (Defense in Depth)

| Camada | Controle Implementado | Referência no Repositório | Evidência |
| :--- | :--- | :--- | :--- |
| **Identidade (IAM)** | **AWS IAM Identity Center (SSO + MFA)** com sessões temporárias de 1h (`ASIA...`), zero chaves fixas `AKIA`, política *Least Privilege* com **Explicit `Deny`** contra instâncias caras e regras *inbound*. | [`deployer_least_privilege_policy.json`](infra/aws/iam/deployer_least_privilege_policy.json) | Policy-as-Code |
| **Rede (Perímetro)** | VPC isolada (`10.42.0.0/24`), EC2 em Subnet Privada (`10.42.0.64/26`) com `associate_public_ip_address = false` e Security Group com **0 regras de entrada**. | [`infra/aws/terraform/main.tf`](infra/aws/terraform/main.tf) | [Evidências 01–04](#rede-privada-vpc-e-zero-inbound) |
| **Tráfego Privado** | **S3 Gateway VPC Endpoint** associado às tabelas de rotas (`pl-63a5400a → vpce-...`), mantendo uploads de deploy e backups no backbone interno da AWS sem custo de NAT. | [`infra/aws/terraform/main.tf`](infra/aws/terraform/main.tf) | [Evidência 03](#rede-privada-vpc-e-zero-inbound) |
| **Acesso Remoto** | **Tailscale (WireGuard)** + **Tailscale Serve** com TLS automático para a aplicação e **AWS SSM Session Manager / Run Command** para operação — porta `22` (SSH) nunca aberta. | [`deploy_to_ec2.ps1`](infra/aws/deploy_to_ec2.ps1) | [Evidência 09](#aplicação-ao-vivo-em-https-privado-tailscale) |
| **Segredos** | **AWS SSM Parameter Store (`SecureString` + KMS)** sob `/app-financeiro/*`, lido dinamicamente no boot/deploy; **zero segredos em texto plano** no `user_data`. | [`user_data.sh.tftpl`](infra/aws/terraform/templates/user_data.sh.tftpl) | [Evidência 05](#segredos-armazenamento-e-hardening) |
| **Hardening da EC2** | **IMDSv2 obrigatório** (`http_tokens = "required"`, `hop_limit = 1`) bloqueando SSRF (validado com `HTTP 401 Unauthorized` para IMDSv1) + volume EBS `gp3` criptografado. | [`infra/aws/terraform/main.tf`](infra/aws/terraform/main.tf) | [Evidência 11](#segredos-armazenamento-e-hardening) |
| **Hardening Docker** | Container não-root (`appuser` UID 1000), filesystem `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs` (`noexec,nosuid`), `mem_limit: 256m`, bind restrito a `127.0.0.1:5000`. | [`web/Dockerfile`](web/Dockerfile), [`web/docker-compose.yml`](web/docker-compose.yml) | [Evidência 11](#segredos-armazenamento-e-hardening) |
| **Aplicação Web** | Autenticação `PBKDF2-SHA256` (600.000 iterações), token **CSRF** em mutações, **Rate Limit** no login, cookies `HttpOnly`/`Secure`/`SameSite=Lax` e headers (`CSP`, `X-Frame-Options`, `X-Content-Type-Options`). | [`web/core/auth.py`](web/core/auth.py), [`web/app.py`](web/app.py) | [Evidência 09](#aplicação-ao-vivo-em-https-privado-tailscale) |
| **Backup & Dados** | Backup online **atômico** via `sqlite3.Connection.backup()` + `gzip`, enviado diariamente às 03:00 UTC com `SSE-AES256` para bucket S3 privado com *Block Public Access*, versionamento e *Lifecycle* de 30 dias. | [`infra/aws/scripts/backup_s3.py`](infra/aws/scripts/backup_s3.py) | [Evidências 06, 07 e 11](#segredos-armazenamento-e-hardening) |

### Destaque: Guardrails IAM com `Explicit Deny`

Mesmo que um erro no Terraform ou na operação tente abrir uma porta pública ou subir uma instância cara, a política IAM do deployer bloqueia explicitamente na camada de controle da AWS:

```json
{
  "Sid": "GuardrailDenyExpensiveEc2Types",
  "Effect": "Deny",
  "Action": "ec2:RunInstances",
  "Resource": "arn:aws:ec2:*:*:instance/*",
  "Condition": {
    "StringNotEquals": {
      "ec2:InstanceType": ["t4g.nano", "t3.micro"]
    }
  }
},
{
  "Sid": "GuardrailDenyInboundSecurityGroupRules",
  "Effect": "Deny",
  "Action": "ec2:AuthorizeSecurityGroupIngress",
  "Resource": "*"
}
```

---

## 4. FinOps e Trade-offs de Custo

O módulo Terraform suporta dois perfis de rede selecionáveis pela variável `use_private_nat`, permitindo equilibrar **isolamento máximo** e **custo contínuo**:

| Modo (`use_private_nat`) | Topologia de Rede | Custo Estimado (24/7) | Custo em Laboratório (~2h) | Quando Usar |
| :--- | :--- | :--- | :--- | :--- |
| **`true` (Enterprise — padrão)** | EC2 em **Subnet Privada** (0 IP público) + **NAT Gateway** + S3 VPC Endpoint | `~US$ 36/mês` *(NAT = ~US$ 32/mês)* | **`~US$ 0,07 – US$ 0,10`** | Arquitetura corporativa zero-IP-público, validação de segurança e laboratórios efêmeros com `terraform destroy`. |
| **`false` (FinOps Minimalista)** | EC2 em Subnet com saída direta + **SG 0 Inbound** + Tailscale + S3 VPC Endpoint | **`~US$ 3,70/mês`** *(ou `US$ 0,64/mês` pausada)* | **`< US$ 0,01`** | Uso pessoal contínuo 24/7 mantendo 0 portas abertas, SSM Secrets e backup privado no S3. |

**Governança aplicada na prática:**
- **AWS Budgets (`app-financeiro-monthly-budget`)** provisionado via Terraform com teto mensal de **`US$ 5,00`** e alertas automáticos em 80% (real) e 100% (previsto).
- **S3 Gateway VPC Endpoint (`US$ 0,00`)** elimina a cobrança de processamento de dados no NAT Gateway para backups e pacotes de deploy.
- **Custo real validado do ciclo completo (provisionamento + deploy + testes + evidências):** **`US$ 0,07`** (`1.44%` do orçamento), seguido de **`terraform destroy`** completo para retorno a **`US$ 0,00`**.

---

## 5. Galeria de Evidências (Validação Real em Nuvem)

Todas as capturas abaixo foram registradas durante a execução real da arquitetura na conta AWS (`us-east-1`), antes do `terraform destroy`.

### Rede Privada, VPC e Zero-Inbound

**01. Mapa de Recursos da VPC** — Sub-rede pública (IGW + NAT Gateway), sub-rede privada (EC2), tabelas de rotas isoladas e S3 Gateway VPC Endpoint:
![VPC Resource Map](docs/evidencias/01-vpc-resource-map.png)

**02. EC2 em Subnet Privada sem IP Público** — Instância `t4g.nano` com IPv4 público `-`, IPv6 `-`, apenas IP privado `10.42.0.93` e `3/3` verificações aprovadas:
![EC2 Privada sem IP Público](docs/evidencias/02-ec2-privada-sem-ip.png)

**03. Tabela de Rotas Privada (`app-financeiro-private-rt`)** — Tráfego S3 direcionado ao Gateway Endpoint (`pl-63a5400a → vpce-...`) e egress geral via NAT Gateway (`0.0.0.0/0 → nat-...`):
![Private Route Table](docs/evidencias/03-private-route-table.png)

**04. Security Group Zero-Inbound (`app-financeiro-zero-inbound-sg`)** — `0 Entradas de permissão`, nenhuma porta pública ou SSH exposta:
![Security Group Zero Inbound](docs/evidencias/04-sg-zero-inbound.png)

### Segredos, Armazenamento e Hardening

**05. AWS SSM Parameter Store (`SecureString` + KMS)** — Todos os 4 segredos sob `/app-financeiro/*` no nível Padrão (`US$ 0,00`):
![SSM Parameter Store](docs/evidencias/05-ssm-parameter-store.png)

**06 e 07. Amazon S3 Privado + Block Public Access** — Bucket dedicado para `backups/` e `deploy/` com bloqueio total de acesso público ativado:
![S3 Backup Privado](docs/evidencias/06-s3-backup-privado.png)
![S3 Block Public Access](docs/evidencias/07-s3-block-public-access.png)

**11. Validação em Tempo de Execução via AWS SSM (sem SSH)** — Comprova em uma única execução: rede privada (0 IP público na EC2), **IMDSv2 obrigatório** (`HTTP/1.1 401 Unauthorized`), **Container Hardening** (`ReadOnly=true`, `User=appuser`, `CapDrop=[ALL]`, `NoNewPriv=true`) e **Backup SQLite atômico** enviado ao S3 via VPC Endpoint:
![Hardening e Backup via SSM](docs/evidencias/11-hardening-e-backup-ssm.png)

### FinOps e Governança de Custos

**08. AWS Budgets (`app-financeiro-monthly-budget`)** — Orçamento de `US$ 5,00/mês` íntegro com gasto real de apenas **`US$ 0,07`** (`1.44%`):
![FinOps AWS Budget](docs/evidencias/08-finops-budget.png)

### Aplicação ao Vivo em HTTPS Privado (Tailscale)

**09. Tela de Login HTTPS Privado** — Certificação TLS via Tailscale Serve + sessão criptografada com proteção CSRF e Rate Limit:
![Tela de Login HTTPS Tailscale](docs/evidencias/09-tailscale-https-login.png)

---

## 6. Funcionalidades da Aplicação Web

A aplicação em [`web/`](web/) foi construída em **Python (Flask + Waitress)** com interface responsiva em tema **Graphite Black & Gold**:

- **Persistência Dual (SQLite / Excel):**
  - **Modo Cloud / Local (`SQLite`):** inicia imediatamente com banco local SQLite pronto para uso em container ou localmente (com opção de importar planilhas `.xlsx` ou testar com dados fictícios).
  - **Modo Espelho Excel (`.xlsx`):** integra-se diretamente a uma planilha Excel financeira existente (via variável de ambiente `FINANCE_EXCEL_PATH` ou configuração na interface), gravando apenas nas colunas de entrada (`A..H`) para preservar 100% das fórmulas existentes e gerando backups automáticos antes de cada escrita.
- **Visão Geral & Conciliação de Faturas:**
  - Escopos alternáveis (**Saídas Tudo**, **À Vista/Conta** e **Crédito**) com regra anti-dupla contagem para pagamentos de fatura.
  - Fechamento e vencimento do cartão configuráveis, projeção automática de compras parceladas e calendário de faturas futuras.
- **Produtividade & Controle:**
  - Memória inteligente de estabelecimentos (sugere categoria e meio de pagamento automaticamente).
  - Detecção de despesas fixas/recorrentes, metas de orçamento por categoria, modo privacidade (oculta valores em tela) e importação/exportação `.xlsx` / `.tsv`.
- **Qualidade Automatizada:** suíte com **19 testes unitários e de API** (`unittest`) cobrindo regras de fatura, preservação de fórmulas Excel, CSRF, Rate Limit e modo Cloud.

---

## 7. Estrutura do Repositório

```text
aws-zerotrust-finance-app/
├── README.md                                  # Documentação principal de portfólio
├── docs/
│   ├── arquitetura_aws_guia_academico.html    # Guia acadêmico detalhado dos serviços AWS
│   └── evidencias/                            # 11 evidências sanitizadas (VPC, EC2, SG, SSM, S3, FinOps, App)
├── infra/
│   └── aws/
│       ├── README.md                          # Runbook passo a passo de provisionamento e deploy
│       ├── deploy_to_ec2.ps1                  # Deploy sem SSH (empacota → S3 → AWS SSM Run Command)
│       ├── iam/
│       │   └── deployer_least_privilege_policy.json  # Policy Least Privilege + Explicit Deny guardrails
│       ├── scripts/
│       │   └── backup_s3.py                   # Backup atômico online SQLite → gzip → S3 (SSE-AES256)
│       └── terraform/
│           ├── main.tf                        # VPC, Subnets, NAT, S3 Endpoint, EC2, SG, SSM, S3, Budgets
│           ├── variables.tf                   # Variáveis (modo NAT vs FinOps, instância, segredos)
│           ├── outputs.tf                     # Outputs operacionais (SSM, S3, pause/resume)
│           ├── versions.tf                    # Provider AWS ~> 5.0 e Terraform >= 1.6
│           ├── terraform.tfvars.example       # Template seguro sem segredos reais
│           └── templates/
│               └── user_data.sh.tftpl         # Bootstrap da EC2 (Docker, Tailscale, pull KMS, cron S3)
└── web/
    ├── Dockerfile                             # Imagem hardened (python:3.12-slim, non-root, healthcheck)
    ├── docker-compose.yml                     # Runtime endurecido (read_only, cap_drop ALL, 127.0.0.1)
    ├── app.py / wsgi.py / launcher.py         # Backend Flask, servidor Waitress e launcher desktop
    ├── core/                                  # Auth (PBKDF2/RateLimit), Billing, SQLite, Excel, Importer
    ├── templates/ & static/                   # Interface responsiva Graphite Black & Gold
    └── tests/                                 # 19 testes automatizados (unitários, Excel e API/Security)
```

---

## 8. Como Executar Localmente e na AWS

### A. Rodar localmente (modo demo SQLite — 3 comandos)

```powershell
cd web
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python app.py
```

Acesse `http://127.0.0.1:5000`. O aplicativo sobe imediatamente em modo SQLite local, pronto para cadastrar lançamentos ou importar sua planilha `.xlsx`.
*(Opcional: defina `$env:FINANCE_EXCEL_PATH = "C:\caminho\sua_planilha.xlsx"` antes de iniciar para usar o modo espelho Excel.)*

### B. Executar a suíte de testes automatizados (19 testes)

```powershell
cd web
.\.venv\Scripts\python -m unittest discover -s tests -v
```

### C. Provisionar e fazer deploy Zero-Trust na AWS

O guia completo (IAM Identity Center SSO/MFA, Tailscale, Terraform, deploy sem SSH e teardown FinOps) está em [`infra/aws/README.md`](infra/aws/README.md). Resumo do ciclo operacional:

```powershell
# 1. Autenticar via AWS SSO (zero chave fixa AKIA)
aws sso login --profile financeiro-sso
$env:AWS_PROFILE = "financeiro-sso"

# 2. Provisionar a infraestrutura Zero-Trust
cd infra\aws\terraform
Copy-Item terraform.tfvars.example terraform.tfvars   # preencher variáveis locais
terraform init && terraform apply

# 3. Deploy do container endurecido sem SSH (via S3 + AWS SSM)
cd ..
powershell -ExecutionPolicy Bypass -File .\deploy_to_ec2.ps1

# 4. FinOps: destruir 100% dos recursos ao encerrar os testes (US$ 0,00)
cd terraform
terraform destroy
```

---

## 9. Roadmap — Fase 2 (IA Privada com Amazon Bedrock)

Como evolução natural desta arquitetura de segurança e privacidade financeira:

- **Consumo privado de LLMs via Amazon Bedrock:** classificação inteligente de lançamentos e análises mensais de orçamento consumindo modelos fundacionais na própria conta AWS (garantia contratual de que os dados não são usados para treinamento).
- **Conectividade 100% privada via AWS PrivateLink:** adição de um **VPC Interface Endpoint** (`com.amazonaws.us-east-1.bedrock-runtime`) na sub-rede privada, eliminando tráfego de dados financeiros pela internet pública.
- **IAM Least Privilege dedicado:** permissão restrita exclusivamente a `bedrock:InvokeModel` no ARN específico do modelo aprovado e com orçamento controlado pelo AWS Budgets.
