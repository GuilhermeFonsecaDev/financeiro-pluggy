"""Camada de leitura das tabelas pluggy_* para a tela de extrato.

Somente leitura -- quem grava e o importar_pluggy.py.

Convencao de sinal
------------------
O campo "valor" vem da Pluggy com sinais que se invertem conforme o tipo de
conta: na conta corrente uma saida e negativa, no cartao uma compra e positiva.
Somar "valor" direto mistura as duas coisas.

O sinal confiavel e o campo "tipo": DEBIT e sempre saida (compra no cartao ou
debito na conta), CREDIT e sempre entrada (recebimento ou estorno). Por isso
todo agregado aqui usa "valor_normalizado": negativo = saiu, positivo = entrou.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime
from typing import Any

import extrato_camada as cam

import banco as fin
import cartoes as cartoes_id
import ciclos
from importar_pluggy import SCHEMA_PLUGGY

SEM_CATEGORIA = "(sem categoria)"

DESCRICAO_SUBTIPO = {
    "CHECKING_ACCOUNT": "Corrente",
    "SAVINGS_ACCOUNT": "Poupança",
    "CREDIT_CARD": "Cartão",
}

# Código COMPE -> nome do banco. É o número que abre o transferNumber
# ("208/0001/...") e o que o sistema bancário usa para identificar o banco --
# um dado público, e mais confiável que qualquer palpite pelo nome da conta.
BANCOS_POR_CODIGO = {
    "001": "Banco do Brasil", "033": "Santander", "077": "Inter", "104": "Caixa",
    "208": "BTG Pactual", "212": "Banco Original", "237": "Bradesco",
    "260": "Nubank", "290": "PagBank", "323": "Mercado Pago", "336": "C6 Bank",
    "341": "Itaú", "380": "PicPay", "422": "Safra", "655": "Neon",
    "748": "Sicredi", "756": "Sicoob", "102": "XP",
}

# Nomes que o banco manda sem dizer quem é. Pelo Open Finance isso é comum:
# o mesmo BTG que chamava a conta de "BTG Banking" num consentimento passou a
# chamar de "Conta Corrente" no seguinte.
_NOMES_GENERICOS = {"conta", "conta corrente", "conta poupanca", "poupanca",
                    "conta de pagamento", "conta pagamento", "conta digital"}


def nome_da_conta(linha) -> str:
    """O nome de uma conta bancária como a tela deve mostrar.

    Nome específico fica como veio: "BTG Investimentos" e "BTG Banking" dizem
    o que são, e trocar os dois pelo nome do banco apagaria a diferença entre
    eles. Só o genérico vira o nome do banco -- e só quando o código diz qual
    é; sem isso, inventar um nome seria pior do que o genérico.
    """
    nome = str(linha["nome"] or "Conta")
    generico = re.sub(r"[^a-z ]", " ", cam.normalizar(nome))
    if " ".join(generico.split()) not in _NOMES_GENERICOS:
        return nome
    banco = BANCOS_POR_CODIGO.get(codigo_do_banco(linha["raw_json"]))
    if not banco:
        return nome
    return f"{banco} Poupança" if linha["subtipo"] == "SAVINGS_ACCOUNT" else banco


def codigo_do_banco(raw_json) -> str:
    """O código COMPE ("208") de uma conta bancária, ou "" se não houver."""
    try:
        transferencia = str((json.loads(raw_json or "{}").get("bankData") or {})
                            .get("transferNumber") or "")
    except (ValueError, TypeError, AttributeError):
        return ""
    codigo = re.split(r"\D", transferencia.strip(), maxsplit=1)[0]
    return codigo.zfill(3) if codigo else ""


# Como o método aparece no rótulo. OTHER cobre débito automático, tarifa,
# aplicação e resgate -- nada disso é PIX, e chamar de PIX seria mentir.
_ROTULO_METODO = {"PIX": "PIX", "BOLETO": "Boleto", "TED": "TED", "DOC": "DOC",
                  "TEF": "Transferência"}


def tags_por_banco(conn, identidades: dict[str, dict]) -> dict[str, str]:
    """Código do banco -> tag que o usuário deu aos cartões desse banco.

    O rótulo "BTG - PIX" tem de usar o mesmo nome que "BTG - 0088", e esse
    nome é a tag, escrita como o usuário escreveu. A conta bancária não sabe
    a tag -- mas divide conexão com o cartão, e a conexão diz qual código de
    banco corresponde a qual tag. Vale para toda conta com aquele código,
    inclusive de uma conexão nova que ainda não trouxe cartão.

    Código ligado a duas tags diferentes fica de fora: escolher uma seria
    adivinhar.
    """
    tags_do_item: dict[str, set[str]] = {}
    for ident in identidades.values():
        if ident.get("tag"):
            tags_do_item.setdefault(ident["itemId"], set()).add(ident["tag"])
    candidatos: dict[str, set[str]] = {}
    for linha in conn.execute(
            "SELECT item_id, raw_json FROM pluggy_contas WHERE subtipo <> 'CREDIT_CARD'"):
        codigo = codigo_do_banco(linha["raw_json"])
        tags = tags_do_item.get(linha["item_id"], set())
        if codigo and len(tags) == 1:
            candidatos.setdefault(codigo, set()).update(tags)
    return {codigo: next(iter(tags)) for codigo, tags in candidatos.items() if len(tags) == 1}


def bancos_por_item(conn, identidades: dict[str, dict]) -> dict[str, dict[str, str]]:
    """Conexão -> banco a que ela pertence: {"chave", "nome", "codigo"}.

    Um banco pode ter várias conexões (o BTG chegou a ter três depois de uma
    reconexão), e nada no app agrupava por banco. A chave é o código COMPE das
    contas bancárias da conexão, que não depende do nome que o banco resolve
    mandar. Conexão só com cartão não tem código -- cartão não traz número de
    transferência --, então o código vem pela tag, no caminho inverso de
    `tags_por_banco`.

    Conexão sem conta nem cartão (uma que o banco esvaziou) fica num grupo
    próprio, "Sem dados": some da vista dos bancos, mas continua podendo ser
    arquivada.
    """
    tag_do_codigo = tags_por_banco(conn, identidades)
    codigos_da_tag: dict[str, set[str]] = {}
    for codigo, tag in tag_do_codigo.items():
        codigos_da_tag.setdefault(tag, set()).add(codigo)

    codigos: dict[str, set[str]] = {}
    nomes: dict[str, list[str]] = {}
    for linha in conn.execute(
            "SELECT item_id, subtipo, nome, raw_json FROM pluggy_contas WHERE subtipo <> 'CREDIT_CARD'"):
        codigo = codigo_do_banco(linha["raw_json"])
        if codigo:
            codigos.setdefault(linha["item_id"], set()).add(codigo)
        nomes.setdefault(linha["item_id"], []).append(nome_da_conta(linha))
    tags: dict[str, set[str]] = {}
    for ident in identidades.values():
        if ident.get("tag"):
            tags.setdefault(ident["itemId"], set()).add(ident["tag"])
    com_cartao = {ident["itemId"] for ident in identidades.values()}

    bancos = {}
    for (item_id,) in conn.execute("SELECT item_id FROM pluggy_itens"):
        do_item = codigos.get(item_id, set())
        tag = next(iter(tags[item_id])) if len(tags.get(item_id, ())) == 1 else ""
        codigo = next(iter(do_item)) if len(do_item) == 1 else ""
        if not codigo and tag and len(codigos_da_tag.get(tag, ())) == 1:
            codigo = next(iter(codigos_da_tag[tag]))
        if codigo:
            nome = tag_do_codigo.get(codigo) or tag or BANCOS_POR_CODIGO.get(codigo)                 or (nomes.get(item_id) or [f"Banco {codigo}"])[0]
            bancos[item_id] = {"chave": f"cod:{codigo}", "nome": nome, "codigo": codigo}
        elif tag:
            bancos[item_id] = {"chave": f"tag:{cam.normalizar(tag)}", "nome": tag, "codigo": ""}
        elif item_id in nomes or item_id in com_cartao:
            # Conta sem código conhecido: ainda é um banco, só não sabemos qual.
            nome = (nomes.get(item_id) or ["Instituição"])[0]
            bancos[item_id] = {"chave": f"item:{item_id}", "nome": nome, "codigo": ""}
        else:
            bancos[item_id] = {"chave": "vazio", "nome": "Sem dados", "codigo": ""}
    return bancos


def rotulo_instrumento(*, cartao: dict | None, conta_raw, metodo,
                       conta_nome: str, tags: dict[str, str]) -> str:
    """"BTG - 0088" para cartão, "BTG - PIX" para conta.

    O banco vem da tag (a mesma nos dois), o final do número do cartão, e o
    método de pagamento da própria transação -- `paymentData.paymentMethod`,
    que a Pluggy preenche em quase toda transação de conta.
    """
    if cartao:
        banco = cartao.get("tag") or cartao.get("nomeExibicao") or conta_nome
        final = cartao.get("numero") or ""
        return f"{banco} - {final}" if final else banco
    codigo = codigo_do_banco(conta_raw)
    banco = tags.get(codigo) or BANCOS_POR_CODIGO.get(codigo) or conta_nome
    rotulo = _ROTULO_METODO.get(str(metodo or "").upper())
    return f"{banco} - {rotulo}" if rotulo else banco

# Negativo = saiu dinheiro, positivo = entrou. Ver docstring do modulo.
VALOR_NORMALIZADO = (
    "CASE WHEN t.tipo = 'DEBIT' THEN -ABS(t.valor) ELSE ABS(t.valor) END"
)

LIMITE_PADRAO = 200
LIMITE_MAXIMO = 2000

# Quantos anos a frente a tira de evolucao pode ir enquanto houver fatura
# projetada. A varredura para sozinha no primeiro ano vazio; o cap so existe
# para o loop nunca depender de o dado ser bem-comportado. 3 anos cobre o
# parcelamento mais longo que os bancos daqui oferecem (24x).
ANOS_PROJECAO_MAX = 3

garantir_extrato_materializado = cam.garantir_extrato_materializado


def _mes_serial(data_iso: str) -> int | None:
    """Converte YYYY-MM... em um indice mensal continuo."""
    encontrado = re.match(r"^(\d{4})-(\d{2})", data_iso or "")
    if not encontrado:
        return None
    return int(encontrado.group(1)) * 12 + int(encontrado.group(2)) - 1


def _ano_mes(serial: int) -> tuple[int, int]:
    ano, indice = divmod(serial, 12)
    return ano, indice + 1


def data_local(valor: Any) -> str:
    """AAAA-MM-DD no horário de Brasília.

    A Pluggy manda data e hora em UTC: uma compra às 21h05 de 15/10 chega
    como "2026-10-16T00:05Z", e cortar os 10 primeiros caracteres a jogava
    para o dia seguinte. Data sem hora (ou já AAAA-MM-DD) fica como está.
    """
    texto = str(valor or "")
    if len(texto) <= 10 or "T" not in texto:
        return texto[:10]
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        instante = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        if instante.tzinfo is None:
            return texto[:10]
        return instante.astimezone(ZoneInfo("America/Sao_Paulo")).date().isoformat()
    except (ValueError, KeyError):
        return texto[:10]


def chave_compra(linha: sqlite3.Row | dict) -> tuple[Any, ...]:
    """Identidade da compra parcelada a que uma transacao pertence.

    Todas as parcelas da mesma compra caem na mesma chave, mesmo tendo
    transacao_id diferente (cada parcela e uma transacao propria).

    Por que nao usar purchaseDate como id da compra: ele vem igual ao
    milissegundo entre as parcelas, o que tenta, mas nao serve sozinho --
    dois itens do mesmo pedido (Mercado Livre) compartilham o timestamp, e
    algumas compras tem parcelas com timestamp levemente diferente. Medido no
    dado real: esta chave da 90 grupos sem erro; trocar a data pelo timestamp
    e tirar a descricao da 92 grupos com 1 compra fundida errada.

    A descricao entra sem o contador de parcela porque varios lojistas o
    embutem nela ("Olympikus 3/10"), e o valor arredondado ao inteiro porque
    a primeira parcela costuma diferir em centavos.

    Aceita sqlite3.Row do SELECT de parcelas ou um dict com as mesmas chaves.
    """
    descricao = re.sub(r"\d+\s*/\s*\d+", "", str(linha["descricao"] or ""))
    return (
        linha["conta_id"],
        str(linha["compra"] or "")[:10],
        linha["numero_cartao"],
        linha["parcela_total"],
        re.sub(r"\s+", " ", descricao).strip().casefold(),
        round(float(linha["valor"] or 0)),
    )


def excluir_projecao(compra_id: str, mes_ref: str, parcela_numero: int) -> dict[str, Any]:
    """Oculta uma parcela prevista sem alterar o lançamento original."""
    if not compra_id or not re.fullmatch(r"\d{4}-\d{2}", str(mes_ref)):
        raise ValueError("Projeção inválida.")
    try:
        parcela_numero = int(parcela_numero)
    except (TypeError, ValueError):
        raise ValueError("Parcela inválida.") from None
    with fin.connect() as conn:
        cam.garantir_camada(conn)
        conn.execute(
            "INSERT OR IGNORE INTO extrato_projecoes_exclusoes "
            "(compra_id, mes_ref, parcela_numero, criado_em) VALUES (?,?,?,datetime('now'))",
            (compra_id, mes_ref, parcela_numero),
        )
        conn.commit()
    return {"ok": True, "id": f"projetada:{compra_id}:{mes_ref}:{parcela_numero}"}


def compra_da_transacao(conn: sqlite3.Connection,
                        transacao_id: str) -> tuple[Any, ...] | None:
    """chave_compra de uma transacao, buscando os metadados dela.

    Deixa outra tela perguntar "esta transacao e a mesma compra que aquela
    parcela projetada?" sem repetir a montagem da chave.
    """
    linha = conn.execute(
        """
        SELECT t.conta_id, t.descricao, t.valor, t.parcela_total,
               SUBSTR(JSON_EXTRACT(t.raw_json,
                 '$.creditCardMetadata.purchaseDate'), 1, 10) AS compra,
               COALESCE(JSON_EXTRACT(t.raw_json,
                 '$.creditCardMetadata.cardNumber'), '') AS numero_cartao
        FROM pluggy_transacoes t WHERE t.transacao_id = ?
        """,
        (transacao_id,),
    ).fetchone()
    if linha is None or not linha["compra"] or not linha["parcela_total"]:
        return None
    return chave_compra(linha)


# Baldes da previsao de um mes. "reservaConsumida" nao entra na soma: e o
# quanto do habito ja foi gasto, e esse gasto ja esta dentro de "aberta".
COMPONENTES_VAZIOS = {
    "aberta": 0.0,
    "parcelas": 0.0,
    "recorrencias": 0.0,
    "reservaRestante": 0.0,
    "reservaConsumida": 0.0,
    # Credito que sobrou da quitacao da fatura anterior e abate esta. Entra
    # negativo porque _conciliar_pagamentos_adicionais subtrai do total.
    "abatimentos": 0.0,
}
COMPONENTES_SOMADOS = (
    "aberta", "parcelas", "recorrencias", "reservaRestante", "abatimentos")


def _completar_faturas_abertas_e_parcelas(
    conn: sqlite3.Connection,
    ano: int,
    ids_cartoes: list[str],
    valores: dict[str, list[float]],
    quantidades: dict[str, list[int]],
) -> tuple[
    dict[str, list[str]], dict[str, list[int]], set[int],
    dict[str, list[dict[str, Any]]], dict[str, list[dict[str, float]]],
]:
    """Inclui a fatura aberta e projeta as parcelas que ainda vao vencer.

    A Pluggy deixa a fatura aberta como PENDING e sem billId. Para os meses
    seguintes ela informa somente parcelaNumero/parcelaTotal; as ocorrencias
    futuras precisam ser derivadas da ultima parcela conhecida.

    O agrupamento por compra usa (conta, data da compra, numero do cartao,
    parcela_total, descricao sem o contador de parcela, valor arredondado).
    Varios lojistas (ex.: Olympikus, Midea) colocam o contador de parcela
    dentro da propria descricao ("1/10", "2/10", ...) -- usar a descricao
    bruta como chave fazia cada parcela real virar uma "compra" diferente,
    multiplicando a mesma compra em varias linhas projetadas erradas. Por
    isso o contador e removido antes de comparar. O valor arredondado entra
    na chave pra nao juntar duas compras distintas feitas no mesmo dia, no
    mesmo cartao, com a mesma descricao generica e o mesmo numero de parcelas
    (ex.: dois produtos diferentes no mesmo pedido do Mercado Livre).
    """
    # Mesma definicao de competencia que a view do extrato usa: a tela e a
    # lista tem de concordar sobre em que fatura cada compra caiu.
    COMPETENCIA = ciclos.expressao_competencia("t", None)

    origens = {conta_id: ["vazio"] * 12 for conta_id in ids_cartoes}
    previstas = {conta_id: [0] * 12 for conta_id in ids_cartoes}
    # De que a previsao do mes e feita. Nao e um calculo paralelo: cada parcela
    # somada em `valores` e somada aqui tambem, no balde a que pertence. Assim
    # a tela decompoe o total sem nunca recalcula-lo -- recalcular perderia as
    # protecoes contra dupla contagem (fixas x recorrentes x parcelas).
    componentes = {
        conta_id: [dict(COMPONENTES_VAZIOS) for _ in range(12)]
        for conta_id in ids_cartoes
    }
    itens: dict[str, list[dict[str, Any]]] = {conta_id: [] for conta_id in ids_cartoes}
    anos_projetados: set[int] = set()
    for conta_id in ids_cartoes:
        for indice in range(12):
            if quantidades[conta_id][indice] or valores[conta_id][indice]:
                origens[conta_id][indice] = "fechada"

    marcadores = ", ".join("?" for _ in ids_cartoes) or "NULL"

    # Competencia de cada fatura fechada sai da propria fatura. Antes era o
    # mes da ultima compra do ciclo + 1, o que errava em todo cartao que fecha
    # e vence no mesmo mes (ver ciclos.py).
    vencimento_fatura: dict[tuple[str, str], int] = {}
    ultimo_fechamento: dict[str, int] = {}
    for linha in conn.execute(
        f"""
        SELECT conta_id, fatura_id, competencia
        FROM pluggy_faturas
        WHERE conta_id IN ({marcadores}) AND fatura_id <> ''
        """,
        ids_cartoes,
    ):
        mes = _mes_serial(linha["competencia"])
        if mes is None:
            continue
        vencimento_fatura[(linha["conta_id"], linha["fatura_id"])] = mes
        ultimo_fechamento[linha["conta_id"]] = max(
            ultimo_fechamento.get(linha["conta_id"], mes), mes
        )

    # Faturas em aberto: as pendentes divididas PELO CICLO em que cairam.
    #
    # Antes todas as pendentes do cartao formavam um grupo unico, jogado no mes
    # da ultima compra + 1. Isso desmontava em toda virada de mes -- a primeira
    # compra do mes novo levava a fatura inteira para o mes seguinte -- e ainda
    # juntava dois ciclos num valor so quando havia compra dos dois lados do
    # fechamento.
    #
    # Ciclo que JA tem fatura fechada fica de fora: aquele valor veio do banco,
    # e somar uma pendente residual ali contaria o mesmo gasto duas vezes.
    ultimo_aberto: dict[str, int] = {}
    ignorada_aberta = ("(SELECT a.calculo_override FROM extrato_ajustes a "
                       "WHERE a.transacao_id = t.transacao_id)"
                       if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'extrato_ajustes'").fetchone()
                       else "NULL")
    for linha in conn.execute(
        f"""
        SELECT
          t.conta_id,
          {COMPETENCIA} AS competencia,
          SUM(
            CASE
              WHEN t.tipo = 'DEBIT' THEN ABS(t.valor)
              WHEN t.tipo = 'CREDIT' AND NOT {EH_PAGAMENTO_FATURA}
                THEN -ABS(t.valor)
              ELSE 0
            END
          ) AS gasto,
          COUNT(*) AS quantidade
        FROM pluggy_transacoes t
        WHERE t.conta_id IN ({marcadores})
          AND t.fatura_id = ''
          AND t.status = 'PENDING'
          -- Lançamento marcado "fora dos cálculos" na tela de Transações não
          -- soma na fatura aberta (o extrato já o tirava; aqui ele ficava).
          AND COALESCE({ignorada_aberta}, 1) <> 0
          AND NOT EXISTS (
                SELECT 1 FROM pluggy_faturas f
                WHERE f.conta_id = t.conta_id
                  AND f.competencia = {COMPETENCIA})
        GROUP BY t.conta_id, competencia
        -- Ciclo que so tem pagamento pendente nao e fatura aberta: o
        -- "PAGAMENTO COM SALDO" que o banco lanca depois do fechamento caia
        -- num ciclo futuro e o marcava como aberto, cancelando as parcelas
        -- projetadas dali para frente.
        HAVING SUM(CASE WHEN NOT {EH_PAGAMENTO_FATURA} THEN 1 ELSE 0 END) > 0
        """,
        ids_cartoes,
    ):
        mes = _mes_serial(linha["competencia"])
        if mes is None:
            continue
        conta_id = linha["conta_id"]
        ultimo_aberto[conta_id] = max(ultimo_aberto.get(conta_id, mes), mes)
        ano_fatura, mes_fatura = _ano_mes(mes)
        anos_projetados.add(ano_fatura)
        if ano_fatura == ano:
            indice = mes_fatura - 1
            valores[conta_id][indice] += float(linha["gasto"] or 0)
            quantidades[conta_id][indice] += int(linha["quantidade"] or 0)
            componentes[conta_id][indice]["aberta"] += float(linha["gasto"] or 0)
            origens[conta_id][indice] = "aberta"

    series: dict[tuple[Any, ...], sqlite3.Row] = {}
    # Bancos de teste podem não ter a camada de ajustes.
    ignorada = ("(SELECT a.calculo_override FROM extrato_ajustes a "
                "WHERE a.transacao_id = t.transacao_id)"
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'extrato_ajustes'").fetchone()
                else "NULL")
    # Nome que a pessoa deu a uma parcela (editar transação): as parcelas
    # projetadas da mesma compra herdam, senão a 2/3 e a 3/3 continuavam com o
    # texto cru do banco depois de renomear a 1/3.
    nome_manual = ("(SELECT a.descricao_manual FROM extrato_ajustes a "
                   "WHERE a.transacao_id = t.transacao_id)"
                   if ignorada != "NULL" else "NULL")
    renomeada: dict[tuple[Any, ...], tuple[int, str]] = {}
    # Em que meses cada COMPRA ja tem parcela de verdade. Projetar uma
    # parcela num mes que ja a contem duplicaria parte da fatura.
    meses_reais: dict[tuple[Any, ...], set[int]] = {}
    # Números de parcela que já existem de verdade, por compra.
    numeros_reais: dict[tuple[Any, ...], set[int]] = {}
    for linha in conn.execute(
        f"""
        SELECT
          t.transacao_id, t.conta_id, t.data, t.descricao, t.valor, t.status,
          t.fatura_id, t.parcela_numero, t.parcela_total,
          SUBSTR(
            JSON_EXTRACT(t.raw_json, '$.creditCardMetadata.purchaseDate'),
            1, 10
          ) AS compra,
          COALESCE(
            JSON_EXTRACT(t.raw_json, '$.creditCardMetadata.cardNumber'), ''
          ) AS numero_cartao,
          {COMPETENCIA} AS competencia_ciclo,
          (SELECT f.competencia FROM pluggy_faturas f
            WHERE f.conta_id = t.conta_id
              AND f.fatura_id = t.fatura_id) AS competencia_fatura,
          -- Parcela marcada "fora dos cálculos" (compra estornada, por
          -- exemplo): as seguintes também não devem ser projetadas.
          {ignorada} AS calculo_override,
          {nome_manual} AS descricao_manual
        FROM pluggy_transacoes t
        WHERE t.conta_id IN ({marcadores})
          AND t.tipo = 'DEBIT'
          AND t.parcela_total > 1
          AND t.parcela_numero IS NOT NULL
          AND JSON_EXTRACT(
            t.raw_json, '$.creditCardMetadata.purchaseDate'
          ) IS NOT NULL
        """,
        ids_cartoes,
    ):
        chave = chave_compra(linha)
        if (linha["descricao_manual"] or "").strip():
            # Vale o nome da parcela renomeada mais recente.
            numero = int(linha["parcela_numero"])
            if numero >= renomeada.get(chave, (-1, ""))[0]:
                renomeada[chave] = (numero, linha["descricao_manual"].strip())
        real = _mes_serial(
            linha["competencia_fatura"] or linha["competencia_ciclo"] or ""
        )
        if real is not None:
            meses_reais.setdefault(chave, set()).add(real)
        numeros_reais.setdefault(chave, set()).add(int(linha["parcela_numero"]))
        anterior = series.get(chave)
        ordem = (int(linha["parcela_numero"]), linha["data"])
        if anterior is None or ordem > (
            int(anterior["parcela_numero"]), anterior["data"]
        ):
            series[chave] = linha

    # A chave arredonda o valor ao inteiro; parcelas de 205,50 e 205,49 da
    # MESMA compra caem em chaves vizinhas (206 e 205) e a 1/3 projetava a 2/3
    # e a 3/3 por cima das reais. Irmãs = mesma compra a menos de R$ 1 no
    # valor arredondado; o que existe nelas conta como já lançado.
    por_base: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
    for chave in numeros_reais:
        por_base.setdefault(chave[:5], []).append(chave)

    def irmas(chave: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        return [k for k in por_base.get(chave[:5], []) if abs(k[5] - chave[5]) <= 1]

    for linha in series.values():
        atual = int(linha["parcela_numero"])
        total = int(linha["parcela_total"])
        if atual >= total:
            continue
        # A última parcela real foi tirada dos cálculos: a compra foi
        # estornada ou não vale mais, então não sobra parcela a projetar.
        if linha["calculo_override"] == 0:
            continue

        conta_id = linha["conta_id"]
        if linha["fatura_id"]:
            mes_base = vencimento_fatura.get((conta_id, linha["fatura_id"]))
        else:
            mes_base = _mes_serial(linha["competencia_ciclo"])
        if mes_base is None:
            continue

        # Nao projetar parcela em mes que JA tem essa mesma compra lancada.
        #
        # Antes o bloqueio era por cartao: qualquer mes ate o ultimo ciclo
        # aberto ficava sem projecao. Com dois ciclos abertos ao mesmo tempo
        # (acontece nos primeiros dias do mes, quando o ciclo novo ja tem
        # compra e o anterior ainda nao fechou na API) isso apagava as
        # parcelas do ciclo mais novo -- a fatura de outubro aparecia so com
        # as compras dos primeiros dias, sem nenhuma parcela.
        ja_lancados = set().union(*(meses_reais.get(k, set()) for k in irmas(chave_compra(linha))))
        numeros_lancados = set().union(*(numeros_reais.get(k, set()) for k in irmas(chave_compra(linha))))
        # Projecao e previsao, nao historico: mes cuja fatura o banco ja
        # emitiu nao recebe parcela projetada. Sem este piso, cartao com
        # historico incompleto (conector que parou de entregar as parcelas de
        # uma compra) ganhava projecao em cima de meses ja fechados.
        primeiro_projetavel = ultimo_fechamento.get(conta_id, 0) + 1
        for deslocamento in range(1, total - atual + 1):
            mes_previsto = mes_base + deslocamento
            if (mes_previsto in ja_lancados or mes_previsto < primeiro_projetavel
                    or atual + deslocamento in numeros_lancados):
                continue
            ano_previsto, numero_mes = _ano_mes(mes_previsto)
            anos_projetados.add(ano_previsto)
            if ano_previsto != ano:
                continue

            compra_id = "|".join(str(p) for p in chave_compra(linha))
            if conn.execute(
                "SELECT 1 FROM extrato_projecoes_exclusoes "
                "WHERE compra_id=? AND mes_ref=? AND parcela_numero=?",
                (compra_id, f"{ano_previsto}-{numero_mes:02d}", atual + deslocamento),
            ).fetchone():
                continue

            indice = numero_mes - 1
            valores[conta_id][indice] += abs(float(linha["valor"] or 0))
            previstas[conta_id][indice] += 1
            componentes[conta_id][indice]["parcelas"] += abs(float(linha["valor"] or 0))
            if origens[conta_id][indice] == "aberta":
                origens[conta_id][indice] = "aberta_projecao"
            elif origens[conta_id][indice] == "vazio":
                origens[conta_id][indice] = "projecao"

            descricao_exibicao = re.sub(
                r"\s+", " ",
                re.sub(r"\d+\s*/\s*\d+", "",
                       renomeada.get(chave_compra(linha), (0, ""))[1] or str(linha["descricao"] or "")),
            ).strip()
            itens[conta_id].append({
                "mes": numero_mes,
                "contaId": conta_id,
                # Id da parcela de onde a projecao saiu: muda a cada mes, na
                # medida em que novas parcelas sao cobradas.
                "transacaoBaseId": linha["transacao_id"],
                # Identidade da COMPRA: essa nao muda. Quem precisa saber "e a
                # mesma compra?" entre meses usa esta, nao o id acima.
                "compraId": compra_id,
                "descricao": descricao_exibicao,
                "valor": abs(float(linha["valor"] or 0)),
                "parcelaAtual": atual + deslocamento,
                "parcelaTotal": total,
            })

    import recorrentes
    for item in recorrentes.projetados(conn, ano):
        conta_id = item["contaId"]
        if conta_id not in itens:
            continue
        indice = item["mes"] - 1
        if origens[conta_id][indice] == "fechada":
            continue
        valores[conta_id][indice] += item["valor"]
        previstas[conta_id][indice] += 1
        if item.get("tipoPrevisao") == "habito":
            componentes[conta_id][indice]["reservaRestante"] += item["valor"]
            # So rotulo: o que ja foi gasto no ciclo esta dentro de "aberta".
            componentes[conta_id][indice]["reservaConsumida"] += float(
                item.get("valorLancado") or 0)
        else:
            componentes[conta_id][indice]["recorrencias"] += item["valor"]
        origens[conta_id][indice] = (
            "aberta_projecao" if origens[conta_id][indice] in {"aberta", "aberta_projecao"}
            else "projecao"
        )
        itens[conta_id].append(item)
        anos_projetados.add(ano)

    return origens, previstas, anos_projetados, itens, componentes


_tabelas_prontas = False


def garantir_tabelas(conn: sqlite3.Connection) -> None:
    """Cria as tabelas pluggy_* se ainda nao existirem, para a tela nao quebrar
    quando o import nunca foi rodado.

    Uma vez por processo: o schema nao muda entre requisicoes, e rodar o
    executescript a cada chamada so gastava tempo.
    """
    global _tabelas_prontas
    if _tabelas_prontas:
        return
    conn.executescript(SCHEMA_PLUGGY)
    # Os ciclos de fatura sao a base da competencia de cartao. A tela de
    # Cartoes nao passa pela camada do extrato, entao garante aqui tambem --
    # uma vez por processo, como o resto.
    ciclos.reconstruir(conn)
    _tabelas_prontas = True


def bancos_das_contas(conn: sqlite3.Connection,
                      ativas: set[str] | None = None) -> list[dict[str, Any]]:
    """Contas bancárias agrupadas pela TAG que o usuário escolheu.

    É o mesmo agrupamento dos cartões: contas com a mesma tag (escolhida em
    Contas → Identificar contas) aparecem como um lugar só nos seletores, e
    o id do grupo é "contas:" + o id da tag. Conta sem tag fica sozinha, com o próprio
    id. Nada é deduzido do banco.
    """
    import contas_tags
    tags = contas_tags.tags_das_contas(conn)
    apelidos = mapa_apelidos(conn, ativas if ativas is not None else contas_ativas(conn))
    grupos: dict[str, dict[str, Any]] = {}
    for linha in conn.execute(
            "SELECT conta_id FROM pluggy_contas WHERE subtipo <> 'CREDIT_CARD'"):
        cid = linha["conta_id"]
        if ativas is not None and cid not in ativas:
            continue
        tag = tags.get(cid)
        # "contas:" separa o grupo de contas do grupo de cartões da mesma tag.
        chave, nome = (f"contas:{tag['tagId']}", tag["tag"]) if tag else (cid, apelidos.get(cid, "Conta"))
        grupo = grupos.setdefault(chave, {"id": chave, "nome": nome, "contas": [],
                                          "cor": (tag or {}).get("cor", "")})
        grupo["contas"].append(cid)
    return sorted(grupos.values(), key=lambda b: (b["nome"].casefold(), b["id"]))


def _grupos_contas(conn: sqlite3.Connection,
                   ativas: set[str] | None = None) -> dict[str, set[str]]:
    """Referência de filtro -> contas que ela abre.

    O filtro de conta é por banco (ver bancos_das_contas). O id individual de
    cada conta continua aceito, para link e filtro salvos antes do
    agrupamento abrirem só aquela conta.
    """
    grupos: dict[str, set[str]] = {}
    for banco in bancos_das_contas(conn, ativas):
        grupos[banco["id"]] = set(banco["contas"])
        for cid in banco["contas"]:
            grupos.setdefault(cid, {cid})
    return grupos


def _grupos_cartoes(conn: sqlite3.Connection,
                    ativas: set[str] | None = None) -> dict[str, set[str]]:
    """Resolve tags, cartões e fontes para as mesmas fontes canônicas."""
    fontes = cartoes_id.fontes_ativas(conn)
    if ativas is not None:
        fontes &= ativas
    identidades = cartoes_id.identidades(conn)
    por_cartao: dict[str, set[str]] = {}
    por_grupo: dict[str, set[str]] = {}
    for fonte in fontes:
        ident = identidades.get(fonte)
        if ident:
            por_cartao.setdefault(ident["cartaoId"], set()).add(fonte)
            por_grupo.setdefault(ident["grupo"], set()).add(fonte)
    referencias = {**por_cartao, **por_grupo}
    # Uma referência antiga à fonte continua abrindo o cartão correto após
    # reconexão, sem usar tag ou nome visível como identidade financeira.
    for fonte, ident in identidades.items():
        referencias[fonte] = por_cartao.get(ident["cartaoId"], set())
    return referencias


def _dados_instrumento(conta_id: str, identidades: dict[str, dict]) -> dict:
    ident = identidades.get(conta_id)
    if not ident:
        return {"instrumentoTipo": "conta", "cartaoId": None,
                "grupoId": None, "tagId": None, "tag": ""}
    return {
        "instrumentoTipo": "cartao", "cartaoId": ident["cartaoId"],
        "grupoId": ident["grupo"], "tagId": ident.get("tagId"),
        "tag": ident.get("tag") or "", "cartaoOriginal": ident["nomeOriginal"],
        "corInstrumento": ident.get("cor"),
    }


def _serie_com_projecao(evolucao: dict[str, dict], projetar) -> list[dict[str, Any]]:
    saida = []
    for mes, item in sorted(evolucao.items()):
        usar, recebidas, estimado, origem = projetar(
            mes, item["entradas"], item["qtdEntradas"],
            bool(item["quantidade"] or item["saidas"]),
        )
        saida.append({
            "mes": mes,
            "entradas": usar,
            "entradasRecebidas": recebidas,
            "entradasEstimativa": estimado,
            "entradasOrigem": origem,
            "saidas": item["saidas"],
            "saidasEstimativa": item.get("saidasEstimativa", False),
            "resultado": usar - float(item["saidas"]),
            "quantidade": item["quantidade"],
        })
    return saida


def _periodo(filtros: dict[str, Any]) -> tuple[str, str]:
    """(mes inicial, mes final) do filtro, em 'YYYY-MM'.

    O periodo e um intervalo de meses, nao de dias: a competencia de um gasto
    de cartao e o mes da fatura, entao "18 a 29 de agosto" nao teria
    significado -- a fatura vence num dia so. Presets como "ultimos 6 meses"
    viram intervalo de mes na tela e chegam aqui ja resolvidos.

    Aceita 'mes' (mes unico) como atalho, que e como os links vindos de outras
    telas ainda mandam.
    """
    mes_unico = str(filtros.get("mes") or "").strip()
    if mes_unico:
        return mes_unico, mes_unico
    de = str(filtros.get("mesDe") or "").strip()
    ate = str(filtros.get("mesAte") or "").strip()
    # Invertido pela tela (Ate anterior ao De): trata como intervalo valido em
    # vez de devolver lista vazia sem explicacao.
    if de and ate and de > ate:
        de, ate = ate, de
    return de, ate


def _lista_filtro(valor: Any) -> list[str]:
    return [v for v in str(valor or "").split(",") if v.strip()]


def _onde(filtros: dict[str, Any], ativas: set[str] | None = None,
          grupos: dict[str, set[str]] | None = None,
          grupos_cartoes: dict[str, set[str]] | None = None,
          mes_campo: str = "competencia_fatura") -> tuple[str, list[Any]]:
    clausulas: list[str] = []
    params: list[Any] = []

    if ativas is not None:
        # Esconde as contas substituidas por uma reconexao, senao o mesmo gasto
        # entraria duas vezes nos totais.
        marcadores = ", ".join("?" for _ in ativas) or "NULL"
        clausulas.append(f"t.conta_id IN ({marcadores})")
        params.extend(sorted(ativas))

    mes_de, mes_ate = _periodo(filtros)
    if mes_de or mes_ate:
        # O mes de um gasto de cartao pode ser o mes em que a FATURA vence
        # (modo "fatura", o default) ou o mes da propria data da compra
        # (modo "mes", ver extrato_payload) -- o chamador decide via
        # mes_campo. Conta corrente e poupanca nao tem essa ambiguidade, a
        # coluna cai na propria data nos dois modos.
        campo = mes_campo
        if campo == "competencia_fatura":
            # Pagamento de fatura nao e gasto da fatura: sem isto ele apareceria
            # como lancamento do mes em que a fatura vence.
            clausulas.append(f"NOT {EH_PAGAMENTO_FATURA}")
        # Intervalo aberta de um lado e valido: "de setembro em diante" ou
        # "ate dezembro". Mes unico chega como de == ate.
        if mes_de:
            clausulas.append(f"t.{campo} >= ?")
            params.append(mes_de)
        if mes_ate:
            clausulas.append(f"t.{campo} <= ?")
            params.append(mes_ate)
    # "Onde": várias contas e cartões, separados por vírgula, valem juntos
    # (qualquer um deles). "todos"/"nenhum" continuam sendo perguntas sobre
    # cartão em geral, que os cards da Visão geral fazem ao abrir a lista.
    contas_sel = _lista_filtro(filtros.get("conta"))
    cartoes_sel = _lista_filtro(filtros.get("cartao"))
    if cartoes_sel in (["todos"], ["nenhum"]) and not contas_sel:
        dentro = "IN" if cartoes_sel == ["todos"] else "NOT IN"
        clausulas.append(
            f"t.conta_id {dentro} (SELECT conta_id FROM pluggy_contas "
            "WHERE subtipo = 'CREDIT_CARD')")
    elif contas_sel or cartoes_sel:
        # O filtro Conta nunca vira porta de entrada para cartões, e um nome
        # desconhecido nunca abre o extrato todo: sem ids, nada passa.
        ids = set()
        for conta in contas_sel:
            ids |= (grupos or {}).get(conta, set())
        for cartao in cartoes_sel:
            ids |= (grupos_cartoes or {}).get(cartao, set())
        if ids:
            marcadores = ", ".join("?" for _ in ids)
            clausulas.append(f"t.conta_id IN ({marcadores})")
            params.extend(sorted(ids))
        else:
            clausulas.append("1 = 0")
    if filtros.get("tipo") in {"DEBIT", "CREDIT"}:
        clausulas.append("t.tipo = ?")
        params.append(filtros["tipo"])
    if _lista_filtro(filtros.get("categoria")):
        # Filtra pela categoria EFETIVA (a resolvida pela camada local), nao
        # pelo texto cru da Pluggy. Escolher uma categoria-pai traz as
        # subcategorias dela junto -- e o mesmo agrupamento que a lista de
        # "Gastos por categoria" usa (ver por_categoria em extrato_payload),
        # entao clicar num total e ver a lista batendo com ele.
        # Várias categorias valem juntas; com "categoriaExcluir" a escolha se
        # inverte e mostra tudo MENOS elas (sem categoria também fica).
        cats = _lista_filtro(filtros.get("categoria"))
        marcadores = ", ".join("?" for _ in cats)
        sub = f"SELECT id FROM extrato_categorias WHERE id IN ({marcadores}) OR pai_id IN ({marcadores})"
        if filtros.get("categoriaExcluir"):
            clausulas.append(f"(t.categoria_id IS NULL OR t.categoria_id NOT IN ({sub}))")
        else:
            clausulas.append(f"t.categoria_id IN ({sub})")
        params.extend(cats + cats)
    if filtros.get("status") in {"POSTED", "PENDING"}:
        clausulas.append("t.status = ?")
        params.append(filtros["status"])
    if filtros.get("busca"):
        clausulas.append("t.descricao LIKE ? COLLATE NOCASE")
        params.append(f"%{filtros['busca']}%")

    return (" WHERE " + " AND ".join(clausulas) if clausulas else ""), params


def filtros_payload(modo: str = "fatura") -> dict[str, Any]:
    """Opcoes disponiveis nos seletores, independentes do filtro atual."""
    modo = modo if modo in ("fatura", "mes") else "fatura"
    campo_meses = "competencia_fatura" if modo == "fatura" else "mes_ref"
    fin.ensure_database()
    with cam.conectar() as conn:
        garantir_tabelas(conn)
        cam.garantir_camada(conn)
        garantir_extrato_materializado(conn)

        ativas = contas_ativas(conn)
        marcadores_meses = ", ".join("?" for _ in ativas) or "NULL"
        # No modo "fatura", competencia_fatura (nao mes_ref): um mes pode so
        # existir por ter fatura vencendo nele, sem nenhuma transacao datada
        # dentro dele. No modo "mes" o oposto vale: so lista mes que tem
        # compra de verdade datada nele.
        meses = [
            linha[0]
            for linha in conn.execute(
                f"SELECT DISTINCT {campo_meses} FROM extrato_efetivo_cache "
                f"WHERE conta_id IN ({marcadores_meses}) ORDER BY {campo_meses} DESC",
                sorted(ativas),
            )
        ]

        colunas_cartoes = cartoes_id.colunas(conn, ativas)
        apelidos_edicao = mapa_apelidos(conn, ativas)
        identidades = cartoes_id.identidades(conn)
        # Um item por banco no seletor: as contas do mesmo banco se somam.
        contas = [
            {"id": banco["id"], "nome": banco["nome"], "tipo": "conta",
             "contas": banco["contas"]}
            for banco in bancos_das_contas(conn, ativas)
        ]

        # Ordem de arvore (pai seguido dos filhos): a tela indenta as
        # subcategorias, entao a ordem precisa vir agrupada por pai daqui.
        #
        # Nao ha contagem de uso por categoria aqui de proposito. Ela custava
        # ~535ms dos ~627ms desta chamada: contar por categoria efetiva obriga
        # a varrer a view inteira, e a view avalia as regras (com norm(), uma
        # funcao Python) linha a linha. Era 86% do tempo de troca de tela para
        # exibir um numero ao lado do nome no seletor.
        planas = [
            {
                "id": linha["id"],
                "nome": linha["nome"],
                "cor": linha["cor"],
                "emoji": linha["emoji"] or "",
                "paiId": linha["pai_id"],
                "ordem": linha["ordem"],
            }
            for linha in conn.execute(
                "SELECT id, nome, cor, emoji, pai_id, ordem FROM extrato_categorias "
                "WHERE ativo = 1 ORDER BY ordem"
            )
        ]
        categorias: list[dict[str, Any]] = cam.arvore_por_uso(conn, planas)

        # Ignora rodadas que nao gravaram nada: elas nao representam uma
        # importacao de verdade e so confundiriam a data mostrada na tela.
        ultima = conn.execute(
            "SELECT executado_em, data_min, data_max, transacoes_novas "
            "FROM pluggy_sync_log "
            "WHERE (contas_novas + contas_atualizadas + transacoes_novas "
            "       + transacoes_atualizadas) > 0 "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()

    return {
        "meses": meses,
        "mesAtual": datetime.now().strftime("%Y-%m"),
        "contas": contas,
        "cartoes": [
            {"id": coluna["id"], "nome": coluna["nome"],
             "cor": coluna["cor"], "contas": len(coluna["contas"]),
             "membros": coluna["membros"], "tipo": "cartao"}
            for coluna in colunas_cartoes
        ],
        "contasEdicao": [
            {"id": conta_id,
             "nome": (
                 f"{identidades[conta_id]['nomeExibicao']} ({identidades[conta_id]['nomeOriginal']})"
                 if conta_id in identidades and identidades[conta_id].get("tag")
                 else apelidos_edicao.get(conta_id, conta_id)
             ),
             **_dados_instrumento(conta_id, identidades)}
            for conta_id in sorted(ativas, key=lambda cid: apelidos_edicao.get(cid, cid))
        ],
        "categorias": categorias,
        "ultimaImportacao": (
            {
                "executadoEm": ultima["executado_em"],
                "dataMin": ultima["data_min"],
                "dataMax": ultima["data_max"],
                "transacoesNovas": ultima["transacoes_novas"],
            }
            if ultima
            else None
        ),
    }


# O pagamento da fatura aparece no extrato do proprio cartao como CREDIT. Ele
# quita a fatura ANTERIOR -- nao e estorno de compra. Se entrar na conta, ele
# cancela os gastos do mes e o total fica perto de zero ou negativo, que foi
# exatamente o sintoma: o total anual dava negativo.
#
# A Pluggy nao marca esses lancamentos de forma estruturada (categoriza como
# "Shopping"), entao a deteccao e pela descricao. E heuristica: se o seu banco
# usar outra palavra, acrescente aqui.
# Definido em extrato_camada porque a view tambem precisa dele; reexportado
# aqui para nao mudar quem ja importava deste modulo.
EH_PAGAMENTO_FATURA = cam.EH_PAGAMENTO_FATURA

# Duas fontes de renda (GFS e Jump/NIKY), cada uma paga em duas parcelas por
# mes -- o pagamento do mes e o adiantamento do mes seguinte: 4 creditos e o
# normal. Um mes com menos que isso so ainda nao recebeu tudo que deveria; nao
# significa que a renda caiu. Usado para projetar entradas de mes corrente ou
# futuro que ainda estao incompletas -- ver _media_entradas_completas().
ENTRADAS_ESPERADAS_POR_MES = 4

# Ordens da lista de lançamentos: (ORDER BY do SQL, chave Python para juntar
# com as parcelas projetadas). Valor é o absoluto -- "maior valor" é o maior
# movimento, seja gasto ou entrada.
ORDENS_EXTRATO = {
    "recente": ("t.data DESC, t.ordem DESC, t.transacao_id",
                lambda x: [-ord(ch) for ch in x["data"]]),
    "antiga": ("t.data ASC, t.ordem ASC, t.transacao_id",
               lambda x: (x["data"], x["id"])),
    "maior": ("ABS(t.valor) DESC, t.data DESC, t.transacao_id",
              lambda x: (-abs(x["valor"] or 0), [-ord(ch) for ch in x["data"]])),
    "menor": ("ABS(t.valor) ASC, t.data DESC, t.transacao_id",
              lambda x: (abs(x["valor"] or 0), [-ord(ch) for ch in x["data"]])),
    "descricao": ("t.descricao COLLATE NOCASE ASC, t.data DESC",
                  lambda x: (x["descricao"].casefold(), [-ord(ch) for ch in x["data"]])),
}

# Gasto da fatura: compra soma, estorno subtrai, pagamento da fatura e ignorado.
GASTO_LIQUIDO = (
    f"SUM(CASE WHEN {EH_PAGAMENTO_FATURA} THEN 0 "
    "          WHEN t.tipo = 'DEBIT' THEN ABS(t.valor) "
    "          ELSE -ABS(t.valor) END)"
)


def _chave_conta(linha: sqlite3.Row,
                 instituicao: str = "") -> tuple[str, str, str, str, str]:
    """Reconexões bancárias precisam de instituição, titular e número.

    Nomes genéricos e finais de cartão nunca comprovam uma reconexão. Fontes
    sem número permanecem separadas para não esconder instrumentos distintos.
    """
    numero = re.sub(r"\D", "", str(linha["numero"] or ""))
    contexto = cam.normalizar(instituicao) or str(linha["item_id"])
    titular = cam.normalizar(str(linha["titular"] or ""))
    nome = cam.normalizar(str(linha["nome"] or ""))
    referencia = f"num:{numero}" if numero else f"fonte:{linha['conta_id']}"
    # Uma mesma conexão pode expor instrumentos bancários distintos com o
    # mesmo número, como BTG Banking e BTG Investimentos. O nome natural faz
    # parte da identidade para não esconder uma dessas contas.
    return (contexto, str(linha["subtipo"]), titular, referencia, nome)


def contas_ativas(conn: sqlite3.Connection) -> set[str]:
    """Ids das contas que devem aparecer nas telas.

    Reconectar no Meu Pluggy cria contas novas para o MESMO cartao/conta, com
    ids novos e o historico repetido. As duas versoes convivem no banco, e
    somar as duas conta o mesmo gasto duas vezes. Aqui fica so a mais atual de
    cada grupo -- a que tem a transacao mais recente.

    Nada e apagado: as contas substituidas continuam no banco e voltam a
    aparecer se este filtro for removido.
    """
    ultima_por_conta = {
        linha["conta_id"]: linha["ultima"]
        for linha in conn.execute(
            "SELECT conta_id, MAX(data) AS ultima FROM pluggy_transacoes "
            "GROUP BY conta_id"
        )
    }

    instituicoes = {
        linha["item_id"]: linha["conector"]
        for linha in conn.execute("SELECT item_id, conector FROM pluggy_itens")
    }
    melhor: dict[tuple[str, str, str, str, str], tuple[str, str, str]] = {}
    linhas: dict[str, sqlite3.Row] = {}
    for linha in conn.execute("SELECT * FROM pluggy_contas"):
        if linha["subtipo"] == "CREDIT_CARD":
            continue
        conta_id = linha["conta_id"]
        linhas[conta_id] = linha
        chave = _chave_conta(linha, instituicoes.get(linha["item_id"], ""))
        candidato = (ultima_por_conta.get(conta_id) or "",
                     str(linha["atualizado_em"] or linha["importado_em"] or ""), conta_id)
        if chave not in melhor or candidato > melhor[chave]:
            melhor[chave] = candidato

    escolhidas = {conta_id: candidato for candidato in melhor.values()
                  for conta_id in [candidato[2]]}
    bancarias = _sem_contas_repetidas(conn, escolhidas, linhas)
    return bancarias | cartoes_id.fontes_ativas(conn)


def _sem_contas_repetidas(conn: sqlite3.Connection,
                          escolhidas: dict[str, tuple[str, str, str]],
                          linhas: dict[str, sqlite3.Row]) -> set[str]:
    """Uma só versão ativa de uma conta que voltou renomeada numa reconexão.

    O nome faz parte da chave da conta (`_chave_conta`), porque uma conexão
    pode expor duas contas de mesmo número -- "BTG Banking" e "BTG
    Investimentos". Mas o banco também renomeia a conta entre consentimentos:
    o BTG passou a mandar "Conta Corrente", e a versão antiga e a nova ficavam
    ativas juntas, com cada transação em dobro.

    Aqui, entre conexões DIFERENTES, mesmo subtipo e número com histórico
    coincidente são a mesma conta, e só a mais recente fica. Número sozinho
    não basta: a "BTG Investimentos" divide número com a corrente e vem de
    outra conexão -- o histórico é o que as separa. Por isso o grupo não é
    tudo-ou-nada: só se juntam as versões que coincidem entre si.

    Titular vazio não é evidência contra (a versão nova do BTG veio sem), mas
    dois titulares diferentes preenchidos impedem.
    """
    por_numero: dict[tuple[str, str], list[str]] = {}
    for conta_id in escolhidas:
        linha = linhas[conta_id]
        numero = re.sub(r"\D", "", str(linha["numero"] or ""))
        if numero:
            por_numero.setdefault((str(linha["subtipo"]), numero), []).append(conta_id)

    def compativeis(a: str, b: str) -> bool:
        la, lb = linhas[a], linhas[b]
        if la["item_id"] == lb["item_id"]:
            return False    # Mesma conexão: são contas diferentes de verdade.
        ta = cam.normalizar(str(la["titular"] or ""))
        tb = cam.normalizar(str(lb["titular"] or ""))
        if ta and tb and ta != tb:
            return False
        return cartoes_id._historico_coincide(conn, a, b)

    ativas = set(escolhidas)
    for contas in por_numero.values():
        if len(contas) < 2:
            continue
        vizinhos = {c: {o for o in contas if o != c and compativeis(c, o)} for c in contas}
        vistos: set[str] = set()
        for inicio in contas:
            if inicio in vistos:
                continue
            componente, pendentes = set(), [inicio]
            while pendentes:
                atual = pendentes.pop()
                if atual not in componente:
                    componente.add(atual)
                    pendentes.extend(vizinhos[atual] - componente)
            vistos |= componente
            if len(componente) < 2:
                continue
            # Só um grupo em que todos coincidem com todos: um elo solto no
            # meio uniria duas contas que nunca tiveram histórico em comum.
            if any(vizinhos[c] | {c} != componente for c in componente):
                continue
            ativas -= componente - {max(componente, key=lambda c: escolhidas[c])}
    return ativas


def mapa_apelidos(conn: sqlite3.Connection,
                  apenas: set[str] | None = None) -> dict[str, str]:
    """conta_id -> nome efetivo, compartilhado por toda a aplicação.

    "apenas" limita o calculo as contas que serao mostradas: nao faz sentido
    desempatar rotulo contra uma conta escondida, senao sobra um sufixo feio
    sem nada com que confundir na tela.

    Cartões com a mesma tag têm o mesmo nome de exibição intencionalmente.
    Somente contas bancárias recebem desambiguação de nomes repetidos.
    """
    linhas = [
        linha for linha in conn.execute("SELECT * FROM pluggy_contas")
        if apenas is None or linha["conta_id"] in apenas
    ]
    identidades = cartoes_id.identidades(conn)
    rotulos = {
        linha["conta_id"]: (
            identidades[linha["conta_id"]]["nomeExibicao"]
            if linha["subtipo"] == "CREDIT_CARD"
            else nome_da_conta(linha)
        )
        for linha in linhas
    }
    subtipos = {linha["conta_id"]: linha["subtipo"] for linha in linhas}

    def repetidos(mapa: dict[str, str]) -> set[str]:
        vistos: dict[str, int] = {}
        for rotulo in mapa.values():
            vistos[rotulo] = vistos.get(rotulo, 0) + 1
        return {rotulo for rotulo, n in vistos.items() if n > 1}

    # 1a tentativa: o subtipo separa corrente de poupanca no mesmo banco, que e
    # bem mais util do que um pedaco de id. So vale a pena quando os empatados
    # tem subtipos diferentes -- senao o sufixo so polui (dois cartoes iguais
    # nao ficam mais claros com "(Cartao)" nos dois).
    for rotulo_repetido in repetidos(rotulos):
        empatados = [c for c, r in rotulos.items()
                     if r == rotulo_repetido and subtipos.get(c) != "CREDIT_CARD"]
        distintos = {subtipos.get(c) for c in empatados}
        if len(distintos) > 1 and all(s in DESCRICAO_SUBTIPO for s in distintos):
            for conta_id in empatados:
                rotulos[conta_id] = (
                    f"{rotulo_repetido} ({DESCRICAO_SUBTIPO[subtipos[conta_id]]})"
                )

    # 2a tentativa: sobrou empate (o mesmo cartao reconectado, por exemplo).
    colidindo = repetidos({cid: rotulo for cid, rotulo in rotulos.items()
                          if subtipos.get(cid) != "CREDIT_CARD"})
    return {
        conta_id: (f"{rotulo} · {conta_id[-4:]}"
                   if rotulo in colidindo and subtipos.get(conta_id) != "CREDIT_CARD"
                   else rotulo)
        for conta_id, rotulo in rotulos.items()
    }






def _consolidar_por_grupo(
    conn: sqlite3.Connection,
    cartoes: list[dict[str, Any]],
    valores: dict[str, list[float]],
    quantidades: dict[str, list[int]],
    origens: dict[str, list[str]],
    previstas: dict[str, list[int]],
    itens: dict[str, list[dict[str, Any]]],
    componentes: dict[str, list[dict[str, float]]],
) -> tuple[list[dict[str, Any]], dict[str, set[str]]]:
    """Consolida resultados individuais já resolvidos, somente pela tag.

    A origem de cada membro e seus itens sobrevivem à consolidação. Tag não
    cria fatura conjunta nem transforma estimativas dos irmãos em oficiais.
    """
    colunas = cartoes_id.colunas(conn, {cartao["id"] for cartao in cartoes})
    por_conta = {cartao["id"]: cartao for cartao in cartoes}

    resultado: list[dict[str, Any]] = []
    contas_do_cartao: dict[str, set[str]] = {}
    for coluna in colunas:
        contas = [c for c in coluna["contas"] if c in por_conta]
        if not contas:
            continue
        destino = coluna["id"]
        contas_do_cartao[destino] = set(contas)

        valores[destino] = [
            round(sum(valores[c][i] for c in contas), 2) for i in range(12)
        ]
        quantidades[destino] = [
            sum(quantidades[c][i] for c in contas) for i in range(12)
        ]
        previstas[destino] = [
            sum(previstas[c][i] for c in contas) for i in range(12)
        ]
        componentes[destino] = [
            {balde: round(sum(componentes[c][i][balde] for c in contas), 2)
             for balde in COMPONENTES_VAZIOS}
            for i in range(12)
        ]
        origens[destino] = []
        for indice in range(12):
            presentes = {origens[c][indice] for c in contas
                         if origens[c][indice] != "vazio"}
            origens[destino].append(
                next(iter(presentes)) if len(presentes) == 1
                else "mista" if presentes else "vazio"
            )
        itens[destino] = [
            {**item, "contaId": c, "cartaoId": por_conta[c]["cartaoId"],
             "cartaoOriginal": por_conta[c]["nomeOriginal"]}
            for c in contas for item in itens.get(c, [])
        ]

        primeiro = por_conta[contas[0]]
        membros = [
            {**membro,
             "fechamento": por_conta.get(membro["contaId"], {}).get("fechamento", ""),
             "vencimento": por_conta.get(membro["contaId"], {}).get("vencimento", "")}
            for membro in coluna["membros"]
        ]
        vencimentos = sorted({por_conta[c].get("vencimento") for c in contas
                              if por_conta[c].get("vencimento")})
        resultado.append({
            "id": destino,
            "nome": coluna["nome"],
            "cor": coluna["cor"],
            "numero": coluna.get("numero", ""),
            "grupoId": destino,
            "tagId": primeiro.get("tagId"),
            "tag": primeiro.get("tag") or "",
            "contas": contas,
            "membros": membros,
            "limiteCredito": coluna["limiteCredito"],
            "limiteDisponivel": coluna["limiteDisponivel"],
            "fechamento": primeiro.get("fechamento") if len(contas) == 1 else "",
            "vencimento": vencimentos[0] if len(vencimentos) == 1 else "",
            "vencimentos": vencimentos,
            "cartoesConsolidados": (
                [m["nomeOriginal"] for m in membros] if len(contas) > 1 else []
            ),
        })
    return resultado, contas_do_cartao


def _aplicar_faturas_oficiais(
    conn: sqlite3.Connection,
    ano: int,
    valores: dict[str, list[float]],
    quantidades: dict[str, list[int]],
    origens: dict[str, list[str]],
    previstas: dict[str, list[int]],
    itens: dict[str, list[dict[str, Any]]],
    componentes: dict[str, list[dict[str, float]]],
    contas_do_cartao: dict[str, set[str]],
) -> None:
    """Sobrescreve os meses de fatura FECHADA com o total que o banco emitiu.

    pluggy_faturas.valor_total vem de GET /bills -- e o proprio valor da
    fatura, nao uma soma reconstruida das transacoes. Por isso roda por
    ultimo: e a autoridade final para todo mes que tem fatura fechada.

    Somar transacoes so acerta quando a base esta completa, e ela nem sempre
    esta: no primeiro mes importado faltam as compras anteriores ao inicio do
    sync, e ha conector que entrega as faturas sem as compras delas. Por isso
    o valor oficial nao e uma opiniao entre outras -- e a resposta.

    Fica de fora somente quando valor_total = 0, que e ambiguo ("nao coletei"
    x "nao gastou nada"): esses meses ficam para _aplicar_faturas_pagas, que
    usa o pagamento que quitou o ciclo. Valor negativo, ao contrario, e dado
    real (fatura com saldo credor) e entra normalmente.

    A fatura AINDA EM ABERTO nunca chega aqui -- ela nao existe na API
    enquanto o banco nao fecha o ciclo (ver list_bills em pluggy_sync.py),
    e por isso o mes corrente segue estimado pelas outras funcoes.
    """
    por_cartao_mes: dict[tuple[str, int], float] = {}
    for linha in conn.execute(
        """
        SELECT conta_id, competencia, SUM(valor_total) AS total
        FROM pluggy_faturas
        WHERE competencia LIKE ? AND valor_total <> 0
        GROUP BY conta_id, competencia
        """,
        (f"{ano}-%",),
    ):
        try:
            indice = int(str(linha["competencia"])[5:7]) - 1
        except ValueError:
            continue
        if not 0 <= indice < 12:
            continue
        conta_id = linha["conta_id"]
        # A chamada usa fontes individuais. A soma por tag ocorre somente
        # depois, preservando irmãos que ainda não têm valor oficial.
        for cartao_id, contas in contas_do_cartao.items():
            if conta_id in contas:
                chave = (cartao_id, indice)
                por_cartao_mes[chave] = (
                    por_cartao_mes.get(chave, 0.0) + float(linha["total"] or 0)
                )

    for (cartao_id, indice), total in por_cartao_mes.items():
        if cartao_id not in valores:
            continue
        valores[cartao_id][indice] = round(total, 2)
        origens[cartao_id][indice] = "oficial"
        # A fatura fechou: o que havia de previsto para este mes ja esta
        # dentro do total oficial, entao nao pode continuar contando junto.
        previstas[cartao_id][indice] = 0
        if cartao_id in componentes:
            componentes[cartao_id][indice] = dict(COMPONENTES_VAZIOS)
        if cartao_id in itens:
            itens[cartao_id] = [
                item for item in itens[cartao_id] if item["mes"] != indice + 1
            ]


def _dias_entre(um: str, outro: str) -> int:
    """Diferenca em dias entre duas datas ISO (AAAA-MM-DD)."""
    return (date.fromisoformat(str(um)[:10])
            - date.fromisoformat(str(outro)[:10])).days


def _aplicar_faturas_pagas(
    conn: sqlite3.Connection,
    ano: int,
    ids_cartoes: list[str],
    valores: dict[str, list[float]],
    origens: dict[str, list[str]],
) -> None:
    """Fatura sem valor na API vale o maior pagamento que a quitou.

    Duas situacoes caem aqui, e nenhuma delas tem valor oficial:

      * a fatura fechou e a API ainda nao a emitiu -- acontece todo mes, entre
        o fechamento e o /bills aparecer;
      * a API a emitiu com valor_total = 0, que alguns conectores fazem no
        historico que nao coletaram.

    Nos dois casos o pagamento e a melhor prova que existe: saiu da conta. E
    nao e palpite -- nos 14 meses de 2026 em que a API informa valor, o maior
    pagamento atribuido ao ciclo e IDENTICO a ele, nos tres cartoes.

    Duas decisoes que os dados impuseram:

    MAIOR, nao soma. O mesmo pagamento chega repetido: com duas descricoes
    ("Pagamento recebido" no dia 1o e "PAGAMENTO COM SALDO" no dia 2), ou
    literalmente duplicado (um conector manda o mesmo valor tres vezes no
    mesmo dia). Somar inflava o mes; o maior acerta. Pagamento parcial, que e
    menor, tambem fica de fora -- ele nao e o total da fatura.

    O ciclo com o fechamento MAIS PROXIMO da data do pagamento, nao o
    anterior a ela. O pagamento cai as vezes um ou dois dias antes do
    fechamento (debito automatico do saldo), as vezes dias depois; a
    proximidade acerta os dois casos, e foi o unico critério que fechou todos
    os meses conferidos.

    So entra ciclo que ja fechou: fatura ainda aberta nao foi quitada, e um
    pagamento perto do fechamento futuro nao pode virar o valor dela.
    """
    marcadores = ", ".join("?" for _ in ids_cartoes) or "NULL"
    hoje = datetime.now().strftime("%Y-%m-%d")

    # Ciclos ja fechados de cada cartao, para achar o mais proximo do
    # pagamento. Sao poucas dezenas de linhas por cartao.
    fechados: dict[str, list[tuple[str, str]]] = {}
    for linha in conn.execute(
        f"""
        SELECT conta_id, fim, competencia FROM pluggy_ciclos
        WHERE conta_id IN ({marcadores}) AND fim <= ?
        ORDER BY fim
        """,
        (*ids_cartoes, hoje),
    ):
        fechados.setdefault(linha["conta_id"], []).append(
            (linha["fim"], linha["competencia"])
        )

    def competencia_do_pagamento(conta_id: str, data: str) -> str | None:
        ciclos_conta = fechados.get(conta_id)
        if not ciclos_conta:
            return None
        dia = str(data)[:10]
        return min(
            ciclos_conta,
            key=lambda ciclo: (abs(_dias_entre(ciclo[0], dia)), ciclo[0]),
        )[1]

    pagos: dict[tuple[str, str], float] = {}
    for linha in conn.execute(
        f"""
        SELECT t.conta_id, t.data, ABS(t.valor) AS pago
        FROM pluggy_transacoes t
        WHERE t.conta_id IN ({marcadores})
          AND {EH_PAGAMENTO_FATURA}
        """,
        ids_cartoes,
    ):
        competencia = competencia_do_pagamento(linha["conta_id"], linha["data"])
        if not competencia:
            continue
        chave = (linha["conta_id"], competencia)
        pagos[chave] = max(pagos.get(chave, 0.0), float(linha["pago"] or 0))

    for (conta_id, competencia), pago in pagos.items():
        if conta_id not in valores or not competencia.startswith(f"{ano}-"):
            continue
        try:
            indice = int(competencia[5:7]) - 1
        except ValueError:
            continue
        if not 0 <= indice < 12 or pago <= 0:
            continue
        # Adiantamento não é a fatura: pagar R$ 182 antes do fechamento de uma
        # fatura de R$ 3 mil deixava o ciclo valendo R$ 182. Só conta como a
        # fatura o pagamento que cobre quase tudo (90% das compras do ciclo);
        # o resto é adiantamento, abatido em _conciliar_pagamentos_adicionais.
        compras = float(valores[conta_id][indice] or 0)
        if compras > 0 and pago < compras * 0.9:
            continue
        valores[conta_id][indice] = round(pago, 2)
        origens[conta_id][indice] = "pagamento"


def _pagamentos_pela_conta(conn, cartao_id, ja_no_cartao):
    """Pagamentos de fatura vistos na CONTA CORRENTE do mesmo banco que ainda
    não chegaram ao cartão.

    O banco costuma mostrar o débito na conta antes de o crédito aparecer no
    cartão (a Pluggy traz o cartão com atraso). Sem isso, um adiantamento
    feito ontem só abatia a fatura dias depois. Vale para qualquer banco:
    conta e cartão da mesma conexão (item), desde que a conexão tenha UM
    cartão só -- com dois não dá para saber qual fatura foi paga. Um pagamento
    que já existe no cartão (mesmo valor, até 3 dias de diferença) não entra
    de novo.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'pluggy_contas'").fetchone():
        return []   # banco de teste só com transações
    item = conn.execute("SELECT item_id FROM pluggy_contas WHERE conta_id = ?", (cartao_id,)).fetchone()
    if not item or not item[0]:
        return []
    cartoes = conn.execute(
        "SELECT COUNT(*) FROM pluggy_contas WHERE item_id = ? AND tipo = 'CREDIT'", (item[0],)).fetchone()[0]
    if cartoes != 1:
        return []
    extras = []
    for r in conn.execute(
        """SELECT t.transacao_id, t.data, ABS(t.valor) valor FROM pluggy_transacoes t
           JOIN pluggy_contas c ON c.conta_id = t.conta_id
           WHERE c.item_id = ? AND c.tipo = 'BANK' AND t.tipo = 'DEBIT'
             AND t.descricao LIKE '%FATURA%'
             AND (t.descricao LIKE '%PAGAMENTO%' OR t.descricao LIKE '%PAGTO%')""", (item[0],)):
        r = dict(r)
        if any(round(m['valor'] * 100) == round(r['valor'] * 100)
               and abs(_dias_entre(m['data'], r['data'])) <= 3 for m in ja_no_cartao):
            continue
        extras.append({'transacao_id': f"conta:{r['transacao_id']}", 'data': r['data'],
                       'status': 'POSTED', 'fatura_id': '', 'valor': r['valor'], 'pela_conta': True})
    return extras


