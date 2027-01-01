import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { supabase, brl, dataBR, mesBR, mesDeTrabalho, COLUNAS_DOC, ROTULO_ENVIO, type Apuracao, type Documento, type Nota,
  type Perfil, type SituacaoEnvio } from "./supabase";
import { guardarNome, nomeArquivo, situacao } from "./situacao";
import PainelNota from "./PainelNota";
import { EnviosDoMes, TelaRegras, TodasNotas } from "./Admin";

const VERSAO_TERMO = "demo-0.1";
const LIMITE_BYTES = 5 * 1024 * 1024;

export default function App() {
  const [sessao, setSessao] = useState<Session | null>(null);
  const [carregando, setCarregando] = useState(true);

  useEffect(() => {
    supabase.auth.getSession().then(({ data }) => { setSessao(data.session); setCarregando(false); });
    const { data } = supabase.auth.onAuthStateChange((_e, s) => setSessao(s));
    return () => data.subscription.unsubscribe();
  }, []);

  if (carregando) return <div className="centro">Carregando…</div>;
  return (
    <>
      <div className="faixa-demo">DEMONSTRAÇÃO LOCAL — dados e alíquota fictícios</div>
      {sessao ? <AreaLogada sessao={sessao} /> : <Login />}
    </>
  );
}

// --------------------------------------------------------------------------- login

function Login() {
  const [email, setEmail] = useState("");
  const [senha, setSenha] = useState("");
  const [erro, setErro] = useState<string | null>(null);
  // senha só na demo local (VITE_LOGIN_SENHA=1); em produção o único caminho é a conta Microsoft
  const comSenha = import.meta.env.VITE_LOGIN_SENHA === "1";
  const entrarMicrosoft = async () => {
    setErro(null);
    const { error } = await supabase.auth.signInWithOAuth({
      provider: "azure",
      options: { scopes: "openid email profile", redirectTo: window.location.origin },
    });
    if (error) setErro("Não foi possível iniciar o login Microsoft.");
  };
  const entrar = async (e: React.FormEvent) => {
    e.preventDefault();
    setErro(null);
    const { error } = await supabase.auth.signInWithPassword({ email, password: senha });
    if (error) setErro("E-mail ou senha inválidos.");
  };
  return (
    <div className="centro">
      <form className="cartao login" onSubmit={entrar}>
        <h1>Apuração CBS</h1>
        <p className="sub">Portal dos advogados associados</p>
        <button type="button" className="botao-ms" onClick={entrarMicrosoft}>Entrar com a conta Microsoft do escritório</button>
        {comSenha && <>
          <div className="ou">na demo: usuário de teste</div>
          <label>E-mail<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
          <label>Senha<input type="password" value={senha} onChange={(e) => setSenha(e.target.value)} required /></label>
          <button className="primario">Entrar</button>
        </>}
        {erro && <p className="erro">{erro}</p>}
      </form>
    </div>
  );
}

// --------------------------------------------------------------------------- área logada

type Aba = "enviar" | "notas" | "apuracao" | "todas" | "envios" | "regras";

