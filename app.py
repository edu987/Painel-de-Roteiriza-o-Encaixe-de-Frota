import os
import unicodedata
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file
import pandas as pd
from database import (
    init_db,
    get_connection,
    popular_frota_sintetica,
    popular_rotas_sinteticas,
    DIAS_CHAVES,
)

app = Flask(__name__)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXPORT_DIR = os.path.join(BASE_DIR, "dados_exportados")
os.makedirs(EXPORT_DIR, exist_ok=True)

init_db()


def normalizar_texto(texto):
    if texto is None:
        return ""
    s = str(texto).strip().lower()
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    return s


def classificar_veiculo(carro_str):
    norm = normalizar_texto(carro_str)
    termos = ["util", "fiorino", "van", "kangoo", "doblo", "kombi", "hr", "ducato", "master", "partner", "boxer", "caminhao", "vuc"]
    return "Utilitário" if any(t in norm for t in termos) else "Passeio"


def avaliar_compatibilidade_rota_mot(rota, mot, dia_semana, limite_volumoso=800.0):
    if not mot:
        return {"status": "pendente", "score": 0, "label": "Pendente"}
    if mot.get(dia_semana) != "ATIVO":
        return {"status": "folga", "score": -500, "label": "De Folga Hoje"}

    exige_util = float(rota["litragem"]) > limite_volumoso
    mot_util = classificar_veiculo(mot["carro"]) == "Utilitário"

    if exige_util and not mot_util:
        return {"status": "incompativel", "score": -200, "label": "Modal Incompatível"}

    cidade_norm = normalizar_texto(rota["cidade"])
    bairros_norm = [normalizar_texto(b) for b in str(rota["bairros"]).replace(";", ",").split(",") if len(normalizar_texto(b)) > 2]
    regiao_mot = normalizar_texto(mot["cidades_bairros"])

    bate_cidade = bool(cidade_norm and cidade_norm in regiao_mot)
    bate_bairro = any(b in regiao_mot for b in bairros_norm)
    bonus_fidel = 25 if mot["fidelizado"] else 0

    if bate_cidade and bate_bairro:
        return {"status": "exato", "score": 100 + bonus_fidel, "label": "Match Exato"}
    if bate_bairro:
        return {"status": "exato", "score": 90 + bonus_fidel, "label": "Match Bairro"}
    if bate_cidade:
        return {"status": "parcial", "score": 60 + bonus_fidel, "label": "Só Cidade"}
    return {"status": "fora_area", "score": 20 + (10 if mot["fidelizado"] else 0), "label": "Fora de Área"}


