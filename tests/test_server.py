import json
import re
from pathlib import Path

import pytest

from mcp_stdio_dupes import server
from mcp_stdio_dupes.server import (
    confronta_config, elenca_server, oscura, trova_duplicati, trova_orfani,
)

RADICE = Path(__file__).resolve().parent.parent
MODULI = r"D:\tools\npm\node_modules"


def proc(pid, ppid, cmd, mb=10.0, avvio=100.0, nome=None, misura="uss", cwd="/w", environ=None,
         cmdline=None):
    cmdline = cmdline or cmd.split()
    return {"pid": pid, "ppid": ppid, "nome": nome or cmdline[0], "cmdline": cmdline,
            "mb": mb, "avvio": avvio, "misura": misura, "non_misurati": 0,
            "cwd": cwd, "environ": {"PATH": "/bin"} if environ is None else environ}


FINTI = [
    proc(10, 2, "claude", avvio=1.0),
    proc(11, 10, "npx -y @modelcontextprotocol/server-memory", mb=40, avvio=5.0),
    proc(12, 11, "node /npm/server-memory/dist/index.js", mb=60, avvio=6.0),
    proc(13, 10, "npx -y @modelcontextprotocol/server-memory", mb=45, avvio=7.0),
    proc(20, 999, "uvx mcp-server-git", mb=30, avvio=8.0),
    proc(21, 20, "python -m mcp_server_git_impl", mb=5, avvio=8.5),
    proc(22, 21, "git cat-file --batch", avvio=8.6),
    proc(30, 10, "python app.py --mcp-config x.json", mb=500, avvio=9.0),
    proc(40, 10, "claude --mcp-config a.json", avvio=2.0),
]


def usa(monkeypatch, lista, windows=False):
    monkeypatch.setattr(server, "_tutti_processi", lambda: [dict(p) for p in lista])
    monkeypatch.setattr(server, "_windows", lambda: windows)


@pytest.fixture
def finti(monkeypatch):
    usa(monkeypatch, FINTI)


