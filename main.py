"""Coletor de vagas com aderência ao perfil de quem procura.

Busca vagas em fontes públicas brasileiras e internacionais, pontua cada
uma pela relevância do termo e pela aderência ao perfil configurado em
``perfil.json`` (habilidades, nível desejado, localizações e alertas),
remove duplicadas e salva o resultado em CSV e, opcionalmente, em um
dashboard HTML leve.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date
from pathlib import Path
from typing import Any

import requests

FONTES = {
    "remotive": "https://remotive.com/api/remote-jobs",
    "himalayas": "https://himalayas.app/jobs/api/search",
    "remoteok": "https://remoteok.com/api",
    "gupy": "https://portal.gupy.io/api/job-search/jobs",
}
USER_AGENT = "Coletor-vagas-python (https://github.com/kimnetuno/Coletor-vagas-python)"
TIMEOUT_SEGUNDOS = 15
SAIDA_PADRAO = "vagas_encontradas.csv"

CAMPOS_CSV = [
    "Título",
    "Empresa",
    "Categoria",
    "Tipo",
    "Localização",
    "Data",
    "Salário",
    "Tags",
    "Relevância",
    "Aderência",
    "Trilha",
    "Nível",
    "Motivos",
    "Alertas",
    "Status",
    "Coletada em",
    "Fonte",
    "Link",
]

# Categorias do Remotive consideradas técnicas. Uma vaga nessas categorias
# recebe um bônus de relevância quando o termo buscado é uma tecnologia.
CATEGORIAS_TECNICAS = {
    "software development",
    "devops / sysadmin",
    "data and analytics",
    "qa",
    "product",
    "design",
}


def normalizar(texto: Any) -> str:
    """Remove acentos, baixa a caixa e colapsa espaços para comparar textos."""
    if not texto:
        return ""
    sem_acentos = unicodedata.normalize("NFKD", str(texto))
    sem_acentos = "".join(c for c in sem_acentos if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", sem_acentos.lower()).strip()


def _tokens(termo: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9+#.]+", normalizar(termo)) if t]


PERFIL_PADRAO: dict[str, Any] = {
    "habilidades": [
        "react",
        "javascript",
        "html",
        "css",
        "frontend",
        "python",
        "automação",
        "testes",
        "qa",
        "git",
        "api",
    ],
    "niveis_desejados": [
        "júnior",
        "junior",
        "trainee",
        "estágio",
        "estagio",
        "entry level",
        "entry-level",
    ],
    "localizacoes_desejadas": [
        "brazil",
        "brasil",
        "latam",
        "americas",
        "worldwide",
        "remote",
        "remoto",
        "são leopoldo",
        "novo hamburgo",
        "porto alegre",
        "rio grande do sul",
    ],
    "alertas": ["sênior", "senior", "pleno", "tech lead", "arquitetura", "architecture", "next.js"],
    "trilhas": {
        "frontend-junior": {
            "rotulo": "Frontend Júnior",
            "termos": ["frontend junior", "desenvolvedor junior", "react", "frontend"],
            "habilidades": ["react", "vite", "javascript", "html", "css", "frontend", "front-end"],
        },
        "python-automacao": {
            "rotulo": "Python e Automação",
            "termos": ["python junior", "desenvolvedor python", "python"],
            "habilidades": ["python", "automação", "automation", "api", "testes", "pytest"],
        },
        "qa-suporte": {
            "rotulo": "QA e Suporte",
            "termos": [
                "qa junior",
                "analista de testes junior",
                "suporte tecnico junior",
                "technical support",
            ],
            "habilidades": ["qa", "testes", "testing", "suporte", "support", "help desk"],
        },
    },
}

STATUS_VALIDOS = {"interesse", "aplicado", "entrevista", "resposta", "descartado"}


def carregar_perfil(caminho: str | Path | None = None) -> dict[str, Any]:
    """Carrega o perfil de um JSON; sem arquivo, usa o perfil padrão."""
    candidatos = (
        [Path(caminho)]
        if caminho
        else [Path("perfil.json"), Path(__file__).with_name("perfil.json")]
    )
    for candidato in candidatos:
        if candidato.exists():
            dados = json.loads(candidato.read_text(encoding="utf-8"))
            if not isinstance(dados, dict):
                raise ValueError(f"Perfil inválido em {candidato}: esperado um objeto JSON.")
            return {**PERFIL_PADRAO, **dados}
    if caminho:
        raise FileNotFoundError(f"Arquivo de perfil não encontrado: {caminho}")
    return dict(PERFIL_PADRAO)


def detectar_nivel(vaga: Mapping[str, Any]) -> str:
    texto = normalizar(f"{vaga.get('title') or ''} {vaga.get('job_type') or ''}")
    if "junior" in texto and ("senior" in texto or "pleno" in texto):
        return "Júnior a Sênior"
    for rotulo, termos in [
        ("Estágio", ["estagio", "intern"]),
        ("Trainee", ["trainee"]),
        ("Júnior", ["junior", "entry level", "entry-level"]),
        ("Sênior", ["senior", "sr.", "tech lead", "principal", "staff"]),
        ("Pleno", ["pleno", "mid-level", "mid level"]),
    ]:
        if any(termo in texto for termo in termos):
            return rotulo
    return "Não informado"


def avaliar_aderencia(
    vaga: Mapping[str, Any],
    perfil: Mapping[str, Any],
    trilha: str | None = None,
) -> dict[str, Any]:
    """Pontua a aderência da vaga ao perfil, com motivos e alertas legíveis."""
    titulo = normalizar(vaga.get("title"))
    tags = normalizar(" ".join(vaga.get("tags") or []))
    categoria = normalizar(vaga.get("category"))
    descricao = normalizar(re.sub(r"<[^>]+>", " ", str(vaga.get("description") or "")))
    local = normalizar(vaga.get("candidate_required_location"))
    texto = f"{titulo} {tags} {categoria} {descricao}"

    trilhas = perfil.get("trilhas") or {}
    config = trilhas.get(trilha or "", {}) if isinstance(trilhas, dict) else {}
    habilidades = config.get("habilidades") or perfil.get("habilidades") or []

    pontos = 0
    motivos: list[str] = []
    alertas: list[str] = []

    for habilidade in habilidades:
        termo = normalizar(habilidade)
        if not termo:
            continue
        if termo in titulo:
            pontos += 12
            motivos.append(f"{habilidade} no título")
        elif termo in tags:
            pontos += 8
            motivos.append(f"{habilidade} nas tags")
        elif termo in descricao:
            pontos += 3
            motivos.append(f"{habilidade} na descrição")

    nivel = detectar_nivel(vaga)
    if nivel in {"Júnior", "Trainee", "Estágio"}:
        pontos += 15
        motivos.append(f"nível {nivel.lower()}")
    elif nivel in {"Sênior", "Pleno"}:
        pontos -= 25
        alertas.append(f"nível {nivel.lower()}")

    for desejada in perfil.get("localizacoes_desejadas") or []:
        if normalizar(desejada) in local:
            pontos += 10
            motivos.append(f"aceita {desejada}")
            break
    else:
        if local and local not in {"nao informada", "não informada"}:
            pontos -= 8
            alertas.append(f"localização restrita: {vaga.get('candidate_required_location')}")

    for alerta in perfil.get("alertas") or []:
        termo = normalizar(alerta)
        if termo and termo in texto and not any(termo in a for a in alertas):
            # Nível já foi penalizado acima; aqui entram os demais sinais.
            if termo in {"senior", "pleno", "tech lead"}:
                continue
            pontos -= 6
            alertas.append(f"menciona {alerta}")

    anos = [
        int(n)
        for n in re.findall(
            r"(\d+)\+?\s*(?:anos|years)(?:\s+de)?\s+(?:experiencia|experience)",
            descricao,
        )
    ] + [
        int(n)
        for n in re.findall(
            r"(?:experiencia|experience)[^.]{0,30}?(\d+)\+?\s*(?:anos|years)",
            descricao,
        )
    ]
    if anos and max(anos) >= 3:
        pontos -= 12
        alertas.append(f"pede {max(anos)}+ anos de experiência")

    return {
        "pontos": pontos,
        "nivel": nivel,
        "motivos": motivos,
        "alertas": alertas,
        "trilha": config.get("rotulo") or trilha or "",
    }


def pontuar_vaga(vaga: Mapping[str, Any], termo: str) -> int:
    """Calcula a relevância de uma vaga para o termo buscado.

    Título vale mais que tags, que valem mais que categoria e descrição.
    Vagas de categorias técnicas ganham um bônus pequeno, e vagas sem
    nenhuma relação com o termo ficam com pontuação zero ou negativa.
    """
    tokens = _tokens(termo)
    if not tokens:
        return 0

    titulo = normalizar(vaga.get("title"))
    tags = normalizar(" ".join(vaga.get("tags") or []))
    categoria = normalizar(vaga.get("category"))
    descricao = normalizar(re.sub(r"<[^>]+>", " ", str(vaga.get("description") or "")))

    pontos = 0
    for token in tokens:
        if token in titulo:
            pontos += 10
        if token in tags:
            pontos += 6
        if token in categoria:
            pontos += 4
        if token in descricao:
            pontos += 1

    if pontos and categoria in CATEGORIAS_TECNICAS:
        pontos += 3
    return pontos


def extrair_vaga(
    vaga: Mapping[str, Any],
    relevancia: int,
    aderencia: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Converte o JSON da API em uma linha pronta para o CSV."""
    data = str(vaga.get("publication_date") or "")
    aderencia = aderencia or {}
    return {
        "Título": vaga.get("title") or "Sem título",
        "Empresa": (vaga.get("company_name") or "").strip(),
        "Categoria": vaga.get("category") or "",
        "Tipo": vaga.get("job_type") or "",
        "Localização": vaga.get("candidate_required_location") or "Não informada",
        "Data": data[:10] if len(data) >= 10 else "N/A",
        "Salário": vaga.get("salary") or "",
        "Tags": ", ".join(vaga.get("tags") or []),
        "Relevância": relevancia,
        "Aderência": aderencia.get("pontos", ""),
        "Trilha": aderencia.get("trilha", ""),
        "Nível": aderencia.get("nivel") or detectar_nivel(vaga),
        "Motivos": "; ".join(aderencia.get("motivos") or []),
        "Alertas": "; ".join(aderencia.get("alertas") or []),
        "Status": vaga.get("status") or "interesse",
        "Coletada em": date.today().isoformat(),
        "Fonte": vaga.get("fonte") or "Remotive",
        "Link": vaga.get("url") or "",
    }