def _conciliar_pagamentos_adicionais(conn, ano, ids_cartoes, valores, origens,
                                     componentes=None):
    """Abate crédito confirmado após quitação integral da fatura anterior.

    Só concilia o ciclo seguinte de uma fatura oficial positiva, com um
    pagamento exatamente igual ao total anterior. Não estima IOF nem presume
    que um pagamento parcial quitou a dívida. Preserva lançamentos brutos.

    `componentes` é opcional porque a conciliação vale por si: quem só quer
    auditar o abatimento não precisa montar os baldes da previsão.
    """
    conciliacoes = []
    for conta in ids_cartoes:
        movimentos = [dict(r) for r in conn.execute(
            f"SELECT t.transacao_id, t.data, t.status, t.fatura_id, ABS(t.valor) valor "
            f"FROM pluggy_transacoes t WHERE t.conta_id=? AND t.tipo='CREDIT' "
            f"AND {EH_PAGAMENTO_FATURA} ORDER BY t.data, t.transacao_id", (conta,))]
        movimentos += _pagamentos_pela_conta(conn, conta, movimentos)
        movimentos.sort(key=lambda m: (m['data'][:10], m['transacao_id']))
        for ciclo in conn.execute(
            "SELECT inicio,fim,competencia FROM pluggy_ciclos WHERE conta_id=? AND competencia LIKE ?",
            (conta, f"{ano}-%"),
        ):
            indice = int(ciclo['competencia'][5:7]) - 1
            if origens[conta][indice] not in {'aberta', 'aberta_projecao'}:
                continue
            if conn.execute("SELECT 1 FROM pluggy_faturas WHERE conta_id=? AND competencia=?",
                            (conta, ciclo['competencia'])).fetchone():
                continue
            anteriores = list(conn.execute(
                "SELECT fatura_id,valor_total FROM pluggy_faturas WHERE conta_id=? "
                "AND substr(fechamento,1,10)=? AND valor_total>0", (conta, ciclo['inicio'])))
            if len(anteriores) != 1:
                continue
            anterior = anteriores[0]
            candidatos = [m for m in movimentos
                          if ciclo['inicio'] <= m['data'][:10] < ciclo['fim']
                          and m['status'] in {'POSTED', 'PENDING'}
                          and (not m['fatura_id'] or m['fatura_id'] == anterior['fatura_id'])]
            # Pareamento um a um, apenas entre estágios diferentes. Pagamentos
            # reais de mesmo valor não são eliminados por uma simples soma/max.
            pendentes = [m for m in candidatos if m['status'] == 'PENDING']
            confirmados = [m for m in candidatos if m['status'] == 'POSTED']
            pareados = set()
            ambiguo = False
            for pendente in pendentes:
                pares = [m for m in confirmados if m['transacao_id'] not in pareados
                         and round(m['valor'] * 100) == round(pendente['valor'] * 100)
                         and abs(_dias_entre(m['data'], pendente['data'])) <= 2]
                if len(pares) > 1:
                    ambiguo = True
                    break
                if pares:
                    pareados.add(pares[0]['transacao_id'])
                    pendente['pareado'] = True
            if ambiguo:
                continue
            unicos = confirmados + [m for m in pendentes if not m.get('pareado')]
            quitacoes = [m for m in unicos if round(m['valor'] * 100) == round(anterior['valor_total'] * 100)]
            if len(quitacoes) != 1:
                continue
            quitacao = quitacoes[0]
            # Pagamentos depois da quitação abatem a fatura aberta (adiantamento).
            # Vale também o pendente que não tem par confirmado: o BTG demora a
            # confirmar, e o par pendente/confirmado já foi casado acima.
            extras = [m for m in unicos if m['transacao_id'] != quitacao['transacao_id']
                      and m['data'][:10] > quitacao['data'][:10]]
            credito = round(sum(m['valor'] for m in extras), 2)
            if credito <= 0:
                continue
            antes = round(valores[conta][indice], 2)
            valores[conta][indice] = round(antes - credito, 2)
            if componentes is not None:
                componentes[conta][indice]["abatimentos"] -= credito
            conciliacoes.append({'contaId': conta, 'mes': indice + 1,
                'cobrancas': antes, 'credito': credito, 'saldo': valores[conta][indice],
                'faturaAnteriorId': anterior['fatura_id'], 'quitacaoId': quitacao['transacao_id'],
                'pagamentosIds': [m['transacao_id'] for m in extras],
                'pagamentos': [{'data': m['data'][:10], 'valor': round(m['valor'], 2),
                                'pendente': m['status'] == 'PENDING',
                                **({'pelaConta': True} if m.get('pela_conta') else {})}
                               for m in extras]})
    return conciliacoes