def auto_encaixar_dia(dia_semana="seg"):
    if dia_semana not in DIAS_CHAVES:
        dia_semana = "seg"

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT valor FROM configuracoes WHERE chave = 'limite_volumoso'")
    row_lim = cur.fetchone()
    limite_vol = float(row_lim["valor"]) if row_lim else 800.0

    cur.execute(f"""
        SELECT m.*, e.seg, e.ter, e.qua, e.qui, e.sex, e.sab, e.dom
        FROM motoristas m
        JOIN escala_folgas e ON m.id = e.motorista_id
        WHERE m.ativo = 1 AND e.{dia_semana} = 'ATIVO'
    """)
    ativos_hoje = [dict(r) for r in cur.fetchall()]

    cur.execute("""
        SELECT * FROM rotas_romaneio
        WHERE dia_semana = ?
    """, (dia_semana,))
    rotas = [dict(r) for r in cur.fetchall()]

    # Limpa alocacoes atuais do dia antes de auto-encaixar
    cur.execute("""
        UPDATE rotas_romaneio
        SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
        WHERE dia_semana = ?
    """, (dia_semana,))

    # Ordena rotas: volumosas (>800L) primeiro, depois maior litragem
    rotas_ordenadas = sorted(
        rotas,
        key=lambda r: (1 if float(r["litragem"]) > limite_vol else 0, float(r["litragem"])),
        reverse=True,
    )

    alocados_ids = set()

    for rota in rotas_ordenadas:
        exige_util = float(rota["litragem"]) > limite_vol
        candidatos = []

        for mot in ativos_hoje:
            if mot["id"] in alocados_ids:
                continue
            aval = avaliar_compatibilidade_rota_mot(rota, mot, dia_semana, limite_vol)
            if aval["score"] >= 60:
                score_final = aval["score"]
                mot_util = classificar_veiculo(mot["carro"]) == "Utilitário"
                if not exige_util and not mot_util:
                    score_final += 12
                candidatos.append((score_final, aval["label"], mot["id"]))

        if candidatos:
            candidatos.sort(key=lambda x: x[0], reverse=True)
            _, label, escolhido_id = candidatos[0]
            alocados_ids.add(escolhido_id)
            cur.execute("""
                UPDATE rotas_romaneio
                SET motorista_id = ?, volumoso = ?, nivel_match = ?, status_alocacao = 'ALOCADO'
                WHERE id = ?
            """, (escolhido_id, 1 if exige_util else 0, label, rota["id"]))
        else:
            cur.execute("""
                UPDATE rotas_romaneio
                SET motorista_id = NULL, volumoso = ?, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
                WHERE id = ?
            """, (1 if exige_util else 0, rota["id"]))

    conn.commit()
    conn.close()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/estado", methods=["GET"])
def api_estado():
    dia = request.args.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT valor FROM configuracoes WHERE chave = 'limite_volumoso'")
    r_lim = cur.fetchone()
    limite_vol = float(r_lim["valor"]) if r_lim else 800.0

    cur.execute("SELECT valor FROM configuracoes WHERE chave = 'cobertura_minima_utilitario'")
    r_cob = cur.fetchone()
    cob_min = float(r_cob["valor"]) if r_cob else 65.0

    cur.execute("""
        SELECT m.*, e.seg, e.ter, e.qua, e.qui, e.sex, e.sab, e.dom
        FROM motoristas m
        LEFT JOIN escala_folgas e ON m.id = e.motorista_id
        WHERE m.ativo = 1
        ORDER BY m.id ASC
    """)
    motoristas = []
    for row in cur.fetchall():
        d = dict(row)
        d["veiculo_padrao"] = classificar_veiculo(d["carro"])
        d["fidelizado"] = bool(d["fidelizado"])
        d["agenda"] = {k: (d.get(k) or "ATIVO") for k in DIAS_CHAVES}
        motoristas.append(d)

    cur.execute("""
        SELECT * FROM rotas_romaneio
        WHERE dia_semana = ?
        ORDER BY id ASC
    """, (dia,))
    rotas = [dict(r) for r in cur.fetchall()]

    conn.close()

    return jsonify({
        "dia": dia,
        "limite_volumoso": limite_vol,
        "cobertura_minima_utilitario": cob_min,
        "motoristas": motoristas,
        "rotas": rotas,
    })