@pytest.fixture(autouse=True)
def config_finte(monkeypatch, tmp_path):
    """Mai leggere le config reali del PC."""
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(tmp_path / "no-code.json"))
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG", str(tmp_path / "no-desktop.json"))
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(tmp_path / "no-codex.toml"))
    monkeypatch.delenv("MCP_STDIO_DUPES_EXTRA", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


# ---------------------------------------------------------------- riconoscimento

@pytest.mark.parametrize("riga", [
    r"notepad C:\docs\mcp-notes.txt",
    "vim mcp.json",
    'git commit -m "fix mcp"',
    "python -m pytest tests/test_mcp.py",
    "node cli.js --mcp-config x.json",
    "node app.js mcp.json",
    "cmd /c type mcp.md",
    # una cartella con "mcp" nel nome non basta
    r"C:\dev\mcp-app\.venv\Scripts\pytest.exe",
    r"node C:\dev\mcp-app\node_modules\typescript\lib\tsserver.js",
    "/home/u/mcp-tools/bin/eslint --fix",
    "python /srv/mcp/app/main.py",
    "uv --directory /percorso/mcp-weather run weather.py",
    "node -e require('mcp-server')",
    "python -c import_mcp_server",
])
def test_falsi_positivi(riga):
    # split semplice: "fix mcp" resta separato, come farebbe un cmdline reale con virgolette tolte
    cmdline = riga.split()
    assert not server._sembra_mcp(cmdline[0], cmdline)


@pytest.mark.parametrize("riga", [
    "npx -y @modelcontextprotocol/server-filesystem C:/dati",
    "uvx mcp-server-git",
    "node " + MODULI + r"\@modelcontextprotocol\server-x\index.js",
    "node " + MODULI + r"\mcp-server-foo\dist\index.js",
    "python -m mcp_server_time",
    "cmd /c npx -y mcp-server-fetch",
    "docker run -i --rm -e API_KEY=x mcp/fetch",
    "npm exec server-mcp",
    "pnpm dlx @scope/mcp-thing",
    "/usr/bin/mcp-server-sqlite --db x.db",
    "uv --directory /x run mcp-server-weather",
    "uvx --from git+https://example.org/repo --with httpx --python 3.12 mcp-server-y",
    "node -r dotenv/config mcp-server.js",
    "node --import tsx mcp-server.ts",
    "python -X utf8 -m mcp_server_x",
    "python -W ignore mcp_server.py",
    "deno run --config deno.json mcp-server.ts",
    "deno run -c deno.json mcp-server.ts",
])
def test_veri_server(riga):
    cmdline = riga.split()
    assert server._sembra_mcp(cmdline[0], cmdline)


@pytest.mark.parametrize("riga, nome", [
    ("uv --directory /percorso/weather run weather.py", "weather"),
    ("uv --directory /x run mcp-server-weather", "mcp-server-weather"),
    ("node -r dotenv/config mcp-server.js", "mcp-server"),
    ("python -X utf8 -m mcp_server_x", "mcp_server_x"),
    ("node " + MODULI + r"\@scope\pkg\dist\index.js", "@scope/pkg"),
    ("npx -y @a/server-memory@1.2.0", "@a/server-memory"),
])
def test_nome_server_salta_valori_opzioni(riga, nome):
    assert server._nome_server(riga.split()) == nome


def test_extra_guarda_solo_il_nome(monkeypatch):
    monkeypatch.setenv("MCP_STDIO_DUPES_EXTRA", "context7")
    assert server._sembra_mcp("npx", ["npx", "-y", "@upstash/context7"])
    # la parola è solo nel percorso: non basta
    cmd = ["node", r"C:\context7\app\index.js"]
    assert not server._sembra_mcp("node", cmd)


def test_elenca_server(finti):
    r = elenca_server(min_mb=0)
    assert {s["pid"] for s in r["server"]} == {11, 13, 20, 21}
    assert r["mb_totali"] == 40 + 45 + 30   # 21 è figlio di 20: contato una volta
    assert elenca_server(min_mb=42)["totale"] == 1


def test_elenca_server_reale(monkeypatch):
    """Passa per psutil.process_iter, ma con processi finti: non dipende dalla macchina."""
    class Finto:
        def __init__(self, info):
            self.info = info

    class Negato:
        @property
        def info(self):
            raise server.psutil.AccessDenied()

    finti = [
        Finto({"pid": 100, "ppid": 1, "name": "claude", "cmdline": ["claude"], "create_time": 1.0}),
        Finto({"pid": 101, "ppid": 100, "name": "uvx", "cmdline": ["uvx", "mcp-server-git"],
               "create_time": 2.0}),
        Finto({"pid": 102, "ppid": 100, "name": "node", "cmdline": ["node", "app.js"], "create_time": 3.0}),
        Negato(),
    ]
    monkeypatch.setattr(server.psutil, "process_iter", lambda attrs=None: iter(finti))
    monkeypatch.setattr(server, "_ram", lambda pid: (12.5, "uss", 0))
    r = elenca_server(min_mb=0)
    assert r["totale"] == len(r["server"]) == 1
    s = r["server"][0]
    assert s["pid"] == 101 and s["padre"] == "claude" and s["mb"] == 12.5 and s["nome"] == "uvx"


# ---------------------------------------------------------------- duplicati

def test_trova_duplicati(finti):
    r = trova_duplicati(min_copie=2)
    assert len(r["gruppi"]) == 1
    g = r["gruppi"][0]
    assert g["numero_copie"] == 2 and [c["pid"] for c in g["copie"]] == [11, 13]
    assert {"pid", "avvio", "mb"} <= set(g["copie"][0])
    assert g["mb_totali"] == 85 and g["mb_in_piu"] == 40 and g["client"]["pid"] == 10
    assert g["da_verificare"] is False
    assert g["consiglio"] == "restart the client (claude) to drop the extra copies"
    assert trova_duplicati(min_copie=3)["gruppi"] == []


def test_duplicati_senza_comando_ne_copia_da_tenere(finti):
    testo = json.dumps(trova_duplicati())
    assert "comando_proposto" not in testo and "da_tenere" not in testo and "kill" not in testo


def test_duplicati_ambiente_diverso_non_sono_duplicati(monkeypatch):
    # github-lavoro e github-personale: stesso comando, token diversi in env
    lista = [proc(5, 2, "claude"),
             proc(6, 5, "npx -y @modelcontextprotocol/server-github", environ={"GITHUB_TOKEN": "a" * 8}),
             proc(7, 5, "npx -y @modelcontextprotocol/server-github", environ={"GITHUB_TOKEN": "b" * 8})]
    usa(monkeypatch, lista)
    assert trova_duplicati()["gruppi"] == []
    # stesso ambiente: duplicati, e l'ambiente non esce mai
    lista[2] = proc(7, 5, "npx -y @modelcontextprotocol/server-github", environ={"GITHUB_TOKEN": "a" * 8})
    usa(monkeypatch, lista)
    r = trova_duplicati()
    assert len(r["gruppi"]) == 1 and "a" * 8 not in json.dumps(r) and "GITHUB_TOKEN" not in json.dumps(r)


def test_duplicati_cwd_diversa_non_sono_duplicati(monkeypatch):
    lista = [proc(5, 2, "claude"),
             proc(6, 5, "uv run mcp_server.py", cwd="/progetto-a"),
             proc(7, 5, "uv run mcp_server.py", cwd="/progetto-b")]
    usa(monkeypatch, lista)
    assert trova_duplicati()["gruppi"] == []


def test_duplicati_contesto_illeggibile_da_verificare(monkeypatch):
    lista = [proc(5, 2, "claude"),
             proc(6, 5, "uvx mcp-server-git"),
             proc(7, 5, "uvx mcp-server-git")]
    lista[1]["environ"] = None
    lista[2]["environ"] = None
    usa(monkeypatch, lista)
    g = trova_duplicati()["gruppi"][0]
    assert g["da_verificare"] is True
    lista[1]["environ"] = lista[2]["environ"] = {"A": "1"}
    lista[1]["cwd"] = lista[2]["cwd"] = None
    usa(monkeypatch, lista)
    assert trova_duplicati()["gruppi"][0]["da_verificare"] is True


def test_contesto_reale_impronta(monkeypatch):
    class P:
        def __init__(self, pid):
            pass

        def cwd(self):
            return "/w"

        def environ(self):
            return {"TOKEN": "x"}

    monkeypatch.setattr(server.psutil, "Process", P)
    cwd, impronta = server._contesto({"pid": 1})
    assert cwd == "/w" and len(impronta) == 64 and "x" != impronta

    class Negato(P):
        def environ(self):
            raise server.psutil.AccessDenied()

    monkeypatch.setattr(server.psutil, "Process", Negato)
    assert server._contesto({"pid": 1}) == ("/w", None)


# ---------------------------------------------------------------- orfani

def test_trova_orfani(finti):
    r = trova_orfani()
    assert [o["pid"] for o in r["orfani"]] == [20]
    o = r["orfani"][0]
    assert o["comando_proposto"] == "kill 20 21 22"     # anche i figli
    assert o["nome"] == "uvx" and o["avvio"] and "T" in o["avvio"]
    assert o["da_verificare"] is False and "motivo" not in o
    # nome e ora di avvio di OGNI PID elencato, anche dei figli
    assert [(x["pid"], x["nome"]) for x in o["processi"]] == [(20, "uvx"), (21, "python"), (22, "git")]
    assert all(x["avvio"] for x in o["processi"])
    assert "EVERY PID" in r["nota"] and "recycled" in r["nota"]


def test_comando_proposto_windows(monkeypatch):
    usa(monkeypatch, FINTI, windows=True)
    o = trova_orfani()["orfani"][0]
    assert o["comando_proposto"] == "taskkill /F /PID 20 /PID 21 /PID 22"
    assert "/T" not in o["comando_proposto"]


def test_comando_windows_esclude_figli_con_pid_riciclato(monkeypatch):
    # 31 dice di essere figlio di 20 ma è partito prima di 20: il PID 20 è stato riciclato
    lista = [proc(20, 999, "uvx mcp-server-git", avvio=8.0),
             proc(21, 20, "python -m mcp_server_git_impl", avvio=8.5),
             proc(31, 20, "notepad", avvio=3.0)]
    usa(monkeypatch, lista, windows=True)
    o = trova_orfani()["orfani"][0]
    assert o["comando_proposto"] == "taskkill /F /PID 20 /PID 21"
    assert [x["pid"] for x in o["processi"]] == [20, 21]


def test_client_morto_e_client_vivo_nessun_duplicato(monkeypatch):
    lista = [
        proc(1, 0, "init"),
        proc(50, 1, "claude", avvio=1.0),             # client B vivo
        proc(60, 777, "uvx mcp-server-git", avvio=2.0, mb=20),   # client A morto, copia vecchia
        proc(61, 50, "uvx mcp-server-git", avvio=9.0, mb=25),    # client B vivo, copia nuova
    ]
    usa(monkeypatch, lista)
    assert trova_duplicati()["gruppi"] == []
    assert [o["pid"] for o in trova_orfani()["orfani"]] == [60]


def test_due_client_vivi_una_copia_ciascuno(monkeypatch):
    lista = [proc(50, 2, "claude"), proc(51, 2, "codex"),
             proc(60, 50, "uvx mcp-server-git"), proc(61, 51, "uvx mcp-server-git")]
    usa(monkeypatch, lista)
    assert trova_duplicati()["gruppi"] == []
    assert trova_orfani()["orfani"] == []


@pytest.mark.parametrize("nome_init, pid_init", [
    ("systemd", 1), ("init", 1), ("launchd", 1), ("systemd", 7), ("launchd", 300), ("qualcosa", 1)])
def test_padre_init_e_da_verificare_senza_comando(monkeypatch, nome_init, pid_init):
    lista = [proc(pid_init, 0, nome_init), proc(5, pid_init, "uvx mcp-server-git")]
    usa(monkeypatch, lista)
    r = trova_orfani()
    o = r["orfani"][0]
    assert o["pid"] == 5 and o["da_verificare"] is True
    assert o["motivo"] == "may be a service started on purpose"
    assert "comando_proposto" not in o and "processi" not in o
    assert "kill" not in json.dumps(o)
    assert trova_duplicati()["gruppi"] == []


def test_padre_pid_1_non_leggibile_e_da_verificare(monkeypatch):
    usa(monkeypatch, [proc(5, 1, "uvx mcp-server-git")])
    o = trova_orfani()["orfani"][0]
    assert o["da_verificare"] is True and "comando_proposto" not in o


def test_orfano_vero_e_servizio_insieme(monkeypatch):
    lista = [proc(1, 0, "systemd"),
             proc(5, 1, "uvx mcp-server-git"),          # servizio
             proc(6, 4242, "uvx mcp-server-time")]      # padre sparito: orfano vero
    usa(monkeypatch, lista)
    per_pid = {o["pid"]: o for o in trova_orfani()["orfani"]}
    assert per_pid[5]["da_verificare"] is True and "comando_proposto" not in per_pid[5]
    assert per_pid[6]["da_verificare"] is False and per_pid[6]["comando_proposto"] == "kill 6"


def test_orfano_dietro_un_intermedio(monkeypatch):
    # client morto -> sh -c (non MCP) -> server: orfano; client vivo -> cmd /c -> server: non orfano
    lista = [proc(50, 2, "claude"),
             proc(70, 999, "sh", cmdline=["sh", "-c", "exec mcp-server-x"]),
             proc(71, 70, "mcp-server-x"),
             proc(80, 50, "cmd", cmdline=["cmd", "/c", "run.bat"]),
             proc(81, 80, "mcp-server-y")]
    usa(monkeypatch, lista)
    assert [o["pid"] for o in trova_orfani()["orfani"]] == [71]


def test_trova_orfani_pid_riciclato_solo_windows(monkeypatch):
    lista = [proc(5, 1, "explorer", avvio=50.0), proc(6, 5, "uvx mcp-server-time", avvio=10.0)]
    usa(monkeypatch, lista, windows=True)
    orfani = trova_orfani()["orfani"]
    assert [o["pid"] for o in orfani] == [6]
    assert orfani[0]["da_verificare"] is False and orfani[0]["comando_proposto"] == "taskkill /F /PID 6"
    usa(monkeypatch, lista, windows=False)
    assert trova_orfani()["orfani"] == []


# ---------------------------------------------------------------- RAM

def test_catena_con_intermedi_una_radice(monkeypatch):
    npx_cli = r"C:\Program Files\nodejs\node_modules\npm\bin\npx-cli.js"
    server_x = MODULI + r"\@modelcontextprotocol\server-x\index.js"
    lista = [proc(10, 2, "claude"),
             proc(11, 10, "cmd", mb=50, cmdline=["cmd", "/c", "npx", "-y", "@modelcontextprotocol/server-x"]),
             proc(12, 11, "node", mb=40, cmdline=["node", npx_cli, "-y", "@modelcontextprotocol/server-x"]),
             proc(13, 12, "node", mb=30, cmdline=["node", server_x])]
    usa(monkeypatch, lista)
    server_list, per_pid = server._server()
    assert [p["pid"] for p in server._radici(server_list, per_pid)] == [11]
    assert elenca_server()["mb_totali"] == 50
    assert trova_orfani()["orfani"] == []


def test_radice_con_intermedio_non_mcp(monkeypatch):
    lista = [proc(10, 2, "claude"),
             proc(11, 10, "npx -y @modelcontextprotocol/server-x", mb=50),
             proc(12, 11, "sh", mb=1, cmdline=["sh", "-c", "node index.js"]),
             proc(13, 12, "node", mb=30, cmdline=["node", MODULI + r"\@modelcontextprotocol\server-x\index.js"])]
    usa(monkeypatch, lista)
    server_list, per_pid = server._server()
    assert [p["pid"] for p in server._radici(server_list, per_pid)] == [11]
    assert elenca_server()["mb_totali"] == 50


class Mem:
    def __init__(self, uss=None, rss=0):
        self.uss, self.rss = uss, rss


class FintoProc:
    def __init__(self, uss, rss, figli=()):
        self._uss, self._rss, self._figli = uss, rss, figli

    def children(self, recursive=False):
        return list(self._figli)

    def memory_full_info(self):
        if self._uss is None:
            raise server.psutil.AccessDenied()
        return Mem(uss=self._uss * 1024 * 1024)

    def memory_info(self):
        if self._rss is None:
            raise server.psutil.AccessDenied()
        return Mem(rss=self._rss * 1024 * 1024)


def test_ram_somma_figli_e_misura(monkeypatch):
    figlio = FintoProc(30, 50)
    monkeypatch.setattr(server.psutil, "Process", lambda pid: FintoProc(10, 20, [figlio]))
    assert server._ram(1) == (40.0, "uss", 0)
    figlio_negato = FintoProc(None, 50)
    monkeypatch.setattr(server.psutil, "Process", lambda pid: FintoProc(10, 20, [figlio_negato]))
    mb, misura, non_misurati = server._ram(1)
    assert mb == 60.0 and misura.startswith("rss, approximate") and non_misurati == 0


def test_ram_non_misurato(monkeypatch):
    figlio_muto = FintoProc(None, None)
    monkeypatch.setattr(server.psutil, "Process", lambda pid: FintoProc(10, 20, [figlio_muto]))
    mb, misura, non_misurati = server._ram(1)
    assert mb == 10.0 and non_misurati == 1 and misura == server.MISURA_PARZIALE


def test_ram_processo_sparito(monkeypatch):
    def solleva(pid):
        raise server.psutil.NoSuchProcess(pid)
    monkeypatch.setattr(server.psutil, "Process", solleva)
    assert server._ram(1) == (0.0, server.MISURA_PARZIALE, 1)


def test_misura_nel_risultato(monkeypatch):
    lista = [proc(5, 2, "claude"),
             proc(6, 5, "uvx mcp-server-git", misura=server.MISURA_RSS)]
    usa(monkeypatch, lista)
    assert elenca_server()["misura"].startswith("rss")
    assert trova_orfani()["misura"] == "uss"


def test_misura_uss_solo_se_tutti_misurati(monkeypatch):
    lista = [proc(5, 2, "claude"), proc(6, 5, "uvx mcp-server-git"), proc(7, 5, "uvx mcp-server-time")]
    lista[2]["non_misurati"] = 2
    usa(monkeypatch, lista)
    r = elenca_server()
    assert r["misura"] == server.MISURA_PARZIALE and r["non_misurati"] == 2


# ---------------------------------------------------------------- segreti

def test_oscura_opzioni():
    assert oscura(["srv", "--api-key", "abc123", "--x", "1"]) == "srv --api-key *** --x 1"
    assert oscura(["srv", "--auth-token=abc"]) == "srv --auth-token=***"
    assert oscura(["srv", "--password", "p", "--secret=s", "--db-pwd", "q"]) == \
        "srv --password *** --secret=*** --db-pwd ***"
    assert oscura(["srv", "--passwd", "p", "--credential=c"]) == "srv --passwd *** --credential=***"
    assert oscura(["srv", "--apiKey", "v"]) == "srv --apiKey ***"


def test_opzioni_flag_non_oscurano_il_successivo():
    assert oscura(["npx", "--author", "mcp-server-x"]) == "npx --author mcp-server-x"
    assert oscura(["uvx", "--no-auth", "mcp-server-x"]) == "uvx --no-auth mcp-server-x"
    assert oscura(["srv", "--verbose", "--token", "abc"]) == "srv --verbose --token ***"
    assert oscura(["srv", "--auth", "--verbose"]) == "srv --auth --verbose"
    assert oscura(["npx", "-y", "--auth", "mcp-server-x"]) == "npx -y --auth mcp-server-x"
    assert oscura(["srv", "--author", "Mario"]) == "srv --author Mario"


def test_oscura_url():
    assert oscura(["srv", "postgres://utente:segreta@host:5432/db"]) == "srv postgres://***@host:5432/db"


def test_oscura_query_url():
    uuid = "-".join(["1b2c3d4e", "5f6a", "7b8c", "9d0e", "1f2a3b4c5d6e"])
    url = "https://server.example/x/mcp?api_key=" + uuid
    assert oscura(["mcp-remote", url]) == "mcp-remote https://server.example/x/mcp?api_key=***"
    for nome in ["key", "token", "secret", "password", "auth", "apikey", "access_token", "code", "sig",
                 "signature"]:
        r = oscura(["srv", f"https://h/p?mode=1&{nome}=VALORE1&x=2"])
        assert "VALORE1" not in r and "mode=1" in r and "x=2" in r, nome


def test_oscura_intestazioni():
    glpat = "glpat-" + "x" * 20
    breve = "ab" + "12"
    casi = [
        ["mcp-remote", "https://h/mcp", "--header", f"Authorization: Bearer {glpat}"],
        ["mcp-remote", "https://h/mcp", "-H", f"Authorization: Bearer {glpat}"],
        ["mcp-remote", "https://h/mcp", f"--header=Authorization: Bearer {glpat}"],
        ["mcp-remote", "https://h/mcp", "--header", "Authorization:", "Bearer", glpat],
        ["srv", "-H", "x-api-key: " + "Q" * 6],
        ["srv", "-H", "api-key: " + "Q" * 6],
        ["srv", "Bearer", breve],
        ["srv", f"Bearer {breve}"],
        ["srv", "Basic " + "dXNlcjpw" + "YXNz"],
    ]
    for caso in casi:
        r = oscura(caso)
        for segreto in (glpat, breve, "Q" * 6, "dXNlcjpw"):
            assert segreto not in r, (caso, r)
        assert "***" in r


def test_oscura_valori_strutturati():
    valore = "ab" + "c"
    assert oscura(["srv", "--config", '{"apiKey":"' + valore + '"}']) == 'srv --config {"apiKey":"***"}'
    assert oscura(["srv", '{"name":"x","token":"' + valore + '"}']) == 'srv {"name":"x","token":"***"}'
    pw = "Hunter" + "2"
    assert oscura(["srv", f"Server=db;User Id=sa;Password={pw};"]) == \
        "srv Server=db;User Id=sa;Password=***;"
    assert oscura(["srv", f"--conn=Server=db;Pwd={pw}"]) == "srv --conn=Server=db;Pwd=***"
    riga = oscura(["sh", "-c", f"FOO=1 API_KEY={valore} npx -y mcp-server-x"])
    assert riga == "sh -c FOO=1 API_KEY=*** npx -y mcp-server-x"
    assert oscura(["srv", f"--opt=a,DB_PASSWORD={pw}"]) == "srv --opt=a,DB_PASSWORD=***"


def test_oscura_uuid_dopo_nome_segreto():
    uuid = "-".join(["1b2c3d4e", "5f6a", "7b8c", "9d0e", "1f2a3b4c5d6e"])
    for caso in (["srv", f"token:{uuid}"], ["srv", f"--opts=key: {uuid}"], ["srv", "--api-key", uuid]):
        assert uuid not in oscura(caso), caso


def test_oscura_valori_che_sembrano_chiavi():
    for valore in [
        "sk-" + "a" * 40, "ghp_" + "c" * 36,
        "github_pat_" + "d" * 40, "xox" + "b-123456-abcdef", "AKIA" + "B" * 16,
        "glpat-" + "x" * 20, "0123456789abcdef" * 2, "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6",
    ]:
        assert oscura(["srv", valore]) == "srv ***", valore
    assert oscura(["srv", "/usr/local/lib/node_modules/mcp-server-filesystem/dist/index.js"]) == \
        "srv /usr/local/lib/node_modules/mcp-server-filesystem/dist/index.js"


def test_oscura_variabili_ambiente():
    assert oscura(["env", "GITHUB_TOKEN=abc", "OPENAI_API_KEY=x", "DB_PASSWORD=y", "MODE=dev"]) == \
        "env GITHUB_TOKEN=*** OPENAI_API_KEY=*** DB_PASSWORD=*** MODE=dev"
    assert oscura(["docker", "run", "-e", "API_SECRET=zzz", "--env=MY_TOKEN=t"]) == \
        "docker run -e API_SECRET=*** --env=MY_TOKEN=***"


def test_segreti_non_escono_dagli_strumenti(monkeypatch):
    s1, s2 = "SEGRETO" + "1", "SEGRETO" + "2"
    lista = [proc(5, 2, "claude"),
             proc(6, 5, f"uvx mcp-server-git --token {s1}"),
             proc(7, 5, f"uvx mcp-server-git --token {s2}")]
    usa(monkeypatch, lista)
    # righe diverse (segreti diversi): nessun gruppo
    assert trova_duplicati()["gruppi"] == []
    assert "SEGRETO" not in json.dumps(elenca_server())
    # stessa riga originale: un gruppo, restituito oscurato
    lista[2] = proc(7, 5, f"uvx mcp-server-git --token {s1}", avvio=200.0)
    usa(monkeypatch, lista)
    r = trova_duplicati()
    assert r["gruppi"][0]["comando"] == "uvx mcp-server-git --token ***"
    assert "SEGRETO" not in json.dumps(r)


# ---------------------------------------------------------------- config

def test_confronta_config_manca():
    r = confronta_config(client="codex")
    assert "errore" in r and "No codex config file found" in r["errore"]
    assert "MCP_STDIO_DUPES_CODEX_CONFIG" in r["errore"]
    assert "No claude config file found" in confronta_config(client="claude")["errore"]
    assert "not supported" in confronta_config(client="altro")["errore"]


def test_confronta_config_codex(finti, monkeypatch, tmp_path):
    f = tmp_path / "config.toml"
    f.write_text(
        '[mcp_servers.memory]\ncommand = "npx"\nargs = ["-y", "@modelcontextprotocol/server-memory"]\n'
        '[mcp_servers.fetch]\ncommand = "uvx"\nargs = ["mcp-server-fetch"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(f))
    r = confronta_config(client="codex")
    per_nome = {s["server"]: s for s in r["server"]}
    assert per_nome["memory"]["copie_attive"] == 2 and per_nome["memory"]["duplicato"]
    assert per_nome["memory"]["client"] == [{"pid": 10, "nome": "claude", "copie": 2}]
    assert per_nome["fetch"]["copie_attive"] == 0 and not per_nome["fetch"]["duplicato"]


def test_confronta_config_client_diversi_non_duplicato(monkeypatch, tmp_path):
    lista = [proc(50, 2, "claude"), proc(51, 2, "codex"),
             proc(60, 50, "uvx mcp-server-git"), proc(61, 51, "uvx mcp-server-git"),
             proc(62, 999, "uvx mcp-server-git")]
    usa(monkeypatch, lista)
    f = tmp_path / "config.toml"
    f.write_text('[mcp_servers.git]\ncommand = "uvx"\nargs = ["mcp-server-git"]\n', encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(f))
    s = confronta_config(client="codex")["server"][0]
    assert s["copie_attive"] == 3 and s["duplicato"] is False and s["copie_orfane"] == 1
    assert trova_duplicati()["gruppi"] == []


def test_confronta_config_wrapper_e_figlio_una_copia(monkeypatch, tmp_path):
    lista = [proc(50, 2, "claude"),
             proc(60, 50, "cmd", cmdline=["cmd", "/c", "uvx", "mcp-server-git"]),
             proc(61, 60, "uvx mcp-server-git")]
    usa(monkeypatch, lista)
    f = tmp_path / "config.toml"
    f.write_text('[mcp_servers.git]\ncommand = "uvx"\nargs = ["mcp-server-git"]\n', encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(f))
    s = confronta_config(client="codex")["server"][0]
    assert s["pid"] == [60] and not s["duplicato"]


def test_confronta_config_claude_code_e_desktop(finti, monkeypatch, tmp_path):
    codice = tmp_path / ".claude.json"
    codice.write_text(json.dumps({"projects": {"/p": {"mcpServers": {
        "git": {"command": "uvx", "args": ["mcp-server-git"]}}}}}), encoding="utf-8")
    desktop = tmp_path / "desktop.json"
    desktop.write_text(json.dumps({"mcpServers": {
        "git": {"command": "uvx", "args": ["mcp-server-git"]},
        "memory": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"]}}}),
        encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(codice))
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG", str(desktop))
    r = confronta_config(client="claude")
    per_nome = {s["server"]: s for s in r["server"]}
    assert per_nome["git"]["pid"] == [20]
    assert sorted(per_nome["git"]["origine"]) == ["Claude Code, project /p", "Claude Desktop"]
    assert per_nome["memory"]["origine"] == ["Claude Desktop"]


def test_config_con_bom(finti, monkeypatch, tmp_path):
    f = tmp_path / "c.json"
    f.write_bytes(b"\xef\xbb\xbf" + json.dumps(
        {"mcpServers": {"git": {"command": "uvx", "args": ["mcp-server-git"]}}}).encode("utf-8"))
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    r = confronta_config(client="claude")
    assert "errore" not in r and r["server"][0]["pid"] == [20]
    t = tmp_path / "c.toml"
    t.write_bytes(b"\xef\xbb\xbf" + b'[mcp_servers.git]\ncommand = "uvx"\nargs = ["mcp-server-git"]\n')
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(t))
    assert confronta_config(client="codex")["server"][0]["pid"] == [20]


def test_claude_config_dir(finti, monkeypatch, tmp_path):
    monkeypatch.delenv("MCP_STDIO_DUPES_CLAUDE_CONFIG")
    cartella = tmp_path / "cfg"
    cartella.mkdir()
    (cartella / ".claude.json").write_text(json.dumps(
        {"mcpServers": {"git": {"command": "uvx", "args": ["mcp-server-git"]}}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cartella))
    assert server._percorso_config("claude") == cartella / ".claude.json"
    r = confronta_config(client="claude")
    assert r["config"] == [str(cartella / ".claude.json")] and r["server"][0]["server"] == "git"


def test_mcp_json_di_progetto(finti, monkeypatch, tmp_path):
    progetto = tmp_path / "progetto"
    progetto.mkdir()
    (progetto / ".mcp.json").write_text(json.dumps(
        {"mcpServers": {"memoria": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"]}}}),
        encoding="utf-8-sig")
    codice = tmp_path / ".claude.json"
    codice.write_text(json.dumps({"projects": {str(progetto): {}, str(tmp_path / "senza"): {}}}),
                      encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(codice))
    r = confronta_config(client="claude")
    assert str(progetto / ".mcp.json") in r["config"]
    s = r["server"][0]
    assert s["server"] == "memoria" and s["copie_attive"] == 2
    assert s["origine"] == [f"Claude Code, project {progetto} (.mcp.json)"]


def test_claude_desktop_msix(monkeypatch, tmp_path):
    monkeypatch.delenv("MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG")
    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    msix = (tmp_path / "Local" / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming"
            / "Claude" / "claude_desktop_config.json")
    msix.parent.mkdir(parents=True)
    msix.write_text("{}", encoding="utf-8")
    percorsi = server._percorsi_claude_desktop()
    assert percorsi[0] == tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
    assert msix in percorsi


def test_norm_tiene_lo_scope(monkeypatch, tmp_path):
    assert server._norm("@a/server-memory") != server._norm("@b/server-memory")
    lista = [proc(10, 2, "claude"), proc(11, 10, "npx -y @a/server-memory")]
    usa(monkeypatch, lista)
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"mcpServers": {
        "a": {"command": "npx", "args": ["-y", "@a/server-memory"]},
        "b": {"command": "npx", "args": ["-y", "@b/server-memory"]}}}), encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    monkeypatch.setenv("MCP_STDIO_DUPES_EXTRA", "server-memory")
    per_nome = {s["server"]: s for s in confronta_config(client="claude")["server"]}
    assert per_nome["a"]["copie_attive"] == 1 and per_nome["b"]["copie_attive"] == 0


def test_stesso_nome_comando_diverso_non_si_sovrascrive(finti, monkeypatch, tmp_path):
    codice = tmp_path / ".claude.json"
    codice.write_text(json.dumps({"mcpServers": {"x": {"command": "uvx", "args": ["mcp-server-git"]}}}),
                      encoding="utf-8")
    desktop = tmp_path / "desktop.json"
    desktop.write_text(json.dumps({"mcpServers": {"x": {"command": "uvx", "args": ["mcp-server-time"]}}}),
                       encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(codice))
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG", str(desktop))
    r = confronta_config(client="claude")
    assert sorted(s["comando"] for s in r["server"]) == ["uvx mcp-server-git", "uvx mcp-server-time"]


def test_config_oscura_gli_argomenti(finti, monkeypatch, tmp_path):
    segreto = "SEGRETO" + "9"
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"mcpServers": {"s": {"command": "uvx", "args": ["mcp-x", "--token", segreto]}}}),
                 encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    r = confronta_config(client="claude")
    assert segreto not in json.dumps(r) and r["server"][0]["comando"] == "uvx mcp-x --token ***"


@pytest.mark.parametrize("contenuto", [
    "[1, 2]",
    '{"mcpServers": []}',
    '{"mcpServers": "x"}',
    '{"mcpServers": {"a": {"command": "uvx", "args": "mcp-server-git"}}}',
    '{"mcpServers": {"a": "uvx"}}',
    '{"mcpServers": {"a": {"command": 5}}}',
    '{"projects": []}',
    "{non json",
])
def test_config_claude_malformate(finti, monkeypatch, tmp_path, contenuto):
    f = tmp_path / "c.json"
    f.write_text(contenuto, encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    r = confronta_config(client="claude")
    assert "errore" in r and r["errore"]


def test_config_claude_progetti_malformati(finti, monkeypatch, tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"mcpServers": {"ok": {"command": "uvx", "args": ["mcp-server-git"]}},
                             "projects": {"/p": {"mcpServers": []}, "/q": 3}}), encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    r = confronta_config(client="claude")
    assert r["server"][0]["server"] == "ok" and len(r["avvisi"]) == 2


@pytest.mark.parametrize("contenuto", [
    "mcp_servers = [1]\n",
    '[mcp_servers.a]\ncommand = "uvx"\nargs = "mcp-server-git"\n',
    "= non toml",
])
def test_config_codex_malformata(finti, monkeypatch, tmp_path, contenuto):
    f = tmp_path / "c.toml"
    f.write_text(contenuto, encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(f))
    assert "errore" in confronta_config(client="codex")


# ---------------------------------------------------------------- generale

def test_termina_processi_non_esiste():
    assert not hasattr(server, "termina_processi")
    sorgente = (RADICE / "src" / "mcp_stdio_dupes" / "server.py").read_text(encoding="utf-8")
    assert ".kill(" not in sorgente and ".terminate(" not in sorgente


def test_descrizione_identica_e_inglese():
    toml = (RADICE / "pyproject.toml").read_text(encoding="utf-8")
    js = json.loads((RADICE / "server.json").read_text(encoding="utf-8"))
    d = re.search(r'^description = "(.*)"$', toml, re.M).group(1)
    assert d == js["description"] and len(d) <= 100 and d.endswith(".")
    assert "remotes" not in js


def test_readme_non_nomina_http_ne_termina():
    testo = (RADICE / "README.md").read_text(encoding="utf-8")
    assert "--http" not in testo and "termina_processi" not in testo
    assert "comando_proposto" in testo and "never kills anything" in testo
    assert "restart the client" in testo and "recycled" in testo


def test_readme_servizi_taskkill_docker():
    testo = (RADICE / "README.md").read_text(encoding="utf-8")
    assert "may be a service started on purpose" in testo and "da_verificare" in testo
    assert "/T /F" not in testo and "taskkill /F /PID" in testo and "`/T` is never used" in testo
    assert "Docker" in testo and "not counted" in testo


# ---------------------------------------------------------------- terza revisione

def test_annotazioni_sola_lettura():
    import asyncio
    strumenti = {t.name: t for t in asyncio.run(server.app.list_tools())}
    for nome in ("elenca_server", "trova_duplicati", "trova_orfani", "confronta_config"):
        assert strumenti[nome].annotations is not None, nome
        assert strumenti[nome].annotations.read_only_hint is True, nome


def _unita():
    return chr(ord("A") + 2) + ":"      # lettera di unità costruita a runtime


def test_norm_percorsi_interi():
    u = _unita()
    a = u + "/a/mcp-a/dist/index.js"
    b = u + "/b/mcp-b/dist/index.js"
    assert server._norm(a) != server._norm(b)
    assert not server._corrisponde(["node", a], ["node", b])
    assert server._corrisponde(["node", a], ["node", a.replace("/", "\\")])


def test_norm_maiuscole_solo_su_windows(monkeypatch):
    u = _unita()
    a = u + "/Tools/MCP-A/index.js"
    monkeypatch.setattr(server, "_windows", lambda: True)
    assert server._corrisponde(["node", a], ["node", a.lower().replace("/", "\\")])
    monkeypatch.setattr(server, "_windows", lambda: False)
    assert not server._corrisponde(["node", "/opt/MCP-A/index.js"], ["node", "/opt/mcp-a/index.js"])
    assert server._corrisponde(["node", "/opt/x//mcp-a/index.js"], ["node", "/opt/x/mcp-a/index.js"])


def test_confronta_config_percorsi_diversi(monkeypatch, tmp_path):
    u = _unita()
    a = u + "/a/mcp-a/dist/index.js"
    b = u + "/b/mcp-b/dist/index.js"
    lista = [proc(10, 2, "claude"), proc(11, 10, "node", cmdline=["node", a.replace("/", "\\")])]
    usa(monkeypatch, lista, windows=True)
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"mcpServers": {"a": {"command": "node", "args": [a]},
                                            "b": {"command": "node", "args": [b]}}}), encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    monkeypatch.setenv("MCP_STDIO_DUPES_EXTRA", "index")
    per_nome = {s["server"]: s for s in confronta_config(client="claude")["server"]}
    assert per_nome["a"]["copie_attive"] == 1 and per_nome["b"]["copie_attive"] == 0


@pytest.mark.parametrize("cmdline", [
    ["cmd.exe", "/d", "/s", "/c", '"npx -y @x/mcp-y"'],
    ["cmd.exe", "/d", "/s", "/c", "npx -y @x/mcp-y"],
    ["cmd", "/c", "npx", "-y", "@x/mcp-y"],
])
def test_corrisponde_dopo_cmd_c(cmdline):
    assert server._corrisponde(["npx", "-y", "@x/mcp-y"], cmdline)
    assert not server._corrisponde(["npx", "-y", "@x/mcp-z"], cmdline)
    assert server._nome_server(cmdline) == "@x/mcp-y"


def test_confronta_config_cmd_virgolette(monkeypatch, tmp_path):
    lista = [proc(10, 2, "claude"),
             proc(11, 10, "cmd.exe", cmdline=["cmd.exe", "/d", "/s", "/c", '"npx -y @x/mcp-y"'])]
    usa(monkeypatch, lista)
    f = tmp_path / "config.toml"
    f.write_text('[mcp_servers.y]\ncommand = "npx"\nargs = ["-y", "@x/mcp-y"]\n', encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(f))
    s = confronta_config(client="codex")["server"][0]
    assert s["copie_attive"] == 1 and s["pid"] == [11]


def test_process_iter_interrotto(monkeypatch):
    class Finto:
        def __init__(self, info):
            self.info = info

    def iteratore(attrs=None):
        yield Finto({"pid": 100, "ppid": 4242, "name": "uvx", "cmdline": ["uvx", "mcp-server-git"],
                     "create_time": 2.0})
        raise OSError("lettura interrotta")

    monkeypatch.setattr(server.psutil, "process_iter", iteratore)
    monkeypatch.setattr(server, "_ram", lambda pid: (5.0, "uss", 0))
    tutti = server._tutti_processi()
    assert [p["pid"] for p in tutti] == [100] and tutti.avvisi
    for r in (elenca_server(), trova_duplicati(), trova_orfani()):
        assert r["avvisi"] and "interrupted" in r["avvisi"][0]
    assert elenca_server()["server"][0]["pid"] == 100


def test_process_iter_errore_subito(monkeypatch):
    def rotto(attrs=None):
        raise server.psutil.AccessDenied()
    monkeypatch.setattr(server.psutil, "process_iter", rotto)
    r = elenca_server()
    assert r["totale"] == 0 and r["avvisi"]


@pytest.mark.parametrize("url, resto", [
    ("postgres://u:p@ss@host:5432/db", "@host:5432/db"),
    ("postgres://u:pa/ss@host/db", "@host/db"),
    ("postgres://u:pa/ss@word@host/db", "@host/db"),
    ("https://u:p@host/path@x", "@host/path@x"),
    ("redis://:p@ss@host?x=1", "@host?x=1"),
])
def test_password_negli_url(url, resto):
    r = oscura(["srv", url])
    assert r.endswith("***" + resto), r
    for pezzo in ("p@ss", ":p", "pa/ss", "ss@", "word"):
        assert pezzo not in r.split("***", 1)[1].split("@", 1)[0], r
    assert "u:" not in r


def test_url_senza_credenziali_intatti():
    for url in ["https://host/path@x", "https://host:8080/a@b", "https://h/p?mail=a@b"]:
        assert oscura(["srv", url]) == "srv " + url


@pytest.mark.parametrize("nome", ["X-Custom-Token", "CONTEXT7_API_KEY", "X-Goog-Api-Key", "My-Secret",
                                  "Private-Token", "Authorization"])
def test_intestazioni_con_parola_segreta(nome):
    valore = "VAL" + "ORE7"
    for caso in (["srv", "--header", f"{nome}: {valore}"], ["srv", "-H", f"{nome}:{valore}"],
                 ["srv", f"--header={nome}: {valore}"], ["srv", "--header", f"{nome}:", valore]):
        r = oscura(caso)
        assert valore not in r and "***" in r and nome in r, (caso, r)
    assert oscura(["srv", "-H", "Accept: text/plain"]) == "srv -H Accept: text/plain"


DOCKER_OPZIONI = ["--platform", "--pull", "--memory", "-m", "--cpus", "--label", "-l", "--add-host",
                  "--network", "--user", "-u", "--workdir", "-w", "--entrypoint", "--env-file", "--mount",
                  "--hostname", "-h", "--restart", "--runtime", "--gpus", "--ulimit", "--cap-add",
                  "--cap-drop", "--device", "--security-opt", "--log-driver", "--log-opt"]


@pytest.mark.parametrize("opzione", DOCKER_OPZIONI)
def test_docker_opzioni_con_valore(opzione):
    cmd = ["docker", "run", "-i", "--rm", opzione, "valore", "mcp/fetch"]
    assert server._nome_server(cmd) == "mcp/fetch"
    assert server._sembra_mcp("docker", cmd)


def test_avvio_non_rilancia():
    assert server._avvio(1e20) is None
    assert server._avvio(float("nan")) is None
    assert server._avvio(0) is None
    assert server._avvio(100.0)


def test_is_file_con_permission_error(monkeypatch, tmp_path):
    f = tmp_path / "c.json"
    f.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))

    def negato(self):
        raise PermissionError("negato")
    monkeypatch.setattr(server.Path, "is_file", negato)
    usa(monkeypatch, [])
    r = confronta_config(client="claude")
    assert "No claude config file found" in r["errore"]
    assert server._e_file(f) is False