function AreaLogada({ sessao }: { sessao: Session }) {
  const uid = sessao.user.id;
  const [perfil, setPerfil] = useState<Perfil | null>(null);
  const [papeis, setPapeis] = useState<string[] | null>(null);
  const [docs, setDocs] = useState<Documento[]>([]);
  const [notas, setNotas] = useState<Nota[]>([]);
  const [apuracoes, setApuracoes] = useState<Apuracao[]>([]);
  const [aba, setAba] = useState<Aba | null>(null);

  // Sempre filtra pelo próprio usuário: quem também é admin_notas enxerga tudo pela RLS,
  // e "Minhas notas" tem que continuar mostrando só as dele.
  const recarregar = useCallback(async () => {
    const [p, d, n, a] = await Promise.all([
      supabase.from("perfis").select("*").eq("user_id", uid).single(),
      supabase.from("documentos").select(COLUNAS_DOC).eq("user_id", uid).order("enviado_em", { ascending: false }),
      supabase.from("notas").select("*").eq("user_id", uid).order("data_emissao", { ascending: true }),
      supabase.from("apuracoes").select("*").eq("user_id", uid).order("competencia", { ascending: false }).order("versao", { ascending: false }),
    ]);
    if (p.data) setPerfil(p.data as Perfil);
    if (d.data) setDocs(d.data as Documento[]);
    if (n.data) setNotas(n.data as Nota[]);
    if (a.data) setApuracoes(a.data as Apuracao[]);
  }, [uid]);

  useEffect(() => {
    supabase.rpc("meus_papeis").then(({ data }) => setPapeis((data as string[] | null) ?? []));
    recarregar();
    const t = setInterval(recarregar, 3000);
    return () => clearInterval(t);
  }, [recarregar]);

  if (!perfil || papeis === null) return <div className="centro">Carregando perfil…</div>;
  const adminNotas = papeis.includes("admin_notas"), adminRegras = papeis.includes("admin_regras");
  // admin_valores (Departamento Pessoal): lança os valores e vê quem enviou, sem abrir as notas
  const adminValores = papeis.includes("admin_valores"), lancaValores = adminNotas || adminValores;
  const ehAdmin = adminNotas || adminRegras || adminValores;
  // advogado precisa aceitar o termo; quem é só admin (equipe interna) entra direto nas telas de admin
  if (!perfil.ativo && !ehAdmin) return <Termo perfil={perfil} aoAceitar={recarregar} />;
  const advogado = perfil.ativo;
  const atual: Aba = aba ?? (advogado ? "enviar" : adminNotas ? "todas" : adminValores ? "envios" : "regras");

  const naFila = docs.filter((d) => ["pendente", "processando", "recalcular"].includes(d.status)).length;
  const botao = (a: Aba, texto: React.ReactNode) =>
    <button className={atual === a ? "ativa" : ""} onClick={() => setAba(a)}>{texto}</button>;
  return (
    <div className="pagina">
      <header>
        <div>
          <strong>Apuração CBS</strong>
          <span className="quem">{perfil.nome ?? sessao.user.email}</span>
          {ehAdmin && <span className="papel">{[adminNotas && "admin de notas", adminValores && "valores das notas", adminRegras && "admin de regras"].filter(Boolean).join(" · ")}</span>}
        </div>
        <nav>
          {advogado && botao("enviar", "Enviar notas")}
          {advogado && botao("notas", <>Minhas notas{naFila > 0 && <span className="pilula">{naFila} na fila</span>}</>)}
          {advogado && botao("apuracao", "Apuração do mês")}
          {adminNotas && botao("todas", "Todas as notas")}
          {lancaValores && botao("envios", "Envios do mês")}
          {adminRegras && botao("regras", "Regras de cálculo")}
        </nav>
        <button className="link" onClick={() => supabase.auth.signOut()}>Sair</button>
      </header>
      <main>
        {atual === "enviar" && <Enviar userId={uid} aoEnviar={() => { recarregar(); }} irParaNotas={() => setAba("notas")} />}
        {atual === "notas" && <Notas docs={docs} notas={notas} recarregar={recarregar} />}
        {atual === "apuracao" && <Apuracoes apuracoes={apuracoes} notas={notas} perfil={perfil} recarregar={recarregar} />}
        {atual === "todas" && adminNotas && <TodasNotas />}
        {atual === "envios" && lancaValores && <EnviosDoMes />}
        {atual === "regras" && adminRegras && <TelaRegras />}
      </main>
    </div>
  );
}

// --------------------------------------------------------------------------- termo de adesão

