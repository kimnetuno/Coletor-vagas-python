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
import os
import re
import sys
import time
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
    "jobicy": "https://jobicy.com/api/jobs",
    "adzuna": "https://api.adzuna.com/v1/api/jobs/br/search/1",
    "ats": "",
    "linkedin": "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
}
USER_AGENT = "Coletor-vagas-python (https://github.com/kimnetuno/Coletor-vagas-python)"
TIMEOUT_SEGUNDOS = 15
SAIDA_PADRAO = "vagas_encontradas.csv"

# O LinkedIn nao tem API publica de vagas. A rota usada e a busca publica
# de visitante (sem login), que limita a taxa com agressividade: em
# 17/12/2026 a primeira consulta respondeu 200 com 10 vagas e a segunda,
# segundos depois, respondeu 429. Por isso a fonte e conservadora: no
# maximo 3 termos por coleta, pausa entre consultas, para no primeiro
# 429/403 sem tentar contornar, e pode ser desligada com --sem-linkedin
# ou COLETOR_SEM_LINKEDIN=1. Nunca usa login nem a conta de quem procura.
LINKEDIN_GEO_BRASIL = "106057199"
LINKEDIN_MAX_TERMOS_POR_COLETA = 3
LINKEDIN_PAUSA_SEGUNDOS = 2.0

# Jobicy: API pública documentada, sem chave, vagas remotas dos últimos
# 7 dias. O uso comercial é permitido com crédito à Jobicy e link para a
# vaga original na Jobicy; por isso a fonte e o link são preservados.
# Consultamos só elegibilidade LATAM/Anywhere para não poluir o Radar com
# vagas restritas a outros países.
JOBICY_GEO = "latam,anywhere"
JOBICY_LIMITE_POR_TERMO = 50

# Adzuna: cobre o Brasil e qualquer profissão, mas exige app_id/app_key
# gratuitos. Sem as variáveis de ambiente a fonte é pulada em silêncio na
# coleta completa; nunca colocamos credenciais no código nem nos erros.
ADZUNA_LIMITE_POR_TERMO = 30

# ATS: quadros públicos de empresas no Greenhouse, Lever e Ashby. Não há
# busca global nessas plataformas: a pessoa informa os quadros que quer
# acompanhar com --quadro-ats sistema:empresa (pode repetir) ou pela
# variável COLETOR_QUADROS_ATS separada por vírgulas.
SISTEMAS_ATS = {"greenhouse", "lever", "ashby"}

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

STATUS_VALIDOS = {
    "interesse",
    "autorizado_envio",
    "aplicado",
    "entrevista",
    "resposta",
    "descartado",
}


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



# Sinônimos iniciais para cargos digitados livremente. A lista é propositalmente
# pequena e editável: o objetivo é expandir a busca sem transformar o cargo
# num catálogo rígido de profissões.
SINONIMOS_CARGO = {
    "limpeza": [
        "auxiliar de limpeza", "servicos gerais", "asg", "zelador", "faxineira", "faxineiro"
    ],
    "auxiliar de limpeza": ["limpeza", "servicos gerais", "asg", "zelador"],
    "cozinheira": ["cozinheiro", "auxiliar de cozinha", "chefe de cozinha"],
    "cozinheiro": ["cozinheira", "auxiliar de cozinha", "chefe de cozinha"],
    "vendedor": ["vendedora", "consultor de vendas", "atendente de loja"],
    "vendedora": ["vendedor", "consultor de vendas", "atendente de loja"],
    "cuidadora": ["cuidador", "cuidadora de idosos", "cuidador de idosos", "home care"],
    "cuidador": ["cuidadora", "cuidador de idosos", "cuidadora de idosos", "home care"],
    "medico": ["clinico geral", "medico plantonista", "medico do trabalho"],
    "motorista": ["condutor", "motorista entregador"],
}

TERMOS_EVITAR_PADRAO = {
    "medico": ["auxiliar", "visitador", "recepcionista", "estagio de enfermagem"],
    "motorista": ["tecnico em ensaios", "mecanico"],
}

CARGOS_REMOTOS_TECNICOS = {
    "desenvolvedor", "programador", "frontend", "front-end", "backend", "python",
    "react", "qa", "suporte tecnico", "analista de sistemas", "devops",
}


def expandir_cargo(cargo: str) -> list[str]:
    """Expande um cargo livre para o termo exato e semelhantes conhecidos."""
    cargo_limpo = " ".join(str(cargo or "").split())
    if not cargo_limpo:
        return []
    termos = [cargo_limpo]
    chave = normalizar(cargo_limpo)
    for semelhante in SINONIMOS_CARGO.get(chave, []):
        if normalizar(semelhante) not in {normalizar(t) for t in termos}:
            termos.append(semelhante)
    # Variação simples de gênero para cargos terminados em o/a.
    ultimo = chave.split()[-1] if chave.split() else ""
    if ultimo.endswith("o"):
        termos.append(cargo_limpo[:-1] + "a")
    elif ultimo.endswith("a"):
        termos.append(cargo_limpo[:-1] + "o")
    vistos = set()
    resultado = []
    for termo in termos:
        chave_termo = normalizar(termo)
        if chave_termo not in vistos:
            vistos.add(chave_termo)
            resultado.append(termo)
    return resultado


