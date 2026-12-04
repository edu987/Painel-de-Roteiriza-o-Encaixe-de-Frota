import sqlite3
import os
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frota_operacional.db")
DIAS_CHAVES = ["seg", "ter", "qua", "qui", "sex", "sab", "dom"]

REGIOES_BASE = [
    ("Guarulhos", ["Bonsucesso", "Água Chata", "Pimentas", "Cumbica", "Presidente Dutra", "Centro", "Maia", "Macedo", "Vila Galvão", "Taboão"]),
    ("São Paulo", ["Tatuapé", "Carrão", "Penha", "Cangaíba", "Santana", "Tucuruvi", "Mooca", "Belém", "Itaquera", "Artur Alvim", "Vila Maria", "Vila Guilherme"]),
    ("Arujá", ["Centro", "Jordanópolis", "Mirante", "Barreto"]),
    ("Mogi das Cruzes", ["Brás Cubas", "César de Souza", "Centro", "Jundiapeba"]),
    ("Itaquaquecetuba", ["Centro", "Monte Belo", "Caiuby", "Jardim Odete"]),
]

NOMES_EXEMPLO = [
    "Carlos Eduardo Silva", "Marcos Vinicius Oliveira", "Fernanda Costa Souza", "Rafael Almeida Santos",
    "Juliana Pereira Lima", "Roberto Mendes Rocha", "Anderson Ferreira Dias", "Patrícia Gomes Martins",
    "Lucas Henrique Barbosa", "Tiago Nascimento Ribeiro", "Camila Rodrigues Alves", "Diego Moreira Castro",
    "Bruno César Carvalho", "Amanda Cristina Teixeira", "Rodrigo Augusto Cardoso", "Vanessa Lopes Correia",
    "Felipe Gabriel Monteiro", "Renata Soares Freitas", "Gustavo Henrique Nunes", "Tatiane Aparecida Araujo",
    "Leandro Batista Moura", "Mariana Silva Pinto", "Eduardo José Cavalcanti", "Larissa Fernandes Machado",
    "Alexandre Magno Farias", "Beatriz Helena Ramos", "Marcelo Antônio Neves", "Priscila Duarte Vieira",
    "Fabiano Souza Borges", "Aline Regina Guimarães", "Wellington Cruz Santana", "Daniela Cunha Rezende",
    "Renan Costa Peixoto", "Natália Moraes Siqueira", "Vinícius Rocha Campos", "Sabrina Martins Coelho",
    "Jeferson Alves Batista", "Érica Souza Tavares", "Maurício Lima Fonseca", "Monique Dias Barros"
]

ROTAS_EXEMPLO = [
    ("A1", "Guarulhos", "Bonsucesso, Água Chata", 1140.0),
    ("A2", "São Paulo", "Tatuapé, Carrão", 960.0),
    ("A3", "Guarulhos", "Centro, Maia, Macedo", 630.0),
    ("B1", "São Paulo", "Santana, Tucuruvi", 890.0),
    ("B2", "Guarulhos", "Cumbica, Presidente Dutra", 550.0),
    ("B3", "São Paulo", "Mooca, Belém", 480.0),
    ("C1", "Arujá", "Centro, Jordanópolis", 1050.0),
    ("C2", "Guarulhos", "Vila Galvão, Taboão", 710.0),
    ("C3", "São Paulo", "Itaquera, Artur Alvim", 690.0),
    ("D1", "São Paulo", "Vila Maria, Vila Guilherme", 845.0),
    ("D2", "São Paulo", "Penha, Cangaíba", 590.0),
    ("D3", "Guarulhos", "Pimentas, Bonsucesso", 820.0),
    ("E1", "Mogi das Cruzes", "Brás Cubas, Centro", 910.0),
    ("E2", "Itaquaquecetuba", "Centro, Monte Belo", 640.0),
]


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _agenda_padrao_tupla(index):
    agenda = {d: "ATIVO" for d in DIAS_CHAVES}
    dia_folga_mot = DIAS_CHAVES[(index * 3 + 6) % 7]
    agenda[dia_folga_mot] = "FOLGA_MOT"

    if index % 2 == 0:
        dia_folga_hub = DIAS_CHAVES[(index * 2 + 1) % 7]
        if dia_folga_hub != dia_folga_mot:
            agenda[dia_folga_hub] = "FOLGA_HUB"

    return tuple(agenda[d] for d in DIAS_CHAVES)


