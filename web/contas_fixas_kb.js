/* Contas Fixas KB: a mesma tela da Contas Fixas, só a lista vira kanban.
 *
 * Carregado depois de contas_fixas2.js. Troca apenas pintarLista(): topo,
 * cards das faturas, composição, cadastro, detalhes e vínculos são os da tela
 * original. Os cards usam os mesmos data-atributos da tabela (data-detalhe,
 * data-menu, data-pago, data-abre-desc, data-bruto, data-sel...), então os
 * handlers de #lista continuam valendo sem mudança.
 *
 * Colunas: Pendente (entra nos cálculos e não foi paga), Paga e Informativa.
 */

const MESES_KB = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];

function prazoKb(i) {
  if (!i.incluidaCalculos) return { texto: "informativa", classe: "" };
  if (i.pago) {
    const data = i.transacao?.data;
    return { texto: data ? `pago em ${fmtData(data).slice(0, 5)}` : "marcado como pago", classe: "" };
  }
  if (!i.diaVencimento) return { texto: "", classe: "" };
  const hoje = new Date();
  const mesHoje = `${hoje.getFullYear()}-${String(hoje.getMonth() + 1).padStart(2, "0")}`;
  if (MES < mesHoje) return { texto: "não paga no mês", classe: "atraso" };
  if (MES > mesHoje) return { texto: `vence dia ${i.diaVencimento}`, classe: "" };
  const dif = hoje.getDate() - i.diaVencimento;
  if (dif > 0) return { texto: `venceu há ${dif} ${dif === 1 ? "dia" : "dias"}`, classe: "atraso" };
  if (dif === 0) return { texto: "vence hoje", classe: "hoje" };
  return { texto: `vence dia ${i.diaVencimento}`, classe: "" };
}

function cardKb(i) {
  const aberta = ABERTAS.has(i.id);
  const qtd = (i.descontos || []).length;
  const estado = i.incluidaCalculos ? (i.pago ? "pago" : "pendente") : "informativa";
  const prazo = prazoKb(i);
  const deOnde = { transacao: "pago segundo o extrato", manual: "decidido à mão",
                   pendente: "nenhuma transação casou ainda" }[i.origemPago] || "";
  const tituloSelo = i.incluidaCalculos
    ? `${i.pago ? "Pago" : "Pendente"} · ${deOnde} — clique para forçar o contrário, de novo para voltar ao automático`
    : "Informativa: visível apenas nos gastos da empresa";
  const recibo = aberta ? `
      <div class="kb-recibo">
        <span>Valor pago</span>
        <label class="dinheiro-input kb-bruto" title="Valor bruto do mês">
          <span>R$</span><input class="bruto ${i.origemValor === "manual" ? "" : "auto"}" type="text" inputmode="decimal"
            data-bruto="${esc(i.id)}" value="${fmtValor(i.valor)}" aria-label="Valor bruto" /></label>
        ${(i.descontos || []).map(d => `
          <span class="kb-dnome">${esc(d.descricao)}${d.formaNome ? ` <small>${esc(d.formaNome)}</small>` : ""}</span>
          <span class="kb-dval"><label class="dinheiro-input" title="Valor do subdesconto"><span>−R$</span><input type="text" inputmode="decimal"
              data-desc-campo="valor" data-desc="${esc(d.id)}" value="${fmtValor(d.valor)}" aria-label="Valor de ${esc(d.descricao)}" /></label>
            <button class="icone kb-tira" data-tira-desc="${esc(d.id)}" title="Remover subdesconto" aria-label="Remover ${esc(d.descricao)}">×</button></span>`).join("")}
        <span class="tot">Líquido</span><b class="tot">R$ ${fmtValor(i.liquido)}</b>
        <button class="kb-add" data-novo-desc="${esc(i.id)}">+ Adicionar subdesconto</button>
      </div>` : "";
  return `
    <div class="kb-card ${estado} ${aberta ? "aberto" : ""}" data-fixa="${esc(i.id)}" draggable="true">
      <div class="kb-head">
        <span class="kb-sel"><input type="checkbox" data-sel="${esc(i.id)}" ${SELECIONADAS.has(i.id) ? "checked" : ""}
          aria-label="Selecionar ${esc(i.nome)}" title="Selecionar" /></span>
        <span class="kb-nome" title="${esc(nomeLegivel(i.nome))}">${esc(nomeLegivel(i.nome))}</span>
        <span class="kb-acoes">
          <button class="icone" data-detalhe="${esc(i.id)}" aria-label="Mais informações" title="Mais informações">${icone("info", 15)}</button>
          <button class="icone" data-menu="${esc(i.id)}" data-abre-pop aria-label="Ações" title="Ações">${icone("mais", 16)}</button>
        </span>
        <button class="selo-pago ${estado}" ${i.incluidaCalculos ? `data-pago="${esc(i.id)}"` : "disabled"}
          aria-label="${i.incluidaCalculos ? (i.pago ? "Pago" : "Pendente") : "Informativa"}" title="${esc(tituloSelo)}">
          ${icone(i.incluidaCalculos ? (i.pago ? "check" : "alerta") : "traco", 14)}</button>
      </div>
      <div class="kb-meta">
        <select class="kb-forma tag-forma ${i.origemForma === "manual" ? "" : "herdada"}" data-forma="${esc(i.id)}"
                style="--cor:${esc(corForma(i.forma))}" title="Forma de pagamento">
          ${opcoesForma(i.origemForma === "manual" ? i.formaReferencia || i.forma : "",
                        { auto: i.origemForma === "manual" ? "Padrão" : (i.formaNome || "Padrão") })}
        </select>
        ${prazo.texto ? `<span class="kb-prazo ${prazo.classe}">${prazo.texto}</span>` : ""}
      </div>
      <div class="kb-fim">
        <span class="kb-val">R$ ${fmtValor(i.liquido)}</span>
        ${qtd || aberta ? `<button class="kb-desc ${aberta ? "on" : ""}" data-abre-desc="${esc(i.id)}" aria-expanded="${aberta}">
            ${qtd ? `${qtd} ${qtd === 1 ? "desconto" : "descontos"}` : "descontos"}${icone("seta_direita", 12)}</button>` : ""}
        <button class="kb-tag" data-tag="${esc(i.id)}" data-abre-pop title="Trocar a tag">${esc(String(i.tag || "").replace(/^Contas\s+/i, ""))}</button>
      </div>
      ${recibo}
    </div>`;
}