def criar_perfil_generico(
    cargo: str,
    *,
    cidade: str | None = None,
    experiencia_anos: float | None = None,
    contrato: str | None = None,
    evitar: Sequence[str] | None = None,
    habilidades: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Cria um perfil de busca para qualquer cargo digitado livremente."""
    termos = expandir_cargo(cargo)
    evitar_lista = list(evitar or [])
    for termo in TERMOS_EVITAR_PADRAO.get(normalizar(cargo), []):
        if termo not in evitar_lista:
            evitar_lista.append(termo)
    return {
        "generico": True,
        "cargo": cargo,
        "termos_busca": termos,
        "cidade": cidade or "",
        "experiencia_anos": experiencia_anos,
        "contrato": contrato or "",
        "evitar": evitar_lista,
        "habilidades": list(habilidades or []),
        "trilhas": {},
    }


def fontes_para_cargo(cargo: str, cidade: str | None = None) -> list[str]:
    """Escolhe fontes por tipo de cargo.

    Cargo presencial/local usa as fontes brasileiras (Gupy, Adzuna quando
    configurada e LinkedIn). Fontes internacionais de vagas remotas só
    entram para cargos técnicos/remotos, para não poluir a busca local com
    vagas tech de outro país.
    """
    texto = normalizar(cargo)
    if cidade and not any(termo in texto for termo in CARGOS_REMOTOS_TECNICOS):
        return ["gupy", "adzuna", "linkedin"]
    if any(termo in texto for termo in CARGOS_REMOTOS_TECNICOS):
        return list(BUSCADORES)
    return ["gupy", "adzuna", "linkedin"]


def _anos_experiencia_pedidos(descricao: str) -> int | None:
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
    return max(anos) if anos else None


def avaliar_aderencia_generica(
    vaga: Mapping[str, Any], perfil: Mapping[str, Any]
) -> dict[str, Any]:
    """Pontua uma vaga para um perfil genérico de cargo livre."""
    titulo = normalizar(vaga.get("title"))
    tags = normalizar(" ".join(vaga.get("tags") or []))
    descricao = normalizar(re.sub(r"<[^>]+>", " ", str(vaga.get("description") or "")))
    local = normalizar(vaga.get("candidate_required_location"))
    tipo = normalizar(vaga.get("job_type"))
    texto = f"{titulo} {tags} {descricao}"

    pontos = 0
    motivos: list[str] = []
    alertas: list[str] = []

    cargo = str(perfil.get("cargo") or "")
    if normalizar(cargo) and normalizar(cargo) in titulo:
        pontos += 40
        motivos.append("cargo exato no título")
    else:
        for termo in perfil.get("termos_busca") or []:
            if normalizar(termo) in titulo:
                pontos += 30
                motivos.append(f"cargo semelhante no título: {termo}")
                break
        else:
            # Palavras principais do cargo no título ainda contam, mas menos.
            tokens = [t for t in _tokens(cargo) if len(t) > 3]
            encontrados = [t for t in tokens if t in titulo]
            if encontrados:
                pontos += 8 * len(encontrados)
                motivos.append("palavra do cargo no título")
            else:
                pontos -= 40
                alertas.append("cargo não aparece no título")

    for habilidade in perfil.get("habilidades") or []:
        termo = normalizar(habilidade)
        if termo and termo in texto:
            pontos += 5
            motivos.append(f"{habilidade} na vaga")

    cidade = normalizar(perfil.get("cidade"))
    if cidade:
        if cidade in local:
            pontos += 30
            motivos.append(f"na cidade buscada: {perfil.get('cidade')}")
        elif "remoto" in local or "remote" in local or "worldwide" in local:
            pontos += 8
            motivos.append("remoto")
        elif "rio grande do sul" in local or ", rs" in local or local.endswith(" rs"):
            pontos += 5
            motivos.append("no Rio Grande do Sul")
            alertas.append(f"outra cidade: {vaga.get('candidate_required_location')}")
        elif local:
            pontos -= 20
            alertas.append(f"longe da cidade buscada: {vaga.get('candidate_required_location')}")

    experiencia = perfil.get("experiencia_anos")
    anos_pedidos = _anos_experiencia_pedidos(descricao)
    if "sem experiencia" in descricao or "nao exige experiencia" in descricao:
        pontos += 12
        motivos.append("não exige experiência")
    if anos_pedidos is not None and experiencia is not None:
        if anos_pedidos <= experiencia:
            pontos += 10
            motivos.append(f"experiência compatível: pede {anos_pedidos} ano(s)")
        else:
            pontos -= 15
            alertas.append(
                f"pede {anos_pedidos} ano(s) de experiência; perfil tem {experiencia:g}"
            )

    contrato = normalizar(perfil.get("contrato"))
    if contrato:
        equivalentes = {
            "clt": ["efetivo", "clt", "full_time", "full time"],
            "pj": ["pessoa juridica", "pj", "legal_entity"],
            "estagio": ["estagio", "internship"],
            "temporario": ["temporario", "temporary"],
        }
        aceitos = equivalentes.get(contrato, [contrato])
        if any(termo in tipo or termo in descricao for termo in aceitos):
            pontos += 10
            motivos.append(f"contrato compatível: {perfil.get('contrato')}")
        elif tipo:
            alertas.append(f"tipo informado: {vaga.get('job_type')}")

    for termo_evitar in perfil.get("evitar") or []:
        termo = normalizar(termo_evitar)
        if termo and termo in titulo:
            pontos -= 35
            alertas.append(f"termo a evitar no título: {termo_evitar}")

    return {
        "pontos": pontos,
        "nivel": detectar_nivel(vaga),
        "motivos": motivos,
        "alertas": alertas,
        "trilha": cargo,
    }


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
        if any(
            re.search(rf"\b{re.escape(termo)}\b", texto) for termo in termos
        ):
            return rotulo
    return "Não informado"


def avaliar_aderencia(
    vaga: Mapping[str, Any],
    perfil: Mapping[str, Any],
    trilha: str | None = None,
) -> dict[str, Any]:
    """Pontua a aderência da vaga ao perfil, com motivos e alertas legíveis."""
    if perfil.get("generico"):
        return avaliar_aderencia_generica(vaga, perfil)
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


def _texto_html(fragmento: str) -> str:
    """Extrai texto legível de um fragmento HTML de cartão de vaga."""
    sem_tags = re.sub(r"<[^>]+>", " ", fragmento or "")
    return re.sub(r"\s+", " ", html.unescape(sem_tags)).strip()


def _campo_cartao(cartao: str, classe: str) -> str:
    achado = re.search(
        r'class="[^"]*' + re.escape(classe) + r'[^"]*"[^>]*>(.*?)</', cartao, re.S
    )
    return _texto_html(achado.group(1)) if achado else ""


def analisar_cartoes_linkedin(pagina: str) -> list[dict[str, Any]]:
    """Converte os cartões HTML da busca pública do LinkedIn no formato comum.

    O cartão de visitante traz título, empresa, local, data e link, mas não
    a descrição completa; a aderência é pontuada pelo título e pelo local.
    Links são limpos dos parâmetros de rastreamento da busca.
    """
    vagas = []
    for cartao in re.split(r'data-entity-urn="urn:li:jobPosting:', pagina)[1:]:
        titulo = _campo_cartao(cartao, "base-search-card__title")
        if not titulo:
            continue
        link_achado = re.search(
            r'href="(https://www\.linkedin\.com/jobs/view/[^"?]+)', cartao
        )
        data_achado = re.search(r'datetime="(\d{4}-\d{2}-\d{2})"', cartao)
        vagas.append(
            {
                "title": titulo,
                "company_name": _campo_cartao(cartao, "base-search-card__subtitle"),
                "category": "",
                "tags": [],
                "job_type": "",
                "publication_date": data_achado.group(1) if data_achado else "",
                "candidate_required_location": _campo_cartao(
                    cartao, "job-search-card__location"
                )
                or "Brasil",
                "salary": _campo_cartao(cartao, "job-search-card__salary-info"),
                "description": "",
                "url": html.unescape(link_achado.group(1)) if link_achado else "",
                "fonte": "LinkedIn",
            }
        )
    return vagas


def buscar_linkedin(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta a busca pública de vagas do LinkedIn, sem login.

    Uma única requisição por termo, restrita ao Brasil. Se o LinkedIn
    responder 403 ou 429, o erro sobe para ``buscar_vagas`` registrar e as
    outras fontes continuam; nada tenta contornar o bloqueio.
    """
    cliente = sessao or requests.Session()
    resposta = cliente.get(
        FONTES["linkedin"],
        params={
            "keywords": termo,
            "location": "Brasil",
            "geoId": LINKEDIN_GEO_BRASIL,
            "start": 0,
        },
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            ),
            "Accept-Language": "pt-BR,pt;q=0.9",
        },
        timeout=timeout,
    )
    resposta.raise_for_status()
    return analisar_cartoes_linkedin(resposta.text)


