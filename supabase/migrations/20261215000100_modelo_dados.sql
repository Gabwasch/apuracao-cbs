-- Apuração CBS dos advogados associados — v1
-- Modelo de dados, RLS, auditoria imutável e funções (RPC).
--
-- Princípios:
--   * public = só o que o portal acessa, sempre com RLS.
--   * privado = tabelas internas (alíquotas, regras, auditoria, sinal de vida); não exposto pela API.
--   * O usuário (authenticated) nunca grava status/resultados: isso é do worker (service_role) via RPC.
--   * Toda RPC que altera dados confere o dono (auth.uid()) e grava na auditoria.

create extension if not exists btree_gist;

create schema if not exists privado;
revoke all on schema privado from public;
revoke all on schema privado from anon, authenticated;

-- ---------------------------------------------------------------------------
-- Tabelas internas (privado)
-- ---------------------------------------------------------------------------

create table privado.aliquotas (
  id              bigint generated always as identity primary key,
  tributo         text not null check (tributo in ('CBS')),
  vigencia_inicio date not null,
  vigencia_fim    date,                          -- null = vigente sem fim definido
  aliquota        numeric(9,6) not null check (aliquota > 0 and aliquota < 1),
  fonte_legal     text not null,
  cadastrada_por  uuid,
  cadastrada_em   timestamptz not null default now(),
  check (vigencia_fim is null or vigencia_fim >= vigencia_inicio),
  exclude using gist (
    tributo with =,
    daterange(vigencia_inicio, vigencia_fim, '[]') with &&
  )
);

create table privado.regras (
  id              bigint generated always as identity primary key,
  chave           text not null,                 -- ex.: redutor_advocacia
  valor           numeric(9,6) not null,         -- ex.: 0.30
  vigencia_inicio date not null,
  vigencia_fim    date,
  fonte_legal     text not null,
  cadastrada_por  uuid,
  cadastrada_em   timestamptz not null default now(),
  check (vigencia_fim is null or vigencia_fim >= vigencia_inicio),
  exclude using gist (
    chave with =,
    daterange(vigencia_inicio, vigencia_fim, '[]') with &&
  )
);

create table privado.classificacoes_validas (
  id              bigint generated always as identity primary key,
  codigo          text not null,
  descricao       text,
  vigencia_inicio date not null,
  vigencia_fim    date,
  check (vigencia_fim is null or vigencia_fim >= vigencia_inicio),
  exclude using gist (
    codigo with =,
    daterange(vigencia_inicio, vigencia_fim, '[]') with &&
  )
);

create table privado.papeis (
  user_id uuid not null references auth.users(id) on delete cascade,
  papel   text not null check (papel in ('admin_regras')),
  primary key (user_id, papel)
);

create table privado.auditoria (
  id       bigint generated always as identity primary key,
  quando   timestamptz not null default now(),
  user_id  uuid,                                  -- sem FK: a auditoria sobrevive à eliminação do usuário
  acao     text not null check (acao in (
             'login','aceite_termo','upload','download','correcao_manual','exportacao',
             'encerramento','eliminacao','alteracao_regra','processamento','fechamento',
             'informar_receita','marcar_paga','alteracao_perfil')),
  alvo_id  text,
  ip       inet,
  detalhes jsonb not null default '{}'::jsonb      -- NUNCA dado pessoal (CPF, nome, valores de nota)
);

create table privado.sinal_vida (
  worker       text primary key,
  ultimo_sinal timestamptz not null default now()
);

-- Auditoria é só-inserção: nenhum papel faz UPDATE/DELETE/TRUNCATE.
create function privado.bloquear_alteracao_auditoria() returns trigger
language plpgsql as $$
begin
  raise exception 'auditoria é imutável (% bloqueado)', tg_op;
end $$;

create trigger auditoria_imutavel
  before update or delete on privado.auditoria
  for each row execute function privado.bloquear_alteracao_auditoria();
