"""Server MCP mcp-stdio-dupes (SDK ufficiale mcp 2.x: MCPServer e' il vecchio FastMCP).

Trova i processi dei server MCP stdio sulla macchina locale, li raggruppa per riga di comando e
indica duplicati, orfani e RAM sprecata. Non chiude mai niente: per gli orfani propone il comando da
eseguire a mano, per i duplicati consiglia di riavviare il client.
Le righe di comando vengono oscurate (chiavi, token e password) prima di essere restituite."""
import hashlib
import json
import os
import re
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import psutil
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import pro

app = MCPServer("mcp-stdio-dupes")
SOLA_LETTURA = ToolAnnotations(read_only_hint=True)

MISURA_RSS = "rss, approximate because it also counts shared memory"
MISURA_PARZIALE = "partial: some processes could not be measured (neither USS nor RSS), RAM is underestimated"
MOTIVO_SERVIZIO = "may be a service started on purpose"
NOTA_PID = ("Never kills anything. Before running a comando_proposto, check that EVERY PID it lists "
            "(the server and each child, see 'processi') still has the same name and start time: "
            "PIDs get recycled.")

# Processi dei client: non sono server.
CLIENT_NOTI = {
    "claude", "codex", "cursor", "code", "windsurf", "claude desktop", "zed",
}
LANCIATORI = {
    "node", "nodejs", "python", "pythonw", "py", "uv", "uvx", "npx", "npm", "pnpm",
    "bun", "bunx", "deno", "cmd", "docker",
}
SOTTOCOMANDI = {
    "npm": {"exec", "x"}, "pnpm": {"dlx", "exec"}, "uv": {"run", "tool"},
    "deno": {"run"}, "docker": {"run"}, "bun": {"run", "x"},
}
DOCKER_CON_VALORE = {
    "-e", "--env", "-v", "--volume", "--name", "-p", "--publish", "--network", "-w", "--workdir",
    "--env-file", "-u", "--user", "--entrypoint", "--mount", "--platform", "--pull", "--memory", "-m",
    "--cpus", "--label", "-l", "--add-host", "--hostname", "-h", "--restart", "--runtime", "--gpus",
    "--ulimit", "--cap-add", "--cap-drop", "--device", "--security-opt", "--log-driver", "--log-opt",
}
UV_CON_VALORE = {"--directory", "--from", "--with", "--python", "--project", "-p",
                 "--with-requirements", "--with-editable", "--index", "--index-url", "--env-file"}
# Opzioni del lanciatore seguite da un valore (il valore non è il nome del server).
OPZIONI_CON_VALORE = {
    "uv": UV_CON_VALORE, "uvx": UV_CON_VALORE,
    "node": {"-r", "--require", "--import", "--loader", "--experimental-loader"},
    "python": {"-X", "-W"},
    "deno": {"--config", "-c"},
    "docker": DOCKER_CON_VALORE,
    "npx": {"-p", "--package"},
}
# Opzioni dopo le quali non c'è un file: il codice è sulla riga di comando.
OPZIONI_SENZA_FILE = {"node": {"-e", "--eval", "-p", "--print"}, "python": {"-c"}}
# node npx-cli.js ... è npx (così lo avvia npx.cmd su Windows).
CLI_NODE = {"npx-cli.js": "npx", "npm-cli.js": "npm", "pnpm.cjs": "pnpm", "pnpm.js": "pnpm"}
ESTENSIONI_DATI = {".json", ".txt", ".md", ".toml", ".yaml", ".yml", ".log"}
ESTENSIONI_ESEGUIBILI = {".exe", ".cmd", ".bat", ".com", ".ps1"}
ESTENSIONI_FILE = ESTENSIONI_DATI | ESTENSIONI_ESEGUIBILI | {
    ".js", ".mjs", ".cjs", ".ts", ".mts", ".py", ".pyw", ".pyz", ".sh", ".jar", ".rb"}
INIT_NOMI = {"systemd", "launchd", "init"}
SHELL = {"sh", "bash", "zsh", "dash"}


def _windows() -> bool:
    return sys.platform == "win32"


# ---------------------------------------------------------------- riconoscimento

def _parole_extra() -> tuple[str, ...]:
    """Parole chiave aggiuntive da MCP_STDIO_DUPES_EXTRA (separate da virgola)."""
    grezzo = os.environ.get("MCP_STDIO_DUPES_EXTRA", "")
    return tuple(p.strip().lower() for p in grezzo.split(",") if p.strip())


def _base(token: str) -> str:
    return token.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()


def _nome_eseguibile(token: str) -> str:
    b = _base(token)
    radice, ext = os.path.splitext(b)
    return radice if ext in ESTENSIONI_ESEGUIBILI else b


def _famiglia(exe: str) -> str:
    """Nome del lanciatore ridotto alla famiglia (python3.12 -> python, nodejs -> node)."""
    if exe in ("py", "pythonw") or re.fullmatch(r"python[\d.]*", exe):
        return "python"
    if exe == "nodejs":
        return "node"
    return exe


def _e_lanciatore(nome: str) -> bool:
    return nome in LANCIATORI or re.fullmatch(r"python[\d.]*", nome) is not None


def _senza_versione(nome: str) -> str:
    """mcp-x@1.2 -> mcp-x, @scope/x@latest -> @scope/x, mcp-x==1.0 / mcp-x[extra] -> mcp-x."""
    nome = re.sub(r"(?<=.)@[^/@]*$", "", nome)
    return re.split(r"[=<>!~\[]", nome, maxsplit=1)[0] or nome


def _nome_da_token(token: str) -> tuple[str, str]:
    """(nome, estensione) del token: il nome base senza estensione, oppure, dentro node_modules,
    il pacchetto (@scope/nome o nome). Le cartelle del percorso non contano mai."""
    t = token.strip("\"'").replace("\\", "/").rstrip("/").lower()
    if "node_modules/" in t:
        seg = [s for s in t.rsplit("node_modules/", 1)[1].split("/") if s]
        if seg:
            if seg[0].startswith("@") and len(seg) > 1:
                return f"{seg[0]}/{seg[1]}", ""
            return seg[0], ""
    if t.startswith("@") and t.count("/") == 1:          # pacchetto npm con scope
        return _senza_versione(t), ""
    base = _base(t)
    radice, ext = os.path.splitext(base)
    if ext in ESTENSIONI_FILE:
        return radice, ext
    return _senza_versione(base), ""