def filtrar_e_ordenar(
    vagas: Iterable[Mapping[str, Any]],
    termo: str,
    *,
    limite: int = 10,
    categoria: str | None = None,
    localizacao: str | None = None,
    relevancia_minima: int = 1,
    perfil: Mapping[str, Any] | None = None,
    trilha: str | None = None,
    aderencia_minima: int | None = None,
) -> list[dict[str, Any]]:
    """Filtra, remove duplicadas e ordena por aderência, relevância e data.

    Com ``trilha="todas"``, cada vaga é avaliada nas três trilhas do perfil
    e fica com a de maior aderência.
    """
    categoria_norm = normalizar(categoria)
    localizacao_norm = normalizar(localizacao)
    termos = [t.strip() for t in termo.split("|") if t.strip()] or [termo]

    selecionadas: list[dict[str, Any]] = []
    vistos: set[str] = set()

    for vaga in vagas:
        if categoria_norm and categoria_norm not in normalizar(vaga.get("category")):
            continue
        if localizacao_norm:
            local = normalizar(vaga.get("candidate_required_location"))
            if localizacao_norm not in local and "worldwide" not in local:
                continue

        relevancia = max(pontuar_vaga(vaga, t) for t in termos)
        if relevancia < relevancia_minima:
            continue

        aderencia = None
        if perfil is not None:
            if trilha == "todas":
                nomes = list((perfil.get("trilhas") or {}).keys()) or [None]
                aderencia = max(
                    (avaliar_aderencia(vaga, perfil, nome) for nome in nomes),
                    key=lambda a: a["pontos"],
                )
            else:
                aderencia = avaliar_aderencia(vaga, perfil, trilha)
            if aderencia_minima is not None and aderencia["pontos"] < aderencia_minima:
                continue

        # A mesma vaga pode vir de duas fontes com links diferentes;
        # título + primeira palavra da empresa identifica a duplicata.
        empresa = normalizar(vaga.get("company_name"))
        for prefixo in ("carreiras ", "oportunidades ", "vagas ", "vem pra "):
            empresa = empresa.removeprefix(prefixo)
        empresa = empresa.split(" ")[0]
        local_norm = normalizar(vaga.get("candidate_required_location"))
        # "Brazil", "Remoto (Brasil)" e "Worldwide" são a mesma vaga
        # anunciada em fontes diferentes; cidades distintas, não.
        if any(x in local_norm for x in ("brazil", "brasil", "worldwide", "remoto")):
            local_norm = "brasil/remoto"
        chave = f"{normalizar(vaga.get('title'))}|{empresa}|{local_norm}"
        if chave in vistos:
            continue
        vistos.add(chave)
        selecionadas.append(extrair_vaga(vaga, relevancia, aderencia))

    selecionadas.sort(
        key=lambda v: (
            v["Aderência"] if isinstance(v["Aderência"], int) else -999,
            v["Relevância"],
            v["Data"],
        ),
        reverse=True,
    )
    return selecionadas[:limite] if limite > 0 else selecionadas


