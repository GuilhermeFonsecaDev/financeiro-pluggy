"""Camada local sobre as transacoes da Pluggy.

A transacao importada nunca e alterada. Tudo que o usuario decide -- categoria,
regras, exclusao dos calculos -- vive em tabelas proprias com prefixo
"extrato_". Assim uma nova sincronizacao nunca apaga trabalho manual.

Categoria efetiva, em ordem de precedencia:
    edicao manual > regra do usuario > traducao da categoria Pluggy > Outros

Participacao nos calculos, em ordem de precedencia:
    decisao manual > exclusao automatica por regra > incluida

calculo_override tem tres estados: NULL (automatico), 0 (fora), 1 (forcar
inclusao). Por isso uma transferencia propria sai dos calculos sozinha mas pode
ser reincluida na mao.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import unicodedata
from datetime import date
from functools import lru_cache

import banco as fin
import condicoes as cond
import ciclos

CATEGORIA_PADRAO = "outros"


# --------------------------------------------------------------------------
# Normalizacao usada nas comparacoes de regra (sem caixa, sem acento)
# --------------------------------------------------------------------------

def normalizar(valor: object) -> str:
    return _normalizar_texto(str(valor or ""))


@lru_cache(maxsize=16384)
def _normalizar_texto(valor: str) -> str:
    # Regras e descrições se repetem milhares de vezes na mesma consulta SQL.
    # Cache apenas da função pura; alterações nos dados não exigem invalidação.
    texto = unicodedata.normalize("NFKD", valor)
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch))
    return " ".join(texto.casefold().split())


def conectar() -> sqlite3.Connection:
    """Conexao do projeto + a funcao norm() usada pela view extrato_efetivo."""
    conn = fin.connect()
    conn.create_function("norm", 1, normalizar, deterministic=True)
    cond.registrar(conn)
    return conn


# --------------------------------------------------------------------------
# Categorias canonicas
# --------------------------------------------------------------------------
# As oito primeiras usam, sem alterar, os hexes da paleta categorica de
# referencia do skill de dataviz (coluna dark), cuja validacao esta documentada
# para a superficie escura: pior par adjacente CVD dE 8.4 e visao normal 19.3.
# Ficam com as categorias de despesa que mais aparecem no grafico de barras.
#
# Da nona em diante sao passos das mesmas familias de cor. Elas sao estaveis e
# distintas, mas NAO passam pelo mesmo gate de daltonismo -- por isso o chip
# sempre mostra o nome da categoria junto da cor: identidade nunca depende so
# da cor.
#   id, nome, cor, pai_id (None = e uma categoria pai)
#
# Os ids nunca mudam: extrato_ajustes.categoria_id_manual aponta para eles, e
# renomear um id apagaria edicao manual do usuario. A hierarquia foi montada por
# cima dos ids que ja existiam; so os pais que faltavam foram criados.
#
# Nenhuma cor muito escura: tom escuro sobre fundo escuro vira mancha, some no
# chip pequeno e nao alcanca contraste. Subcategoria usa um passo mais claro da
# familia do pai, para a leitura ficar obvia.
CATEGORIAS: list[tuple[str, str, str, str | None, str]] = [
    # id, nome, cor, pai_id, emoji
    # --- pais ---------------------------------------------------------------
    ("alimentacao", "Alimentação", "#e8794a", None, ""),
    ("transporte", "Transporte", "#2bb98a", None, ""),
    ("automotivo", "Automotivo", "#f0883e", None, ""),
    ("compras", "Compras", "#d9a520", None, ""),
    ("saude", "Saúde", "#e66767", None, ""),
    ("servicos", "Serviços", "#3fb98a", None, ""),
    ("servicos_digitais", "Serviços digitais", "#d55181", None, ""),
    ("moradia", "Moradia", "#4a95ea", None, ""),
    ("seguros", "Seguros", "#e0a63a", None, ""),
    ("lazer", "Lazer", "#9085e9", None, ""),
    ("impostos", "Impostos e taxas", "#c9a227", None, ""),
    ("emprestimos", "Empréstimos e financiamentos", "#c47f56", None, ""),
    ("transferencias", "Transferências", "#7aa5c4", None, ""),
    ("investimentos", "Investimentos", "#2fa36b", None, ""),
    ("receitas", "Receitas", "#4fcf7d", None, ""),
    (CATEGORIA_PADRAO, "Outros", "#9ba1ab", None, ""),

    # --- subcategorias ------------------------------------------------------
    ("supermercado", "Supermercado", "#f09468", "alimentacao", "🛒"),
    ("restaurantes", "Restaurantes", "#f5ab86", "alimentacao", "🍴"),
    ("delivery", "Delivery", "#f8c4ab", "alimentacao", "🛵"),

    ("combustivel", "Postos de combustível", "#f5a56b", "automotivo", "⛽"),
    ("veiculo", "Manutenção de veículo", "#f8c39c", "automotivo", "🔧"),

    ("vestuario", "Roupas", "#e5b843", "compras", "👕"),
    ("pets", "Pet", "#eecb70", "compras", "🐾"),
    ("educacao", "Livraria e educação", "#f4dc9c", "compras", "📚"),

    ("farmacia", "Farmácia", "#ee8585", "saude", "💊"),
    ("academia", "Academia", "#f4a5a5", "saude", "🏋️"),

    ("telecom", "Telecomunicações", "#6dc9a5", "servicos", "📶"),

    ("assinaturas", "Streaming e apps", "#e07ba1", "servicos_digitais", "🎬"),

    ("viagem", "Viagem", "#aba2ef", "lazer", "✈️"),

    ("tarifas", "Tarifas bancárias", "#d9b95c", "impostos", "🏦"),

    ("transferencia_propria", "Transferência própria", "#9dbdd4", "transferencias", "👤"),
    ("fatura", "Pagamento de cartão de crédito", "#7d8fa6", "transferencias", "💳"),

    ("rendimentos", "Rendimentos", "#5cc294", "investimentos", "💹"),

    ("renda", "Renda", "#7ddba0", "receitas", "💵"),
    ("cashback", "Cashback", "#a3e6bd", "receitas", "🎁"),
]

# Sugestões no seletor de emoji da tela de categorias.
EMOJIS_SUGERIDOS = [
    "🍽️", "🛒", "🍴", "🛵", "☕", "🍺", "🚌", "🚗", "⛽", "🔧", "🅿️", "🚕",
    "🛍️", "👕", "👟", "🐾", "📚", "🎓", "🩺", "💊", "🏋️", "🧘", "🧰", "📶",
    "💻", "🎬", "🎮", "🎵", "🏠", "💡", "💧", "🛡️", "🎉", "✈️", "🏖️", "🎁",
    "🧾", "🏦", "🏛️", "🔁", "👤", "💳", "📈", "💹", "💰", "💵", "📌", "⭐",
]

# Traducao das categorias que a Pluggy manda hoje. Categoria nova e desconhecida
# cai em Outros automaticamente (a resolucao usa COALESCE ate o padrao).
MAPEAMENTO: dict[str, str] = {
    "Groceries": "supermercado",
    "Eating out": "restaurantes",
    "Food and drinks": "restaurantes",
    "Food delivery": "delivery",
    "Taxi and ride-hailing": "transporte",
    "Transportation": "transporte",
    "Parking": "transporte",
    "Tolls and in vehicle payment": "transporte",
    "Bicycle": "transporte",
    "Gas stations": "combustivel",
    "Vehicle maintenance": "veiculo",
    "Automotive": "veiculo",
    "Vehicle ownership taxes and fees": "veiculo",
    "Shopping": "compras",
    "Online shopping": "compras",
    "Electronics": "compras",
    "Houseware": "compras",
    "Sports goods": "compras",
    "Clothing": "vestuario",
    "Healthcare": "saude",
    "Optometry": "saude",
    "Wellness": "saude",
    "Wellness and fitness": "saude",
    "Pharmacy": "farmacia",
    "Gyms and fitness centers": "academia",
    "Sports practice": "academia",
    "Digital services": "assinaturas",
    "Video streaming": "assinaturas",
    "Gaming": "assinaturas",
    "Telecommunications": "telecom",
    "Internet": "telecom",
    "Mobile": "telecom",
    "Services": "servicos",
    "Insurance": "seguros",
    "Education": "educacao",
    "School": "educacao",
    "Bookstore": "educacao",
    "Pet supplies and vet": "pets",
    "Leisure": "lazer",
    "Cinema, theater and concerts": "lazer",
    "Tickets": "lazer",
    "Gambling": "lazer",
    "Travel": "viagem",
    "Airport and airlines": "viagem",
    "Accomodation": "viagem",
    "Mileage programs": "viagem",
    "Housing": "moradia",
    "Water": "moradia",
    "Taxes": "impostos",
    "Income taxes": "impostos",
    "Tax on financial operations": "impostos",
    "Bank fees": "tarifas",
    "Credit card fees": "tarifas",
    "Late payment and overdraft costs": "tarifas",
    "Interests charged": "tarifas",
    "Loans": "emprestimos",
    "Loans and financing": "emprestimos",
    "Credit card payment": "fatura",
    "Transfers": "transferencias",
    "Transfer - PIX": "transferencias",
    "Transfer - Bank Slip": "transferencias",
    "Transfer - Internal": "transferencias",
    "Third party transfer - PIX": "transferencias",
    "Third party transfer - Debit Card": "transferencias",
    "Same person transfer": "transferencia_propria",
    "Same person transfer - CASH": "transferencia_propria",
    "Investments": "investimentos",
    "Fixed income": "investimentos",
    "Mutual funds": "investimentos",
    "Proceeds interests and dividends": "rendimentos",
    "Income": "renda",
    "Non-recurring income": "renda",
    "Entrepreneurial activities": "renda",
    "Cashback": "cashback",
}

# Regras criadas pelo sistema. Prioridade menor = aplicada primeiro.
# Aparecem no gerenciador, mas são obrigatórias: não podem ser desativadas
# nem excluídas.
REGRAS_SISTEMA: list[dict] = [
    {
        "id": "sys_same_person_transfer",
        "nome": "Transferência entre contas próprias",
        "campo": "categoria_original",
        "operador": "contem",
        "termo": "Same Person Transfer",
        "categoria_id": "transferencia_propria",
        "ignorar_calculos": 1,
        "prioridade": 10,
    },
    {
        "id": "sys_resgate_cofrinhos",
        "nome": "Resgate de cofrinhos",
        "campo": "descricao",
        "operador": "contem",
        "termo": "RESGATE COFRINHOS",
        "categoria_id": "transferencia_propria",
        "ignorar_calculos": 1,
        "prioridade": 11,
    },
    {
        "id": "sys_pagamento_fatura_cartao",
        "nome": "Pagamento de cartão de crédito",
        "campo": "descricao",
        "operador": "contem",
        "termo": "FATURA",
        "categoria_id": "fatura",
        "ignorar_calculos": 1,
        "prioridade": 12,
    },
    # O pagamento da fatura aparece como crédito no extrato do próprio cartão,
    # e cada banco escreve de um jeito -- nenhum deles com "FATURA". Sem estas
    # regras, o Itaú caía em Transferências (a Pluggy manda "Transfers") ou em
    # Compras ("Shopping") e entrava nos cálculos como dinheiro entrando. O
    # total da fatura já os ignorava (EH_PAGAMENTO_FATURA); aqui é a categoria.
    # Os textos só aparecem em crédito de cartão, nunca em conta corrente.
    {
        "id": "sys_pagamento_cartao_saldo",
        "nome": "Pagamento de cartão (Itaú, com saldo)",
        "campo": "descricao", "operador": "contem", "termo": "PAGAMENTO COM SALDO",
        "categoria_id": "fatura", "ignorar_calculos": 1, "prioridade": 13,
    },
    {
        "id": "sys_pagamento_cartao_online",
        "nome": "Pagamento de cartão (Itaú, on-line)",
        "campo": "descricao", "operador": "contem", "termo": "PAGAMENTO ON LINE",
        "categoria_id": "fatura", "ignorar_calculos": 1, "prioridade": 13,
    },
    {
        "id": "sys_pagamento_cartao_recebido",
        "nome": "Pagamento de cartão (Nubank)",
        "campo": "descricao", "operador": "igual", "termo": "Pagamento recebido",
        "categoria_id": "fatura", "ignorar_calculos": 1, "prioridade": 13,
    },
    {
        "id": "sys_pagamento_cartao_btg",
        "nome": "Pagamento de cartão (BTG)",
        "campo": "descricao", "operador": "igual", "termo": "Pagamento",
        "categoria_id": "fatura", "ignorar_calculos": 1, "prioridade": 13,
    },
]


SCHEMA = """
CREATE TABLE IF NOT EXISTS extrato_categorias (
  id TEXT PRIMARY KEY,
  nome TEXT NOT NULL,
  cor TEXT NOT NULL,
  ativo INTEGER NOT NULL DEFAULT 1,
  ordem INTEGER NOT NULL DEFAULT 0,
  pai_id TEXT REFERENCES extrato_categorias (id),
  emoji TEXT NOT NULL DEFAULT '',
  -- 1 = o usuario mexeu nesta categoria. O seed roda a cada requisicao e
  -- atualiza nome/cor/emoji das categorias padrao; sem esta marca, toda
  -- personalizacao seria desfeita na chamada seguinte.
  personalizada INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS extrato_mapeamento_categorias (
  categoria_original TEXT PRIMARY KEY,
  categoria_id TEXT NOT NULL REFERENCES extrato_categorias (id)
);

CREATE TABLE IF NOT EXISTS extrato_ajustes (
  transacao_id TEXT PRIMARY KEY,
  categoria_id_manual TEXT REFERENCES extrato_categorias (id),
  calculo_override INTEGER,
  data_manual TEXT,
  descricao_manual TEXT,
  valor_manual REAL,
  tipo_manual TEXT,
  status_manual TEXT,
  conta_id_manual TEXT,
  parcela_numero_manual INTEGER,
  parcela_total_manual INTEGER,
  atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extrato_regras (
  id TEXT PRIMARY KEY,
  nome TEXT NOT NULL,
  campo TEXT NOT NULL DEFAULT 'descricao',
  operador TEXT NOT NULL DEFAULT 'contem',
  termo TEXT NOT NULL,
  valor_min REAL,
  valor_max REAL,
  categoria_id TEXT REFERENCES extrato_categorias (id),
  descricao_nova TEXT,
  ignorar_calculos INTEGER NOT NULL DEFAULT 0,
  prioridade INTEGER NOT NULL DEFAULT 100,
  ativo INTEGER NOT NULL DEFAULT 1,
  sistema INTEGER NOT NULL DEFAULT 0,
  criado_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_extrato_regras_ordem
  ON extrato_regras (ativo, prioridade, id);

CREATE TABLE IF NOT EXISTS extrato_regra_termos (
  regra_id TEXT NOT NULL REFERENCES extrato_regras (id) ON DELETE CASCADE,
  ordem INTEGER NOT NULL,
  termo TEXT NOT NULL,
  PRIMARY KEY (regra_id, ordem)
);

CREATE INDEX IF NOT EXISTS idx_extrato_regra_termos_regra
  ON extrato_regra_termos (regra_id, ordem);

CREATE TABLE IF NOT EXISTS extrato_regras_entradas (
  id TEXT PRIMARY KEY,
  nome TEXT NOT NULL,
  operador TEXT NOT NULL DEFAULT 'contem',
  termo TEXT NOT NULL,
  dia_inicio INTEGER NOT NULL DEFAULT 1,
  dia_fim INTEGER NOT NULL DEFAULT 31,
  deslocamento_meses INTEGER NOT NULL DEFAULT 0,
  ativo INTEGER NOT NULL DEFAULT 1,
  criado_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_extrato_regras_entradas_ativas
  ON extrato_regras_entradas (ativo, id);

CREATE TABLE IF NOT EXISTS extrato_entradas_exclusoes (
  transacao_id TEXT PRIMARY KEY,
  criado_em TEXT NOT NULL,
  FOREIGN KEY (transacao_id) REFERENCES pluggy_transacoes (transacao_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS extrato_projecoes_exclusoes (
  compra_id TEXT NOT NULL,
  mes_ref TEXT NOT NULL,
  parcela_numero INTEGER NOT NULL,
  criado_em TEXT NOT NULL,
  PRIMARY KEY (compra_id, mes_ref, parcela_numero)
);
"""


# Casamento de uma regra contra uma transacao. Depende de norm() estar
# registrada na conexao -- ver conectar(). Renomeacoes sao resolvidas primeiro;
# as demais acoes podem, assim, casar contra o nome resultante.
_CAMPO_ORIGINAL = (
    "CASE r.campo WHEN 'categoria_original' THEN norm(t.categoria) "
    "             ELSE norm(COALESCE(a.descricao_manual, t.descricao)) END"
)
_FAIXA_VALOR = """
  AND (r.valor_min IS NULL OR ABS(COALESCE(a.valor_manual, t.valor)) >= r.valor_min)
  AND (r.valor_max IS NULL OR ABS(COALESCE(a.valor_manual, t.valor)) <= r.valor_max)
"""
# As condições da regra (termo, operador, ligação E/OU) viram um JSON e quem
# decide é condicoes.casa -- ver backend/condicoes.py. Termo sem operador
# próprio usa o da regra; regras antigas ficam todas ligadas por OU.
CONDICOES_REGRA = (
    "(SELECT json_group_array(json_array(rt.termo, rt.operador, rt.ligacao) ORDER BY rt.ordem) "
    "   FROM extrato_regra_termos rt WHERE rt.regra_id = r.id)"
)
_TERMO_CASA_ORIGINAL = f"""
  casa_cond(r.operador, (SELECT json_group_array(json_array(rt.termo, rt.operador, rt.ligacao) ORDER BY rt.ordem) FROM extrato_regra_termos rt WHERE rt.regra_id = r.id), {_CAMPO_ORIGINAL}) = 1
"""
_CASA_RENOMEAR = f"""
  r.ativo = 1 AND {_TERMO_CASA_ORIGINAL}{_FAIXA_VALOR}
"""
_DESCRICAO_EFETIVA = f"""
  COALESCE(
    a.descricao_manual,
    (SELECT r.descricao_nova FROM extrato_regras r
      WHERE {_CASA_RENOMEAR} AND r.descricao_nova IS NOT NULL
      ORDER BY r.prioridade, r.id LIMIT 1),
    t.descricao
  )
"""
_CAMPO = (
    "CASE r.campo WHEN 'categoria_original' THEN norm(t.categoria) "
    # "de.valor" e a MESMA coisa que _DESCRICAO_EFETIVA, ja calculada uma vez
    # so no JOIN da view (ver "de" no FROM). Inlinear a subquery aqui de novo
    # e o que fazia o rebuild da view demorar segundos: _CASA usa _CAMPO
    # dentro de um EXISTS avaliado por regra, entao cada uma das 4 vezes que
    # a view usa _CASA reavaliava _DESCRICAO_EFETIVA (que por sua vez varre
    # TODAS as regras de novo) uma vez por regra candidata -- quadratico em
    # cima de quadratico, so por reaproveitar a expressao ao inves do valor.
    "             ELSE norm(de.valor) END"
)
_TERMO_CASA_EFETIVO = f"""
  casa_cond(r.operador, (SELECT json_group_array(json_array(rt.termo, rt.operador, rt.ligacao) ORDER BY rt.ordem) FROM extrato_regra_termos rt WHERE rt.regra_id = r.id), {_CAMPO}) = 1
"""
_CASA = f"""
  r.ativo = 1 AND (
    {_TERMO_CASA_EFETIVO}
    OR
    (
      r.descricao_nova IS NOT NULL AND {_TERMO_CASA_ORIGINAL}
    )
  ){_FAIXA_VALOR}
"""

# Regra de entrada antiga tem só o termo; a nova guarda a lista em JSON.
CONDICOES_ENTRADA = "COALESCE(e.condicoes, json_array(json_array(e.termo, '', 'OU')))"


def entrada_casa(descricao: str, data: str) -> str:
    """Condicao SQL de uma regra de entrada casar com um lancamento.

    Recebe as EXPRESSOES de descricao e data porque a mesma regra e avaliada em
    dois contextos: sobre `pluggy_transacoes` com os ajustes ao lado (onde vale
    o COALESCE com o valor manual) e sobre `extrato_efetivo_cache`, onde o
    ajuste ja foi aplicado e a coluna e direta. Uma funcao so para nao existir
    a mesma regra escrita de dois jeitos que possam divergir.
    """
    return f"""
  e.ativo = 1 AND casa_cond(e.operador, COALESCE(e.condicoes, json_array(json_array(e.termo, '', 'OU'))), {descricao}) = 1 AND CAST(SUBSTR({data}, 9, 2) AS INTEGER)
        BETWEEN e.dia_inicio AND e.dia_fim
"""


_ENTRADA_CASA = entrada_casa(
    "COALESCE(a.descricao_manual, t.descricao)", "COALESCE(a.data_manual, t.data)")

# Desempate entre regras que casam com o mesmo credito: a primeira criada
# ganha. Esta ordem decide a competencia da entrada, entao qualquer consulta
# que atribua um credito a UMA regra tem de repeti-la -- senao o mesmo credito
# aparece em duas e a soma por regra deixa de bater com o total da tela.
ORDEM_REGRAS_ENTRADA = "e.criado_em, e.id"

# Pagamento da fatura chega como CREDIT no extrato do cartao. Ele quita a
# fatura, nao e gasto dela nem compra que pertenca a um ciclo -- por isso fica
# fora tanto do total quanto da conta de qual fatura fecha quando.
EH_PAGAMENTO_FATURA = (
    "(t.tipo = 'CREDIT' AND ("
    "  t.descricao LIKE 'PAGAMENTO%'"
    "  OR t.descricao LIKE 'PGTO%'"
    "  OR t.descricao LIKE 'PAGTO%'"
    "  OR t.descricao LIKE '%PAGAMENTO DE FATURA%'"
    "))"
)

# Mes de VENCIMENTO da fatura em que a transacao caiu.
#
# Uma compra de agosto entra na fatura que vence em setembro: por data, o mes
# de setembro aparecia vazio mesmo tendo fatura para pagar.
#
# A regra inteira vive em ciclos.py, numa unica definicao usada tambem pela
# tela de Cartoes -- duas implementacoes da mesma pergunta era como a lista de
# lancamentos de um mes acabava discordando do total daquele mes.
#
# Fora do cartao a data ja e a competencia certa, entao cai no mes_ref.
_COMPETENCIA_FATURA = f"""
  CASE
    WHEN (SELECT c.subtipo FROM pluggy_contas c
           WHERE c.conta_id = COALESCE(a.conta_id_manual, t.conta_id))
         = 'CREDIT_CARD'
         AND NOT {EH_PAGAMENTO_FATURA}
    THEN {ciclos.expressao_competencia("t", "a")}
    ELSE SUBSTR(COALESCE(a.data_manual, t.data), 1, 7)
  END
"""

# Mês do GASTO (modo "Mês" das telas): parcela n de uma compra é gasto de
# "mês da compra + (n - 1)", não do dia em que o banco a registrou. O BTG manda
# todas as parcelas com a data da compra (12/09), e sem isto as seis parcelas
# de uma compra caíam no mesmo mês. Inter e Nubank já deslocam a data mês a
# mês; a conta pela data da compra (creditCardMetadata.purchaseDate) dá o mesmo
# resultado para eles. Data editada à mão continua mandando.
_DATA_DA_COMPRA = "SUBSTR(JSON_EXTRACT(t.raw_json, '$.creditCardMetadata.purchaseDate'), 1, 7)"
_MES_DO_GASTO = f"""
  (CASE
    WHEN a.data_manual IS NULL AND t.parcela_total > 1 AND t.parcela_numero >= 1
         AND {_DATA_DA_COMPRA} IS NOT NULL
    THEN STRFTIME('%Y-%m', DATE({_DATA_DA_COMPRA} || '-01',
                               PRINTF('+%d months', t.parcela_numero - 1)))
    ELSE SUBSTR(COALESCE(a.data_manual, t.data), 1, 7)
  END)
"""

_COMPETENCIA_ENTRADA = f"""
  (SELECT STRFTIME('%Y-%m', DATE(
      SUBSTR(COALESCE(a.data_manual, t.data), 1, 7) || '-01',
      PRINTF('%+d month', e.deslocamento_meses)
    ))
   FROM extrato_regras_entradas e
   WHERE {_ENTRADA_CASA}
   ORDER BY {ORDEM_REGRAS_ENTRADA} LIMIT 1)
"""

# A view resolve categoria efetiva e participacao nos calculos para cada
# transacao. Tudo que le extrato passa por aqui, para nao existirem duas
# implementacoes da mesma regra.
#
# Categoria e exclusao sao decididas por regras SEPARADAS de proposito: uma
# regra pode so excluir dos calculos sem mexer na categoria, e uma regra de
# categoria de prioridade alta nao deve cancelar uma exclusao de prioridade
# baixa.
# Uma regra do usuário com prioridade maior (número menor) que a regra de
# SISTEMA que excluiria o lançamento decide por ele. Ex.: a portabilidade de
# salário chega como "transferência entre contas próprias" (sistema: fora dos
# cálculos), mas uma regra "TED da portabilidade -> Renda" com prioridade 5 vale como
# receita. Regra do usuário contra regra do usuário segue independente.
_REGRA_SUA_VENCE = """EXISTS (
    SELECT 1 FROM extrato_regras c, extrato_regras i
     WHERE c.id = rc.regra_categoria AND i.id = rc.regra_ignorar
       AND c.sistema = 0 AND i.sistema = 1 AND c.prioridade < i.prioridade)"""

VIEW = f"""
DROP VIEW IF EXISTS extrato_efetivo;
CREATE VIEW extrato_efetivo AS
WITH mapeamentos AS MATERIALIZED (
  SELECT norm(categoria_original) AS categoria_normalizada, categoria_id
  FROM extrato_mapeamento_categorias
)
SELECT
  t.transacao_id,
  COALESCE(a.conta_id_manual, t.conta_id) AS conta_id,
  COALESCE(a.data_manual, t.data) AS data,
  {_MES_DO_GASTO} AS mes_ref,
  CAST(SUBSTR({_MES_DO_GASTO}, 1, 4) AS INTEGER) AS ano,
  CAST(SUBSTR({_MES_DO_GASTO}, 6, 2) AS INTEGER) AS mes,
  de.valor AS descricao,
  COALESCE(a.valor_manual, t.valor) AS valor,
  t.moeda,
  COALESCE(a.tipo_manual, t.tipo) AS tipo,
  COALESCE(a.status_manual, t.status) AS status,
  t.categoria            AS categoria_original,
  COALESCE(a.parcela_numero_manual, t.parcela_numero) AS parcela_numero,
  COALESCE(a.parcela_total_manual, t.parcela_total) AS parcela_total,
  t.fatura_id,
  t.ordem,

  COALESCE(
    a.categoria_id_manual,
    (SELECT r.categoria_id FROM extrato_regras r WHERE r.id = rc.regra_categoria),
    m.categoria_id,
    '{CATEGORIA_PADRAO}'
  ) AS categoria_id,

  CASE
    WHEN a.categoria_id_manual IS NOT NULL THEN 'manual'
    WHEN rc.regra_categoria IS NOT NULL THEN 'regra'
    WHEN m.categoria_id IS NOT NULL THEN 'pluggy'
    ELSE 'padrao'
  END AS origem_categorizacao,

  CASE
    WHEN a.calculo_override IS NOT NULL THEN a.calculo_override
    -- Parcela futura que o banco mandou como PENDENTE e depois lançou de
    -- novo, EFETIVADA, com outro id: a pendente fica para trás e duplicava o
    -- mês. A efetivada vale; a pendente sai.
    WHEN t.status = 'PENDING' AND t.parcela_total > 1 AND EXISTS (
      SELECT 1 FROM pluggy_transacoes p
       WHERE p.conta_id = t.conta_id AND p.transacao_id <> t.transacao_id
         AND p.status = 'POSTED' AND p.descricao = t.descricao
         AND p.parcela_total = t.parcela_total AND p.parcela_numero = t.parcela_numero
         AND ABS(p.valor - t.valor) < 0.005) THEN 0
    WHEN rc.regra_ignorar IS NOT NULL AND NOT {_REGRA_SUA_VENCE} THEN 0
    ELSE 1
  END AS incluida,

  CASE
    WHEN a.calculo_override = 0 THEN 'Excluída manualmente'
    WHEN a.calculo_override = 1 THEN NULL
    WHEN t.status = 'PENDING' AND t.parcela_total > 1 AND EXISTS (
      SELECT 1 FROM pluggy_transacoes p
       WHERE p.conta_id = t.conta_id AND p.transacao_id <> t.transacao_id
         AND p.status = 'POSTED' AND p.descricao = t.descricao
         AND p.parcela_total = t.parcela_total AND p.parcela_numero = t.parcela_numero
         AND ABS(p.valor - t.valor) < 0.005) THEN 'Parcela já lançada'

    WHEN {_REGRA_SUA_VENCE} THEN NULL
    ELSE (SELECT r.nome FROM extrato_regras r WHERE r.id = rc.regra_ignorar)
  END AS motivo_exclusao
  ,
  CASE WHEN COALESCE(a.tipo_manual, t.tipo) = 'CREDIT'
       AND de.competencia_entrada IS NOT NULL THEN 1 ELSE 0
  END AS entrada_considerada,

  CASE WHEN COALESCE(a.tipo_manual, t.tipo) = 'CREDIT'
       THEN de.competencia_entrada ELSE NULL
  END AS competencia_entrada,

  {_COMPETENCIA_FATURA} AS competencia_fatura,

  CASE WHEN a.transacao_id IS NOT NULL THEN 1 ELSE 0 END AS editada_manualmente

FROM pluggy_transacoes t
LEFT JOIN extrato_ajustes a ON a.transacao_id = t.transacao_id
LEFT JOIN mapeamentos m
       ON m.categoria_normalizada = norm(t.categoria)
-- Descricao efetiva e competencia de entrada calculadas uma unica vez por
-- transacao aqui, e reusadas via "de.valor"/"de.competencia_entrada" em todo
-- lugar que precisar delas (ver _CAMPO). Sem este JOIN, a descricao era
-- recalculada a cada regra candidata dentro de _CASA (usado 4 vezes na
-- view), e a competencia de entrada saia duplicada em duas colunas -- o
-- rebuild do cache caiu de ~4s pra fracao de segundo depois destas mudancas.
LEFT JOIN (
  SELECT t.transacao_id AS tx_id, {_DESCRICAO_EFETIVA} AS valor,
         {_COMPETENCIA_ENTRADA} AS competencia_entrada
  FROM pluggy_transacoes t
  LEFT JOIN extrato_ajustes a ON a.transacao_id = t.transacao_id
) de ON de.tx_id = t.transacao_id
-- Mesma ideia do JOIN "de": categoria_id e origem_categorizacao faziam a
-- MESMA busca de regra (so pra saber o id numa vez e checar se achou algo na
-- outra); incluida e motivo_exclusao repetiam o mesmo par pra "ignorar
-- calculos". Eram 4 buscas iguais 2 a 2 -- aqui cada uma roda so uma vez.
LEFT JOIN (
  SELECT t.transacao_id AS tx_id,
    (SELECT r.id FROM extrato_regras r
      WHERE {_CASA} AND r.categoria_id IS NOT NULL
      ORDER BY r.prioridade, r.id LIMIT 1) AS regra_categoria,
    (SELECT r.id FROM extrato_regras r
      WHERE {_CASA} AND r.ignorar_calculos = 1
      ORDER BY r.prioridade, r.id LIMIT 1) AS regra_ignorar
  FROM pluggy_transacoes t
  LEFT JOIN extrato_ajustes a ON a.transacao_id = t.transacao_id
  LEFT JOIN (
    SELECT t.transacao_id AS tx_id, {_DESCRICAO_EFETIVA} AS valor
    FROM pluggy_transacoes t
    LEFT JOIN extrato_ajustes a ON a.transacao_id = t.transacao_id
  ) de ON de.tx_id = t.transacao_id
) rc ON rc.tx_id = t.transacao_id;
"""

# extrato_efetivo reavalia toda regra por transacao a cada leitura -- caro
# demais pra rodar em toda tela. Esta copia materializada mora aqui (e nao em
# pluggy_extrato.py) porque e sobre esta VIEW; qualquer modulo que precisar
# ler o extrato passa por garantir_extrato_materializado() e le
# extrato_efetivo_cache, nunca a view direto.
_CACHE_EXTRATO_LOCK = threading.Lock()
_CACHE_EXTRATO_CHAVE = "extrato_efetivo_cache_v1"


def _assinatura_extrato(conn: sqlite3.Connection) -> str:
    if conn.in_transaction:
        return _calcular_assinatura_extrato(conn)
    return fin.reutilizar_leitura(
        ("assinatura_extrato", VIEW), lambda: _calcular_assinatura_extrato(conn))


def _calcular_assinatura_extrato(conn: sqlite3.Connection) -> str:
    """Assinatura barata e determinística de tudo que altera a view efetiva."""
    consultas = (
        "SELECT transacao_id, conta_id, data, descricao, valor, moeda, tipo, "
        "status, categoria, parcela_numero, parcela_total, fatura_id, ordem "
        "FROM pluggy_transacoes ORDER BY transacao_id",
        "SELECT * FROM extrato_ajustes ORDER BY transacao_id",
        "SELECT compra_id, mes_ref, parcela_numero FROM extrato_projecoes_exclusoes ORDER BY compra_id, mes_ref, parcela_numero",
        "SELECT id, campo, operador, termo, valor_min, valor_max, categoria_id, "
        "ignorar_calculos, prioridade, ativo, descricao_nova "
        "FROM extrato_regras ORDER BY id",
        # A regra pode ter varios termos (extrato_regra_termos), e so a coluna
        # legada "termo" (o primeiro/unico) entrava aqui -- editar a lista sem
        # tocar mais nada deixava o cache achando que nada mudou, e a
        # descricao renomeada antiga ficava presa ate outra coisa invalidar
        # por acaso.
        "SELECT regra_id, ordem, termo, operador, ligacao FROM extrato_regra_termos "
        "ORDER BY regra_id, ordem",
        "SELECT categoria_original, categoria_id FROM extrato_mapeamento_categorias "
        "ORDER BY categoria_original",
        "SELECT id, operador, termo, ativo, dia_inicio, dia_fim, deslocamento_meses, condicoes "
        "FROM extrato_regras_entradas ORDER BY id",
        # A competencia de fatura sai do ciclo do cartao, que nasce dos
        # fechamentos informados pelo banco. Sem estas duas consultas aqui, a
        # sincronizacao trazia uma fatura nova (ou reprojetava um ciclo) e o
        # cache continuava respondendo com a competencia antiga.
        "SELECT conta_id, fatura_id, competencia, fechamento, vencimento "
        "FROM pluggy_faturas ORDER BY conta_id, fatura_id",
        "SELECT conta_id, inicio, fim, competencia, fatura_id, origem "
        "FROM pluggy_ciclos ORDER BY conta_id, inicio",
        "SELECT conta_id, acertos, amostras, vencimento FROM pluggy_cartao_previsao "
        "ORDER BY conta_id",
    )
    digest = hashlib.sha256()
    digest.update(VIEW.encode("utf-8"))
    for consulta in consultas:
        for linha in conn.execute(consulta):
            digest.update(repr(tuple(linha)).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def _herdar_ajustes_parcelas(conn: sqlite3.Connection) -> None:
    """Parcela que chega depois herda a categoria e a exclusão das irmãs.

    Editar uma parcela propaga para as irmãs que JÁ existem (e as projetadas
    seguem a base). A parcela seguinte, quando o banco a manda de verdade,
    entrava sem ajuste e voltava para a categoria original -- ou reaparecia
    numa compra que tinha sido excluída. Aqui ela recebe o ajuste mais recente
    da mesma compra. Só preenche quem não tem ajuste nenhum: uma parcela
    editada à parte nunca é sobrescrita.
    """
    from datetime import datetime

    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'extrato_ajustes'").fetchone():
        return
    def base(descricao: str) -> str:
        return normalizar(re.sub(r"\d+\s*/\s*\d+", " ", descricao or ""))
    grupos: dict[tuple, dict[str, list]] = {}
    for l in conn.execute(
        "SELECT t.transacao_id, t.conta_id, t.parcela_total, t.descricao, t.data, "
        "       a.transacao_id AS ajustada, a.categoria_id_manual, a.calculo_override, a.atualizado_em, "
        "       a.descricao_manual, a.tipo_manual, a.conta_id_manual "
        "FROM pluggy_transacoes t LEFT JOIN extrato_ajustes a ON a.transacao_id = t.transacao_id "
        "WHERE t.parcela_total > 1"
    ):
        g = grupos.setdefault((l["conta_id"], l["parcela_total"], base(l["descricao"])),
                              {"fonte": [], "sem": []})
        if l["ajustada"] is None:
            g["sem"].append(l)
        elif any(l[c] is not None for c in ("categoria_id_manual", "calculo_override",
                                             "descricao_manual", "tipo_manual", "conta_id_manual")):
            g["fonte"].append(l)
    agora = datetime.now().isoformat(timespec="seconds")
    novos = []
    for g in grupos.values():
        if not g["sem"] or not g["fonte"]:
            continue
        fonte = max(g["fonte"], key=lambda l: l["atualizado_em"] or "")
        # Só a parcela com data DEPOIS da edição (ainda era futura quando a
        # pessoa editou). As anteriores ficaram como estavam de propósito, ou
        # são histórico antigo, e não mudam.
        novos += [(l["transacao_id"], fonte["categoria_id_manual"], fonte["calculo_override"],
                   fonte["descricao_manual"], fonte["tipo_manual"], fonte["conta_id_manual"], agora)
                  for l in g["sem"] if str(l["data"] or "")[:10] > str(fonte["atualizado_em"] or "")[:10]]
    if novos:
        conn.executemany(
            "INSERT OR IGNORE INTO extrato_ajustes (transacao_id, categoria_id_manual, "
            "calculo_override, descricao_manual, tipo_manual, conta_id_manual, atualizado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", novos)
        conn.commit()


def garantir_extrato_materializado(conn: sqlite3.Connection) -> None:
    """Mantém uma cópia da view e só a refaz quando sua origem mudou."""
    with _CACHE_EXTRATO_LOCK:
        _herdar_ajustes_parcelas(conn)
        assinatura = _assinatura_extrato(conn)
        salva = conn.execute(
            "SELECT valor FROM app_meta WHERE chave = ?", (_CACHE_EXTRATO_CHAVE,)
        ).fetchone()
        existe = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'extrato_efetivo_cache'"
        ).fetchone()
        if existe and salva and salva[0] == assinatura:
            return

        conn.execute("DROP TABLE IF EXISTS extrato_efetivo_cache_novo")
        conn.execute(
            "CREATE TABLE extrato_efetivo_cache_novo AS "
            "SELECT * FROM extrato_efetivo"
        )
        conn.execute("DROP TABLE IF EXISTS extrato_efetivo_cache")
        conn.execute(
            "ALTER TABLE extrato_efetivo_cache_novo RENAME TO extrato_efetivo_cache"
        )
        conn.execute(
            "INSERT INTO app_meta(chave, valor) VALUES (?, ?) "
            "ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor",
            (_CACHE_EXTRATO_CHAVE, assinatura),
        )
        conn.commit()


CAMPOS_VALIDOS = {"descricao", "categoria_original"}
OPERADORES_VALIDOS = {"contem", "igual", "comeca_com"}


def _abrir() -> sqlite3.Connection:
    fin.ensure_database()
    conn = conectar()
    garantir_camada(conn)
    return conn


def arvore_por_uso(conn: sqlite3.Connection, planas: list[dict]) -> list[dict]:
    """Pais seguidos dos filhos, das categorias MAIS USADAS para as menos.

    Uso = transações dos últimos 12 meses na categoria; o pai soma os filhos.
    Quem nunca foi usada mantém a ordem cadastrada, no fim. Os seletores
    (filtro, edição, regras) mostram nesta ordem: a que se escolhe sempre fica
    em cima, sem rolar.
    """
    uso: dict[str, int] = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'extrato_efetivo_cache'").fetchone():
        uso = {l[0]: l[1] for l in conn.execute(
            "SELECT categoria_id, COUNT(*) FROM extrato_efetivo_cache "
            "WHERE categoria_id IS NOT NULL AND data >= date('now', '-12 months') "
            "GROUP BY categoria_id")}
    filhos_de: dict[str, list] = {}
    for c in planas:
        c["uso"] = uso.get(c["id"], 0)
        if c["paiId"]:
            filhos_de.setdefault(c["paiId"], []).append(c)
    pos = {c["id"]: i for i, c in enumerate(planas)}
    chave = lambda c, total: (-total, pos[c["id"]])
    pais = [c for c in planas if not c["paiId"]]
    total_pai = {c["id"]: c["uso"] + sum(f["uso"] for f in filhos_de.get(c["id"], [])) for c in pais}
    ordenadas = []
    for pai in sorted(pais, key=lambda c: chave(c, total_pai[c["id"]])):
        ordenadas.append(pai)
        ordenadas.extend(sorted(filhos_de.get(pai["id"], []), key=lambda f: chave(f, f["uso"])))
    # Órfã (pai desativado) não pode sumir do seletor.
    vistos = {c["id"] for c in ordenadas}
    ordenadas.extend(c for c in planas if c["id"] not in vistos)
    return ordenadas


def categorias_payload() -> dict:
    """Lista achatada, já na ordem da árvore: cada pai seguido dos seus filhos.

    O seletor de categoria mostra nessa ordem e recua as subcategorias, então a
    ordenação precisa vir pronta daqui.
    """
    with _abrir() as conn:
        linhas = [
            {
                "id": l["id"],
                "nome": l["nome"],
                "cor": l["cor"],
                "emoji": l["emoji"] or "",
                "paiId": l["pai_id"],
                "paiNome": l["pai_nome"],
                "ordem": l["ordem"],
                "personalizada": bool(l["personalizada"]),
                "padrao": l["id"] in {c[0] for c in CATEGORIAS},
            }
            for l in conn.execute(
                "SELECT c.id, c.nome, c.cor, c.emoji, c.pai_id, c.ordem, "
                "       c.personalizada, p.nome AS pai_nome "
                "FROM extrato_categorias c "
                "LEFT JOIN extrato_categorias p ON p.id = c.pai_id "
                "WHERE c.ativo = 1 ORDER BY c.ordem"
            )
        ]
        ordenadas = arvore_por_uso(conn, linhas)

    return {"categorias": ordenadas, "emojisSugeridos": EMOJIS_SUGERIDOS}


# --------------------------------------------------------------------------
# CRUD de categorias
# --------------------------------------------------------------------------

def _slug(texto: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", normalizar(texto)).strip("_")
    return base[:40] or "categoria"


def _validar_categoria(dados: dict, conn: sqlite3.Connection,
                       id_atual: str | None = None) -> dict:
    nome = str(dados.get("nome") or "").strip()
    if not nome:
        raise ValueError("Informe o nome da categoria.")

    cor = str(dados.get("cor") or "").strip() or "#9ba1ab"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", cor):
        raise ValueError("Cor inválida. Use o formato #rrggbb.")

    # Um emoji costuma ter varios code points (pele, variacao, ZWJ). Limitar por
    # caractere quebraria; o teto generoso so evita alguem colar um texto.
    emoji = str(dados.get("emoji") or "").strip()[:16]

    pai_id = dados.get("paiId") or None
    # So subcategoria tem emoji. Categoria (sem pai) vira sempre o quadrado
    # colorido -- reforcado aqui pra valer mesmo se algum cliente antigo ainda
    # mandar emoji num payload de categoria-pai.
    # Ícone ("ic:nome", ver app.js) vale também para a categoria pai; emoji
    # antigo continua só em subcategoria.
    if not pai_id and not emoji.startswith("ic:"):
        emoji = ""
    if pai_id:
        if pai_id == id_atual:
            raise ValueError("Uma categoria não pode ser pai dela mesma.")
        pai = conn.execute(
            "SELECT pai_id FROM extrato_categorias WHERE id = ?", (pai_id,)
        ).fetchone()
        if not pai:
            raise ValueError("Categoria pai não encontrada.")
        # Só dois níveis: pai e subcategoria. Permitir neto tornaria a soma da
        # tela de categorias ambígua.
        if pai["pai_id"]:
            raise ValueError(
                "Só existem dois níveis: escolha uma categoria pai, não uma subcategoria."
            )
        if id_atual and conn.execute(
            "SELECT 1 FROM extrato_categorias WHERE pai_id = ?", (id_atual,)
        ).fetchone():
            raise ValueError(
                "Esta categoria já tem subcategorias, então não pode virar subcategoria."
            )

    return {"nome": nome, "cor": cor, "emoji": emoji, "pai_id": pai_id}


def criar_categoria(dados: dict) -> dict:
    with _abrir() as conn:
        c = _validar_categoria(dados, conn)
        base = _slug(c["nome"])
        novo_id, n = base, 2
        while conn.execute("SELECT 1 FROM extrato_categorias WHERE id = ?",
                           (novo_id,)).fetchone():
            novo_id, n = f"{base}_{n}", n + 1

        ordem = (conn.execute(
            "SELECT COALESCE(MAX(ordem), 0) FROM extrato_categorias"
        ).fetchone()[0]) + 1

        conn.execute(
            "INSERT INTO extrato_categorias "
            "  (id, nome, cor, ativo, ordem, pai_id, emoji, personalizada) "
            "VALUES (?, ?, ?, 1, ?, ?, ?, 1)",
            (novo_id, c["nome"], c["cor"], ordem, c["pai_id"], c["emoji"]),
        )
        conn.commit()
    return {"ok": True, "id": novo_id, "nome": c["nome"], "cor": c["cor"],
            "emoji": c["emoji"], "paiId": c["pai_id"]}


def atualizar_categoria(categoria_id: str, dados: dict) -> dict:
    with _abrir() as conn:
        if not conn.execute("SELECT 1 FROM extrato_categorias WHERE id = ?",
                            (categoria_id,)).fetchone():
            raise ValueError("Categoria não encontrada.")
        c = _validar_categoria(dados, conn, id_atual=categoria_id)
        conn.execute(
            "UPDATE extrato_categorias SET nome = ?, cor = ?, emoji = ?, pai_id = ?, "
            "  personalizada = 1 WHERE id = ?",
            (c["nome"], c["cor"], c["emoji"], c["pai_id"], categoria_id),
        )
        conn.commit()
    return {"ok": True, "id": categoria_id, **c}


def remover_categoria(categoria_id: str) -> dict:
    """Só remove se ninguém depender dela.

    Apagar em cascata levaria junto edições manuais e regras do usuário, que é
    exatamente o que esta camada existe para proteger.
    """
    if categoria_id == CATEGORIA_PADRAO:
        raise ValueError("A categoria Outros é o destino padrão e não pode ser removida.")

    with _abrir() as conn:
        if not conn.execute("SELECT 1 FROM extrato_categorias WHERE id = ?",
                            (categoria_id,)).fetchone():
            raise ValueError("Categoria não encontrada.")

        usos = {
            "subcategorias": conn.execute(
                "SELECT COUNT(*) FROM extrato_categorias WHERE pai_id = ?",
                (categoria_id,)).fetchone()[0],
            "transações editadas à mão": conn.execute(
                "SELECT COUNT(*) FROM extrato_ajustes WHERE categoria_id_manual = ?",
                (categoria_id,)).fetchone()[0],
            "regras": conn.execute(
                "SELECT COUNT(*) FROM extrato_regras WHERE categoria_id = ?",
                (categoria_id,)).fetchone()[0],
            "traduções da Pluggy": conn.execute(
                "SELECT COUNT(*) FROM extrato_mapeamento_categorias WHERE categoria_id = ?",
                (categoria_id,)).fetchone()[0],
        }
        presos = [f"{n} {rotulo}" for rotulo, n in usos.items() if n]
        if presos:
            raise ValueError(
                "Não dá para remover: a categoria ainda é usada por "
                + ", ".join(presos) + "."
            )

        conn.execute("DELETE FROM extrato_categorias WHERE id = ?", (categoria_id,))
        conn.commit()
    return {"ok": True, "id": categoria_id}


def regras_payload() -> dict:
    with _abrir() as conn:
        linhas = list(conn.execute(
            """
            SELECT r.*, c.nome AS categoria_nome, c.cor AS categoria_cor,
                   (SELECT COUNT(*) FROM pluggy_transacoes t
                     LEFT JOIN extrato_ajustes a
                       ON a.transacao_id = t.transacao_id
                     WHERE casa_cond(r.operador, (SELECT json_group_array(json_array(rt.termo, rt.operador, rt.ligacao) ORDER BY rt.ordem) FROM extrato_regra_termos rt WHERE rt.regra_id = r.id),
                             CASE r.campo WHEN 'categoria_original'
                               THEN t.categoria ELSE t.descricao END) = 1
                       AND (r.valor_min IS NULL OR
                            ABS(COALESCE(a.valor_manual, t.valor)) >= r.valor_min)
                       AND (r.valor_max IS NULL OR
                            ABS(COALESCE(a.valor_manual, t.valor)) <= r.valor_max)
                   ) AS afetadas
              FROM extrato_regras r
              LEFT JOIN extrato_categorias c ON c.id = r.categoria_id
             ORDER BY r.prioridade, r.id
            """
        ))
        termos_por_regra: dict[str, list[str]] = {}
        condicoes_por_regra: dict[str, list[dict]] = {}
        operador_regra = {l["id"]: l["operador"] for l in linhas}
        for termo in conn.execute(
            "SELECT regra_id, termo, operador, ligacao FROM extrato_regra_termos ORDER BY regra_id, ordem"
        ):
            termos_por_regra.setdefault(termo["regra_id"], []).append(termo["termo"])
            condicoes_por_regra.setdefault(termo["regra_id"], []).append({
                "termo": termo["termo"],
                "operador": termo["operador"] or operador_regra.get(termo["regra_id"]) or "contem",
                "ligacao": termo["ligacao"] or "OU"})
        return {
            "regras": [
                {
                    "id": l["id"],
                    "nome": l["nome"],
                    "campo": l["campo"],
                    "operador": l["operador"],
                    "termo": l["termo"],
                    "termos": termos_por_regra.get(l["id"], [l["termo"]]),
                    "condicoes": condicoes_por_regra.get(l["id"]) or [
                        {"termo": l["termo"], "operador": l["operador"], "ligacao": "OU"}],
                    "valorMin": l["valor_min"],
                    "valorMax": l["valor_max"],
                    "categoriaId": l["categoria_id"],
                    "categoriaNome": l["categoria_nome"],
                    "categoriaCor": l["categoria_cor"],
                    "descricaoNova": l["descricao_nova"] or "",
                    "ignorarCalculos": bool(l["ignorar_calculos"]),
                    "prioridade": l["prioridade"],
                    "ativo": bool(l["ativo"]),
                    "sistema": bool(l["sistema"]),
                    "criadoEm": l["criado_em"],
                    "afetadas": l["afetadas"],
                }
                for l in linhas
                # Regras de sistema ficam fora: nao sao editaveis nem
                # removiveis, entao listar so daria a impressao de que sao. O
                # que elas fazem esta documentado no README.
                if not l["sistema"]
            ],
            "sistema": sum(1 for l in linhas if l["sistema"]),
            # Somente leitura, para a aba Sistema explicar o que roda sempre.
            "regrasSistema": [
                {"id": l["id"], "nome": l["nome"], "campo": l["campo"],
                 "operador": l["operador"],
                 "termos": termos_por_regra.get(l["id"], [l["termo"]]),
                 "categoriaNome": l["categoria_nome"],
                 "categoriaCor": l["categoria_cor"],
                 "ignorarCalculos": bool(l["ignorar_calculos"]),
                 "afetadas": l["afetadas"]}
                for l in linhas if l["sistema"]
            ],
            "entradas": [
                {"id": e["id"], "nome": e["nome"], "operador": e["operador"],
                 "termo": e["termo"], "condicoes": _condicoes_entrada(e),
                 "diaInicio": e["dia_inicio"],
                 "diaFim": e["dia_fim"], "deslocamentoMeses": e["deslocamento_meses"],
                 "ativo": bool(e["ativo"])}
                for e in conn.execute(
                    "SELECT * FROM extrato_regras_entradas ORDER BY nome, id")
            ],
            # De onde veio a categoria de cada transacao: e o que diz quanto
            # do extrato as regras ja cobrem.
            "cobertura": {
                c["origem_categorizacao"]: c["n"]
                for c in conn.execute(
                    "SELECT origem_categorizacao, COUNT(*) AS n "
                    "FROM extrato_efetivo GROUP BY origem_categorizacao")
            },
        }


def previa_regra(dados: dict, limite: int = 8) -> dict:
    """O que uma regra ainda nao salva faria: total e amostra, sem gravar.

    Casa como a view casa a renomeacao (descricao manual ou original), e mostra
    o antes (como a transacao esta hoje) e o depois (o que a regra poria).
    """
    campo = dados.get("campo") if dados.get("campo") in CAMPOS_VALIDOS else "descricao"
    operador = dados.get("operador") if dados.get("operador") in OPERADORES_VALIDOS else "contem"
    try:
        condicoes = cond.limpar(_condicoes_recebidas(dados), operador)
    except ValueError:
        condicoes = []
    if not condicoes:
        return {"total": 0, "amostra": []}

    def numero(chave: str) -> float | None:
        bruto = str(dados.get(chave) if dados.get(chave) is not None else "").strip()
        if not bruto:
            return None
        bruto = bruto.replace("R$", "").replace(" ", "")
        if "," in bruto:
            bruto = bruto.replace(".", "").replace(",", ".")
        try:
            return abs(float(bruto))
        except ValueError:
            return None

    minimo, maximo = numero("valorMin"), numero("valorMax")

    def casa(texto: str) -> bool:
        return cond.casa(texto, condicoes, operador)

    with _abrir() as conn:
        categorias = {c["id"]: c for c in conn.execute(
            "SELECT id, nome, cor FROM extrato_categorias")}
        linhas = conn.execute(
            "SELECT e.transacao_id, e.data, e.descricao, e.valor, e.categoria_id, "
            "       e.incluida, COALESCE(a.descricao_manual, t.descricao) AS original, "
            "       t.categoria AS categoria_pluggy "
            "  FROM extrato_efetivo e "
            "  JOIN pluggy_transacoes t ON t.transacao_id = e.transacao_id "
            "  LEFT JOIN extrato_ajustes a ON a.transacao_id = e.transacao_id "
            " ORDER BY e.data DESC, e.transacao_id"
        ).fetchall()

    nova_cat = dados.get("categoriaId") or None
    nova_desc = str(dados.get("descricaoNova") or "").strip() or None
    ignorar = bool(dados.get("ignorarCalculos"))
    total, amostra, mudam = 0, [], 0
    for l in linhas:
        if not casa(l["categoria_pluggy"] if campo == "categoria_original" else l["original"]):
            continue
        valor = abs(l["valor"] or 0)
        if (minimo is not None and valor < minimo) or (maximo is not None and valor > maximo):
            continue
        total += 1
        cat_antes = categorias.get(l["categoria_id"])
        cat_depois = categorias.get(nova_cat) if nova_cat else cat_antes
        depois_desc = nova_desc or l["descricao"]
        muda = (depois_desc != l["descricao"] or (nova_cat and nova_cat != l["categoria_id"])
                or (ignorar and l["incluida"]))
        mudam += bool(muda)
        if len(amostra) < limite:
            amostra.append({
                "data": l["data"], "valor": l["valor"],
                "antes": {"descricao": l["descricao"],
                          "categoria": cat_antes["nome"] if cat_antes else None,
                          "cor": cat_antes["cor"] if cat_antes else None,
                          "incluida": bool(l["incluida"])},
                "depois": {"descricao": depois_desc,
                           "categoria": cat_depois["nome"] if cat_depois else None,
                           "cor": cat_depois["cor"] if cat_depois else None,
                           "incluida": bool(l["incluida"]) and not ignorar},
            })
    return {"total": total, "mudam": mudam, "amostra": amostra}


def _validar_regra(dados: dict) -> dict:
    operador = str(dados.get("operador") or "contem")
    if operador not in OPERADORES_VALIDOS:
        raise ValueError(f"Operador inválido: {operador}")
    condicoes = cond.limpar(_condicoes_recebidas(dados), operador)
    if not condicoes:
        raise ValueError("Informe pelo menos um termo a procurar.")
    termos = [c["termo"] for c in condicoes]
    termo = next(c["termo"] for c in condicoes if c["operador"] != "nao_contem")

    campo = str(dados.get("campo") or "descricao")
    if campo not in CAMPOS_VALIDOS:
        raise ValueError(f"Campo inválido: {campo}")

    categoria_id = dados.get("categoriaId") or None
    descricao_nova = str(dados.get("descricaoNova") or "").strip()[:240] or None
    ignorar = 1 if dados.get("ignorarCalculos") else 0
    if not categoria_id and not descricao_nova and not ignorar:
        raise ValueError(
            "A regra precisa definir uma categoria, renomear a descrição, "
            "marcar 'fora dos cálculos' ou combinar essas ações."
        )

    try:
        prioridade = int(dados.get("prioridade", 100))
    except (TypeError, ValueError):
        prioridade = 100

    def valor_opcional(chave: str) -> float | None:
        bruto = dados.get(chave)
        if bruto is None or str(bruto).strip() == "":
            return None
        texto = str(bruto).replace("R$", "").replace(" ", "").strip()
        if "," in texto:
            texto = texto.replace(".", "").replace(",", ".")
        try:
            valor = float(texto)
        except (TypeError, ValueError):
            raise ValueError("Informe valores mínimo e máximo válidos.")
        if valor < 0:
            raise ValueError("A faixa de valores não pode ser negativa.")
        return round(valor, 2)

    valor_min = valor_opcional("valorMin")
    valor_max = valor_opcional("valorMax")
    if valor_min is not None and valor_max is not None and valor_min > valor_max:
        raise ValueError("O valor mínimo não pode ser maior que o valor máximo.")

    return {
        "nome": str(dados.get("nome") or termo).strip()[:120],
        "campo": campo,
        "operador": operador,
        "termo": termo,
        "termos": termos,
        "condicoes": condicoes,
        "valor_min": valor_min,
        "valor_max": valor_max,
        "categoria_id": categoria_id,
        "descricao_nova": descricao_nova,
        "ignorar_calculos": ignorar,
        "prioridade": prioridade,
        "ativo": 0 if dados.get("ativo") is False else 1,
    }


def criar_regra(dados: dict) -> dict:
    import uuid
    from datetime import datetime

    r = _validar_regra(dados)
    novo_id = f"usr_{uuid.uuid4().hex[:12]}"
    with _abrir() as conn:
        if r["categoria_id"] and not conn.execute(
            "SELECT 1 FROM extrato_categorias WHERE id = ?", (r["categoria_id"],)
        ).fetchone():
            raise ValueError(f"Categoria inexistente: {r['categoria_id']}")
        conn.execute(
            "INSERT INTO extrato_regras (id, nome, campo, operador, termo, "
            "valor_min, valor_max, categoria_id, descricao_nova, ignorar_calculos, "
            "prioridade, ativo, sistema, criado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (novo_id, r["nome"], r["campo"], r["operador"], r["termo"],
             r["valor_min"], r["valor_max"], r["categoria_id"],
             r["descricao_nova"], r["ignorar_calculos"],
             r["prioridade"], r["ativo"],
             datetime.now().isoformat(timespec="seconds")),
        )
        _substituir_termos_regra(conn, novo_id, r["condicoes"])
        conn.commit()
    return {"ok": True, "id": novo_id}


def atualizar_regra(regra_id: str, dados: dict) -> dict:
    r = _validar_regra(dados)
    with _abrir() as conn:
        existente = conn.execute(
            "SELECT sistema FROM extrato_regras WHERE id = ?", (regra_id,)
        ).fetchone()
        if not existente:
            raise ValueError("Regra não encontrada.")
        # Regra de sistema e infraestrutura de calculo, nao preferencia do
        # usuario: mexer no termo dela quebra a exclusao de transferencia
        # propria e de pagamento de fatura, e o estrago aparece longe daqui,
        # como total negativo numa categoria.
        if existente["sistema"]:
            raise ValueError("Regras de sistema não podem ser editadas.")
        conn.execute(
            "UPDATE extrato_regras SET nome = ?, campo = ?, operador = ?, termo = ?, "
            "valor_min = ?, valor_max = ?, categoria_id = ?, descricao_nova = ?, ignorar_calculos = ?, "
            "prioridade = ?, ativo = ? "
            "WHERE id = ?",
            (r["nome"], r["campo"], r["operador"], r["termo"],
             r["valor_min"], r["valor_max"], r["categoria_id"],
             r["descricao_nova"], r["ignorar_calculos"], r["prioridade"],
             r["ativo"], regra_id),
        )
        _substituir_termos_regra(conn, regra_id, r["condicoes"])
        conn.commit()
    return {"ok": True, "id": regra_id}


def remover_regra(regra_id: str) -> dict:
    with _abrir() as conn:
        linha = conn.execute(
            "SELECT sistema FROM extrato_regras WHERE id = ?", (regra_id,)
        ).fetchone()
        if not linha:
            raise ValueError("Regra não encontrada.")
        if linha["sistema"]:
            raise ValueError("Regras de sistema não podem ser excluídas.")
        conn.execute("DELETE FROM extrato_regra_termos WHERE regra_id = ?", (regra_id,))
        conn.execute("DELETE FROM extrato_regras WHERE id = ?", (regra_id,))
        conn.commit()
    return {"ok": True, "id": regra_id, "removida": True}


# --------------------------------------------------------------------------
# Regras de entradas: somente créditos reconhecidos aqui compõem o salário.
# --------------------------------------------------------------------------

def _validar_regra_entrada(dados: dict) -> dict:
    operador = str(dados.get("operador") or "contem")
    if operador not in OPERADORES_VALIDOS:
        raise ValueError(f"Operador inválido: {operador}")
    condicoes = cond.limpar(_condicoes_recebidas(dados), operador)
    if not condicoes:
        raise ValueError("Informe o termo a procurar na descrição.")
    termo = next(c["termo"] for c in condicoes if c["operador"] != "nao_contem")
    nome = str(dados.get("nome") or termo).strip()[:120]
    try:
        dia_inicio = int(dados.get("diaInicio", 1))
        dia_fim = int(dados.get("diaFim", 31))
        deslocamento = int(dados.get("deslocamentoMeses", 0))
    except (TypeError, ValueError):
        raise ValueError("Período ou competência inválidos.") from None
    if not (1 <= dia_inicio <= dia_fim <= 31):
        raise ValueError("Informe um período de dias entre 1 e 31.")
    if deslocamento not in {-1, 0, 1}:
        raise ValueError("A competência deve ser o mês anterior, atual ou seguinte.")
    return {
        "nome": nome,
        "operador": operador,
        "termo": termo,
        # Um termo só com o operador da regra é o formato antigo: fica sem JSON.
        "condicoes": None if len(condicoes) == 1 and condicoes[0]["operador"] == operador
                     else _json_condicoes(condicoes),
        "dia_inicio": dia_inicio,
        "dia_fim": dia_fim,
        "deslocamento_meses": deslocamento,
        "ativo": 0 if dados.get("ativo") is False else 1,
    }


def _substituir_termos_regra(
    conn: sqlite3.Connection, regra_id: str, condicoes: list
) -> None:
    conn.execute("DELETE FROM extrato_regra_termos WHERE regra_id = ?", (regra_id,))
    linhas = [c if isinstance(c, dict) else {"termo": c} for c in condicoes]
    conn.executemany(
        "INSERT INTO extrato_regra_termos (regra_id, ordem, termo, operador, ligacao) "
        "VALUES (?, ?, ?, ?, ?)",
        [(regra_id, ordem, c["termo"], c.get("operador") or "", c.get("ligacao") or "OU")
         for ordem, c in enumerate(linhas)],
    )


def _condicoes_recebidas(dados: dict) -> list:
    """Aceita o formato novo (condicoes) e os antigos (termos / termo)."""
    if isinstance(dados.get("condicoes"), list):
        return dados["condicoes"]
    if isinstance(dados.get("termos"), list):
        return [{"termo": t} for t in dados["termos"]]
    return [{"termo": dados.get("termo")}]


def _condicoes_entrada(e) -> list[dict]:
    import json
    try:
        lista = json.loads(e["condicoes"]) if e["condicoes"] else None
    except (TypeError, ValueError, IndexError, KeyError):
        lista = None
    if lista:
        return [{"termo": x[0], "operador": x[1] or e["operador"], "ligacao": x[2] or "OU"} for x in lista]
    return [{"termo": e["termo"], "operador": e["operador"], "ligacao": "OU"}]


def _json_condicoes(condicoes: list[dict]) -> str:
    import json
    return json.dumps([[c["termo"], c["operador"], c["ligacao"]] for c in condicoes], ensure_ascii=False)


# Um valor só, sem escopo por mês ou ano: é "quanto eu espero receber por
# mês", não uma previsão específica de uma competência. Guardado em app_meta
# por ser um ajuste manual isolado, no mesmo esquema de fatura_confirmada em
# pluggy_extrato.py -- não precisa de tabela própria para um único número.
_CHAVE_VALOR_ESPERADO = "entradas_valor_esperado"


def valor_esperado_entradas(conn: sqlite3.Connection) -> float | None:
    linha = conn.execute(
        "SELECT valor FROM app_meta WHERE chave = ?", (_CHAVE_VALOR_ESPERADO,)
    ).fetchone()
    if not linha:
        return None
    try:
        return float(linha["valor"])
    except (TypeError, ValueError):
        return None


def definir_valor_esperado_entradas(dados: dict) -> dict:
    """Valor manual que passa a valer no lugar da média em mês incompleto.

    Enviar null/vazio remove o ajuste e devolve o cálculo à média automática.
    """
    bruto = dados.get("valor")
    with _abrir() as conn:
        if bruto in (None, ""):
            conn.execute("DELETE FROM app_meta WHERE chave = ?", (_CHAVE_VALOR_ESPERADO,))
            conn.commit()
            return {"ok": True, "valor": None}
        try:
            valor = max(0.0, float(bruto))
        except (TypeError, ValueError):
            raise ValueError("Valor esperado inválido.") from None
        conn.execute(
            "INSERT INTO app_meta (chave, valor) VALUES (?, ?) "
            "ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor",
            (_CHAVE_VALOR_ESPERADO, str(valor)),
        )
        conn.commit()
    return {"ok": True, "valor": valor}


def _so_contas_ativas(conn: sqlite3.Connection) -> None:
    """Registra conta_ativa(conta_id) na conexão, para as consultas de Entradas.

    Uma reconexão deixa a conexão antiga com uma cópia de cada transação (o
    mesmo crédito aparecia duas vezes: conexão atual e conexão antiga). O
    resto do app já filtra por contas ativas (pluggy_extrato.contas_ativas);
    Entradas consultava a cópia materializada sem esse filtro e somava as
    duas.
    """
    import pluggy_extrato as px
    ativas = set(px.contas_ativas(conn))
    conn.create_function("conta_ativa", 1, lambda conta: 1 if conta in ativas else 0)


def serie_entradas_por_regra(meses: int = 12, ate: str = "") -> dict:
    """Quanto cada regra de entrada trouxe, mes a mes, nos ultimos `meses`.

    Existe para o simulador poder partir da media de CADA fonte de receita, e
    nao de um total agregado -- e assim dar para perguntar "e se uma delas
    cair?".

    Um credito pode casar com mais de uma regra. A camada atribui sempre a
    PRIMEIRA por `criado_em, id` (ver `_COMPETENCIA_ENTRADA`), e e essa regra
    que define a competencia. Aqui a mesma ordem e repetida: sem ela o mesmo
    credito entraria em duas linhas e a soma por regra nao bateria com o total
    da tela de Entradas.

    O denominador da media e o numero de meses COBERTOS pelo extrato na
    janela, igual para todas as regras -- nao o numero de meses em que aquela
    regra apareceu. A diferenca importa: uma fonte que entrou em 4 dos 12
    meses, dividida pelos proprios 4, daria a media "quando ela vem"; num mes
    simulado isso afirmaria que ela vem sempre. Somando as regras assim, as
    receitas do mes dobravam. Mes sem aquela entrada e um zero legitimo.

    O que fica de fora do denominador e o mes que o extrato nem cobre (antes
    da primeira importacao), que seria dado ausente e nao receita zero.
    """
    meses = max(1, min(36, int(meses or 12)))
    with _abrir() as conn:
        garantir_extrato_materializado(conn)
        _so_contas_ativas(conn)
        fim = str(ate or "")[:7]
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", fim):
            fim = date.today().strftime("%Y-%m")
        ano, mes_numero = int(fim[:4]), int(fim[5:7])
        janela = []
        for passo in range(meses - 1, -1, -1):
            total_meses = ano * 12 + (mes_numero - 1) - passo
            janela.append(f"{total_meses // 12:04d}-{total_meses % 12 + 1:02d}")
        inicio = janela[0]

        regras = [
            {"id": l["id"], "nome": l["nome"], "valores": {}}
            for l in conn.execute(
                f"SELECT id, nome FROM extrato_regras_entradas "
                f"WHERE ativo = 1 ORDER BY {ORDEM_REGRAS_ENTRADA.replace('e.', '')}")
        ]
        por_id = {r["id"]: r for r in regras}

        # A regra vencedora vem da mesma subconsulta de _COMPETENCIA_ENTRADA,
        # so que devolvendo o id em vez da competencia.
        casa = entrada_casa("t.descricao", "t.data")
        for linha in conn.execute(
            f"""
            SELECT (SELECT e.id FROM extrato_regras_entradas e
                     WHERE {casa}
                     ORDER BY {ORDEM_REGRAS_ENTRADA} LIMIT 1) AS regra_id,
                   t.competencia_entrada AS competencia,
                   SUM(ABS(t.valor)) AS total
              FROM extrato_efetivo_cache t
             WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1 AND t.entrada_considerada = 1
               AND t.competencia_entrada BETWEEN ? AND ?
               AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                                WHERE x.transacao_id = t.transacao_id)
             GROUP BY regra_id, competencia
            """,
            (inicio, fim),
        ):
            regra = por_id.get(linha["regra_id"])
            if regra is not None:
                regra["valores"][linha["competencia"]] = round(float(linha["total"] or 0), 2)

    total: dict[str, float] = {}
    for regra in regras:
        for competencia, valor in regra["valores"].items():
            total[competencia] = round(total.get(competencia, 0.0) + valor, 2)

    # Mes coberto = mes em que ALGUMA entrada apareceu. E a melhor evidencia
    # disponivel de que o extrato alcanca aquele mes.
    cobertos = [m for m in janela if total.get(m)]

    def resumir(valores: dict) -> dict:
        soma = sum(valores.get(m, 0.0) for m in cobertos)
        return {
            "valores": valores,
            "mesesComDado": sum(1 for m in cobertos if valores.get(m)),
            "media": round(soma / len(cobertos), 2) if cobertos else 0.0,
        }

    for regra in regras:
        regra.update(resumir(regra["valores"]))

    return {"meses": janela, "mesesCobertos": len(cobertos),
            "regras": regras, "total": resumir(total)}


def entradas_payload(mes: str) -> dict:
    with _abrir() as conn:
        # Cada regra escaneia todo credito do historico 3x (afetadas,
        # afetadas_mes, total_mes); direto na view isso reavaliava a
        # categorizacao inteira de toda transacao so pra checar tipo/data/
        # descricao, que nem sao colunas caras. So a copia materializada,
        # nao a view.
        garantir_extrato_materializado(conn)
        _so_contas_ativas(conn)
        valor_esperado = valor_esperado_entradas(conn)
        regras = [
            {
                "id": l["id"],
                "nome": l["nome"],
                "operador": l["operador"],
                "termo": l["termo"], "condicoes": _condicoes_entrada(l),
                "diaInicio": l["dia_inicio"],
                "diaFim": l["dia_fim"],
                "deslocamentoMeses": l["deslocamento_meses"],
                "ativo": bool(l["ativo"]),
                "afetadas": l["afetadas"],
                "afetadasMes": l["afetadas_mes"],
                "totalMes": float(l["total_mes"] or 0),
            }
            for l in conn.execute(
                """
                SELECT e.*,
                       (SELECT COUNT(*) FROM extrato_efetivo_cache t
                         WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1
                           AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                                           WHERE x.transacao_id = t.transacao_id)
                           AND CAST(SUBSTR(t.data, 9, 2) AS INTEGER)
                               BETWEEN e.dia_inicio AND e.dia_fim AND (
                           casa_cond(e.operador, COALESCE(e.condicoes, json_array(json_array(e.termo, '', 'OU'))), t.descricao) = 1
                         )) AS afetadas,
                       (SELECT COUNT(*) FROM extrato_efetivo_cache t
                         WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1
                           AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                                           WHERE x.transacao_id = t.transacao_id)
                           AND STRFTIME('%Y-%m', DATE(SUBSTR(t.data, 1, 7) || '-01',
                               PRINTF('%+d month', e.deslocamento_meses))) = ?
                           AND CAST(SUBSTR(t.data, 9, 2) AS INTEGER)
                               BETWEEN e.dia_inicio AND e.dia_fim AND (
                           casa_cond(e.operador, COALESCE(e.condicoes, json_array(json_array(e.termo, '', 'OU'))), t.descricao) = 1
                         )) AS afetadas_mes,
                       (SELECT COALESCE(SUM(ABS(t.valor)), 0) FROM extrato_efetivo_cache t
                         WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1
                           AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                                           WHERE x.transacao_id = t.transacao_id)
                           AND STRFTIME('%Y-%m', DATE(SUBSTR(t.data, 1, 7) || '-01',
                               PRINTF('%+d month', e.deslocamento_meses))) = ?
                           AND CAST(SUBSTR(t.data, 9, 2) AS INTEGER)
                               BETWEEN e.dia_inicio AND e.dia_fim AND (
                           casa_cond(e.operador, COALESCE(e.condicoes, json_array(json_array(e.termo, '', 'OU'))), t.descricao) = 1
                         )) AS total_mes
                FROM extrato_regras_entradas e
                ORDER BY e.criado_em, e.id
                """,
                (mes, mes),
            )
        ]

        transacoes = [
            {
                "id": l["transacao_id"],
                "data": l["data"][:10],
                "descricao": l["descricao"],
                "valor": float(abs(l["valor"])),
                "conta": l["conta_nome"],
                "ativa": not bool(l["excluida_entrada"]),
            }
            for l in conn.execute(
                """
                SELECT t.transacao_id, t.data, t.descricao, t.valor,
                       COALESCE(c.nome, 'Conta') AS conta_nome,
                       CASE WHEN x.transacao_id IS NULL THEN 0 ELSE 1 END AS excluida_entrada
                FROM extrato_efetivo_cache t
                LEFT JOIN pluggy_contas c ON c.conta_id = t.conta_id
                LEFT JOIN extrato_entradas_exclusoes x ON x.transacao_id = t.transacao_id
                WHERE t.competencia_entrada = ? AND t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1
                  AND t.incluida = 1 AND t.entrada_considerada = 1
                ORDER BY t.data DESC, t.ordem DESC, t.transacao_id
                """,
                (mes,),
            )
        ]

    return {
        "mes": mes,
        "total": sum(t["valor"] for t in transacoes if t["ativa"]),
        "quantidade": sum(1 for t in transacoes if t["ativa"]),
        "quantidadeExcluida": sum(1 for t in transacoes if not t["ativa"]),
        "regrasAtivas": sum(1 for r in regras if r["ativo"]),
        "regras": regras,
        "transacoes": transacoes,
        "valorEsperado": valor_esperado,
        "naoReconhecidas": _creditos_nao_reconhecidos(mes),
        "insights": entradas_insights(mes, valor_esperado,
                                      sum(t["valor"] for t in transacoes if t["ativa"])),
    }


def _creditos_nao_reconhecidos(mes: str, limite: int = 40) -> list[dict]:
    """Creditos do mes que nenhuma regra de entrada pegou.

    Fica so o que conta nos calculos (incluida = 1): transferencia entre contas
    proprias e resgate de cofrinho ja saem pelas regras de sistema, e nao sao
    renda que faltou reconhecer.
    """
    with _abrir() as conn:
        garantir_extrato_materializado(conn)
        _so_contas_ativas(conn)
        return [
            {"id": l["transacao_id"], "data": l["data"][:10], "descricao": l["descricao"],
             "valor": float(abs(l["valor"])), "conta": l["conta_nome"]}
            for l in conn.execute(
                """
                SELECT t.transacao_id, t.data, t.descricao, t.valor,
                       COALESCE(c.nome, 'Conta') AS conta_nome
                  FROM extrato_efetivo_cache t
                  LEFT JOIN pluggy_contas c ON c.conta_id = t.conta_id
                 WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1 AND t.incluida = 1
                   AND t.entrada_considerada = 0
                   AND SUBSTR(t.data, 1, 7) = ?
                 ORDER BY ABS(t.valor) DESC, t.data DESC
                 LIMIT ?
                """,
                (mes, limite),
            )
        ]


def _mediana(valores: list[float]) -> float | None:
    ordenados = sorted(valores)
    if not ordenados:
        return None
    meio = len(ordenados) // 2
    return ordenados[meio] if len(ordenados) % 2 else (ordenados[meio - 1] + ordenados[meio]) / 2


def _mes_mais(mes: str, passos: int) -> str:
    total = int(mes[:4]) * 12 + int(mes[5:7]) - 1 + passos
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def entradas_insights(mes: str, valor_esperado: float | None, recebido: float) -> dict:
    """Leituras sobre a renda do mes, todas derivadas dos 12 meses anteriores.

    A janela de comparacao termina no mes ANTERIOR ao escolhido: comparar o
    mes com uma media que o inclui puxaria a media para ele e esconderia
    justamente o desvio que se quer mostrar.
    """
    from datetime import date as _date

    anterior = _mes_mais(mes, -1)
    serie = serie_entradas_por_regra(12, anterior)
    janela = serie["meses"]
    media_total = serie["total"]["media"]

    # Dia de chegada e valor de cada credito por regra: a serie so traz somas.
    casa = entrada_casa("t.descricao", "t.data")
    chegadas: dict[str, list[dict]] = {}
    with _abrir() as conn:
        garantir_extrato_materializado(conn)
        _so_contas_ativas(conn)
        deslocamentos = {l["id"]: l["deslocamento_meses"] for l in conn.execute(
            "SELECT id, deslocamento_meses FROM extrato_regras_entradas")}
        for l in conn.execute(
            f"""
            SELECT (SELECT e.id FROM extrato_regras_entradas e WHERE {casa}
                     ORDER BY {ORDEM_REGRAS_ENTRADA} LIMIT 1) AS regra_id,
                   t.competencia_entrada AS competencia, t.data, ABS(t.valor) AS valor
              FROM extrato_efetivo_cache t
             WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1 AND t.entrada_considerada = 1
               AND t.competencia_entrada BETWEEN ? AND ?
               AND NOT EXISTS (SELECT 1 FROM extrato_entradas_exclusoes x
                                WHERE x.transacao_id = t.transacao_id)
            """,
            (janela[0], mes),
        ):
            if l["regra_id"]:
                chegadas.setdefault(l["regra_id"], []).append(
                    {"competencia": l["competencia"], "data": l["data"][:10],
                     "valor": float(l["valor"] or 0)})

    hoje = _date.today()
    mes_corrente = hoje.strftime("%Y-%m")
    fontes, avisos = [], []
    for regra in serie["regras"]:
        historico = [c for c in chegadas.get(regra["id"], []) if c["competencia"] != mes]
        do_mes = [c for c in chegadas.get(regra["id"], []) if c["competencia"] == mes]
        meses_com = regra["mesesComDado"]
        cobertos = max(1, serie["mesesCobertos"])
        proporcao = meses_com / cobertos
        regularidade = ("regular" if proporcao >= .8 else "frequente" if proporcao >= .5
                        else "irregular" if proporcao >= .2 else "eventual")
        dia_tipico = _mediana([int(c["data"][8:10]) for c in historico])
        valor_tipico = _mediana([c["valor"] for c in historico])
        ultima = max((c["data"] for c in chegadas.get(regra["id"], [])), default=None)
        fonte = {
            "id": regra["id"], "nome": regra["nome"], "media": regra["media"],
            "mesesComDado": meses_com, "mesesCobertos": serie["mesesCobertos"],
            "regularidade": regularidade,
            "diaTipico": round(dia_tipico) if dia_tipico else None,
            "ultima": ultima, "recebidoMes": round(sum(c["valor"] for c in do_mes), 2),
            "chegouNoMes": bool(do_mes), "proxima": None, "atrasoDias": None,
        }

        # Pontualidade: dia em que caiu neste mes contra o dia de costume.
        if do_mes and dia_tipico and meses_com >= 3:
            dia = min(int(c["data"][8:10]) for c in do_mes)
            fonte["atrasoDias"] = round(dia - dia_tipico)
            if abs(fonte["atrasoDias"]) >= 2:
                quando = "depois" if fonte["atrasoDias"] > 0 else "antes"
                avisos.append({"tipo": "pontualidade", "fonte": regra["nome"],
                               "texto": f"{regra['nome']} caiu {abs(fonte['atrasoDias'])} dias "
                                        f"{quando} do costume (dia {round(dia_tipico)})."})

        # Proxima entrada: so para quem costuma vir e ainda nao veio no mes
        # corrente. Mes passado sem a entrada e fonte parada, nao previsao.
        if (mes == mes_corrente and not do_mes and dia_tipico
                and regularidade in ("regular", "frequente")):
            import calendar
            # Competência não é mês de pagamento: salário do fim do mês que
            # conta no seguinte cai no mês ANTERIOR à competência.
            pagamento = _mes_mais(mes, -deslocamentos.get(regra["id"], 0))
            ultimo_dia = calendar.monthrange(int(pagamento[:4]), int(pagamento[5:7]))[1]
            prevista = f"{pagamento}-{min(round(dia_tipico), ultimo_dia):02d}"
            # Data já passada não é "próxima": é entrada que não veio.
            if prevista >= hoje.isoformat():
                fonte["proxima"] = prevista
            # Só cobra atraso de fonte regular. Fonte "frequente" costuma ser
            # alternativa de outra (o mesmo pagador por dois caminhos), e
            # avisar a ausência dela no mês em que a outra veio é ruído.
            elif regularidade == "regular":
                avisos.append({"tipo": "atrasada", "fonte": regra["nome"],
                               "texto": f"{regra['nome']} costuma cair por volta de "
                                        f"{prevista[8:10]}/{prevista[5:7]} e ainda não chegou."})

        # Fonte parada: vinha com frequencia e sumiu nos dois ultimos meses.
        ultimos = janela[-2:]
        if meses_com >= 3 and not any(regra["valores"].get(m) for m in ultimos):
            sem = 0
            for m in reversed(janela):
                if regra["valores"].get(m):
                    break
                sem += 1
            avisos.append({"tipo": "parada", "fonte": regra["nome"],
                           "texto": f"{regra['nome']} não aparece há {sem} meses; "
                                    f"vinha em {meses_com} dos {serie['mesesCobertos']}."})

        # Valor fora do padrao dentro de uma fonte conhecida.
        if valor_tipico and meses_com >= 3:
            for c in do_mes:
                if c["valor"] >= 1.5 * valor_tipico:
                    avisos.append({"tipo": "fora_do_padrao", "fonte": regra["nome"],
                                   "texto": f"{regra['nome']} veio {c['valor'] / valor_tipico:.1f}× "
                                            f"o valor de costume em {c['data'][8:10]}/{c['data'][5:7]}."})
        fontes.append(fonte)

    # Credito grande sem regra: provavelmente nao e renda recorrente, mas
    # merece olhar (ou virar regra).
    for c in _creditos_nao_reconhecidos(mes, 5):
        if media_total and c["valor"] >= .3 * media_total:
            avisos.append({"tipo": "credito_grande", "fonte": None, "id": c["id"],
                           "texto": f"Crédito sem regra de {c['data'][8:10]}/{c['data'][5:7]} "
                                    f"equivale a {round(100 * c['valor'] / media_total)}% da renda média."})

    total_12m = sum(f["media"] for f in fontes) or 0
    maior = max(fontes, key=lambda f: f["media"], default=None)
    concentracao = (round(100 * maior["media"] / total_12m) if maior and total_12m else None)
    if concentracao and concentracao >= 80 and len([f for f in fontes if f["media"]]) > 1:
        avisos.append({"tipo": "concentracao", "fonte": maior["nome"],
                       "texto": f"{concentracao}% da renda média vem de {maior['nome']}."})

    referencia = valor_esperado if valor_esperado else media_total
    proximas = sorted((f for f in fontes if f["proxima"]), key=lambda f: f["proxima"])
    return {
        "mediaMensal": media_total,
        "mesesCobertos": serie["mesesCobertos"],
        "referencia": referencia,
        "referenciaOrigem": "esperado" if valor_esperado else "media",
        "pctDaReferencia": round(100 * recebido / referencia) if referencia else None,
        "variacaoMedia": round(100 * (recebido - media_total) / media_total) if media_total else None,
        "proxima": {"fonte": proximas[0]["nome"], "data": proximas[0]["proxima"]} if proximas else None,
        "concentracao": {"fonte": maior["nome"], "pct": concentracao} if concentracao else None,
        "serie": {"meses": janela, "total": serie["total"]["valores"]},
        "serieRegras": {r["id"]: r["valores"] for r in serie["regras"]},
        # Janela do gráfico: fixa nos 13 meses até hoje (ou até o mês
        # escolhido, se ele estiver à frente). Presa ao mês escolhido, ela
        # andava a cada troca de mês e as barras mudavam de lugar.
        # O mês seguinte entra sempre: salário do fim do mês já é do próximo.
        "grafico": _janela_do_grafico(max(mes, _mes_mais(mes_corrente, 1))),
        "fontes": fontes,
        "avisos": avisos,
    }


def _janela_do_grafico(fim: str) -> dict:
    # Três anos-calendário inteiros (jan a dez), para o filtro de ano da tela.
    serie = serie_entradas_por_regra(36, f"{fim[:4]}-12")
    return {"meses": serie["meses"], "total": serie["total"]["valores"]}


def previa_regra_entrada(dados: dict, limite: int = 8) -> dict:
    """Quais creditos uma regra de entrada ainda nao salva pegaria, sem gravar."""
    operador = dados.get("operador") if dados.get("operador") in OPERADORES_VALIDOS else "contem"
    try:
        condicoes = cond.limpar(_condicoes_recebidas(dados), operador)
    except ValueError:
        condicoes = []
    if not condicoes:
        return {"total": 0, "valor": 0, "amostra": []}
    try:
        inicio = max(1, min(31, int(dados.get("diaInicio") or 1)))
        fim = max(inicio, min(31, int(dados.get("diaFim") or 31)))
        desloc = int(dados.get("deslocamentoMeses") or 0)
    except (TypeError, ValueError):
        inicio, fim, desloc = 1, 31, 0
    desloc = desloc if desloc in (-1, 0, 1) else 0
    with _abrir() as conn:
        garantir_extrato_materializado(conn)
        _so_contas_ativas(conn)
        linhas = conn.execute(
            "SELECT t.transacao_id, t.data, t.descricao, t.valor, t.entrada_considerada, "
            "       COALESCE(c.nome, 'Conta') AS conta_nome "
            "  FROM extrato_efetivo_cache t "
            "  LEFT JOIN pluggy_contas c ON c.conta_id = t.conta_id "
            " WHERE t.tipo = 'CREDIT' AND conta_ativa(t.conta_id) = 1 AND t.incluida = 1 "
            " ORDER BY t.data DESC, t.transacao_id").fetchall()
    total, soma, amostra = 0, 0.0, []
    for l in linhas:
        casou = cond.casa(l["descricao"], condicoes, operador)
        if not casou or not (inicio <= int(l["data"][8:10]) <= fim):
            continue
        total += 1
        soma += abs(l["valor"])
        if len(amostra) < limite:
            amostra.append({"data": l["data"][:10], "descricao": l["descricao"],
                            "valor": float(abs(l["valor"])), "conta": l["conta_nome"],
                            "competencia": _mes_mais(l["data"][:7], desloc),
                            "jaReconhecida": bool(l["entrada_considerada"])})
    return {"total": total, "valor": round(soma, 2), "amostra": amostra}


def definir_entrada_ativa(transacao_id: str, ativa: bool) -> dict:
    """Inclui ou exclui um único crédito dos totais de salário."""
    from datetime import datetime

    with _abrir() as conn:
        linha = conn.execute(
            "SELECT transacao_id, entrada_considerada FROM extrato_efetivo WHERE transacao_id = ?",
            (transacao_id,),
        ).fetchone()
        if not linha:
            raise ValueError("Lançamento não encontrado.")
        if not linha["entrada_considerada"]:
            raise ValueError("Este lançamento não é reconhecido por uma regra de entrada.")
        if ativa:
            conn.execute("DELETE FROM extrato_entradas_exclusoes WHERE transacao_id = ?",
                         (transacao_id,))
        else:
            conn.execute(
                "INSERT INTO extrato_entradas_exclusoes (transacao_id, criado_em) VALUES (?, ?) "
                "ON CONFLICT(transacao_id) DO NOTHING",
                (transacao_id, datetime.now().isoformat(timespec="seconds")),
            )
        conn.commit()
    return {"ok": True, "id": transacao_id, "ativa": bool(ativa)}


def criar_regra_entrada(dados: dict) -> dict:
    import uuid
    from datetime import datetime

    regra = _validar_regra_entrada(dados)
    regra_id = f"ent_{uuid.uuid4().hex[:12]}"
    with _abrir() as conn:
        conn.execute(
            "INSERT INTO extrato_regras_entradas "
            "(id, nome, operador, termo, condicoes, dia_inicio, dia_fim, deslocamento_meses, ativo, criado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (regra_id, regra["nome"], regra["operador"], regra["termo"], regra["condicoes"],
             regra["dia_inicio"], regra["dia_fim"], regra["deslocamento_meses"],
             regra["ativo"], datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
    return {"ok": True, "id": regra_id}


def atualizar_regra_entrada(regra_id: str, dados: dict) -> dict:
    regra = _validar_regra_entrada(dados)
    with _abrir() as conn:
        if not conn.execute(
            "SELECT 1 FROM extrato_regras_entradas WHERE id = ?", (regra_id,)
        ).fetchone():
            raise ValueError("Regra de entrada não encontrada.")
        conn.execute(
            "UPDATE extrato_regras_entradas SET nome = ?, operador = ?, termo = ?, condicoes = ?, "
            "dia_inicio = ?, dia_fim = ?, deslocamento_meses = ?, ativo = ? WHERE id = ?",
            (regra["nome"], regra["operador"], regra["termo"], regra["condicoes"],
             regra["dia_inicio"], regra["dia_fim"], regra["deslocamento_meses"], regra["ativo"],
             regra_id),
        )
        conn.commit()
    return {"ok": True, "id": regra_id}


def remover_regra_entrada(regra_id: str) -> dict:
    with _abrir() as conn:
        cursor = conn.execute(
            "DELETE FROM extrato_regras_entradas WHERE id = ?", (regra_id,)
        )
        if not cursor.rowcount:
            raise ValueError("Regra de entrada não encontrada.")
        conn.commit()
    return {"ok": True, "id": regra_id}


def _parcelas_irmas(conn: sqlite3.Connection, original: sqlite3.Row) -> list[str]:
    """Ids das outras parcelas da mesma compra parcelada.

    A Pluggy não manda um id de compra em comum entre as parcelas -- cada
    parcela é uma transação própria, só ligada às outras pelo mesmo cartão,
    a mesma descrição e o mesmo total de parcelas. É o sinal que dá pra usar.
    """
    total = int(original["parcela_total"] or 0)
    if total <= 1:
        return []
    # Muitos lojistas põem o contador na descrição ("Loja 7/10", "Loja 8/10")
    # e às vezes trocam maiúsculas entre as parcelas ("MLP*" e "Mlp*"): a
    # comparação ignora as duas coisas, senão nenhuma irmã é encontrada.
    def base(descricao: str) -> str:
        return normalizar(re.sub(r"\d+\s*/\s*\d+", " ", descricao or ""))
    alvo = base(original["descricao"])
    linhas = conn.execute(
        "SELECT transacao_id, descricao FROM pluggy_transacoes "
        "WHERE conta_id = ? AND parcela_total = ? AND transacao_id != ?",
        (original["conta_id"], total, original["transacao_id"]),
    ).fetchall()
    return [l["transacao_id"] for l in linhas if base(l["descricao"]) == alvo]


_COLUNAS_AJUSTE = ("categoria_id_manual", "calculo_override", "data_manual", "descricao_manual",
                   "valor_manual", "tipo_manual", "status_manual", "conta_id_manual",
                   "parcela_numero_manual", "parcela_total_manual")


def _aplicar_ajuste(conn: sqlite3.Connection, transacao_id: str, campos: dict) -> None:
    """Grava só as colunas de `campos` no ajuste da transação, preservando as
    outras. Ajuste que fica todo vazio é apagado (a transação volta à original)."""
    from datetime import datetime

    existente = conn.execute(
        "SELECT * FROM extrato_ajustes WHERE transacao_id = ?", (transacao_id,)).fetchone()
    valores = {col: (existente[col] if existente else None) for col in _COLUNAS_AJUSTE}
    valores.update(campos)
    if all(v is None for v in valores.values()):
        conn.execute("DELETE FROM extrato_ajustes WHERE transacao_id = ?", (transacao_id,))
        return
    colunas = ", ".join(_COLUNAS_AJUSTE)
    conn.execute(
        f"INSERT INTO extrato_ajustes (transacao_id, {colunas}, atualizado_em) "
        f"VALUES ({', '.join('?' for _ in range(len(_COLUNAS_AJUSTE) + 2))}) "
        "ON CONFLICT(transacao_id) DO UPDATE SET "
        + ", ".join(f"{c} = excluded.{c}" for c in _COLUNAS_AJUSTE) + ", atualizado_em = excluded.atualizado_em",
        (transacao_id, *[valores[c] for c in _COLUNAS_AJUSTE], datetime.now().isoformat(timespec="seconds")))


def _definir_categoria_manual(conn: sqlite3.Connection, transacao_id: str,
                              categoria_id: str | None) -> None:
    """Aplica só a categoria manual a uma transação, preservando qualquer
    outro ajuste que ela já tivesse (valor ou data corrigidos à parte, etc)."""
    from datetime import datetime

    existente = conn.execute(
        "SELECT * FROM extrato_ajustes WHERE transacao_id = ?", (transacao_id,)
    ).fetchone()
    valores = (
        categoria_id,
        existente["calculo_override"] if existente else None,
        existente["data_manual"] if existente else None,
        existente["descricao_manual"] if existente else None,
        existente["valor_manual"] if existente else None,
        existente["tipo_manual"] if existente else None,
        existente["status_manual"] if existente else None,
        existente["conta_id_manual"] if existente else None,
        existente["parcela_numero_manual"] if existente else None,
        existente["parcela_total_manual"] if existente else None,
    )
    if all(v is None for v in valores):
        conn.execute("DELETE FROM extrato_ajustes WHERE transacao_id = ?", (transacao_id,))
        return
    conn.execute(
        "INSERT INTO extrato_ajustes "
        "(transacao_id, categoria_id_manual, calculo_override, data_manual, "
        " descricao_manual, valor_manual, tipo_manual, status_manual, "
        " conta_id_manual, parcela_numero_manual, parcela_total_manual, atualizado_em) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(transacao_id) DO UPDATE SET "
        "categoria_id_manual = excluded.categoria_id_manual, "
        "atualizado_em = excluded.atualizado_em",
        (transacao_id, *valores, datetime.now().isoformat(timespec="seconds")),
    )


def ajustar_transacao(transacao_id: str, dados: dict) -> dict:
    """Grava substituições locais sem alterar a transação importada da Pluggy."""
    from datetime import datetime

    with _abrir() as conn:
        original = conn.execute(
            "SELECT * FROM pluggy_transacoes WHERE transacao_id = ?", (transacao_id,)
        ).fetchone()
        if not original:
            raise ValueError("Transação não encontrada.")

        if dados.get("restaurarTudo"):
            # Restaurar desfaz a edição da compra: vale para todas as parcelas.
            for tid in [transacao_id, *_parcelas_irmas(conn, original)]:
                conn.execute("DELETE FROM extrato_ajustes WHERE transacao_id = ?", (tid,))
            conn.commit()
            return {"ok": True, "id": transacao_id, "restaurada": True}

        existente = conn.execute(
            "SELECT * FROM extrato_ajustes WHERE transacao_id = ?", (transacao_id,)
        ).fetchone()

        def atual(chave: str, coluna: str):
            if chave in dados:
                valor = dados.get(chave)
                return None if valor in ("", "auto") else valor
            return existente[coluna] if existente else None

        categoria_id = atual("categoriaId", "categoria_id_manual")
        override = atual("incluidaNosCalculos", "calculo_override")
        if override is not None:
            override = 1 if override in (True, 1, "1", "true", "sim") else 0

        data_manual = atual("data", "data_manual")
        if data_manual is not None:
            data_manual = str(data_manual).strip()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data_manual):
                raise ValueError("Data inválida. Use o formato AAAA-MM-DD.")

        descricao_manual = atual("descricao", "descricao_manual")
        if descricao_manual is not None:
            descricao_manual = str(descricao_manual).strip()
            if not descricao_manual:
                raise ValueError("A descrição não pode ficar vazia.")

        valor_manual = atual("valor", "valor_manual")
        if valor_manual is not None:
            try:
                valor_manual = abs(float(valor_manual))
            except (TypeError, ValueError):
                raise ValueError("Valor inválido.") from None

        tipo_manual = atual("tipo", "tipo_manual")
        if tipo_manual is not None:
            tipo_manual = str(tipo_manual).upper()
            if tipo_manual not in {"DEBIT", "CREDIT"}:
                raise ValueError("Tipo inválido.")

        status_manual = atual("status", "status_manual")
        if status_manual is not None:
            status_manual = str(status_manual).upper()
            if status_manual not in {"POSTED", "PENDING"}:
                raise ValueError("Situação inválida.")

        conta_id_manual = atual("contaId", "conta_id_manual")
        if conta_id_manual and not conn.execute(
            "SELECT 1 FROM pluggy_contas WHERE conta_id = ?", (conta_id_manual,)
        ).fetchone():
            raise ValueError("Conta não encontrada.")

        parcela_numero = atual("parcelaNumero", "parcela_numero_manual")
        parcela_total = atual("parcelaTotal", "parcela_total_manual")
        try:
            parcela_numero = None if parcela_numero is None else max(1, int(parcela_numero))
            parcela_total = None if parcela_total is None else max(1, int(parcela_total))
        except (TypeError, ValueError):
            raise ValueError("Número de parcela inválido.") from None
        numero_efetivo = parcela_numero or int(original["parcela_numero"] or 1)
        total_efetivo = parcela_total or int(original["parcela_total"] or 1)
        if numero_efetivo > total_efetivo:
            raise ValueError("A parcela atual não pode ser maior que o total de parcelas.")

        if categoria_id and not conn.execute(
            "SELECT 1 FROM extrato_categorias WHERE id = ?", (categoria_id,)
        ).fetchone():
            raise ValueError(f"Categoria inexistente: {categoria_id}")

        valores = (
            categoria_id, override, data_manual, descricao_manual, valor_manual,
            tipo_manual, status_manual, conta_id_manual, parcela_numero, parcela_total,
        )
        if all(v is None for v in valores):
            conn.execute("DELETE FROM extrato_ajustes WHERE transacao_id = ?",
                         (transacao_id,))
        else:
            conn.execute(
                "INSERT INTO extrato_ajustes "
                "(transacao_id, categoria_id_manual, calculo_override, data_manual, "
                " descricao_manual, valor_manual, tipo_manual, status_manual, "
                " conta_id_manual, parcela_numero_manual, parcela_total_manual, atualizado_em) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(transacao_id) DO UPDATE SET "
                "categoria_id_manual = excluded.categoria_id_manual, "
                "calculo_override = excluded.calculo_override, "
                "data_manual = excluded.data_manual, "
                "descricao_manual = excluded.descricao_manual, "
                "valor_manual = excluded.valor_manual, "
                "tipo_manual = excluded.tipo_manual, "
                "status_manual = excluded.status_manual, "
                "conta_id_manual = excluded.conta_id_manual, "
                "parcela_numero_manual = excluded.parcela_numero_manual, "
                "parcela_total_manual = excluded.parcela_total_manual, "
                "atualizado_em = excluded.atualizado_em",
                (transacao_id, *valores,
                 datetime.now().isoformat(timespec="seconds")),
            )

        # Parcelamento: a mesma compra virou uma transação por mês. Toda edição
        # que é da COMPRA (categoria, nome, fora dos cálculos, tipo, conta e o
        # valor da parcela) vai para as irmãs; data, situação e número da
        # parcela são de cada uma e ficam. Só propaga o que mudou nesta edição
        # (o chip rápido manda só a categoria, e ela vai sempre).
        novos = {
            "categoria_id_manual": categoria_id, "calculo_override": override,
            "descricao_manual": descricao_manual, "tipo_manual": tipo_manual,
            "conta_id_manual": conta_id_manual, "valor_manual": valor_manual,
        }
        if set(dados.keys()) == {"categoriaId"}:
            mudou = {"categoria_id_manual": categoria_id}
        else:
            mudou = {col: v for col, v in novos.items()
                     if (existente[col] if existente else None) != v}
        irmas_atualizadas = 0
        if mudou:
            for irma_id in _parcelas_irmas(conn, original):
                campos = dict(mudou)
                # Valor só vai para a parcela de mesmo valor original (a
                # primeira às vezes difere por arredondamento).
                if "valor_manual" in campos:
                    valor_irma = conn.execute("SELECT valor FROM pluggy_transacoes WHERE transacao_id = ?",
                                              (irma_id,)).fetchone()
                    if not valor_irma or abs(abs(float(valor_irma[0] or 0)) - abs(float(original["valor"] or 0))) > 0.005:
                        campos.pop("valor_manual")
                if campos:
                    _aplicar_ajuste(conn, irma_id, campos)
                    irmas_atualizadas += 1

        conn.commit()

        linha = conn.execute(
            "SELECT e.categoria_id, e.origem_categorizacao, e.incluida, "
            "       e.motivo_exclusao, c.nome, c.cor "
            "FROM extrato_efetivo e "
            "LEFT JOIN extrato_categorias c ON c.id = e.categoria_id "
            "WHERE e.transacao_id = ?",
            (transacao_id,),
        ).fetchone()

    return {
        "ok": True,
        "id": transacao_id,
        "categoria": {"id": linha["categoria_id"], "nome": linha["nome"],
                      "cor": linha["cor"]},
        "origemCategorizacao": linha["origem_categorizacao"],
        "incluidaNosCalculos": bool(linha["incluida"]),
        "motivoExclusao": linha["motivo_exclusao"],
        "parcelasIrmasAtualizadas": irmas_atualizadas,
    }


_camada_pronta = False


def garantir_camada(conn: sqlite3.Connection, forcar: bool = False) -> None:
    """Cria/atualiza a camada — uma vez por processo.

    Isto roda no começo de toda requisição e faz DROP/CREATE da view mais o
    seed de 35 categorias, 74 traduções e as regras de sistema. Nada disso muda
    entre duas requisições do mesmo processo, então repetir só custava tempo
    (~14 ms por chamada, várias por tela).

    "forcar" existe para os testes e para quando o banco é recriado no meio da
    execução.
    """
    global _camada_pronta
    if _camada_pronta and not forcar:
        return
    _aplicar_camada(conn)
    _camada_pronta = True


def _aplicar_camada(conn: sqlite3.Connection) -> None:
    """Cria tabelas, semeia categorias/mapeamento/regras e (re)cria a view.

    Idempotente: pode rodar a cada requisicao. As categorias sao atualizadas em
    nome/cor, mas o que o usuario criou (regras nao-sistema e ajustes) nunca e
    tocado.
    """
    from datetime import datetime

    conn.executescript(SCHEMA)

    # Migracoes de bancos criados antes destas colunas.
    colunas = {l["name"] for l in conn.execute("PRAGMA table_info(extrato_categorias)")}
    for coluna, ddl in (
        ("pai_id", "ALTER TABLE extrato_categorias ADD COLUMN pai_id TEXT"),
        ("emoji", "ALTER TABLE extrato_categorias ADD COLUMN emoji TEXT NOT NULL DEFAULT ''"),
        ("personalizada",
         "ALTER TABLE extrato_categorias ADD COLUMN personalizada INTEGER NOT NULL DEFAULT 0"),
    ):
        if coluna not in colunas:
            conn.execute(ddl)

    colunas_ajustes = {
        l["name"] for l in conn.execute("PRAGMA table_info(extrato_ajustes)")
    }
    for coluna, ddl in (
        ("data_manual", "ALTER TABLE extrato_ajustes ADD COLUMN data_manual TEXT"),
        ("descricao_manual", "ALTER TABLE extrato_ajustes ADD COLUMN descricao_manual TEXT"),
        ("valor_manual", "ALTER TABLE extrato_ajustes ADD COLUMN valor_manual REAL"),
        ("tipo_manual", "ALTER TABLE extrato_ajustes ADD COLUMN tipo_manual TEXT"),
        ("status_manual", "ALTER TABLE extrato_ajustes ADD COLUMN status_manual TEXT"),
        ("conta_id_manual", "ALTER TABLE extrato_ajustes ADD COLUMN conta_id_manual TEXT"),
        ("parcela_numero_manual", "ALTER TABLE extrato_ajustes ADD COLUMN parcela_numero_manual INTEGER"),
        ("parcela_total_manual", "ALTER TABLE extrato_ajustes ADD COLUMN parcela_total_manual INTEGER"),
    ):
        if coluna not in colunas_ajustes:
            conn.execute(ddl)

    colunas_regras = {
        l["name"] for l in conn.execute("PRAGMA table_info(extrato_regras)")
    }
    for coluna, ddl in (
        ("descricao_nova", "ALTER TABLE extrato_regras ADD COLUMN descricao_nova TEXT"),
        ("valor_min", "ALTER TABLE extrato_regras ADD COLUMN valor_min REAL"),
        ("valor_max", "ALTER TABLE extrato_regras ADD COLUMN valor_max REAL"),
    ):
        if coluna not in colunas_regras:
            conn.execute(ddl)

    colunas_entradas = {
        l["name"] for l in conn.execute("PRAGMA table_info(extrato_regras_entradas)")
    }
    for coluna, ddl in (
        ("dia_inicio", "ALTER TABLE extrato_regras_entradas ADD COLUMN dia_inicio INTEGER NOT NULL DEFAULT 1"),
        ("dia_fim", "ALTER TABLE extrato_regras_entradas ADD COLUMN dia_fim INTEGER NOT NULL DEFAULT 31"),
        ("deslocamento_meses", "ALTER TABLE extrato_regras_entradas ADD COLUMN deslocamento_meses INTEGER NOT NULL DEFAULT 0"),
        ("condicoes", "ALTER TABLE extrato_regras_entradas ADD COLUMN condicoes TEXT"),
    ):
        if coluna not in colunas_entradas:
            conn.execute(ddl)

    # Condições E/OU: operador próprio de cada termo ('' = o da regra) e a
    # ligação com o termo anterior. O padrão OU mantém as regras antigas.
    colunas_termos = {
        l["name"] for l in conn.execute("PRAGMA table_info(extrato_regra_termos)")
    }
    for coluna, ddl in (
        ("operador", "ALTER TABLE extrato_regra_termos ADD COLUMN operador TEXT NOT NULL DEFAULT ''"),
        ("ligacao", "ALTER TABLE extrato_regra_termos ADD COLUMN ligacao TEXT NOT NULL DEFAULT 'OU'"),
    ):
        if coluna not in colunas_termos:
            conn.execute(ddl)

    agora = datetime.now().isoformat(timespec="seconds")

    # Duas passadas: os pais primeiro, senao a referencia pai_id apontaria para
    # uma linha que ainda nao existe.
    #
    # O UPDATE so toca em quem NAO foi personalizado. Assim continuo podendo
    # corrigir nome ou cor das categorias padrao, sem desfazer o que o usuario
    # editou -- e este seed roda a cada requisicao.
    for so_pais in (True, False):
        conn.executemany(
            "INSERT INTO extrato_categorias "
            "  (id, nome, cor, ativo, ordem, pai_id, emoji, personalizada) "
            "VALUES (?, ?, ?, 1, ?, ?, ?, 0) "
            "ON CONFLICT(id) DO UPDATE SET "
            "  nome = excluded.nome, cor = excluded.cor, ordem = excluded.ordem, "
            "  pai_id = excluded.pai_id, emoji = excluded.emoji "
            "WHERE extrato_categorias.personalizada = 0",
            [
                (cid, nome, cor, i, pai, emoji)
                for i, (cid, nome, cor, pai, emoji) in enumerate(CATEGORIAS)
                if (pai is None) == so_pais
            ],
        )

    conn.executemany(
        "INSERT INTO extrato_mapeamento_categorias (categoria_original, categoria_id) "
        "VALUES (?, ?) ON CONFLICT(categoria_original) DO UPDATE SET "
        "categoria_id = excluded.categoria_id",
        list(MAPEAMENTO.items()),
    )

    # Regras de sistema: inseridas se faltarem e mantidas obrigatoriamente
    # ativas. Os demais campos continuam editáveis.
    for regra in REGRAS_SISTEMA:
        conn.execute(
            "INSERT OR IGNORE INTO extrato_regras "
            "(id, nome, campo, operador, termo, categoria_id, ignorar_calculos, "
            " prioridade, ativo, sistema, criado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?)",
            (regra["id"], regra["nome"], regra["campo"], regra["operador"],
             regra["termo"], regra["categoria_id"], regra["ignorar_calculos"],
             regra["prioridade"], agora),
        )
        conn.execute(
            "UPDATE extrato_regras SET ativo = 1 WHERE id = ? AND sistema = 1",
            (regra["id"],),
        )

    # Migração transparente das regras antigas: o campo legado `termo` passa
    # a ser o primeiro item da nova lista, sem alterar nenhuma configuração.
    conn.execute(
        "INSERT INTO extrato_regra_termos (regra_id, ordem, termo) "
        "SELECT r.id, 0, r.termo FROM extrato_regras r "
        "WHERE NOT EXISTS (SELECT 1 FROM extrato_regra_termos rt "
        "                  WHERE rt.regra_id = r.id)"
    )

    # Os ciclos de fatura precisam existir ANTES da view: e deles que sai a
    # competencia_fatura de cada transacao de cartao. Reconstruir e barato
    # (algumas dezenas de linhas) e mantem a janela projetada em dia quando o
    # banco fecha uma fatura nova.
    ciclos.reconstruir(conn)

    conn.executescript(VIEW)