def _parti_cmd(resto: list[str]) -> list[str]:
    """Argomenti di cmd spezzati in parole: cmd /d /s /c "npx -y @x/y" -> /d /s /c npx -y @x/y.
    Toglie i ^ di escape di cmd (npx ^-y^ ^@x/y^ -> npx -y @x/y; ^^ -> ^)."""
    testo = re.sub(r"\^(.?)", r"\1", " ".join(resto))
    return testo.replace('"', " ").split()


def _espandi_cmd(cmdline: list[str]) -> list[str]:
    if cmdline and _famiglia(_nome_eseguibile(cmdline[0])) == "cmd":
        return cmdline[:1] + _parti_cmd(cmdline[1:])
    return cmdline


def _candidato(cmdline: list[str]) -> tuple[str, str | None] | None:
    """(token, lanciatore) che conta: l'eseguibile stesso (lanciatore None) oppure il primo argomento
    non-opzione dopo il lanciatore, saltando i valori delle opzioni note. None se non c'è un file."""
    lanciatore = None
    while cmdline:
        exe = _nome_eseguibile(cmdline[0])
        if not _e_lanciatore(exe):
            return cmdline[0], lanciatore
        fam = _famiglia(exe)
        resto = cmdline[1:]
        if fam == "cmd":
            resto = _parti_cmd(resto)
        sub = SOTTOCOMANDI.get(fam, set())
        con_valore = OPZIONI_CON_VALORE.get(fam, set())
        senza_file = OPZIONI_SENZA_FILE.get(fam, set())
        salta = False
        trovato = None
        for i, tok in enumerate(resto):
            if salta:
                salta = False
                continue
            if tok.startswith("-"):
                if tok in senza_file:
                    return None
                salta = tok in con_valore
                continue
            if fam == "cmd" and re.fullmatch(r"/[a-zA-Z]", tok):
                continue
            if tok.lower() in sub:
                continue
            trovato = i
            break
        if trovato is None:
            return None
        cli = CLI_NODE.get(_base(resto[trovato])) if fam == "node" else None
        if cli:
            cmdline = [cli] + resto[trovato + 1:]
            lanciatore = cli
            continue
        lanciatore = fam
        cmdline = resto[trovato:]
        if not _e_lanciatore(_nome_eseguibile(cmdline[0])) or fam == "docker":
            return cmdline[0], fam
    return None


def _nome_server(cmdline: list[str]) -> str | None:
    """Il nome con cui si riconosce un server: nome base del file (senza estensione), pacchetto
    dentro node_modules, pacchetto npm/PyPI o immagine docker. None se non c'è o è un file di dati."""
    c = _candidato(cmdline)
    if c is None:
        return None
    token, lanciatore = c
    if lanciatore == "docker":
        immagine = token.lower()
        return re.sub(r":[^/:]*$", "", immagine.split("@", 1)[0])
    nome, ext = _nome_da_token(token)
    if ext in ESTENSIONI_DATI:
        return None
    return nome


def _nome_mcp(nome: str) -> bool:
    """Il nome è MCP: 'mcp' come parola, all'inizio o alla fine, oppure una parola di MCP_STDIO_DUPES_EXTRA."""
    n = nome.lower()
    if any(p in n for p in _parole_extra()):
        return True
    parole = [w for w in re.split(r"[-_/.@:\s]+", n) if w]
    if "mcp" in parole or "modelcontextprotocol" in parole:
        return True
    ultimo = parole[-1] if parole else ""
    return ultimo.startswith("mcp") or ultimo.endswith("mcp") or n.startswith("mcp")


def _e_client(nome: str, cmdline: list[str]) -> bool:
    return (nome or "").lower().removesuffix(".exe") in CLIENT_NOTI or _nome_eseguibile(cmdline[0]) in CLIENT_NOTI


def _sembra_mcp(nome: str, cmdline: list[str], firme: list[list[str]] = ()) -> bool:
    """Conta solo il nome dell'eseguibile o del primo argomento non-opzione dopo il lanciatore,
    oppure la corrispondenza con una voce delle config dei client (firme)."""
    if not cmdline or _e_client(nome, cmdline):
        return False
    n = _nome_server(cmdline)
    if n is not None and _nome_mcp(n):
        return True
    return any(_corrisponde(f, cmdline) for f in firme)


def _e_intermedio(p: dict) -> bool:
    """Processo che sta tra il client e il server senza essere il client: cmd /c, sh -c,
    npx/uvx/npm e node npx-cli.js."""
    cmd = p.get("cmdline") or []
    if not cmd:
        return False
    exe = _famiglia(_nome_eseguibile(cmd[0]))
    if exe == "cmd":
        return any(t.lower() in ("/c", "/k") for t in cmd[1:4])
    if exe in SHELL:
        return "-c" in cmd[1:3]
    if exe in ("npx", "npm", "pnpm", "uvx", "uv", "bunx"):
        return True
    if exe == "node":
        return any(_base(t) in CLI_NODE for t in cmd[1:3])
    return False


# ---------------------------------------------------------------- oscuramento

PAROLE_SEGRETE = ("key", "token", "secret", "password", "passwd", "pwd", "auth", "credential")
PAROLE_INTERE = {
    "key", "keys", "token", "tokens", "secret", "secrets", "password", "passwords", "passwd", "pwd",
    "credential", "credentials", "auth", "apikey", "apikeys", "authtoken", "accesstoken", "apitoken",
    "privatekey", "secretkey", "clientsecret",
}
PAROLE_QUERY = ("key", "token", "secret", "password", "auth", "apikey", "api_key", "access", "code",
                "sig", "signature")
_SEGRETE_RE = "|".join(PAROLE_SEGRETE)
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

# Opzioni dopo le quali c'è sempre un valore, anche se inizia con "-".
PAROLE_SEMPRE_VALORE = {"password", "passwords", "passwd", "pwd", "secret", "secrets", "passphrase"}
_FORMA_OPZIONE = re.compile(r"--?[A-Za-z][\w-]*")

# Credenziali negli URL: fino all'ultima @ prima di ? # o spazio (la password può contenere @ e /).
_URL = re.compile(r"(://)([^\s?#]*)@")
_PORTA = re.compile(r"[^:]*:\d{1,5}")
_QUERY = re.compile(r"([?&])([^=&#\s?]+)=([^&#\s]*)")
# Qualunque "Nome: valore" in cui il nome contiene una parola segreta (X-Custom-Token, CONTEXT7_API_KEY...).
_INTESTAZIONE = re.compile(
    r"(?i)(?<![\w-])([A-Za-z][\w-]*)(\s*:\s*)"
    r"(?:(bearer|basic|token|digest)\s+)?([^\s\"',;]+)")
