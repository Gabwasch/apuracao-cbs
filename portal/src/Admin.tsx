import { useCallback, useEffect, useMemo, useState } from "react";
import PainelNota from "./PainelNota";
import { situacao } from "./situacao";
import { COLUNAS_DOC, ROTULO_ENVIO, brl, dataBR, mesAtual, mesDeTrabalho, mesBR, pct, supabase, type Documento, type Nota,
  type PerfilResumo, type SituacaoEnvioAdmin } from "./supabase";

const nomeDe = (p?: PerfilResumo) =>
  p ? `${p.nome ?? "sem nome"}${p.oab_numero ? ` (OAB ${p.oab_numero}/${p.oab_uf ?? ""})` : ""}` : "—";

// --------------------------------------------------------------------------- admin_notas: todas as notas

type Filtro = "todas" | "atencao" | "ok" | "divergente" | "revisao" | "rejeitado";

export function TodasNotas() {
  const [docs, setDocs] = useState<Documento[]>([]);
  const [notas, setNotas] = useState<Nota[]>([]);
  const [perfis, setPerfis] = useState<PerfilResumo[]>([]);
  const [erro, setErro] = useState<string | null>(null);
  const [advogado, setAdvogado] = useState("");
  const [mes, setMes] = useState("");
  const [filtro, setFiltro] = useState<Filtro>("todas");
  const [aberto, setAberto] = useState<Documento | null>(null);

  const carregar = useCallback(async () => {
    const [d, n, p] = await Promise.all([
      supabase.from("documentos").select(COLUNAS_DOC).order("enviado_em", { ascending: false }),
      supabase.from("notas").select("*"),
      supabase.rpc("admin_listar_perfis"),
    ]);
    const e = d.error ?? n.error ?? p.error;
    setErro(e ? e.message : null);
    if (d.data) setDocs(d.data as Documento[]);
    if (n.data) setNotas(n.data as Nota[]);
    if (p.data) setPerfis(p.data as PerfilResumo[]);
  }, []);
  useEffect(() => { carregar(); const t = setInterval(carregar, 10000); return () => clearInterval(t); }, [carregar]);

  const porDoc = useMemo(() => new Map(notas.map((n) => [n.documento_id, n])), [notas]);
  const porUser = useMemo(() => new Map(perfis.map((p) => [p.user_id, p])), [perfis]);
  const meses = useMemo(() => [...new Set(notas.map((n) => n.competencia).filter(Boolean) as string[])].sort().reverse(), [notas]);

  const base = docs.filter((d) => (!advogado || d.user_id === advogado)
    && (!mes || porDoc.get(d.id)?.competencia === mes));
  const linhas = base.filter((d) => {
    const s = situacao(d, porDoc.get(d.id));
    if (filtro === "todas") return true;
    if (filtro === "atencao") return s.precisaAtencao && !s.foraDoPeriodo;
    return s.classe === filtro;
  });

  // resumo por advogado (sempre sobre o filtro de mês)
  const resumo = useMemo(() => {
    const m = new Map<string, { ok: number; div: number; rev: number; rej: number; fila: number; cbs: number }>();
    for (const d of docs) {
      const n = porDoc.get(d.id);
      if (mes && n?.competencia !== mes) continue;
      const r = m.get(d.user_id) ?? { ok: 0, div: 0, rev: 0, rej: 0, fila: 0, cbs: 0 };
      const s = situacao(d, n);
      if (s.foraDoPeriodo) continue;
      if (["pendente", "processando", "recalcular"].includes(d.status)) r.fila++;
      else if (s.classe === "ok") r.ok++;
      else if (s.classe === "divergente") r.div++;
      else if (s.classe === "revisao") r.rev++;
      else if (s.classe === "rejeitado") r.rej++;
      if (n && (s.classe === "ok" || s.classe === "divergente")) r.cbs += Number(n.valor_cbs_destacado ?? 0);
      m.set(d.user_id, r);
    }
    return [...m.entries()].sort((a, b) => nomeDe(porUser.get(a[0])).localeCompare(nomeDe(porUser.get(b[0]))));
  }, [docs, porDoc, porUser, mes]);

  return (
    <section>
      <h2>Todas as notas</h2>
      <p className="sub">Visão do administrador: notas de todos os advogados. Só leitura; abrir um PDF fica registrado na auditoria.</p>
      {erro && <p className="erro">{erro}</p>}
      <div className="filtros-admin">
        <label>Advogado
          <select value={advogado} onChange={(e) => setAdvogado(e.target.value)}>
            <option value="">Todos</option>
            {perfis.map((p) => <option key={p.user_id} value={p.user_id}>{nomeDe(p)}</option>)}
          </select>
        </label>
        <label>Competência
          <select value={mes} onChange={(e) => setMes(e.target.value)}>
            <option value="">Todas</option>
            {meses.map((m) => <option key={m} value={m}>{mesBR(m)}</option>)}
          </select>
        </label>
      </div>

      <table className="resumo-adv">
        <thead><tr><th>Advogado</th><th className="num">OK</th><th className="num">Divergentes</th>
          <th className="num">Em revisão</th><th className="num">Rejeitadas</th><th className="num">Na fila</th>
          <th className="num">CBS nas notas</th></tr></thead>
        <tbody>
          {resumo.length === 0 && <tr><td colSpan={7} className="vazio">Nenhuma nota.</td></tr>}
          {resumo.map(([uid, r]) => (
            <tr key={uid} className={advogado === uid ? "selecionada" : ""} onClick={() => setAdvogado(advogado === uid ? "" : uid)}>
              <td>{nomeDe(porUser.get(uid))}</td><td className="num">{r.ok}</td>
              <td className={"num" + (r.div ? " alerta" : "")}>{r.div}</td><td className={"num" + (r.rev ? " atencao" : "")}>{r.rev}</td>
              <td className="num">{r.rej}</td><td className="num">{r.fila}</td><td className="num">{brl(r.cbs)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="filtro">
        {([["todas", "Todas"], ["atencao", "Precisam de atenção"], ["ok", "OK"], ["divergente", "Divergentes"],
          ["revisao", "Em revisão"], ["rejeitado", "Rejeitadas"]] as [Filtro, string][]).map(([v, t]) => (
          <button key={v} className={filtro === v ? "ativa" : ""} onClick={() => setFiltro(v)}>{t}</button>
        ))}
      </div>
      {linhas.length === 0 ? <p className="vazio">Nada neste filtro.</p> : (
        <table>
          <thead><tr><th>Advogado</th><th>Enviada</th><th>NFS-e</th><th>Competência</th>
            <th className="num">CBS na nota</th><th className="num">CBS esperada</th><th>Situação</th><th /></tr></thead>
          <tbody>
            {linhas.map((d) => {
              const n = porDoc.get(d.id);
              const s = situacao(d, n);
              return (
                <tr key={d.id} className="clicavel" onClick={() => setAberto(d)}>
                  <td>{nomeDe(porUser.get(d.user_id))}</td>
                  <td>{dataBR(d.enviado_em)}</td>
                  <td>{n?.numero ?? "—"}</td>
                  <td>{n?.competencia ? mesBR(n.competencia) : "—"}</td>
                  <td className="num">{brl(n?.valor_cbs_destacado)}</td>
                  <td className="num">{brl(n?.valor_cbs_esperado)}</td>
                  <td><span className={"selo " + s.classe}>{s.rotulo}</span>
                    {(d.motivo || n?.divergencias?.length) ? <div className="mini detalhe">{d.motivo ?? n?.divergencias.map((x) => x.mensagem).join("; ")}</div> : null}</td>
                  <td><button className="seta" title="Ver detalhes" aria-label="Ver detalhes">›</button></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {aberto && <PainelNota doc={aberto} nota={porDoc.get(aberto.id)} modo="admin"
        dono={nomeDe(porUser.get(aberto.user_id))} aoFechar={() => setAberto(null)} />}
    </section>
  );
}

// --------------------------------------------------------------------------- admin_notas: envios do mês

const dm = (d: string) => d.slice(8, 10) + "/" + d.slice(5, 7);
const paraNumero = (t: string) => Number(t.trim().replace(/\./g, "").replace(",", "."));
const valorTexto = (v: number | null) =>
  v == null ? "" : Number(v).toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** AAAA-MM-01 deslocado em n meses. */
const proximoMes = (m: string, n = 1) => {
  const d = new Date(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1 + n, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-01`;
};

export function EnviosDoMes() {
  const [mes, setMes] = useState(mesDeTrabalho());
  const [linhas, setLinhas] = useState<SituacaoEnvioAdmin[]>([]);
  const [edicao, setEdicao] = useState<Record<string, string>>({});
  const [erro, setErro] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [salvando, setSalvando] = useState(false);

  const carregar = useCallback(async () => {
    const r = await supabase.rpc("admin_situacao_envios", { p_mes: mes });
    if (r.error) return setErro(r.error.message);
    setErro(null);
    setLinhas(r.data as SituacaoEnvioAdmin[]);
  }, [mes]);
  useEffect(() => { setEdicao({}); setOk(null); carregar(); }, [carregar]);
  useEffect(() => { const t = setInterval(carregar, 15000); return () => clearInterval(t); }, [carregar]);

  const alterados = Object.entries(edicao).filter(([uid, t]) => {
    const atual = linhas.find((l) => l.user_id === uid)?.valor ?? null;
    return t.trim() === "" ? atual != null : paraNumero(t) !== Number(atual);
  });
  const invalidos = alterados.filter(([, t]) => t.trim() !== "" && (!isFinite(paraNumero(t)) || paraNumero(t) < 0));

  const salvar = async () => {
    setErro(null); setOk(null); setSalvando(true);
    const itens = alterados.map(([user_id, t]) => ({ user_id, valor: t.trim() === "" ? null : paraNumero(t) }));
    const r = await supabase.rpc("admin_informar_valores", { p_mes: mes, p_itens: itens });
    setSalvando(false);
    if (r.error) return setErro(r.error.message);
    setOk(`${itens.length} valor(es) salvo(s) para ${mesBR(mes)}.`);
    setEdicao({});
    carregar();
  };

  const prazo = linhas[0];
  const prazoComp = mesBR(proximoMes(mes, -1));
  const cont = (sit: SituacaoEnvioAdmin["situacao"][]) => linhas.filter((l) => sit.includes(l.situacao)).length;
  const semValor = linhas.filter((l) => l.valor == null).length;
  const pedidos = linhas.filter((l) => l.solicitacao_em).length;

  return (
    <section>
      <h2>Envios do mês</h2>
      <p className="sub">Informe, até o último dia útil do mês anterior, o valor da nota que cada associado deve emitir.
        O valor <b>não</b> passa para o mês seguinte: sem valor, o associado é avisado e pede a revisão (resposta em até 1 dia útil).
        A nota enviada em {mesBR(mes)} é de competência {prazoComp}; deve chegar entre o 1º e o 2º dia útil.
        Vencido o prazo, a lista de quem não enviou vai por e-mail ao Departamento Pessoal.</p>
      <div className="filtros-admin">
        <label>Mês
          <input type="month" value={mes.slice(0, 7)} onChange={(e) => e.target.value && setMes(e.target.value + "-01")} />
        </label>
        <button className="link" onClick={() => setMes(mesAtual())}>este mês</button>
        <button className="link" onClick={() => setMes(proximoMes(mesAtual()))}>próximo mês</button>
        {prazo && <span className="mini">Envio de {mesBR(mes)} (competência {prazoComp}): <b>{dm(prazo.abre)} a {dm(prazo.fecha)}</b></span>}
      </div>
      <div className="resumo">
        <div className="kpi ok"><b>{cont(["enviado"])}</b>enviadas no prazo</div>
        <div className="kpi rev"><b>{cont(["enviado_atrasado"])}</b>fora do prazo</div>
        <div className="kpi div"><b>{cont(["atrasado"])}</b>não enviadas (prazo vencido)</div>
        <div className="kpi rej"><b>{semValor}</b>sem valor informado{pedidos > 0 && <> · {pedidos} pedido(s) de revisão</>}</div>
      </div>
      {erro && <p className="erro">{erro}</p>}
      {ok && <p className="ok-msg">{ok}</p>}
      {linhas.length === 0 ? <p className="vazio">Nenhum associado ativo.</p> : (
        <table>
          <thead><tr><th>Associado</th><th className="num">Valor da nota (R$)</th><th>Situação</th>
            <th>1º envio no mês</th><th>Última nota</th><th>Pedido de revisão</th></tr></thead>
          <tbody>
            {linhas.map((l) => {
              const rot = ROTULO_ENVIO[l.situacao];
              const texto = edicao[l.user_id] ?? valorTexto(l.valor);
              return (
                <tr key={l.user_id} className={l.solicitacao_em ? "selecionada" : ""}>
                  <td>{nomeDe(l as unknown as PerfilResumo)}</td>
                  <td className="num">
                    <input className="valor" inputMode="decimal" placeholder="não informado" value={texto}
                      onChange={(e) => setEdicao((x) => ({ ...x, [l.user_id]: e.target.value }))} />
                  </td>
                  <td><span className={"selo " + rot.classe}>{rot.texto}</span></td>
                  <td>{l.primeiro_envio_em ? new Date(l.primeiro_envio_em).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" }) : "—"}</td>
                  <td>{l.ultimo_envio_em ? <>{dataBR(l.ultimo_envio_em)}{l.ultima_competencia && <div className="mini">competência {mesBR(l.ultima_competencia)}</div>}</> : "nenhuma"}
                    {l.outra_competencia > 0 && <div><span className="selo divergente">{l.outra_competencia} de outra competência</span></div>}</td>
                  <td>{l.solicitacao_em ? <span className="selo revisao">pedido em {dataBR(l.solicitacao_em)}</span> : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <div className="acao">
        <button className="primario" disabled={alterados.length === 0 || invalidos.length > 0 || salvando} onClick={salvar}>
          Salvar {alterados.length > 0 ? `${alterados.length} alteração(ões)` : "valores"}
        </button>
        {invalidos.length > 0 && <span className="erro">valor inválido em {invalidos.length} linha(s)</span>}
        <span className="mini">Deixe em branco para remover o valor do mês. Salvar atende os pedidos de revisão das pessoas alteradas.</span>
      </div>
      <Feriados ano={Number(mes.slice(0, 4))} aoMudar={carregar} />
    </section>
  );
}

function Feriados({ ano, aoMudar }: { ano: number; aoMudar: () => void }) {
  const [lista, setLista] = useState<{ dia: string; descricao: string }[]>([]);
  const [dia, setDia] = useState("");
  const [desc, setDesc] = useState("");
  const [erro, setErro] = useState<string | null>(null);
  const carregar = useCallback(async () => {
    const r = await supabase.rpc("admin_listar_feriados", { p_ano: ano });
    if (r.error) setErro(r.error.message); else setLista(r.data as { dia: string; descricao: string }[]);
  }, [ano]);
  useEffect(() => { carregar(); }, [carregar]);
  const mudar = async (d: string, descricao: string | null, remover: boolean) => {
    setErro(null);
    const r = await supabase.rpc("admin_feriado", { p_dia: d, p_descricao: descricao, p_remover: remover });
    if (r.error) return setErro(r.error.message);
    setDia(""); setDesc(""); carregar(); aoMudar();
  };
  return (
    <details className="feriados">
      <summary>Feriados de {ano} (contam para o dia útil do prazo)</summary>
      <ul>
        {lista.map((f) => (
          <li key={f.dia}>{dataBR(f.dia)} — {f.descricao}{" "}
            <button className="link" onClick={() => mudar(f.dia, null, true)}>remover</button></li>
        ))}
        {lista.length === 0 && <li className="mini">Nenhum feriado cadastrado para {ano}.</li>}
      </ul>
      <div className="acao">
        <label>Dia<input type="date" value={dia} onChange={(e) => setDia(e.target.value)} /></label>
        <label>Descrição<input value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="ex.: recesso do escritório" /></label>
        <button disabled={!dia || !desc.trim()} onClick={() => mudar(dia, desc, false)}>Incluir</button>
      </div>
      {erro && <p className="erro">{erro}</p>}
    </details>
  );
}

// --------------------------------------------------------------------------- admin_regras

type Vigencia = { id: number; vigencia_inicio: string; vigencia_fim: string | null; cadastrada_em?: string };
type Regras = {
  aliquotas: (Vigencia & { aliquota: number; fonte_legal: string })[];
  regras: (Vigencia & { chave: string; valor: number; fonte_legal: string })[];
  classificacoes: (Vigencia & { codigo: string; descricao: string | null })[];
};

const numero = (v: string) => Number(v.replace(/\./g, "").replace(",", "."));

export function TelaRegras() {
  const [r, setR] = useState<Regras | null>(null);
  const [perfis, setPerfis] = useState<PerfilResumo[]>([]);
  const [erro, setErro] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);

  const carregar = useCallback(async () => {
    const [a, b] = await Promise.all([supabase.rpc("admin_listar_regras"), supabase.rpc("admin_listar_perfis")]);
    if (a.error) setErro(a.error.message); else setR(a.data as Regras);
    if (b.data) setPerfis(b.data as PerfilResumo[]);
  }, []);
  useEffect(() => { carregar(); }, [carregar]);

  const executar = async (fn: string, args: Record<string, unknown>, sucesso: string) => {
    setErro(null); setOk(null);
    const res = await supabase.rpc(fn, args);
    if (res.error) { setErro(traduzir(res.error.message)); return false; }
    setOk(sucesso); carregar(); return true;
  };

  if (!r) return <section><h2>Regras de cálculo</h2>{erro ? <p className="erro">{erro}</p> : <p>Carregando…</p>}</section>;
  return (
    <section>
      <h2>Regras de cálculo</h2>
      <p className="sub">Alíquotas, redutor e classificações com vigência. Nada é apagado: para trocar um valor, encerre a vigência atual e cadastre a nova.
        Toda alteração fica na auditoria.</p>
      {erro && <p className="erro">{erro}</p>}
      {ok && <p className="ok-msg">{ok}</p>}

      <div className="cartao bloco-regra">
        <h3>Alíquota da CBS</h3>
        <TabelaVigencias itens={r.aliquotas} tipo="aliquota" executar={executar}
          colunas={[["Alíquota", (x) => pct(x.aliquota)], ["Fonte legal", (x) => x.fonte_legal]]} />
        <FormVigencia rotuloValor="Alíquota (%)" comFonte onSalvar={(v) => executar("admin_cadastrar_aliquota",
          { p_inicio: v.inicio, p_fim: v.fim || null, p_aliquota: numero(v.valor) / 100, p_fonte: v.fonte }, "Alíquota cadastrada.")} />
      </div>

      <div className="cartao bloco-regra">
        <h3>Redutor da advocacia (art. 127 da LC 214/2025)</h3>
        <TabelaVigencias itens={r.regras.filter((x) => x.chave === "redutor_advocacia")} tipo="regra" executar={executar}
          colunas={[["Redução", (x) => pct(x.valor)], ["Fonte legal", (x) => x.fonte_legal]]} />
        <FormVigencia rotuloValor="Redução (%)" comFonte onSalvar={(v) => executar("admin_cadastrar_regra",
          { p_chave: "redutor_advocacia", p_valor: numero(v.valor) / 100, p_inicio: v.inicio, p_fim: v.fim || null, p_fonte: v.fonte },
          "Redutor cadastrado.")} />
      </div>

      <div className="cartao bloco-regra">
        <h3>Classificações tributárias válidas para advocacia</h3>
        <TabelaVigencias itens={r.classificacoes} tipo="classificacao" executar={executar}
          colunas={[["Código", (x) => x.codigo], ["Descrição", (x) => x.descricao ?? "—"]]} />
        <FormVigencia rotuloValor="Código" rotuloExtra="Descrição" onSalvar={(v) => executar("admin_cadastrar_classificacao",
          { p_codigo: v.valor.trim(), p_descricao: v.fonte, p_inicio: v.inicio, p_fim: v.fim || null }, "Classificação cadastrada.")} />
      </div>

      <div className="cartao bloco-regra">
        <h3>Advogados: marcações tributárias</h3>
        <p className="mini">O redutor só vale para quem tem inscrição regular na OAB. Nanoempreendedor não tem valor a pagar.</p>
        <table>
          <thead><tr><th>Advogado</th><th>Termo aceito</th><th>Redutor art. 127</th><th>Nanoempreendedor</th></tr></thead>
          <tbody>
            {perfis.map((p) => (
              <tr key={p.user_id}>
                <td>{nomeDe(p)}</td>
                <td>{p.ativo ? dataBR(p.termo_aceito_em) : "não"}</td>
                <td><input type="checkbox" checked={p.redutor_art127}
                  onChange={(e) => executar("admin_marcar_perfil", { p_user_id: p.user_id, p_redutor: e.target.checked, p_nano: null },
                    `Redutor ${e.target.checked ? "ligado" : "desligado"} para ${p.nome ?? "o advogado"}.`)} /></td>
                <td><input type="checkbox" checked={p.nanoempreendedor}
                  onChange={(e) => executar("admin_marcar_perfil", { p_user_id: p.user_id, p_redutor: null, p_nano: e.target.checked },
                    `Nanoempreendedor ${e.target.checked ? "marcado" : "desmarcado"} para ${p.nome ?? "o advogado"}.`)} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function traduzir(msg: string) {
  if (/conflicting key value violates exclusion constraint|exclusion/i.test(msg))
    return "Já existe um item vigente nesse período. Encerre a vigência atual antes de cadastrar o novo.";
  return msg;
}

function TabelaVigencias<T extends Vigencia>({ itens, colunas, tipo, executar }: {
  itens: T[]; colunas: [string, (x: T) => React.ReactNode][]; tipo: string;
  executar: (fn: string, args: Record<string, unknown>, ok: string) => Promise<boolean>;
}) {
  const [encerrando, setEncerrando] = useState<number | null>(null);
  const [fim, setFim] = useState("");
  if (itens.length === 0) return <p className="mini">Nenhum item cadastrado.</p>;
  return (
    <table>
      <thead><tr><th>Início</th><th>Fim</th>{colunas.map(([c]) => <th key={c}>{c}</th>)}<th /></tr></thead>
      <tbody>
        {itens.map((x) => (
          <tr key={x.id}>
            <td>{dataBR(x.vigencia_inicio)}</td>
            <td>{x.vigencia_fim ? dataBR(x.vigencia_fim) : <span className="selo ok">vigente</span>}</td>
            {colunas.map(([c, f]) => <td key={c}>{f(x)}</td>)}
            <td>
              {!x.vigencia_fim && (encerrando === x.id ? (
                <span className="inline">
                  <input type="date" value={fim} onChange={(e) => setFim(e.target.value)} />
                  <button disabled={!fim} onClick={async () => {
                    if (await executar("admin_encerrar_vigencia", { p_tipo: tipo, p_id: x.id, p_fim: fim }, "Vigência encerrada.")) setEncerrando(null);
                  }}>Confirmar</button>
                  <button className="link" onClick={() => setEncerrando(null)}>cancelar</button>
                </span>
              ) : <button className="link" onClick={() => { setEncerrando(x.id); setFim(""); }}>Encerrar vigência</button>)}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function FormVigencia({ rotuloValor, comFonte, rotuloExtra, onSalvar }: {
  rotuloValor: string; comFonte?: boolean; rotuloExtra?: string;
  onSalvar: (v: { valor: string; inicio: string; fim: string; fonte: string }) => Promise<boolean>;
}) {
  const vazio = { valor: "", inicio: "", fim: "", fonte: "" };
  const [v, setV] = useState(vazio);
  return (
    <form className="form-vigencia" onSubmit={async (e) => { e.preventDefault(); if (await onSalvar(v)) setV(vazio); }}>
      <label>{rotuloValor}<input value={v.valor} onChange={(e) => setV({ ...v, valor: e.target.value })} required /></label>
      <label>Início<input type="date" value={v.inicio} onChange={(e) => setV({ ...v, inicio: e.target.value })} required /></label>
      <label>Fim (opcional)<input type="date" value={v.fim} onChange={(e) => setV({ ...v, fim: e.target.value })} /></label>
      <label className="largo">{comFonte ? "Fonte legal" : rotuloExtra}
        <input value={v.fonte} onChange={(e) => setV({ ...v, fonte: e.target.value })} required={comFonte} /></label>
      <button className="primario">Cadastrar</button>
    </form>
  );
}