@app.route("/api/config/cobertura", methods=["POST"])
def api_config_cobertura():
    data = request.get_json(silent=True) or {}
    val = max(0, min(100, float(data.get("cobertura_minima_utilitario", 65))))
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO configuracoes (chave, valor) VALUES ('cobertura_minima_utilitario', ?)
        ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor
    """, (str(val),))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "cobertura_minima_utilitario": val})


@app.route("/api/restaurar_padrao", methods=["POST"])
def api_restaurar_padrao():
    data = request.get_json(silent=True) or {}
    dia = data.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    conn = get_connection()
    cur = conn.cursor()
    popular_frota_sintetica(cur, quantidade=40, limpar_antes=True)
    popular_rotas_sinteticas(cur, limpar_antes=True)
    conn.commit()
    conn.close()

    auto_encaixar_dia(dia)
    return jsonify({"ok": True})


@app.route("/api/simular_150", methods=["POST"])
def api_simular_150():
    data = request.get_json(silent=True) or {}
    dia = data.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    conn = get_connection()
    cur = conn.cursor()
    popular_frota_sintetica(cur, quantidade=150, limpar_antes=True)
    conn.commit()
    conn.close()

    auto_encaixar_dia(dia)
    return jsonify({"ok": True})


@app.route("/api/auto_encaixar", methods=["POST"])
def api_auto_encaixar():
    data = request.get_json(silent=True) or {}
    dia = data.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"
    auto_encaixar_dia(dia)
    return jsonify({"ok": True})


@app.route("/api/limpar_encaixes", methods=["POST"])
def api_limpar_encaixes():
    data = request.get_json(silent=True) or {}
    dia = data.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        UPDATE rotas_romaneio
        SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
        WHERE dia_semana = ?
    """, (dia,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/selecionar_rota", methods=["POST"])
def api_selecionar_rota():
    data = request.get_json(silent=True) or {}
    rota_id = data.get("rota_id")
    motorista_id = data.get("motorista_id")
    dia = data.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT * FROM rotas_romaneio WHERE id = ?", (rota_id,))
    rota_row = cur.fetchone()
    if not rota_row:
        conn.close()
        return jsonify({"ok": False, "erro": "Rota não encontrada."}), 404
    rota = dict(rota_row)

    if not motorista_id:
        cur.execute("""
            UPDATE rotas_romaneio
            SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
            WHERE id = ?
        """, (rota_id,))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "removido_de": None})

    cur.execute(f"""
        SELECT m.*, e.seg, e.ter, e.qua, e.qui, e.sex, e.sab, e.dom
        FROM motoristas m
        JOIN escala_folgas e ON m.id = e.motorista_id
        WHERE m.id = ?
    """, (motorista_id,))
    mot_row = cur.fetchone()
    if not mot_row:
        conn.close()
        return jsonify({"ok": False, "erro": "Motorista não encontrado."}), 404
    mot = dict(mot_row)

    if float(rota["litragem"]) > 800 and classificar_veiculo(mot["carro"]) != "Utilitário":
        conn.close()
        return jsonify({
            "ok": False,
            "bloqueado": True,
            "mensagem": f"Bloqueado: {mot['nome_completo']} dirige Passeio e a AT {rota['at']} possui {rota['litragem']}L (>800L)."
        })

    # Verifica se estava em outra AT do mesmo dia
    cur.execute("""
        SELECT id, at FROM rotas_romaneio
        WHERE dia_semana = ? AND motorista_id = ? AND id != ?
    """, (dia, motorista_id, rota_id))
    outra = cur.fetchone()
    removido_de = None
    if outra:
        removido_de = outra["at"]
        cur.execute("""
            UPDATE rotas_romaneio
            SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
            WHERE id = ?
        """, (outra["id"],))

    aval = avaliar_compatibilidade_rota_mot(rota, mot, dia, 800.0)
    cur.execute("""
        UPDATE rotas_romaneio
        SET motorista_id = ?, nivel_match = ?, status_alocacao = 'ALOCADO'
        WHERE id = ?
    """, (motorista_id, aval["label"], rota_id))

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "removido_de": removido_de, "nome_motorista": mot["nome_completo"], "at": rota["at"]})


