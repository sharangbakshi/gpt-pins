"""MCP Apps entrypoints for local Codex pins."""
import base64
import contextlib
import json
import hashlib
import os
import sqlite3
import time
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

BASE = Path(__file__).resolve().parent
WINDOWS = sys.platform == "win32"
if WINDOWS:
    # Isolated Python (-I) omits the script directory. Load only our sibling.
    sys.path.insert(0, str(BASE))
    import windows_runtime
    sys.path.pop(0)


def desktop_cli():
    if WINDOWS:
        return windows_runtime.desktop_cli()
    relative = "ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    for directory in (Path("/Applications"), Path.home() / "Applications"):
        candidate = directory / relative
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError("Install ChatGPT Desktop with Codex in Applications")


MIME = "text/html;profile=mcp-app"
ICON = [{"src": "data:image/svg+xml;base64," + base64.b64encode(
    (BASE / "pin.svg").read_bytes()).decode(), "mimeType": "image/svg+xml"}]
VIEWS = {"pins_library": "global", "pins_chat": "thread"}
URIS = {name: f"ui://pinned-messages/{view}-v7.html" for name, view in VIEWS.items()}
VERSION = "0.7.0"
THREAD = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
LIMIT = 24
PREVIEW = 2300
CHUNK = 30000


class ReaderError(Exception):
    pass