def test_mcp_json_progetto_con_permission_error(finti, monkeypatch, tmp_path):
    codice = tmp_path / ".claude.json"
    codice.write_text(json.dumps({"mcpServers": {"git": {"command": "uvx", "args": ["mcp-server-git"]}},
                                  "projects": {str(tmp_path / "p"): {}}}), encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(codice))
    vero = server.Path.is_file

    def selettivo(self):
        if self.name == ".mcp.json":
            raise PermissionError("negato")
        return vero(self)
    monkeypatch.setattr(server.Path, "is_file", selettivo)
    r = confronta_config(client="claude")
    assert r["server"][0]["server"] == "git"


def test_contesto_attribute_error(monkeypatch):
    class P:
        def __init__(self, pid):
            pass

        def cwd(self):
            raise AttributeError("cwd")

        def environ(self):
            raise AttributeError("environ")

    monkeypatch.setattr(server.psutil, "Process", P)
    assert server._contesto({"pid": 1}) == (None, None)


def test_password_che_inizia_con_trattino():
    segreto = "-" + "x9" + "Kq!"
    for opzione in ("--password", "--db-password", "--secret", "--pwd"):
        r = oscura(["srv", opzione, segreto, "--verbose"])
        assert segreto not in r and r == f"srv {opzione} *** --verbose", r
    assert oscura(["srv", "--token", "-" + "abc!9"]) == "srv --token ***"
    assert oscura(["srv", "--auth", "--verbose"]) == "srv --auth --verbose"
    assert segreto not in oscura(["sh", "-c", f"srv --password {segreto}"])


