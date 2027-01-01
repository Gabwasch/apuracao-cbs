-- Seed SÓ PARA DESENVOLVIMENTO/DEMO LOCAL.
-- Valores FICTÍCIOS: a alíquota, o redutor e a classificação reais vêm da área tributária,
-- cadastrados pela tela de regras (admin_regras) com fonte legal. Nunca rodar este seed em produção.

insert into privado.aliquotas (tributo, vigencia_inicio, vigencia_fim, aliquota, fonte_legal)
values ('CBS', '2027-01-01', null, 0.088, 'FICTÍCIO — demo local (aguardando área tributária)');

insert into privado.regras (chave, valor, vigencia_inicio, vigencia_fim, fonte_legal)
values ('redutor_advocacia', 0.30, '2027-01-01', null, 'LC 214/2025 art. 127 — valor a confirmar (demo)');

insert into privado.classificacoes_validas (codigo, descricao, vigencia_inicio)
values ('000001', 'FICTÍCIA — demo local', '2027-01-01');
