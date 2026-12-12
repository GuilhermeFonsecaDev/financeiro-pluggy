"""Servidor MCP do Financeiro Pluggy (stdio, sem dependências).

Expõe o banco local como ferramentas de LEITURA para um agente (Claude Code,
Claude Desktop ou qualquer cliente MCP). Nada aqui grava dado do usuário; a
única escrita possível é a reconstrução do cache derivado do extrato, que as
telas também fazem.

Uso: python mcp_financeiro.py   (o cliente MCP inicia e conversa por stdin/stdout)
Teste rápido: python mcp_financeiro.py --teste
"""
from __future__ import annotations

import io
import json
import sys
import traceback
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
sys.path.insert(0, str(RAIZ / "backend"))
sys.path.insert(0, str(RAIZ))

import analista as an  # noqa: E402

VERSOES = ["2025-06-18", "2025-03-26", "2024-11-05"]

_MES = {"type": "string", "description": "Mês no formato AAAA-MM. Vazio = mês atual."}
_MEIO = {"type": "string", "enum": ["todos", "cartao", "conta"], "default": "todos",
         "description": "cartao = só cartões de crédito; conta = só conta corrente/poupança."}
_MODO = {"type": "string", "enum": ["fatura", "compra"], "default": "fatura",
         "description": "fatura (padrão): compra no cartão conta no mês da fatura. compra: no mês da data da compra."}