@contextlib.contextmanager
def reader():
    # A separate reader never starts, resumes or sends a turn to a chat.
    with subprocess.Popen([desktop_cli(), "app-server", "--stdio"], cwd=Path(sys.executable).parent if WINDOWS else BASE,
                          creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8") as proc:
        incoming = queue.Queue()

        def listen():
            try:
                for line in proc.stdout:
                    packet = json.loads(line)
                    if "id" in packet and "method" not in packet:
                        incoming.put(packet)
            except (OSError, ValueError):
                pass
            finally:
                incoming.put(None)

        threading.Thread(target=listen, daemon=True).start()

        def rpc(number, method, params):
            req = {"method": method, "params": params}
            if number:
                req["id"] = number
            print(json.dumps(req), file=proc.stdin, flush=True)
            if number:
                packet = incoming.get(timeout=12)
                if not packet or packet.get("id") != number or "result" not in packet:
                    raise ReaderError(method)
                return packet["result"]

        try:
            rpc(1, "initialize", {"clientInfo": {"name": "pins_reader", "version": VERSION},
                                  "capabilities": {"experimentalApi": True}})
            rpc(0, "initialized", {})
            yield rpc
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()


class Unavailable(Exception):
    """Only fixed status codes reach the UI."""


def digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def account_scope(rpc):
    auth = rpc(2, "account/read", {"refreshToken": False})
    user = auth.get("userId")
    workspace = (auth.get("workspaceRouting") or {}).get("chatgptAccountId")
    if user and workspace:
        return digest(user, workspace)
    if (not auth.get("requiresOpenaiAuth", True) and not auth.get("account")
            and not user and not workspace):
        return "local-profile"
    raise Unavailable("account")


def pin_path(scope):
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "pinned-messages"
    return root / (scope + ".sqlite3")


# A poll can only observe the store selected by a prior authenticated request
# on this server. Actual reads re-check the signed-in account every time.
_watched_scope = None


def version(scope):
    path = pin_path(scope)
    try:
        info = path.lstat()
        stamp = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except FileNotFoundError:
        stamp = None
    return {"store": digest("store", scope), "version": digest(scope, stamp)}


@contextlib.contextmanager
def storage(scope, create=False):
    path = pin_path(scope)
    root = path.parent
    if not create and not path.exists():
        yield None
        return
    if WINDOWS:
        try:
            windows_runtime.ensure_private(path)
        except OSError:
            raise Unavailable("storage") from None
    else:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or path.is_symlink():
        raise Unavailable("storage")
    with contextlib.closing(sqlite3.connect(path, timeout=4)) as db:
        # Reapplying the same permissions would change ctime on every read.
        if not WINDOWS and (path.stat().st_mode & 0o7777) != 0o600:
            path.chmod(0o600)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        db.create_function("fold", 1, str.casefold)
        db.execute("""CREATE TABLE IF NOT EXISTS pins (
            thread TEXT NOT NULL, turn TEXT NOT NULL, id TEXT NOT NULL,
            title TEXT NOT NULL, project TEXT NOT NULL, projectId TEXT NOT NULL,
            sender TEXT NOT NULL, text TEXT NOT NULL, time INTEGER, pinned INTEGER NOT NULL,
            revision TEXT NOT NULL, PRIMARY KEY(thread,turn,id))""")
        with db:
            yield db


def visible_chat(rpc, tid):
    # An explicit user choice and a host-routed chat both require an account check.
    for archived in (False, True):
        result = rpc(3, "thread/list", {"includedThreadIds": [tid], "currentAccountOnly": True,
                                     "limit": 1, "archived": archived})
        for chat in result["data"]:
            if chat["id"] == tid:
                return chat
    raise Unavailable("chat")


def title(chat):
    return (chat.get("name") or (chat.get("preview") or "").strip().split("\n")[0]
            or "Untitled chat")[:160]


def origin(rpc, chat):
    project_id = chat.get("projectId") or ""
    project = ""
    if project_id:
        try:
            project = rpc(4, "project/read", {"projectId": project_id})["project"]["name"][:100]
        except (ReaderError, KeyError):
            project = "Project " + project_id[-6:]
    return {"thread": chat["id"], "title": title(chat), "project": project, "projectId": project_id}


def chat_picker(rpc, args):
    query = {"currentAccountOnly": True, "limit": 30, "sortKey": "updated_at",
             "sortDirection": "desc", "archived": args.get("archived", False)}
    if args.get("query"):
        query["searchTerm"] = args["query"]
    if args.get("cursor"):
        query["cursor"] = args["cursor"]
    page = rpc(5, "thread/list", query)
    return {"page": "chats", "chats": [{"thread": c["id"], "title": title(c),
            "time": c["updatedAt"] * 1000} for c in page["data"] if THREAD.fullmatch(c["id"])],
            "next": page.get("nextCursor")}


def message(entry):
    item = entry["item"]
    if item["type"] == "userMessage":
        sender = "You"
        body = "\n".join(c["text"] for c in item["content"] if c.get("type") == "text")
    elif item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
        sender = "Codex"
        body = item.get("text", "")
    else:
        return None
    if not body.strip():
        return None
    return {"sender": sender, "text": body, "time": entry.get("startedAtMs"),
            "id": item["id"], "turn": entry["turnId"], "revision": digest(sender, body)}


def history_page(rpc, chat, cursor=None, turn=None):
    query = {"threadId": chat["id"], "sortDirection": "desc"}
    if cursor:
        query["cursor"] = cursor
    if chat.get("historyMode") == "legacy":
        query.update(limit=6, itemsView="full")
        page = rpc(6, "thread/turns/list", query)
        entries = ({"item": item, "turnId": t["id"],
                    "startedAtMs": (t.get("startedAt") or 0) * 1000 or None}
                   for t in page["data"] for item in reversed(t["items"]))
    else:
        query.update(limit=32, deferImages=True)
        if turn:
            query["turnId"] = turn
        page = rpc(6, "thread/items/list", query)
        entries = page["data"]
    return [row for entry in entries if (row := message(entry))], page.get("nextCursor")


def find_message(rpc, chat, args):
    # Re-read the selected item. No message text supplied by the browser is trusted.
    if chat.get("historyMode") != "legacy":
        query = {"threadId": chat["id"], "turnId": args["turn"],
                 "itemIds": [args["id"]], "deferImages": True}
        try:
            page = rpc(7, "thread/items/read", query)
            for entry in page["data"]:
                row = message(entry)
                if row and row["id"] == args["id"] and row["turn"] == args["turn"]:
                    return row
            raise Unavailable("changed")
        except ReaderError:
            pass
    cursor = None
    while True:
        rows, cursor = history_page(rpc, chat, cursor, args["turn"])
        for row in rows:
            if row["turn"] == args["turn"] and row["id"] == args["id"]:
                return row
        if not cursor:
            raise Unavailable("changed")


def preview(row):
    return {**row, "text": row["text"][:PREVIEW], "length": len(row["text"]),
            "chunked": len(row["text"]) > CHUNK}


def browse(rpc, scope, tid, args):
    chat = visible_chat(rpc, tid)
    source = origin(rpc, chat)
    with storage(scope) as db:
        keys = {(r["turn"], r["id"]): r["pinned"] for r in db.execute(
            "SELECT turn,id,pinned FROM pins WHERE thread=?", (tid,))} if db else {}
    rows = []
    cursor = args.get("cursor")
    for _ in range(12):
        page, cursor = history_page(rpc, chat, cursor)
        for row in page:
            row["pinned"] = keys.get((row["turn"], row["id"]))
            rows.append(preview({**source, **row}))
        if len(rows) >= 10 or not cursor:
            break
    return {"page": "messages", **source, "messages": rows, "next": cursor, "count": len(keys)}


def selection_key(text):
    # Rendered chat text can omit Markdown emphasis, code ticks and link destinations.
    text = re.sub(r"\[([^\]\n]+)\]\([^\n)]*\)", r"\1", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}|[-+*>])\s+", "", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.casefold().split())


