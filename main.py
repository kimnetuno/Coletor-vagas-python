"""Coletor de vagas remotas usando a API pública do Remotive.

Busca vagas por um termo, ordena os resultados por relevância, remove
duplicadas e salva o resultado em um arquivo CSV. A ordenação prioriza
vagas em que o termo aparece no título, nas tags ou na categoria, para
evitar que resultados genéricos ocupem o topo da lista.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import requests

FONTES = {
    "remotive": "https://remotive.com/api/remote-jobs",
    "himalayas": "https://himalayas.app/jobs/api/search",
    "remoteok": "https://remoteok.com/api",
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


def extrair_vaga(vaga: Mapping[str, Any], relevancia: int) -> dict[str, Any]:
    """Converte o JSON da API em uma linha pronta para o CSV."""
    data = str(vaga.get("publication_date") or "")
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
) -> list[dict[str, Any]]:
    """Filtra, remove duplicadas e ordena as vagas por relevância e data."""
    categoria_norm = normalizar(categoria)
    localizacao_norm = normalizar(localizacao)

    selecionadas: list[dict[str, Any]] = []
    vistos: set[str] = set()

    for vaga in vagas:
        if categoria_norm and categoria_norm not in normalizar(vaga.get("category")):
            continue
        if localizacao_norm:
            local = normalizar(vaga.get("candidate_required_location"))
            if localizacao_norm not in local and "worldwide" not in local:
                continue

        relevancia = pontuar_vaga(vaga, termo)
        if relevancia < relevancia_minima:
            continue

        chave = str(vaga.get("url") or vaga.get("id") or vaga.get("title") or "")
        if chave in vistos:
            continue
        vistos.add(chave)
        selecionadas.append(extrair_vaga(vaga, relevancia))

    selecionadas.sort(key=lambda v: (v["Relevância"], v["Data"]), reverse=True)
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
    from datetime import datetime, timezone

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
                data = datetime.fromtimestamp(
                    int(vaga["pubDate"]), tz=timezone.utc
                ).date().isoformat()
            except (TypeError, ValueError, OSError):
                data = ""
        salario = ""
        if vaga.get("minSalary") or vaga.get("maxSalary"):
            moeda = vaga.get("currency") or ""
            salario = f"{moeda} {vaga.get('minSalary') or ''}-{vaga.get('maxSalary') or ''}".strip()
        normalizadas.append({
            "title": vaga.get("title"),
            "company_name": vaga.get("companyName"),
            "category": ", ".join(vaga.get("parentCategories") or []),
            "tags": vaga.get("categories") or [],
            "job_type": vaga.get("employmentType") or "",
            "publication_date": data,
            "candidate_required_location": ", ".join(
                vaga.get("locationRestrictions") or []
            ) or "Worldwide",
            "salary": salario,
            "description": vaga.get("description") or vaga.get("excerpt") or "",
            "url": vaga.get("applicationLink") or vaga.get("guid") or "",
            "fonte": "Himalayas",
        })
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
        normalizadas.append({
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
        })
    return normalizadas


BUSCADORES = {
    "remotive": buscar_remotive,
    "himalayas": buscar_himalayas,
    "remoteok": buscar_remoteok,
}


def buscar_vagas(termo, *, fonte="todas", sessao=None, timeout=TIMEOUT_SEGUNDOS):
    """Busca nas fontes escolhidas; uma fonte fora do ar não derruba as outras.

    Devolve (vagas, erros), onde erros é uma lista de mensagens por fonte.
    """
    nomes = list(BUSCADORES) if fonte == "todas" else [fonte]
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


def salvar_csv(
    vagas: Sequence[Mapping[str, Any]],
    caminho: str | Path = SAIDA_PADRAO,
    *,
    historico: bool = False,
) -> int:
    """Salva as vagas em CSV. Com histórico, mantém as anteriores sem duplicar."""
    destino = Path(caminho)
    linhas: list[dict[str, Any]] = []
    links_vistos: set[str] = set()

    if historico and destino.exists():
        with destino.open(newline="", encoding="utf-8-sig") as arquivo:
            for linha in csv.DictReader(arquivo):
                link = linha.get("Link", "")
                if link and link not in links_vistos:
                    links_vistos.add(link)
                    linhas.append({campo: linha.get(campo, "") for campo in CAMPOS_CSV})

    novas = 0
    for vaga in vagas:
        link = str(vaga.get("Link") or "")
        if link and link in links_vistos:
            continue
        links_vistos.add(link)
        linhas.append({campo: vaga.get(campo, "") for campo in CAMPOS_CSV})
        novas += 1

    with destino.open("w", newline="", encoding="utf-8-sig") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=CAMPOS_CSV)
        escritor.writeheader()
        escritor.writerows(linhas)

    return novas


def exibir(vagas: Sequence[Mapping[str, Any]]) -> None:
    for vaga in vagas:
        print(f"- {vaga['Título']} | {vaga['Empresa']} | {vaga['Localização']} | {vaga['Fonte']}")
        print(f"  {vaga['Link']}")


def montar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Busca vagas remotas no Remotive e salva as mais relevantes em CSV."
    )
    parser.add_argument(
        "termo",
        nargs="?",
        default="python",
        help="cargo ou tecnologia procurada (padrão: python)",
    )
    parser.add_argument(
        "--limite",
        type=int,
        default=10,
        help="quantidade máxima de vagas salvas (0 = todas; padrão: 10)",
    )
    parser.add_argument(
        "--categoria",
        help='filtra pela categoria do Remotive, ex.: "Software Development"',
    )
    parser.add_argument(
        "--localizacao",
        help='filtra pela localização aceita, ex.: "Brazil", "LATAM" ou "Americas" '
        "(vagas Worldwide sempre entram)",
    )
    parser.add_argument(
        "--saida",
        default=SAIDA_PADRAO,
        help=f"arquivo CSV de saída (padrão: {SAIDA_PADRAO})",
    )
    parser.add_argument(
        "--historico",
        action="store_true",
        help="mantém as vagas já salvas no CSV e adiciona apenas as novas",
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
        help="não descarta vagas de baixa relevância (apenas ordena)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = montar_parser().parse_args(argv)
    termo = args.termo.strip() or "python"

    print(f"A procurar vagas para: '{termo}'...")
    brutas, erros = buscar_vagas(termo, fonte=args.fonte)
    for erro in erros:
        print(f"Aviso: fonte indisponível ({erro}).", file=sys.stderr)
    if not brutas and erros:
        print("Erro: nenhuma fonte respondeu. Tente de novo mais tarde.", file=sys.stderr)
        return 1

    vagas = filtrar_e_ordenar(
        brutas,
        termo,
        limite=args.limite,
        categoria=args.categoria,
        localizacao=args.localizacao,
        relevancia_minima=0 if args.sem_filtro else 1,
    )

    if not vagas:
        print(
            f"Nenhuma vaga relevante encontrada para '{termo}' "
            f"({len(brutas)} resultados brutos das fontes)."
        )
        print("Dica: tente outro termo ou use --sem-filtro para ver tudo.")
        return 0

    print(f"Total de vagas relevantes: {len(vagas)} (de {len(brutas)} resultados das fontes)\n")
    exibir(vagas)

    novas = salvar_csv(vagas, args.saida, historico=args.historico)
    if args.historico:
        print(f"\n{novas} vaga(s) nova(s) adicionada(s) a '{args.saida}'.")
    else:
        print(f"\nOs dados foram guardados com sucesso no ficheiro '{args.saida}'!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
