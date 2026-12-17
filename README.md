# Coletor de Vagas Python

Coletor de vagas em Python que busca em cinco fontes públicas —
[Gupy](https://portal.gupy.io) e [LinkedIn](https://www.linkedin.com/jobs)
(vagas brasileiras), [Remotive](https://remotive.com),
[Himalayas](https://himalayas.app) e [Remote OK](https://remoteok.com) — e ordena
os resultados pela **aderência ao perfil de quem está procurando**, não só pela
palavra-chave. Cada vaga recebe uma pontuação com os motivos ("React no título",
"nível júnior", "aceita Brasil") e os alertas ("nível sênior", "pede 5+ anos"),
e o resultado sai em CSV e em um dashboard HTML leve.

Projeto da minha transição para a área de tecnologia, unindo o que venho
estudando: frontend (React, Vite, HTML/CSS/JS), automação e testes em Python,
Git/GitHub e boas práticas de segurança.

## Como funciona a aderência

O arquivo [`perfil.json`](perfil.json) descreve o perfil: habilidades, níveis
desejados (júnior, trainee, estágio), localizações aceitas (remoto, Brasil,
região de Porto Alegre) e sinais de alerta (sênior, pleno, arquitetura,
Next.js, muitos anos de experiência). A pontuação soma habilidades encontradas
(título vale mais que tags, que valem mais que descrição), nível compatível e
localização aceita, e subtrai os alertas.

As trilhas prontas buscam vários termos de uma vez:

| Trilha | Comando | Foco |
|---|---|---|
| Frontend Júnior | `python main.py --perfil frontend-junior` | React, Vite, JS, HTML/CSS |
| Python e Automação | `python main.py --perfil python-automacao` | Python, APIs, testes |
| QA e Suporte | `python main.py --perfil qa-suporte` | Testes, QA, suporte técnico |
| Todas | `python main.py --perfil todas` | As três, cada vaga na melhor trilha |

## Perfil genérico: qualquer cargo

Além das trilhas de tecnologia, o coletor aceita um **cargo digitado
livremente**, como um campo de busca: a pessoa informa o cargo, a cidade, a
experiência e o contrato desejado, e o coletor expande o termo para
semelhantes conhecidos, escolhe as fontes pelo tipo de cargo e pontua cada
vaga com motivos e alertas.

```bash
# Auxiliar de limpeza em Porto Alegre, sem experiência, CLT
python main.py --cargo "auxiliar de limpeza" --cidade "Porto Alegre" \
  --experiencia-anos 0 --contrato CLT --dashboard

# Cozinheira em São Leopoldo, 2 anos de experiência
python main.py --cargo cozinheira --cidade "São Leopoldo" --experiencia-anos 2

# Vendedor em Novo Hamburgo, evitando vagas de telemarketing
python main.py --cargo vendedor --cidade "Novo Hamburgo" \
  --experiencia-anos 1 --evitar telemarketing
```

Como a pontuação genérica funciona:

- **Cargo no título** é o sinal mais forte: termo exato vale mais que
  semelhante (limpeza → auxiliar de limpeza, serviços gerais, ASG...), e
  vaga sem o cargo no título é fortemente penalizada.
- **Cidade** pesa bastante: vaga na cidade buscada ganha bônus, vaga em
  outra cidade do RS ganha um pouco e vaga longe perde pontos com alerta.
- **Experiência**: vaga que não exige experiência ou pede até o que a pessoa
  tem ganha bônus; pedir mais gera alerta.
- **Contrato**: CLT, PJ, estágio e temporário são reconhecidos no tipo da
  vaga ou na descrição.
- **Termos a evitar** (`--evitar`) derrubam vagas com aquele termo no título;
  alguns já vêm prontos, como evitar "auxiliar" e "visitador" ao buscar
  médico.
- **Fontes por tipo de cargo**: cargo presencial/local busca nas fontes
  brasileiras (Gupy e LinkedIn), para não misturar vaga de limpeza com vaga
  tech remota internacional; cargo técnico/remoto usa as cinco fontes. Dá
  para forçar com `--fonte`.

Exemplos de perfis fictícios ficam em `perfis-exemplo/`.

## Envio de currículo com autorização

Quem usa o radar pode autorizar o agente a enviar o currículo por ela.
A autorização é explícita e limitada: só entram vagas acima da aderência
mínima de envio e até o máximo definido por coleta.

```bash
python main.py --cargo "auxiliar de limpeza" --cidade "Porto Alegre" \
  --curriculo curriculo.pdf --autorizo-envio \
  --aderencia-envio-minima 60 --max-envios 5
```

Isso gera `fila_envios.json` com as vagas autorizadas, o canal de cada uma
(e-mail, formulário da Gupy ou formulário externo), a data da autorização e
o status `autorizado_envio`. Nada é marcado como enviado antes da
confirmação: o envio real depende do canal da vaga — formulários podem pedir
login e respostas pessoais — e só depois de enviado o status vira `aplicado`
no acompanhamento de candidaturas. Sem `--autorizo-envio`, nenhuma fila é
criada e o coletor apenas mostra as vagas.

## O que ele faz

- Busca em cinco fontes ao mesmo tempo (ou em uma só, com `--fonte`); se uma
  cair, as outras continuam. A origem de cada vaga fica na coluna **Fonte**,
  sempre com o link original do anúncio.
- O LinkedIn entra pela busca pública de visitante, sem login e sem usar a
  conta de quem procura. Como ele limita a taxa com agressividade (responde
  429 rápido), a coleta consulta no máximo 3 termos por vez nessa fonte, com
  pausa entre consultas, e para no primeiro bloqueio sem tentar contornar.
  Dá para desligar com `--sem-linkedin` ou `COLETOR_SEM_LINKEDIN=1`. O cartão
  público não traz a descrição completa, então a aderência dessas vagas é
  pontuada pelo título e pelo local.
- Pontua relevância do termo e aderência ao perfil, com motivos e alertas.
- Filtra por categoria, localização e aderência mínima; remove duplicadas.
- Salva em CSV com título, empresa, tipo, localização, data, salário (quando
  informado), tags, pontuações, trilha, nível, status da candidatura e link.
- Com `--historico`, acumula coletas no mesmo CSV sem duplicar e preservando
  o status de cada candidatura; a saída destaca quantas vagas são novas.
- Com `--dashboard`, gera `vagas.html`: uma página leve, sem build e sem
  servidor, com filtros por busca, trilha, nível e status. É só abrir no
  navegador — pensada também para computador lento.
- Acompanhamento de candidaturas com `--status LINK=STATUS`
  (`interesse`, `aplicado`, `entrevista`, `resposta`, `descartado`).
- Usa apenas a biblioteca padrão para CSV e dashboard; a única dependência
  de execução é o `requests`.

## Como rodar

Requer Python 3.10 ou mais novo.

```bash
git clone https://github.com/kimnetuno/Coletor-vagas-python.git
cd Coletor-vagas-python
python -m venv .venv
```

Ative o ambiente virtual:

- Windows: `.venv\Scripts\activate`
- Linux/macOS: `source .venv/bin/activate`

Instale a dependência e rode:

```bash
pip install -r requirements.txt
python main.py --perfil todas --historico --dashboard
```

Isso gera `vagas_encontradas.csv` e `vagas.html` na pasta atual.

## Exemplos de uso

```bash
# Vagas de frontend júnior, acumulando no histórico e gerando o dashboard
python main.py --perfil frontend-junior --historico --dashboard

# Busca livre por um termo, só na Gupy (vagas brasileiras)
python main.py react --fonte gupy

# Só no LinkedIn, ou coleta completa sem ele
python main.py "frontend junior" --fonte linkedin
python main.py --perfil todas --sem-linkedin

# Só vagas que aceitam Brasil ou o mundo todo
python main.py python --localizacao Brazil

# Afrouxar a aderência mínima para ver mais resultados
python main.py --perfil qa-suporte --aderencia-minima 5

# Marcar uma candidatura como aplicada (sem coletar de novo)
python main.py --status "https://exemplo.com/vaga=aplicado"
```

Veja todas as opções com `python main.py --help`. Para adaptar ao seu perfil,
edite o `perfil.json` — habilidades, localizações, alertas e os termos de
cada trilha.

## Testes e qualidade

A suíte usa `pytest` e não acessa a rede (as chamadas às APIs são simuladas):

```bash
pip install -r requirements-dev.txt
python -m pytest --cov=main --cov-report=term-missing
ruff check main.py tests/
```

O workflow de integração contínua está em
[`.github/workflows/testes.yml`](.github/workflows/testes.yml) e roda lint e
testes com cobertura a cada push e pull request.

## Estrutura

```text
.
├── main.py                      # Coletor: fontes, aderência, CSV e dashboard
├── perfil.json                  # Perfil: habilidades, níveis, trilhas e alertas
├── perfis-exemplo/              # Perfis fictícios de cargos fora de tech
├── tests/
│   └── test_main.py             # Testes com pytest (sem rede)
├── pyproject.toml               # Configuração de pytest e Ruff
├── requirements.txt             # Dependência de execução: requests
├── requirements-dev.txt         # pytest, pytest-cov e Ruff
└── .github/workflows/
    └── testes.yml               # CI: lint + testes com cobertura
```

## Limitações e próximos passos

- As fontes internacionais têm poucas vagas júnior e nem toda vaga aceita
  pessoas no Brasil; a Gupy cobre melhor estágio, trainee e vagas locais,
  mas a busca dela olha principalmente o título do anúncio.
- O LinkedIn não tem API pública de vagas: a busca de visitante funciona,
  mas limita a taxa (429) já em consultas seguidas, por isso a fonte é
  conservadora e desligável. Alternativa futura, com autorização da pessoa:
  ler os alertas de vaga do LinkedIn que chegam por e-mail.
- A pontuação é uma heurística de palavras, não um modelo de linguagem:
  ela ajuda a priorizar a leitura, não substitui ler o anúncio.
- Ideias futuras: exportar em JSON, agendar a coleta diária, registrar a
  data de cada candidatura e analisar quais habilidades o mercado mais pede.

## Licença e fontes

Uso livre para estudo. Os dados das vagas pertencem às fontes (Gupy,
LinkedIn, Remotive, Himalayas e Remote OK) e às empresas anunciantes; o
coletor sempre
mantém o link original de cada vaga. Respeite os termos de uso de cada fonte
ao reutilizar este código e evite coletas excessivas.
