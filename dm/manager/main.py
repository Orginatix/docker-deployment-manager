import json, os, sqlite3, threading, time, urllib.request
import docker
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

DB, CONF, NET = "/data/dm.db", "/nginx", "deploynet"
BUSY = ("pulling", "starting", "checking", "observing")
client, app, lock = docker.from_env(), FastAPI(), threading.Lock()

def q(sql, *args):
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    with con:
        cur = con.execute(sql, args)
        out = [dict(r) for r in cur.fetchall()] or cur.lastrowid
    con.close()
    return out

def rows(sql, *args):
    r = q(sql, *args)
    return r if isinstance(r, list) else []

q("CREATE TABLE IF NOT EXISTS apps(name TEXT PRIMARY KEY, image TEXT, port INT, health TEXT)")
q("""CREATE TABLE IF NOT EXISTS deps(id INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT, image TEXT,
  image_id TEXT, status TEXT, created REAL, seconds REAL, log TEXT DEFAULT '')""")

def log(i, msg):
    q("UPDATE deps SET log=log||? WHERE id=?", time.strftime("%H:%M:%S ") + msg + "\n", i)

def status(i, s):
    q("UPDATE deps SET status=?, seconds=?-created WHERE id=?", s, time.time(), i)
    log(i, "status: " + s)

def notify(i, reason):
    url = os.getenv("DISCORD_WEBHOOK")
    if not url:
        return
    d = rows("SELECT * FROM deps WHERE id=?", i)[0]
    text = (f"Deployment {d['status']}\nApp: {d['app']}\nVersion: {d['image']}\n"
            f"Time: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}\nReason: {reason}")
    req = urllib.request.Request(url, json.dumps({"content": text[:1900]}).encode(),
          {"Content-Type": "application/json", "User-Agent": "deploy-manager"})
    try:
        urllib.request.urlopen(req, timeout=5).close()
    except Exception as e:
        log(i, f"notification failed: {e}")

def cname(d):
    return f"dm-{d['app']}-{d['id']}"

def reload_nginx():
    ng = client.containers.get("dm-nginx")
    for cmd in ("nginx -t", "nginx -s reload"):
        code, out = ng.exec_run(cmd)
        if code:
            raise RuntimeError(out.decode())

def route(a, d):
    path = f"{CONF}/{a['name']}.conf"
    old = open(path).read() if os.path.exists(path) else None
    if d:
        with open(path, "w") as f:
            f.write(f"""server {{
  listen 80;
  server_name {a['name']}.localhost;
  resolver 127.0.0.11 valid=5s;
  location / {{
    set $up http://{cname(d)}:{a['port']};
    proxy_pass $up;
    proxy_set_header Host $host;
  }}
}}
""")
    elif old:
        os.remove(path)
    try:
        reload_nginx()
    except Exception:
        if old is None:
            if os.path.exists(path): os.remove(path)
        else:
            with open(path, "w") as f: f.write(old)
        raise

def check(c, a):
    c.reload()
    if c.status != "running" or c.attrs["RestartCount"]:
        raise RuntimeError("container crashed or stopped")
    try:
        with urllib.request.urlopen(f"http://{c.name}:{a['port']}{a['health']}", timeout=3) as r:
            return 200 <= r.status < 300, f"HTTP {r.status}"
    except Exception as e:
        return False, str(e)

def remove(name):
    try:
        client.containers.get(name).remove(force=True)
    except docker.errors.NotFound:
        pass