def selection_matches(rpc, scope, args):
    """Look up only visible, saved messages. Selection never authorizes a write."""
    raw = args["selection"].strip()
    needle = selection_key(raw)
    if len(needle) < 6:
        raise Unavailable("short")
    # Search a distinctive literal phrase, then verify the entire selection.
    fragments = re.split(r"[\r\n\[\]*`_]+|\s{2,}", raw)
    anchor = max((part.strip() for part in fragments), key=len, default="")[:160]
    if len(anchor) < 3:
        raise Unavailable("short")
    if args.get("thread"):
        chats = [visible_chat(rpc, args["thread"])]
        partial = False
    else:
        search = rpc(8, "thread/search", {"searchTerm": anchor, "currentAccountOnly": True,
                     "archived": args.get("archived", False), "limit": 10, "sortKey": "updated_at"})
        chats = [r["thread"] for r in search["data"] if THREAD.fullmatch(r["thread"]["id"])]
        partial = bool(search.get("nextCursor"))
    matches = []
    lookup_failed = False
    for chat in chats:
        if len(matches) >= 12:
            partial = True
            break
        tid = chat["id"]
        try:
            if chat.get("historyMode") == "legacy":
                rows, cursor = history_page(rpc, chat)
                partial |= bool(cursor)
            else:
                occurrences = rpc(9, "thread/searchOccurrences", {
                    "threadId": tid, "searchTerm": anchor, "limit": 24})
                partial |= bool(occurrences.get("nextCursor"))
                refs = dict.fromkeys((hit["turnId"], hit["itemId"]) for hit in occurrences["data"])
                rows = []
                for turn, item in refs:
                    try:
                        rows.append(find_message(rpc, chat, {"turn": turn, "id": item}))
                    except Unavailable:
                        continue
            source = None
            for row in rows:
                if needle not in selection_key(row["text"]):
                    continue
                if len(matches) >= 12:
                    partial = True
                    break
                if source is None:
                    source = origin(rpc, chat)
                # A match may be thousands of characters beyond the normal preview.
                location = re.search(re.escape(anchor), row["text"], flags=re.I)
                start = max(0, location.start() - 55) if location else 0
                if start:
                    start = row["text"].rfind(" ", max(0, start - 24), start) + 1 or start
                excerpt = ("… " if start else "") + row["text"][start:start + 320]
                if start + 320 < len(row["text"]):
                    excerpt += "…"
                matches.append(preview({**source, **row, "excerpt": excerpt}))
        except (ReaderError, Unavailable):
            lookup_failed = partial = True
    if lookup_failed and not matches:
        raise Unavailable("search")
    with storage(scope) as db:
        for row in matches:
            pin = db.execute("SELECT pinned FROM pins WHERE thread=? AND turn=? AND id=?",
                             (row["thread"], row["turn"], row["id"])).fetchone() if db else None
            row["pinned"] = pin["pinned"] if pin else None
    return {"page": "matches", "messages": matches, "partial": partial}