function pintarKanban() {
  const atrasoDe = i => (prazoKb(i).classe ? 1 : 0);
  const pend = ITENS.filter(i => i.incluidaCalculos && !i.pago)
    .sort((a, b) => atrasoDe(b) - atrasoDe(a) || (a.diaVencimento || 99) - (b.diaVencimento || 99));
  const pagas = ITENS.filter(i => i.incluidaCalculos && i.pago)
    .sort((a, b) => String(a.transacao?.data || "").localeCompare(String(b.transacao?.data || "")) || (a.diaVencimento || 99) - (b.diaVencimento || 99));
  const info = ITENS.filter(i => !i.incluidaCalculos);
  const coluna = (titulo, cor, itens, chave) => `
    <section class="kb-col" data-col="${chave}">
      <header class="kb-colh"><i style="background:${cor}"></i><b>${titulo}</b><span class="n">${itens.length}</span>
        <span class="tot">R$ ${fmtValor(itens.reduce((a, i) => a + Number(i.liquido || 0), 0))}</span></header>
      <div class="kb-cards">${itens.map(cardKb).join("") || `<div class="kb-vazio">Nada aqui</div>`}</div>
    </section>`;
  el("lista").innerHTML = ITENS.length ? `<div class="kb-board">
      ${coluna("Pendente", "var(--laranja)", pend, "pendente")}${coluna("Paga", "var(--verde)", pagas, "paga")}${coluna("Informativa", "var(--text-3)", info, "informativa")}
    </div>` : "";
}


/* ------------------------------------------------ arrastar entre colunas
 * Paga / Pendente: decide o "pago" do mês (o mesmo que clicar no selo).
 * Informativa: tira a conta dos cálculos no cadastro (o mesmo que desligar
 * "Entra nos cálculos" no editar); sair dela liga de novo.
 * Soltar onde o automático já concorda volta o pago ao automático. */
function colunaDe(i) { return !i.incluidaCalculos ? "informativa" : i.pago ? "paga" : "pendente"; }