def _aplicar_faturas_confirmadas(
    conn: sqlite3.Connection,
    ano: int,
    valores: dict[str, list[float]],
    origens: dict[str, list[str]],
) -> None:
    """Aplica valores de fatura aberta confirmados no banco.

    A API de Bills só informa faturas fechadas. Para uma fatura ainda aberta,
    o valor confirmado no aplicativo do banco prevalece sobre a estimativa
    formada por transações PENDING até que a fatura seja fechada pela Pluggy.
    """
    prefixo = "fatura_confirmada:"
    for linha in conn.execute(
        "SELECT chave, valor FROM app_meta WHERE chave LIKE ?",
        (f"{prefixo}%",),
    ):
        partes = str(linha["chave"]).split(":")
        if len(partes) != 4:
            continue
        _, conta_id, ano_texto, mes_texto = partes
        try:
            ano_registro = int(ano_texto)
            mes_registro = int(mes_texto)
            registro = json.loads(linha["valor"])
            if isinstance(registro, dict):
                valor_confirmado = float(registro["valor"])
                base_confirmada = float(registro["base"])
            else:
                valor_confirmado = float(registro)
                base_confirmada = valor_confirmado
        except (KeyError, TypeError, ValueError):
            continue
        if ano_registro != ano or conta_id not in valores:
            continue
        indice = mes_registro - 1
        if (
            0 <= indice < 12
            and origens[conta_id][indice] in {"aberta", "aberta_projecao"}
        ):
            variacao = valores[conta_id][indice] - base_confirmada
            valores[conta_id][indice] = round(valor_confirmado + variacao, 2)
            origens[conta_id][indice] = "confirmada"