def library(scope, args):
    result = {"page": "library", "messages": [], "count": 0, "total": 0, "chats": [], "next": None}
    with storage(scope) as db:
        if db is None:
            return result
        result["chats"] = [dict(r) for r in db.execute(
            "SELECT thread,title,projectId,project,max(pinned) AS latest FROM pins GROUP BY thread ORDER BY latest DESC")]
        result["count"] = db.execute("SELECT count(*) FROM pins").fetchone()[0]
        terms, values = [], []
        for field in ("thread", "projectId", "sender"):
            if field in args:
                terms.append(field + "=?")
                values.append(args[field])
        if args.get("query"):
            terms.append("instr(fold(text||char(10)||title||char(10)||project),?)>0")
            values.append(args["query"].casefold())
        where = " WHERE " + " AND ".join(terms) if terms else ""
        result["total"] = db.execute("SELECT count(*) FROM pins" + where, values).fetchone()[0]
        order = {"message": "time DESC,pinned DESC", "oldest": "pinned ASC"}.get(
            args.get("sort"), "pinned DESC")
        offset = args.get("offset", 0)
        rows = db.execute("SELECT * FROM pins" + where + " ORDER BY " + order +
                          ",thread,turn,id LIMIT ? OFFSET ?", [*values, LIMIT, offset])
        result["messages"] = [preview(dict(r)) for r in rows]
        if result["total"] > offset + LIMIT:
            result["next"] = offset + LIMIT
    return result


