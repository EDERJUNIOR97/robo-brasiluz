"""
Servidor-ponte local - BrasilLuz / Pré-Programação
===================================================
Este programa fica rodando no seu PC e faz a "ponte" entre a sua página
(pre-programacao.html) e o robô que coleta as Ordens de Serviço em aberto.

Quando você clica em "🔄 Importar do Sistema" na página, ela chama este
servidor, que faz login, coleta TODAS as ordens abertas com coordenadas e
devolve para a tela. Também salva um CSV em Downloads/relatorios_gisworks.

------------------------------------------------------------------
PREPARAÇÃO (uma vez só):
    pip install --upgrade flask playwright
    playwright install chromium

COMO USAR:
    1) Abra o Prompt de Comando na pasta onde está este arquivo.
    2) Rode:   python app.py
    3) Deixe essa janela ABERTA (é o servidor).
    4) Abra no navegador:  http://localhost:5000/pre-programacao.html
       (ou abra a página como sempre; o botão também funciona assim)
    5) Clique em "Importar do Sistema", digite usuário e senha.

Para ver o navegador do robô trabalhando, rode com:
    (Windows)  set VER_NAVEGADOR=1 && python app.py
------------------------------------------------------------------
"""

import os
import re
import csv
import logging
from datetime import datetime
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory
from playwright.sync_api import sync_playwright

PASTA = Path(__file__).resolve().parent          # pasta onde está este app.py
PASTA_SAIDA = Path.home() / "Downloads" / "relatorios_gisworks"
PASTA_SAIDA.mkdir(parents=True, exist_ok=True)

# Como o robô pode rodar oculto (sem janela), gravamos mensagens num arquivo de log.
logging.basicConfig(
    filename=str(PASTA / "robo_log.txt"),
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    encoding="utf-8",
)


def log(msg):
    print(msg)
    logging.info(msg)

URL_LOGIN = "https://brasiluz.gestoriluminacaopublica.com.br/"
HEADLESS = os.environ.get("VER_NAVEGADOR") != "1"  # padrão: sem janela

RE_COORD = re.compile(r"Coordenadas[:\s]*\(?\s*(-?\d+[.,]\d+)\s*,\s*(-?\d+[.,]\d+)", re.IGNORECASE)

app = Flask(__name__, static_folder=str(PASTA), static_url_path="")


# ------------------------------------------------------------------
# CORS (permite que a página chame este servidor mesmo aberta de outra origem)
# ------------------------------------------------------------------
@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS"
    # Permite que uma página HTTPS (site hospedado) acesse este servidor local:
    resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


# ==================================================================
# O ROBÔ (mesma lógica já validada), devolvendo uma lista de ordens
# ==================================================================
def id_de_celulas(celulas):
    for c in celulas:
        if re.fullmatch(r"\d{5,}", c):
            return c
    return None


def selecionar_relacionada_obra(pagina):
    estrategias = [
        lambda: pagina.locator(
            "xpath=//label[contains(normalize-space(.),'Relacionada a Obra')]/following::select[1]"
        ).select_option(label="Não"),
        lambda: pagina.locator(
            "xpath=//*[contains(normalize-space(text()),'Relacionada a Obra')]/following::select[1]"
        ).select_option(label="Não"),
        lambda: pagina.get_by_label("Relacionada a Obra").select_option(label="Não"),
    ]
    for est in estrategias:
        try:
            est()
            return True
        except Exception:
            continue
    return False


def localizar_botoes_mais(pagina):
    tentativas = [
        pagina.get_by_role("button", name="+", exact=True),
        pagina.locator("button").filter(has_text=re.compile(r"^\s*\+\s*$")),
        pagina.locator("a").filter(has_text=re.compile(r"^\s*\+\s*$")),
        pagina.locator("input[value='+']"),
    ]
    for loc in tentativas:
        try:
            if loc.count() > 0:
                return loc
        except Exception:
            continue
    return None


def primeiro_identificador(pagina):
    botoes = localizar_botoes_mais(pagina)
    if not botoes or botoes.count() == 0:
        return None
    try:
        celulas = botoes.first.evaluate(
            "(el)=>{const tr=el.closest('tr');return tr?Array.from(tr.cells).map(c=>c.innerText.trim()):[];}"
        )
        return id_de_celulas(celulas)
    except Exception:
        return None


