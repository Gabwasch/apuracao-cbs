-- Pontos da revisão de segurança/negócio + itens que não dependem de terceiros.
--
--   1. Papel admin_notas: lê TODAS as notas/documentos/apurações e o perfil de cada advogado (só leitura).
--      ATENÇÃO: muda a regra original da v1 ("nenhum papel interno lê notas ou pdfs"). Só atribuir
--      esse papel em produção depois do OK do DPO/jurídico e do termo de adesão ajustado.
--   2. autorizar_download: a Edge Function "baixar-documento" chama com o JWT do usuário; confere dono
--      ou admin_notas (com motivo de uma lista fechada), audita e devolve o caminho no storage.
--   3. Cópia de segurança externa (SharePoint) e restauração, controladas pelo worker (service_role).
--   +  Retenção/eliminação, arquivo removido (antivírus), sinal de vida e telas do admin_regras.

-- ---------------------------------------------------------------------------
-- Papéis e ações de auditoria novas
-- ---------------------------------------------------------------------------

alter table privado.papeis drop constraint papeis_papel_check;
alter table privado.papeis add constraint papeis_papel_check
  check (papel in ('admin_regras', 'admin_notas'));

alter table privado.auditoria drop constraint auditoria_acao_check;
alter table privado.auditoria add constraint auditoria_acao_check check (acao in (
  'login','aceite_termo','upload','download','correcao_manual','exportacao',
  'encerramento','eliminacao','alteracao_regra','processamento','fechamento',
  'informar_receita','marcar_paga','alteracao_perfil',
  'copia_seguranca','restauracao','arquivo_removido','alteracao_papel'));

-- Papel do usuário logado (o portal usa para mostrar ou esconder as telas de admin).
create function public.meus_papeis() returns text[]
language sql stable security definer set search_path = '' as $$
  select coalesce(array_agg(papel order by papel), '{}'::text[])
    from privado.papeis where user_id = auth.uid();
$$;

-- Usado nas políticas de RLS (o authenticated não enxerga o schema privado).
create function public.eh_admin_notas() returns boolean
language sql stable security definer set search_path = '' as $$
  select privado.tem_papel('admin_notas');
$$;

-- ---------------------------------------------------------------------------
-- 1. admin_notas: leitura de tudo (sem escrita)
-- ---------------------------------------------------------------------------

create policy perfis_admin_notas_le on public.perfis for select to authenticated
  using ((select public.eh_admin_notas()));
create policy documentos_admin_notas_le on public.documentos for select to authenticated
  using ((select public.eh_admin_notas()));
create policy notas_admin_notas_le on public.notas for select to authenticated
  using ((select public.eh_admin_notas()));
create policy apuracoes_admin_notas_le on public.apuracoes for select to authenticated
  using ((select public.eh_admin_notas()));

-- ---------------------------------------------------------------------------
-- 2 e 3. Arquivo: download auditado, cópia externa, restauração, remoção
-- ---------------------------------------------------------------------------

alter table public.documentos
  add column copia_externa_em        timestamptz,   -- quando a cópia de segurança (SharePoint) foi feita
  add column copia_externa_ref       text,          -- id do item na cópia externa (sem nome de arquivo)
  add column restaurar_solicitado_em timestamptz,   -- pedido de restauração pendente para o worker
  add column arquivo_removido_em     timestamptz;   -- arquivo apagado (antivírus); o registro fica

create index documentos_sem_copia on public.documentos (enviado_em)
  where copia_externa_em is null and arquivo_removido_em is null;
create index documentos_restaurar on public.documentos (restaurar_solicitado_em)
  where restaurar_solicitado_em is not null;
create index documentos_eliminar on public.documentos (eliminar_em) where eliminar_em is not null;

-- Motivos aceitos para o admin abrir o pdf de outra pessoa: lista fechada (nada de texto livre,
-- que poderia levar dado pessoal para a auditoria) + nº do chamado opcional.
create function public.autorizar_download(p_documento_id uuid, p_motivo text default null,
                                          p_chamado text default null)
returns table (caminho_storage text, tem_copia boolean)
language plpgsql security definer set search_path = '' as $$
declare
  d public.documentos;
  v_papel text;
