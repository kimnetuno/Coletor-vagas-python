# Coletor de Vagas Python

Script em Python que busca vagas remotas em três APIs públicas —
[Remotive](https://remotive.com), [Himalayas](https://himalayas.app) e
[Remote OK](https://remoteok.com) —, ordena os resultados por relevância para
o termo procurado, remove duplicadas e salva tudo em um arquivo CSV pronto
para abrir no Excel ou no Google Planilhas. Se uma fonte estiver fora do ar,
as outras continuam funcionando.

Projeto de estudo da minha transição para a área de tecnologia, com foco em
Python, automação e testes.

## O que ele faz

- Busca vagas remotas por cargo ou tecnologia (ex.: `python`, `frontend`, `qa`).
- Ordena por relevância: o termo no título vale mais que nas tags, na
  categoria e na descrição, então vagas genéricas não ocupam o topo da lista.
- Filtra por categoria e por localização aceita (vagas *Worldwide* sempre entram).
- Busca em três fontes ao mesmo tempo (ou em uma só, com `--fonte`) e registra
  a origem de cada vaga na coluna **Fonte** do CSV, com o link original.
- Remove vagas duplicadas pelo link.
- Salva em CSV com título, empresa, categoria, tipo, localização, data,
  salário (quando informado), tags, pontuação de relevância e link.
- Com `--historico`, mantém as vagas já salvas e adiciona apenas as novas,
  para acompanhar as buscas ao longo dos dias sem repetir resultados.
- Usa apenas a biblioteca padrão para o CSV, sem dependências pesadas.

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
python main.py python
```

Isso gera o arquivo `vagas_encontradas.csv` na pasta atual.

## Exemplos de uso

```bash
# 20 vagas de QA que aceitam pessoas no Brasil ou no mundo todo
python main.py qa --limite 20 --localizacao Brazil

# Só vagas da categoria de desenvolvimento de software
python main.py frontend --categoria "Software Development"

# Acumular resultados no mesmo CSV, sem duplicar
python main.py python --historico

# Ver tudo que a API devolver, apenas ordenado por relevância
python main.py dados --sem-filtro --limite 0

# Salvar em outro arquivo
python main.py automacao --saida vagas-automacao.csv

# Buscar em uma fonte só
python main.py python --fonte himalayas
```

Veja todas as opções com `python main.py --help`.

## Testes

A suíte usa apenas o `unittest` da biblioteca padrão e não acessa a rede
(a chamada à API é simulada nos testes):

```bash
python -m unittest discover -s tests -v
```

Os testes também rodam automaticamente no GitHub Actions a cada push e
pull request.

## Estrutura

```text
.
├── main.py                  # Coletor: busca, relevância, filtros e CSV
├── tests/
│   └── test_main.py         # Testes unitários (sem rede)
├── requirements.txt         # Dependência única: requests
└── .github/workflows/
    └── testes.yml           # CI: roda os testes a cada push/PR
```

## Limitações e próximos passos

- As fontes são focadas em trabalho remoto internacional; nem toda vaga
  aceita pessoas no Brasil, por isso o filtro `--localizacao Brazil` ajuda a
  separar o que serve. O Remotive, em especial, costuma ter poucas vagas
  ativas na API, e é por isso que o coletor combina três fontes.
- A pontuação de relevância é uma heurística simples de palavras, não um
  modelo de linguagem.
- Ideias futuras: filtrar por nível
  (júnior/pleno/sênior), exportar também em JSON e agendar a coleta para
  rodar sozinha todos os dias.

## Licença

Uso livre para estudo. Os dados das vagas pertencem ao Remotive e às empresas
anunciantes; respeite os termos de uso da API ao reutilizar este código.