_BEARER = re.compile(r"(?i)\b(bearer)(\s+)([^\s\"',;]+)")
_BASIC = re.compile(r"(?i)\b(basic)(\s+)([A-Za-z0-9+/]{6,}=*)(?![\w+/=])")
_JSON = re.compile(r'("([^"\\]*)"\s*:\s*)("(?:[^"\\]|\\.)*"|[^\s,}\]]+)')
_CONNESSIONE = re.compile(r"(^|;)(\s*)([^=;]+?)(\s*=\s*)([^;]*)")
_ASSEGNAZIONE = re.compile(r"(?<![\w-])([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|[^\s;&|\"']*)")
_OPZIONE_IN_TESTO = re.compile(r"(?<![\w-])(--?[A-Za-z][\w-]*)(=|\s+)(\"[^\"]*\"|'[^']*'|[^\s\"']+)")
_UUID_DOPO_NOME = re.compile(
    r"(?i)((?:" + _SEGRETE_RE + r")[\w-]*[\"']?\s*[:=\s]\s*[\"']?)(" + _UUID + r")")
_CHIAVI = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}"
    r"|glpat-[A-Za-z0-9_-]{8,}|xox[a-zA-Z]-[A-Za-z0-9-]{4,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}"
    r"|hf_[A-Za-z0-9]{20,}|npm_[A-Za-z0-9]{20,})")
_ESADECIMALE = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+=_-])[A-Za-z0-9+=_-]{32,}(?![A-Za-z0-9+=_-])")
_NOMI_INTESTAZIONE = {"authorization:", "proxy-authorization:", "x-api-key:", "api-key:", "x-auth-token:"}
_SCHEMI = {"bearer", "basic", "token", "digest"}


def _segreto(nome: str) -> bool:
    """Il nome contiene una parola segreta (anche come parte di una parola: per valori dopo '=')."""
    n = nome.lower()
    return any(p in n for p in PAROLE_SEGRETE)


def _parole(nome: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", nome.lstrip("-"))
    return [w for w in re.split(r"[-_.\s]+", s.lower()) if w]


def _opzione_segreta(nome: str) -> bool:
    """L'opzione contiene una parola segreta INTERA (--api-key sì, --author e --no-auth no)."""
    if nome.lower().startswith("--no-"):
        return False
    return any(w in PAROLE_INTERE for w in _parole(nome))


def _base64_lungo(m: re.Match) -> str:
    s = m.group(0)
    if any(c.isdigit() for c in s) and any(c.isupper() for c in s) and any(c.islower() for c in s):
        return "***"
    return s


def _sub_query(m: re.Match) -> str:
    nome = m.group(2).lower()
    if any(p in nome for p in PAROLE_QUERY):
        return f"{m.group(1)}{m.group(2)}=***"
    return m.group(0)


def _sub_url(m: re.Match) -> str:
    """m.group(2) va da :// all'ultima @ prima di ? # o spazio. Se contiene una / decide se è ancora
    la password (u:pa/ss@host) o già il percorso (https://host/p@x)."""
    info = m.group(2)
    if "/" not in info:
        return "://***@"
    primo = info.split("/", 1)[0]
    if "@" in primo:                       # u:p@host/p@x: le credenziali finiscono prima del primo /
        return "://***@" + info[primo.rindex("@") + 1:] + "@"
    if ":" in primo and not _PORTA.fullmatch(primo):   # u:pa/ss@host: la / è nella password
        return "://***@"
    return m.group(0)                      # https://host[:porta]/percorso@x: niente credenziali


def _valore_dopo_opzione(nome: str, valore: str) -> bool:
    """Il token dopo un'opzione segreta è il suo valore? Sempre dopo --password/--secret (anche se
    inizia con '-'); dopo le altre, se non ha la forma di un'altra opzione."""
    if not valore.startswith("-"):
        return True
    if any(w in PAROLE_SEMPRE_VALORE for w in _parole(nome)):
        return True
    return _FORMA_OPZIONE.fullmatch(valore) is None


def _sub_intestazione(m: re.Match) -> str:
    if not _segreto(m.group(1)):
        return m.group(0)
    schema = f"{m.group(3)} " if m.group(3) else ""
    return f"{m.group(1)}{m.group(2)}{schema}***"


def _sub_json(m: re.Match) -> str:
    if not _segreto(m.group(2)):
        return m.group(0)
    return m.group(1) + ('"***"' if m.group(3).startswith('"') else "***")


def _sub_connessione(m: re.Match) -> str:
    if not _segreto(m.group(3)):
        return m.group(0)
    return f"{m.group(1)}{m.group(2)}{m.group(3)}{m.group(4)}***"


def _sub_assegnazione(m: re.Match) -> str:
    return f"{m.group(1)}=***" if _segreto(m.group(1)) else m.group(0)


def _sub_opzione(m: re.Match) -> str:
    nome, sep, valore = m.group(1), m.group(2), m.group(3)
    if sep == "=":
        segreta = _segreto(nome)
    else:
        segreta = _opzione_segreta(nome) and _valore_dopo_opzione(nome, valore)
    return f"{nome}{sep}***" if segreta else m.group(0)


def _oscura_testo(s: str) -> str:
    s = _URL.sub(_sub_url, s)
    s = _QUERY.sub(_sub_query, s)
    s = _INTESTAZIONE.sub(_sub_intestazione, s)
    s = _BEARER.sub(r"\1\2***", s)
    s = _BASIC.sub(r"\1\2***", s)
    s = _JSON.sub(_sub_json, s)
    if ";" in s and "=" in s:
        s = _CONNESSIONE.sub(_sub_connessione, s)
    s = _ASSEGNAZIONE.sub(_sub_assegnazione, s)
    s = _OPZIONE_IN_TESTO.sub(_sub_opzione, s)
    s = _UUID_DOPO_NOME.sub(r"\1***", s)
    s = _CHIAVI.sub("***", s)
    s = _ESADECIMALE.sub("***", s)
    return _BASE64.sub(_base64_lungo, s)


def oscura_args(tokens: list[str]) -> list[str]:
    """Copia dei token con segreti sostituiti da '***'.

    Dopo un'opzione segreta senza '=' (--api-key, --token) si oscura l'argomento successivo, ma solo
    se non è un'altra opzione né il nome del pacchetto/script del server."""
    c = _candidato(tokens)
    protetto = c[0] if c else None
    out: list[str] = []
    prossimo = ""        # nome dell'opzione/intestazione segreta il cui valore è il token successivo
    for t in tokens:
        if prossimo:
            prec, prossimo = prossimo, ""
            if t.lower() in _SCHEMI:          # Authorization: Bearer <valore>
                out.append(t)
                prossimo = prec
                continue
            if t != protetto and _valore_dopo_opzione(prec, t):
                out.append("***")
                continue
        if t.startswith("-") and len(t) > 1 and not t.startswith("-----"):
            nome, sep, valore = t.partition("=")
            if sep:
                out.append(nome + "=***" if _segreto(nome) else nome + "=" + _oscura_testo(valore))
            elif " " in t:
                out.append(_oscura_testo(t))
            else:
                out.append(t)
                prossimo = nome if _opzione_segreta(nome) else ""
            continue
        out.append(_oscura_testo(t))
        basso = t.strip().lower()
        if basso in ("bearer", "basic") or basso in _NOMI_INTESTAZIONE or (
                basso.endswith(":") and _segreto(basso[:-1]) and re.fullmatch(r"[a-z][\w-]*:", basso)):
            prossimo = basso.rstrip(":") or "header"
    return out


def oscura(tokens: list[str]) -> str:
    """Riga di comando oscurata."""
    return " ".join(oscura_args(tokens))


# ---------------------------------------------------------------- processi

class _Processi(list):
    """Elenco dei processi con gli avvisi della lettura (lettura interrotta a metà)."""

    def __init__(self, *args):
        super().__init__(*args)
        self.avvisi: list[str] = []


def _tutti_processi() -> list[dict]:
    """Istantanea di tutti i processi leggibili (senza memoria). Isolata per poterla sostituire nei test.
    Se l'iterazione stessa si interrompe restituisce i processi letti fin lì, con un avviso."""
    out = _Processi()
    try:
        for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "create_time"]):
            try:
                info = p.info
                out.append({
                    "pid": info["pid"],
                    "ppid": info.get("ppid") or 0,
                    "nome": info.get("name") or "",
                    "cmdline": [str(a) for a in (info.get("cmdline") or [])],
                    "avvio": info.get("create_time") or 0.0,
                })
            except (psutil.Error, OSError, KeyError, TypeError, AttributeError):
                continue
    except Exception as e:  # noqa: BLE001 - un errore di psutil non deve far cadere lo strumento
        out.avvisi.append(f"process list interrupted ({type(e).__name__}): only the {len(out)} "
                          "processes read before the error are included")
    return out