def clicar_proxima_pagina(pagina, atual):
    prox = str(atual + 1)
    for s in (f"a.paginate_button:text-is('{prox}')",
              f".dataTables_paginate a:text-is('{prox}')",
              f"ul.pagination a:text-is('{prox}')",
              f".pagination a:text-is('{prox}')"):
        loc = pagina.locator(s)
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click()
                return True
        except Exception:
            continue
    for s in ("a.paginate_button.next:not(.disabled)",
              ".pagination a[aria-label='Next']",
              "li.next:not(.disabled) a"):
        loc = pagina.locator(s)
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click()
                return True
        except Exception:
            continue
    return False


def ler_cabecalhos(pagina):
    return pagina.evaluate("""() => {
        const tabs = Array.from(document.querySelectorAll('table'));
        const t = tabs.find(x => /Identif|Logradouro|Reclamante/i.test(x.innerText));
        if (!t) return [];
        return Array.from(t.querySelectorAll('thead th, thead td')).map(th => th.innerText.trim());
    }""")


def ler_modal(pagina):
    modal = pagina.locator(".modal-content").filter(has_text="Detalhes da Ordem")
    texto = modal.first.inner_text()
    lat = lon = ""
    m = RE_COORD.search(texto)
    if m:
        lat, lon = m.group(1), m.group(2)
    maps = ""
    try:
        maps = modal.locator("a:has-text('Maps')").first.get_attribute("href") or ""
    except Exception:
        pass
    return lat, lon, maps


def abrir_modal(pagina, exp):
    modal = pagina.locator(".modal-content").filter(has_text="Detalhes da Ordem")
    for _ in range(2):
        try:
            exp.click()
            modal.first.wait_for(state="visible", timeout=6000)
            pagina.wait_for_timeout(200)
            return True
        except Exception:
            try:
                pagina.keyboard.press("Escape")
            except Exception:
                pass
            pagina.wait_for_timeout(400)
    return False


def fechar_modal(pagina):
    try:
        pagina.locator(".modal-content").filter(has_text="Detalhes da Ordem") \
            .locator("button.close, .close, [aria-label='Close']").first.click(timeout=3000)
    except Exception:
        try:
            pagina.keyboard.press("Escape")
        except Exception:
            pass
    try:
        pagina.locator(".modal-content").filter(has_text="Detalhes da Ordem") \
            .first.wait_for(state="hidden", timeout=8000)
    except Exception:
        pagina.wait_for_timeout(400)


def processar_pagina_atual(pagina, ordens, cabecalhos, ids_vistos):
    botoes = localizar_botoes_mais(pagina)
    if not botoes:
        return 0
    total = botoes.count()
    novos = 0
    for i in range(total):
        exp = botoes.nth(i)
        try:
            exp.scroll_into_view_if_needed()
            celulas = exp.evaluate(
                "(el)=>{const tr=el.closest('tr');"
                "return tr?Array.from(tr.cells).map(c=>c.innerText.trim().replace(/\\s+/g,' ')):[];}"
            )
            ident = id_de_celulas(celulas)
            if ident and ident in ids_vistos:
                continue
            if not abrir_modal(pagina, exp):
                continue
            lat, lon, maps = ler_modal(pagina)
            fechar_modal(pagina)
            registro = {}
            for chave, valor in zip(cabecalhos, celulas):
                if chave:
                    registro[chave] = valor
            registro["Latitude"] = lat
            registro["Longitude"] = lon
            registro["LinkMaps"] = maps
            ordens.append(registro)
            if ident:
                ids_vistos.add(ident)
            novos += 1
        except Exception:
            fechar_modal(pagina)
    return novos


