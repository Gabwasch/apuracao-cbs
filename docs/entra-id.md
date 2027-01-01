# Entra ID (Azure) — o que configurar para o login do portal

Quem faz: o administrador do Azure/M365. Nada disso é necessário para a demo local; é para quando o projeto
Supabase de produção existir. **Nenhum segredo vai para o chat, e-mail ou git**: o client secret é colado
direto no painel do Supabase.

> **Sem Entra ID P1?** Atribuição **por grupo** não funciona: libere **pessoa por pessoa** no app (mesmo efeito:
> quem não está atribuído é barrado pela Microsoft). Sem **Acesso Condicional**, o MFA vale pela configuração
> do tenant (padrões de segurança / MFA por usuário).
>
> Liberar uma pessoa (Azure CLI, admin):
> ```powershell
> $sp = az ad sp list --filter "appId eq '<client-id-do-portal>'" --query "[0].id" -o tsv
> $u  = az ad user show --id pessoa@exemplo.com.br --query id -o tsv
> az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/$sp/appRoleAssignedTo" `
>   --body "{\"principalId\":\"$u\",\"resourceId\":\"$sp\",\"appRoleId\":\"00000000-0000-0000-0000-000000000000\"}"
> ```

## 1. Grupo de acesso

- Criar o grupo de segurança **`Advogados-CBS`** (tipo Segurança, associação atribuída).
- Membros: só os advogados associados que vão usar o portal (começar com 2–3 do piloto).

## 2. Registro do app (login "Entrar com Microsoft")

1. Entra ID → Registros de aplicativo → Novo registro
   - Nome: `Portal Apuração CBS`
   - Tipos de conta: **somente este diretório (single-tenant)**
   - URI de redirecionamento (Web): `https://<ref-do-projeto>.supabase.co/auth/v1/callback`
     (o `<ref-do-projeto>` aparece quando o projeto Supabase de produção for criado)
2. Certificados e segredos → novo segredo do cliente, validade de 12 meses (anotar no calendário a renovação).
   Copiar o valor **direto** para o Supabase (Authentication → Providers → Azure), junto com o
   Application (client) ID e a URL do tenant `https://login.microsoftonline.com/<tenant-id>`.
3. Permissões de API: só `openid`, `email`, `profile` (Microsoft Graph, delegadas) — já vêm por padrão.
4. Configuração de token → adicionar a declaração opcional **`email`** (token de ID).

## 3. Só quem está no grupo entra

- Aplicativos empresariais → `Portal Apuração CBS` → Propriedades → **Atribuição obrigatória? = Sim**.
- Usuários e grupos → adicionar o grupo `Advogados-CBS`.
  Quem não está no grupo recebe erro da Microsoft e nem chega ao portal.

## 4. MFA

- Acesso Condicional → nova política `CBS - MFA obrigatório`:
  usuários = grupo `Advogados-CBS`; recursos = app `Portal Apuração CBS`; conceder = exigir MFA.
  (Se o escritório já tem uma política de MFA para todos, confirmar que ela cobre este app.)

## 5. Caixa de e-mail dos avisos (v1: lembretes de prazo e "nota em revisão")

- Caixa compartilhada `apuracao-cbs@exemplo.com.br` (sem licença, sem login interativo).
- Envio pelo worker via Microsoft Graph com **um segundo registro de app**, separado do login:
  `Portal Apuração CBS - Avisos`, permissão de aplicativo `Mail.Send` + **Application Access Policy**
  limitando o app a essa única caixa. O escopo da política **não aceita a caixa direto** ("não é uma
  entidade de segurança"): precisa de um grupo de segurança com e-mail que tenha a caixa como membro.

  ```powershell
  Connect-ExchangeOnline -UserPrincipalName <admin> -DisableWAM   # -DisableWAM: login pelo navegador
  New-DistributionGroup -Name "CBS Avisos - escopo do app" -Alias cbs-avisos-escopo `
    -PrimarySmtpAddress cbs-avisos-escopo@exemplo.com.br -Type Security -Members apuracao-cbs@exemplo.com.br
  Set-DistributionGroup cbs-avisos-escopo@exemplo.com.br -HiddenFromAddressListsEnabled $true `
    -RequireSenderAuthenticationEnabled $true
  New-ApplicationAccessPolicy -AppId <client-id-avisos> -PolicyScopeGroupId cbs-avisos-escopo@exemplo.com.br `
    -AccessRight RestrictAccess -Description "CBS: só envia pela caixa de avisos"
  Test-ApplicationAccessPolicy -AppId <client-id-avisos> -Identity apuracao-cbs@exemplo.com.br  # Concedido
  ```
  Sem essa política, `Mail.Send` de aplicativo pode enviar como **qualquer** caixa do tenant.
  Não colocar mais ninguém no grupo `cbs-avisos-escopo`: quem estiver nele vira remetente possível do app.

- O segredo desse app fica só no `.env` do worker na VPS.
- O que sai dessa caixa: alerta de worker parado (TI, `AVISOS_DESTINO`); lembrete do envio da nota do mês
  para cada associado (no e-mail de login, entre o 1º e o 2º dia útil); vencido o prazo, cobrança a cada
  associado que não enviou (uma vez por mês; "notas não enviadas no prazo" e pedidos
  de revisão do valor para o Departamento Pessoal (`AVISOS_COBRANCA=dp@exemplo.com.br`). Os associados precisam receber e-mail externo
  dessa caixa: se algum não tiver caixa no tenant, confirme a regra de envio externo.

## 6. Cópia de segurança dos PDFs (SharePoint)

Terceiro registro de app, `Portal Apuração CBS - Arquivos`, com `Sites.Selected` e certificado,
liberado só num site dedicado. Passo a passo completo em [`sharepoint.md`](sharepoint.md).

## 7. Papéis de administrador no portal

Os papéis **não** vêm do Entra: ficam numa tabela interna do banco (`privado.papeis`), fora da API, e só quem
tem acesso ao painel do Supabase atribui. São três:

- `admin_regras`: cadastra alíquota, redutor e classificações; marca redutor/nanoempreendedor por advogado.
  **Não** lê notas nem PDFs.
- `admin_notas`: vê todas as notas e de quem são, e abre o PDF informando o motivo; fica na auditoria.
  **Só atribuir depois do OK do DPO/jurídico e do termo de adesão ajustado.** Isso muda a regra original
  da v1, que dizia que nenhum papel interno lê notas.
- `admin_valores` (Departamento Pessoal): lança, todo mês, o valor da nota de cada associado e vê a tela
  "Envios do mês" (nome, OAB, valor, situação do envio, data do último envio e competência). **Não** lê notas,
  documentos, PDFs/XMLs nem apurações. É o papel de quem só lança valores .

```sql
-- no SQL Editor do Supabase, com o id do usuário (Authentication → Users)
insert into privado.papeis (user_id, papel) values ('<uuid>', 'admin_regras');
```

## Quando estiver pronto, me passe (sem segredos)

- Tenant ID e Application (client) ID do app de login.
- Client ID do app de avisos e o endereço da caixa.
- Client ID do app de arquivos e o id do site do SharePoint (`SHAREPOINT_SITE_ID`).
- Confirmação de que a atribuição obrigatória e o Acesso Condicional estão ativos.