def _avvisi(tutti: list[dict]) -> list[str]:
    return list(getattr(tutti, "avvisi", []))


def _ram(pid: int) -> tuple[float, str, int]:
    """(MB, misura, processi non misurati) del processo e dei suoi figli.

    Per ogni processo USS se possibile, altrimenti RSS; se falliscono entrambe il processo è
    'non misurato'. La misura è 'uss' solo se tutti i processi sono stati misurati in USS."""
    try:
        radice = psutil.Process(pid)
    except psutil.Error:
        return 0.0, MISURA_PARZIALE, 1
    procs = [radice]
    try:
        procs += radice.children(recursive=True)
    except psutil.Error:
        pass
    totale = 0
    rss = 0
    non_misurati = 0
    for p in procs:
        try:
            totale += p.memory_full_info().uss
            continue
        except (psutil.Error, AttributeError, NotImplementedError, OSError):
            pass
        try:
            totale += p.memory_info().rss
            rss += 1
        except (psutil.Error, AttributeError, NotImplementedError, OSError):
            non_misurati += 1
    if non_misurati:
        misura = MISURA_PARZIALE
    else:
        misura = MISURA_RSS if rss else "uss"
    return round(totale / (1024 * 1024), 1), misura, non_misurati


def _contesto(p: dict) -> tuple[str | None, str | None]:
    """(cwd, impronta dell'ambiente) del processo; None se non leggibili. L'ambiente non esce mai:
    se ne usa solo l'hash. Nei test i valori arrivano da p['cwd'] e p['environ']."""
    if "cwd" in p or "environ" in p:
        cwd, env = p.get("cwd"), p.get("environ")
    else:
        try:
            proc = psutil.Process(p["pid"])
        except psutil.Error:
            return None, None
        try:
            cwd = proc.cwd()
        except (psutil.Error, OSError, AttributeError, NotImplementedError):
            cwd = None
        try:
            env = proc.environ()
        except (psutil.Error, OSError, AttributeError, NotImplementedError):
            env = None
    if env is None:
        return cwd, None
    testo = json.dumps(sorted((str(k), str(v)) for k, v in env.items()))
    return cwd, hashlib.sha256(testo.encode("utf-8")).hexdigest()


def _server(tutti: list[dict] | None = None) -> tuple[list[dict], dict[int, dict]]:
    tutti = _tutti_processi() if tutti is None else tutti
    per_pid = {p["pid"]: p for p in tutti}
    firme = _firme_config()
    server = [p for p in tutti if _sembra_mcp(p["nome"], p["cmdline"], firme)]
    for p in server:
        if "mb" not in p:
            p["mb"], p["misura"], p["non_misurati"] = _ram(p["pid"])
        p.setdefault("misura", "uss")
        p.setdefault("non_misurati", 0)
    return server, per_pid


def _riga(p: dict) -> str:
    """Riga di comando ORIGINALE: solo per raggruppare, mai restituita."""
    return " ".join(p["cmdline"])


def _avvio(ts: float) -> str | None:
    """Ora di avvio leggibile (ora locale, ISO 8601)."""
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError, TypeError):
        pass
    try:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def _misura(procs: list[dict]) -> str:
    if any(p.get("non_misurati") or p.get("misura") == MISURA_PARZIALE for p in procs):
        return MISURA_PARZIALE
    return "uss" if all(p.get("misura", "uss") == "uss" for p in procs) else MISURA_RSS


def _non_misurati(procs: list[dict]) -> int:
    return sum(p.get("non_misurati", 0) for p in procs)


def _padre_valido(p: dict, per_pid: dict[int, dict]) -> dict | None:
    """Il padre se esiste ed è davvero il suo (su Windows un padre più giovane è un PID riciclato)."""
    if p["ppid"] == p["pid"]:
        return None
    padre = per_pid.get(p["ppid"])
    if padre is None:
        return None
    if _windows() and padre["avvio"] and p["avvio"] and padre["avvio"] > p["avvio"]:
        return None
    return padre


def _antenati(p: dict, per_pid: dict[int, dict]):
    """Padre, nonno, ... finché la catena è valida (senza cicli)."""
    visti = {p["pid"]}
    corrente = p
    while True:
        padre = _padre_valido(corrente, per_pid)
        if padre is None or padre["pid"] in visti:
            return
        visti.add(padre["pid"])
        yield padre
        corrente = padre


