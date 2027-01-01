-- Regra de negócio: vencido o prazo, além do alerta ao Departamento Pessoal, o próprio
-- associado que não enviou a nota recebe um e-mail de cobrança. Uma vez por mês (idempotente pelo banco).

alter table privado.avisos_envio drop constraint avisos_envio_tipo_check;
alter table privado.avisos_envio add constraint avisos_envio_tipo_check
  check (tipo in ('lembrete', 'alerta_admin', 'cobranca'));

-- Mesmo retorno de antes + cobranca_enviada (muda o tipo: recria).
drop function public.worker_envios_do_mes(date);
create function public.worker_envios_do_mes(p_mes date)
returns table (user_id uuid, nome text, email text, valor numeric, situacao text,
               abre date, fecha date, lembrete_enviado boolean, alerta_enviado boolean,
               cobranca_enviada boolean)
language sql stable security definer set search_path = '' as $$
  select p.user_id, p.nome, u.email::text, s.valor, s.situacao, s.abre, s.fecha,
         exists (select 1 from privado.avisos_envio a
                  where a.mes = s.mes and a.tipo = 'lembrete' and a.user_id = p.user_id),
         exists (select 1 from privado.avisos_envio a
                  where a.mes = s.mes and a.tipo = 'alerta_admin' and a.user_id is null),
         exists (select 1 from privado.avisos_envio a
                  where a.mes = s.mes and a.tipo = 'cobranca' and a.user_id = p.user_id)
    from public.perfis p
    join auth.users u on u.id = p.user_id
   cross join lateral privado.situacao_envio(p.user_id, p_mes) s
   where p.ativo and p.encerrado_em is null
   order by p.nome nulls last;
$$;
revoke execute on function public.worker_envios_do_mes(date) from public, anon, authenticated;
grant execute on function public.worker_envios_do_mes(date) to service_role;