function Termo({ perfil, aoAceitar }: { perfil: Perfil; aoAceitar: () => void }) {
  const [nome, setNome] = useState(perfil.nome ?? "");
  const [oab, setOab] = useState(perfil.oab_numero ?? "");
  const [uf, setUf] = useState(perfil.oab_uf ?? "RS");
  const [aceito, setAceito] = useState(false);
  const [erro, setErro] = useState<string | null>(null);
  const salvar = async (e: React.FormEvent) => {
    e.preventDefault();
    setErro(null);
    const up = await supabase.from("perfis").update({ nome, oab_numero: oab || null, oab_uf: uf || null })
      .eq("user_id", perfil.user_id);
    if (up.error) return setErro(up.error.message);
    const r = await supabase.rpc("aceitar_termo", { p_versao: VERSAO_TERMO });
    if (r.error) return setErro(r.error.message);
    aoAceitar();
  };
  return (
    <div className="centro">
      <form className="cartao termo" onSubmit={salvar}>
        <h2>Antes de começar</h2>
        <p>Confirme seus dados e aceite o termo de adesão. Sem o aceite, o envio de notas fica bloqueado.</p>
        <label>Nome<input value={nome} onChange={(e) => setNome(e.target.value)} required /></label>
        <div className="linha">
          <label>CPF<input value={perfil.cpf ? perfil.cpf.replace(/(\d{3})(\d{3})(\d{3})(\d{2})/, "$1.$2.$3-$4") : "não cadastrado"} disabled /></label>
          <label>OAB nº<input value={oab} onChange={(e) => setOab(e.target.value.replace(/\D/g, ""))} /></label>
          <label>UF<input value={uf} maxLength={2} onChange={(e) => setUf(e.target.value.toUpperCase())} /></label>
        </div>
        <div className="caixa-termo">
          <strong>Termo de adesão (texto provisório — será redigido pelo DPO/jurídico)</strong>
          <p>As notas enviadas são usadas só para conferir a CBS e preparar a apuração mensal. Só você vê as suas notas.
            Os arquivos ficam guardados pelo prazo de retenção definido pelo escritório e depois são eliminados.
            O valor oficial é sempre o da apuração assistida da Receita Federal.</p>
        </div>
        <label className="check"><input type="checkbox" checked={aceito} onChange={(e) => setAceito(e.target.checked)} />
          Li e aceito o termo de adesão</label>
        {erro && <p className="erro">{erro}</p>}
        <button className="primario" disabled={!aceito}>Aceitar e continuar</button>
      </form>
    </div>
  );
}

// --------------------------------------------------------------------------- envio

type Envio = { nome: string; estado: "enviando" | "ok" | "erro"; msg?: string };

async function sha256Hex(buf: ArrayBuffer) {
  const h = await crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(h)).map((b) => b.toString(16).padStart(2, "0")).join("");
}

