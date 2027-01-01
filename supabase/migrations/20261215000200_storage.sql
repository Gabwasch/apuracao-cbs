-- Bucket privado "notas": só pdf, até 5 MB, caminho {user_id}/{documento_id}.pdf.
-- O advogado só ENVIA para a própria pasta e só um arquivo já registrado em public.documentos
-- (registrar o documento primeiro, depois subir o pdf). Não há leitura direta: o download passa
-- pela Edge Function "baixar-documento" (confere o dono, audita e devolve link assinado de 60 s).

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('notas', 'notas', false, 5242880, array['application/pdf'])
on conflict (id) do update
  set public = false, file_size_limit = 5242880, allowed_mime_types = array['application/pdf'];

create policy notas_upload_proprio on storage.objects for insert to authenticated
  with check (
    bucket_id = 'notas'
    and (storage.foldername(name))[1] = (select auth.uid())::text
    and exists (
      select 1 from public.documentos d
       where d.caminho_storage = name
         and d.user_id = (select auth.uid())
         and d.status = 'pendente'
    )
  );
-- Sem políticas de select/update/delete para authenticated: nada de leitura, sobrescrita ou exclusão direta.