@app.route("/api/agenda/alternar_dia", methods=["POST"])
def api_alternar_dia():
    data = request.get_json(silent=True) or {}
    mid = data.get("motorista_id")
    dia_alvo = data.get("dia_alvo")
    dia_operacao = data.get("dia_operacao", "seg")

    if dia_alvo not in DIAS_CHAVES:
        return jsonify({"ok": False, "erro": "Dia inválido."}), 400

    estados = ["ATIVO", "FOLGA_MOT", "FOLGA_HUB"]
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(f"SELECT {dia_alvo} FROM escala_folgas WHERE motorista_id = ?", (mid,))
    row = cur.fetchone()
    if not row:
        conn.close()
        return jsonify({"ok": False, "erro": "Motorista não encontrado na escala."}), 404

    atual = row[0] or "ATIVO"
    proximo = estados[(estados.index(atual) + 1) % len(estados)]

    cur.execute(f"UPDATE escala_folgas SET {dia_alvo} = ? WHERE motorista_id = ?", (proximo, mid))

    liberadas = []
    if dia_alvo == dia_operacao and proximo != "ATIVO":
        cur.execute("""
            SELECT id, at FROM rotas_romaneio
            WHERE dia_semana = ? AND motorista_id = ?
        """, (dia_operacao, mid))
        for r in cur.fetchall():
            liberadas.append(r["at"])
            cur.execute("""
                UPDATE rotas_romaneio
                SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
                WHERE id = ?
            """, (r["id"],))

    cur.execute("SELECT nome_completo FROM motoristas WHERE id = ?", (mid,))
    nome_row = cur.fetchone()
    nome_mot = nome_row["nome_completo"] if nome_row else mid

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "proximo_estado": proximo, "liberadas": liberadas, "nome_motorista": nome_mot})


@app.route("/api/motoristas/<mid>/fidelizar", methods=["POST"])
def api_fidelizar(mid):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE motoristas SET fidelizado = CASE WHEN fidelizado = 1 THEN 0 ELSE 1 END WHERE id = ?", (mid,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/motoristas/<mid>/meta_folgas", methods=["POST"])
def api_meta_folgas(mid):
    data = request.get_json(silent=True) or {}
    val = max(0, min(7, int(data.get("meta_folgas", 2))))
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("UPDATE motoristas SET meta_folgas = ? WHERE id = ?", (val, mid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "meta_folgas": val})


