"""Servidor MCP do analista: protocolo e trava de somente leitura."""
import unittest

import testes  # noqa: F401  (backend no sys.path)
import analista
import mcp_financeiro as srv


class Protocolo(unittest.TestCase):
    def test_initialize_e_lista(self):
        r = srv.tratar({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])
        nomes = [t["name"] for t in srv.tratar({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
        self.assertIn("comparar_periodos", nomes)
        self.assertIn("consulta_sql", nomes)

    def test_notificacao_sem_resposta(self):
        self.assertIsNone(srv.tratar({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_ferramenta_desconhecida(self):
        r = srv.tratar({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "xyz"}})
        self.assertIn("error", r)


class SomenteLeitura(unittest.TestCase):
    def test_sql_de_escrita_recusado(self):
        for sql in ("DELETE FROM extrato_regras", "SELECT 1; DROP TABLE x",
                    "UPDATE extrato_regras SET ativo=0", "PRAGMA table_info(x)",
                    "WITH a AS (SELECT 1) INSERT INTO x SELECT * FROM a"):
            with self.assertRaises(ValueError, msg=sql):
                analista.consulta_sql(sql)


class Meses(unittest.TestCase):
    def test_somar_e_intervalo(self):
        self.assertEqual(analista.somar_meses("2026-12", 1), "2027-01")
        self.assertEqual(analista.somar_meses("2026-01", -1), "2025-12")
        self.assertEqual(analista.meses_entre("2026-11", "2027-02"), ["2026-11", "2026-12", "2027-01", "2027-02"])


if __name__ == "__main__":
    unittest.main()