async function salvarIncluirKb(item, incluir) {
  await pedir(`/fixas/${encodeURIComponent(item.id)}`, "PUT", {
    nome: item.nome, tag: item.tag, valorPrevisto: item.valorPrevisto,
    diaVencimento: item.diaVencimento, categoriaId: item.categoria?.id || null,
    termos: item.termos ?? (item.termo ? [item.termo] : []), condicoes: item.condicoes,
    contaId: item.contaId, forma: item.formaPadraoReferencia || item.formaPadrao,
    incluirCalculos: incluir, desde: item.desde, ate: item.ate,
  });
}

async function moverKb(id, destino) {
  const item = acharItem(id);
  if (!item || colunaDe(item) === destino) return;
  try {
    if (destino === "informativa") {
      if (!window.confirm(`“${nomeLegivel(item.nome)}” deixa de entrar nos cálculos (no cadastro, deste mês em diante). Continuar?`)) return;
      await salvarIncluirKb(item, false);
      return await carregar();
    }
    const querPago = destino === "paga";
    if (!item.incluidaCalculos) await salvarIncluirKb(item, true);
    // Se o extrato já diz isso, basta voltar ao automático.
    const automatico = item.origemPago === "manual" ? null : item.pago;
    const pago = automatico === querPago ? null : querPago;
    await pedir(`/fixas/${encodeURIComponent(item.id)}/mes?month=${encodeURIComponent(MES)}`, "PUT", { pago });
    await carregar();
  } catch (err) { setEstado("estado", err.message, "erro"); carregar(); }
}

(function ligarArrastoKb() {
  const lista = el("lista");
  let arrastando = null;
  lista.addEventListener("dragstart", e => {
    const card = e.target.closest?.(".kb-card");
    // Campo de texto/select dentro do card não inicia arrasto.
    if (!card || e.target.closest("input, select, button")) return;
    arrastando = card.dataset.fixa;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", arrastando);
    requestAnimationFrame(() => card.classList.add("arrastando"));
  });
  lista.addEventListener("dragend", () => {
    lista.querySelectorAll(".arrastando, .kb-alvo").forEach(x => x.classList.remove("arrastando", "kb-alvo"));
    arrastando = null;
  });
  lista.addEventListener("dragover", e => {
    const col = e.target.closest(".kb-col");
    if (!col || !arrastando) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    lista.querySelectorAll(".kb-alvo").forEach(x => x !== col && x.classList.remove("kb-alvo"));
    col.classList.add("kb-alvo");
  });
  lista.addEventListener("dragleave", e => {
    const col = e.target.closest(".kb-col");
    if (col && !col.contains(e.relatedTarget)) col.classList.remove("kb-alvo");
  });
  lista.addEventListener("drop", e => {
    const col = e.target.closest(".kb-col");
    if (!col || !arrastando) return;
    e.preventDefault();
    const id = arrastando;
    col.classList.remove("kb-alvo");
    // Enquanto grava, o card fica esmaecido no lugar; depois desliza de uma vez.
    lista.querySelector(`.kb-card[data-fixa="${CSS.escape(id)}"]`)?.classList.add("kb-indo");
    moverKb(id, col.dataset.col);
  });
})();


/* ------------------------------------------------ movimento
 * FLIP: antes de repintar guarda onde cada card estava; depois anima cada um
 * da posição antiga para a nova. Mudar de coluna, abrir o recibo (os de baixo
 * descem) ou reordenar viram deslizes, não saltos. Primeira pintura: entrada
 * escalonada curta. Com "reduzir movimento", só troca de opacidade.
 */
const REDUZ_KB = matchMedia("(prefers-reduced-motion: reduce)");
const EASE_KB = "cubic-bezier(.25, .8, .25, 1)";
// Durações do kanban: mais calmas que o padrão da casa, porque o olho precisa
// acompanhar o card atravessando a tela.
const MOV_KB = { troca: 520, desliza: 340, entra: 320 };
let JA_PINTOU_KB = false;