@app.route("/api/agenda/limpar_folgas_hub", methods=["POST"])
def api_limpar_folgas_hub():
    conn = get_connection()
    cur = conn.cursor()
    for d in DIAS_CHAVES:
        cur.execute(f"UPDATE escala_folgas SET {d} = 'ATIVO' WHERE {d} = 'FOLGA_HUB'")
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/agenda/sugerir_equilibrio", methods=["POST"])
def api_sugerir_equilibrio():
    data = request.get_json(silent=True) or {}
    dia_operacao = data.get("dia_operacao", "seg")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT m.id, m.carro, m.fidelizado, m.meta_folgas,
               e.seg, e.ter, e.qua, e.qui, e.sex, e.sab, e.dom
        FROM motoristas m
        JOIN escala_folgas e ON m.id = e.motorista_id
        WHERE m.ativo = 1
    """)
    lista = [dict(r) for r in cur.fetchall()]

    total_util = sum(1 for m in lista if classificar_veiculo(m["carro"]) == "Utilitário") or 1
    total_pas = sum(1 for m in lista if classificar_veiculo(m["carro"]) == "Passeio") or 1

    ordenados = sorted(lista, key=lambda m: (1 if m["fidelizado"] else 0))
    adicionadas = 0

    for m in ordenados:
        folgas_atuais = sum(1 for d in DIAS_CHAVES if m[d] in ("FOLGA_MOT", "FOLGA_HUB"))
        faltam = int(m["meta_folgas"]) - folgas_atuais
        veic = classificar_veiculo(m["carro"])
        tot_modal = total_util if veic == "Utilitário" else total_pas

        while faltam > 0:
            melhor_dia = None
            maior_sobra = -1.0

            for d in DIAS_CHAVES:
                if m[d] != "ATIVO":
                    continue
                ativos_dia_modal = sum(
                    1 for x in lista
                    if classificar_veiculo(x["carro"]) == veic and x[d] == "ATIVO"
                )
                taxa = ativos_dia_modal / tot_modal
                if taxa > maior_sobra:
                    maior_sobra = taxa
                    melhor_dia = d

            if not melhor_dia:
                break

            m[melhor_dia] = "FOLGA_HUB"
            cur.execute(f"UPDATE escala_folgas SET {melhor_dia} = 'FOLGA_HUB' WHERE motorista_id = ?", (m["id"],))
            adicionadas += 1
            faltam -= 1

    # Remove do dia operacional atual quem entrou de folga
    if dia_operacao in DIAS_CHAVES:
        cur.execute(f"""
            UPDATE rotas_romaneio
            SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'
            WHERE dia_semana = ?
              AND motorista_id IN (
                  SELECT motorista_id FROM escala_folgas WHERE {dia_operacao} != 'ATIVO'
              )
        """, (dia_operacao,))

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "adicionadas": adicionadas})


@app.route("/api/importar/motoristas", methods=["POST"])
def api_importar_motoristas():
    if "arquivo" not in request.files:
        return jsonify({"ok": False, "erro": "Nenhum arquivo enviado."}), 400

    arquivo = request.files["arquivo"]
    ext = os.path.splitext(arquivo.filename)[1].lower()
    try:
        df = pd.read_csv(arquivo) if ext == ".csv" else pd.read_excel(arquivo)
    except Exception as e:
        return jsonify({"ok": False, "erro": f"Erro ao ler arquivo: {str(e)}"}), 400

    if df.empty:
        return jsonify({"ok": False, "erro": "A planilha está vazia."}), 400

    colunas = list(df.columns)

    def achar_col(palavras):
        for kw in palavras:
            for c in colunas:
                if kw in normalizar_texto(c):
                    return c
        return None

    col_id = achar_col(["id", "codigo", "driver"])
    col_nome = achar_col(["nome", "motorista"])
    col_carro = achar_col(["carro", "veiculo", "modal", "tipo"])
    col_regiao = achar_col(["cidade", "bairro", "regiao", "area"])
    col_fidel = achar_col(["fidel", "preferenc", "vip"])
    col_meta = achar_col(["meta", "folgas"])
    cols_dias = {d: achar_col([d]) for d in DIAS_CHAVES}

    if not col_nome:
        return jsonify({"ok": False, "erro": "Coluna de Nome do Motorista não identificada."}), 400

    def parse_dia(val):
        v = normalizar_texto(val)
        if "mot" in v:
            return "FOLGA_MOT"
        if "hub" in v or "folga" in v or v in ("f", "off"):
            return "FOLGA_HUB"
        return "ATIVO"

    conn = get_connection()
    cur = conn.cursor()
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    cur.execute("UPDATE rotas_romaneio SET motorista_id = NULL, nivel_match = 'Pendente', status_alocacao = 'PENDENTE'")
    cur.execute("DELETE FROM escala_folgas")
    cur.execute("DELETE FROM motoristas")

    count = 0
    for idx, row in df.iterrows():
        nome = str(row[col_nome]).strip()
        if not nome or nome.lower() == "nan":
            continue
        mid = str(row[col_id]).strip() if col_id and pd.notna(row[col_id]) and str(row[col_id]).strip() else f"DRV-{1001 + idx}"
        veiculo = classificar_veiculo(row[col_carro]) if col_carro and pd.notna(row[col_carro]) else "Passeio"
        regioes = str(row[col_regiao]).strip() if col_regiao and pd.notna(row[col_regiao]) else "Geral"
        fidel_raw = normalizar_texto(row[col_fidel]) if col_fidel and pd.notna(row[col_fidel]) else ""
        fidelizado = 1 if fidel_raw in ["sim", "s", "1", "true", "yes", "fidelizado", "⭐"] else 0

        try:
            meta_folgas = int(row[col_meta]) if col_meta and pd.notna(row[col_meta]) else 2
        except Exception:
            meta_folgas = 2

        agenda_vals = [
            parse_dia(row[cols_dias[d]]) if cols_dias[d] and pd.notna(row[cols_dias[d]]) else "ATIVO"
            for d in DIAS_CHAVES
        ]

        cur.execute("""
            INSERT INTO motoristas (id, nome_completo, cidades_bairros, carro, fidelizado, meta_folgas, ativo, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
        """, (mid, nome, regioes, veiculo, fidelizado, meta_folgas, agora))

        cur.execute("""
            INSERT INTO escala_folgas (motorista_id, seg, ter, qua, qui, sex, sab, dom)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (mid, *agenda_vals))
        count += 1

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "quantidade": count})