create trigger auditoria_sem_truncate
  before truncate on privado.auditoria
  for each statement execute function privado.bloquear_alteracao_auditoria();

revoke all on all tables in schema privado from public, anon, authenticated;
revoke update, delete, truncate on privado.auditoria from service_role;

create function privado.auditar(p_acao text, p_alvo text, p_detalhes jsonb default '{}'::jsonb)
returns void
language sql security definer set search_path = '' as $$
  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (auth.uid(), p_acao, p_alvo, coalesce(p_detalhes, '{}'::jsonb));
$$;
revoke all on function privado.auditar(text, text, jsonb) from public, anon, authenticated;

create function privado.tem_papel(p_papel text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from privado.papeis where user_id = auth.uid() and papel = p_papel);
$$;
revoke all on function privado.tem_papel(text) from public, anon;

-- ---------------------------------------------------------------------------
-- Tabelas do portal (public)
-- ---------------------------------------------------------------------------

create table public.perfis (
  user_id          uuid primary key references auth.users(id) on delete cascade,
  nome             text,
  cpf              char(11) unique check (cpf ~ '^[0-9]{11}$'),
  oab_numero       text check (oab_numero ~ '^[0-9]{1,7}$'),
  oab_uf           char(2) check (oab_uf ~ '^[A-Z]{2}$'),
  redutor_art127   boolean not null default false,  -- só admin_regras altera
  nanoempreendedor boolean not null default false,  -- só admin_regras altera
  termo_versao     text,
  termo_aceito_em  timestamptz,
  ativo            boolean not null default false,  -- só vira true pelo aceite do termo
  encerrado_em     timestamptz,
  criado_em        timestamptz not null default now()
);

create type public.documento_status as enum
  ('pendente','processando','processado','revisao','rejeitado','recalcular');

create table public.documentos (
  id              uuid primary key default gen_random_uuid(),
  user_id         uuid not null references public.perfis(user_id) on delete cascade,
  caminho_storage text not null,
  sha256          char(64) not null check (sha256 ~ '^[0-9a-f]{64}$'),
  tamanho_bytes   integer not null check (tamanho_bytes > 0 and tamanho_bytes <= 5242880),
  status          public.documento_status not null default 'pendente',
  motivo          text,
  tentativas      smallint not null default 0,
  enviado_em      timestamptz not null default now(),
  processado_em   timestamptz,
  eliminar_em     date,
  unique (user_id, sha256)
);
create index documentos_fila on public.documentos (enviado_em) where status in ('pendente','recalcular');

create type public.conferencia_status as enum ('ok','divergente','revisao');

create table public.notas (
  id                     uuid primary key default gen_random_uuid(),
  documento_id           uuid not null unique references public.documentos(id) on delete cascade,
  user_id                uuid not null references public.perfis(user_id) on delete cascade,
  chave_acesso           char(50) check (chave_acesso ~ '^[0-9]{50}$'),
  numero                 text,
  data_emissao           date,
  competencia            date check (competencia is null or extract(day from competencia) = 1),
  municipio_ibge         char(7),
  valor_servico          numeric(14,2),
  base_calculo_cbs       numeric(14,2),
  aliquota_cbs_destacada numeric(9,6),
  valor_cbs_destacado    numeric(14,2),
  class_tributaria       text,
  valor_cbs_esperado     numeric(14,2),
  status_conferencia     public.conferencia_status not null,
  divergencias           jsonb not null default '[]'::jsonb,
  corrigida_manualmente  boolean not null default false,
  criada_em              timestamptz not null default now(),
  unique (user_id, chave_acesso)
);
create index notas_user_comp on public.notas (user_id, competencia);

create type public.apuracao_status as enum ('aberta','fechada','conferida','paga','reaberta');

