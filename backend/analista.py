"""Consultas do analista financeiro (usadas pelo servidor MCP).

Tudo aqui é leitura. A base é a cópia materializada do extrato
(extrato_efetivo_cache), já com regras, ajustes manuais e competência de
fatura aplicados -- os mesmos números das telas.

Convenções:
- valor: negativo = saiu dinheiro, positivo = entrou (igual às telas).
- mês: no modo "fatura" (padrão) compra no cartão conta no mês da fatura; no
  modo "compra" conta no mês da própria data. Conta corrente é igual nos dois.
- Só contas ativas (reconexões no Pluggy duplicam contas antigas) e só o que
  está nos cálculos, a não ser que se peça incluir_fora.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from datetime import date
from typing import Any

import banco as fin
import extrato_camada as cam
import pluggy_extrato as px

MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
_MES = re.compile(r"^\d{4}-\d{2}$")


# ----------------------------------------------------------------- base

def _mes_ok(mes: str | None, padrao: str | None = None) -> str:
    mes = (mes or "").strip()
    if _MES.match(mes):
        return mes
    if padrao:
        return padrao
    return date.today().strftime("%Y-%m")


def somar_meses(mes: str, n: int) -> str:
    a, m = int(mes[:4]), int(mes[5:7]) - 1 + n
    return f"{a + m // 12:04d}-{m % 12 + 1:02d}"


def meses_entre(de: str, ate: str) -> list[str]:
    saida, m = [], de
    while m <= ate and len(saida) < 240:
        saida.append(m)
        m = somar_meses(m, 1)
    return saida


def _r(v: float) -> float:
    return round(float(v or 0), 2)


def carregar(modo: str = "fatura", incluir_fora: bool = False) -> list[dict[str, Any]]:
    """Transações efetivas das contas ativas, já com nomes de categoria e conta."""
    fin.ensure_database()
    with cam.conectar() as conn:
        cam.garantir_camada(conn)
        px.garantir_tabelas(conn)
        cam.garantir_extrato_materializado(conn)
        ativas = px.contas_ativas(conn)
        apelidos = px.mapa_apelidos(conn, ativas)
        tipos = {r["conta_id"]: r["tipo"] for r in conn.execute("SELECT conta_id, tipo FROM pluggy_contas")}
        cats = {r["id"]: (r["nome"], r["pai_id"]) for r in conn.execute(
            "SELECT id, nome, pai_id FROM extrato_categorias")}
        linhas = conn.execute(
            "SELECT transacao_id, conta_id, data, mes_ref, competencia_fatura, descricao, valor, tipo, "
            "       status, categoria_id, incluida, motivo_exclusao, parcela_numero, parcela_total, "
            "       entrada_considerada, competencia_entrada "
            "  FROM extrato_efetivo_cache").fetchall()
    saida = []
    for l in linhas:
        if l["conta_id"] not in ativas:
            continue
        if not l["incluida"] and not incluir_fora:
            continue
        nome_cat, pai = cats.get(l["categoria_id"], ("Sem categoria", None))
        cartao = tipos.get(l["conta_id"]) == "CREDIT"
        valor = -abs(l["valor"] or 0) if l["tipo"] == "DEBIT" else abs(l["valor"] or 0)
        saida.append({
            "id": l["transacao_id"],
            "data": (l["data"] or "")[:10],
            "mes": (l["competencia_fatura"] if modo != "compra" and l["competencia_fatura"] else l["mes_ref"]),
            "descricao": l["descricao"],
            "valor": _r(valor),
            "categoria": nome_cat,
            "grupo": cats.get(pai, (nome_cat, None))[0] if pai else nome_cat,
            "conta": apelidos.get(l["conta_id"], l["conta_id"]),
            "meio": "cartao" if cartao else "conta",
            "parcela": f'{l["parcela_numero"]}/{l["parcela_total"]}' if (l["parcela_total"] or 0) > 1 else "",
            "pendente": l["status"] == "PENDING",
            "nosCalculos": bool(l["incluida"]),
            "motivoFora": l["motivo_exclusao"] or "",
            "entradaReconhecida": bool(l["entrada_considerada"]),
            "mesEntrada": l["competencia_entrada"] or "",
        })
    return saida


def _sem_acento(t: str) -> str:
    return cam.normalizar(t)


def filtrar(linhas, de=None, ate=None, meio="todos", categoria="", conta="", texto="",
            tipo="", valor_min=None, valor_max=None):
    cat = _sem_acento(categoria) if categoria else ""
    cont = _sem_acento(conta) if conta else ""
    txt = _sem_acento(texto) if texto else ""
    for t in linhas:
        if de and t["mes"] < de:
            continue
        if ate and t["mes"] > ate:
            continue
        if meio in ("cartao", "conta") and t["meio"] != meio:
            continue
        if cat and cat not in _sem_acento(t["categoria"]) and cat not in _sem_acento(t["grupo"]):
            continue
        if cont and cont not in _sem_acento(t["conta"]):
            continue
        if txt and txt not in _sem_acento(t["descricao"]):
            continue
        if tipo == "gasto" and t["valor"] >= 0:
            continue
        if tipo == "entrada" and t["valor"] <= 0:
            continue
        if valor_min is not None and abs(t["valor"]) < float(valor_min):
            continue
        if valor_max is not None and abs(t["valor"]) > float(valor_max):
            continue
        yield t


def renda(linhas, de: str, ate: str) -> float:
    """Entradas como nas telas: só os créditos reconhecidos pelas regras de
    entrada, no mês de competência da entrada (salário do dia 30 conta no mês
    seguinte, se a regra mandar)."""
    return sum(t["valor"] for t in linhas if t["entradaReconhecida"] and de <= t["mesEntrada"] <= ate)


def _chave(t: dict, agrupar: str) -> str:
    return {"subcategoria": t["categoria"], "conta": t["conta"], "descricao": t["descricao"],
            "meio": t["meio"]}.get(agrupar, t["grupo"])


def _gasto(t: dict) -> float:
    """Gasto positivo (estorno no mesmo grupo abate)."""
    return -t["valor"]


# ----------------------------------------------------------------- ferramentas

def resumo_mes(mes: str = "", modo: str = "fatura") -> dict[str, Any]:
    mes = _mes_ok(mes)
    todas = carregar(modo)
    do_mes = list(filtrar(todas, mes, mes))
    gastos = [t for t in do_mes if t["valor"] < 0]
    entradas = [t for t in do_mes if t["valor"] > 0]

    def total_mes(m):
        ts = list(filtrar(todas, m, m))
        return (sum(-t["valor"] for t in ts if t["valor"] < 0), renda(todas, m, m))

    anterior = somar_meses(mes, -1)
    g_ant, e_ant = total_mes(anterior)
    ult6 = [total_mes(somar_meses(mes, -i))[0] for i in range(1, 7)]
    media6 = sum(ult6) / 6
    por_grupo = defaultdict(float)
    for t in do_mes:
        por_grupo[t["grupo"]] += _gasto(t)
    por_meio = defaultdict(float)
    for t in gastos:
        por_meio[t["meio"]] += -t["valor"]
    total_g = sum(-t["valor"] for t in gastos)
    total_e = renda(todas, mes, mes)
    outros = sum(t["valor"] for t in entradas if not t["entradaReconhecida"])
    return {
        "mes": mes, "modo": modo,
        "gastos": _r(total_g), "entradas": _r(total_e), "resultado": _r(total_e - total_g),
        "outrosCreditos": _r(outros),
        "nota": "gastos = saídas brutas; entradas = renda reconhecida pelas regras de entrada "
                "(mesmos números da tela Transações). outrosCreditos = estornos, reembolsos e créditos não reconhecidos.",
        "quantidadeTransacoes": len(do_mes),
        "gastosPorMeio": {k: _r(v) for k, v in por_meio.items()},
        "mesAnterior": {"mes": anterior, "gastos": _r(g_ant), "entradas": _r(e_ant),
                        "variacaoGastos": _r(total_g - g_ant)},
        "mediaGastos6Meses": _r(media6),
        "maioresCategorias": [{"categoria": k, "gasto": _r(v)} for k, v in
                              sorted(por_grupo.items(), key=lambda x: -x[1]) if v > 0][:12],
        "maioresGastos": [{k: t[k] for k in ("data", "descricao", "valor", "categoria", "conta", "parcela")}
                          for t in sorted(gastos, key=lambda t: t["valor"])[:8]],
        "observacao": "Fatura ainda aberta pode ganhar lançamentos; parcelas futuras projetadas não entram aqui (veja a ferramenta faturas).",
    }


def comparar_periodos(a: str, b: str, ate_a: str = "", ate_b: str = "", meio: str = "todos",
                      agrupar: str = "categoria", modo: str = "fatura", categoria: str = "") -> dict[str, Any]:
    a, b = _mes_ok(a), _mes_ok(b)
    ate_a, ate_b = _mes_ok(ate_a, a), _mes_ok(ate_b, b)
    todas = carregar(modo)
    soma = defaultdict(lambda: [0.0, 0.0, 0, 0])
    for i, (de, ate) in enumerate(((a, ate_a), (b, ate_b))):
        for t in filtrar(todas, de, ate, meio, categoria):
            soma[_chave(t, agrupar)][i] += _gasto(t)
            soma[_chave(t, agrupar)][2 + i] += 1
    linhas = [{"grupo": k, "periodoA": _r(v[0]), "periodoB": _r(v[1]), "diferenca": _r(v[1] - v[0]),
               "variacaoPct": (round(100 * (v[1] - v[0]) / v[0], 1) if v[0] > 0 else None),
               "qtdA": v[2], "qtdB": v[3]} for k, v in soma.items()]
    linhas = [l for l in linhas if l["periodoA"] > 0 or l["periodoB"] > 0]
    linhas.sort(key=lambda l: -l["diferenca"])
    ta, tb = sum(l["periodoA"] for l in linhas), sum(l["periodoB"] for l in linhas)
    return {"periodoA": f"{a}..{ate_a}", "periodoB": f"{b}..{ate_b}", "meio": meio, "agrupadoPor": agrupar,
            "modo": modo, "totalA": _r(ta), "totalB": _r(tb), "diferenca": _r(tb - ta),
            "nota": "Gasto líquido (estornos abatem). diferenca > 0 = gastou mais no período B.",
            "grupos": linhas}


def serie_mensal(de: str = "", ate: str = "", meio: str = "todos", categoria: str = "", texto: str = "",
                 conta: str = "", modo: str = "fatura") -> dict[str, Any]:
    ate = _mes_ok(ate)
    de = _mes_ok(de, somar_meses(ate, -11))
    todas = carregar(modo)
    por = {m: [0.0, 0.0, 0] for m in meses_entre(de, ate)}
    filtrado = bool(categoria or conta or texto or meio != "todos")
    for t in filtrar(todas, de, ate, meio, categoria, conta, texto):
        if t["mes"] not in por:
            continue
        if t["valor"] < 0:
            por[t["mes"]][0] += -t["valor"]
        elif filtrado:
            por[t["mes"]][1] += t["valor"]
        por[t["mes"]][2] += 1
    if not filtrado:
        # Sem filtro, "entradas" é a renda, como nas telas.
        for m in por:
            por[m][1] = renda(todas, m, m)
    serie = [{"mes": m, "gastos": _r(v[0]), "entradas": _r(v[1]), "resultado": _r(v[1] - v[0]), "qtd": v[2]}
             for m, v in por.items()]
    gs = [s["gastos"] for s in serie]
    return {"de": de, "ate": ate, "meio": meio, "categoria": categoria or None, "texto": texto or None,
            "modo": modo, "serie": serie,
            "mediaGastos": _r(sum(gs) / len(gs)) if gs else 0,
            "maiorMes": max(serie, key=lambda s: s["gastos"])["mes"] if serie else None,
            "menorMes": min(serie, key=lambda s: s["gastos"])["mes"] if serie else None}


def buscar_transacoes(texto: str = "", de: str = "", ate: str = "", categoria: str = "", meio: str = "todos",
                      conta: str = "", tipo: str = "", valor_min: float | None = None,
                      valor_max: float | None = None, incluir_fora: bool = False, ordem: str = "data",
                      limite: int = 50, modo: str = "fatura") -> dict[str, Any]:
    de = _mes_ok(de, "0000-01") if de else None
    ate = _mes_ok(ate, "9999-12") if ate else None
    achadas = list(filtrar(carregar(modo, incluir_fora), de, ate, meio, categoria, conta, texto, tipo,
                           valor_min, valor_max))
    if ordem == "valor":
        achadas.sort(key=lambda t: -abs(t["valor"]))
    else:
        achadas.sort(key=lambda t: t["data"], reverse=True)
    limite = max(1, min(int(limite or 50), 500))
    gastos = sum(-t["valor"] for t in achadas if t["valor"] < 0)
    entradas = sum(t["valor"] for t in achadas if t["valor"] > 0)
    return {"total": len(achadas), "somaGastos": _r(gastos), "somaEntradas": _r(entradas),
            "mostrando": min(limite, len(achadas)), "transacoes": achadas[:limite]}


def faturas(ano: int | None = None) -> dict[str, Any]:
    ano = int(ano or date.today().year)
    p = px.cartoes_payload(ano)
    nomes = {c["id"]: c["nome"] for c in p["cartoes"]}
    cartoes = []
    for cid, valores in p["valores"].items():
        if not any(valores):
            continue
        origens = p["origens"].get(cid, [])
        cartoes.append({"cartao": nomes.get(cid, cid), "meses": [
            {"mes": f"{ano}-{i + 1:02d}", "valor": _r(v), "situacao": (origens[i] if i < len(origens) else "")}
            for i, v in enumerate(valores) if v]})
    return {"ano": ano, "totalPorMes": [{"mes": f"{ano}-{i + 1:02d}", "valor": _r(v)}
                                         for i, v in enumerate(p["totalMes"])],
            "totalAno": _r(p["totalAno"]), "cartoes": cartoes,
            "legendaSituacao": "oficial = fatura fechada pelo banco; aberta/aberta_projecao = em aberto (inclui parcelas e recorrências previstas); prevista = só projeção"}


def contas_fixas(mes: str = "") -> dict[str, Any]:
    import fixas
    mes = _mes_ok(mes)
    p = fixas.mes_payload(mes)
    itens = [{"nome": i["nome"], "valorPrevisto": i["valorPrevisto"], "valor": i["valor"], "liquido": i["liquido"],
              "pago": i["pago"], "vencimento": i["diaVencimento"], "forma": i.get("formaNome"),
              "categoria": (i.get("categoria") or {}).get("nome"),
              "pagoEm": (i.get("transacao") or {}).get("data"),
              "entraNosCalculos": i["incluidaCalculos"]} for i in p["itens"]]
    return {"mes": mes, "contas": itens, "resumo": p.get("resumo")}


def entradas(mes: str = "") -> dict[str, Any]:
    mes = _mes_ok(mes)
    p = cam.entradas_payload(mes)
    return {"mes": mes, "total": p["total"], "valorEsperado": p.get("valorEsperado"),
            "porRegra": [{"fonte": r["nome"], "noMes": r.get("totalMes"), "ativa": r["ativo"]} for r in p["regras"]],
            "creditos": p["transacoes"],
            "creditosNaoReconhecidos": p["naoReconhecidas"][:30]}


def categorias() -> dict[str, Any]:
    p = cam.categorias_payload()
    arvore: dict[str, list[str]] = {}
    for c in p["categorias"]:
        if c.get("paiId"):
            arvore.setdefault(c.get("paiNome") or "?", []).append(c["nome"])
        else:
            arvore.setdefault(c["nome"], [])
    return {"categorias": arvore}


# ----------------------------------------------------------------- SQL livre

ESQUEMA = """Tabelas úteis (SQLite):
- extrato_efetivo_cache: transacao_id, conta_id, data, mes_ref (mês da compra), competencia_fatura
  (mês da fatura; para conta corrente = mes_ref), descricao, valor (sinal do banco; use
  CASE WHEN tipo='DEBIT' THEN -ABS(valor) ELSE ABS(valor) END), tipo (DEBIT/CREDIT), status,
  categoria_id, incluida (1 = entra nos cálculos), motivo_exclusao, parcela_numero, parcela_total,
  entrada_considerada, competencia_entrada.