def change(rpc, scope, args, save):
    key = (args["thread"], args["turn"], args["id"])
    if save:
        chat = visible_chat(rpc, key[0])
        row = find_message(rpc, chat, args)
        if row["revision"] != args["revision"]:
            raise Unavailable("changed")
        source = origin(rpc, chat)
        with storage(scope, create=True) as db:
            db.execute("""INSERT INTO pins(thread,turn,id,title,project,projectId,sender,text,time,pinned,revision)
                        VALUES(:thread,:turn,:id,:title,:project,:projectId,:sender,:text,:time,:pinned,:revision)
                        ON CONFLICT(thread,turn,id) DO NOTHING""",
                       {**source, **row, "pinned": time.time_ns() // 1_000_000})
            saved = db.execute("SELECT revision,pinned FROM pins WHERE thread=? AND turn=? AND id=?", key).fetchone()
            if saved["revision"] != row["revision"]:
                raise Unavailable("changed")
            return {"page": "change", "pinned": saved["pinned"]}
    with storage(scope) as db:
        if db is not None:
            db.execute("DELETE FROM pins WHERE thread=? AND turn=? AND id=? AND pinned=?", (*key, args["pinned"]))
            if db.execute("SELECT 1 FROM pins WHERE thread=? AND turn=? AND id=?", key).fetchone():
                raise Unavailable("changed")
    return {"page": "change", "pinned": None}


def nearby_turns(rpc, chat, target):
    """Page through IDs only, then read the selected turn and its two neighbours."""
    legacy = chat.get("historyMode") == "legacy"
    query = {"threadId": chat["id"], "sortDirection": "desc", "limit": 6 if legacy else 100,
             "itemsView": "full" if legacy else "notLoaded", "deferImages": True}
    recent = []
    found = False
    while True:
        page = rpc(10, "thread/turns/list", query)
        for turn in page["data"]:
            if found:
                return [turn, *recent]
            if turn["id"] == target:
                recent.insert(0, turn)
                found = True
            else:
                recent = [turn]
        if not page.get("nextCursor"):
            return recent if found else []
        query["cursor"] = page["nextCursor"]


def context(rpc, scope, args):
    chat = visible_chat(rpc, args["thread"])
    # Never redirect to similar text, even if two replies are identical.
    target = find_message(rpc, chat, args)
    if (target["turn"], target["id"]) != (args["turn"], args["id"]):
        raise Unavailable("source")
    rows = []
    try:
        for turn in nearby_turns(rpc, chat, target["turn"]):
            if chat.get("historyMode") == "legacy":
                for item in turn["items"]:
                    row = message({"turnId": turn["id"], "item": item,
                                   "startedAtMs": (turn.get("startedAt") or 0) * 1000 or None})
                    if row:
                        rows.append(row)
            else:
                cursor = None
                block = []
                while True:
                    batch, cursor = history_page(rpc, chat, cursor, turn["id"])
                    block.extend(batch)
                    if not cursor:
                        break
                rows.extend(reversed(block))
    except ReaderError:
        rows = []
    index = next((n for n, row in enumerate(rows)
                  if (row["turn"], row["id"]) == (target["turn"], target["id"])), None)
    if index is None:
        rows, index = [target], 0
    else:
        rows[index] = target
    start = max(0, index - 3)
    return {"page": "context", **origin(rpc, chat), "focus": index - start,
            "changed": target["revision"] != args["revision"],
            "messages": [preview({**r, "thread": args["thread"]}) for r in rows[start:index+4]]}


def pin_states(scope, thread):
    result = {"page": "states", "pins": []}
    with storage(scope) as db:
        if db is not None:
            sql = "SELECT thread,turn,id,pinned FROM pins"
            rows = db.execute(sql + " WHERE thread=?", (thread,)) if thread else db.execute(sql)
            result["pins"] = [dict(r) for r in rows]
    return result


def detail(rpc, scope, args):
    if args.get("saved"):
        key = (args["thread"], args["turn"], args["id"])
        with storage(scope) as db:
            row = db.execute("SELECT text,revision FROM pins WHERE thread=? AND turn=? AND id=?", key).fetchone() if db else None
    else:
        row = find_message(rpc, visible_chat(rpc, args["thread"]), args)
    if not row or row["revision"] != args["revision"]:
        raise Unavailable("changed")
    start = args.get("offset", 0)
    return {"page": "detail", "text": row["text"][start:start + CHUNK],
            "next": start + CHUNK if len(row["text"]) > start + CHUNK else None}


STR = {"type": "string", "minLength": 1, "maxLength": 256}
NUM = {"type": "integer", "minimum": 0, "maximum": 9007199254740991}
KEY = {"thread": {**STR, "pattern": "^" + THREAD.pattern + "$"}, "turn": STR, "id": STR}
READ = {**KEY, "page": {"enum": ["chats", "messages", "library", "detail", "context", "states"]},
        "query": STR, "cursor": {**STR, "maxLength": 8192}, "archived": {"type": "boolean"},
        "projectId": {**STR, "minLength": 0}, "sender": {"enum": ["You", "Codex"]},
        "sort": {"enum": ["recent", "oldest", "message"]}, "offset": NUM,
        "revision": STR, "saved": {"type": "boolean"}}
TOOLS = {
    "pins_library": ("Pinned Messages", {}, []),
    "pins_chat": ("Pinned Messages", {}, []),
    "pins_version": ("Check for changes to local pins", {"verify": {"type": "boolean"}}, []),
    "pins_browse": ("Browse local messages", READ, ["page"]),
    "pins_match": ("Find a selected message", {"selection": {**STR, "maxLength": 8192},
                    "thread": KEY["thread"], "archived": {"type": "boolean"}}, ["selection"]),
    "pins_save": ("Save a local pin", {**KEY, "revision": STR}, [*KEY, "revision"]),
    "pins_remove": ("Remove a local pin", {**KEY, "pinned": NUM}, [*KEY, "pinned"]),
}


def validate(name, args):
    if name not in TOOLS or not isinstance(args, dict):
        raise ValueError()
    _, fields, required = TOOLS[name]
    if name == "pins_browse":
        required = required + {"detail": [*KEY, "revision"], "context": [*KEY, "revision"], "messages": ["thread"]}.get(args.get("page"), [])
    if not set(required) <= args.keys() <= fields.keys():
        raise ValueError()
    for key, value in args.items():
        spec = fields[key]
        if "enum" in spec:
            ok = value in spec["enum"]
        elif spec["type"] == "string":
            ok = (isinstance(value, str) and spec["minLength"] <= len(value) <= spec["maxLength"]
                  and "\x00" not in value and (key != "thread" or THREAD.fullmatch(value)))
        elif spec["type"] == "integer":
            ok = type(value) is int and 0 <= value <= spec["maximum"]
        else:
            ok = type(value) is bool
        if not ok:
            raise ValueError()


def describe(name):
    label, fields, required = TOOLS[name]
    meta = {"ui": {"visibility": ["app"]}}
    if name in VIEWS:
        meta["ui"]["resourceUri"] = URIS[name]
        meta["openai/ui"] = {"entrypoints": [{"type": VIEWS[name]}]}
    return {"name": name, "title": label, "icons": ICON, "description": label,
            "inputSchema": {"type": "object", "properties": fields,
                            "required": required, "additionalProperties": False},
            "annotations": {"readOnlyHint": name not in ("pins_save", "pins_remove"),
                            "destructiveHint": name == "pins_remove", "idempotentHint": True,
                            "openWorldHint": False}, "_meta": meta}


def perform(rpc, scope, name, args, meta):
    if name == "pins_version":
        return {"page": "version"}
    if name == "pins_match":
        try:
            return selection_matches(rpc, scope, args)
        except ReaderError:
            raise Unavailable("search") from None
    if name == "pins_library":
        return library(scope, {})
    if name == "pins_chat":
        tid = meta.get("threadId")
        if not isinstance(tid, str) or not THREAD.fullmatch(tid):
            raise Unavailable("missing")
        return browse(rpc, scope, tid, {})
    if name in ("pins_save", "pins_remove"):
        return change(rpc, scope, args, name == "pins_save")
    if args["page"] == "chats":
        return chat_picker(rpc, args)
    if args["page"] == "messages":
        return browse(rpc, scope, args["thread"], args)
    if args["page"] == "states":
        return pin_states(scope, args.get("thread"))
    if args["page"] == "context":
        try:
            return context(rpc, scope, args)
        except (ReaderError, Unavailable):
            raise Unavailable("source") from None
    if args["page"] == "detail":
        return detail(rpc, scope, args)
    return library(scope, args)


def tool_result(name, params):
    args = params.get("arguments", {})
    global _watched_scope
    validate(name, args)
    try:
        if name == "pins_version" and not args.get("verify") and _watched_scope is not None:
            data = {"status": "ok", "page": "version", **version(_watched_scope)}
        else:
            with reader() as rpc:
                scope = account_scope(rpc)
                _watched_scope = scope
                # Stamp before reading so a concurrent commit causes another refresh.
                stamp = version(scope)
                meta = params.get("_meta") or {}
                if name == "pins_save" and meta.get("expectedStore", stamp["store"]) != stamp["store"]:
                    raise Unavailable("account")
                data = {"status": "ok", **stamp, **perform(rpc, scope, name, args, meta)}
    except Unavailable as err:
        data = {"status": str(err)}
    except queue.Empty:
        data = {"status": "timeout"}
    except sqlite3.Error:
        data = {"status": "storage"}
    except (OSError, ReaderError, ValueError, KeyError, TypeError, AttributeError):
        data = {"status": "unavailable"}
    return {"content": [{"type": "text", "text": "Pinned Messages"}],
            "_meta": {"pins": data}}


def dispatch(method, params):
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "serverInfo": {"name": "pinned-messages", "title": "Pinned Messages",
                               "version": VERSION, "icons": ICON},
                "capabilities": {"tools": {}, "resources": {}}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [describe(k) for k in TOOLS]}
    if method == "resources/list":
        return {"resources": [{"uri": uri, "name": name, "mimeType": MIME}
                              for name, uri in URIS.items()]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        resource = params.get("uri")
        for name, uri in URIS.items():
            if uri == resource:
                html = (BASE / "panel.html").read_text(encoding="utf-8").replace("__VIEW__", VIEWS[name])
                if WINDOWS:
                    html = html.replace("⌘V", "Ctrl+V").replace("⌘C", "Ctrl+C").replace("this Mac", "this PC")
                return {"contents": [{"uri": uri, "mimeType": MIME, "text": html,
                                      "_meta": {"ui": {"prefersBorder": False,
                                         "csp": {"connectDomains": [], "resourceDomains": []}}}}]}
        raise ValueError()
    if method == "tools/call":
        name = params.get("name")
        return tool_result(name, params)
    raise LookupError()


def main():
    shortcut_started = False
    for line in sys.stdin:
        response = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError()
            # One-shot diagnostic and shortcut RPCs do not start a helper.
            if (WINDOWS and not shortcut_started and sys.argv[1:] == ["--shortcut"]
                    and request.get("method") == "notifications/initialized"):
                shortcut_started = True
                threading.Thread(target=windows_runtime.run_shortcut, args=(BASE,), daemon=True).start()
            if "id" not in request:
                continue
            response["id"] = request["id"]
            response["result"] = dispatch(request["method"], request.get("params", {}))
        except json.JSONDecodeError:
            response["error"] = {"code": -32700, "message": "Invalid JSON"}
        except (ValueError, TypeError, AttributeError, KeyError):
            response["error"] = {"code": -32602, "message": "Invalid parameters"}
        except LookupError:
            response["error"] = {"code": -32601, "message": "Method not found"}
        except Exception:
            response["error"] = {"code": -32603, "message": "Plugin unavailable"}
        print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    if WINDOWS:
        # Release the installed plugin directory so Windows can update it.
        os.chdir(Path(sys.executable).parent)
    else:
        os.umask(0o077)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    main()