@fin.escopo_leitura
def cartoes_payload(ano: int, agrupamento: str = "fatura") -> dict[str, Any]:
    fin.ensure_database()
    return fin.reutilizar_leitura(
        ("cartoes", ano, agrupamento), lambda: _cartoes_payload(ano, agrupamento))


def _cartoes_payload(ano: int, agrupamento: str = "fatura") -> dict[str, Any]:
    """Grade 12 meses x cartoes de credito, no mesmo formato da pagina manual
    de faturas.

    agrupamento="mes"    -> soma pelo mes em que a transacao aconteceu.
    agrupamento="fatura" -> soma por fatura (billId), exibindo o ciclo no mes
                            seguinte ao ultimo lancamento. O maior pagamento
                            quita a fatura anterior; pagamentos adicionais
                            abatem o ciclo atual.
    """
    agrupamento = "mes" if agrupamento == "mes" else "fatura"

    fin.ensure_database()
    with fin.connect() as conn:
        garantir_tabelas(conn)
        # A exclusão de uma parcela projetada é uma preferência da camada do
        # extrato, mas o card de faturas também precisa enxergá-la. Garanta a
        # tabela aqui porque esta tela pode ser aberta antes do extrato.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS extrato_projecoes_exclusoes ("
            "compra_id TEXT NOT NULL, mes_ref TEXT NOT NULL, "
            "parcela_numero INTEGER NOT NULL, criado_em TEXT NOT NULL, "
            "PRIMARY KEY (compra_id, mes_ref, parcela_numero))"
        )

        ativas = contas_ativas(conn)
        # Uma linha por CONTA de cartao; o apelido, a cor e o grupo saem do
        # registro de identidade (cartoes.py), nunca do nome que o conector
        # mandou. Cartao novo entra aqui sozinho, sem mudanca de codigo.
        identidades = cartoes_id.identidades(conn)
        cartoes = [
            {
                "id": linha["conta_id"],
                "cartaoId": identidades[linha["conta_id"]]["cartaoId"],
                "nome": identidades[linha["conta_id"]]["nomeExibicao"],
                "nomeOriginal": identidades[linha["conta_id"]]["nomeOriginal"],
                "tagId": identidades[linha["conta_id"]].get("tagId"),
                "tag": identidades[linha["conta_id"]].get("tag") or "",
                "cor": identidades[linha["conta_id"]]["cor"],
                "grupo": identidades[linha["conta_id"]]["grupo"],
                "numero": linha["numero"],
                "limiteCredito": linha["limite_credito"],
                "limiteDisponivel": linha["limite_disponivel"],
                "fechamento": linha["fechamento"],
                "vencimento": linha["vencimento"],
            }
            for linha in conn.execute(
                "SELECT * FROM pluggy_contas WHERE subtipo = 'CREDIT_CARD' "
                "ORDER BY nome"
            )
            if linha["conta_id"] in ativas
            and linha["conta_id"] in identidades
        ]

        ids_cartoes = sorted(cartao["id"] for cartao in cartoes)
        marcadores = ", ".join("?" for _ in ids_cartoes) or "NULL"

        anos = [
            linha[0]
            for linha in conn.execute(
                "SELECT DISTINCT ano FROM pluggy_transacoes "
                f"WHERE conta_id IN ({marcadores}) "
                "UNION SELECT DISTINCT CAST(SUBSTR(competencia, 1, 4) AS INTEGER) "
                "FROM pluggy_faturas "
                f"WHERE conta_id IN ({marcadores}) "
                "AND competencia GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]' ORDER BY 1",
                [*ids_cartoes, *ids_cartoes],
            )
        ]

        if agrupamento == "fatura":
            # Soma do ciclo pelo billId, sem tocar em pagamento: pagamento
            # nao compoe fatura, ele a quita. Esta soma e apenas o piso --
            # todo mes fechado e substituido depois pelo valor oficial da API
            # (_aplicar_faturas_oficiais) ou, quando a API veio zerada, pelo
            # pagamento que quitou o ciclo (_aplicar_faturas_pagas).
            consulta = f"""
                WITH transacoes_ciclo AS (
                  SELECT
                    t.*,
                    MAX(CASE WHEN NOT {EH_PAGAMENTO_FATURA} THEN t.data END)
                      OVER (PARTITION BY t.conta_id, t.fatura_id)
                      AS ultima_compra
                  FROM pluggy_transacoes t
                  WHERE t.fatura_id <> ''
                    AND t.conta_id IN ({marcadores})
                ),
                faturas AS (
                  SELECT
                    t.conta_id,
                    t.fatura_id,
                    -- Mes da fatura: a competencia que o banco emitiu.
                    -- "ultima compra + 1 mes" errava em cartao que fecha e
                    -- vence no mesmo mes, e mudava de coluna quando chegava
                    -- uma compra nova (ver ciclos.py).
                    CAST(SUBSTR(COALESCE(
                      (SELECT f.competencia FROM pluggy_faturas f
                        WHERE f.conta_id = t.conta_id
                          AND f.fatura_id = t.fatura_id),
                      STRFTIME('%Y-%m', DATE(SUBSTR(
                        COALESCE(t.ultima_compra, MAX(t.data)), 1, 7
                      ) || '-01', '+1 month'))
                    ), 1, 4) AS INTEGER) AS ano_fatura,
                    CAST(SUBSTR(COALESCE(
                      (SELECT f.competencia FROM pluggy_faturas f
                        WHERE f.conta_id = t.conta_id
                          AND f.fatura_id = t.fatura_id),
                      STRFTIME('%Y-%m', DATE(SUBSTR(
                        COALESCE(t.ultima_compra, MAX(t.data)), 1, 7
                      ) || '-01', '+1 month'))
                    ), 6, 2) AS INTEGER) AS mes_fatura,
                    SUM(
                      CASE
                        WHEN t.tipo = 'DEBIT' THEN ABS(t.valor)
                        WHEN t.tipo = 'CREDIT' AND NOT {EH_PAGAMENTO_FATURA}
                          THEN -ABS(t.valor)
                        ELSE 0
                      END
                    ) AS gasto,
                    SUM(CASE WHEN NOT {EH_PAGAMENTO_FATURA} THEN 1 ELSE 0 END)
                      AS quantidade
                  FROM transacoes_ciclo t
                  GROUP BY t.conta_id, t.fatura_id
                )
                SELECT
                  conta_id,
                  mes_fatura AS mes,
                  SUM(gasto) AS gasto,
                  SUM(quantidade) AS quantidade
                FROM faturas
                WHERE ano_fatura = ?
                GROUP BY conta_id, mes_fatura
            """
            parametros = [*ids_cartoes, ano]
        else:
            consulta = f"""
                SELECT t.conta_id, t.mes AS mes, {GASTO_LIQUIDO} AS gasto,
                       COUNT(*) AS quantidade
                FROM pluggy_transacoes t
                WHERE t.conta_id IN ({marcadores}) AND t.ano = ?
                GROUP BY t.conta_id, t.mes
            """
            parametros = [*ids_cartoes, ano]

        valores = {cartao["id"]: [0.0] * 12 for cartao in cartoes}
        quantidades = {cartao["id"]: [0] * 12 for cartao in cartoes}
        for linha in conn.execute(consulta, parametros):
            conta_id = linha["conta_id"]
            indice = int(linha["mes"]) - 1
            if conta_id in valores and 0 <= indice < 12:
                valores[conta_id][indice] = float(linha["gasto"] or 0)
                quantidades[conta_id][indice] = int(linha["quantidade"] or 0)

        if agrupamento == "fatura":
            origens, quantidades_previstas, anos_projetados, itens, componentes = (
                _completar_faturas_abertas_e_parcelas(
                    conn, ano, ids_cartoes, valores, quantidades
                )
            )
            _aplicar_faturas_confirmadas(conn, ano, valores, origens)
            # Depois da confirmacao: o pagamento e fato consumado, a
            # confirmacao foi um palpite feito enquanto a fatura estava aberta.
            _aplicar_faturas_pagas(conn, ano, ids_cartoes, valores, origens)
            anos = sorted(set(anos) | anos_projetados)
        else:
            origens = {
                conta_id: [
                    "movimento" if quantidades[conta_id][indice] else "vazio"
                    for indice in range(12)
                ]
                for conta_id in ids_cartoes
            }
            quantidades_previstas = {
                conta_id: [0] * 12 for conta_id in ids_cartoes
            }
            itens = {conta_id: [] for conta_id in ids_cartoes}
            componentes = {
                conta_id: [dict(COMPONENTES_VAZIOS) for _ in range(12)]
                for conta_id in ids_cartoes
            }

        if agrupamento == "fatura":
            _aplicar_faturas_oficiais(
                conn, ano, valores, quantidades, origens,
                quantidades_previstas, itens, componentes,
                {conta_id: {conta_id} for conta_id in ids_cartoes},
            )

        conciliacoes = (_conciliar_pagamentos_adicionais(conn, ano, ids_cartoes, valores, origens, componentes)
                        if agrupamento == "fatura" else [])

        # Retira detalhes apenas dos membros cujo valor foi substituído por
        # uma fonte completa. Os irmãos projetados de uma tag continuam lá.
        for conta_id in ids_cartoes:
            itens[conta_id] = [
                item for item in itens.get(conta_id, [])
                if 1 <= item["mes"] <= 12
                and origens[conta_id][item["mes"] - 1] in {"projecao", "aberta_projecao"}
            ]
            for indice, origem in enumerate(origens[conta_id]):
                if origem not in {"projecao", "aberta_projecao"}:
                    quantidades_previstas[conta_id][indice] = 0
                # Mes cujo valor veio de fonte completa (oficial, pagamento,
                # confirmada) nao se decompoe: o total nao e mais a soma dos
                # baldes. "aberta" sobrevive porque e a propria soma do ciclo.
                if origem not in {"aberta", "projecao", "aberta_projecao"}:
                    componentes[conta_id][indice] = dict(COMPONENTES_VAZIOS)

        # Nomes e tags só entram depois de todos os cálculos individuais.
        cartoes, contas_do_cartao = _consolidar_por_grupo(
            conn,
            cartoes,
            valores,
            quantidades,
            origens,
            quantidades_previstas,
            itens,
            componentes,
        )

    total_mes = [
        sum(valores[cartao["id"]][indice] for cartao in cartoes)
        for indice in range(12)
    ]

    return {
        "ano": ano,
        "agrupamento": agrupamento,
        "anosDisponiveis": anos,
        "cartoes": cartoes,
        "valores": valores,
        "quantidades": quantidades,
        "quantidadesPrevistas": quantidades_previstas,
        "origens": origens,
        "itens": itens,
        "componentes": componentes,
        "totalMes": total_mes,
        "totalAno": sum(total_mes),
        "conciliacoesPagamentos": conciliacoes,
    }


