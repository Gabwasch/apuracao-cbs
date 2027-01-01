-- Evolução pedida na validação com o negócio:
--
--   1. Outros formatos: além do PDF (DANFSe), o XML da NFS-e. O formato é registrado no documento e
--      define a extensão do arquivo no storage ({user_id}/{documento_id}.pdf|.xml).
--   2. (portal) Admin abre "Todas as notas" com o filtro "Todas" — sem mudança no banco.
--   3. Valor da nota do mês e prazo de envio:
--      * o admin de notas informa, A CADA MÊS, o valor que cada associado deve emitir. O valor NÃO passa
--        para o mês seguinte: sem valor informado, o associado vê o aviso e pede a revisão ao admin;
--      * a nota deve ser enviada entre o 1º e o 2º dia útil do mês (feriados em privado.feriados);
--      * depois do prazo o envio continua aceito, mas aparece como atrasado;
--      * o worker manda lembrete ao associado no período de envio e, vencido o prazo, avisa o admin
--        de quem não enviou. Pedidos de revisão do valor também viram aviso para o admin.

-- ---------------------------------------------------------------------------
-- Auditoria: ações novas
-- ---------------------------------------------------------------------------

alter table privado.auditoria drop constraint auditoria_acao_check;
alter table privado.auditoria add constraint auditoria_acao_check check (acao in (
  'login','aceite_termo','upload','download','correcao_manual','exportacao',
  'encerramento','eliminacao','alteracao_regra','processamento','fechamento',
  'informar_receita','marcar_paga','alteracao_perfil',
  'copia_seguranca','restauracao','arquivo_removido','alteracao_papel',
  'valor_previsto','solicitar_valor','alteracao_feriado','aviso_envio'));

-- ---------------------------------------------------------------------------
-- 1. Formato do arquivo (pdf ou xml)
-- ---------------------------------------------------------------------------

alter table public.documentos
  add column formato text not null default 'pdf' check (formato in ('pdf', 'xml'));

grant insert (formato) on public.documentos to authenticated;

create or replace function public.documentos_antes_inserir() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if auth.role() = 'service_role' then
    return new;
  end if;
  if not exists (select 1 from public.perfis p
                 where p.user_id = auth.uid() and p.ativo and p.encerrado_em is null) then
    raise exception 'perfil inativo: aceite o termo de adesão antes de enviar notas';
  end if;
  new.formato         := coalesce(new.formato, 'pdf');
  new.user_id         := auth.uid();
  new.caminho_storage := auth.uid()::text || '/' || new.id::text || '.' || new.formato;
  new.status          := 'pendente';
  new.motivo          := null;
  new.tentativas      := 0;
  new.enviado_em      := now();
  new.processado_em   := null;
  new.eliminar_em     := null;
  return new;
end $$;

update storage.buckets
   set allowed_mime_types = array['application/pdf', 'application/xml', 'text/xml']
 where id = 'notas';

-- ---------------------------------------------------------------------------
-- 3a. Feriados e prazo de envio (1º ao 2º dia útil do mês)
-- ---------------------------------------------------------------------------

create table privado.feriados (
  dia       date primary key,
  descricao text not null
);
revoke all on privado.feriados from public, anon, authenticated;

-- 2027: nacionais + RS (20/09) + Porto Alegre (02/02 Navegantes, Corpus Christi).
-- Pontos facultativos (Carnaval, Quarta de Cinzas) ficam de fora: o admin cadastra se o escritório fechar.
insert into privado.feriados (dia, descricao) values
  ('2027-01-01', 'Confraternização Universal'),
  ('2027-02-02', 'Nossa Senhora dos Navegantes (Porto Alegre)'),
  ('2027-03-26', 'Sexta-feira Santa'),
  ('2027-04-21', 'Tiradentes'),
  ('2027-05-01', 'Dia do Trabalho'),
  ('2027-05-27', 'Corpus Christi (Porto Alegre)'),
  ('2027-09-07', 'Independência do Brasil'),
  ('2027-09-20', 'Revolução Farroupilha (RS)'),
  ('2027-10-12', 'Nossa Senhora Aparecida'),
  ('2027-11-02', 'Finados'),
  ('2027-11-15', 'Proclamação da República'),
  ('2027-11-20', 'Dia Nacional de Zumbi e da Consciência Negra'),
  ('2027-12-25', 'Natal'),
  ('2028-01-01', 'Confraternização Universal'),
  ('2028-02-02', 'Nossa Senhora dos Navegantes (Porto Alegre)')
