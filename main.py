import requests
import pandas as pd

def procurar_vagas(termo_pesquisa="python"):
    print(f"A procurar vagas para: '{termo_pesquisa}'...")
    
    # Endpoint da API pública do Remotive
    url = f"https://remotive.com/api/remote-jobs?search={termo_pesquisa}"
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
    }
    
    try:
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        
        dados = response.json()
        vagas = dados.get('jobs', [])
        
        if not vagas:
            print("Nenhuma vaga encontrada para este termo.")
            return
            
        print(f"Total de vagas encontradas: {len(vagas)}\n")
        
        lista_vagas = []
        
        for vaga in vagas[:10]:  # Limitado às 10 primeiras para teste
            info_vaga = {
                "Título": vaga.get("title"),
                "Empresa": vaga.get("company_name"),
                "Categoria": vaga.get("category"),
                "Localização": vaga.get("candidate_required_location"),
                "Data": vaga.get("publication_date")[:10] if vaga.get("publication_date") else "N/A",
                "Link": vaga.get("url")
            }
            lista_vagas.append(info_vaga)
            
        # Converte em DataFrame do Pandas para organizar os dados
        df = pd.DataFrame(lista_vagas)
        
        # Exibe no terminal
        print(df[["Título", "Empresa", "Localização"]].to_string(index=False))
        
        # Guarda o resultado num ficheiro CSV
        df.to_csv("vagas_encontradas.csv", index=False, encoding="utf-8-sig")
        print("\nOs dados foram guardados com sucesso no ficheiro 'vagas_encontradas.csv'!")
        
    except requests.exceptions.RequestException as e:
        print(f"Erro ao ligar ao serviço: {e}")

if __name__ == "__main__":
    termo = input("Digita o cargo ou tecnologia que procuras (ex: python, frontend, data): ")
    if not termo.strip():
        termo = "python"
    procurar_vagas(termo)
    