create table public.apuracoes (
  id                      uuid primary key default gen_random_uuid(),
  user_id                 uuid not null references public.perfis(user_id) on delete cascade,
  competencia             date not null check (extract(day from competencia) = 1),
  versao                  integer not null default 1 check (versao >= 1),
  status                  public.apuracao_status not null default 'aberta',
  qtd_notas               integer not null default 0,
  total_cbs_destacado     numeric(14,2) not null default 0,
  total_cbs_esperado      numeric(14,2) not null default 0,
  valor_receita_informado numeric(14,2),
  diferenca               numeric(14,2),
  memoria_calculo         jsonb,
  memoria_hash            char(64),
  fechada_em              timestamptz,
  conferida_em            timestamptz,
  paga_em                 date,
  criada_em               timestamptz not null default now(),
  unique (user_id, competencia, versao)
);

-- ---------------------------------------------------------------------------
-- Gatilhos
-- ---------------------------------------------------------------------------

-- Novo login cria o perfil inativo (o acesso só libera com o aceite do termo).
create function public.criar_perfil_novo_usuario() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.perfis (user_id, nome) values (new.id, new.raw_user_meta_data->>'full_name')
  on conflict (user_id) do nothing;
  return new;
end $$;
revoke all on function public.criar_perfil_novo_usuario() from public, anon, authenticated;

create trigger ao_criar_usuario
  after insert on auth.users
  for each row execute function public.criar_perfil_novo_usuario();

-- Upload: o cliente só informa id, sha256 e tamanho. Dono, caminho e status são forçados aqui.
create function public.documentos_antes_inserir() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if auth.role() = 'service_role' then
    return new;
  end if;
  if not exists (select 1 from public.perfis p
                 where p.user_id = auth.uid() and p.ativo and p.encerrado_em is null) then
    raise exception 'perfil inativo: aceite o termo de adesão antes de enviar notas';
  end if;
  new.user_id         := auth.uid();
  new.caminho_storage := auth.uid()::text || '/' || new.id::text || '.pdf';
  new.status          := 'pendente';
  new.motivo          := null;
  new.tentativas      := 0;
  new.enviado_em      := now();
  new.processado_em   := null;
  new.eliminar_em     := null;
  return new;
end $$;

create trigger documentos_forcar_campos
  before insert on public.documentos
  for each row execute function public.documentos_antes_inserir();

create function public.documentos_apos_inserir() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  perform privado.auditar('upload', new.id::text, jsonb_build_object('tamanho_bytes', new.tamanho_bytes));
  return new;
end $$;

create trigger documentos_auditar_upload
  after insert on public.documentos
  for each row execute function public.documentos_apos_inserir();

-- ---------------------------------------------------------------------------
-- RLS
-- ---------------------------------------------------------------------------

alter table public.perfis     enable row level security;
alter table public.documentos enable row level security;
alter table public.notas      enable row level security;
alter table public.apuracoes  enable row level security;
alter table public.perfis     force row level security;
alter table public.documentos force row level security;
alter table public.notas      force row level security;
alter table public.apuracoes  force row level security;

revoke all on public.perfis, public.documentos, public.notas, public.apuracoes from anon, authenticated;

-- perfis: lê a própria linha; edita só os dados cadastrais (grant por coluna).
grant select on public.perfis to authenticated;
grant update (nome, cpf, oab_numero, oab_uf) on public.perfis to authenticated;
create policy perfis_le_proprio on public.perfis for select to authenticated
  using (user_id = (select auth.uid()));
create policy perfis_edita_proprio on public.perfis for update to authenticated
  using (user_id = (select auth.uid()) and encerrado_em is null)
  with check (user_id = (select auth.uid()));

-- documentos: insere (campos forçados pelo gatilho) e lê os próprios.
grant select on public.documentos to authenticated;
grant insert (id, sha256, tamanho_bytes, caminho_storage) on public.documentos to authenticated;
create policy documentos_le_proprio on public.documentos for select to authenticated
  using (user_id = (select auth.uid()));