- extrato_categorias: id, nome, pai_id, cor.
- pluggy_contas: conta_id, tipo (BANK/CREDIT), subtipo, nome, numero, saldo, limite_credito,
  limite_disponivel, fechamento, vencimento.
- fixas_contas / fixas_mes: contas fixas cadastradas e o estado de cada mês.
- extrato_regras / extrato_regra_termos: regras de categorização.
Atenção: pluggy_contas pode ter contas antigas duplicadas de reconexões; prefira as ferramentas
prontas para totais, e use SQL para perguntas que elas não cobrem."""

_PROIBIDO = re.compile(r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex)\b", re.I)


def consulta_sql(sql: str, limite: int = 200) -> dict[str, Any]:
    sql = (sql or "").strip().rstrip(";")
    if not re.match(r"^(select|with)\b", sql, re.I) or ";" in sql or _PROIBIDO.search(sql):
        raise ValueError("Só uma consulta SELECT (ou WITH ... SELECT), sem ';' e sem comandos de escrita.")
    uri = f"file:{fin.DATABASE_PATH.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = 1")
        conn.create_function("norm", 1, cam.normalizar, deterministic=True)

        def autorizar(acao, *_):
            # Só leitura: SELECT, READ, FUNCTION e afins.
            return sqlite3.SQLITE_OK if acao in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
                                                 sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE) else sqlite3.SQLITE_DENY
        conn.set_authorizer(autorizar)
        cur = conn.execute(sql)
        colunas = [d[0] for d in cur.description or []]
        limite = max(1, min(int(limite or 200), 1000))
        linhas = cur.fetchmany(limite + 1)
    finally:
        conn.close()
    return {"colunas": colunas, "linhas": [list(l) for l in linhas[:limite]],
            "truncado": len(linhas) > limite}