def popular_frota_sintetica(cur, quantidade=40, limpar_antes=False):
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if limpar_antes:
        cur.execute("UPDATE rotas_romaneio SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'")
        cur.execute("DELETE FROM escala_folgas")
        cur.execute("DELETE FROM motoristas")

    for i in range(quantidade):
        nome_base = NOMES_EXEMPLO[i % len(NOMES_EXEMPLO)]
        sufixo = f" {i // len(NOMES_EXEMPLO) + 1}" if i >= len(NOMES_EXEMPLO) else ""
        nome = (nome_base[0].upper() + nome_base[1:]) + sufixo

        is_util = (i % 5 in (0, 1))
        carro = "Utilitário" if is_util else "Passeio"

        cidade, bairros = REGIOES_BASE[i % len(REGIOES_BASE)]
        b1 = bairros[i % len(bairros)]
        b2 = bairros[(i + 2) % len(bairros)]
        regioes = f"{cidade} - {b1}, {b2}"

        fidelizado = 1 if (i % 3 == 0) else 0
        mid = f"DRV-{1001 + i}"
        escala = _agenda_padrao_tupla(i)

        cur.execute("""
            INSERT OR REPLACE INTO motoristas (id, nome_completo, cidades_bairros, carro, fidelizado, meta_folgas, ativo, atualizado_em)
            VALUES (?, ?, ?, ?, ?, 2, 1, ?)
        """, (mid, nome, regioes, carro, fidelizado, agora))

        cur.execute("""
            INSERT OR REPLACE INTO escala_folgas (motorista_id, seg, ter, qua, qui, sex, sab, dom)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (mid, *escala))


def popular_rotas_sinteticas(cur, limpar_antes=False):
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if limpar_antes:
        cur.execute("DELETE FROM rotas_romaneio")

    for dia in DIAS_CHAVES:
        for at, cidade, bairros, litragem in ROTAS_EXEMPLO:
            vol = 1 if litragem > 800 else 0
            cur.execute("""
                INSERT INTO rotas_romaneio (dia_semana, at, cidade, bairros, litragem, volumoso, nivel_match, status_alocacao, criado_em)
                VALUES (?, ?, ?, ?, ?, ?, 'Pendente', 'PENDENTE', ?)
            """, (dia, at, cidade, bairros, litragem, vol, agora))


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS motoristas (
            id TEXT PRIMARY KEY,
            nome_completo TEXT NOT NULL,
            cidades_bairros TEXT NOT NULL,
            carro TEXT NOT NULL,
            fidelizado INTEGER DEFAULT 0,
            meta_folgas INTEGER DEFAULT 2,
            ativo INTEGER DEFAULT 1,
            atualizado_em TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS escala_folgas (
            motorista_id TEXT PRIMARY KEY,
            seg TEXT DEFAULT 'ATIVO',
            ter TEXT DEFAULT 'ATIVO',
            qua TEXT DEFAULT 'ATIVO',
            qui TEXT DEFAULT 'ATIVO',
            sex TEXT DEFAULT 'ATIVO',
            sab TEXT DEFAULT 'ATIVO',
            dom TEXT DEFAULT 'ATIVO',
            FOREIGN KEY (motorista_id) REFERENCES motoristas(id) ON DELETE CASCADE
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS rotas_romaneio (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dia_semana TEXT NOT NULL,
            at TEXT NOT NULL,
            cidade TEXT NOT NULL,
            bairros TEXT NOT NULL,
            litragem REAL NOT NULL,
            volumoso INTEGER DEFAULT 0,
            motorista_id TEXT,
            nivel_match TEXT DEFAULT 'Pendente',
            status_alocacao TEXT DEFAULT 'PENDENTE',
            criado_em TEXT,
            FOREIGN KEY (motorista_id) REFERENCES motoristas(id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS configuracoes (
            chave TEXT PRIMARY KEY,
            valor TEXT
        )
    """)

    cur.execute("INSERT OR IGNORE INTO configuracoes (chave, valor) VALUES ('limite_volumoso', '800')")
    cur.execute("INSERT OR IGNORE INTO configuracoes (chave, valor) VALUES ('cobertura_minima_utilitario', '65')")

    cur.execute("SELECT COUNT(*) FROM motoristas")
    if cur.fetchone()[0] == 0:
        popular_frota_sintetica(cur, quantidade=40, limpar_antes=False)

    cur.execute("SELECT COUNT(*) FROM rotas_romaneio")
    if cur.fetchone()[0] == 0:
        popular_rotas_sinteticas(cur, limpar_antes=False)

    conn.commit()
    conn.close()