on conflict (dia) do nothing;

-- Período de envio do mês: abre no 1º dia útil e fecha no fim do 2º dia útil.
create function privado.prazo_envio(p_mes date)
returns table (abre date, fecha date)
language sql stable security definer set search_path = '' as $$
  with uteis as (
    select d::date as dia
      from generate_series(date_trunc('month', p_mes), date_trunc('month', p_mes) + interval '1 month - 1 day',
                           interval '1 day') d
     where extract(isodow from d) < 6
       and not exists (select 1 from privado.feriados f where f.dia = d::date)
     order by d
     limit 2)
  select min(dia), max(dia) from uteis;
$$;
revoke all on function privado.prazo_envio(date) from public, anon, authenticated;

create function public.prazo_envio(p_mes date)
returns table (abre date, fecha date)
language sql stable security definer set search_path = '' as $$
  select * from privado.prazo_envio(p_mes);
$$;

-- Hoje no fuso do escritório.
create function privado.hoje() returns date
language sql stable set search_path = '' as $$
  select (now() at time zone 'America/Sao_Paulo')::date;
$$;

-- ---------------------------------------------------------------------------
-- 3b. Valor da nota do mês (informado pelo admin, mês a mês) e pedido de revisão
-- ---------------------------------------------------------------------------

create table public.valores_previstos (
  user_id       uuid not null references public.perfis(user_id) on delete cascade,
  mes           date not null check (extract(day from mes) = 1),
  valor         numeric(14,2) not null check (valor >= 0),
  informado_por uuid,
  informado_em  timestamptz not null default now(),
  primary key (user_id, mes)
);

create table public.solicitacoes_valor (
  id              uuid primary key default gen_random_uuid(),
  user_id         uuid not null references public.perfis(user_id) on delete cascade,
  mes             date not null check (extract(day from mes) = 1),
  criada_em       timestamptz not null default now(),
  atendida_em     timestamptz,          -- o admin informou (ou alterou) o valor do mês
  admin_avisado_em timestamptz           -- o worker mandou o aviso por e-mail
);
-- no máximo um pedido em aberto por pessoa e mês
create unique index solicitacoes_valor_aberta on public.solicitacoes_valor (user_id, mes) where atendida_em is null;

alter table public.valores_previstos  enable row level security;
alter table public.solicitacoes_valor enable row level security;
alter table public.valores_previstos  force row level security;
alter table public.solicitacoes_valor force row level security;
revoke all on public.valores_previstos, public.solicitacoes_valor from anon, authenticated;
grant select on public.valores_previstos, public.solicitacoes_valor to authenticated;

create policy valores_le_proprio on public.valores_previstos for select to authenticated
  using (user_id = (select auth.uid()));
create policy valores_admin_notas_le on public.valores_previstos for select to authenticated
  using ((select public.eh_admin_notas()));
create policy solicitacoes_le_proprio on public.solicitacoes_valor for select to authenticated
  using (user_id = (select auth.uid()));
create policy solicitacoes_admin_notas_le on public.solicitacoes_valor for select to authenticated
  using ((select public.eh_admin_notas()));

-- Admin de notas informa os valores de UM mês: p_itens = [{"user_id": "...", "valor": 1234.56}, ...].
-- valor null remove o valor daquele mês. Atende os pedidos de revisão em aberto das pessoas alteradas.
-- A auditoria guarda só o mês e quantas pessoas (sem valores).
create function public.admin_informar_valores(p_mes date, p_itens jsonb) returns integer
language plpgsql security definer set search_path = '' as $$
declare
  v_mes date := date_trunc('month', p_mes)::date;
  it jsonb;
  v_user uuid;
  v_valor numeric;
  n integer := 0;