begin
  if auth.uid() is null then raise exception 'não autenticado'; end if;
  select * into d from public.documentos where id = p_documento_id;
  if not found then raise exception 'documento não encontrado'; end if;

  if d.user_id = auth.uid() then
    v_papel := 'dono';
  elsif privado.tem_papel('admin_notas') then
    if p_motivo is null or p_motivo not in ('conferencia', 'suporte_ao_advogado', 'auditoria') then
      raise exception 'informe o motivo da consulta';
    end if;
    if p_chamado is not null and p_chamado !~ '^[0-9]{1,8}$' then
      raise exception 'número de chamado inválido';
    end if;
    v_papel := 'admin_notas';
  else
    raise exception 'documento não encontrado';   -- não revela que o documento existe
  end if;

  if d.arquivo_removido_em is not null then
    raise exception 'arquivo indisponível: removido pelo antivírus ou pela rotina de retenção';
  end if;

  perform privado.auditar('download', d.id::text,
    jsonb_build_object('papel', v_papel, 'motivo', p_motivo, 'chamado', p_chamado,
                       'dono', case when v_papel = 'dono' then null else d.user_id end));
  return query select d.caminho_storage, d.copia_externa_em is not null;
end $$;

-- Arquivo sumiu do storage mas há cópia: a Edge Function pede a restauração ao worker.
create function public.worker_solicitar_restauracao(p_documento_id uuid) returns boolean
language plpgsql security definer set search_path = '' as $$
begin
  update public.documentos set restaurar_solicitado_em = coalesce(restaurar_solicitado_em, now())
   where id = p_documento_id and copia_externa_ref is not null and arquivo_removido_em is null;
  return found;
end $$;

create function public.worker_pegar_restauracoes(p_limite integer default 10)
returns setof public.documentos
language sql security definer set search_path = '' as $$
  select * from public.documentos
   where restaurar_solicitado_em is not null and copia_externa_ref is not null
   order by restaurar_solicitado_em limit greatest(1, least(p_limite, 100));
$$;

create function public.worker_concluir_restauracao(p_documento_id uuid, p_ok boolean) returns void
language plpgsql security definer set search_path = '' as $$
declare v_user uuid;
begin
  update public.documentos set restaurar_solicitado_em = null
   where id = p_documento_id returning user_id into v_user;
  if not found then raise exception 'documento não encontrado'; end if;
  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (v_user, 'restauracao', p_documento_id::text, jsonb_build_object('ok', p_ok));
end $$;

-- Documentos que passaram pelo antivírus e ainda não têm cópia externa.
create function public.worker_pendentes_copia(p_limite integer default 20)
returns setof public.documentos
language sql security definer set search_path = '' as $$
  select * from public.documentos
   where status in ('processado', 'revisao') and copia_externa_em is null and arquivo_removido_em is null
   order by enviado_em limit greatest(1, least(p_limite, 200));
$$;

create function public.worker_registrar_copia(p_documento_id uuid, p_ref text) returns void
language plpgsql security definer set search_path = '' as $$
declare v_user uuid;
begin
  if coalesce(p_ref, '') = '' then raise exception 'referência da cópia obrigatória'; end if;
  update public.documentos set copia_externa_em = now(), copia_externa_ref = p_ref
   where id = p_documento_id returning user_id into v_user;
  if not found then raise exception 'documento não encontrado'; end if;
  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (v_user, 'copia_seguranca', p_documento_id::text, '{}'::jsonb);
end $$;

-- Antivírus achou ameaça: o worker apaga o arquivo do storage e marca aqui (o registro fica).
create function public.worker_marcar_arquivo_removido(p_documento_id uuid, p_motivo text) returns void
language plpgsql security definer set search_path = '' as $$
declare v_user uuid;
begin
  update public.documentos set arquivo_removido_em = now(), restaurar_solicitado_em = null
   where id = p_documento_id returning user_id into v_user;
  if not found then raise exception 'documento não encontrado'; end if;
  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (v_user, 'arquivo_removido', p_documento_id::text, jsonb_build_object('motivo', p_motivo));
end $$;

-- ---------------------------------------------------------------------------
-- Retenção: documentos com eliminar_em vencido
-- ---------------------------------------------------------------------------

create function public.worker_vencidos(p_hoje date, p_limite integer default 100)
returns setof public.documentos
language sql security definer set search_path = '' as $$
  select * from public.documentos
   where eliminar_em is not null and eliminar_em < p_hoje
   order by eliminar_em limit greatest(1, least(p_limite, 1000));
