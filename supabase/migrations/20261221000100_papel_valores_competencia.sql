-- Regras definidas com o Financeiro.
--
--   1. Quem lança o valor da nota de cada associado é o Departamento Pessoal (prévia da folha até o
--      último dia útil do mês anterior). Novo papel admin_valores: informa valores e vê a situação do
--      envio de cada associado, mas NÃO lê notas, documentos, PDFs/XMLs nem apurações. O admin_notas
--      continua podendo tudo isso (e também lançar valores).
--   2. Competência: a nota enviada no mês M é de competência M-1 (serviços de dezembro, envio e
--      pagamento em janeiro). A situação do mês passa a trazer a competência esperada e quantas notas
--      enviadas no mês vieram com outra competência.

alter table privado.papeis drop constraint papeis_papel_check;
alter table privado.papeis add constraint papeis_papel_check
  check (papel in ('admin_regras', 'admin_notas', 'admin_valores'));

-- Pode lançar valores e ver a situação do envio: admin_notas ou admin_valores.
create function privado.pode_valores() returns boolean
language sql stable security definer set search_path = '' as $$
  select privado.tem_papel('admin_notas') or privado.tem_papel('admin_valores');
$$;
revoke all on function privado.pode_valores() from public, anon;

-- Para as políticas de RLS (o authenticated não enxerga o schema privado).
create function public.eh_admin_valores() returns boolean
language sql stable security definer set search_path = '' as $$
  select privado.tem_papel('admin_valores');
$$;
revoke execute on function public.eh_admin_valores() from public, anon;
grant execute on function public.eh_admin_valores() to authenticated;

-- Só valores e pedidos de revisão. Notas, documentos, apurações e perfis continuam fechados.
create policy valores_admin_valores_le on public.valores_previstos for select to authenticated
  using ((select public.eh_admin_valores()));
create policy solicitacoes_admin_valores_le on public.solicitacoes_valor for select to authenticated
  using ((select public.eh_admin_valores()));

-- ---------------------------------------------------------------------------
-- Lançar valores: admin_notas ou admin_valores (corpo igual ao de 18/12, só muda a checagem)
-- ---------------------------------------------------------------------------
create or replace function public.admin_informar_valores(p_mes date, p_itens jsonb) returns integer
language plpgsql security definer set search_path = '' as $$
declare
  v_mes date := date_trunc('month', p_mes)::date;
  it jsonb;
  v_user uuid;
  v_valor numeric;
  n integer := 0;
begin
  if not privado.pode_valores() then raise exception 'sem permissão'; end if;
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

-- ---------------------------------------------------------------------------
-- Situação do mês com a competência esperada (muda o tipo de retorno: recria as três funções;
-- worker_envios_do_mes chama por nome de coluna e não precisa mudar)
-- ---------------------------------------------------------------------------
drop function public.minha_situacao_envio(date);
drop function public.admin_situacao_envios(date);
drop function privado.situacao_envio(uuid, date);

create function privado.situacao_envio(p_user uuid, p_mes date)
returns table (mes date, abre date, fecha date, valor numeric, valor_informado_em timestamptz,
               enviados integer, primeiro_envio_em timestamptz, situacao text,
               solicitacao_em timestamptz, ultima_competencia date, ultimo_envio_em timestamptz,
               competencia_esperada date, outra_competencia integer)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_mes date := date_trunc('month', p_mes)::date;
  v_comp date := (date_trunc('month', p_mes) - interval '1 month')::date;
  v_fim date := (date_trunc('month', p_mes) + interval '1 month - 1 day')::date;
  v_abre date; v_fecha date;
  v_hoje date := privado.hoje();
  v_qtd integer; v_primeiro timestamptz;
begin
  select pz.abre, pz.fecha into v_abre, v_fecha from privado.prazo_envio(v_mes) pz;
  select count(*), min(d.enviado_em) into v_qtd, v_primeiro
    from public.documentos d
   where d.user_id = p_user and d.status <> 'rejeitado'
     and (d.enviado_em at time zone 'America/Sao_Paulo')::date between v_mes and v_fim;

  mes := v_mes; abre := v_abre; fecha := v_fecha; competencia_esperada := v_comp;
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
  -- notas enviadas neste mês cuja competência lida não é a esperada (M-1)
  select count(*) into outra_competencia
    from public.notas n join public.documentos d on d.id = n.documento_id
   where n.user_id = p_user and d.status <> 'rejeitado' and n.competencia is not null
     and n.competencia <> v_comp
     and (d.enviado_em at time zone 'America/Sao_Paulo')::date between v_mes and v_fim;
  return next;
end $$;
revoke all on function privado.situacao_envio(uuid, date) from public, anon, authenticated;

create function public.minha_situacao_envio(p_mes date default null)
returns table (mes date, abre date, fecha date, valor numeric, valor_informado_em timestamptz,
               enviados integer, primeiro_envio_em timestamptz, situacao text,
               solicitacao_em timestamptz, ultima_competencia date, ultimo_envio_em timestamptz,
               competencia_esperada date, outra_competencia integer)
language plpgsql stable security definer set search_path = '' as $$
begin
  if auth.uid() is null then raise exception 'não autenticado'; end if;
  return query select * from privado.situacao_envio(auth.uid(), coalesce(p_mes, privado.hoje()));
end $$;

-- Tela "Envios do mês": admin_notas ou admin_valores. Nome e OAB, sem CPF e sem dados das notas.
create function public.admin_situacao_envios(p_mes date)
returns table (user_id uuid, nome text, oab_numero text, oab_uf text,
               mes date, abre date, fecha date, valor numeric, valor_informado_em timestamptz,
               enviados integer, primeiro_envio_em timestamptz, situacao text,
               solicitacao_em timestamptz, ultima_competencia date, ultimo_envio_em timestamptz,
               competencia_esperada date, outra_competencia integer)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not privado.pode_valores() then raise exception 'sem permissão'; end if;
  return query
    select p.user_id, p.nome, p.oab_numero, p.oab_uf::text, s.*
      from public.perfis p
     cross join lateral privado.situacao_envio(p.user_id, p_mes) s
     where p.ativo and p.encerrado_em is null
     order by p.nome nulls last;
end $$;

revoke execute on function public.minha_situacao_envio(date) from public, anon;
revoke execute on function public.admin_situacao_envios(date) from public, anon;
grant execute on function public.minha_situacao_envio(date) to authenticated;
grant execute on function public.admin_situacao_envios(date) to authenticated;

-- ---------------------------------------------------------------------------
-- Feriados: o Departamento Pessoal também mantém o calendário
-- ---------------------------------------------------------------------------
create or replace function public.admin_listar_feriados(p_ano integer)
returns table (dia date, descricao text)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not (privado.pode_valores() or privado.tem_papel('admin_regras')) then
    raise exception 'sem permissão';
  end if;
  return query select f.dia, f.descricao from privado.feriados f
                where extract(year from f.dia) = p_ano order by f.dia;
end $$;

create or replace function public.admin_feriado(p_dia date, p_descricao text, p_remover boolean default false) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if not (privado.pode_valores() or privado.tem_papel('admin_regras')) then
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