def test_testi_restituiti_in_inglese(monkeypatch, tmp_path):
    usa(monkeypatch, FINTI)
    testi = [server.MISURA_RSS, server.MISURA_PARZIALE, trova_duplicati()["nota"], trova_orfani()["nota"],
             confronta_config(client="codex")["errore"], confronta_config(client="x")["errore"]]
    f = tmp_path / "c.json"
    f.write_text('{"mcpServers": {"a": "uvx"}, "projects": {"/q": 3}}', encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    testi.append(confronta_config(client="claude")["errore"])
    italiane = re.compile(r"\b(non|il|la|deve|essere|oggetto|progetto|trovato|usa|niente|chiude|"
                          r"approssimata|parziale|impossibile|leggere|riavvia)\b", re.I)
    for t in testi:
        assert not italiane.search(t), t


# ---------------------------------------------------------------- 0.1.1: npx/uvx e server senza "mcp"

PKG = "@mobilenext/mobile-mcp@latest"
FIRMA_NPX = ["npx", "-y", PKG]


def _npx_cli():
    return _unita() + r"\Program Files\nodejs\node_modules\npm\bin\npx-cli.js"


def _npm_cli():
    return _unita() + r"\Program Files\nodejs\node_modules\npm\bin\npm-cli.js"


def _node():
    return _unita() + r"\Program Files\nodejs\node.exe"


def _pacchetto_npx():
    return (_unita() + r"\cache\npm-cache\_npx\0a1b2c\node_modules\@mobilenext\mobile-mcp"
            r"\lib\index.js")


def _catena_npx(base=100, padre=10):
    return [
        proc(base, padre, "cmd.exe", mb=2, avvio=5.0,
             cmdline=["cmd.exe", "/d", "/s", "/c", "npx ^-y^ ^" + PKG + "^"]),
        proc(base + 1, base, "node.exe", mb=40, avvio=6.0, cmdline=[_node(), _npx_cli(), "-y", PKG]),
        proc(base + 2, base + 1, "node.exe", mb=80, avvio=7.0, cmdline=["node", _pacchetto_npx()]),
    ]


@pytest.mark.parametrize("cmdline", [
    ["cmd.exe", "/d", "/s", "/c", "npx ^-y^ ^@mobilenext/mobile-mcp@latest^"],
    ["cmd.exe", "/d", "/s", "/c", "npx", "^-y^", "^@mobilenext/mobile-mcp@latest^"],
])
def test_cmd_toglie_i_caret(cmdline):
    assert server._corrisponde(FIRMA_NPX, cmdline)
    assert server._nome_server(cmdline) == "@mobilenext/mobile-mcp"
    assert not server._corrisponde(["npx", "-y", "@mobilenext/altro"], cmdline)


def test_node_npx_cli_e_npx():
    assert server._corrisponde(FIRMA_NPX, [_node(), _npx_cli(), "-y", PKG])
    assert server._corrisponde(FIRMA_NPX, ['"' + _node() + '"', '"' + _npx_cli() + '"', '"-y"', '"' + PKG + '"'])


@pytest.mark.parametrize("cmdline", [
    ["npm", "exec", "-y", PKG],
    ["npm", "x", "--yes", PKG],
    [_node(), _npm_cli(), "exec", "-y", PKG],
])
def test_npm_exec_e_npx(cmdline):
    assert server._corrisponde(FIRMA_NPX, cmdline)


def test_node_del_pacchetto_nella_cache_npx():
    assert server._corrisponde(FIRMA_NPX, ["node", _pacchetto_npx()])
    # fuori dalla cache di npx un node del pacchetto non è "npx pacchetto"
    assert not server._corrisponde(FIRMA_NPX, ["node", MODULI + r"\@mobilenext\mobile-mcp\lib\index.js"])


def test_pacchetto_senza_versione_con_scope():
    proc_cmd = ["npx", "-y", "@mobilenext/mobile-mcp@1.2.3"]
    assert server._corrisponde(FIRMA_NPX, proc_cmd)
    assert server._corrisponde(["npx", "@mobilenext/mobile-mcp"], proc_cmd)
    assert not server._corrisponde(["npx", "-y", "@altro/mobile-mcp@latest"], proc_cmd)
    assert not server._corrisponde(["npx", "-y", "mobile-mcp"], proc_cmd)
    assert server._corrisponde(["npx", "-y", "pkg-x@latest"], ["npx", "pkg-x@2.0.0"])


def test_argomenti_del_server_contano_ancora():
    assert server._corrisponde(["npx", "-y", "pkg-x", "--porta", "1"], ["npx", "pkg-x@1", "--porta", "1"])
    assert not server._corrisponde(["npx", "-y", "pkg-x", "--porta", "1"], ["npx", "pkg-x", "--porta", "2"])


def test_confronta_config_catena_npx_una_copia(monkeypatch, tmp_path):
    lista = [proc(10, 2, "claude", avvio=1.0)] + _catena_npx()
    usa(monkeypatch, lista, windows=True)
    f = tmp_path / ".claude.json"
    f.write_text(json.dumps({"mcpServers": {"mobile": {"command": "npx", "args": ["-y", PKG]}}}),
                 encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    s = confronta_config(client="claude")["server"][0]
    assert s["copie_attive"] == 1 and s["pid"] == [100] and not s["duplicato"]
    assert s["client"] == [{"pid": 10, "nome": "claude", "copie": 1}]


def test_confronta_config_due_catene_npx_duplicato(monkeypatch, tmp_path):
    lista = [proc(10, 2, "claude", avvio=1.0)] + _catena_npx(100) + _catena_npx(200)
    usa(monkeypatch, lista, windows=True)
    f = tmp_path / ".claude.json"
    f.write_text(json.dumps({"mcpServers": {"mobile": {"command": "npx", "args": ["-y", PKG]}}}),
                 encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    s = confronta_config(client="claude")["server"][0]
    assert s["copie_attive"] == 2 and s["pid"] == [100, 200] and s["duplicato"]


@pytest.mark.parametrize("cmdline", [
    ["uvx", "--from", "video-spec-check==0.1.0", "video-spec-check"],
    ["uvx", "video-spec-check@0.1.0"],
    ["uv", "tool", "run", "video-spec-check"],
    ["uv", "tool", "uvx", "video-spec-check"],
    ["cmd", "/c", "uvx", "video-spec-check"],
])
def test_uvx_corrisponde(cmdline):
    assert server._corrisponde(["uvx", "video-spec-check"], cmdline)
    assert not server._corrisponde(["uvx", "elicitation-probe"], cmdline)
    assert not server._corrisponde(["uvx", "video-spec-check"], ["uv", "run", "video-spec-check"])


def _config_uvx(monkeypatch, tmp_path):
    f = tmp_path / "config.toml"
    f.write_text('[mcp_servers.video]\ncommand = "uvx"\nargs = ["video-spec-check"]\n'
                 '[mcp_servers.probe]\ncommand = "uvx"\nargs = ["elicitation-probe"]\n'
                 '[mcp_servers.py]\ncommand = "python"\n', encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CODEX_CONFIG", str(f))


SENZA_MCP = [
    proc(10, 2, "claude"),
    proc(11, 10, "uvx video-spec-check", mb=30, avvio=5.0),
    proc(12, 10, "uvx video-spec-check", mb=20, avvio=6.0),
    proc(13, 999, "uvx --from elicitation-probe==0.2.0 elicitation-probe", mb=15, avvio=7.0),
    proc(14, 10, "python worker.py", mb=100, avvio=8.0),
]


def test_elenca_server_senza_mcp_nel_nome(monkeypatch, tmp_path):
    usa(monkeypatch, SENZA_MCP)
    assert elenca_server()["server"] == []          # senza config: come prima
    _config_uvx(monkeypatch, tmp_path)
    # la voce "python" senza file non rende server ogni python
    assert {s["pid"] for s in elenca_server()["server"]} == {11, 12, 13}


def test_trova_duplicati_senza_mcp_nel_nome(monkeypatch, tmp_path):
    usa(monkeypatch, SENZA_MCP)
    assert trova_duplicati()["gruppi"] == []
    _config_uvx(monkeypatch, tmp_path)
    g = trova_duplicati()["gruppi"]
    assert len(g) == 1 and [c["pid"] for c in g[0]["copie"]] == [11, 12] and g[0]["mb_in_piu"] == 20


def test_trova_orfani_senza_mcp_nel_nome(monkeypatch, tmp_path):
    usa(monkeypatch, SENZA_MCP)
    assert trova_orfani()["orfani"] == []
    _config_uvx(monkeypatch, tmp_path)
    o = trova_orfani()["orfani"]
    assert [x["pid"] for x in o] == [13] and "comando_proposto" in o[0]


def test_riconoscimento_da_config_claude(monkeypatch, tmp_path):
    usa(monkeypatch, SENZA_MCP)
    f = tmp_path / ".claude.json"
    f.write_text(json.dumps({"projects": {"/p": {"mcpServers": {
        "probe": {"command": "uvx", "args": ["elicitation-probe"]}}}}}), encoding="utf-8")
    monkeypatch.setenv("MCP_STDIO_DUPES_CLAUDE_CONFIG", str(f))
    assert {s["pid"] for s in elenca_server()["server"]} == {13}
    s = confronta_config(client="claude")["server"][0]
    assert s["copie_attive"] == 1 and s["copie_orfane"] == 1


def test_readme_tre_vie_di_riconoscimento():
    testo = (RADICE / "README.md").read_text(encoding="utf-8")
    assert "MCP_STDIO_DUPES_EXTRA" in testo and "three ways" in testo
    assert "npx-cli.js" in testo and "uv tool run" in testo and "^" in testo