def deploy(a, d, ref):
    i, c, switched = d["id"], None, False
    live = rows("SELECT * FROM deps WHERE app=? AND status='live'", a["name"])
    old = live[0] if live else None
    try:
        status(i, "pulling")
        if ref.startswith("sha256:"):
            img = client.images.get(ref)
        else:
            try:
                img = client.images.pull(ref)
            except docker.errors.APIError as e:
                log(i, f"pull failed, trying local image: {e}")
                img = client.images.get(ref)
        q("UPDATE deps SET image_id=? WHERE id=?", img.id, i)
        status(i, "starting")
        c = client.containers.run(img.id, name=cname(d), detach=True, network=NET,
                                  restart_policy={"Name": "unless-stopped"})
        status(i, "checking")
        passed = 0
        for _ in range(30):
            ok, why = check(c, a)
            passed = passed + 1 if ok else 0
            log(i, f"health {why} ({passed}/3)")
            if passed == 3: break
            time.sleep(2)
        else:
            raise RuntimeError("health checks never passed")
        route(a, d)
        switched = True
        status(i, "observing")
        fails = 0
        for _ in range(15):
            time.sleep(2)
            ok, why = check(c, a)
            fails = 0 if ok else fails + 1
            if fails == 3:
                raise RuntimeError("unhealthy after switch: " + why)
        status(i, "live")
        if old:
            q("UPDATE deps SET status='superseded' WHERE id=?", old["id"])
            try:
                client.containers.get(cname(old)).stop()
            except docker.errors.NotFound:
                pass
    except Exception as e:
        reason = str(e)
        log(i, f"ERROR: {e}")
        if old:
            log(i, f"AUTO ROLLBACK: deployment #{old['id']} ({old['image']}) stays in service")
        try:
            if switched:
                route(a, old)
                log(i, "traffic returned to previous version" if old else "route removed")
            if c:
                log(i, c.logs(tail=30).decode(errors="replace"))
                c.remove(force=True)
        except Exception as e2:
            log(i, f"cleanup error: {e2}")
        status(i, "rolled_back" if switched and old else "failed")
        notify(i, reason)

def start(name, image, ref):
    with lock:
        a = rows("SELECT * FROM apps WHERE name=?", name)
        if not a:
            raise HTTPException(404, "unknown app")
        if rows(f"SELECT 1 FROM deps WHERE app=? AND status IN {BUSY}", name):
            raise HTTPException(409, "a deployment is already running")
        i = q("INSERT INTO deps(app,image,status,created) VALUES(?,?,'pulling',?)", name, image, time.time())
    threading.Thread(target=deploy, args=(a[0], {"id": i, "app": name}, ref), daemon=True).start()
    return {"id": i}

# recover deployments interrupted by a manager restart
for d in rows(f"SELECT * FROM deps WHERE status IN {BUSY}"):
    a = rows("SELECT * FROM apps WHERE name=?", d["app"])[0]
    live = rows("SELECT * FROM deps WHERE app=? AND status='live'", d["app"])
    for _ in range(10):
        try:
            route(a, live[0] if live else None)
            break
        except Exception:
            time.sleep(1)
    remove(cname(d))
    status(d["id"], "failed")

class App(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,30}$")
    image: str
    port: int = Field(ge=1, le=65535)
    health: str = Field(pattern=r"^/[\w./-]*$")

class Version(BaseModel):
    image: str = Field(min_length=1)

@app.get("/")
def home():
    return FileResponse("index.html")

@app.get("/api/state")
def state():
    return {"apps": rows("SELECT * FROM apps"), "deps": rows("SELECT * FROM deps ORDER BY id DESC LIMIT 50")}

@app.post("/api/apps")
def register(a: App):
    if rows("SELECT 1 FROM apps WHERE name=?", a.name):
        raise HTTPException(409, "name already registered")
    q("INSERT INTO apps VALUES(?,?,?,?)", a.name, a.image, a.port, a.health)
    return a

@app.post("/api/apps/{name}/deploy")
def do_deploy(name: str, v: Version):
    return start(name, v.image, v.image)

@app.post("/api/rollback/{i}")
def rollback(i: int):
    d = rows("SELECT * FROM deps WHERE id=? AND status='superseded'", i)
    if not d:
        raise HTTPException(400, "not a previously successful deployment")
    r = start(d[0]["app"], d[0]["image"], d[0]["image_id"])
    log(r["id"], f"MANUAL ROLLBACK to deployment #{i}")
    return r