def _radice_di(p: dict, per_pid: dict[int, dict], pid_server: set[int]) -> dict:
    """Il server più in alto nella catena di p (p stesso se nessun antenato è un server)."""
    radice = p
    for a in _antenati(p, per_pid):
        if a["pid"] in pid_server:
            radice = a
    return radice


def _radici(server: list[dict], per_pid: dict[int, dict]) -> list[dict]:
    """Server senza NESSUN antenato server: wrapper e figli (anche con processi intermedi non MCP
    come cmd /c, sh -c, node npx-cli.js) contano una volta sola."""
    pid_server = {p["pid"] for p in server}
    return [p for p in server
            if not any(a["pid"] in pid_server for a in _antenati(p, per_pid))]


def _e_init(p: dict) -> bool:
    return p["pid"] == 1 or p["nome"].lower().removesuffix(".exe") in INIT_NOMI


def _stato_client(p: dict, per_pid: dict[int, dict], pid_server: set[int]) -> tuple[str, dict | None]:
    """Risale i padri saltando server e processi intermedi.

    ("vivo", client); ("servizio", padre) se si arriva a init/launchd/systemd (PID 1): può essere un
    servizio avviato apposta; ("orfano", None) se il padre non esiste più o il PID è stato riciclato."""
    corrente = p
    for a in _antenati(p, per_pid):
        corrente = a
        if _e_init(a):
            return "servizio", a
        if a["pid"] in pid_server or _e_intermedio(a):
            continue
        return "vivo", a
    if corrente["ppid"] == 1 and 1 not in per_pid:     # PID 1 non leggibile nell'istantanea
        return "servizio", None
    return "orfano", None


def _client_vivo(p: dict, per_pid: dict[int, dict], pid_server: set[int]) -> dict | None:
    """Il client vivo, o None (orfano o servizio)."""
    stato, client = _stato_client(p, per_pid, pid_server)
    return client if stato == "vivo" else None


def _discendenti(pid: int, per_pid: dict[int, dict]) -> list[int]:
    """PID dei figli (e dei loro figli) dall'istantanea, in ordine di livello."""
    figli: dict[int, list[int]] = {}
    for q in per_pid.values():
        if _padre_valido(q, per_pid) is not None:
            figli.setdefault(q["ppid"], []).append(q["pid"])
    out: list[int] = []
    coda = sorted(figli.get(pid, []))
    while coda:
        f = coda.pop(0)
        if f in out or f == pid:
            continue
        out.append(f)
        coda += sorted(figli.get(f, []))
    return out


def _comando_orfano(pid: int, per_pid: dict[int, dict]) -> tuple[str, list[int]]:
    """(comando, PID elencati): il processo e i discendenti, scritti esplicitamente. Su Windows niente
    /T: taskkill segue i PID dei padri anche quando sono stati riassegnati."""
    pids = [pid] + _discendenti(pid, per_pid)
    if _windows():
        return "taskkill /F " + " ".join(f"/PID {x}" for x in pids), pids
    return " ".join(["kill"] + [str(x) for x in pids]), pids


def _gruppi_duplicati(server: list[dict], per_pid: dict[int, dict], min_copie: int = 2) -> list[dict]:
    """Gruppi di copie: stessa riga di comando + stesso client vivo + stessa cwd + stessa impronta
    dell'ambiente. Se cwd o ambiente non si leggono il gruppo è da verificare."""
    pid_server = {p["pid"] for p in server}
    gruppi: dict[tuple, dict] = {}
    for p in _radici(server, per_pid):
        client = _client_vivo(p, per_pid, pid_server)
        if client is None:
            continue
        cwd, impronta = _contesto(p)
        chiave = (_riga(p), client["pid"], cwd, impronta)
        g = gruppi.setdefault(chiave, {"client": client, "procs": [], "da_verificare": False})
        g["procs"].append(p)
        if cwd is None or impronta is None:
            g["da_verificare"] = True
    return [g for g in gruppi.values() if len(g["procs"]) >= max(min_copie, 2)]


# ---------------------------------------------------------------- strumenti

def _con_avvisi(risposta: dict, tutti: list[dict]) -> dict:
    avvisi = _avvisi(tutti)
    if avvisi:
        risposta["avvisi"] = risposta.get("avvisi", []) + avvisi
    return risposta


@app.tool(annotations=SOLA_LETTURA)
def elenca_server(min_mb: float = 0) -> dict:
    """List the processes that look like stdio MCP servers.

    For each one: pid, name, start time, command (redacted: keys, tokens and passwords become ***),
    parent pid and name, memory in MB (children included). min_mb: only processes using at least
    this many MB. mb_totali counts each wrapper -> server chain once. Read-only."""
    tutti = _tutti_processi()
    server, per_pid = _server(tutti)
    radici = {p["pid"] for p in _radici(server, per_pid)}
    elenco = []
    for p in server:
        if p["mb"] < min_mb:
            continue
        padre = per_pid.get(p["ppid"])
        elenco.append({
            "pid": p["pid"], "nome": p["nome"], "avvio": _avvio(p["avvio"]),
            "comando": oscura(p["cmdline"]), "mb": p["mb"], "misura": p["misura"],
            "ppid": p["ppid"], "padre": padre["nome"] if padre else None,
        })
    elenco.sort(key=lambda x: -x["mb"])
    visibili = [p for p in server if p["mb"] >= min_mb and p["pid"] in radici]
    return _con_avvisi({
        "totale": len(elenco), "mb_totali": round(sum(p["mb"] for p in visibili), 1),
        "misura": _misura(server), "non_misurati": _non_misurati(server), "server": elenco,
    }, tutti)


