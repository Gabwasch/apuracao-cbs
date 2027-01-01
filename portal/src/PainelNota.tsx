import { useEffect, useState } from "react";
import { ErroDocumento, MOTIVOS_ADMIN, brl, dataBR, linkDoDocumento, mesBR, pct, supabase,
  type Documento, type Nota } from "./supabase";
import { explicar, nomeArquivo, situacao } from "./situacao";

type Props = {
  doc: Documento;
  nota?: Nota;
  modo: "advogado" | "admin";
  dono?: string;               // nome do advogado (só no modo admin)
  aoFechar: () => void;
  aoCorrigir?: () => void;
};

/** Painel lateral com o arquivo da nota e o motivo da situação. O arquivo vem por link de 60 s (Edge Function).
 *  PDF abre num iframe; XML é baixado e mostrado como TEXTO (nunca renderizado pelo navegador, que poderia
 *  executar folhas de estilo ou scripts embutidos num XML enviado por alguém). */
export default function PainelNota({ doc, nota, modo, dono, aoFechar, aoCorrigir }: Props) {
  const [link, setLink] = useState<string | null>(null);
  const [xml, setXml] = useState<string | null>(null);
  const ehXml = doc.formato === "xml";
  const tipoArq = ehXml ? "XML" : "PDF";
  const [erro, setErro] = useState<string | null>(null);
  const [carregando, setCarregando] = useState(false);
  const [motivo, setMotivo] = useState("");
  const [chamado, setChamado] = useState("");
  const sit = situacao(doc, nota);

  const abrir = async () => {
    setErro(null); setCarregando(true);
    try {
      const l = await linkDoDocumento(doc.id, modo === "admin" ? motivo : undefined, chamado);
      if (ehXml) {
        const r = await fetch(l);
        if (!r.ok) throw new ErroDocumento(`não foi possível ler o XML (erro ${r.status})`);
        setXml(await r.text());
      }
      setLink(l);
    } catch (e) {
      setErro((e as ErroDocumento).message);
    } finally {
      setCarregando(false);
    }
  };

  // advogado: abre direto o próprio pdf; admin: só depois de escolher o motivo (fica na auditoria)
  useEffect(() => { if (modo === "advogado" && !doc.arquivo_removido_em) abrir(); }, [doc.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") aoFechar(); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [aoFechar]);

  const divergencias = (nota?.divergencias ?? []).filter((x) => x.tipo !== "revisao" || !doc.motivo);
  return (
    <div className="painel-fundo" onClick={aoFechar}>
      <aside className="painel" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Detalhes da nota">
        <header className="painel-topo">
          <div>
            <h3>{nomeArquivo(doc.id) ?? (nota?.numero ? `NFS-e nº ${nota.numero}` : "Nota enviada")}</h3>
            <div className="mini">
              {dono && <><b>{dono}</b> · </>}enviada em {dataBR(doc.enviado_em)}
              {nota?.numero && <> · NFS-e nº {nota.numero}</>}
              {nota?.corrigida_manualmente && <> · corrigida à mão</>}
            </div>
          </div>
          <span className={"selo " + sit.classe}>{sit.rotulo}</span>
          <button className="fechar" onClick={aoFechar} aria-label="Fechar">✕</button>
        </header>

        <div className="painel-corpo">
          <section className="painel-pdf">
            {doc.arquivo_removido_em ? (
              <div className="pdf-vazio">O arquivo foi apagado (bloqueado pelo antivírus ou pela rotina de retenção).</div>
            ) : link && ehXml ? (
              <div className="xml-nota">
                <a className="link" href={link} download>Baixar o XML</a>
                <pre>{xml}</pre>
              </div>
            ) : link ? (
              <iframe title="pdf da nota" src={link} />
            ) : modo === "admin" ? (
              <div className="pdf-vazio">
                <p><b>Abrir o arquivo de outra pessoa fica registrado na auditoria</b> (quem, quando, qual nota e o motivo).</p>
                <label>Motivo
                  <select value={motivo} onChange={(e) => setMotivo(e.target.value)}>
                    <option value="">Escolha…</option>
                    {MOTIVOS_ADMIN.map((m) => <option key={m.valor} value={m.valor}>{m.texto}</option>)}
                  </select>
                </label>
                <label>Nº do chamado (opcional)
                  <input value={chamado} inputMode="numeric" onChange={(e) => setChamado(e.target.value.replace(/\D/g, "").slice(0, 8))} />
                </label>
                <button className="primario" disabled={!motivo || carregando} onClick={abrir}>Abrir {tipoArq}</button>
                {erro && <p className="erro">{erro}</p>}
              </div>
            ) : (
              <div className="pdf-vazio">
                {carregando ? `Carregando o ${tipoArq}…` : erro ? <><p className="erro">{erro}</p><button onClick={abrir}>Tentar de novo</button></> : null}
              </div>
            )}
          </section>

          <section className="painel-info">
            <h4>O que aconteceu</h4>
            {sit.foraDoPeriodo && <p>Competência anterior a janeiro/2027: a CBS ainda não é cobrada e a nota não entra na apuração. Nada a fazer.</p>}
            {doc.motivo && <p className="motivo">{doc.motivo}</p>}
            {!sit.foraDoPeriodo && divergencias.length > 0 && (
              <ul className="motivos">{divergencias.map((x, i) => <li key={i}>{explicar(x)}</li>)}</ul>
            )}
            {!doc.motivo && divergencias.length === 0 && !sit.foraDoPeriodo && (
              <p>{sit.precisaAtencao ? "Sem detalhes adicionais." : "A nota foi conferida e está de acordo com as regras."}</p>
            )}
            <O_que_fazer doc={doc} nota={nota} modo={modo} />

            {nota && (
              <>
                <h4>Dados lidos da nota</h4>
                <dl className="dados">
                  <dt>Emissão</dt><dd>{dataBR(nota.data_emissao)}</dd>
                  <dt>Competência</dt><dd>{nota.competencia ? mesBR(nota.competencia) : "—"}</dd>
                  <dt>Valor do serviço</dt><dd>{brl(nota.valor_servico)}</dd>
                  <dt>Base de cálculo</dt><dd>{brl(nota.base_calculo_cbs)}</dd>
                  <dt>Alíquota destacada</dt><dd>{pct(nota.aliquota_cbs_destacada)}</dd>
                  <dt>CBS na nota</dt><dd>{brl(nota.valor_cbs_destacado)}</dd>
                  <dt>CBS esperada</dt><dd>{brl(nota.valor_cbs_esperado)}</dd>
                  <dt>Classificação</dt><dd>{nota.class_tributaria ?? "—"}</dd>
                  <dt>Chave de acesso</dt><dd className="chave">{nota.chave_acesso ?? "—"}</dd>
                </dl>
              </>
            )}
            {modo === "advogado" && nota?.status_conferencia === "revisao" && doc.status === "revisao" && (
              <Correcao nota={nota} aoSalvar={() => { aoCorrigir?.(); aoFechar(); }} />
            )}
          </section>
        </div>
      </aside>
    </div>
  );
}

function O_que_fazer({ doc, nota, modo }: { doc: Documento; nota?: Nota; modo: "advogado" | "admin" }) {
  const sit = situacao(doc, nota);
  if (modo === "admin" || !sit.precisaAtencao || sit.foraDoPeriodo) return null;
  let texto: string;
  if (doc.status === "rejeitado") {
    texto = doc.motivo === "nota de outro prestador"
      ? "Envie só as notas emitidas por você (o CPF do prestador precisa ser o seu)."
      : "Confira o arquivo e envie de novo o PDF original da nota (DANFSe).";
  } else if (doc.status === "revisao" && !nota) {
    texto = "Não deu para ler os dados deste arquivo. Envie o PDF original gerado pelo emissor (não escaneado).";
  } else if (nota?.status_conferencia === "revisao") {
    texto = "Confira os campos abaixo com o PDF ao lado e corrija o que estiver errado. A nota volta para a conferência.";
  } else {
    texto = "A diferença está na própria nota emitida. Se o valor estiver errado, o caminho é cancelar e emitir uma nota nova.";
  }
  return <p className="o-que-fazer"><b>O que fazer: </b>{texto}</p>;
}

// --------------------------------------------------------------------------- correção (nota em revisão)

const CAMPOS: { k: keyof Nota; rotulo: string; tipo?: "data" | "mes" | "dinheiro" | "pct" }[] = [
  { k: "chave_acesso", rotulo: "Chave de acesso (50 dígitos)" },
  { k: "numero", rotulo: "Número da NFS-e" },
  { k: "data_emissao", rotulo: "Data de emissão", tipo: "data" },
  { k: "competencia", rotulo: "Competência", tipo: "mes" },
  { k: "base_calculo_cbs", rotulo: "Base de cálculo (R$)", tipo: "dinheiro" },
  { k: "aliquota_cbs_destacada", rotulo: "Alíquota destacada (%)", tipo: "pct" },
  { k: "valor_cbs_destacado", rotulo: "CBS destacada (R$)", tipo: "dinheiro" },
  { k: "class_tributaria", rotulo: "Classificação tributária" },
];

function paraTela(v: unknown, tipo?: string): string {
  if (v == null) return "";
  if (tipo === "mes") return String(v).slice(0, 7);
  if (tipo === "pct") return String(Number((Number(v) * 100).toFixed(4))).replace(".", ",");
  if (tipo === "dinheiro") return Number(v).toFixed(2).replace(".", ",");
  return String(v);
}
function paraBanco(v: string, tipo?: string): string {
  const t = v.trim();
  if (tipo === "mes") return t + "-01";
  if (tipo === "dinheiro") return t.replace(/\./g, "").replace(",", ".");
  if (tipo === "pct") return String(Number((Number(t.replace(",", ".")) / 100).toFixed(6)));
  return tipo ? t : t.replace(/\s/g, "");
}

function Correcao({ nota, aoSalvar }: { nota: Nota; aoSalvar: () => void }) {
  const inicial = Object.fromEntries(CAMPOS.map((c) => [c.k, paraTela(nota[c.k], c.tipo)]));
  const [valores, setValores] = useState<Record<string, string>>(inicial);
  const [erro, setErro] = useState<string | null>(null);
  const [salvando, setSalvando] = useState(false);

  const salvar = async (e: React.FormEvent) => {
    e.preventDefault();
    setErro(null);
    const campos: Record<string, string> = {};
    for (const c of CAMPOS) {
      if (valores[c.k] !== inicial[c.k] && valores[c.k].trim() !== "") campos[c.k] = paraBanco(valores[c.k], c.tipo);
    }
    if (Object.keys(campos).length === 0) return setErro("nenhum campo alterado");
    setSalvando(true);
    const r = await supabase.rpc("corrigir_nota", { p_nota_id: nota.id, p_campos: campos });
    setSalvando(false);
    if (r.error) setErro(r.error.message); else aoSalvar();
  };

  return (
    <form className="correcao" onSubmit={salvar}>
      <h4>Corrigir dados</h4>
      <div className="campos">
        {CAMPOS.map((c) => (
          <label key={c.k} className={c.k === "chave_acesso" ? "largo" : ""}>{c.rotulo}
            <input type={c.tipo === "data" ? "date" : c.tipo === "mes" ? "month" : "text"}
              value={valores[c.k]} onChange={(e) => setValores({ ...valores, [c.k]: e.target.value })} />
          </label>
        ))}
      </div>
      {erro && <p className="erro">{erro}</p>}
      <button className="primario" disabled={salvando}>Salvar e conferir de novo</button>
      <p className="mini">A correção fica registrada. O sistema confere de novo com os valores informados.</p>
    </form>
  );
}