begin
  if not privado.tem_papel('admin_notas') then raise exception 'sem permissão'; end if;
  if p_mes is null then raise exception 'informe o mês'; end if;
  if jsonb_typeof(p_itens) <> 'array' then raise exception 'itens inválidos'; end if;
  for it in select * from jsonb_array_elements(p_itens) loop
    v_user := (it->>'user_id')::uuid;
    if not exists (select 1 from public.perfis where user_id = v_user and encerrado_em is null) then
      raise exception 'associado não encontrado';
    end if;
    if not (it ? 'valor') then raise exception 'item sem valor'; end if;
    if jsonb_typeof(it->'valor') = 'null' then
      delete from public.valores_previstos where user_id = v_user and mes = v_mes;
    else
      v_valor := round((it->>'valor')::numeric, 2);
      if v_valor < 0 then raise exception 'valor inválido'; end if;
      insert into public.valores_previstos (user_id, mes, valor, informado_por, informado_em)
      values (v_user, v_mes, v_valor, auth.uid(), now())
      on conflict (user_id, mes) do update
        set valor = excluded.valor, informado_por = excluded.informado_por, informado_em = excluded.informado_em;
      update public.solicitacoes_valor set atendida_em = now()
       where user_id = v_user and mes = v_mes and atendida_em is null;
    end if;
    n := n + 1;
  end loop;
  perform privado.auditar('valor_previsto', to_char(v_mes, 'YYYY-MM'), jsonb_build_object('pessoas', n));
  return n;
end $$;

-- Associado pede a revisão (ou o cadastro) do valor do mês. Sem texto livre.
create function public.solicitar_revisao_valor(p_mes date) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_mes date := date_trunc('month', coalesce(p_mes, privado.hoje()))::date;
  v_id uuid;
begin
  if not exists (select 1 from public.perfis p
                 where p.user_id = auth.uid() and p.ativo and p.encerrado_em is null) then
    raise exception 'perfil inativo';
  end if;
  if v_mes < date_trunc('month', privado.hoje() - interval '1 month') or v_mes > date_trunc('month', privado.hoje() + interval '1 month') then
    raise exception 'mês fora do período permitido';
  end if;
  select id into v_id from public.solicitacoes_valor
   where user_id = auth.uid() and mes = v_mes and atendida_em is null;
  if v_id is not null then return v_id; end if;   -- já pedido: não duplica nem reenvia aviso
  insert into public.solicitacoes_valor (user_id, mes) values (auth.uid(), v_mes) returning id into v_id;
  perform privado.auditar('solicitar_valor', v_id::text, jsonb_build_object('mes', to_char(v_mes, 'YYYY-MM')));
  return v_id;
end $$;

-- ---------------------------------------------------------------------------
-- 3c. Situação do envio do mês
-- ---------------------------------------------------------------------------

-- Situação de UMA pessoa no mês. "Enviou" = algum documento não rejeitado enviado dentro do mês
-- (horário de Brasília). Atrasado = o primeiro envio do mês caiu depois do 2º dia útil.
--   aguardando  : o período de envio ainda não abriu e nada foi enviado
--   no_prazo    : período aberto, ainda não enviou
--   enviado     : enviou até o 2º dia útil
--   enviado_atrasado : enviou depois do prazo
--   atrasado    : prazo vencido e nada enviado
create function privado.situacao_envio(p_user uuid, p_mes date)
returns table (mes date, abre date, fecha date, valor numeric, valor_informado_em timestamptz,
               enviados integer, primeiro_envio_em timestamptz, situacao text,
               solicitacao_em timestamptz, ultima_competencia date, ultimo_envio_em timestamptz)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_mes date := date_trunc('month', p_mes)::date;
  v_abre date; v_fecha date;
  v_hoje date := privado.hoje();
  v_qtd integer; v_primeiro timestamptz;
begin
  select pz.abre, pz.fecha into v_abre, v_fecha from privado.prazo_envio(v_mes) pz;
  select count(*), min(d.enviado_em) into v_qtd, v_primeiro
    from public.documentos d
   where d.user_id = p_user and d.status <> 'rejeitado'
     and (d.enviado_em at time zone 'America/Sao_Paulo')::date between v_mes and (v_mes + interval '1 month - 1 day')::date;

  mes := v_mes; abre := v_abre; fecha := v_fecha;
  select vp.valor, vp.informado_em into valor, valor_informado_em
    from public.valores_previstos vp where vp.user_id = p_user and vp.mes = v_mes;
  enviados := v_qtd; primeiro_envio_em := v_primeiro;
  situacao := case
    when v_qtd > 0 and (v_primeiro at time zone 'America/Sao_Paulo')::date <= v_fecha then 'enviado'
    when v_qtd > 0 then 'enviado_atrasado'
    when v_hoje > v_fecha then 'atrasado'
    when v_hoje >= v_abre then 'no_prazo'
    else 'aguardando' end;
  select s.criada_em into solicitacao_em from public.solicitacoes_valor s
   where s.user_id = p_user and s.mes = v_mes and s.atendida_em is null;
  select max(n.competencia) into ultima_competencia from public.notas n
   where n.user_id = p_user and n.status_conferencia in ('ok', 'divergente');
  select max(d.enviado_em) into ultimo_envio_em from public.documentos d
   where d.user_id = p_user and d.status <> 'rejeitado';
  return next;