create policy documentos_insere_proprio on public.documentos for insert to authenticated
  with check (user_id = (select auth.uid()) and status = 'pendente');

-- notas e apuracoes: só leitura do próprio; escrita só por RPC.
grant select on public.notas, public.apuracoes to authenticated;
create policy notas_le_proprio on public.notas for select to authenticated
  using (user_id = (select auth.uid()));
create policy apuracoes_le_proprio on public.apuracoes for select to authenticated
  using (user_id = (select auth.uid()));

-- service_role ignora RLS no Supabase (bypassrls); mesmo assim, as políticas acima não o incluem.

-- ---------------------------------------------------------------------------
-- RPC do advogado
-- ---------------------------------------------------------------------------

create function public.aceitar_termo(p_versao text) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if auth.uid() is null then raise exception 'não autenticado'; end if;
  if coalesce(trim(p_versao), '') = '' then raise exception 'versão do termo obrigatória'; end if;
  update public.perfis
     set termo_versao = p_versao, termo_aceito_em = now(), ativo = true
   where user_id = auth.uid() and encerrado_em is null;
  if not found then raise exception 'perfil não encontrado ou encerrado'; end if;
  perform privado.auditar('aceite_termo', auth.uid()::text, jsonb_build_object('versao', p_versao));
end $$;

-- Correção manual: só para nota em revisão; o worker recalcula a conferência.
create function public.corrigir_nota(p_nota_id uuid, p_campos jsonb) returns void
language plpgsql security definer set search_path = '' as $$
declare
  v_nota public.notas;
  permitidos constant text[] := array['chave_acesso','numero','data_emissao','competencia',
    'municipio_ibge','valor_servico','base_calculo_cbs','aliquota_cbs_destacada',
    'valor_cbs_destacado','class_tributaria'];
  k text;
begin
  select * into v_nota from public.notas where id = p_nota_id and user_id = auth.uid() for update;
  if not found then raise exception 'nota não encontrada'; end if;
  if v_nota.status_conferencia <> 'revisao' then
    raise exception 'só é possível corrigir notas em revisão';
  end if;
  for k in select jsonb_object_keys(p_campos) loop
    if not k = any(permitidos) then raise exception 'campo não permitido: %', k; end if;
  end loop;

  update public.notas set
    chave_acesso           = coalesce(p_campos->>'chave_acesso', chave_acesso),
    numero                 = coalesce(p_campos->>'numero', numero),
    data_emissao           = coalesce((p_campos->>'data_emissao')::date, data_emissao),
    competencia            = coalesce(date_trunc('month', (p_campos->>'competencia')::date)::date, competencia),
    municipio_ibge         = coalesce(p_campos->>'municipio_ibge', municipio_ibge),
    valor_servico          = coalesce((p_campos->>'valor_servico')::numeric, valor_servico),
    base_calculo_cbs       = coalesce((p_campos->>'base_calculo_cbs')::numeric, base_calculo_cbs),
    aliquota_cbs_destacada = coalesce((p_campos->>'aliquota_cbs_destacada')::numeric, aliquota_cbs_destacada),
    valor_cbs_destacado    = coalesce((p_campos->>'valor_cbs_destacado')::numeric, valor_cbs_destacado),
    class_tributaria       = coalesce(p_campos->>'class_tributaria', class_tributaria),
    corrigida_manualmente  = true
  where id = p_nota_id;

  update public.documentos set status = 'recalcular', motivo = null where id = v_nota.documento_id;
  perform privado.auditar('correcao_manual', p_nota_id::text,
    jsonb_build_object('campos', (select jsonb_agg(x) from jsonb_object_keys(p_campos) x)));
end $$;