function Enviar({ userId, aoEnviar, irParaNotas }: { userId: string; aoEnviar: () => void; irParaNotas: () => void }) {
  const [envios, setEnvios] = useState<Envio[]>([]);
  const [arrastando, setArrastando] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  const enviarArquivos = async (files: FileList | File[]) => {
    const lista = Array.from(files);
    setEnvios((e) => [...lista.map((f) => ({ nome: f.name, estado: "enviando" as const })), ...e]);
    const marcar = (nome: string, estado: Envio["estado"], msg?: string) =>
      setEnvios((e) => e.map((x) => (x.nome === nome && x.estado === "enviando" ? { ...x, estado, msg } : x)));

    for (const f of lista) {
      const ext = f.name.toLowerCase().split(".").pop();
      if (ext !== "pdf" && ext !== "xml") { marcar(f.name, "erro", "só arquivos .pdf ou .xml"); continue; }
      if (f.size > LIMITE_BYTES) { marcar(f.name, "erro", "maior que 5 MB"); continue; }
      const buf = await f.arrayBuffer();
      const id = crypto.randomUUID();
      const caminho = `${userId}/${id}.${ext}`;
      // 1) registra o documento (o banco força dono, caminho e status) 2) sobe o arquivo para a pasta do usuário
      const reg = await supabase.from("documentos").insert({ id, sha256: await sha256Hex(buf), tamanho_bytes: f.size,
        caminho_storage: caminho, formato: ext });
      if (reg.error) {
        marcar(f.name, "erro", reg.error.code === "23505" ? "este arquivo já foi enviado" : reg.error.message);
        continue;
      }
      const up = await supabase.storage.from("notas").upload(caminho, f, { contentType: ext === "xml" ? "application/xml" : "application/pdf", upsert: false });
      if (up.error) { marcar(f.name, "erro", up.error.message); continue; }
      guardarNome(id, f.name);
      marcar(f.name, "ok");
    }
    aoEnviar();
  };

  return (
    <section>
      <h2>Enviar notas fiscais (NFS-e)</h2>
      <EnvioDoMes />
      <p className="sub">Envie o PDF (DANFSe) ou o XML de cada nota que você emitiu. O XML é lido com mais precisão.
        Até 5 MB por arquivo, sem senha.</p>
      <div className={"zona" + (arrastando ? " arrastando" : "")}
        onDragOver={(e) => { e.preventDefault(); setArrastando(true); }}
        onDragLeave={() => setArrastando(false)}
        onDrop={(e) => { e.preventDefault(); setArrastando(false); enviarArquivos(e.dataTransfer.files); }}
        onClick={() => input.current?.click()}>
        <div className="zona-icone">⬆</div>
        <div><strong>Arraste os PDFs ou XMLs aqui</strong> ou clique para escolher</div>
        <input ref={input} type="file" accept="application/pdf,.pdf,application/xml,text/xml,.xml" multiple hidden
          onChange={(e) => { if (e.target.files) enviarArquivos(e.target.files); e.target.value = ""; }} />
      </div>
      {envios.length > 0 && (
        <>
          <ul className="envios">
            {envios.map((x, i) => (
              <li key={i} className={x.estado}>
                <span>{x.estado === "enviando" ? "⏳" : x.estado === "ok" ? "✔" : "✖"}</span>
                <span className="arq">{x.nome}</span>
                <span className="msg">{x.estado === "ok" ? "recebido — em conferência" : x.msg}</span>
              </li>
            ))}
          </ul>
          <button className="link" onClick={irParaNotas}>Acompanhar a conferência em “Minhas notas” →</button>
        </>
      )}
    </section>
  );
}

// --------------------------------------------------------------------------- nota do mês: valor e prazo

const dm = (d: string) => d.slice(8, 10) + "/" + d.slice(5, 7);

function EnvioDoMes() {
  const [s, setS] = useState<SituacaoEnvio | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [pedindo, setPedindo] = useState(false);
  const carregar = useCallback(async () => {
    const r = await supabase.rpc("minha_situacao_envio", { p_mes: mesDeTrabalho() });
    if (r.error) setErro(r.error.message); else setS((r.data as SituacaoEnvio[])[0] ?? null);
  }, []);
  useEffect(() => { carregar(); const t = setInterval(carregar, 15000); return () => clearInterval(t); }, [carregar]);
  if (!s) return erro ? <p className="erro">{erro}</p> : null;

  const pedir = async () => {
    setPedindo(true); setErro(null);
    const r = await supabase.rpc("solicitar_revisao_valor", { p_mes: s.mes });
    setPedindo(false);
    if (r.error) setErro(r.error.message); else carregar();
  };
  const rot = ROTULO_ENVIO[s.situacao];
  return (
    <div className={"cartao envio-mes" + (s.valor == null ? " sem-valor" : "")}>
      <div className="envio-topo">
        <h3>Nota de competência {mesBR(s.competencia_esperada)} <span className="mini">· envio em {mesBR(s.mes)}</span></h3>
        <span className={"selo " + rot.classe}>{rot.texto}</span>
      </div>
      <div className="numeros">
        <div><span>Valor da nota a emitir</span><b>{s.valor == null ? "não informado" : brl(s.valor)}</b></div>
        <div><span>Prazo de envio</span><b>{dm(s.abre)} a {dm(s.fecha)}</b></div>
        <div><span>Última nota enviada</span><b>{s.ultimo_envio_em ? dataBR(s.ultimo_envio_em) : "nenhuma"}</b></div>
        <div><span>Competência da última nota</span><b>{s.ultima_competencia ? mesBR(s.ultima_competencia) : "—"}</b></div>
      </div>
      {s.valor == null && !s.solicitacao_em && (
        <p className="aviso">O valor desta nota ainda não foi informado pelo Departamento Pessoal. Peça a revisão antes de emitir a nota.</p>
      )}
      {s.solicitacao_em && <p className="aviso">Revisão do valor pedida em {dataBR(s.solicitacao_em)}. O Departamento Pessoal já foi avisado e responde em até 1 dia útil.</p>}
      {s.outra_competencia > 0 && (
        <p className="aviso">{s.outra_competencia === 1 ? "Uma nota enviada" : `${s.outra_competencia} notas enviadas`} neste mês
          {s.outra_competencia === 1 ? " não é" : " não são"} de competência {mesBR(s.competencia_esperada)}. Confira em "Minhas notas".</p>
      )}
      <p className="mini">A nota é dos serviços de {mesBR(s.competencia_esperada)} e deve ser enviada entre o 1º e o 2º dia útil de {mesBR(s.mes)}.
        Depois do prazo o envio continua aceito, mas fica marcado como fora do prazo.</p>
      {!s.solicitacao_em && (
        <button className={s.valor == null ? "primario" : "link"} disabled={pedindo} onClick={pedir}>
          {s.valor == null ? "Solicitar revisão do valor" : "O valor está errado? Solicitar revisão"}
        </button>
      )}
      {erro && <p className="erro">{erro}</p>}
    </div>
  );
}

