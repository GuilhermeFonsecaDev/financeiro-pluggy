# Analista financeiro (MCP)

O projeto expõe o banco local como um servidor MCP de **somente leitura**
(`mcp_financeiro.py`). Qualquer cliente MCP (Claude Code, Claude Desktop) pode
usar as ferramentas para responder perguntas livres sobre as finanças.

## Ferramentas

| Ferramenta | Para quê |
|---|---|
| `resumo_mes` | gastos, entradas, resultado, comparação com o mês anterior e a média de 6 meses |
| `comparar_periodos` | dois períodos lado a lado por categoria, subcategoria, conta, estabelecimento ou meio |
| `serie_mensal` | curva mês a mês (total, categoria, cartão, conta ou texto) |
| `buscar_transacoes` | lista com filtros e soma |
| `faturas` | valor das faturas por cartão no ano, incluindo abertas e previstas |
| `contas_fixas` | contas do mês, pagas e pendentes |
| `entradas` | renda reconhecida por fonte |
| `categorias` | árvore de categorias |
| `esquema_banco` / `consulta_sql` | SELECT livre, só leitura, para o que as outras não cobrem |

Os totais de `resumo_mes` são os mesmos da tela Transações (modo fatura).

## Claude Code

Já configurado: `.mcp.json` na raiz registra o servidor `financeiro`, e o
subagente fica em `.claude/agents/analista-financeiro.md` (local, fora do git).
Abra o Claude Code na pasta do projeto, aprove o servidor `financeiro` e
pergunte, por exemplo: "use o analista-financeiro: onde meu gasto do cartão foi
maior que no mês passado?".

## Claude Desktop

Em Configurações → Desenvolvedor → Editar configuração, acrescente em
`claude_desktop_config.json` (troque pelo caminho da sua pasta):

```json
{
  "mcpServers": {
    "financeiro": {
      "command": "python",
      "args": ["C:\\caminho\\para\\FinanceiroPluggy\\mcp_financeiro.py"]
    }
  }
}
```

Reinicie o Claude Desktop. Para ter o mesmo comportamento do subagente, crie
um Projeto e cole o conteúdo de `.claude/agents/analista-financeiro.md` (a
parte abaixo do cabeçalho) nas instruções do Projeto.

## Teste rápido

```
python mcp_financeiro.py --teste
```

Chama cada ferramenta uma vez e confirma que SQL de escrita é recusado.

## Privacidade

O servidor só lê. Mas o que as ferramentas devolvem (valores, descrições) vai
para o modelo junto com a conversa.