@app.tool(annotations=SOLA_LETTURA)
def trova_duplicati(min_copie: int = 2) -> dict:
    """Copies of the same server under the same live client, with the extra RAM.

    A group is: same command line, same live client, same working directory and same environment
    fingerprint (a hash, never returned), so two config entries with the same command but different
    tokens or folders are not duplicates. If cwd or environment cannot be read the group has
    da_verificare: true. For each group with at least min_copie copies: the copies (pid, avvio, mb)
    and mb_in_piu (all copies but the largest). It never picks a copy to keep and proposes no
    command, because which copy the client uses is unknown: it advises restarting the client."""
    tutti = _tutti_processi()
    server, per_pid = _server(tutti)
    risultato = []
    tutte: list[dict] = []
    for g in _gruppi_duplicati(server, per_pid, min_copie):
        procs = sorted(g["procs"], key=lambda x: (x["avvio"], x["pid"]))
        tutte += procs
        mb = [x["mb"] for x in procs]
        nome_client = g["client"]["nome"]
        risultato.append({
            "comando": oscura(procs[0]["cmdline"]),
            "client": {"pid": g["client"]["pid"], "nome": nome_client},
            "numero_copie": len(procs),
            "copie": [{"pid": x["pid"], "avvio": _avvio(x["avvio"]), "mb": x["mb"]} for x in procs],
            "mb_totali": round(sum(mb), 1),
            "mb_in_piu": round(sum(mb) - max(mb), 1),
            "da_verificare": g["da_verificare"],
            "misura": _misura(procs),
            "consiglio": f"restart the client ({nome_client}) to drop the extra copies",
        })
    risultato.sort(key=lambda g: -g["mb_in_piu"])
    return _con_avvisi({
        "gruppi": risultato,
        "mb_in_piu_totali": round(sum(g["mb_in_piu"] for g in risultato), 1),
        "misura": _misura(tutte) if tutte else "uss",
        "non_misurati": _non_misurati(tutte),
        "nota": "Closes nothing and proposes no command to close copies: restart the client shown in each group.",
    }, tutti)


@app.tool(annotations=SOLA_LETTURA)
def trova_orfani() -> dict:
    """Find stdio MCP servers left without a client, with their RAM and a command to close them.

    True orphan: the parent no longer exists or, on Windows, its PID was recycled by a newer
    process. It gets a comando_proposto to run by hand that lists the process and its descendants
    explicitly (taskkill /F /PID a /PID b ... on Windows, kill a b ... on macOS and Linux) and
    'processi' with the name and start time of EVERY listed PID, to check before running it.
    If the parent is init/launchd/systemd (PID 1) it may be a service started on purpose
    (LaunchAgent, systemd --user, MCP gateway): da_verificare: true, a motivo, and no comando_proposto.
    Intermediate processes (npx, uvx, cmd /c, sh -c) are skipped while walking up the chain.
    Never kills anything."""
    tutti = _tutti_processi()
    server, per_pid = _server(tutti)
    pid_server = {p["pid"] for p in server}
    orfani = []
    trovati = []
    for p in _radici(server, per_pid):
        stato, padre = _stato_client(p, per_pid, pid_server)
        if stato == "vivo":
            continue
        trovati.append(p)
        voce = {
            "pid": p["pid"], "nome": p["nome"], "avvio": _avvio(p["avvio"]),
            "comando": oscura(p["cmdline"]), "mb": p["mb"], "ppid": p["ppid"], "misura": p["misura"],
            "da_verificare": stato == "servizio",
        }
        if stato == "servizio":
            voce["motivo"] = MOTIVO_SERVIZIO
            voce["padre"] = padre["nome"] if padre else None
        else:
            comando, pids = _comando_orfano(p["pid"], per_pid)
            voce["comando_proposto"] = comando
            voce["processi"] = [
                {"pid": x, "nome": per_pid[x]["nome"] if x in per_pid else None,
                 "avvio": _avvio(per_pid[x]["avvio"]) if x in per_pid else None}
                for x in pids]
        orfani.append(voce)
    return _con_avvisi({
        "orfani": orfani, "mb_totali": round(sum(o["mb"] for o in orfani), 1),
        "misura": _misura(trovati) if trovati else "uss",
        "non_misurati": _non_misurati(trovati),
        "nota": NOTA_PID + " Entries with da_verificare: true have a parent that is init/launchd/systemd: "
                "they may be services started on purpose, so no command is proposed.",
    }, tutti)


# ---------------------------------------------------------------- configurazione

def _percorso_config(client: str) -> Path:
    home = Path.home()
    if client == "claude":
        env = os.environ.get("MCP_STDIO_DUPES_CLAUDE_CONFIG")
        if env:
            return Path(env)
        cartella = os.environ.get("CLAUDE_CONFIG_DIR")
        return (Path(cartella) if cartella else home) / ".claude.json"
    env = os.environ.get("MCP_STDIO_DUPES_CODEX_CONFIG")
    if env:
        return Path(env)
    codex_home = os.environ.get("CODEX_HOME")
    return (Path(codex_home) if codex_home else home / ".codex") / "config.toml"


def _percorsi_claude_desktop() -> list[Path]:
    env = os.environ.get("MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG")
    if env:
        return [Path(env)]
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        percorsi = [base / "Claude" / "claude_desktop_config.json"]
        locale = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        try:   # installazione MSIX (Microsoft Store)
            percorsi += sorted((locale / "Packages").glob(
                "Claude_*/LocalCache/Roaming/Claude/claude_desktop_config.json"))
        except OSError:
            pass
        return percorsi
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"]
    return [home / ".config" / "Claude" / "claude_desktop_config.json"]


def _voci(contenitore, chiave: str, dove: str, problemi: list[str]) -> dict:
    """contenitore[chiave] se è un oggetto; altrimenti registra il problema e restituisce {}."""
    valore = contenitore.get(chiave)
    if valore is None:
        return {}
    if not isinstance(valore, dict):
        problemi.append(f"{dove}: '{chiave}' must be an object, not {type(valore).__name__}")
        return {}
    return valore


def _estrai(voci: dict, origine: str, dove: str, problemi: list[str]) -> list[dict]:
    out = []
    for nome, voce in voci.items():
        if not isinstance(voce, dict):
            problemi.append(f"{dove}: server '{nome}' must be an object")
            continue
        comando = voce.get("command")
        if not comando:
            continue  # server non stdio (url...)
        if not isinstance(comando, str):
            problemi.append(f"{dove}: server '{nome}' has a 'command' that is not a string")
            continue
        args = voce.get("args", [])
        if args is None:
            args = []
        if not isinstance(args, list):
            problemi.append(f"{dove}: server '{nome}' has 'args' of type {type(args).__name__}, a list is required")
            continue
        out.append({"nome": str(nome), "firma": [comando] + [str(a) for a in args], "origine": origine})
    return out


def _carica(client: str, percorso: Path, dove: str, problemi: list[str]):
    """Contenuto del file (BOM ammesso) o None, con il problema registrato."""
    try:
        testo = percorso.read_text(encoding="utf-8-sig")
        dati = tomllib.loads(testo) if client == "codex" else json.loads(testo)
    except (ValueError, OSError) as e:
        problemi.append(f"cannot read {dove}: {type(e).__name__}")
        return None
    if not isinstance(dati, dict):
        problemi.append(f"{dove}: the root must be an object, not {type(dati).__name__}")
        return None
    return dati