def _obj(props: dict, obrig: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": obrig or [], "additionalProperties": False}


FERRAMENTAS = [
    ("resumo_mes", "Resumo de um mês: gastos, entradas, resultado, gasto por meio (cartão/conta), "
     "comparação com o mês anterior e com a média de 6 meses, maiores categorias e maiores gastos.",
     _obj({"mes": _MES, "modo": _MODO}),
     lambda a: an.resumo_mes(a.get("mes", ""), a.get("modo", "fatura"))),
    ("comparar_periodos", "Compara dois períodos (A e B) agrupando por categoria, subcategoria, conta, "
     "descrição (estabelecimento) ou meio. Ordena pelo que mais subiu. Use para perguntas como "
     "'onde gastei mais no cartão que no mês passado'.",
     _obj({"a": {**_MES, "description": "Início do período A (AAAA-MM), normalmente o mais antigo."},
           "ate_a": {"type": "string", "description": "Fim do período A (opcional, AAAA-MM)."},
           "b": {**_MES, "description": "Início do período B (AAAA-MM), normalmente o mais recente."},
           "ate_b": {"type": "string", "description": "Fim do período B (opcional, AAAA-MM)."},
           "meio": _MEIO,
           "agrupar": {"type": "string", "enum": ["categoria", "subcategoria", "conta", "descricao", "meio"],
                       "default": "categoria"},
           "categoria": {"type": "string", "description": "Filtra por categoria/subcategoria (opcional)."},
           "modo": _MODO}, ["a", "b"]),
     lambda a: an.comparar_periodos(a["a"], a["b"], a.get("ate_a", ""), a.get("ate_b", ""), a.get("meio", "todos"),
                                    a.get("agrupar", "categoria"), a.get("modo", "fatura"), a.get("categoria", ""))),
    ("serie_mensal", "Série mês a mês (gastos, entradas, resultado) para curvas e tendências. "
     "Filtros opcionais: meio, categoria, conta, texto na descrição.",
     _obj({"de": {"type": "string", "description": "AAAA-MM. Padrão: 11 meses antes de 'ate'."},
           "ate": _MES, "meio": _MEIO,
           "categoria": {"type": "string"}, "conta": {"type": "string"},
           "texto": {"type": "string", "description": "Trecho da descrição (ex.: IFOOD)."}, "modo": _MODO}),
     lambda a: an.serie_mensal(a.get("de", ""), a.get("ate", ""), a.get("meio", "todos"), a.get("categoria", ""),
                               a.get("texto", ""), a.get("conta", ""), a.get("modo", "fatura"))),
    ("buscar_transacoes", "Lista transações com filtros (texto, período, categoria, meio, conta, tipo, faixa de valor). "
     "Devolve também a soma.",
     _obj({"texto": {"type": "string"}, "de": {"type": "string"}, "ate": {"type": "string"},
           "categoria": {"type": "string"}, "meio": _MEIO, "conta": {"type": "string"},
           "tipo": {"type": "string", "enum": ["", "gasto", "entrada"], "default": ""},
           "valor_min": {"type": "number"}, "valor_max": {"type": "number"},
           "incluir_fora": {"type": "boolean", "default": False,
                            "description": "Inclui transações fora dos cálculos (transferências próprias, pagamento de fatura…)."},
           "ordem": {"type": "string", "enum": ["data", "valor"], "default": "data"},
           "limite": {"type": "integer", "default": 50}, "modo": _MODO}),
     lambda a: an.buscar_transacoes(a.get("texto", ""), a.get("de", ""), a.get("ate", ""), a.get("categoria", ""),
                                    a.get("meio", "todos"), a.get("conta", ""), a.get("tipo", ""),
                                    a.get("valor_min"), a.get("valor_max"), bool(a.get("incluir_fora")),
                                    a.get("ordem", "data"), a.get("limite", 50), a.get("modo", "fatura"))),
    ("faturas", "Faturas de cada cartão mês a mês no ano, incluindo as abertas e previstas (parcelas e recorrências).",
     _obj({"ano": {"type": "integer", "description": "Ano (padrão: atual)."}}),
     lambda a: an.faturas(a.get("ano"))),
    ("contas_fixas", "Contas fixas do mês: valor, se foi paga, quando e por qual forma.",
     _obj({"mes": _MES}), lambda a: an.contas_fixas(a.get("mes", ""))),
    ("entradas", "Renda do mês reconhecida pelas regras de entrada, por fonte, e créditos não reconhecidos.",
     _obj({"mes": _MES}), lambda a: an.entradas(a.get("mes", ""))),
    ("categorias", "Árvore de categorias (categoria principal e subcategorias).",
     _obj({}), lambda a: an.categorias()),
    ("esquema_banco", "Descreve as tabelas do banco para montar uma consulta_sql.",
     _obj({}), lambda a: {"esquema": an.ESQUEMA}),
    ("consulta_sql", "Consulta SQL livre SOMENTE LEITURA (SELECT/WITH) no banco SQLite. Use para perguntas que as "
     "outras ferramentas não cobrem; leia esquema_banco antes. Função norm(texto) tira acento e caixa.",
     _obj({"sql": {"type": "string"}, "limite": {"type": "integer", "default": 200}}, ["sql"]),
     lambda a: an.consulta_sql(a["sql"], a.get("limite", 200))),
]
POR_NOME = {f[0]: f for f in FERRAMENTAS}


def _resposta(id_, resultado=None, erro=None):
    msg = {"jsonrpc": "2.0", "id": id_}
    if erro is not None:
        msg["error"] = erro
    else:
        msg["result"] = resultado
    return msg


def tratar(msg: dict) -> dict | None:
    metodo, id_ = msg.get("method"), msg.get("id")
    params = msg.get("params") or {}
    if metodo == "initialize":
        pedida = params.get("protocolVersion")
        return _resposta(id_, {
            "protocolVersion": pedida if pedida in VERSOES else VERSOES[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "financeiro-pluggy", "version": "1.0.0"},
            "instructions": "Dados financeiros pessoais do usuário, somente leitura. Valores em R$; "
                            "negativo = saída. Meses no formato AAAA-MM.",
        })
    if metodo == "ping":
        return _resposta(id_, {})
    if metodo == "tools/list":
        return _resposta(id_, {"tools": [{"name": n, "description": d, "inputSchema": s}
                                         for n, d, s, _ in FERRAMENTAS]})
    if metodo == "tools/call":
        nome, args = params.get("name"), params.get("arguments") or {}
        if nome not in POR_NOME:
            return _resposta(id_, erro={"code": -32602, "message": f"Ferramenta desconhecida: {nome}"})
        try:
            dados = POR_NOME[nome][3](args)
            texto = json.dumps(dados, ensure_ascii=False, default=str)
            return _resposta(id_, {"content": [{"type": "text", "text": texto}], "isError": False})
        except Exception as e:  # erro vira resposta da ferramenta, para o agente corrigir a chamada
            print(traceback.format_exc(), file=sys.stderr)
            return _resposta(id_, {"content": [{"type": "text", "text": f"Erro: {e}"}], "isError": True})
    if id_ is None:  # notificações (initialized, cancelled…) não têm resposta
        return None
    return _resposta(id_, erro={"code": -32601, "message": f"Método não suportado: {metodo}"})


def servir() -> None:
    entrada = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")
    saida = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n")
    for linha in entrada:
        linha = linha.strip()
        if not linha:
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            saida.write(json.dumps(_resposta(None, erro={"code": -32700, "message": "JSON inválido"})) + "\n")
            saida.flush()
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            resposta = tratar(m)
            if resposta is not None:
                saida.write(json.dumps(resposta, ensure_ascii=False) + "\n")
                saida.flush()


def _teste() -> None:
    """Chama cada ferramenta uma vez e mostra só o tamanho/forma do retorno (sem dados)."""
    from datetime import date
    mes = date.today().strftime("%Y-%m")
    casos = {"resumo_mes": {"mes": mes}, "comparar_periodos": {"a": an.somar_meses(mes, -1), "b": mes, "meio": "cartao"},
             "serie_mensal": {}, "buscar_transacoes": {"limite": 3}, "faturas": {}, "contas_fixas": {"mes": mes},
             "entradas": {"mes": mes}, "categorias": {}, "esquema_banco": {},
             "consulta_sql": {"sql": "SELECT COUNT(*) AS n FROM extrato_efetivo_cache"}}
    for nome, args in casos.items():
        r = tratar({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": nome, "arguments": args}})
        res = r["result"]
        print(f"{nome:20s} {'ERRO' if res['isError'] else 'ok'}  {len(res['content'][0]['text'])} caracteres")
    bloqueado = tratar({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "consulta_sql", "arguments": {"sql": "DELETE FROM extrato_regras"}}})
    print("escrita bloqueada:", bloqueado["result"]["isError"])


if __name__ == "__main__":
    if "--teste" in sys.argv:
        _teste()
    else:
        servir()