$$;

-- Apaga o registro (a nota vai junto por cascade). O worker apaga ANTES o arquivo do storage e a cópia.
-- A auditoria guarda só os ids.
create function public.worker_eliminar_documento(p_documento_id uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare v_user uuid;
begin
  delete from public.documentos where id = p_documento_id returning user_id into v_user;
  if not found then return; end if;
  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (v_user, 'eliminacao', p_documento_id::text, '{}'::jsonb);
end $$;

-- ---------------------------------------------------------------------------
-- Monitoramento: sinal de vida dos workers
-- ---------------------------------------------------------------------------

create function public.worker_sinais_vida()
returns table (worker text, ultimo_sinal timestamptz)
language sql stable security definer set search_path = '' as $$
  select worker, ultimo_sinal from privado.sinal_vida order by worker;
$$;

-- ---------------------------------------------------------------------------
-- Telas de admin
-- ---------------------------------------------------------------------------

-- Lista de advogados: admin_regras (para marcar redutor/nano) e admin_notas. Sem CPF.
create function public.admin_listar_perfis()
returns table (user_id uuid, nome text, oab_numero text, oab_uf text, redutor_art127 boolean,
               nanoempreendedor boolean, ativo boolean, termo_aceito_em timestamptz)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not (privado.tem_papel('admin_regras') or privado.tem_papel('admin_notas')) then
    raise exception 'sem permissão';
  end if;
  return query select p.user_id, p.nome, p.oab_numero, p.oab_uf::text, p.redutor_art127,
                      p.nanoempreendedor, p.ativo, p.termo_aceito_em
                 from public.perfis p
                where p.encerrado_em is null
                order by p.nome nulls last;
end $$;

create function public.admin_listar_regras() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
begin
  if not privado.tem_papel('admin_regras') then raise exception 'sem permissão'; end if;
  return jsonb_build_object(
    'aliquotas', coalesce((select jsonb_agg(to_jsonb(a) - 'cadastrada_por' order by a.vigencia_inicio desc)
                             from privado.aliquotas a), '[]'::jsonb),
    'regras', coalesce((select jsonb_agg(to_jsonb(r) - 'cadastrada_por' order by r.chave, r.vigencia_inicio desc)
                          from privado.regras r), '[]'::jsonb),
    'classificacoes', coalesce((select jsonb_agg(to_jsonb(c) order by c.codigo, c.vigencia_inicio desc)
                                  from privado.classificacoes_validas c), '[]'::jsonb));
end $$;

create function public.admin_cadastrar_regra(p_chave text, p_valor numeric, p_inicio date, p_fim date, p_fonte text)
returns bigint
language plpgsql security definer set search_path = '' as $$
declare v_id bigint;
begin
  if not privado.tem_papel('admin_regras') then raise exception 'sem permissão'; end if;
  if p_chave not in ('redutor_advocacia') then raise exception 'regra desconhecida: %', p_chave; end if;
  if p_valor is null or p_valor < 0 or p_valor >= 1 then raise exception 'valor inválido'; end if;
  if coalesce(trim(p_fonte), '') = '' then raise exception 'informe a fonte legal'; end if;
  insert into privado.regras (chave, valor, vigencia_inicio, vigencia_fim, fonte_legal, cadastrada_por)
  values (p_chave, p_valor, p_inicio, p_fim, p_fonte, auth.uid()) returning id into v_id;
  perform privado.auditar('alteracao_regra', 'regra:' || v_id,
    jsonb_build_object('chave', p_chave, 'valor', p_valor, 'inicio', p_inicio, 'fim', p_fim));
  return v_id;
end $$;

create function public.admin_cadastrar_classificacao(p_codigo text, p_descricao text, p_inicio date, p_fim date)
returns bigint
language plpgsql security definer set search_path = '' as $$
declare v_id bigint;
begin
  if not privado.tem_papel('admin_regras') then raise exception 'sem permissão'; end if;
  if p_codigo !~ '^[0-9]{3,10}$' then raise exception 'código de classificação inválido'; end if;
  insert into privado.classificacoes_validas (codigo, descricao, vigencia_inicio, vigencia_fim)
  values (p_codigo, nullif(trim(p_descricao), ''), p_inicio, p_fim) returning id into v_id;
  perform privado.auditar('alteracao_regra', 'classificacao:' || v_id,
    jsonb_build_object('codigo', p_codigo, 'inicio', p_inicio, 'fim', p_fim));
  return v_id;
end $$;

-- Encerra a vigência de um item (para cadastrar o seguinte sem sobreposição). Nada é apagado.
create function public.admin_encerrar_vigencia(p_tipo text, p_id bigint, p_fim date) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if not privado.tem_papel('admin_regras') then raise exception 'sem permissão'; end if;
  if p_fim is null then raise exception 'informe a data de fim'; end if;
  if p_tipo = 'aliquota' then
    update privado.aliquotas set vigencia_fim = p_fim where id = p_id and vigencia_inicio <= p_fim;
  elsif p_tipo = 'regra' then
    update privado.regras set vigencia_fim = p_fim where id = p_id and vigencia_inicio <= p_fim;
  elsif p_tipo = 'classificacao' then
    update privado.classificacoes_validas set vigencia_fim = p_fim where id = p_id and vigencia_inicio <= p_fim;
  else
    raise exception 'tipo inválido';
  end if;
  if not found then raise exception 'item não encontrado ou data de fim antes do início'; end if;
  perform privado.auditar('alteracao_regra', p_tipo || ':' || p_id, jsonb_build_object('fim', p_fim));
end $$;

-- ---------------------------------------------------------------------------
-- Permissões
-- ---------------------------------------------------------------------------

revoke execute on function public.meus_papeis() from public, anon;
revoke execute on function public.eh_admin_notas() from public, anon;
revoke execute on function public.autorizar_download(uuid, text, text) from public, anon;
revoke execute on function public.admin_listar_perfis() from public, anon;
revoke execute on function public.admin_listar_regras() from public, anon;
revoke execute on function public.admin_cadastrar_regra(text, numeric, date, date, text) from public, anon;
revoke execute on function public.admin_cadastrar_classificacao(text, text, date, date) from public, anon;
revoke execute on function public.admin_encerrar_vigencia(text, bigint, date) from public, anon;
revoke execute on function public.worker_solicitar_restauracao(uuid) from public, anon, authenticated;
revoke execute on function public.worker_pegar_restauracoes(integer) from public, anon, authenticated;
revoke execute on function public.worker_concluir_restauracao(uuid, boolean) from public, anon, authenticated;
revoke execute on function public.worker_pendentes_copia(integer) from public, anon, authenticated;
revoke execute on function public.worker_registrar_copia(uuid, text) from public, anon, authenticated;
revoke execute on function public.worker_marcar_arquivo_removido(uuid, text) from public, anon, authenticated;
revoke execute on function public.worker_vencidos(date, integer) from public, anon, authenticated;
revoke execute on function public.worker_eliminar_documento(uuid) from public, anon, authenticated;
revoke execute on function public.worker_sinais_vida() from public, anon, authenticated;

grant execute on function public.meus_papeis() to authenticated;
grant execute on function public.eh_admin_notas() to authenticated;
grant execute on function public.autorizar_download(uuid, text, text) to authenticated;
grant execute on function public.admin_listar_perfis() to authenticated;
grant execute on function public.admin_listar_regras() to authenticated;
grant execute on function public.admin_cadastrar_regra(text, numeric, date, date, text) to authenticated;
grant execute on function public.admin_cadastrar_classificacao(text, text, date, date) to authenticated;
grant execute on function public.admin_encerrar_vigencia(text, bigint, date) to authenticated;
grant execute on function public.worker_solicitar_restauracao(uuid) to service_role;
grant execute on function public.worker_pegar_restauracoes(integer) to service_role;
grant execute on function public.worker_concluir_restauracao(uuid, boolean) to service_role;
grant execute on function public.worker_pendentes_copia(integer) to service_role;
grant execute on function public.worker_registrar_copia(uuid, text) to service_role;
grant execute on function public.worker_marcar_arquivo_removido(uuid, text) to service_role;
grant execute on function public.worker_vencidos(date, integer) to service_role;
grant execute on function public.worker_eliminar_documento(uuid) to service_role;
grant execute on function public.worker_sinais_vida() to service_role;