def categorias_resumo_payload(filtros: dict[str, Any]) -> dict[str, Any]:
    """Árvore pai → subcategorias com o gasto de cada uma.

    O total do pai soma os filhos MAIS o que caiu direto nele: uma transação
    pode ficar em "Transporte" sem passar por nenhuma subcategoria.
    """
    fin.ensure_database()
    with cam.conectar() as conn:
        garantir_tabelas(conn)
        cam.garantir_camada(conn)
        garantir_extrato_materializado(conn)
        ativas = contas_ativas(conn)
        grupos = _grupos_contas(conn, ativas)
        grupos_cartoes = _grupos_cartoes(conn, ativas)
        onde, params = _onde(filtros, ativas, grupos, grupos_cartoes)

        gasto = {
            linha["categoria_id"]: {
                "total": float(linha["total"] or 0),
                "quantidade": linha["quantidade"],
            }
            for linha in conn.execute(
                f"""
                SELECT t.categoria_id, SUM(ABS(t.valor)) AS total,
                       COUNT(*) AS quantidade
                FROM extrato_efetivo_cache t{onde}
                {'AND' if onde else 'WHERE'} t.tipo = 'DEBIT' AND t.incluida = 1
                GROUP BY t.categoria_id
                """,
                params,
            )
        }

        categorias = [
            {"id": l["id"], "nome": l["nome"], "cor": l["cor"],
             "emoji": l["emoji"] or "", "paiId": l["pai_id"]}
            for l in conn.execute(
                "SELECT id, nome, cor, emoji, pai_id FROM extrato_categorias "
                "WHERE ativo = 1 ORDER BY ordem"
            )
        ]

    def com_gasto(cat: dict) -> dict:
        g = gasto.get(cat["id"], {})
        return {**cat, "total": g.get("total", 0.0), "quantidade": g.get("quantidade", 0)}

    ids = {c["id"] for c in categorias}
    arvore = []
    for cat in categorias:
        # Órfã (pai desativado) entra como raiz para não sumir do relatório.
        if cat["paiId"] and cat["paiId"] in ids:
            continue
        filhos = sorted(
            (com_gasto(f) for f in categorias if f["paiId"] == cat["id"]),
            key=lambda f: -f["total"],
        )
        proprio = com_gasto(cat)
        arvore.append({
            **proprio,
            "totalDireto": proprio["total"],
            "quantidadeDireta": proprio["quantidade"],
            "total": proprio["total"] + sum(f["total"] for f in filhos),
            "quantidade": proprio["quantidade"] + sum(f["quantidade"] for f in filhos),
            "filhos": filhos,
        })

    arvore.sort(key=lambda c: -c["total"])
    return {"categorias": arvore, "total": sum(c["total"] for c in arvore)}


