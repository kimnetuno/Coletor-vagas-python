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
            vaga(
                id=1,
                title="Remote Office Assistant",
                tags=[],
                category="Marketing",
                description="Documentos.",
                url="https://exemplo/1",
            ),
            vaga(id=2, title="Backend Engineer", tags=["python"], url="https://exemplo/2"),
            vaga(id=3, title="Python Developer", url="https://exemplo/3"),
        ]
        resultado = main.filtrar_e_ordenar(vagas, "python")
        self.assertEqual([v["Link"] for v in resultado], ["https://exemplo/3", "https://exemplo/2"])

    def test_remove_duplicadas_pelo_link(self):
        resultado = main.filtrar_e_ordenar([vaga(), vaga()], "python")
        self.assertEqual(len(resultado), 1)

    def test_filtro_de_localizacao_mantem_worldwide(self):
        vagas = [
            vaga(id=1, candidate_required_location="USA", url="https://exemplo/1"),
            vaga(
                id=2,
                title="Python Developer Pleno",
                candidate_required_location="Brazil",
                url="https://exemplo/2",
            ),
            vaga(id=3, candidate_required_location="Worldwide", url="https://exemplo/3"),
        ]
        resultado = main.filtrar_e_ordenar(vagas, "python", localizacao="Brazil")
        self.assertEqual({v["Link"] for v in resultado}, {"https://exemplo/2", "https://exemplo/3"})

    def test_limite(self):
        vagas = [
            vaga(id=i, title=f"Python Developer {i}", url=f"https://exemplo/{i}") for i in range(5)
        ]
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
        sessao = self._sessao(
            {
                "jobs": [
                    {
                        "title": "Python Developer",
                        "companyName": "Empresa",
                        "parentCategories": ["Software Development"],
                        "categories": ["Python"],
                        "employmentType": "Full Time",
                        "pubDate": 1797094378,
                        "locationRestrictions": ["Brazil"],
                        "applicationLink": "https://himalayas.app/exemplo",
                        "description": "Python",
                    }
                ]
            }
        )
        vagas = main.buscar_himalayas("python", sessao=sessao)
        self.assertEqual(vagas[0]["company_name"], "Empresa")
        self.assertEqual(vagas[0]["candidate_required_location"], "Brazil")
        self.assertEqual(vagas[0]["fonte"], "Himalayas")
        self.assertRegex(vagas[0]["publication_date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_remoteok_ignora_aviso_legal(self):
        sessao = self._sessao(
            [
                {"legal": "aviso"},
                {
                    "position": "Python Developer",
                    "company": "Empresa",
                    "tags": ["python"],
                    "location": "Worldwide",
                    "date": "2026-12-10T00:00:00+00:00",
                    "url": "https://remoteok.com/exemplo",
                    "description": "Python",
                },
            ]
        )
        vagas = main.buscar_remoteok("python", sessao=sessao)
        self.assertEqual(len(vagas), 1)
        self.assertEqual(vagas[0]["title"], "Python Developer")
        self.assertEqual(vagas[0]["fonte"], "Remote OK")

    def test_fonte_fora_do_ar_nao_derruba_as_outras(self):
        sessao = Mock()
        resposta = Mock()
        resposta.json.return_value = {"jobs": [vaga()]}
        sessao.get.side_effect = [
            main.requests.exceptions.ConnectionError("caiu"),
            resposta,
            Mock(json=Mock(return_value=[]), raise_for_status=Mock()),
            Mock(json=Mock(return_value={}), raise_for_status=Mock()),
            Mock(json=Mock(return_value={"jobs": []}), raise_for_status=Mock()),
            Mock(text="", raise_for_status=Mock()),
        ]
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

            segunda = main.filtrar_e_ordenar([vaga(id=2, url="https://exemplo/2")], "python")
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


class TestAderencia(unittest.TestCase):
    def setUp(self):
        self.perfil = main.carregar_perfil()

    def test_junior_react_brasil_pontua_alto(self):
        vaga_junior = vaga(
            title="Desenvolvedora Frontend Júnior React",
            tags=["react", "javascript"],
            candidate_required_location="Brazil",
            description="React, HTML e CSS. Git no dia a dia.",
        )
        resultado = main.avaliar_aderencia(vaga_junior, self.perfil, "frontend-junior")
        self.assertEqual(resultado["nivel"], "Júnior")
        self.assertGreaterEqual(resultado["pontos"], 40)
        self.assertTrue(any("react" in m for m in resultado["motivos"]))

    def test_senior_typescript_e_penalizado(self):
        vaga_senior = vaga(
            title="Senior React Native Engineer (TypeScript)",
            tags=["react", "typescript"],
            candidate_required_location="Brazil",
            description="Arquitetura avançada, Next.js, 5 anos de experiência.",
        )
        resultado = main.avaliar_aderencia(vaga_senior, self.perfil, "frontend-junior")
        self.assertEqual(resultado["nivel"], "Sênior")
        self.assertLess(resultado["pontos"], 15)
        self.assertTrue(resultado["alertas"])

    def test_localizacao_restrita_gera_alerta(self):
        resultado = main.avaliar_aderencia(
            vaga(candidate_required_location="India"), self.perfil, "python-automacao"
        )
        self.assertTrue(any("localização" in a for a in resultado["alertas"]))

    def test_filtro_por_aderencia_minima(self):
        vagas = [
            vaga(
                id=1,
                title="Senior Python Developer",
                url="https://exemplo/1",
                candidate_required_location="India",
            ),
            vaga(
                id=2,
                title="Desenvolvedor Python Júnior",
                url="https://exemplo/2",
                candidate_required_location="Brazil",
            ),
        ]
        resultado = main.filtrar_e_ordenar(
            vagas,
            "python",
            perfil=self.perfil,
            trilha="python-automacao",
            aderencia_minima=15,
        )
        self.assertEqual([v["Link"] for v in resultado], ["https://exemplo/2"])
        self.assertEqual(resultado[0]["Trilha"], "Python e Automação")


class TestGupy(unittest.TestCase):
    def test_normaliza_vaga_brasileira(self):
        resposta = Mock()
        resposta.json.return_value = {
            "data": [
                {
                    "name": "Desenvolvedor(a) Front-end Júnior",
                    "careerPageName": "Empresa Exemplo",
                    "city": "Porto Alegre",
                    "state": "Rio Grande do Sul",
                    "workplaceType": "hybrid",
                    "type": "vacancy_type_effective",
                    "publishedDate": "2026-12-14T00:00:00.000Z",
                    "description": "React &amp; JavaScript",
                    "jobUrl": "https://exemplo.gupy.io/job/1",
                }
            ]
        }
        sessao = Mock()
        sessao.get.return_value = resposta
        vagas = main.buscar_gupy("frontend", sessao=sessao)
        self.assertEqual(vagas[0]["fonte"], "Gupy")
        self.assertIn("Porto Alegre", vagas[0]["candidate_required_location"])
        self.assertEqual(vagas[0]["job_type"], "Efetivo")
        self.assertEqual(vagas[0]["description"], "React & JavaScript")


class TestDashboardEStatus(unittest.TestCase):
    def test_dashboard_escapa_texto_das_fontes(self):
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / "vagas.html"
            vagas = main.filtrar_e_ordenar(
                [vaga(title="<script>alert(1)</script> Python Júnior")],
                "python",
                perfil=main.carregar_perfil(),
                trilha="python-automacao",
            )
            main.gerar_dashboard(vagas, destino)
            pagina = destino.read_text(encoding="utf-8")
            self.assertNotIn("<script>alert(1)</script> Python", pagina)
            self.assertIn("Aderência", pagina)

    def test_status_preservado_no_historico_e_atualizavel(self):
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "vagas.csv"
            vagas = main.filtrar_e_ordenar([vaga()], "python")
            main.salvar_csv(vagas, caminho)
            link = vagas[0]["Link"]
            self.assertEqual(main.atualizar_status(caminho, {link: "aplicado"}), 1)
            # Coletar de novo com histórico não apaga o status.
            resultado = main.salvar_csv_detalhado(vagas, caminho, historico=True)
            self.assertEqual(len(resultado["novas"]), 0)
            with caminho.open(newline="", encoding="utf-8-sig") as arquivo:
                linhas = list(csv.DictReader(arquivo))
            self.assertEqual(linhas[0]["Status"], "aplicado")


class TestAjustesDeQualidade(unittest.TestCase):
    def test_anos_da_empresa_nao_contam_como_experiencia(self):
        resultado = main.avaliar_aderencia(
            vaga(description="Empresa com 30 anos de história. Python e APIs."),
            main.carregar_perfil(),
            "python-automacao",
        )
        self.assertFalse(any("anos de experiência" in a for a in resultado["alertas"]))

    def test_faixa_junior_a_senior_nao_ganha_bonus(self):
        self.assertEqual(
            main.detectar_nivel(vaga(title="QA Engineer – Junior to Senior")),
            "Júnior a Sênior",
        )

    def test_mesma_vaga_em_duas_fontes_nao_duplica(self):
        vagas = [
            vaga(
                title="Analista de QA Júnior",
                company_name="Evoluservices",
                url="https://gupy.exemplo/1",
            ),
            vaga(
                title="Analista de QA Júnior",
                company_name="Evoluservices Meios de Pagamentos",
                url="https://himalayas.exemplo/1",
            ),
        ]
        self.assertEqual(len(main.filtrar_e_ordenar(vagas, "qa")), 1)


class TestPerfilGenerico(unittest.TestCase):
    def test_expande_cargo_livre_com_sinonimos(self):
        termos = main.expandir_cargo("limpeza")
        self.assertEqual(termos[0], "limpeza")
        self.assertIn("auxiliar de limpeza", termos)
        self.assertIn("servicos gerais", termos)

    def test_fontes_locais_para_cargo_presencial(self):
        self.assertEqual(
            main.fontes_para_cargo("auxiliar de limpeza", "Porto Alegre"),
            ["gupy", "adzuna", "linkedin"],
        )
        self.assertIn("remotive", main.fontes_para_cargo("desenvolvedor python"))
        self.assertIn("jobicy", main.fontes_para_cargo("desenvolvedor python"))

    def test_aderencia_generica_prioriza_cargo_e_cidade(self):
        perfil = main.criar_perfil_generico(
            "auxiliar de limpeza", cidade="Porto Alegre", experiencia_anos=0, contrato="CLT"
        )
        boa = vaga(
            title="Auxiliar de Limpeza",
            candidate_required_location="Porto Alegre, RS (presencial)",
            job_type="Efetivo",
            description="Não exige experiência.",
            url="https://exemplo/limpeza-poa",
        )
        ruim = vaga(
            title="Desenvolvedor Full Stack",
            candidate_required_location="Worldwide",
            description="React e Python.",
            url="https://exemplo/dev",
        )
        resultado = main.filtrar_e_ordenar(
            [ruim, boa], "|".join(perfil["termos_busca"]), perfil=perfil, aderencia_minima=15
        )
        self.assertEqual([v["Link"] for v in resultado], ["https://exemplo/limpeza-poa"])
        self.assertIn("cargo exato", resultado[0]["Motivos"])
        self.assertIn("Porto Alegre", resultado[0]["Motivos"])

    def test_medico_evita_auxiliar_e_visitador(self):
        perfil = main.criar_perfil_generico("medico", cidade="Porto Alegre", experiencia_anos=3)
        auxiliar = vaga(
            title="Auxiliar de Contas Médicas",
            candidate_required_location="Porto Alegre, RS",
            description="Rotina administrativa.",
            url="https://exemplo/auxiliar",
        )
        medico = vaga(
            title="Médico Clínico Geral",
            candidate_required_location="Porto Alegre, RS",
            description="Atendimento clínico.",
            url="https://exemplo/medico",
        )
        resultado = main.filtrar_e_ordenar(
            [auxiliar, medico], "|".join(perfil["termos_busca"]), perfil=perfil, aderencia_minima=15
        )
        self.assertEqual(resultado[0]["Link"], "https://exemplo/medico")


class TestEnvioAutorizado(unittest.TestCase):
    def _linha(self, **alteracoes):
        base = {
            "Título": "Auxiliar de Limpeza",
            "Empresa": "Empresa",
            "Localização": "Porto Alegre, RS",
            "Aderência": 80,
            "Link": "https://empresa.gupy.io/job/1",
            "Fonte": "Gupy",
            "Status": "interesse",
        }
        base.update(alteracoes)
        return base

    def test_sem_autorizacao_nao_prepara_envio(self):
        with tempfile.TemporaryDirectory() as pasta:
            curriculo = Path(pasta) / "curriculo.pdf"
            curriculo.write_bytes(b"%PDF")
            self.assertEqual(
                main.preparar_envios([self._linha()], curriculo=curriculo, autorizado=False),
                [],
            )

    def test_fila_respeita_aderencia_limite_e_canal(self):
        with tempfile.TemporaryDirectory() as pasta:
            curriculo = Path(pasta) / "curriculo.pdf"
            curriculo.write_bytes(b"%PDF")
            vagas = [
                self._linha(),
                self._linha(Título="Fraca", Aderência=40, Link="https://exemplo/2"),
                self._linha(Título="Outra", Link="https://exemplo/3", Fonte="Site"),
                self._linha(Título="Já aplicada", Status="aplicado", Link="https://exemplo/4"),
            ]
            fila = main.preparar_envios(
                vagas, curriculo=curriculo, autorizado=True, aderencia_minima=60, max_envios=5
            )
            self.assertEqual([item["titulo"] for item in fila], ["Auxiliar de Limpeza", "Outra"])
            self.assertEqual(fila[0]["canal"], "formulario_gupy")
            self.assertEqual(fila[0]["status"], "autorizado_envio")
            destino = main.salvar_fila_envios(fila, Path(pasta) / "fila.json")
            self.assertIn("autorizado_envio", destino.read_text(encoding="utf-8"))


class TestNovasFontes(unittest.TestCase):
    def _sessao(self, dados):
        resposta = Mock()
        resposta.json.return_value = dados
        sessao = Mock()
        sessao.get.return_value = resposta
        return sessao

    def test_jobicy_normaliza_latam_e_preserva_atribuicao(self):
        sessao = self._sessao(
            {
                "jobs": [
                    {
                        "jobTitle": "Junior Frontend Developer",
                        "companyName": "Empresa Remota",
                        "jobIndustry": ["Engineering"],
                        "jobType": ["Full-Time"],
                        "jobLevel": "Junior",
                        "jobGeo": "LATAM",
                        "pubDate": "2026-12-17T10:00:00+00:00",
                        "salaryMin": 30000,
                        "salaryMax": 45000,
                        "salaryCurrency": "USD",
                        "salaryPeriod": "yearly",
                        "jobDescription": "<p>React e JavaScript.</p>",
                        "url": "https://jobicy.com/jobs/exemplo",
                    }
                ]
            }
        )
        vagas = main.buscar_jobicy("react", sessao=sessao)
        self.assertEqual(vagas[0]["fonte"], "Jobicy")
        self.assertEqual(vagas[0]["candidate_required_location"], "Remote - LATAM")
        self.assertIn("Junior", vagas[0]["job_type"])
        self.assertEqual(vagas[0]["url"], "https://jobicy.com/jobs/exemplo")
        _, kwargs = sessao.get.call_args
        self.assertEqual(kwargs["params"]["geo"], "latam,anywhere")
        self.assertEqual(kwargs["params"]["tag"], "react")


    def test_internal_nao_vira_estagio_e_senior_e_detectado(self):
        vaga = {
            "title": "Senior Software Engineer, Internal Tools",
            "job_type": "Full-Time Senior",
        }
        self.assertEqual(main.detectar_nivel(vaga), "Sênior")

    def test_adzuna_normaliza_brasil_com_credenciais_do_ambiente(self):
        sessao = self._sessao(
            {
                "results": [
                    {
                        "title": "Auxiliar de Limpeza",
                        "company": {"display_name": "Empresa Local"},
                        "category": {"label": "Trabalhos gerais"},
                        "contract_type": "permanent",
                        "contract_time": "full_time",
                        "created": "2026-12-17T10:00:00Z",
                        "location": {"display_name": "Porto Alegre, Rio Grande do Sul"},
                        "salary_min": 24000,
                        "salary_max": 30000,
                        "salary_is_predicted": 1,
                        "description": "Limpeza e organização.",
                        "redirect_url": "https://www.adzuna.com.br/exemplo",
                    }
                ]
            }
        )
        ambiente = {"ADZUNA_APP_ID": "id-teste", "ADZUNA_APP_KEY": "chave-teste"}
        with unittest.mock.patch.dict("os.environ", ambiente):
            vagas = main.buscar_adzuna("auxiliar de limpeza", sessao=sessao)
        self.assertEqual(vagas[0]["fonte"], "Adzuna")
        self.assertIn("Porto Alegre", vagas[0]["candidate_required_location"])
        self.assertIn("estimado", vagas[0]["salary"])
        _, kwargs = sessao.get.call_args
        self.assertEqual(kwargs["params"]["what"], "auxiliar de limpeza")

    def test_adzuna_sem_credenciais_e_pulada_na_coleta_completa(self):
        sessao = Mock()
        with unittest.mock.patch.dict("os.environ", {}, clear=True):
            vagas, erros = main.buscar_vagas(
                "python", fonte=["adzuna"], sessao=sessao
            )
            self.assertEqual(vagas, [])
            self.assertIn("ADZUNA_APP_ID", erros[0])
            sessao.get.assert_not_called()

    def test_erro_adzuna_nao_vaza_credenciais(self):
        sessao = Mock()
        sessao.get.side_effect = main.requests.exceptions.ConnectionError(
            "falha https://api.adzuna.com/?app_id=id-secreto&app_key=chave-secreta"
        )
        ambiente = {"ADZUNA_APP_ID": "id-secreto", "ADZUNA_APP_KEY": "chave-secreta"}
        with unittest.mock.patch.dict("os.environ", ambiente):
            _, erros = main.buscar_vagas("python", fonte="adzuna", sessao=sessao)
        self.assertNotIn("id-secreto", erros[0])
        self.assertNotIn("chave-secreta", erros[0])
        self.assertIn("[oculto]", erros[0])

    def test_fontes_desligaveis_por_flag_e_ambiente(self):
        sessao = Mock()
        vagas, erros = main.buscar_vagas(
            "react", fonte="jobicy", sessao=sessao, sem_fontes=["jobicy"]
        )
        self.assertEqual((vagas, erros), ([], []))
        sessao.get.assert_not_called()
        with unittest.mock.patch.dict(
            "os.environ", {"COLETOR_SEM_FONTES": "jobicy,adzuna"}
        ):
            self.assertEqual(
                main.fontes_desligadas(), {"jobicy", "adzuna"}
            )

    def test_ats_normaliza_greenhouse_lever_e_ashby(self):
        respostas = [
            {
                "jobs": [
                    {
                        "title": "Frontend Developer",
                        "departments": [{"name": "Engineering"}],
                        "location": {"name": "Remote - Brazil"},
                        "first_published": "2026-12-16T10:00:00Z",
                        "absolute_url": "https://boards.greenhouse.io/exemplo/1",
                    }
                ]
            },
            [
                {
                    "text": "Junior Python Developer",
                    "categories": {
                        "team": "Engineering",
                        "location": "Remote - Brazil",
                        "commitment": "Full-time",
                    },
                    "workplaceType": "remote",
                    "createdAt": 1797094378000,
                    "descriptionPlain": "Python e testes.",
                    "hostedUrl": "https://jobs.lever.co/exemplo/1",
                }
            ],
            {
                "jobs": [
                    {
                        "title": "QA Analyst",
                        "department": "Quality",
                        "location": "Brazil",
                        "workplaceType": "Remote",
                        "employmentType": "FullTime",
                        "publishedAt": "2026-12-17T10:00:00Z",
                        "descriptionHtml": "<p>Testes automatizados.</p>",
                        "jobUrl": "https://jobs.ashbyhq.com/exemplo/1",
                        "isListed": True,
                    },
                    {
                        "title": "Vaga oculta",
                        "isListed": False,
                        "jobUrl": "https://jobs.ashbyhq.com/exemplo/2",
                    },
                ]
            },
        ]
        sessao = Mock()
        sessao.get.side_effect = [
            Mock(json=Mock(return_value=dados), raise_for_status=Mock())
            for dados in respostas
        ]
        vagas = main.buscar_ats(
            sessao=sessao,
            quadros=["greenhouse:empresa-a", "lever:empresa-b", "ashby:empresa-c"],
        )
        self.assertEqual(
            [vaga["fonte"] for vaga in vagas], ["Greenhouse", "Lever", "Ashby"]
        )
        self.assertEqual(len(vagas), 3)
        self.assertIn("Brazil", vagas[1]["candidate_required_location"])

    def test_ats_para_no_primeiro_bloqueio(self):
        chamadas = []

        def responder(url, **kwargs):
            chamadas.append(url)
            resposta = Mock()
            resposta.raise_for_status.side_effect = (
                main.requests.exceptions.HTTPError("429 Too Many Requests")
            )
            return resposta

        sessao = Mock()
        sessao.get.side_effect = responder
        vagas, erros = main.buscar_vagas(
            "python",
            fonte="ats",
            sessao=sessao,
            quadros_ats=["lever:empresa-a", "ashby:empresa-b"],
        )
        self.assertEqual(vagas, [])
        self.assertEqual(len(chamadas), 1)
        self.assertTrue(any("429" in erro for erro in erros))

    def test_ats_sem_quadros_e_erro_claro_quando_pedido(self):
        with unittest.mock.patch.dict("os.environ", {}, clear=True):
            vagas, erros = main.buscar_vagas("python", fonte="ats", sessao=Mock())
        self.assertEqual(vagas, [])
        self.assertIn("--quadro-ats", erros[0])


CARTAO_LINKEDIN = """
<li>
  <div class="base-card base-search-card job-search-card"
       data-entity-urn="urn:li:jobPosting:123">
    <a class="base-card__full-link"
       href="https://www.linkedin.com/jobs/view/dev-frontend-junior-at-empresa-123?position=1&amp;refId=abc">
      <span class="sr-only">Desenvolvedor Frontend Júnior</span>
    </a>
    <h3 class="base-search-card__title">Desenvolvedor Frontend Júnior</h3>
    <h4 class="base-search-card__subtitle">
      <a href="https://www.linkedin.com/company/empresa">Empresa Exemplo</a>
    </h4>
    <span class="job-search-card__location">Porto Alegre, Rio Grande do Sul, Brasil</span>
    <time class="job-search-card__listdate" datetime="2026-12-16">Há 1 dia</time>
  </div>
</li>
"""


class TestLinkedIn(unittest.TestCase):
    def _sessao(self, texto=CARTAO_LINKEDIN):
        resposta = Mock()
        resposta.text = texto
        sessao = Mock()
        sessao.get.return_value = resposta
        return sessao

    def test_analisa_cartao_publico_e_limpa_link(self):
        vagas = main.analisar_cartoes_linkedin(CARTAO_LINKEDIN)
        self.assertEqual(len(vagas), 1)
        vaga_linkedin = vagas[0]
        self.assertEqual(vaga_linkedin["title"], "Desenvolvedor Frontend Júnior")
        self.assertEqual(vaga_linkedin["company_name"], "Empresa Exemplo")
        self.assertIn("Porto Alegre", vaga_linkedin["candidate_required_location"])
        self.assertEqual(vaga_linkedin["publication_date"], "2026-12-16")
        self.assertEqual(vaga_linkedin["fonte"], "LinkedIn")
        self.assertEqual(
            vaga_linkedin["url"],
            "https://www.linkedin.com/jobs/view/dev-frontend-junior-at-empresa-123",
        )

    def test_busca_publica_sem_login_restrita_ao_brasil(self):
        sessao = self._sessao()
        vagas = main.buscar_linkedin("frontend junior", sessao=sessao)
        self.assertEqual(len(vagas), 1)
        args, kwargs = sessao.get.call_args
        self.assertIn("jobs-guest", args[0])
        self.assertEqual(kwargs["params"]["keywords"], "frontend junior")
        self.assertEqual(kwargs["params"]["geoId"], main.LINKEDIN_GEO_BRASIL)
        self.assertNotIn("Authorization", kwargs["headers"])
        self.assertNotIn("Cookie", kwargs["headers"])

    def test_pagina_sem_cartoes_devolve_lista_vazia(self):
        self.assertEqual(main.analisar_cartoes_linkedin("<html>login</html>"), [])

    def test_bloqueio_429_vira_erro_sem_derrubar_coleta(self):
        sessao = Mock()
        resposta = Mock()
        resposta.raise_for_status.side_effect = main.requests.exceptions.HTTPError(
            "429 Client Error: Too Many Requests"
        )
        sessao.get.return_value = resposta
        vagas, erros = main.buscar_vagas("frontend", fonte="linkedin", sessao=sessao)
        self.assertEqual(vagas, [])
        self.assertEqual(len(erros), 1)
        self.assertIn("429", erros[0])

    def test_fonte_desligavel_por_flag_e_ambiente(self):
        sessao = self._sessao()
        vagas, erros = main.buscar_vagas(
            "frontend", fonte="linkedin", sessao=sessao, sem_linkedin=True
        )
        self.assertEqual((vagas, erros), ([], []))
        sessao.get.assert_not_called()
        with unittest.mock.patch.dict("os.environ", {"COLETOR_SEM_LINKEDIN": "1"}):
            self.assertTrue(main.linkedin_desligado())

    def test_coleta_limita_termos_e_para_no_bloqueio(self):
        chamadas = []

        def responder(url, **kwargs):
            chamadas.append(kwargs["params"]["keywords"])
            resposta = Mock()
            if len(chamadas) == 2:
                resposta.raise_for_status.side_effect = (
                    main.requests.exceptions.HTTPError("429 Too Many Requests")
                )
            resposta.text = CARTAO_LINKEDIN
            return resposta

        sessao = Mock()
        sessao.get.side_effect = responder
        termos = [f"termo {i}" for i in range(6)]
        vagas, erros = main.buscar_varios_termos(
            termos, fonte="linkedin", sessao=sessao, pausa_linkedin=0
        )
        # Para no primeiro 429: nao consulta os termos restantes.
        self.assertEqual(chamadas, ["termo 0", "termo 1"])
        self.assertEqual(len(vagas), 1)
        self.assertTrue(any("429" in erro for erro in erros))

    def test_vaga_linkedin_pontua_e_deduplica_com_gupy(self):
        do_linkedin = main.analisar_cartoes_linkedin(CARTAO_LINKEDIN)
        da_gupy = [
            vaga(
                title="Desenvolvedor Frontend Júnior",
                company_name="Empresa Exemplo",
                candidate_required_location="Remoto (Brasil)",
                url="https://empresa.gupy.io/job/1",
                fonte="Gupy",
            )
        ]
        resultado = main.filtrar_e_ordenar(
            do_linkedin + da_gupy,
            "frontend junior",
            perfil=main.carregar_perfil(),
            trilha="frontend-junior",
        )
        self.assertEqual(len(resultado), 1)
        self.assertEqual(resultado[0]["Fonte"], "LinkedIn")
        self.assertGreater(resultado[0]["Aderência"], 15)
        self.assertEqual(
            main.canal_de_envio(resultado[0]), "formulario_linkedin"
        )