end $$;
revoke all on function privado.situacao_envio(uuid, date) from public, anon, authenticated;

-- Tela do associado.
create function public.minha_situacao_envio(p_mes date default null)
returns table (mes date, abre date, fecha date, valor numeric, valor_informado_em timestamptz,
               enviados integer, primeiro_envio_em timestamptz, situacao text,
               solicitacao_em timestamptz, ultima_competencia date, ultimo_envio_em timestamptz)
language plpgsql stable security definer set search_path = '' as $$
begin
  if auth.uid() is null then raise exception 'não autenticado'; end if;
  return query select * from privado.situacao_envio(auth.uid(), coalesce(p_mes, privado.hoje()));
end $$;

-- Tela do admin de notas: todos os associados ativos no mês.
create function public.admin_situacao_envios(p_mes date)
returns table (user_id uuid, nome text, oab_numero text, oab_uf text,
               mes date, abre date, fecha date, valor numeric, valor_informado_em timestamptz,
               enviados integer, primeiro_envio_em timestamptz, situacao text,
               solicitacao_em timestamptz, ultima_competencia date, ultimo_envio_em timestamptz)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not privado.tem_papel('admin_notas') then raise exception 'sem permissão'; end if;
  return query
    select p.user_id, p.nome, p.oab_numero, p.oab_uf::text, s.*
      from public.perfis p
     cross join lateral privado.situacao_envio(p.user_id, p_mes) s
     where p.ativo and p.encerrado_em is null
     order by p.nome nulls last;
end $$;

-- Feriados (admin de notas ou de regras): listar, incluir e remover.
create function public.admin_listar_feriados(p_ano integer)
returns table (dia date, descricao text)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not (privado.tem_papel('admin_notas') or privado.tem_papel('admin_regras')) then
    raise exception 'sem permissão';
  end if;
  return query select f.dia, f.descricao from privado.feriados f
                where extract(year from f.dia) = p_ano order by f.dia;
end $$;

create function public.admin_feriado(p_dia date, p_descricao text, p_remover boolean default false) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if not (privado.tem_papel('admin_notas') or privado.tem_papel('admin_regras')) then
    raise exception 'sem permissão';
  end if;
  if p_dia is null then raise exception 'informe o dia'; end if;
  if p_remover then
    delete from privado.feriados where dia = p_dia;
  else
    if coalesce(trim(p_descricao), '') = '' then raise exception 'informe a descrição'; end if;
    insert into privado.feriados (dia, descricao) values (p_dia, trim(p_descricao))
    on conflict (dia) do update set descricao = excluded.descricao;
  end if;
  perform privado.auditar('alteracao_feriado', p_dia::text, jsonb_build_object('remover', p_remover));
end $$;

-- ---------------------------------------------------------------------------
-- 3d. Avisos do worker (lembrete ao associado, alerta ao admin, pedido de revisão)
-- ---------------------------------------------------------------------------

create table privado.avisos_envio (
  id         bigint generated always as identity primary key,
  mes        date not null,
  tipo       text not null check (tipo in ('lembrete', 'alerta_admin')),
  user_id    uuid,                      -- null no alerta ao admin (um por mês)
  enviado_em timestamptz not null default now()
);
create unique index avisos_envio_unico on privado.avisos_envio
  (mes, tipo, coalesce(user_id, '00000000-0000-0000-0000-000000000000'::uuid));
revoke all on privado.avisos_envio from public, anon, authenticated;