create function public.informar_valor_receita(p_apuracao_id uuid, p_valor numeric) returns void
language plpgsql security definer set search_path = '' as $$
declare v public.apuracoes;
begin
  if p_valor is null or p_valor < 0 then raise exception 'valor inválido'; end if;
  select * into v from public.apuracoes where id = p_apuracao_id and user_id = auth.uid() for update;
  if not found then raise exception 'apuração não encontrada'; end if;
  if v.status not in ('fechada','conferida','reaberta') then
    raise exception 'a apuração precisa estar fechada para ser conferida';
  end if;
  update public.apuracoes
     set valor_receita_informado = round(p_valor, 2),
         diferenca = round(p_valor, 2) - total_cbs_destacado,
         status = 'conferida', conferida_em = now()
   where id = p_apuracao_id;
  perform privado.auditar('informar_receita', p_apuracao_id::text);
end $$;

create function public.marcar_paga(p_apuracao_id uuid, p_data date) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if p_data is null or p_data > current_date then raise exception 'data de pagamento inválida'; end if;
  update public.apuracoes set status = 'paga', paga_em = p_data
   where id = p_apuracao_id and user_id = auth.uid() and status = 'conferida';
  if not found then raise exception 'apuração não encontrada ou ainda não conferida'; end if;
  perform privado.auditar('marcar_paga', p_apuracao_id::text);
end $$;

-- Marcações tributárias do perfil: só admin_regras (que NÃO lê notas nem pdfs).
create function public.admin_marcar_perfil(p_user_id uuid, p_redutor boolean, p_nano boolean) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if not privado.tem_papel('admin_regras') then raise exception 'sem permissão'; end if;
  update public.perfis set redutor_art127 = coalesce(p_redutor, redutor_art127),
                           nanoempreendedor = coalesce(p_nano, nanoempreendedor)
   where user_id = p_user_id;
  if not found then raise exception 'perfil não encontrado'; end if;
  perform privado.auditar('alteracao_perfil', p_user_id::text,
    jsonb_build_object('redutor_art127', p_redutor, 'nanoempreendedor', p_nano));
end $$;

create function public.admin_cadastrar_aliquota(p_inicio date, p_fim date, p_aliquota numeric, p_fonte text)
returns bigint
language plpgsql security definer set search_path = '' as $$
declare v_id bigint;
begin
  if not privado.tem_papel('admin_regras') then raise exception 'sem permissão'; end if;
  insert into privado.aliquotas (tributo, vigencia_inicio, vigencia_fim, aliquota, fonte_legal, cadastrada_por)
  values ('CBS', p_inicio, p_fim, p_aliquota, p_fonte, auth.uid()) returning id into v_id;
  perform privado.auditar('alteracao_regra', 'aliquota:' || v_id,
    jsonb_build_object('inicio', p_inicio, 'fim', p_fim, 'aliquota', p_aliquota));
  return v_id;
end $$;

-- ---------------------------------------------------------------------------
-- RPC do worker (só service_role)
-- ---------------------------------------------------------------------------

create function public.worker_pegar_documento(p_worker text) returns setof public.documentos
language plpgsql security definer set search_path = '' as $$
begin
  insert into privado.sinal_vida (worker, ultimo_sinal) values (p_worker, now())
  on conflict (worker) do update set ultimo_sinal = excluded.ultimo_sinal;

  return query
  update public.documentos d
     set status = 'processando', tentativas = d.tentativas + 1
   where d.id = (select id from public.documentos
                  where status in ('pendente','recalcular')
                  order by enviado_em
                  for update skip locked
                  limit 1)
  returning d.*;
end $$;

-- Grava o resultado de um documento numa transação só.
-- p_nota: campos da tabela notas (sem id/user_id/documento_id), ou null quando rejeitado/revisão sem dados.
create function public.worker_gravar_resultado(
  p_documento_id uuid, p_status public.documento_status, p_motivo text,
  p_nota jsonb, p_eliminar_em date)
returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_doc public.documentos;
  v_nota_id uuid;