def coletar_ordens(usuario, senha):
    ordens = []
    with sync_playwright() as p:
        navegador = p.chromium.launch(
            headless=HEADLESS,
            slow_mo=0 if HEADLESS else 120,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        contexto = navegador.new_context(accept_downloads=True)
        pagina = contexto.new_page()
        try:
            pagina.goto(URL_LOGIN, wait_until="domcontentloaded", timeout=60000)
            pagina.wait_for_selector("#Login", timeout=30000)
            pagina.fill("#Login", usuario)
            pagina.fill("#Senha", senha)
            pagina.click("button[type='submit']")
            pagina.wait_for_load_state("networkidle")
            pagina.wait_for_timeout(2000)
            if pagina.query_selector("#Login"):
                raise RuntimeError("Usuário ou senha inválidos.")

            pagina.click("text=Ordem de serviço")
            pagina.wait_for_load_state("networkidle")
            pagina.wait_for_timeout(2500)

            selecionar_relacionada_obra(pagina)
            pagina.wait_for_timeout(500)

            pagina.click("text=Pesquisar")
            pagina.wait_for_load_state("networkidle")
            pagina.wait_for_timeout(3500)

            cabecalhos = ler_cabecalhos(pagina)
            ids_vistos = set()
            pagina_num = 1
            while True:
                pagina.mouse.wheel(0, 4000)
                pagina.wait_for_timeout(500)
                id_primeiro = primeiro_identificador(pagina)
                if id_primeiro and id_primeiro in ids_vistos:
                    break
                novos = processar_pagina_atual(pagina, ordens, cabecalhos, ids_vistos)
                if novos == 0:
                    break
                if not clicar_proxima_pagina(pagina, pagina_num):
                    break
                pagina.wait_for_load_state("networkidle")
                pagina.wait_for_timeout(1200)
                id_depois = primeiro_identificador(pagina)
                if not id_depois or id_depois in ids_vistos:
                    break
                pagina_num += 1
                if pagina_num > 200:
                    break
        finally:
            navegador.close()
    return ordens


def salvar_csv(ordens):
    if not ordens:
        return None
    colunas = list(ordens[0].keys())
    carimbo = datetime.now().strftime("%Y-%m-%d_%H-%M")
    caminho = PASTA_SAIDA / f"ordens_abertas_{carimbo}.csv"
    with open(caminho, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=colunas, delimiter=";")
        w.writeheader()
        w.writerows(ordens)
    return str(caminho)


def campo(d, *nomes):
    # match exato primeiro
    for k, v in d.items():
        if k.strip().lower() in nomes:
            return v
    # depois "contém"
    for k, v in d.items():
        kl = k.lower()
        if any(n in kl for n in nomes):
            return v
    return ""


# ==================================================================
# ROTAS
# ==================================================================
@app.route("/importar-protocolos", methods=["POST", "OPTIONS"])
def importar_protocolos():
    if request.method == "OPTIONS":
        return ("", 204)
    # Senha de acesso opcional (defina a variável de ambiente IMPORT_TOKEN no servidor)
    token_exigido = os.environ.get("IMPORT_TOKEN")
    if token_exigido and request.headers.get("X-Token") != token_exigido:
        return jsonify({"ok": False, "erro": "Acesso negado."}), 403
    dados = request.get_json(silent=True) or {}
    usuario = (dados.get("usuario") or "").strip()
    senha = dados.get("senha") or ""
    if not usuario or not senha:
        return jsonify({"ok": False, "erro": "Informe usuário e senha."}), 400
    try:
        log(f"Importando ordens para o usuário '{usuario}'...")
        ordens = coletar_ordens(usuario, senha)
        caminho_csv = salvar_csv(ordens)
        log(f"{len(ordens)} ordens coletadas. CSV: {caminho_csv}")

        simplificadas = []
        for o in ordens:
            simplificadas.append({
                "identificador": campo(o, "identif."),
                "reclamante": campo(o, "reclamante"),
                "bairro": campo(o, "bairro"),
                "logradouro": campo(o, "logradouro"),
                "numero": campo(o, "nº", "n°", "numero", "número"),
                "referencia": campo(o, "referência", "referencia"),
                "status": campo(o, "status"),
                "lat": o.get("Latitude", ""),
                "lng": o.get("Longitude", ""),
                "maps": o.get("LinkMaps", ""),
            })
        return jsonify({"ok": True, "total": len(ordens),
                        "ordens": simplificadas, "csv": caminho_csv})
    except Exception as e:
        log(f"ERRO: {e}")
        return jsonify({"ok": False, "erro": str(e)}), 500


@app.route("/")
def raiz():
    # conveniência: abrir a página direto pela raiz
    if (PASTA / "pre-programacao.html").exists():
        return send_from_directory(str(PASTA), "pre-programacao.html")
    return "Servidor ativo. Abra http://localhost:5000/pre-programacao.html"


if __name__ == "__main__":
    porta = int(os.environ.get("PORT", 5000))
    print("=" * 60)
    print(f" Servidor ATIVO na porta {porta}")
    print(" (local: http://localhost:5000/pre-programacao.html)")
    print("=" * 60)
    app.run(host="0.0.0.0", port=porta, threaded=True)