-- Associados ativos com a situação do mês, e-mail de login e se o lembrete já foi.
create function public.worker_envios_do_mes(p_mes date)
returns table (user_id uuid, nome text, email text, valor numeric, situacao text,
               abre date, fecha date, lembrete_enviado boolean, alerta_enviado boolean)
language sql stable security definer set search_path = '' as $$
  select p.user_id, p.nome, u.email::text, s.valor, s.situacao, s.abre, s.fecha,
         exists (select 1 from privado.avisos_envio a
                  where a.mes = s.mes and a.tipo = 'lembrete' and a.user_id = p.user_id),
         exists (select 1 from privado.avisos_envio a
                  where a.mes = s.mes and a.tipo = 'alerta_admin' and a.user_id is null)
    from public.perfis p
    join auth.users u on u.id = p.user_id
   cross join lateral privado.situacao_envio(p.user_id, p_mes) s
   where p.ativo and p.encerrado_em is null
   order by p.nome nulls last;
$$;

-- Marca o aviso como enviado. Devolve false se já estava marcado (não manda de novo).
create function public.worker_registrar_aviso(p_mes date, p_tipo text, p_user_id uuid default null) returns boolean
language plpgsql security definer set search_path = '' as $$
declare v_mes date := date_trunc('month', p_mes)::date;
begin
  insert into privado.avisos_envio (mes, tipo, user_id) values (v_mes, p_tipo, p_user_id)
  on conflict do nothing;
  if not found then return false; end if;
  insert into privado.auditoria (user_id, acao, alvo_id, detalhes)
  values (p_user_id, 'aviso_envio', to_char(v_mes, 'YYYY-MM'), jsonb_build_object('tipo', p_tipo));
  return true;
end $$;

-- Pedidos de revisão do valor que o admin ainda não recebeu por e-mail.
create function public.worker_solicitacoes_pendentes()
returns table (id uuid, user_id uuid, nome text, mes date, criada_em timestamptz)
language sql stable security definer set search_path = '' as $$
  select s.id, s.user_id, p.nome, s.mes, s.criada_em
    from public.solicitacoes_valor s join public.perfis p on p.user_id = s.user_id
   where s.atendida_em is null and s.admin_avisado_em is null
   order by s.criada_em;
$$;

create function public.worker_marcar_solicitacoes_avisadas(p_ids uuid[]) returns void
language sql security definer set search_path = '' as $$
  update public.solicitacoes_valor set admin_avisado_em = now() where id = any(p_ids);
$$;

-- ---------------------------------------------------------------------------
-- Permissões
-- ---------------------------------------------------------------------------

revoke execute on function public.prazo_envio(date) from public, anon;
revoke execute on function public.admin_informar_valores(date, jsonb) from public, anon;
revoke execute on function public.solicitar_revisao_valor(date) from public, anon;
revoke execute on function public.minha_situacao_envio(date) from public, anon;
revoke execute on function public.admin_situacao_envios(date) from public, anon;
revoke execute on function public.admin_listar_feriados(integer) from public, anon;
revoke execute on function public.admin_feriado(date, text, boolean) from public, anon;
revoke execute on function public.worker_envios_do_mes(date) from public, anon, authenticated;
revoke execute on function public.worker_registrar_aviso(date, text, uuid) from public, anon, authenticated;
revoke execute on function public.worker_solicitacoes_pendentes() from public, anon, authenticated;
revoke execute on function public.worker_marcar_solicitacoes_avisadas(uuid[]) from public, anon, authenticated;
revoke execute on function privado.hoje() from public, anon, authenticated;

grant execute on function public.prazo_envio(date) to authenticated;
grant execute on function public.admin_informar_valores(date, jsonb) to authenticated;
grant execute on function public.solicitar_revisao_valor(date) to authenticated;
grant execute on function public.minha_situacao_envio(date) to authenticated;
grant execute on function public.admin_situacao_envios(date) to authenticated;
grant execute on function public.admin_listar_feriados(integer) to authenticated;
grant execute on function public.admin_feriado(date, text, boolean) to authenticated;
grant execute on function public.worker_envios_do_mes(date) to service_role;
grant execute on function public.worker_registrar_aviso(date, text, uuid) to service_role;
grant execute on function public.worker_solicitacoes_pendentes() to service_role;
grant execute on function public.worker_marcar_solicitacoes_avisadas(uuid[]) to service_role;