function pintarLista() {
  const antes = new Map([...document.querySelectorAll("#lista .kb-card")]
    .map(c => [c.dataset.fixa, { r: c.getBoundingClientRect(), col: c.closest(".kb-col")?.dataset.col }]));
  if (MODO_LISTA_KB === "lista") {
    // Modo lista: a tabela da tela original, com a mesma entrada do kanban.
    el("lista").innerHTML = ITENS.map(linha).join("");
    if (!JA_PINTOU_KB) {
      JA_PINTOU_KB = true;
      document.querySelectorAll("#lista .fixa").forEach((linhaEl, n) => linhaEl.animate(
        REDUZ_KB.matches ? [{ opacity: 0 }, { opacity: 1 }]
                         : [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],
        { duration: MOV_KB.entra, delay: Math.min(n, 12) * 30, easing: EASE_KB, fill: "backwards" }));
    }
    return;
  }
  pintarKanban();
  const cards = [...document.querySelectorAll("#lista .kb-card")];
  if (!JA_PINTOU_KB) {
    JA_PINTOU_KB = true;
    cards.forEach((c, n) => c.animate(
      REDUZ_KB.matches ? [{ opacity: 0 }, { opacity: 1 }]
                       : [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],
      { duration: MOV_KB.entra, delay: Math.min(n, 10) * 30, easing: EASE_KB, fill: "backwards" }));
    return;
  }
  for (const c of cards) {
    const a = antes.get(c.dataset.fixa);
    if (!a) {
      c.animate([{ opacity: 0, transform: REDUZ_KB.matches ? "none" : "scale(.97)" }, { opacity: 1, transform: "none" }],
                { duration: MOV_KB.entra, easing: EASE_KB });
      continue;
    }
    const r = c.getBoundingClientRect();
    const dx = a.r.left - r.left, dy = a.r.top - r.top;
    const mudouColuna = a.col !== c.closest(".kb-col")?.dataset.col;
    if (mudouColuna) c.classList.add("kb-pousou");
    if ((dx || dy) && !REDUZ_KB.matches) {
      c.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }],
                { duration: mudouColuna ? MOV_KB.troca : MOV_KB.desliza, easing: EASE_KB });
    }
  }
}

/* Abrir/fechar o recibo também passa pelo FLIP (alternarDescontos repinta). */


/* ------------------------------------------------ chave Kanban | Lista
 * A escolha fica guardada neste navegador (só conveniência: sem ela, abre em
 * kanban). */
let MODO_LISTA_KB = "kanban";
try { if (localStorage.getItem("fixasKb:modo") === "lista") MODO_LISTA_KB = "lista"; } catch { /* sem storage */ }

function aplicarModoKb() {
  document.body.classList.toggle("modo-kanban", MODO_LISTA_KB === "kanban");
  document.querySelectorAll("[data-modo-kb]").forEach(b => {
    const ativo = b.dataset.modoKb === MODO_LISTA_KB;
    b.classList.toggle("ativo", ativo);
    b.setAttribute("aria-pressed", String(ativo));
  });
}

(function montarChaveKb() {
  // No topo, à esquerda do mês, junto dos outros controles da tela.
  const filtros = document.querySelector(".topo-filtros");
  if (!filtros) return;
  const barra = document.createElement("span");
  barra.className = "segmentado kb-modo";
  barra.setAttribute("role", "group");
  barra.setAttribute("aria-label", "Modo de exibição");
  barra.innerHTML = `
      <button type="button" data-modo-kb="kanban" title="Kanban" aria-label="Kanban">${icone("kanban", 16)}</button>
      <button type="button" data-modo-kb="lista" title="Lista" aria-label="Lista">${icone("lista", 16)}</button>`;
  filtros.prepend(barra);
  // Ordem: Kanban/Lista, Atual/Previsto e por último o mês.
  const modoValores = el("modoValores");
  if (modoValores) barra.after(modoValores);
  barra.addEventListener("click", e => {
    const b = e.target.closest("[data-modo-kb]");
    if (!b || b.dataset.modoKb === MODO_LISTA_KB) return;
    MODO_LISTA_KB = b.dataset.modoKb;
    try { localStorage.setItem("fixasKb:modo", MODO_LISTA_KB); } catch { /* sem storage */ }
    aplicarModoKb();
    JA_PINTOU_KB = false;          // a troca de modo entra com a animação de chegada
    if (ITENS) pintarLista();
    atualizarLote();
  });
  aplicarModoKb();
})();