@app.route("/api/importar/romaneio", methods=["POST"])
def api_importar_romaneio():
    if "arquivo" not in request.files:
        return jsonify({"ok": False, "erro": "Nenhum arquivo enviado."}), 400

    dia = request.form.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    arquivo = request.files["arquivo"]
    ext = os.path.splitext(arquivo.filename)[1].lower()
    try:
        df = pd.read_csv(arquivo) if ext == ".csv" else pd.read_excel(arquivo)
    except Exception as e:
        return jsonify({"ok": False, "erro": f"Erro ao ler arquivo: {str(e)}"}), 400

    if df.empty:
        return jsonify({"ok": False, "erro": "A planilha está vazia."}), 400

    colunas = list(df.columns)

    def achar_col(palavras):
        for kw in palavras:
            for c in colunas:
                if kw in normalizar_texto(c):
                    return c
        return None

    col_at = achar_col(["at", "rota", "cluster", "gaiola"])
    col_cidade = achar_col(["cidade", "municipio"])
    col_bairros = achar_col(["bairro", "regiao", "setor"])
    col_lit = achar_col(["litragem", "volume", "litros", "vol", "cubagem"])

    if not col_at and not col_cidade:
        return jsonify({"ok": False, "erro": "Colunas AT ou Cidade não identificadas no romaneio."}), 400

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM rotas_romaneio WHERE dia_semana = ?", (dia,))
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    count = 0
    for idx, row in df.iterrows():
        at = str(row[col_at]).strip() if col_at and pd.notna(row[col_at]) and str(row[col_at]).strip() else f"AT-{idx + 1}"
        cidade = str(row[col_cidade]).strip() if col_cidade and pd.notna(row[col_cidade]) else "Não informada"
        bairros = str(row[col_bairros]).strip() if col_bairros and pd.notna(row[col_bairros]) else ""

        lit = 0.0
        if col_lit and pd.notna(row[col_lit]):
            raw = str(row[col_lit]).replace(",", ".")
            limpo = "".join(ch for ch in raw if ch.isdigit() or ch == ".")
            try:
                lit = float(limpo) if limpo else 0.0
            except Exception:
                lit = 0.0

        vol = 1 if lit > 800 else 0
        cur.execute("""
            INSERT INTO rotas_romaneio (dia_semana, at, cidade, bairros, litragem, volumoso, nivel_match, status_alocacao, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, 'Pendente', 'PENDENTE', ?)
        """, (dia, at, cidade, bairros, lit, vol, agora))
        count += 1

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "quantidade": count})