begin
  select * into v_doc from public.documentos where id = p_documento_id for update;
  if not found then raise exception 'documento não encontrado'; end if;
  if v_doc.status <> 'processando' then raise exception 'documento não está em processamento'; end if;
  if p_status not in ('processado','revisao','rejeitado','pendente') then
    raise exception 'status final inválido: %', p_status;
  end if;

  if p_nota is not null then
    insert into public.notas as n (documento_id, user_id, chave_acesso, numero, data_emissao, competencia,
      municipio_ibge, valor_servico, base_calculo_cbs, aliquota_cbs_destacada, valor_cbs_destacado,
      class_tributaria, valor_cbs_esperado, status_conferencia, divergencias)
    values (p_documento_id, v_doc.user_id, p_nota->>'chave_acesso', p_nota->>'numero',
      (p_nota->>'data_emissao')::date, (p_nota->>'competencia')::date, p_nota->>'municipio_ibge',
      (p_nota->>'valor_servico')::numeric, (p_nota->>'base_calculo_cbs')::numeric,
      (p_nota->>'aliquota_cbs_destacada')::numeric, (p_nota->>'valor_cbs_destacado')::numeric,
      p_nota->>'class_tributaria', (p_nota->>'valor_cbs_esperado')::numeric,
      (p_nota->>'status_conferencia')::public.conferencia_status,
      coalesce(p_nota->'divergencias', '[]'::jsonb))
    on conflict (documento_id) do update set
      chave_acesso = excluded.chave_acesso, numero = excluded.numero,
      data_emissao = excluded.data_emissao, competencia = excluded.competencia,
      municipio_ibge = excluded.municipio_ibge, valor_servico = excluded.valor_servico,
      base_calculo_cbs = excluded.base_calculo_cbs,
      aliquota_cbs_destacada = excluded.aliquota_cbs_destacada,
      valor_cbs_destacado = excluded.valor_cbs_destacado,
      class_tributaria = excluded.class_tributaria,
      valor_cbs_esperado = excluded.valor_cbs_esperado,
      status_conferencia = excluded.status_conferencia,
      divergencias = excluded.divergencias
    returning id into v_nota_id;
  end if;

  update public.documentos
     set status = p_status, motivo = p_motivo,
         processado_em = case when p_status = 'pendente' then null else now() end,
         eliminar_em = coalesce(p_eliminar_em, eliminar_em)
   where id = p_documento_id;

  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (v_doc.user_id, 'processamento', p_documento_id::text, jsonb_build_object('status', p_status));
  return v_nota_id;
end $$;

-- Grava a apuração do mês. Se a versão atual já foi fechada/conferida/paga, cria nova versão 'reaberta'
-- (a anterior é preservada). Retorna o id gravado e se houve reabertura.
create function public.worker_gravar_apuracao(
  p_user_id uuid, p_competencia date, p_qtd integer, p_total_destacado numeric,
  p_total_esperado numeric, p_memoria jsonb, p_hash text, p_fechar boolean)
returns table (apuracao_id uuid, reaberta boolean)
language plpgsql security definer set search_path = '' as $$
declare
  v public.apuracoes;
  v_comp date := date_trunc('month', p_competencia)::date;