def _compras_com_parcela_real(
    conn: sqlite3.Connection,
    mes_de: str,
    mes_ate: str,
) -> dict[str, set[str]]:
    """Por competencia, as compras que ja tem parcela lancada de verdade.

    Serve para nao injetar a projecao de uma parcela em cima da parcela real
    dela. O bloqueio anterior era por MES: mes com qualquer transacao real nao
    recebia projecao nenhuma. Isso apagava a fatura inteira do mes corrente e
    do seguinte assim que caia a primeira compra do ciclo novo -- a coluna de
    Cartoes somava oito parcelas e a lista de Transacoes mostrava duas compras.

    A chave e a mesma `chave_compra` que agrupa as parcelas de uma compra, e a
    competencia sai da definicao compartilhada (ciclos.py), para a lista e a
    grade concordarem sobre em que fatura cada parcela caiu.
    """
    competencia = ciclos.expressao_competencia("t", None)
    onde = ""
    parametros: list[Any] = []
    if mes_de:
        onde += f" AND {competencia} >= ?"
        parametros.append(mes_de)
    if mes_ate:
        onde += f" AND {competencia} <= ?"
        parametros.append(mes_ate)
    saida: dict[str, set[str]] = {}
    for linha in conn.execute(
        f"""
        SELECT
          {competencia} AS competencia,
          t.conta_id, t.descricao, t.valor, t.parcela_total,
          SUBSTR(JSON_EXTRACT(
            t.raw_json, '$.creditCardMetadata.purchaseDate'), 1, 10
          ) AS compra,
          COALESCE(JSON_EXTRACT(
            t.raw_json, '$.creditCardMetadata.cardNumber'), ''
          ) AS numero_cartao
        FROM pluggy_transacoes t
        JOIN pluggy_contas c ON c.conta_id = t.conta_id
                            AND c.subtipo = 'CREDIT_CARD'
        WHERE t.tipo = 'DEBIT' AND t.parcela_total > 1{onde}
        """,
        parametros,
    ):
        if not linha["competencia"]:
            continue
        chave = "|".join(str(parte) for parte in chave_compra(linha))
        saida.setdefault(linha["competencia"], set()).add(chave)
    return saida