def _get_json(sessao, url, params, timeout):
    resposta = sessao.get(
        url,
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    resposta.raise_for_status()
    return resposta.json()


def buscar_remotive(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta o Remotive e devolve as vagas no formato comum."""
    cliente = sessao or requests.Session()
    dados = _get_json(cliente, FONTES["remotive"], {"search": termo}, timeout)
    vagas = dados.get("jobs", []) if isinstance(dados, dict) else []
    return [{**vaga, "fonte": "Remotive"} for vaga in vagas if isinstance(vaga, dict)]


def buscar_himalayas(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta a busca do Himalayas e normaliza as vagas."""
    from datetime import datetime

    cliente = sessao or requests.Session()
    dados = _get_json(cliente, FONTES["himalayas"], {"q": termo, "limit": 20}, timeout)
    vagas = dados.get("jobs", []) if isinstance(dados, dict) else []
    normalizadas = []
    for vaga in vagas:
        if not isinstance(vaga, dict):
            continue
        data = ""
        if vaga.get("pubDate"):
            try:
                data = datetime.fromtimestamp(int(vaga["pubDate"]), tz=UTC).date().isoformat()
            except (TypeError, ValueError, OSError):
                data = ""
        salario = ""
        if vaga.get("minSalary") or vaga.get("maxSalary"):
            moeda = vaga.get("currency") or ""
            salario = f"{moeda} {vaga.get('minSalary') or ''}-{vaga.get('maxSalary') or ''}".strip()
        normalizadas.append(
            {
                "title": vaga.get("title"),
                "company_name": vaga.get("companyName"),
                "category": ", ".join(vaga.get("parentCategories") or []),
                "tags": vaga.get("categories") or [],
                "job_type": vaga.get("employmentType") or "",
                "publication_date": data,
                "candidate_required_location": ", ".join(vaga.get("locationRestrictions") or [])
                or "Worldwide",
                "salary": salario,
                "description": vaga.get("description") or vaga.get("excerpt") or "",
                "url": vaga.get("applicationLink") or vaga.get("guid") or "",
                "fonte": "Himalayas",
            }
        )
    return normalizadas


def buscar_remoteok(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta o Remote OK (sem busca no servidor) e normaliza as vagas."""
    cliente = sessao or requests.Session()
    dados = _get_json(cliente, FONTES["remoteok"], {}, timeout)
    vagas = dados if isinstance(dados, list) else []
    normalizadas = []
    for vaga in vagas:
        # O primeiro item da lista é um aviso legal, não uma vaga.
        if not isinstance(vaga, dict) or not vaga.get("position"):
            continue
        salario = ""
        if vaga.get("salary_min") or vaga.get("salary_max"):
            salario = f"USD {vaga.get('salary_min') or ''}-{vaga.get('salary_max') or ''}"
        normalizadas.append(
            {
                "title": vaga.get("position"),
                "company_name": vaga.get("company"),
                "category": "",
                "tags": vaga.get("tags") or [],
                "job_type": "",
                "publication_date": vaga.get("date") or "",
                "candidate_required_location": vaga.get("location") or "Worldwide",
                "salary": salario,
                "description": vaga.get("description") or "",
                "url": vaga.get("url") or "",
                "fonte": "Remote OK",
            }
        )
    return normalizadas


TIPOS_GUPY = {
    "vacancy_type_effective": "Efetivo",
    "vacancy_type_internship": "Estágio",
    "vacancy_type_trainee": "Trainee",
    "vacancy_type_apprentice": "Aprendiz",
    "vacancy_legal_entity": "Pessoa Jurídica",
    "vacancy_type_temporary": "Temporário",
    "vacancy_type_talent_pool": "Banco de Talentos",
}

MODELOS_GUPY = {"remote": "Remoto", "hybrid": "Híbrido", "on-site": "Presencial"}


def buscar_gupy(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta o portal público da Gupy (vagas brasileiras) e normaliza.

    A busca do portal olha principalmente o título da vaga, então termos
    curtos como "frontend", "react" ou "desenvolvedor junior" funcionam
    melhor que frases longas.
    """
    cliente = sessao or requests.Session()
    dados = _get_json(
        cliente,
        FONTES["gupy"],
        {"jobName": termo, "limit": 30, "offset": 0},
        timeout,
    )
    vagas = dados.get("data", []) if isinstance(dados, dict) else []
    normalizadas = []
    for vaga in vagas:
        if not isinstance(vaga, dict):
            continue
        cidade = (vaga.get("city") or "").strip()
        estado = (vaga.get("state") or "").strip()
        modelo = MODELOS_GUPY.get(vaga.get("workplaceType") or "", "")
        if vaga.get("workplaceType") == "remote":
            local = "Remoto (Brasil)"
        else:
            local = ", ".join(x for x in [cidade, estado] if x) or "Brasil"
            if modelo:
                local = f"{local} ({modelo.lower()})"
        descricao = html.unescape(str(vaga.get("description") or ""))
        normalizadas.append(
            {
                "title": (vaga.get("name") or "").strip(),
                "company_name": (vaga.get("careerPageName") or "").strip(),
                "category": modelo,
                "tags": [],
                "job_type": TIPOS_GUPY.get(vaga.get("type") or "", vaga.get("type") or ""),
                "publication_date": str(vaga.get("publishedDate") or "")[:10],
                "candidate_required_location": local,
                "salary": "",
                "description": descricao,
                "url": vaga.get("jobUrl") or "",
                "fonte": "Gupy",
            }
        )
    return normalizadas


BUSCADORES = {
    "remotive": buscar_remotive,
    "himalayas": buscar_himalayas,
    "remoteok": buscar_remoteok,
    "gupy": buscar_gupy,
}


def buscar_vagas(termo, *, fonte="todas", sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Busca nas fontes escolhidas; uma fonte fora do ar não derruba as outras.

    Devolve (vagas, erros), onde erros é uma lista de mensagens por fonte.
    """
    nomes = (
        list(BUSCADORES)
        if fonte == "todas"
        else ([fonte] if isinstance(fonte, str) else list(fonte))
    )
    cliente = sessao or requests.Session()
    vagas, erros = [], []
    for nome in nomes:
        try:
            vagas.extend(BUSCADORES[nome](termo, sessao=cliente, timeout=timeout))
        except requests.exceptions.Timeout:
            erros.append(f"{nome}: demorou demais para responder")
        except requests.exceptions.RequestException as erro:
            erros.append(f"{nome}: {erro}")
        except ValueError:
            erros.append(f"{nome}: resposta inválida")
    return vagas, erros


def buscar_varios_termos(termos, *, fonte="todas", sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Busca vários termos juntando tudo sem duplicar.

    Fontes sem busca no servidor (Remote OK) são consultadas uma vez só.
    """
    cliente = sessao or requests.Session()
    todas, erros = [], []
    vistos = set()
    for termo in termos:
        fontes_termo = fonte
        if fonte == "todas":
            fontes_termo = [nome for nome in BUSCADORES if nome != "remoteok"]
        vagas, falhas = buscar_vagas(termo, fonte=fontes_termo, sessao=cliente, timeout=timeout)
        erros.extend(falhas)
        for vaga in vagas:
            chave = vaga.get("url") or vaga.get("title")
            if chave not in vistos:
                vistos.add(chave)
                todas.append(vaga)
    if fonte == "todas" or fonte == "remoteok":
        vagas, falhas = buscar_vagas(
            termos[0] if termos else "", fonte="remoteok", sessao=cliente, timeout=timeout
        )
        erros.extend(falhas)
        for vaga in vagas:
            chave = vaga.get("url") or vaga.get("title")
            if chave not in vistos:
                vistos.add(chave)
                todas.append(vaga)
    return todas, erros


def salvar_csv_detalhado(
    vagas: Sequence[Mapping[str, Any]],
    caminho: str | Path = SAIDA_PADRAO,
    *,
    historico: bool = False,
    status: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Salva as vagas em CSV e devolve o que mudou.

    Com histórico, mantém as anteriores (inclusive o status da candidatura)
    e adiciona apenas as novas. ``status`` mapeia link -> novo status e é
    aplicado tanto às vagas antigas quanto às recém-coletadas.
    """
    destino = Path(caminho)
    linhas: list[dict[str, Any]] = []
    links_vistos: set[str] = set()
    status = status or {}

    if historico and destino.exists():
        with destino.open(newline="", encoding="utf-8-sig") as arquivo:
            for linha in csv.DictReader(arquivo):
                link = linha.get("Link", "")
                if link and link not in links_vistos:
                    links_vistos.add(link)
                    registro = {campo: linha.get(campo, "") for campo in CAMPOS_CSV}
                    if link in status:
                        registro["Status"] = status[link]
                    linhas.append(registro)

    novas: list[dict[str, Any]] = []
    for vaga in vagas:
        link = str(vaga.get("Link") or "")
        if link and link in links_vistos:
            continue
        links_vistos.add(link)
        registro = {campo: vaga.get(campo, "") for campo in CAMPOS_CSV}
        if link in status:
            registro["Status"] = status[link]
        linhas.append(registro)
        novas.append(registro)

    with destino.open("w", newline="", encoding="utf-8-sig") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=CAMPOS_CSV)
        escritor.writeheader()
        escritor.writerows(linhas)

    return {"novas": novas, "total": len(linhas)}


def salvar_csv(
    vagas: Sequence[Mapping[str, Any]],
    caminho: str | Path = SAIDA_PADRAO,
    *,
    historico: bool = False,
) -> int:
    """Salva as vagas em CSV. Com histórico, mantém as anteriores sem duplicar."""
    return len(salvar_csv_detalhado(vagas, caminho, historico=historico)["novas"])


def atualizar_status(caminho: str | Path, status: Mapping[str, str]) -> int:
    """Atualiza o status de candidaturas já salvas no CSV. Devolve quantas mudaram."""
    destino = Path(caminho)
    if not destino.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {destino}")
    with destino.open(newline="", encoding="utf-8-sig") as arquivo:
        linhas = [
            {campo: linha.get(campo, "") for campo in CAMPOS_CSV}
            for linha in csv.DictReader(arquivo)
        ]
    mudadas = 0
    for linha in linhas:
        novo = status.get(linha["Link"])
        if novo and linha["Status"] != novo:
            linha["Status"] = novo
            mudadas += 1
    with destino.open("w", newline="", encoding="utf-8-sig") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=CAMPOS_CSV)
        escritor.writeheader()
        escritor.writerows(linhas)
    return mudadas


def gerar_dashboard(
    vagas: Sequence[Mapping[str, Any]],
    caminho: str | Path = "vagas.html",
    *,
    titulo: str = "Vagas para o meu perfil",
) -> Path:
    """Gera um dashboard HTML leve e autossuficiente, sem build nem servidor.

    Os dados vão embutidos na página; os filtros (busca, trilha, nível e
    status) rodam no navegador com JavaScript puro. Todo texto vindo das
    fontes é escapado antes de entrar no HTML.
    """
    destino = Path(caminho)
    dados = json.dumps(list(vagas), ensure_ascii=False).replace("</", "<\\/")
    pagina = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(titulo)}</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 0; background: #f6f7f9; color: #1c2430; }}
  header {{ background: #14532d; color: #fff; padding: 20px; }}
  header h1 {{ margin: 0 0 4px; font-size: 1.4rem; }}
  header p {{ margin: 0; opacity: .85; }}
  .filtros {{ display: flex; flex-wrap: wrap; gap: 8px; padding: 16px 20px; }}
  .filtros input, .filtros select {{ padding: 8px; border: 1px solid #cbd5e1; border-radius: 8px; }}
  main {{ display: grid; gap: 14px; padding: 0 20px 24px;
          grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); }}
  .vaga {{ background: #fff; border-radius: 12px; padding: 16px;
           box-shadow: 0 1px 4px rgba(0,0,0,.08); }}
  .vaga h2 {{ font-size: 1rem; margin: 0 0 6px; }}
  .meta {{ color: #526173; font-size: .85rem; margin-bottom: 8px; }}
  .pontos {{ display: inline-block; background: #dcfce7; color: #14532d; font-weight: 700;
             border-radius: 999px; padding: 2px 10px; font-size: .8rem; }}
  .motivos {{ color: #166534; font-size: .85rem; }}
  .alertas {{ color: #b45309; font-size: .85rem; }}
  a {{ color: #166534; font-weight: 600; }}
</style>
</head>
<body>
<header><h1>{html.escape(titulo)}</h1><p id="resumo"></p></header>
<div class="filtros">
  <input id="busca" type="search" placeholder="Buscar título ou empresa">
  <select id="trilha"><option value="">Todas as trilhas</option></select>
  <select id="nivel"><option value="">Todos os níveis</option></select>
  <select id="status"><option value="">Todos os status</option></select>
</div>
<main id="lista"></main>
<script>
const vagas = {dados};
const $ = id => document.getElementById(id);
const escapar = texto => String(texto ?? "").replace(/[&<>"']/g,
  c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));
for (const [id, campo] of [["trilha","Trilha"],["nivel","Nível"],["status","Status"]]) {{
  [...new Set(vagas.map(v => v[campo]).filter(Boolean))].sort()
    .forEach(valor => $(id).insertAdjacentHTML("beforeend",
      `<option>${{escapar(valor)}}</option>`));
}}
function desenhar() {{
  const termo = $("busca").value.toLowerCase();
  const filtradas = vagas.filter(v =>
    (!termo || (v["Título"] + " " + v["Empresa"]).toLowerCase().includes(termo)) &&
    (!$("trilha").value || v["Trilha"] === $("trilha").value) &&
    (!$("nivel").value || v["Nível"] === $("nivel").value) &&
    (!$("status").value || v["Status"] === $("status").value));
  $("resumo").textContent = filtradas.length + " vaga(s) · gerado em {date.today().isoformat()}";
  $("lista").innerHTML = filtradas.map(v => `
    <article class="vaga">
      <h2>${{escapar(v["Título"])}}</h2>
      <div class="meta">${{escapar(v["Empresa"])}} ·
        ${{escapar(v["Localização"])}} · ${{escapar(v["Fonte"])}}</div>
      <span class="pontos">Aderência ${{escapar(v["Aderência"])}}</span>
      <span class="meta">${{escapar(v["Trilha"])}} ·
        ${{escapar(v["Nível"])}} · ${{escapar(v["Status"])}}</span>
      ${{v["Motivos"] ? `<p class="motivos">✓ ${{escapar(v["Motivos"])}}</p>` : ""}}
      ${{v["Alertas"] ? `<p class="alertas">⚠ ${{escapar(v["Alertas"])}}</p>` : ""}}
      <p><a href="${{escapar(v["Link"])}}" target="_blank"
        rel="noopener noreferrer">Ver vaga</a></p>
    </article>`).join("") || "<p>Nenhuma vaga com esses filtros.</p>";
}}
document.querySelectorAll(".filtros input, .filtros select")
  .forEach(el => el.addEventListener("input", desenhar));
desenhar();
</script>
</body>
</html>
"""
    destino.write_text(pagina, encoding="utf-8")
    return destino


def exibir(vagas: Sequence[Mapping[str, Any]]) -> None:
    for vaga in vagas:
        print(
            f"- [{vaga['Aderência']}] {vaga['Título']} | {vaga['Empresa']} | "
            f"{vaga['Localização']} | {vaga['Fonte']}"
        )
        if vaga.get("Motivos"):
            print(f"  ✓ {vaga['Motivos']}")
        if vaga.get("Alertas"):
            print(f"  ⚠ {vaga['Alertas']}")
        print(f"  {vaga['Link']}")


def montar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Busca vagas nas fontes públicas e ordena pela aderência ao seu perfil."
    )
    parser.add_argument(
        "termo",
        nargs="?",
        help="cargo ou tecnologia procurada (padrão: python, ou os termos da trilha)",
    )
    parser.add_argument(
        "--perfil",
        choices=["frontend-junior", "python-automacao", "qa-suporte", "todas"],
        help="trilha do perfil.json para buscar e pontuar as vagas",
    )
    parser.add_argument(
        "--perfil-arquivo",
        help="arquivo JSON com habilidades, níveis, localizações e trilhas (padrão: perfil.json)",
    )
    parser.add_argument(
        "--aderencia-minima",
        type=int,
        default=15,
        help="pontuação mínima de aderência com --perfil (padrão: 15)",
    )
    parser.add_argument(
        "--limite",
        type=int,
        default=10,
        help="quantidade máxima de vagas salvas (0 = todas; padrão: 10)",
    )
    parser.add_argument("--categoria", help='filtra pela categoria, ex.: "Software Development"')
    parser.add_argument(
        "--localizacao",
        help='filtra pela localização aceita, ex.: "Brazil" ou "Porto Alegre" '
        "(vagas Worldwide sempre entram)",
    )
    parser.add_argument(
        "--saida", default=SAIDA_PADRAO, help=f"arquivo CSV de saída (padrão: {SAIDA_PADRAO})"
    )
    parser.add_argument(
        "--historico",
        action="store_true",
        help="mantém as vagas já salvas no CSV e adiciona apenas as novas",
    )
    parser.add_argument(
        "--dashboard",
        nargs="?",
        const="vagas.html",
        help="gera um dashboard HTML leve com as vagas (padrão: vagas.html)",
    )
    parser.add_argument(
        "--status",
        action="append",
        default=[],
        metavar="LINK=STATUS",
        help="atualiza o status de uma candidatura: interesse, aplicado, "
        "entrevista, resposta ou descartado (pode repetir)",
    )
    parser.add_argument(
        "--fonte",
        choices=["todas", *FONTES],
        default="todas",
        help="fonte das vagas (padrão: todas)",
    )
    parser.add_argument(
        "--sem-filtro",
        action="store_true",
        help="não descarta vagas de baixa relevância ou aderência (apenas ordena)",
    )
    return parser


def _ler_status(itens: Sequence[str]) -> dict[str, str]:
    status: dict[str, str] = {}
    for item in itens:
        link, separador, valor = item.rpartition("=")
        valor = normalizar(valor)
        if not separador or not link or valor not in STATUS_VALIDOS:
            raise ValueError(
                f"Status inválido: {item!r}. Use LINK=STATUS com STATUS em "
                f"{', '.join(sorted(STATUS_VALIDOS))}."
            )
        status[link] = valor
    return status


def main(argv: Sequence[str] | None = None) -> int:
    args = montar_parser().parse_args(argv)

    try:
        status = _ler_status(args.status)
        perfil = carregar_perfil(args.perfil_arquivo)
    except (ValueError, FileNotFoundError, json.JSONDecodeError) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1

    # Só atualizar status, sem coletar de novo.
    if status and not args.termo and not args.perfil:
        try:
            mudadas = atualizar_status(args.saida, status)
        except FileNotFoundError as erro:
            print(f"Erro: {erro}", file=sys.stderr)
            return 1
        print(f"{mudadas} candidatura(s) atualizada(s) em '{args.saida}'.")
        return 0

    trilhas = perfil.get("trilhas") or {}
    if args.perfil == "todas":
        termos = [t for config in trilhas.values() for t in config.get("termos", [])]
    elif args.perfil:
        termos = list(trilhas.get(args.perfil, {}).get("termos", []))
    else:
        termos = [(args.termo or "python").strip() or "python"]
    if args.termo and args.perfil:
        termos = [args.termo.strip()]

    rotulo = (
        "todas as trilhas"
        if args.perfil == "todas"
        else (trilhas.get(args.perfil, {}).get("rotulo") if args.perfil else None)
    )
    print(f"A procurar vagas para: {rotulo or termos[0]}...")
    brutas, erros = buscar_varios_termos(termos, fonte=args.fonte)
    for erro in sorted(set(erros)):
        print(f"Aviso: fonte indisponível ({erro}).", file=sys.stderr)
    if not brutas and erros:
        print("Erro: nenhuma fonte respondeu. Tente de novo mais tarde.", file=sys.stderr)
        return 1

    vagas = filtrar_e_ordenar(
        brutas,
        "|".join(termos),
        limite=args.limite,
        categoria=args.categoria,
        localizacao=args.localizacao,
        relevancia_minima=0 if args.sem_filtro else 1,
        perfil=perfil,
        trilha=args.perfil,
        aderencia_minima=None if (args.sem_filtro or not args.perfil) else args.aderencia_minima,
    )

    if not vagas:
        print(f"Nenhuma vaga aderente encontrada ({len(brutas)} resultados brutos das fontes).")
        print("Dica: baixe --aderencia-minima ou use --sem-filtro para ver tudo ordenado.")
        return 0

    print(f"Vagas aderentes: {len(vagas)} (de {len(brutas)} resultados das fontes)\n")
    exibir(vagas)

    resultado = salvar_csv_detalhado(vagas, args.saida, historico=args.historico, status=status)
    if args.historico:
        print(
            f"\n{len(resultado['novas'])} vaga(s) nova(s) adicionada(s) a "
            f"'{args.saida}' ({resultado['total']} no total)."
        )
    else:
        print(f"\nOs dados foram guardados com sucesso no ficheiro '{args.saida}'!")

    if args.dashboard:
        destino = gerar_dashboard(vagas, args.dashboard)
        print(f"Dashboard gerado em '{destino}' — é só abrir no navegador.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