def _leggi_file(client: str, percorso: Path, etichetta: str, problemi: list[str],
                letti: list[str]) -> list[dict]:
    """Server stdio di un file di config. Ogni problema di struttura va in `problemi`, mai eccezioni.
    Per Claude Code legge anche i .mcp.json dei progetti elencati in .claude.json."""
    dove = f"{etichetta} ({percorso})"
    dati = _carica(client, percorso, dove, problemi)
    if dati is None:
        return []
    letti.append(str(percorso))
    if client == "codex":
        return _estrai(_voci(dati, "mcp_servers", dove, problemi), etichetta, dove, problemi)
    out = _estrai(_voci(dati, "mcpServers", dove, problemi), etichetta, dove, problemi)
    if etichetta == "Claude Code":
        progetti = _voci(dati, "projects", dove, problemi)
        for nome_progetto, progetto in progetti.items():
            if not isinstance(progetto, dict):
                problemi.append(f"{dove}: project '{nome_progetto}' must be an object")
                continue
            sotto = f"{dove}, project {nome_progetto}"
            out += _estrai(_voci(progetto, "mcpServers", sotto, problemi),
                           f"Claude Code, project {nome_progetto}", sotto, problemi)
            mcp_json = Path(nome_progetto) / ".mcp.json"
            if not _e_file(mcp_json):
                continue
            dove_mcp = f"Claude Code, project {nome_progetto} ({mcp_json})"
            dati_mcp = _carica(client, mcp_json, dove_mcp, problemi)
            if dati_mcp is None:
                continue
            letti.append(str(mcp_json))
            out += _estrai(_voci(dati_mcp, "mcpServers", dove_mcp, problemi),
                           f"Claude Code, project {nome_progetto} (.mcp.json)", dove_mcp, problemi)
    return out


def _fonti(client: str) -> list[tuple[str, Path]]:
    """(etichetta, percorso) dei file di config letti per il client."""
    if client == "codex":
        return [("Codex", _percorso_config("codex"))]
    fonti = [("Claude Code", _percorso_config("claude"))]
    return fonti + [("Claude Desktop", p) for p in _percorsi_claude_desktop()]


def _firme_config() -> list[list[str]]:
    """[comando, *argomenti] delle voci stdio di tutte le config lette (claude e codex), per
    riconoscere i server senza 'mcp' nel nome. Solo voci con un file o un pacchetto (una voce
    'python' senza argomenti non deve far sembrare server ogni python). Mai eccezioni."""
    firme: list[list[str]] = []
    for client in ("claude", "codex"):
        try:
            fonti = _fonti(client)
        except (OSError, ValueError, RuntimeError):
            continue
        for etichetta, percorso in fonti:
            if not _e_file(percorso):
                continue
            for voce in _leggi_file(client, percorso, etichetta, [], []):
                f = voce["firma"]
                if f not in firme and _nome_server(f) is not None:
                    firme.append(f)
    return firme


def _e_file(percorso: Path) -> bool:
    """Path.is_file() senza eccezioni (PermissionError e altri OSError = non leggibile)."""
    try:
        return percorso.is_file()
    except (OSError, ValueError):
        return False


def _e_percorso(t: str) -> bool:
    return ("/" in t or "\\" in t) and not (t.startswith("@") and t.count("/") == 1 and "\\" not in t)


def _norm(token: str) -> str:
    """Token confrontabile. I percorsi restano INTERI, con separatori uniformi (/) e, su Windows,
    in minuscolo (C:/a/mcp-a/dist/index.js e C:/b/mcp-b/dist/index.js sono diversi). I pacchetti con
    scope restano interi senza versione (@a/server-memory@1 -> @a/server-memory); il resto in minuscolo."""
    t = token.strip("\"'")
    if _e_percorso(t):
        p = re.sub(r"(?<!^)/{2,}", "/", t.replace("\\", "/"))
        p = p.rstrip("/") or p
        return p.lower() if _windows() else p
    if t.startswith("@") and t.count("/") == 1:
        return _senza_versione(t.lower())
    return t.lower()


def _norm_comando(token: str, intero: bool) -> str:
    """Il comando: percorso intero (se la config dà un percorso) o solo il nome; senza .exe/.cmd/..."""
    t = token.strip("\"'")
    if intero:
        n = _norm(t)
        radice, ext = os.path.splitext(n)
        return radice if ext.lower() in ESTENSIONI_ESEGUIBILI else n
    return os.path.splitext(_base(t))[0]


def _non_opzione(toks: list[str], i: int, con_valore: set[str]) -> int:
    """Indice del primo token non-opzione da i in poi (saltando i valori delle opzioni note)."""
    while i < len(toks):
        t = toks[i]
        if t.startswith("-"):
            i += 2 if t in con_valore else 1
            continue
        return i
    return len(toks)


def _forma_pacchetto(cmdline: list[str]) -> list[str] | None:
    """[lanciatore, pacchetto, *argomenti] per le catene npx e uvx, altrimenti None.

    npx: npx, npm exec/x, node npx-cli.js, node npm-cli.js exec/x e il node del pacchetto nella
    cache di npx (.../_npx/<hash>/node_modules/<pacchetto>/...). uvx: uvx, uv tool run, uv tool uvx.
    Davanti possono esserci cmd /c (anche con i ^ di escape). Le opzioni del lanciatore non contano;
    il pacchetto è senza versione (@latest, @1.2.3, ==0.1.0) ma con lo scope."""
    toks = _espandi_cmd([t.strip("\"'") for t in cmdline])
    i = 0
    tipo = None
    while i < len(toks) and tipo is None:
        fam = _famiglia(_nome_eseguibile(toks[i]))
        if fam == "cmd":
            i += 1
            while i < len(toks) and re.fullmatch(r"/[a-zA-Z]", toks[i]):
                i += 1
            continue
        if fam in ("npx", "uvx"):
            tipo, i = fam, i + 1
        elif fam == "npm":
            j = _non_opzione(toks, i + 1, set())
            if j >= len(toks) or toks[j].lower() not in ("exec", "x"):
                return None
            tipo, i = "npx", j + 1
        elif fam == "uv":
            j = _non_opzione(toks, i + 1, UV_CON_VALORE)
            k = _non_opzione(toks, j + 1, UV_CON_VALORE)
            if k >= len(toks) or toks[j].lower() != "tool" or toks[k].lower() not in ("run", "uvx"):
                return None
            tipo, i = "uvx", k + 1
        elif fam == "node":
            j = _non_opzione(toks, i + 1, OPZIONI_CON_VALORE["node"])
            if j >= len(toks):
                return None
            script = toks[j]
            cli = CLI_NODE.get(_base(script))
            if cli == "npx":
                tipo, i = "npx", j + 1
            elif cli == "npm":
                k = _non_opzione(toks, j + 1, set())
                if k >= len(toks) or toks[k].lower() not in ("exec", "x"):
                    return None
                tipo, i = "npx", k + 1
            elif "/_npx/" in script.replace("\\", "/").lower() and "node_modules" in script.lower():
                pacchetto, _ = _nome_da_token(script)
                return ["npx", pacchetto] + toks[j + 1:]
            else:
                return None
        else:
            return None
    if tipo is None:
        return None
    con_valore = OPZIONI_CON_VALORE[tipo]
    j = _non_opzione(toks, i, con_valore)
    if j >= len(toks):
        return None
    return [tipo, _senza_versione(toks[j].lower())] + toks[j + 1:]