@fin.escopo_leitura
def extrato_payload(filtros: dict[str, Any]) -> dict[str, Any]:
    limite = min(int(filtros.get("limite") or LIMITE_PADRAO), LIMITE_MAXIMO)
    offset = max(int(filtros.get("offset") or 0), 0)
    # Modo "fatura" (default): gasto de cartao conta no mes em que a fatura
    # vence. Modo "mes": conta no mes da propria data da compra -- sem essa
    # ambiguidade, conta corrente/poupanca sao iguais nos dois modos (ver
    # _COMPETENCIA_FATURA em extrato_camada.py).
    modo = filtros.get("modo") if filtros.get("modo") in ("fatura", "mes") else "fatura"
    mes_campo_gasto = "competencia_fatura" if modo == "fatura" else "mes_ref"
    mes_de, mes_ate = _periodo(filtros)
    # As projecoes de fatura e de entrada raciocinam sobre UM mes ("este mes
    # ainda nao recebeu tudo", "esta fatura ainda esta aberta"). Num intervalo
    # de varios meses isso nao se traduz, entao ali elas ficam desligadas --
    # a tira de evolucao continua mostrando cada mes projetado.
    mes_filtro = mes_de if mes_de and mes_de == mes_ate else ""

    fin.ensure_database()
    with cam.conectar() as conn:
        garantir_tabelas(conn)
        cam.garantir_camada(conn)
        ativas = contas_ativas(conn)
        apelidos = mapa_apelidos(conn, ativas)
        grupos = _grupos_contas(conn, ativas)
        grupos_cartoes = _grupos_cartoes(conn, ativas)
        identidades = cartoes_id.identidades(conn)
        # Parcelas projetadas só entram para os cartões escolhidos; sem cartão
        # escolhido, para todos -- a não ser que o filtro seja só de contas.
        cartoes_sel = _lista_filtro(filtros.get("cartao"))
        if cartoes_sel in ([], ["todos"]):
            fontes_filtro_cartao = (set() if (not cartoes_sel and _lista_filtro(filtros.get("conta")))
                                    else cartoes_id.fontes_ativas(conn) & ativas)
        elif cartoes_sel == ["nenhum"]:
            fontes_filtro_cartao = set()
        else:
            fontes_filtro_cartao = set().union(*(grupos_cartoes.get(c, set()) for c in cartoes_sel))

        # A view aplica todas as regras e é cara. A cópia materializada é
        # compartilhada entre aberturas e invalidada pela assinatura das
        # transações, regras, mapeamentos e edições que a alimentam.
        garantir_extrato_materializado(conn)
        onde, params = _onde(
            filtros, ativas, grupos, grupos_cartoes, mes_campo=mes_campo_gasto
        )
        onde_entradas, params_entradas = _onde(
            filtros, ativas, grupos, grupos_cartoes,
            mes_campo="competencia_entrada"
        )

        marcadores = ", ".join("?" for _ in ativas) or "NULL"
        total_geral = conn.execute(
            f"SELECT COUNT(*) FROM pluggy_transacoes WHERE conta_id IN ({marcadores})",
            sorted(ativas),
        ).fetchone()[0]

        # Duas contagens diferentes de proposito: a tabela lista tudo que casa
        # com o filtro (inclusive o que esta fora dos calculos), mas entradas,
        # saidas e resultado so olham incluida = 1.
        resumo = conn.execute(
            f"""
            SELECT COUNT(*) AS no_filtro,
                   COALESCE(SUM(t.incluida), 0) AS quantidade,
                   COALESCE(SUM(CASE WHEN t.incluida = 1 AND t.tipo = 'DEBIT'
                                     THEN ABS(t.valor) END), 0) AS saidas,
                   COALESCE(SUM(CASE WHEN t.incluida = 0 THEN 1 END), 0) AS ignoradas
            FROM extrato_efetivo_cache t{onde}
            """,
            params,
        ).fetchone()

        entrada_linha = conn.execute(
            f"""
            SELECT COALESCE(SUM(ABS(t.valor)), 0) AS total, COUNT(*) AS qtd
            FROM extrato_efetivo_cache t{onde_entradas}
            {'AND' if onde_entradas else 'WHERE'}
              t.incluida = 1 AND t.tipo = 'CREDIT' AND t.entrada_considerada = 1
              AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                              WHERE x.transacao_id = t.transacao_id)
            """,
            params_entradas,
        ).fetchone()
        entrada_total = entrada_linha["total"]
        entrada_qtd = int(entrada_linha["qtd"] or 0)

        # Série mensal para o cabeçalho da tela. O período selecionado não
        # limita a série; os demais filtros (conta, cartão, categoria etc.)
        # continuam valendo, para a evolução refletir o contexto atual.
        filtros_evolucao = {**filtros, "mes": "", "mesDe": "", "mesAte": ""}
        onde_evolucao, params_evolucao = _onde(
            filtros_evolucao, ativas, grupos, grupos_cartoes, mes_campo=mes_campo_gasto
        )
        onde_evolucao_entradas, params_evolucao_entradas = _onde(
            filtros_evolucao, ativas, grupos, grupos_cartoes,
            mes_campo="competencia_entrada",
        )
        # A serie usa o mesmo campo de mes que o filtro (vencimento de fatura
        # no modo "fatura", data da compra no modo "mes"): agrupar por um e
        # filtrar por outro deixaria a barra de um mes vazia enquanto a lista
        # embaixo mostra a fatura/compra inteira daquele mes.
        evolucao: dict[str, dict[str, float | int]] = {}
        for linha in conn.execute(
            f"""
            SELECT t.{mes_campo_gasto} AS mes_ref,
                   COALESCE(SUM(CASE WHEN t.incluida = 1 AND t.tipo = 'DEBIT'
                                     THEN ABS(t.valor) END), 0) AS saidas,
                   COUNT(*) AS quantidade
            FROM extrato_efetivo_cache t{onde_evolucao}
            GROUP BY t.{mes_campo_gasto}
            ORDER BY t.{mes_campo_gasto}
            """,
            params_evolucao,
        ):
            evolucao[linha["mes_ref"]] = {
                "entradas": 0.0, "qtdEntradas": 0,
                "saidas": float(linha["saidas"] or 0),
                "quantidade": int(linha["quantidade"] or 0),
            }
        for linha in conn.execute(
            f"""
            SELECT t.competencia_entrada AS mes_ref,
                   COALESCE(SUM(ABS(t.valor)), 0) AS entradas,
                   COUNT(*) AS qtd
            FROM extrato_efetivo_cache t{onde_evolucao_entradas}
            {'AND' if onde_evolucao_entradas else 'WHERE'}
              t.incluida = 1 AND t.tipo = 'CREDIT'
              AND t.entrada_considerada = 1
              AND t.competencia_entrada IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                              WHERE x.transacao_id = t.transacao_id)
            GROUP BY t.competencia_entrada
            ORDER BY t.competencia_entrada
            """,
            params_evolucao_entradas,
        ):
            item = evolucao.setdefault(
                linha["mes_ref"], {"entradas": 0.0, "qtdEntradas": 0, "saidas": 0.0, "quantidade": 0}
            )
            item["entradas"] = float(linha["entradas"] or 0)
            item["qtdEntradas"] = int(linha["qtd"] or 0)

        # Projecao de entradas: mes corrente ou futuro cujas 4 entradas de
        # salario esperadas ainda nao aconteceram todas usa a media do ano em
        # vez do valor parcial recebido ate agora -- ver ENTRADAS_ESPERADAS_POR_MES.
        # So faz sentido na visao sem filtro estreito (conta/cartao/categoria
        # etc.): filtrado, "entradas" pode nem existir na fatia escolhida, e
        # tirar media dali so inventaria numero.
        mes_atual = datetime.now().strftime("%Y-%m")
        sem_filtro_estreito = not any(
            filtros.get(k) for k in ("conta", "cartao", "categoria", "status", "tipo", "busca")
        )
        # Projeções são saídas de cartão. Status bancário filtra somente
        # lançamentos recebidos; PROJECTED não equivale a PENDING/POSTED.
        permite_projecao_cartoes = (
            modo == "fatura"
            and filtros.get("tipo") != "CREDIT"
            and not filtros.get("status")
        )
        # Lista aberta (sem período nem busca): projeção só até o mês atual.
        # Com o horizonte inteiro, "mais recentes" começava em 2027; cada
        # projeção futura aparece quando o mês dela é escolhido (ou numa
        # busca, que responde "quantas parcelas desta compra faltam").
        teto_projecao = (
            "" if (filtros.get("mesDe") or filtros.get("mesAte") or (filtros.get("busca") or "").strip())
            else datetime.now().strftime("%Y-%m"))
        busca_termo = (filtros.get("busca") or "").strip().casefold()
        # Cadastrado manualmente na tela de Entradas ("valor esperado"), tem
        # prioridade sobre a media: quem cadastrou sabe quanto espera receber
        # melhor do que uma media de meses passados, principalmente logo apos
        # um reajuste de salario, quando a media ainda carrega o valor antigo.
        valor_esperado_manual = cam.valor_esperado_entradas(conn)

        def media_entradas_completas(ano: str, excluir: str | None = None) -> float | None:
            valores = [
                it["entradas"] for m, it in evolucao.items()
                if m[:4] == ano and m != excluir
                   and it["qtdEntradas"] >= ENTRADAS_ESPERADAS_POR_MES
            ]
            return sum(valores) / len(valores) if valores else None

        def projetar(mes_ref: str, entradas_reais: float, qtd: int,
                     tem_atividade: bool) -> tuple[float, float, bool, str]:
            """(entradas a usar, entradas realmente recebidas, projetou?, origem)."""
            if (sem_filtro_estreito and mes_ref >= mes_atual
                    and qtd < ENTRADAS_ESPERADAS_POR_MES and tem_atividade):
                if valor_esperado_manual is not None:
                    return valor_esperado_manual, entradas_reais, True, "manual"
                media = media_entradas_completas(mes_ref[:4], excluir=mes_ref)
                if media is not None:
                    return media, entradas_reais, True, "media"
            return entradas_reais, entradas_reais, False, ""

        # Usa as parcelas de Cartões como fonte única das projeções.
        # Os itens filtrados alimentam lista, resumo, categorias e evolução.
        # Continua nos anos seguintes enquanto houver parcelas conhecidas.
        projecoes_cartoes: list[dict[str, Any]] = []
        if permite_projecao_cartoes:
            ano_base = int(mes_atual[:4])
            for ano_projecao in range(ano_base, ano_base + ANOS_PROJECAO_MAX):
                try:
                    payload_ano = cartoes_payload(ano_projecao, "fatura")
                except Exception:
                    break
                # O ano corrente entra sempre (tem o historico real); os
                # seguintes so se de fato sobrou parcela caindo neles.
                if ano_projecao > ano_base and not any(
                    total > 0 for total in payload_ano["totalMes"]
                ):
                    break
                projecoes_cartoes.append(payload_ano)

        # So a categoria-pai aparece aqui -- uma transacao na subcategoria
        # "Livraria e educacao" soma dentro de "Compras". A lista de
        # Transacoes e para varrer de relance; navegar a arvore com pai e
        # filho e o trabalho da tela de Categorias.
        por_categoria = [
            {
                "categoriaId": linha["categoria_id"],
                "categoria": linha["nome"],
                "cor": linha["cor"],
                "emoji": linha["emoji"] or "",
                "total": linha["total"],
                "quantidade": linha["quantidade"],
            }
            for linha in conn.execute(
                f"""
                SELECT raiz.id AS categoria_id, raiz.nome, raiz.cor, raiz.emoji,
                       SUM(ABS(t.valor)) AS total, COUNT(*) AS quantidade
                FROM extrato_efetivo_cache t
                LEFT JOIN extrato_categorias filho ON filho.id = t.categoria_id
                LEFT JOIN extrato_categorias raiz
                       ON raiz.id = COALESCE(filho.pai_id, t.categoria_id){onde}
                {'AND' if onde else 'WHERE'} t.tipo = 'DEBIT' AND t.incluida = 1
                GROUP BY raiz.id
                ORDER BY total DESC
                """,
                params,
            )
        ]

        # Com uma categoria filtrada, a lista ganha as subcategorias dela
        # embaixo do pai -- mesmo desenho da tela de Categorias. Sem filtro a
        # lista segue so com os pais: navegar a arvore inteira aqui e o
        # trabalho da outra tela.
        #
        # O pai vem por COALESCE(pai_id, id) da categoria filtrada, entao
        # filtrar direto por uma SUBcategoria tambem funciona -- a lista
        # mostra o pai dela com so aquela subcategoria embaixo, em vez de
        # ficar com o pai pelado e nenhuma pista de onde voce esta.
        filhos_por_pai: dict[str, list[dict[str, Any]]] = {}
        cats_filtro = _lista_filtro(filtros.get("categoria"))
        excluir_cats = bool(filtros.get("categoriaExcluir"))
        cat_unica = cats_filtro[0] if len(cats_filtro) == 1 and not excluir_cats else ""
        if cat_unica:
            for linha in conn.execute(
                f"""
                SELECT filho.id AS categoria_id, filho.nome, filho.cor,
                       filho.emoji, filho.pai_id,
                       SUM(ABS(t.valor)) AS total, COUNT(*) AS quantidade
                FROM extrato_efetivo_cache t
                JOIN extrato_categorias filho ON filho.id = t.categoria_id{onde}
                {'AND' if onde else 'WHERE'} t.tipo = 'DEBIT' AND t.incluida = 1
                  AND filho.pai_id = (
                      SELECT COALESCE(pai_id, id) FROM extrato_categorias
                       WHERE id = ?
                  )
                GROUP BY filho.id
                ORDER BY total DESC
                """,
                [*params, cat_unica],
            ):
                filhos_por_pai.setdefault(linha["pai_id"], []).append({
                    "categoriaId": linha["categoria_id"],
                    "categoria": linha["nome"],
                    "cor": linha["cor"],
                    "emoji": linha["emoji"] or "",
                    "total": linha["total"],
                    "quantidade": linha["quantidade"],
                })
            por_categoria = [
                {**item, "filhos": filhos_por_pai.get(item["categoriaId"], [])}
                for item in por_categoria
            ]

        # Itens projetados (parcelas futuras de cartao) que caem no filtro
        # atual. Nunca somem nem substituem dado real: entram ao lado dele,
        # menos a parcela cuja compra ja tem lancamento real naquela mesma
        # fatura. Sem periodo selecionado (ex.: busca por texto "Olympikus" em
        # Todo periodo) varre os 12 meses; com periodo, so o que cai dentro.
        transacoes_extra: list[dict[str, Any]] = []
        por_categoria_extra: list[dict[str, Any]] = []
        reais_por_mes = _compras_com_parcela_real(conn, "", "")
        pares = []
        if (
            permite_projecao_cartoes
            and projecoes_cartoes
        ):
            for payload_ano in projecoes_cartoes:
                ano_projecao_itens = payload_ano["ano"]
                for cartao in payload_ano["cartoes"]:
                    for item in payload_ano["itens"].get(cartao["id"], []):
                        if item["contaId"] not in fontes_filtro_cartao:
                            continue
                        # Hábitos e recorrências são estimativa de gasto, não
                        # lançamento: ficam nas faturas previstas e em Contas
                        # Fixas, fora da lista de transações.
                        if item.get("recorrente"):
                            continue
                        mes_ref_item = f"{ano_projecao_itens}-{item['mes']:02d}"
                        if busca_termo and busca_termo not in item["descricao"].casefold():
                            continue
                        # Nao injeta projecao em cima da parcela REAL da
                        # mesma compra. O bloqueio era por mes -- mes com
                        # qualquer transacao real nao recebia projecao --, e
                        # com isso a fatura aberta perdia todas as parcelas
                        # tao logo caisse a primeira compra do ciclo.
                        if item["compraId"] in reais_por_mes.get(
                            mes_ref_item, ()
                        ):
                            continue
                        pares.append((cartao, item, mes_ref_item))

        # Recorrentes fora do cartão também não entram na lista (ver acima).
        if pares:
            base_ids = sorted({item["transacaoBaseId"] for _, item, _ in pares})
            categorias_base: dict[str, dict[str, Any]] = {}
            if base_ids:
                marcadores_base = ", ".join("?" for _ in base_ids)
                for linha_cat in conn.execute(
                    f"""
                    SELECT t.transacao_id, t.categoria_id, t.conta_id,
                           cat.nome AS categoria_nome,
                           cat.cor AS categoria_cor,
                           cat.emoji AS categoria_emoji,
                           raiz.id AS raiz_id, raiz.nome AS raiz_nome,
                           raiz.cor AS raiz_cor, raiz.emoji AS raiz_emoji
                    FROM extrato_efetivo_cache t
                    LEFT JOIN extrato_categorias cat ON cat.id = t.categoria_id
                    LEFT JOIN extrato_categorias raiz
                           ON raiz.id = COALESCE(cat.pai_id, t.categoria_id)
                    WHERE t.transacao_id IN ({marcadores_base})
                    """,
                    base_ids,
                ):
                    categorias_base[linha_cat["transacao_id"]] = {
                        "contaId": linha_cat["conta_id"],
                        "id": linha_cat["categoria_id"],
                        "nome": linha_cat["categoria_nome"] or "Outros",
                        "cor": linha_cat["categoria_cor"] or "#9ba1ab",
                        "emoji": linha_cat["categoria_emoji"] or "",
                        "raizId": linha_cat["raiz_id"],
                        "raizNome": linha_cat["raiz_nome"] or "Outros",
                        "raizCor": linha_cat["raiz_cor"] or "#9ba1ab",
                        "raizEmoji": linha_cat["raiz_emoji"] or "",
                    }
            agregados_categoria: dict[str, dict[str, Any]] = {}
            for cartao, item, mes_ref_item in pares:
                if conn.execute(
                    "SELECT 1 FROM extrato_projecoes_exclusoes "
                    "WHERE compra_id=? AND mes_ref=? AND parcela_numero=?",
                    (item.get("compraId"), mes_ref_item, item.get("parcelaAtual")),
                ).fetchone():
                    continue
                categoria = categorias_base.get(item["transacaoBaseId"]) or {
                    "contaId": "",
                    "id": None, "nome": "Outros", "cor": "#9ba1ab", "emoji": "",
                    "raizId": None, "raizNome": "Outros", "raizCor": "#9ba1ab",
                    "raizEmoji": "",
                }
                if cats_filtro and (bool({categoria["id"], categoria["raizId"]} & set(cats_filtro))
                                    == excluir_cats):
                    continue
                valor = round(float(item["valor"]), 2)
                mensal = evolucao.setdefault(mes_ref_item, {
                    "entradas": 0.0, "qtdEntradas": 0,
                    "saidas": 0.0, "quantidade": 0,
                })
                mensal["saidas"] += valor
                mensal["quantidade"] += 1
                mensal["saidasEstimativa"] = True
                if mes_de and mes_ref_item < mes_de:
                    continue
                if mes_ate and mes_ref_item > mes_ate:
                    continue
                if teto_projecao and mes_ref_item > teto_projecao:
                    continue
                transacoes_extra.append({
                    "id": (
                        f"projetada:{item['compraId'] if item.get('recorrente') else item['transacaoBaseId']}:"
                        f"{mes_ref_item}:{item['parcelaAtual']}"
                    ),
                    "compraId": item.get("compraId"),
                    "data": item.get("data") or f"{mes_ref_item}-01",
                    "mesRef": mes_ref_item,
                    "descricao": item["descricao"],
                    "valor": valor,
                    "valorNormalizado": -valor,
                    "moeda": "BRL",
                    "tipo": "DEBIT",
                    "status": "PROJECTED",
                    "categoriaOriginal": "",
                    "categoria": categoria,
                    "origemCategorizacao": "projetada",
                    "incluidaNosCalculos": True,
                    "motivoExclusao": None,
                    "entradaConsiderada": False,
                    "editadaManualmente": False,
                    "parcelaNumero": item["parcelaAtual"],
                    "parcelaTotal": item["parcelaTotal"],
                    "faturaId": "",
                    "contaId": item["contaId"],
                    "contaNome": apelidos.get(item["contaId"], cartao["nome"]),
                    **_dados_instrumento(item["contaId"], identidades),
                    "contaSubtipo": "CREDIT_CARD" if item.get("noCartao", True) else "CHECKING_ACCOUNT",
                    # Parcela projetada é sempre de cartão: o rótulo sai só da
                    # identidade, sem método de pagamento nem conta bancária.
                    "rotuloInstrumento": rotulo_instrumento(
                        cartao=identidades.get(item["contaId"]), conta_raw=None, metodo=None,
                        conta_nome=apelidos.get(item["contaId"], cartao["nome"]), tags={}),
                    "projetada": True,
                    "recorrente": item.get("recorrente", False),
                })
                chave_categoria = categoria["raizId"] or "outros"
                agregado = agregados_categoria.setdefault(chave_categoria, {
                    "categoriaId": categoria["raizId"],
                    "categoria": categoria["raizNome"],
                    "cor": categoria["raizCor"],
                    "emoji": categoria["raizEmoji"],
                    "total": 0.0,
                    "quantidade": 0,
                })
                agregado["total"] += valor
                agregado["quantidade"] += 1
                if cat_unica and categoria["id"] != categoria["raizId"]:
                    filhos = filhos_por_pai.setdefault(categoria["raizId"], [])
                    filho = next((f for f in filhos if f["categoriaId"] == categoria["id"]), None)
                    if filho is None:
                        filho = {"categoriaId": categoria["id"], "categoria": categoria["nome"],
                                 "cor": categoria["cor"], "emoji": categoria["emoji"],
                                 "total": 0.0, "quantidade": 0}
                        filhos.append(filho)
                    filho["total"] += valor
                    filho["quantidade"] += 1
            transacoes_extra.sort(key=lambda t: t["data"], reverse=True)
            por_categoria_extra = sorted(
                agregados_categoria.values(),
                key=lambda item: item["total"],
                reverse=True,
            )

        # Pagina a sequência projetadas + reais; os agregados usam o conjunto
        # completo do filtro e permanecem iguais em todas as páginas.
        ordem = ORDENS_EXTRATO.get(filtros.get("ordem") or "", ORDENS_EXTRATO["recente"])
        # Projetadas e reais se misturam em qualquer ordem -- cada projeção no
        # seu lugar do tempo, e não empilhada no topo. A página sai de uma
        # lista única: busca as reais até o fim desta página, junta, ordena e
        # corta. As projetadas são poucas.
        pagina_extra = []
        limite_reais, offset_reais = offset + limite, 0
        linhas = conn.execute(
            f"""
            SELECT t.transacao_id, t.data, t.mes_ref, t.descricao, t.valor,
                   CASE WHEN t.tipo = 'DEBIT' THEN -ABS(t.valor)
                        ELSE ABS(t.valor) END AS valor_normalizado,
                   t.moeda, t.tipo, t.status,
                   t.categoria_original, t.categoria_id,
                   t.origem_categorizacao, t.incluida, t.motivo_exclusao,
                   t.entrada_considerada, t.editada_manualmente,
                   cat.nome AS categoria_nome, cat.cor AS categoria_cor,
                   cat.emoji AS categoria_emoji,
                   t.parcela_numero, t.parcela_total, t.fatura_id, t.competencia_fatura,
                   c.nome AS conta_nome, c.subtipo AS conta_subtipo,
                   t.conta_id, c.raw_json AS conta_raw,
                   json_extract(pt.raw_json, '$.paymentData.paymentMethod') AS metodo_pagamento
            FROM extrato_efetivo_cache t
            JOIN pluggy_contas c ON c.conta_id = t.conta_id
            LEFT JOIN pluggy_transacoes pt ON pt.transacao_id = t.transacao_id
            LEFT JOIN extrato_categorias cat ON cat.id = t.categoria_id{onde}
            ORDER BY {ordem[0]}
            LIMIT ? OFFSET ?
            """,
            [*params, limite_reais, offset_reais],
        ).fetchall()
        # Uma vez por página, com a conexão ainda aberta.
        tags_banco = tags_por_banco(conn, identidades)


    transacoes = [
        {
            "id": linha["transacao_id"],
            "data": data_local(linha["data"]),
            "mesRef": linha["mes_ref"],
            "competenciaFatura": linha["competencia_fatura"],
            "descricao": linha["descricao"],
            "valor": linha["valor"],
            "valorNormalizado": linha["valor_normalizado"],
            "moeda": linha["moeda"],
            "tipo": linha["tipo"],
            "status": linha["status"],
            "categoriaOriginal": linha["categoria_original"] or "",
            "categoria": {
                "id": linha["categoria_id"],
                "nome": linha["categoria_nome"] or "Outros",
                "cor": linha["categoria_cor"] or "#9ba1ab",
                "emoji": linha["categoria_emoji"] or "",
            },
            "origemCategorizacao": linha["origem_categorizacao"],
            "incluidaNosCalculos": bool(linha["incluida"]),
            "motivoExclusao": linha["motivo_exclusao"],
            "entradaConsiderada": bool(linha["entrada_considerada"]),
            "editadaManualmente": bool(linha["editada_manualmente"]),
            "parcelaNumero": linha["parcela_numero"],
            "parcelaTotal": linha["parcela_total"],
            "faturaId": linha["fatura_id"],
            "contaId": linha["conta_id"],
            "contaNome": apelidos.get(linha["conta_id"], linha["conta_nome"]),
            **_dados_instrumento(linha["conta_id"], identidades),
            "contaSubtipo": linha["conta_subtipo"],
            "rotuloInstrumento": rotulo_instrumento(
                cartao=identidades.get(linha["conta_id"]),
                conta_raw=linha["conta_raw"], metodo=linha["metodo_pagamento"],
                conta_nome=apelidos.get(linha["conta_id"], linha["conta_nome"]),
                tags=tags_banco),
        }
        for linha in linhas
    ]

    transacoes = sorted(transacoes_extra + transacoes, key=ordem[1])[offset:offset + limite]
    if por_categoria_extra:
        # Mescla por categoria: com mes unico selecionado o real ja vem
        # vazio (mes sem transacao), mas numa busca sem mes o real pode ter
        # entradas de outros meses -- soma em vez de substituir.
        por_categoria_mapa = {item["categoriaId"]: dict(item) for item in por_categoria}
        for extra in por_categoria_extra:
            chave = extra["categoriaId"]
            if chave in por_categoria_mapa:
                por_categoria_mapa[chave]["total"] += extra["total"]
                por_categoria_mapa[chave]["quantidade"] += extra["quantidade"]
            else:
                por_categoria_mapa[chave] = dict(extra)
        por_categoria = sorted(
            por_categoria_mapa.values(), key=lambda item: item["total"], reverse=True
        )

    if cat_unica:
        por_categoria = [
            {**item, "filhos": sorted(filhos_por_pai.get(item["categoriaId"], []),
                                     key=lambda f: f["total"], reverse=True)}
            for item in por_categoria
        ]

    saidas = float(resumo["saidas"])
    saidas_estimativa = False
    if transacoes_extra:
        # Parcela projetada que entrou na lista soma no resumo, sempre. Antes
        # isso valia so para periodo de varios meses: com um mes selecionado, o
        # resumo usava a projecao apenas se o mes estivesse INTEIRAMENTE vazio.
        # Resultado: a fatura do mes corrente aparecia listada com dez parcelas
        # e resumida como duas compras, porque o ciclo novo ja tinha duas
        # compras reais.
        saidas += sum(item["valor"] for item in transacoes_extra)
        saidas_estimativa = True
    # A mesma projecao da serie, para o mes unico selecionado no filtro: sem
    # isto, escolher setembro no seletor mostraria a mesma queda que a tira de
    # evolucao ja nao mostra mais.
    entradas_usar, entradas_recebidas, entradas_estimativa, entradas_origem = projetar(
        mes_filtro, float(entrada_total), entrada_qtd,
        bool(resumo["quantidade"] or saidas),
    )

    total_filtrado = resumo["no_filtro"] + len(transacoes_extra)
    return {
        "total": total_geral,
        "totalFiltrado": total_filtrado,
        "resumo": {
            "entradas": entradas_usar,
            "entradasRecebidas": entradas_recebidas,
            "entradasEstimativa": entradas_estimativa,
            "entradasOrigem": entradas_origem,
            "saidas": saidas,
            "saidasEstimativa": saidas_estimativa,
            "resultado": entradas_usar - saidas,
            # Conta o que a lista mostra, projecao inclusa -- senao o
            # cabecalho dizia "2 transacoes" acima de doze linhas.
            "quantidade": resumo["quantidade"] + len(transacoes_extra),
            "ignoradas": resumo["ignoradas"],
        },
        "porCategoria": por_categoria,
        "evolucaoMensal": _serie_com_projecao(evolucao, projetar),
        "transacoes": transacoes,
        "limite": limite,
        "offset": offset,
        "temMais": offset + len(transacoes) < total_filtrado,
    }