begin
  select * into v from public.apuracoes
   where user_id = p_user_id and competencia = v_comp
   order by versao desc limit 1 for update;

  if not found then
    insert into public.apuracoes (user_id, competencia, versao, status, qtd_notas, total_cbs_destacado,
      total_cbs_esperado, memoria_calculo, memoria_hash, fechada_em)
    values (p_user_id, v_comp, 1, case when p_fechar then 'fechada' else 'aberta' end::public.apuracao_status,
      p_qtd, p_total_destacado, p_total_esperado, p_memoria, p_hash,
      case when p_fechar then now() end)
    returning id into apuracao_id;
    reaberta := false;
  elsif v.status in ('aberta','reaberta') and v.fechada_em is null then
    update public.apuracoes set qtd_notas = p_qtd, total_cbs_destacado = p_total_destacado,
      total_cbs_esperado = p_total_esperado, memoria_calculo = p_memoria, memoria_hash = p_hash,
      status = case when p_fechar then 'fechada'::public.apuracao_status else status end,
      fechada_em = case when p_fechar then now() else null end
    where id = v.id returning id into apuracao_id;
    reaberta := false;
  else
    insert into public.apuracoes (user_id, competencia, versao, status, qtd_notas, total_cbs_destacado,
      total_cbs_esperado, memoria_calculo, memoria_hash, fechada_em)
    values (p_user_id, v_comp, v.versao + 1,
      case when p_fechar then 'fechada' else 'reaberta' end::public.apuracao_status,
      p_qtd, p_total_destacado, p_total_esperado, p_memoria, p_hash,
      case when p_fechar then now() end)
    returning id into apuracao_id;
    reaberta := true;
  end if;

  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (p_user_id, 'fechamento', apuracao_id::text,
          jsonb_build_object('competencia', v_comp, 'reaberta', reaberta, 'fechar', p_fechar));
  return next;
end $$;

-- Parâmetros vigentes para a competência (alíquota, redutor, classificações).
create function public.worker_parametros(p_competencia date)
returns jsonb
language sql stable security definer set search_path = '' as $$
  select jsonb_build_object(
    'aliquota', (select aliquota from privado.aliquotas
                  where tributo = 'CBS' and p_competencia between vigencia_inicio and coalesce(vigencia_fim, 'infinity')),
    'aliquota_fonte', (select fonte_legal from privado.aliquotas
                  where tributo = 'CBS' and p_competencia between vigencia_inicio and coalesce(vigencia_fim, 'infinity')),
    'redutor_advocacia', (select valor from privado.regras
                  where chave = 'redutor_advocacia' and p_competencia between vigencia_inicio and coalesce(vigencia_fim, 'infinity')),
    'classificacoes', coalesce((select jsonb_agg(codigo order by codigo) from privado.classificacoes_validas
                  where p_competencia between vigencia_inicio and coalesce(vigencia_fim, 'infinity')), '[]'::jsonb)
  );
$$;

-- ---------------------------------------------------------------------------
-- Permissões de execução das funções
-- ---------------------------------------------------------------------------

revoke execute on all functions in schema public from public, anon;

revoke execute on function public.worker_pegar_documento(text) from authenticated;
revoke execute on function public.worker_gravar_resultado(uuid, public.documento_status, text, jsonb, date) from authenticated;
revoke execute on function public.worker_gravar_apuracao(uuid, date, integer, numeric, numeric, jsonb, text, boolean) from authenticated;
revoke execute on function public.worker_parametros(date) from authenticated;
revoke execute on function public.criar_perfil_novo_usuario() from authenticated;
revoke execute on function public.documentos_antes_inserir() from authenticated;
revoke execute on function public.documentos_apos_inserir() from authenticated;

grant execute on function public.worker_pegar_documento(text) to service_role;
grant execute on function public.worker_gravar_resultado(uuid, public.documento_status, text, jsonb, date) to service_role;
grant execute on function public.worker_gravar_apuracao(uuid, date, integer, numeric, numeric, jsonb, text, boolean) to service_role;
grant execute on function public.worker_parametros(date) to service_role;

grant execute on function public.aceitar_termo(text) to authenticated;
grant execute on function public.corrigir_nota(uuid, jsonb) to authenticated;
grant execute on function public.informar_valor_receita(uuid, numeric) to authenticated;
grant execute on function public.marcar_paga(uuid, date) to authenticated;
grant execute on function public.admin_marcar_perfil(uuid, boolean, boolean) to authenticated;
grant execute on function public.admin_cadastrar_aliquota(date, date, numeric, text) to authenticated;

-- Novas funções no public não ficam executáveis por padrão.
alter default privileges in schema public revoke execute on functions from public, anon, authenticated;
