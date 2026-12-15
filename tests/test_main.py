import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main


def vaga(**alteracoes):
    base = {
        "id": 1,
        "title": "Python Developer",
        "company_name": "Empresa Exemplo",
        "category": "Software Development",
        "tags": ["python", "django"],
        "job_type": "full_time",
        "publication_date": "2026-12-10T12:00:00",
        "candidate_required_location": "Worldwide",
        "salary": "",
        "description": "<p>Trabalhe com Python e APIs.</p>",
        "url": "https://remotive.com/remote-jobs/exemplo-1",
    }
    base.update(alteracoes)
    return base


class TestNormalizar(unittest.TestCase):
    def test_remove_acentos_e_caixa(self):
        self.assertEqual(main.normalizar("  Automação   em PYTHON "), "automacao em python")

    def test_valor_vazio(self):
        self.assertEqual(main.normalizar(None), "")
        self.assertEqual(main.normalizar(""), "")


class TestPontuarVaga(unittest.TestCase):
    def test_titulo_vale_mais_que_descricao(self):
        no_titulo = main.pontuar_vaga(vaga(), "python")
        so_descricao = main.pontuar_vaga(
            vaga(title="Assistente Administrativo", tags=[], category="Marketing"),
            "python",
        )
        self.assertGreater(no_titulo, so_descricao)

    def test_vaga_sem_relacao_fica_baixa(self):
        irrelevante = vaga(
            title="Remote Office Assistant",
            tags=[],
            category="Marketing",
            description="<p>Organize documentos e agendas.</p>",
        )
        self.assertEqual(main.pontuar_vaga(irrelevante, "python"), 0)

    def test_termo_com_acento(self):
        self.assertGreater(main.pontuar_vaga(vaga(title="Automação de Testes"), "automacao"), 0)


class TestFiltrarEOrdenar(unittest.TestCase):
    def test_descarta_irrelevantes_e_ordena(self):
        vagas = [
            vaga(id=1, title="Remote Office Assistant", tags=[], category="Marketing",
                 description="Documentos.", url="https://exemplo/1"),
            vaga(id=2, title="Backend Engineer", tags=["python"],
                 url="https://exemplo/2"),
            vaga(id=3, title="Python Developer", url="https://exemplo/3"),
        ]
        resultado = main.filtrar_e_ordenar(vagas, "python")
        self.assertEqual([v["Link"] for v in resultado],
                         ["https://exemplo/3", "https://exemplo/2"])

    def test_remove_duplicadas_pelo_link(self):
        resultado = main.filtrar_e_ordenar([vaga(), vaga()], "python")
        self.assertEqual(len(resultado), 1)

    def test_filtro_de_localizacao_mantem_worldwide(self):
        vagas = [
            vaga(id=1, candidate_required_location="USA", url="https://exemplo/1"),
            vaga(id=2, candidate_required_location="Brazil", url="https://exemplo/2"),
            vaga(id=3, candidate_required_location="Worldwide", url="https://exemplo/3"),
        ]
        resultado = main.filtrar_e_ordenar(vagas, "python", localizacao="Brazil")
        self.assertEqual({v["Link"] for v in resultado},
                         {"https://exemplo/2", "https://exemplo/3"})

    def test_limite(self):
        vagas = [vaga(id=i, url=f"https://exemplo/{i}") for i in range(5)]
        self.assertEqual(len(main.filtrar_e_ordenar(vagas, "python", limite=2)), 2)


class TestBuscarVagas(unittest.TestCase):
    def test_usa_params_e_timeout(self):
        resposta = Mock()
        resposta.json.return_value = {"jobs": [vaga()]}
        sessao = Mock()
        sessao.get.return_value = resposta

        resultado = main.buscar_remotive("python júnior", sessao=sessao)

        self.assertEqual(len(resultado), 1)
        _, kwargs = sessao.get.call_args
        self.assertEqual(kwargs["params"], {"search": "python júnior"})
        self.assertEqual(kwargs["timeout"], main.TIMEOUT_SEGUNDOS)
        resposta.raise_for_status.assert_called_once_with()

    def test_resposta_sem_jobs(self):
        resposta = Mock()
        resposta.json.return_value = {}
        sessao = Mock()
        sessao.get.return_value = resposta
        self.assertEqual(main.buscar_remotive("python", sessao=sessao), [])


class TestOutrasFontes(unittest.TestCase):
    def _sessao(self, dados):
        resposta = Mock()
        resposta.json.return_value = dados
        sessao = Mock()
        sessao.get.return_value = resposta
        return sessao

    def test_himalayas_normaliza_campos(self):
        sessao = self._sessao({"jobs": [{
            "title": "Python Developer",
            "companyName": "Empresa",
            "parentCategories": ["Software Development"],
            "categories": ["Python"],
            "employmentType": "Full Time",
            "pubDate": 1797094378,
            "locationRestrictions": ["Brazil"],
            "applicationLink": "https://himalayas.app/exemplo",
            "description": "Python",
        }]})
        vagas = main.buscar_himalayas("python", sessao=sessao)
        self.assertEqual(vagas[0]["company_name"], "Empresa")
        self.assertEqual(vagas[0]["candidate_required_location"], "Brazil")
        self.assertEqual(vagas[0]["fonte"], "Himalayas")
        self.assertRegex(vagas[0]["publication_date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_remoteok_ignora_aviso_legal(self):
        sessao = self._sessao([
            {"legal": "aviso"},
            {"position": "Python Developer", "company": "Empresa",
             "tags": ["python"], "location": "Worldwide",
             "date": "2026-12-10T00:00:00+00:00",
             "url": "https://remoteok.com/exemplo", "description": "Python"},
        ])
        vagas = main.buscar_remoteok("python", sessao=sessao)
        self.assertEqual(len(vagas), 1)
        self.assertEqual(vagas[0]["title"], "Python Developer")
        self.assertEqual(vagas[0]["fonte"], "Remote OK")

    def test_fonte_fora_do_ar_nao_derruba_as_outras(self):
        sessao = Mock()
        resposta = Mock()
        resposta.json.return_value = {"jobs": [vaga()]}
        sessao.get.side_effect = [main.requests.exceptions.ConnectionError("caiu"), resposta, Mock(json=Mock(return_value=[]), raise_for_status=Mock())]
        vagas, erros = main.buscar_vagas("python", sessao=sessao)
        self.assertEqual(len(vagas), 1)
        self.assertEqual(len(erros), 1)


class TestSalvarCsv(unittest.TestCase):
    def test_salva_e_mantem_historico_sem_duplicar(self):
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "vagas.csv"
            primeira = main.filtrar_e_ordenar([vaga()], "python")
            self.assertEqual(main.salvar_csv(primeira, caminho), 1)

            # Salvar de novo com histórico não duplica a mesma vaga.
            self.assertEqual(main.salvar_csv(primeira, caminho, historico=True), 0)

            segunda = main.filtrar_e_ordenar(
                [vaga(id=2, url="https://exemplo/2")], "python"
            )
            self.assertEqual(main.salvar_csv(segunda, caminho, historico=True), 1)

            with caminho.open(newline="", encoding="utf-8-sig") as arquivo:
                linhas = list(csv.DictReader(arquivo))
            self.assertEqual(len(linhas), 2)
            self.assertEqual(linhas[0]["Título"], "Python Developer")


class TestExtrairVaga(unittest.TestCase):
    def test_data_invalida_vira_na(self):
        linha = main.extrair_vaga(vaga(publication_date=None), 10)
        self.assertEqual(linha["Data"], "N/A")


if __name__ == "__main__":
    unittest.main()
