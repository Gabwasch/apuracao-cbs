# Cópia de segurança dos PDFs no SharePoint

**Por quê:** o backup diário do Supabase cobre o **banco**, mas **não** os arquivos do Storage. Sem uma cópia,
um PDF apagado ou corrompido no Storage não tem volta.

**Como funciona (já implementado no worker, desligado até configurar):**

- O portal continua recebendo os PDFs no Supabase.
- Depois do antivírus e da leitura, o worker copia o PDF para uma biblioteca de um site dedicado do SharePoint.
  - Caminho: `apuracao-cbs/<id-do-usuário>/<id-do-documento>.pdf`.
  - Só ids: nenhum nome de cliente ou de arquivo vai para lá.
  - Arquivos rejeitados ou infectados **não** são copiados.
- Se a cópia falhar (SharePoint fora do ar), o worker tenta de novo a cada 30 segundos.
- Se um PDF sumir do Storage, o botão "ver nota" do portal pede a restauração.
  - O worker busca a cópia, confere o sha256 com o registrado no envio e devolve o arquivo ao Storage.
  - Comando manual: `python -m cbs.servico restaurar <id-do-documento>`.
- **Retenção:** quando o prazo vence, o worker apaga o arquivo do Storage, apaga a cópia no SharePoint e
  depois apaga o registro do banco.
  - A cópia é apagada de forma **definitiva**: sem lixeira e com todas as versões (`permanentDelete`).
  - Se o SharePoint estiver configurado mas falhar, nada é apagado; tenta de novo no dia seguinte.
- **Auditoria:** cada cópia, restauração e eliminação fica registrada (só ids).

Quem faz: o administrador do Azure/M365. **Nenhum segredo, certificado ou chave vai para chat, e-mail ou git.**

## 1. Site dedicado

1. Criar um **site de equipe sem grupo do Microsoft 365**, chamado `Apuração CBS - Arquivos`.
   - Pode ser site de comunicação ou "Team site (no Microsoft 365 group)".
   - Sem grupo, não aparece no Teams nem no Outlook.
2. Membros: **nenhum**. Proprietário: só a conta administrativa da TI.
   - Quem é admin do SharePoint ou do tenant ainda consegue ver os arquivos.
   - Isso tem que constar no RIPD e no termo, para o DPO.
3. Na biblioteca "Documentos" → Configurações de controle de versão: limitar a **5 versões principais**.
4. Conferir se alguma **política de retenção do Purview / M365** cobre "todos os sites".
   - Se cobrir, ela impede a exclusão definitiva pedida pela LGPD.
   - Nesse caso, excluir este site da política ou criar uma regra específica, combinada com o DPO.
5. Conferir a **localização dos dados do tenant**: Centro de administração → Configurações → Perfil da
   organização → Local dos dados. O ideal é Brasil.

## 2. Registro do app (só arquivos)

1. Entra ID → Registros de aplicativo → Novo registro:
   - Nome: `Portal Apuração CBS - Arquivos`.
   - Single-tenant, **sem** URI de redirecionamento.
2. Permissões de API → Microsoft Graph → **Permissões de aplicativo** → `Sites.Selected` → Conceder consentimento.
   - Com `Sites.Selected` o app **não enxerga nenhum site** até receber acesso explícito ao site do passo 1.
3. **Certificado (não usar segredo):**
   1. Gerar o certificado na VPS, para que a chave privada nunca saia de lá:
      ```bash
      mkdir -p deploy/segredos && cd deploy/segredos
      openssl req -x509 -newkey rsa:2048 -nodes -days 730 -subj "/CN=apuracao-cbs-arquivos" \
        -keyout graph_arquivos.pem -out graph_arquivos.crt
      openssl x509 -in graph_arquivos.crt -noout -fingerprint -sha1   # = GRAPH_ARQUIVOS_CERT_THUMBPRINT (sem os ":")
      sudo chown 10001 graph_arquivos.pem && chmod 400 graph_arquivos.pem     # 10001 = usuário do container
      ```
   2. Subir **só o `.crt`** (parte pública) em Certificados e segredos → Certificados.
   3. Anotar no calendário a renovação, 30 dias antes de vencer (validade de 2 anos).

## 3. Dar ao app acesso só ao site do passo 1

Num PowerShell com o módulo Microsoft Graph, logado como admin (Sites.FullControl.All, delegado):

```powershell
Connect-MgGraph -Scopes "Sites.FullControl.All"
$site = Get-MgSite -SiteId "exemplo.sharepoint.com:/sites/ApuracaoCBSArquivos"   # ajuste o endereço
$site.Id        # = SHAREPOINT_SITE_ID
New-MgSitePermission -SiteId $site.Id -BodyParameter @{
  roles = @("write")
  grantedToIdentities = @(@{ application = @{ id = "<client-id do app Arquivos>"; displayName = "Portal Apuração CBS - Arquivos" } })
}
```

`write` basta para enviar, ler e apagar. **A confirmar no 1º teste:** se a exclusão definitiva
(`permanentDelete`) voltar 403, trocar para `fullcontrol` só neste site.

## 4. Ligar no worker

No `deploy/.env` da VPS:

- `GRAPH_ARQUIVOS_TENANT_ID` e `GRAPH_ARQUIVOS_CLIENT_ID`
- `GRAPH_ARQUIVOS_CERT_THUMBPRINT`
- `SHAREPOINT_SITE_ID`

Depois:

```bash
docker compose up -d --build worker agendador
docker compose logs worker | grep "cópia de segurança"      # deve dizer LIGADA
docker compose run --rm worker python -m cbs.servico copiar  # copia o que já existia antes
```

## Teste de aceite

1. Enviar uma nota fictícia. Em até 1 minuto ela aparece no site, dentro de `apuracao-cbs/<id>/`.
2. Apagar o arquivo **do Storage** pelo painel do Supabase.
   - Abrir a nota no portal: primeiro aparece "sendo recuperado".
   - Em até 1 minuto o PDF volta e abre.
3. Marcar `eliminar_em` vencido numa nota de teste e rodar `python -m cbs.servico eliminar`.
   - O arquivo some do Storage, do SharePoint (inclusive da lixeira) e do banco.