@app.route("/api/exportar/roteirizacao", methods=["GET"])
def api_exportar_roteirizacao():
    dia = request.args.get("dia", "seg")
    if dia not in DIAS_CHAVES:
        dia = "seg"

    nomes_dia = {
        "seg": "Segunda-feira", "ter": "Terça-feira", "qua": "Quarta-feira",
        "qui": "Quinta-feira", "sex": "Sexta-feira", "sab": "Sábado", "dom": "Domingo"
    }

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT r.*, m.nome_completo, m.carro, m.cidades_bairros, m.fidelizado,
               e.seg, e.ter, e.qua, e.qui, e.sex, e.sab, e.dom
        FROM rotas_romaneio r
        LEFT JOIN motoristas m ON r.motorista_id = m.id
        LEFT JOIN escala_folgas e ON m.id = e.motorista_id
        WHERE r.dia_semana = ?
        ORDER BY r.id ASC
    """, (dia,))

    linhas = []
    for r in cur.fetchall():
        d = dict(r)
        tem_mot = bool(d["motorista_id"])
        aval = avaliar_compatibilidade_rota_mot(d, d if tem_mot else None, dia, 800.0)
        linhas.append({
            "Dia Operação": nomes_dia[dia],
            "AT / Rota": d["at"],
            "Cidade": d["cidade"],
            "Bairros": d["bairros"],
            "Litragem Total (L)": d["litragem"],
            "Perfil Carga": "VOLUMOSO (>800L)" if float(d["litragem"]) > 800 else "Padrão",
            "ID Motorista": d["motorista_id"] if tem_mot else "PENDENTE",
            "Nome Completo": d["nome_completo"] if tem_mot else "Não Alocado",
            "Fidelizado": ("Sim" if d["fidelizado"] else "Não") if tem_mot else "-",
            "Tipo Veículo": classificar_veiculo(d["carro"]) if tem_mot else "-",
            "Regiões Cadastradas": d["cidades_bairros"] if tem_mot else "-",
            "Status Encaixe": aval["label"]
        })
    conn.close()

    df = pd.DataFrame(linhas)
    fname = f"escala_roteirizacao_{dia}_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.xlsx"
    fpath = os.path.join(EXPORT_DIR, fname)
    with pd.ExcelWriter(fpath, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Escala_Roteirizacao", index=False)

    return send_file(fpath, as_attachment=True, download_name=fname)


@app.route("/api/exportar/folgas", methods=["GET"])
def api_exportar_folgas():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT m.*, e.seg, e.ter, e.qua, e.qui, e.sex, e.sab, e.dom
        FROM motoristas m
        JOIN escala_folgas e ON m.id = e.motorista_id
        WHERE m.ativo = 1
        ORDER BY m.id ASC
    """)

    def fmt_st(st):
        if st == "FOLGA_MOT":
            return "FOLGA MOT."
        if st == "FOLGA_HUB":
            return "FOLGA HUB"
        return "ATIVO"

    linhas = []
    for row in cur.fetchall():
        d = dict(row)
        folgas_realizadas = sum(1 for k in DIAS_CHAVES if d[k] in ("FOLGA_MOT", "FOLGA_HUB"))
        dias_ativos = 7 - folgas_realizadas
        linhas.append({
            "ID": d["id"],
            "Nome Completo": d["nome_completo"],
            "Fidelizado": "Sim" if d["fidelizado"] else "Não",
            "Veículo": classificar_veiculo(d["carro"]),
            "Cidades e Bairros": d["cidades_bairros"],
            "Meta Folgas": d["meta_folgas"],
            "Folgas Realizadas": folgas_realizadas,
            "Dias Ativos": dias_ativos,
            "Seg": fmt_st(d["seg"]),
            "Ter": fmt_st(d["ter"]),
            "Qua": fmt_st(d["qua"]),
            "Qui": fmt_st(d["qui"]),
            "Sex": fmt_st(d["sex"]),
            "Sáb": fmt_st(d["sab"]),
            "Dom": fmt_st(d["dom"]),
        })
    conn.close()

    df = pd.DataFrame(linhas)
    fname = f"escala_folgas_semanal_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.xlsx"
    fpath = os.path.join(EXPORT_DIR, fname)
    with pd.ExcelWriter(fpath, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Agenda_Semanal_Folgas", index=False)

    return send_file(fpath, as_attachment=True, download_name=fname)


if __name__ == "__main__":
    print("=========================================================")
    print(" Painel de Roteirizacao & Gestao de Frota (SQLite)")
    print(" Base persistente em: frota_operacional.db")
    print(" Acesse: http://127.0.0.1:5000")
    print("=========================================================")
    app.run(host="127.0.0.1", port=5000, debug=False)