// --------------------------------------------------------------------------- notas

function Notas({ docs, notas, recarregar }: { docs: Documento[]; notas: Nota[]; recarregar: () => void }) {
  const porDoc = useMemo(() => new Map(notas.map((n) => [n.documento_id, n])), [notas]);
  const [filtro, setFiltro] = useState<"todas" | "atencao">("todas");
  const [aberto, setAberto] = useState<string | null>(null);
  const docAberto = docs.find((d) => d.id === aberto);
  const linhas = docs.filter((d) => {
    if (filtro === "todas") return true;
    const s = situacao(d, porDoc.get(d.id));
    return s.precisaAtencao && !s.foraDoPeriodo;
  });
  const cont = {
    ok: notas.filter((n) => n.status_conferencia === "ok" && !n.divergencias?.some((x) => x.tipo === "fora_do_periodo")).length,
    div: notas.filter((n) => n.status_conferencia === "divergente").length,
    rev: docs.filter((d) => d.status === "revisao").length,
    rej: docs.filter((d) => d.status === "rejeitado").length,
  };
  return (
    <section>
      <h2>Minhas notas</h2>
      <div className="resumo">
        <div className="kpi ok"><b>{cont.ok}</b>conferidas OK</div>
        <div className="kpi div"><b>{cont.div}</b>com divergência</div>
        <div className="kpi rev"><b>{cont.rev}</b>em revisão</div>
        <div className="kpi rej"><b>{cont.rej}</b>rejeitadas</div>
      </div>
      <div className="filtro">
        <button className={filtro === "todas" ? "ativa" : ""} onClick={() => setFiltro("todas")}>Todas</button>
        <button className={filtro === "atencao" ? "ativa" : ""} onClick={() => setFiltro("atencao")}>Precisam de atenção</button>
      </div>
      {linhas.length === 0 ? <p className="vazio">Nenhuma nota ainda.</p> : (
        <table>
          <thead>
            <tr><th>Arquivo / NFS-e</th><th>Emissão</th><th>Competência</th><th className="num">Base</th>
              <th className="num">CBS na nota</th><th className="num">CBS esperada</th><th>Situação</th><th /></tr>
          </thead>
          <tbody>
            {linhas.map((d) => {
              const n = porDoc.get(d.id);
              const s = situacao(d, n);
              const detalhe = d.motivo ?? n?.divergencias?.map((x) => x.mensagem).join("; ");
              const temArquivo = !["pendente", "processando"].includes(d.status);
              return (
                <tr key={d.id} className={temArquivo ? "clicavel" : ""} onClick={() => temArquivo && setAberto(d.id)}>
                  <td>
                    <div className="arq">{nomeArquivo(d.id) ?? "arquivo enviado"}</div>
                    {n?.numero && <div className="mini">NFS-e nº {n.numero}</div>}
                  </td>
                  <td>{dataBR(n?.data_emissao)}</td>
                  <td>{n?.competencia ? mesBR(n.competencia) : "—"}</td>
                  <td className="num">{brl(n?.base_calculo_cbs)}</td>
                  <td className="num">{brl(n?.valor_cbs_destacado)}</td>
                  <td className="num">{brl(n?.valor_cbs_esperado)}</td>
                  <td>
                    <span className={"selo " + s.classe}>{s.rotulo}</span>
                    {detalhe && <div className="mini detalhe">{detalhe}</div>}
                  </td>
                  <td>{temArquivo && (
                    <button className={"seta" + (s.precisaAtencao && !s.foraDoPeriodo ? " destaque" : "")}
                      title={s.precisaAtencao ? "Ver a nota e o motivo" : "Ver a nota"} aria-label="Ver a nota">›</button>
                  )}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {docAberto && <PainelNota doc={docAberto} nota={porDoc.get(docAberto.id)} modo="advogado"
        aoFechar={() => setAberto(null)} aoCorrigir={recarregar} />}
    </section>
  );
}

// --------------------------------------------------------------------------- apuração

const ROTULO_AP: Record<Apuracao["status"], string> = {
  aberta: "Em aberto (mês corrente)", fechada: "Fechada — aguardando a Receita", conferida: "Conferida com a Receita",
  paga: "Paga", reaberta: "Reaberta (chegou nota nova)",
};

function Apuracoes({ apuracoes, notas, perfil, recarregar }:
  { apuracoes: Apuracao[]; notas: Nota[]; perfil: Perfil; recarregar: () => void }) {
  // só a versão mais recente de cada mês; as anteriores ficam no histórico
  const atuais = useMemo(() => {
    const m = new Map<string, Apuracao>();
    for (const a of apuracoes) if (!m.has(a.competencia)) m.set(a.competencia, a);
    return [...m.values()];
  }, [apuracoes]);
  if (atuais.length === 0) return <section><h2>Apuração do mês</h2><p className="vazio">Ainda não há notas conferidas.</p></section>;
  return (
    <section>
      <h2>Apuração do mês</h2>
      <p className="sub">Valores calculados pelo portal. O valor oficial é sempre o da apuração assistida da Receita (até o dia 15).</p>
      {atuais.map((a) => (
        <CartaoApuracao key={a.id} a={a} perfil={perfil} recarregar={recarregar}
          emRevisao={notas.filter((n) => n.competencia === a.competencia && n.status_conferencia === "revisao").length}
          historico={apuracoes.filter((x) => x.competencia === a.competencia && x.id !== a.id)} />
      ))}
    </section>
  );
}

function CartaoApuracao({ a, perfil, recarregar, emRevisao, historico }:
  { a: Apuracao; perfil: Perfil; recarregar: () => void; emRevisao: number; historico: Apuracao[] }) {
  const [valor, setValor] = useState("");
  const [dataPg, setDataPg] = useState(new Date().toISOString().slice(0, 10));
  const [erro, setErro] = useState<string | null>(null);
  const antes2027 = a.competencia < "2027-01-01";
  const dif = Number(a.total_cbs_destacado) - Number(a.total_cbs_esperado);

  const informar = async () => {
    setErro(null);
    const v = Number(valor.replace(/\./g, "").replace(",", "."));
    if (!isFinite(v) || v < 0) return setErro("valor inválido");
    const r = await supabase.rpc("informar_valor_receita", { p_apuracao_id: a.id, p_valor: v });
    if (r.error) setErro(r.error.message); else { setValor(""); recarregar(); }
  };
  const pagar = async () => {
    setErro(null);
    const r = await supabase.rpc("marcar_paga", { p_apuracao_id: a.id, p_data: dataPg });
    if (r.error) setErro(r.error.message); else recarregar();
  };
  const baixarMemoria = () => {
    const blob = new Blob([JSON.stringify(a.memoria_calculo, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const el = document.createElement("a");
    el.href = url; el.download = `memoria-calculo-${a.competencia.slice(0, 7)}-v${a.versao}.json`; el.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="cartao apuracao">
      <div className="ap-topo">
        <h3>{mesBR(a.competencia)} {a.versao > 1 && <span className="mini">versão {a.versao}</span>}</h3>
        <span className={"selo ap-" + a.status}>{ROTULO_AP[a.status]}</span>
      </div>
      {antes2027 && <p className="aviso">Competência anterior a jan/2027: a CBS ainda não é cobrada, as notas não entram na apuração.</p>}
      <div className="numeros">
        <div><span>Notas na apuração</span><b>{a.qtd_notas}</b></div>
        <div><span>CBS destacada nas notas</span><b>{brl(a.total_cbs_destacado)}</b></div>
        <div><span>CBS esperada (cálculo do portal)</span><b>{brl(a.total_cbs_esperado)}</b></div>
        <div className={Math.abs(dif) > 0.009 ? "alerta" : ""}><span>Diferença nota × esperado</span><b>{brl(dif)}</b></div>
      </div>
      {perfil.nanoempreendedor && <p className="aviso">Perfil nanoempreendedor: não há valor a pagar de CBS.</p>}
      {emRevisao > 0 && <p className="aviso">{emRevisao} nota(s) deste mês em revisão não entram no total até serem corrigidas.</p>}

      {(a.status === "fechada" || a.status === "reaberta") && a.fechada_em && (
        <div className="acao">
          <label>Valor da apuração assistida da Receita
            <input placeholder="0,00" value={valor} onChange={(e) => setValor(e.target.value)} /></label>
          <button className="primario" onClick={informar}>Conferir com a Receita</button>
        </div>
      )}
      {a.status === "aberta" && <p className="mini">O mês fecha automaticamente no dia 1º do mês seguinte. Depois disso você informa o valor da Receita para conferir.</p>}
      {(a.status === "conferida" || a.status === "paga") && (
        <div className={"resultado " + (Math.abs(Number(a.diferenca)) < 0.01 && Math.abs(dif) <= 0.009 ? "bate" : "nao-bate")}>
          Receita: <b>{brl(a.valor_receita_informado)}</b> · Portal: <b>{brl(a.total_cbs_destacado)}</b> ·{" "}
          {Math.abs(Number(a.diferenca)) >= 0.01
            ? <>diferença de <b>{brl(a.diferenca)}</b> — confira as notas antes de pagar</>
            : Math.abs(dif) > 0.009
              ? <>✔ a Receita bate com as notas, mas as notas destacaram <b>{brl(dif)}</b> a mais do que o esperado — veja as divergentes em “Minhas notas”</>
              : "✔ os valores batem"}
        </div>
      )}
      {a.status === "conferida" && (
        <div className="acao">
          <label>Data do pagamento<input type="date" value={dataPg} onChange={(e) => setDataPg(e.target.value)} /></label>
          <button onClick={pagar}>Marcar como paga</button>
        </div>
      )}
      {a.status === "paga" && <p className="mini">Paga em {dataBR(a.paga_em)}.</p>}
      {erro && <p className="erro">{erro}</p>}
      <div className="rodape-ap">
        {a.memoria_calculo != null && <button className="link" onClick={baixarMemoria}>Baixar memória de cálculo</button>}
        {a.memoria_hash && <span className="mini" title="sha256 da memória de cálculo">hash {a.memoria_hash.slice(0, 12)}…</span>}
        {historico.length > 0 && <span className="mini">{historico.length} versão(ões) anterior(es) preservada(s)</span>}
      </div>
    </div>
  );
}