def _lista_texto(valor: Any) -> list[str]:
    """Normaliza campo que pode vir como texto, lista de textos ou objetos."""
    if isinstance(valor, str):
        return [valor] if valor.strip() else []
    if isinstance(valor, (list, tuple)):
        resultado = []
        for item in valor:
            if isinstance(item, Mapping):
                texto = item.get("name") or item.get("label") or item.get("title") or ""
            else:
                texto = str(item or "")
            if texto.strip():
                resultado.append(texto.strip())
        return resultado
    return []


def _salario_texto(minimo: Any, maximo: Any, moeda: Any = "", periodo: Any = "") -> str:
    if not minimo and not maximo:
        return ""
    faixa = "-".join(str(v) for v in (minimo, maximo) if v not in (None, ""))
    return " ".join(str(x) for x in (moeda, faixa, periodo) if x).strip()


def buscar_jobicy(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta a API pública da Jobicy e normaliza vagas remotas LATAM.

    A documentação permite uso comercial com crédito à Jobicy e link para
    a página original; ambos são preservados em ``fonte`` e ``url``. Uma
    requisição por termo, sem paginação agressiva: o feed cobre 7 dias e
    a coleta diária não precisa varrer todas as páginas.
    """
    cliente = sessao or requests.Session()
    params: dict[str, Any] = {
        "count": JOBICY_LIMITE_POR_TERMO,
        "geo": JOBICY_GEO,
        "order": "match",
    }
    if len(str(termo or "").strip()) >= 2:
        params["tag"] = termo
    dados = _get_json(cliente, FONTES["jobicy"], params, timeout)
    vagas = dados.get("jobs", []) if isinstance(dados, dict) else []
    normalizadas = []
    for vaga in vagas:
        if not isinstance(vaga, dict) or not vaga.get("jobTitle"):
            continue
        geo = str(vaga.get("jobGeo") or "").strip()
        if normalizar(geo) == "anywhere":
            local = "Worldwide"
        elif geo:
            local = f"Remote - {geo}"
        else:
            local = "Remote"
        nivel = str(vaga.get("jobLevel") or "").strip()
        tipos = _lista_texto(vaga.get("jobType"))
        if nivel and normalizar(nivel) != "any":
            tipos.append(nivel)
        normalizadas.append(
            {
                "title": vaga.get("jobTitle"),
                "company_name": vaga.get("companyName") or "",
                "category": ", ".join(_lista_texto(vaga.get("jobIndustry"))),
                "tags": _lista_texto(vaga.get("jobIndustry")),
                "job_type": ", ".join(tipos),
                "publication_date": str(vaga.get("pubDate") or "")[:10],
                "candidate_required_location": local,
                "salary": _salario_texto(
                    vaga.get("salaryMin"),
                    vaga.get("salaryMax"),
                    vaga.get("salaryCurrency"),
                    vaga.get("salaryPeriod"),
                ),
                "description": vaga.get("jobDescription") or vaga.get("jobExcerpt") or "",
                "url": vaga.get("url") or "",
                "fonte": "Jobicy",
            }
        )
    return normalizadas


def credenciais_adzuna() -> tuple[str, str]:
    """Lê as credenciais gratuitas da Adzuna do ambiente, sem expô-las."""
    return (
        os.environ.get("ADZUNA_APP_ID", "").strip(),
        os.environ.get("ADZUNA_APP_KEY", "").strip(),
    )


def buscar_adzuna(termo, *, sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Consulta a Adzuna Brasil, que cobre qualquer profissão.

    A fonte só funciona com ``ADZUNA_APP_ID`` e ``ADZUNA_APP_KEY`` no
    ambiente. A descrição retornada é um trecho curto, então a aderência
    usa título, categoria, local e esse trecho, sem inventar o restante.
    """
    app_id, app_key = credenciais_adzuna()
    if not app_id or not app_key:
        raise ValueError(
            "configure ADZUNA_APP_ID e ADZUNA_APP_KEY para usar a Adzuna"
        )
    cliente = sessao or requests.Session()
    dados = _get_json(
        cliente,
        FONTES["adzuna"],
        {
            "app_id": app_id,
            "app_key": app_key,
            "what": termo,
            "results_per_page": ADZUNA_LIMITE_POR_TERMO,
            "sort_by": "date",
            "max_days_old": 30,
            "content-type": "application/json",
        },
        timeout,
    )
    vagas = dados.get("results", []) if isinstance(dados, dict) else []
    normalizadas = []
    for vaga in vagas:
        if not isinstance(vaga, dict) or not vaga.get("title"):
            continue
        empresa = vaga.get("company") or {}
        local = vaga.get("location") or {}
        categoria = vaga.get("category") or {}
        salario = _salario_texto(
            vaga.get("salary_min"), vaga.get("salary_max"), "BRL", "ano"
        )
        if salario and vaga.get("salary_is_predicted"):
            salario = f"{salario} (estimado)"
        tipos = [
            str(vaga.get(campo) or "").replace("_", " ")
            for campo in ("contract_type", "contract_time")
            if vaga.get(campo)
        ]
        normalizadas.append(
            {
                "title": _texto_html(str(vaga.get("title") or "")),
                "company_name": empresa.get("display_name") or ""
                if isinstance(empresa, Mapping)
                else str(empresa),
                "category": categoria.get("label") or ""
                if isinstance(categoria, Mapping)
                else str(categoria),
                "tags": [],
                "job_type": ", ".join(tipos),
                "publication_date": str(vaga.get("created") or "")[:10],
                "candidate_required_location": local.get("display_name") or "Brasil"
                if isinstance(local, Mapping)
                else str(local or "Brasil"),
                "salary": salario,
                "description": vaga.get("description") or "",
                "url": vaga.get("redirect_url") or "",
                "fonte": "Adzuna",
            }
        )
    return normalizadas


def quadros_ats_configurados(quadros: Sequence[str] | None = None) -> list[str]:
    """Junta quadros ATS da CLI e do ambiente, sem duplicar."""
    configurados = list(quadros or [])
    configurados.extend(
        item.strip()
        for item in os.environ.get("COLETOR_QUADROS_ATS", "").split(",")
        if item.strip()
    )
    resultado = []
    for quadro in configurados:
        limpo = str(quadro).strip()
        if limpo and limpo not in resultado:
            resultado.append(limpo)
    return resultado


def _empresa_do_quadro(slug: str) -> str:
    return re.sub(r"[-_]+", " ", slug).strip().title()


def _normalizar_greenhouse(dados: Any, slug: str) -> list[dict[str, Any]]:
    vagas = dados.get("jobs", []) if isinstance(dados, dict) else []
    resultado = []
    for vaga in vagas:
        if not isinstance(vaga, dict) or not vaga.get("title"):
            continue
        local = vaga.get("location") or {}
        resultado.append(
            {
                "title": vaga.get("title"),
                "company_name": _empresa_do_quadro(slug),
                "category": ", ".join(_lista_texto(vaga.get("departments"))),
                "tags": _lista_texto(vaga.get("departments")),
                "job_type": "",
                "publication_date": str(
                    vaga.get("first_published") or vaga.get("updated_at") or ""
                )[:10],
                "candidate_required_location": local.get("name") or ""
                if isinstance(local, Mapping)
                else str(local),
                "salary": "",
                "description": html.unescape(str(vaga.get("content") or "")),
                "url": vaga.get("absolute_url") or "",
                "fonte": "Greenhouse",
            }
        )
    return resultado


def _normalizar_lever(dados: Any, slug: str) -> list[dict[str, Any]]:
    from datetime import datetime

    vagas = dados if isinstance(dados, list) else []
    resultado = []
    for vaga in vagas:
        if not isinstance(vaga, dict) or not vaga.get("text"):
            continue
        categorias = vaga.get("categories") or {}
        data = ""
        if vaga.get("createdAt"):
            try:
                data = (
                    datetime.fromtimestamp(int(vaga["createdAt"]) / 1000, tz=UTC)
                    .date()
                    .isoformat()
                )
            except (TypeError, ValueError, OSError):
                data = ""
        descricao = str(vaga.get("descriptionPlain") or vaga.get("description") or "")
        for lista in vaga.get("lists") or []:
            if isinstance(lista, Mapping):
                descricao += " " + _texto_html(str(lista.get("content") or ""))
        salario = vaga.get("salaryRange") or {}
        resultado.append(
            {
                "title": vaga.get("text"),
                "company_name": _empresa_do_quadro(slug),
                "category": categorias.get("team") or categorias.get("department") or "",
                "tags": _lista_texto(
                    [categorias.get("team"), categorias.get("department")]
                ),
                "job_type": " ".join(
                    str(x)
                    for x in (
                        categorias.get("commitment"),
                        vaga.get("workplaceType"),
                    )
                    if x
                ),
                "publication_date": data,
                "candidate_required_location": categorias.get("location") or "",
                "salary": _salario_texto(
                    salario.get("min"), salario.get("max"), salario.get("currency")
                )
                if isinstance(salario, Mapping)
                else "",
                "description": descricao,
                "url": vaga.get("hostedUrl") or vaga.get("applyUrl") or "",
                "fonte": "Lever",
            }
        )
    return resultado


def _normalizar_ashby(dados: Any, slug: str) -> list[dict[str, Any]]:
    vagas = dados.get("jobs", []) if isinstance(dados, dict) else []
    resultado = []
    for vaga in vagas:
        if not isinstance(vaga, dict) or not vaga.get("title"):
            continue
        if vaga.get("isListed") is False:
            continue
        locais = _lista_texto([vaga.get("location")])
        locais.extend(_lista_texto(vaga.get("secondaryLocations")))
        modelo = str(vaga.get("workplaceType") or "")
        local = "; ".join(locais)
        if modelo and normalizar(modelo) not in normalizar(local):
            local = f"{local} ({modelo})" if local else modelo
        compensacao = vaga.get("compensation") or {}
        salario = ""
        if isinstance(compensacao, Mapping):
            salario = str(
                compensacao.get("scrapeableCompensationSalarySummary")
                or compensacao.get("compensationTierSummary")
                or ""
            )
        resultado.append(
            {
                "title": vaga.get("title"),
                "company_name": _empresa_do_quadro(slug),
                "category": vaga.get("department") or vaga.get("team") or "",
                "tags": _lista_texto([vaga.get("department"), vaga.get("team")]),
                "job_type": " ".join(
                    str(x)
                    for x in (vaga.get("employmentType"), modelo)
                    if x
                ),
                "publication_date": str(vaga.get("publishedAt") or "")[:10],
                "candidate_required_location": local,
                "salary": salario,
                "description": vaga.get("descriptionHtml")
                or vaga.get("descriptionPlain")
                or "",
                "url": vaga.get("jobUrl") or vaga.get("applyUrl") or "",
                "fonte": "Ashby",
            }
        )
    return resultado


def _buscar_quadros_ats(
    quadros: Sequence[str] | None = None,
    *,
    sessao=None,
    timeout=TIMEOUT_SEGUNDOS,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lê quadros públicos configurados, um pedido por empresa.

    Greenhouse, Lever e Ashby não têm busca global: cada quadro é a página
    de carreiras de uma empresa. Em 403/429 paramos os quadros restantes
    sem tentar contornar; outros erros afetam só aquele quadro.
    """
    cliente = sessao or requests.Session()
    vagas: list[dict[str, Any]] = []
    erros: list[str] = []
    for quadro in quadros_ats_configurados(quadros):
        sistema, separador, slug = quadro.partition(":")
        sistema = normalizar(sistema)
        slug = slug.strip()
        if not separador or sistema not in SISTEMAS_ATS or not slug:
            erros.append(
                f"ats: quadro inválido {quadro!r}; use greenhouse:empresa, "
                "lever:empresa ou ashby:empresa"
            )
            continue
        if sistema == "greenhouse":
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
            params: dict[str, Any] = {}
            normalizar_quadro = _normalizar_greenhouse
        elif sistema == "lever":
            url = f"https://api.lever.co/v0/postings/{slug}"
            params = {"mode": "json"}
            normalizar_quadro = _normalizar_lever
        else:
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
            params = {"includeCompensation": "true"}
            normalizar_quadro = _normalizar_ashby
        try:
            dados = _get_json(cliente, url, params, timeout)
        except requests.exceptions.Timeout:
            erros.append(f"ats/{quadro}: demorou demais para responder")
            continue
        except requests.exceptions.RequestException as erro:
            erros.append(f"ats/{quadro}: {erro}")
            resposta = getattr(erro, "response", None)
            status = getattr(resposta, "status_code", None)
            if status in {403, 429} or "403" in str(erro) or "429" in str(erro):
                break
            continue
        except ValueError:
            erros.append(f"ats/{quadro}: resposta inválida")
            continue
        vagas.extend(normalizar_quadro(dados, slug))
    return vagas, erros


def buscar_ats(termo="", *, sessao=None, timeout=TIMEOUT_SEGUNDOS, quadros=None):
    """Consulta os quadros ATS configurados; o termo filtra depois."""
    configurados = quadros_ats_configurados(quadros)
    if not configurados:
        raise ValueError(
            "configure --quadro-ats sistema:empresa ou COLETOR_QUADROS_ATS"
        )
    vagas, erros = _buscar_quadros_ats(
        configurados, sessao=sessao, timeout=timeout
    )
    if erros and not vagas:
        raise ValueError("; ".join(erros))
    return vagas


BUSCADORES = {
    "remotive": buscar_remotive,
    "himalayas": buscar_himalayas,
    "remoteok": buscar_remoteok,
    "gupy": buscar_gupy,
    "jobicy": buscar_jobicy,
    "adzuna": buscar_adzuna,
    "ats": buscar_ats,
    "linkedin": buscar_linkedin,
}


def linkedin_desligado(sem_linkedin: bool = False) -> bool:
    """A fonte LinkedIn pode ser desligada por flag ou variável de ambiente."""
    return sem_linkedin or os.environ.get("COLETOR_SEM_LINKEDIN") == "1"


def fontes_desligadas(
    sem_linkedin: bool = False, sem_fontes: Sequence[str] | None = None
) -> set[str]:
    """Fontes desligadas por flag ou ambiente, incluindo o atalho LinkedIn."""
    desligadas = {normalizar(nome) for nome in (sem_fontes or []) if nome}
    desligadas.update(
        normalizar(nome)
        for nome in os.environ.get("COLETOR_SEM_FONTES", "").split(",")
        if nome.strip()
    )
    if linkedin_desligado(sem_linkedin):
        desligadas.add("linkedin")
    return desligadas


def _erro_sem_credenciais(erro: Exception) -> str:
    """Remove credenciais que uma exceção HTTP possa trazer na URL."""
    texto = str(erro)
    for segredo in credenciais_adzuna():
        if segredo:
            texto = texto.replace(segredo, "[oculto]")
    return texto


def buscar_vagas(
    termo,
    *,
    fonte="todas",
    sessao=None,
    timeout=TIMEOUT_SEGUNDOS,
    sem_linkedin=False,
    sem_fontes: Sequence[str] | None = None,
    quadros_ats: Sequence[str] | None = None,
    pular_sem_configuracao: bool = False,
):
    """Busca nas fontes escolhidas; uma fonte fora do ar não derruba as outras.

    Devolve (vagas, erros), onde erros é uma lista de mensagens por fonte.
    Na coleta completa, Adzuna sem credenciais e ATS sem quadros são
    pulados em silêncio; pedir uma dessas fontes explicitamente sem a
    configuração devolve um erro claro.
    """
    explicita = fonte != "todas"
    nomes = (
        list(BUSCADORES)
        if fonte == "todas"
        else ([fonte] if isinstance(fonte, str) else list(fonte))
    )
    desligadas = fontes_desligadas(sem_linkedin, sem_fontes)
    nomes = [nome for nome in nomes if nome not in desligadas]
    if not explicita or pular_sem_configuracao:
        if not all(credenciais_adzuna()):
            nomes = [nome for nome in nomes if nome != "adzuna"]
        if not quadros_ats_configurados(quadros_ats):
            nomes = [nome for nome in nomes if nome != "ats"]
    cliente = sessao or requests.Session()
    vagas, erros = [], []
    for nome in nomes:
        try:
            if nome == "ats":
                encontradas, falhas = _buscar_quadros_ats(
                    quadros_ats, sessao=cliente, timeout=timeout
                )
                if not quadros_ats_configurados(quadros_ats):
                    raise ValueError(
                        "configure --quadro-ats sistema:empresa ou "
                        "COLETOR_QUADROS_ATS"
                    )
                vagas.extend(encontradas)
                erros.extend(falhas)
            else:
                vagas.extend(BUSCADORES[nome](termo, sessao=cliente, timeout=timeout))
        except requests.exceptions.Timeout:
            erros.append(f"{nome}: demorou demais para responder")
        except requests.exceptions.RequestException as erro:
            erros.append(f"{nome}: {_erro_sem_credenciais(erro)}")
        except ValueError as erro:
            mensagem = _erro_sem_credenciais(erro)
            erros.append(f"{nome}: {mensagem or 'resposta inválida'}")
    return vagas, erros


def buscar_varios_termos(
    termos,
    *,
    fonte="todas",
    sessao=None,
    timeout=TIMEOUT_SEGUNDOS,
    sem_linkedin=False,
    sem_fontes: Sequence[str] | None = None,
    quadros_ats: Sequence[str] | None = None,
    pausa_linkedin=LINKEDIN_PAUSA_SEGUNDOS,
):
    """Busca vários termos juntando tudo sem duplicar.

    Fontes sem busca no servidor (Remote OK e quadros ATS) são consultadas
    uma vez só. O LinkedIn limita a taxa com agressividade, então entra no
    máximo nos primeiros termos da coleta, com pausa entre consultas, e
    para no primeiro bloqueio (403/429) sem tentar de novo.
    """
    cliente = sessao or requests.Session()
    todas, erros = [], []
    vistos = set()

    def juntar(vagas):
        for vaga in vagas:
            chave = vaga.get("url") or vaga.get("title")
            if chave not in vistos:
                vistos.add(chave)
                todas.append(vaga)

    for termo in termos:
        fontes_termo = fonte
        if fonte == "todas":
            fontes_termo = [
                nome
                for nome in BUSCADORES
                if nome not in ("remoteok", "linkedin", "ats")
            ]
        elif fonte in ("linkedin", "remoteok", "ats"):
            fontes_termo = []
        elif isinstance(fonte, (list, tuple)):
            fontes_termo = [
                nome for nome in fonte if nome not in ("linkedin", "remoteok", "ats")
            ]
        if fontes_termo:
            vagas, falhas = buscar_vagas(
                termo,
                fonte=fontes_termo,
                sessao=cliente,
                timeout=timeout,
                sem_linkedin=sem_linkedin,
                sem_fontes=sem_fontes,
                quadros_ats=quadros_ats,
                pular_sem_configuracao=fonte != "adzuna",
            )
            erros.extend(falhas)
            juntar(vagas)
    desligadas = fontes_desligadas(sem_linkedin, sem_fontes)
    quer_remoteok = fonte in ("todas", "remoteok") or (
        isinstance(fonte, (list, tuple)) and "remoteok" in fonte
    )
    if quer_remoteok and "remoteok" not in desligadas:
        vagas, falhas = buscar_vagas(
            termos[0] if termos else "",
            fonte="remoteok",
            sessao=cliente,
            timeout=timeout,
            sem_fontes=sem_fontes,
        )
        erros.extend(falhas)
        juntar(vagas)
    quer_ats = fonte in ("todas", "ats") or (
        isinstance(fonte, (list, tuple)) and "ats" in fonte
    )
    if quer_ats and "ats" not in desligadas and (
        fonte != "todas" or quadros_ats_configurados(quadros_ats)
    ):
        vagas, falhas = buscar_vagas(
            termos[0] if termos else "",
            fonte="ats",
            sessao=cliente,
            timeout=timeout,
            sem_fontes=sem_fontes,
            quadros_ats=quadros_ats,
        )
        erros.extend(falhas)
        juntar(vagas)
    quer_linkedin = fonte in ("todas", "linkedin") or (
        isinstance(fonte, (list, tuple)) and "linkedin" in fonte
    )
    if quer_linkedin and "linkedin" not in desligadas:
        for indice, termo in enumerate(termos[:LINKEDIN_MAX_TERMOS_POR_COLETA]):
            if indice and pausa_linkedin:
                time.sleep(pausa_linkedin)
            vagas, falhas = buscar_vagas(
                termo,
                fonte="linkedin",
                sessao=cliente,
                timeout=timeout,
                sem_fontes=sem_fontes,
            )
            erros.extend(falhas)
            juntar(vagas)
            if any("429" in falha or "403" in falha for falha in falhas):
                break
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



def canal_de_envio(vaga: Mapping[str, Any]) -> str:
    """Identifica como a candidatura pode ser enviada, sem prometer automação."""
    link = str(vaga.get("Link") or "")
    fonte = normalizar(vaga.get("Fonte"))
    if link.startswith("mailto:") or "@" in link and "://" not in link:
        return "email"
    if "gupy" in fonte or "gupy.io" in link:
        return "formulario_gupy"
    if "linkedin" in fonte or "linkedin.com" in link:
        return "formulario_linkedin"
    return "formulario_externo"


def preparar_envios(
    vagas: Sequence[Mapping[str, Any]],
    *,
    curriculo: str | Path,
    autorizado: bool,
    aderencia_minima: int = 60,
    max_envios: int = 5,
) -> list[dict[str, Any]]:
    """Monta a fila de envios autorizados pela pessoa.

    Só entra vaga acima da aderência mínima e até o limite definido. Nada é
    marcado como enviado aqui: o envio real depende do canal da vaga (e-mail
    ou formulário da empresa, que pode pedir login e respostas pessoais) e só
    vira "aplicado" depois da confirmação do envio.
    """
    if not autorizado:
        return []
    caminho = Path(curriculo)
    if not caminho.exists():
        raise FileNotFoundError(f"Currículo não encontrado: {caminho}")
    if caminho.suffix.lower() not in {".pdf", ".doc", ".docx"}:
        raise ValueError("Currículo deve ser PDF, DOC ou DOCX.")
    fila = []
    for vaga in vagas:
        aderencia = vaga.get("Aderência")
        if not isinstance(aderencia, int) or aderencia < aderencia_minima:
            continue
        if vaga.get("Status") in {"aplicado", "entrevista", "resposta", "descartado"}:
            continue
        fila.append(
            {
                "titulo": vaga.get("Título", ""),
                "empresa": vaga.get("Empresa", ""),
                "localizacao": vaga.get("Localização", ""),
                "aderencia": aderencia,
                "link": vaga.get("Link", ""),
                "fonte": vaga.get("Fonte", ""),
                "canal": canal_de_envio(vaga),
                "curriculo": str(caminho),
                "autorizado_em": date.today().isoformat(),
                "status": "autorizado_envio",
            }
        )
        if len(fila) >= max_envios:
            break
    return fila


def salvar_fila_envios(fila: Sequence[Mapping[str, Any]], caminho: str | Path) -> Path:
    destino = Path(caminho)
    destino.write_text(
        json.dumps(list(fila), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return destino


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
        "--cargo",
        help='cargo livre para qualquer nicho, ex.: "auxiliar de limpeza" ou "médico"',
    )
    parser.add_argument("--cidade", help='cidade buscada no perfil genérico, ex.: "Porto Alegre"')
    parser.add_argument(
        "--experiencia-anos",
        type=float,
        help="anos de experiência da pessoa no perfil genérico (0 = sem experiência)",
    )
    parser.add_argument(
        "--contrato", help="contrato desejado no perfil genérico: CLT, PJ, estágio..."
    )
    parser.add_argument(
        "--evitar",
        action="append",
        default=[],
        metavar="TERMO",
        help="termo a evitar no título da vaga no perfil genérico (pode repetir)",
    )
    parser.add_argument(
        "--habilidade",
        action="append",
        default=[],
        metavar="TERMO",
        help="habilidade ou certificado do perfil genérico (pode repetir)",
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
        "--curriculo",
        help="arquivo do currículo (PDF/DOC/DOCX) para envio autorizado",
    )
    parser.add_argument(
        "--autorizo-envio",
        action="store_true",
        help="a pessoa autoriza o agente a enviar o currículo às vagas "
        "acima da aderência mínima de envio",
    )
    parser.add_argument(
        "--aderencia-envio-minima",
        type=int,
        default=60,
        help="aderência mínima para entrar na fila de envio autorizado (padrão: 60)",
    )
    parser.add_argument(
        "--max-envios",
        type=int,
        default=5,
        help="máximo de vagas na fila de envio por coleta (padrão: 5)",
    )
    parser.add_argument(
        "--fila-envios",
        default="fila_envios.json",
        help="arquivo JSON da fila de envios autorizados (padrão: fila_envios.json)",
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
        default=None,
        help="fonte das vagas (padrão: automática pelo cargo; trilhas usam todas)",
    )
    parser.add_argument(
        "--sem-linkedin",
        action="store_true",
        help="não consulta o LinkedIn nesta coleta (também vale "
        "COLETOR_SEM_LINKEDIN=1)",
    )
    parser.add_argument(
        "--sem-fonte",
        action="append",
        choices=list(FONTES),
        default=[],
        metavar="FONTE",
        help="desliga uma fonte nesta coleta; pode repetir "
        "(também vale COLETOR_SEM_FONTES=jobicy,adzuna)",
    )
    parser.add_argument(
        "--quadro-ats",
        action="append",
        default=[],
        metavar="SISTEMA:EMPRESA",
        help="quadro público de carreiras para acompanhar, ex.: "
        "lever:loadsmart, ashby:truelogic ou greenhouse:awin (pode repetir; "
        "também vale COLETOR_QUADROS_ATS)",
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
    if status and not args.termo and not args.perfil and not args.cargo:
        try:
            mudadas = atualizar_status(args.saida, status)
        except FileNotFoundError as erro:
            print(f"Erro: {erro}", file=sys.stderr)
            return 1
        print(f"{mudadas} candidatura(s) atualizada(s) em '{args.saida}'.")
        return 0

    trilhas = perfil.get("trilhas") or {}
    perfil_generico = None
    if args.cargo:
        perfil_generico = criar_perfil_generico(
            args.cargo,
            cidade=args.cidade,
            experiencia_anos=args.experiencia_anos,
            contrato=args.contrato,
            evitar=args.evitar,
            habilidades=args.habilidade,
        )
        perfil = perfil_generico
        termos = list(perfil_generico["termos_busca"])
    elif args.perfil == "todas":
        termos = [t for config in trilhas.values() for t in config.get("termos", [])]
    elif args.perfil:
        termos = list(trilhas.get(args.perfil, {}).get("termos", []))
    else:
        termos = [(args.termo or "python").strip() or "python"]
    if args.termo and args.perfil and not args.cargo:
        termos = [args.termo.strip()]

    fonte = args.fonte
    if fonte is None:
        fonte = fontes_para_cargo(args.cargo, args.cidade) if args.cargo else "todas"

    rotulo = (
        args.cargo
        if args.cargo
        else (
            "todas as trilhas"
            if args.perfil == "todas"
            else (trilhas.get(args.perfil, {}).get("rotulo") if args.perfil else None)
        )
    )
    print(f"A procurar vagas para: {rotulo or termos[0]}...")
    brutas, erros = buscar_varios_termos(
        termos,
        fonte=fonte,
        sem_linkedin=args.sem_linkedin,
        sem_fontes=args.sem_fonte,
        quadros_ats=args.quadro_ats,
    )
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
        aderencia_minima=(
            None
            if args.sem_filtro or not (args.perfil or args.cargo)
            else args.aderencia_minima
        ),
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

    if args.autorizo_envio:
        if not args.curriculo:
            print("Erro: --autorizo-envio precisa de --curriculo.", file=sys.stderr)
            return 1
        try:
            fila = preparar_envios(
                vagas,
                curriculo=args.curriculo,
                autorizado=True,
                aderencia_minima=args.aderencia_envio_minima,
                max_envios=args.max_envios,
            )
        except (FileNotFoundError, ValueError) as erro:
            print(f"Erro: {erro}", file=sys.stderr)
            return 1
        salvar_fila_envios(fila, args.fila_envios)
        print(
            f"Envio autorizado: {len(fila)} vaga(s) na fila '{args.fila_envios}' "
            f"(aderência mínima {args.aderencia_envio_minima}, máximo {args.max_envios})."
        )
        for item in fila:
            print(f"  → {item['titulo']} | {item['empresa']} | canal: {item['canal']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