def _sottosequenza(cercati: list[str], toks: list[str]) -> bool:
    i = 0
    for t in toks:
        if i < len(cercati) and t == cercati[i]:
            i += 1
    return i == len(cercati)


def _corrisponde(firma: list[str], cmdline: list[str]) -> bool:
    """Il processo corrisponde se contiene, in ordine, il comando e gli argomenti della config.
    Dopo cmd /c (o /d /s /c) il testo è spezzato in parole, come fa _candidato. Per npx e uvx si
    confrontano lanciatore, pacchetto (senza versione) e argomenti del server, su tutta la catena
    (cmd -> npx -> node del pacchetto)."""
    forma = _forma_pacchetto(firma)
    if forma is not None:
        processo = _forma_pacchetto(cmdline)
        if processo is None or processo[:2] != forma[:2]:
            return False
        return _sottosequenza([_norm(a) for a in forma[2:]], [_norm(t) for t in processo[2:]])
    cmdline = _espandi_cmd(cmdline)
    if not cmdline:
        return False
    if not _sottosequenza([_norm(a) for a in firma[1:]], [_norm(t) for t in cmdline]):
        return False
    intero = _e_percorso(firma[0].strip("\"'"))
    comando = _norm_comando(firma[0], intero)
    return any(_norm_comando(t, intero) == comando for t in cmdline)


@app.tool(annotations=SOLA_LETTURA)
def confronta_config(client: str = "claude") -> dict:
    """Read the MCP config of a client ('claude' or 'codex') and count the live copies of each server.

    claude: Claude Code ($CLAUDE_CONFIG_DIR/.claude.json or ~/.claude.json, with project servers and
    their .mcp.json files) and Claude Desktop (the platform's claude_desktop_config.json, on Windows
    also the MSIX install); each server says which file it comes from. codex:
    $CODEX_HOME/config.toml or ~/.codex/config.toml. 'duplicato' means the same as in
    trova_duplicati: several copies under the same live client (copies of different clients do not
    count). Path arguments are compared as whole paths. If the file is missing or malformed it
    returns a clear error. Commands and arguments are redacted."""
    client = (client or "").strip().lower()
    if client not in ("claude", "codex"):
        return {"errore": f"Client '{client}' is not supported: use 'claude' or 'codex'."}
    fonti = _fonti(client)
    if client == "codex":
        variabili = "MCP_STDIO_DUPES_CODEX_CONFIG"
    else:
        variabili = "MCP_STDIO_DUPES_CLAUDE_CONFIG or MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG"
    esistenti = [(e, p) for e, p in fonti if _e_file(p)]
    if not esistenti:
        cercati = ", ".join(str(p) for _, p in fonti)
        return {"errore": f"No {client} config file found (looked for: {cercati}). "
                          f"Set the path with {variabili}."}
    problemi: list[str] = []
    letti: list[str] = []
    configurati: list[dict] = []
    for etichetta, percorso in esistenti:
        configurati += _leggi_file(client, percorso, etichetta, problemi, letti)
    if not configurati and problemi:
        return {"errore": "; ".join(problemi)}

    # Stesso nome e stesso comando = un solo server (con tutte le origini); comando diverso = voci separate.
    unici: dict[tuple[str, tuple[str, ...]], dict] = {}
    for c in configurati:
        voce = unici.setdefault((c["nome"], tuple(c["firma"])), {**c, "origini": []})
        if c["origine"] not in voce["origini"]:
            voce["origini"].append(c["origine"])

    tutti = _tutti_processi()
    server, per_pid = _server(tutti)
    pid_server = {p["pid"] for p in server}
    per_radice = {p["pid"]: p for p in _radici(server, per_pid)}
    in_duplicato = {x["pid"] for g in _gruppi_duplicati(server, per_pid) for x in g["procs"]}
    righe = []
    for voce in unici.values():
        # Un wrapper e i suoi figli che corrispondono allo stesso server contano come una copia.
        copie = sorted({_radice_di(p, per_pid, pid_server)["pid"]
                        for p in server if _corrisponde(voce["firma"], p["cmdline"])})
        per_client: dict[int, dict] = {}
        orfane = 0
        for pid in copie:
            cl = _client_vivo(per_radice[pid], per_pid, pid_server) if pid in per_radice else None
            if cl is None:
                orfane += 1
                continue
            per_client.setdefault(cl["pid"], {"pid": cl["pid"], "nome": cl["nome"], "copie": 0})
            per_client[cl["pid"]]["copie"] += 1
        righe.append({
            "server": voce["nome"], "comando": oscura(voce["firma"]), "origine": voce["origini"],
            "copie_attive": len(copie), "pid": copie, "client": list(per_client.values()),
            "copie_orfane": orfane, "duplicato": any(pid in in_duplicato for pid in copie),
        })
    risposta = {"client": client, "config": letti, "server": righe}
    if problemi:
        risposta["avvisi"] = problemi
    return _con_avvisi(risposta, tutti)


pro.registra(app)


def main(argv: list[str] | None = None) -> None:
    """Senza argomenti: stdio (client sullo stesso PC). Con --http PORTA: solo 127.0.0.1."""
    import argparse
    ap = argparse.ArgumentParser(prog="mcp-stdio-dupes")
    ap.add_argument("--http", type=int, metavar="PORTA", help="serve on 127.0.0.1:PORT/mcp (local only)")
    a = ap.parse_args(argv)
    if a.http is None:
        app.run()
    else:
        from . import correzione_proactor
        correzione_proactor.applica()   # Windows + Python 3.12: un 10054 bloccava lo spegnimento
        app.run("streamable-http", host="127.0.0.1", port=a.http, streamable_http_path="/mcp")
